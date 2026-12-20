# -*- coding: utf-8 -*-
from __future__ import annotations

"""App/store configuration store.

``ConfigStore`` owns the two JSON config files (``app_config.json`` static
app settings, ``store_config.json`` non-sensitive marketplace statics) and the
composition with the ``store_auth`` table: secrets and dynamic auth state live
only in SQLite, the file only contributes static fields. Pure auth-status
presentation helpers stay module-level. This module never imports
``erp_web.context`` — the store is constructed by ``AppContext``.
"""

import hashlib
import json
import logging
import os
import secrets
import threading
import time
from contextlib import contextmanager, nullcontext
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from erp_web import app_config as app_config_runtime
from erp_web import marketplaces as publisher
from erp_web.context import AppPaths
from erp_web.db import ErpDatabase
from erp_web.marketplace_registry import MARKETPLACE_SPECS, marketplace_spec
from erp_web.runtime_units.json_store import write_json
from erp_web.schemas.ai_approval import AiToolApprovalMode, normalize_ai_tool_approval_mode
from erp_web.schemas.ai_sku_strategy import AiSkuStrategyDefault, normalize_ai_sku_strategy_default
from erp_web.schemas.image_hosting import ImageHostingError
from erp_web.schemas.requests import RequestValidationError
from erp_web.schemas.pricing_templates import SavePricingTemplate
from erp_web.schemas.managed_settings import EXCHANGE_RATE_FIELDS, ManagedSettingsRequest
from erp_web.schemas.yandex_warehouses import SaveYandexWarehouses, YandexWarehouseCatalog, account_key
from erp_web.services.image_hosting_config import config_version, require_ready
from erp_web.services.image_hosting_credentials import merge_profile
from erp_web.services import ai_generation_settings, ai_model_config
from erp_web.services.desktop_connection_service import current_desktop_connection
from erp_web.services.operation_availability import require_model_platform
from erp_web.services.config_service import (
    is_sensitive_config_key,
    merge_ai_config,
    mask_nested_config,
)
from erp_web.services.mercadolibre_credential_lock import (
    MERCADOLIBRE_AUTH_LOCK,
)
from erp_web.stores.product_store import mask_secret

logger = logging.getLogger(__name__)
_UNSET = object()


_STORE_SENSITIVE_FIELDS = {
    "app_id",
    "client_id",
    "app_secret",
    "client_secret",
    "code_verifier",
    "access_token",
    "refresh_token",
    "redirect_uri",
    "content_token",
    "prices_token",
    "marketplace_token",
    "stocks_token",
    "api_key",
    "api_token",
}

# store_auth 表（SQLite）持有的字段：全部秘密 + 动态授权态。
# config/store_config.json 从此只保留非敏感静态项（site_id、listing 等）。
_STORE_AUTH_PLATFORMS = tuple(spec.key for spec in MARKETPLACE_SPECS)
_STORE_CREDENTIAL_FIELDS = _STORE_SENSITIVE_FIELDS | {
    "api_token",
    "user_id",
    "seller_id",
    "nickname",
}
_STORE_AUTH_DETAIL_FIELDS = {
    "auth_masked_account",
    "auth_error_code",
    "auth_error_message",
    "auth_next_action",
    "shop_name",
    # 店铺发布币种状态（唯一事实源，见 listing_currency_service 状态机）。
    "listing_currency",
    "allowed_currencies",
    "currency_mode",
    "currency_status",
    "currency_source",
    "currency_verified_at",
    "currency_fingerprint",
    "currency_error_code",
    "currency_error_message",
    # Mercado Libre 远端授权身份（/users/me 的 site_id）；静态 site_id
    # 只是默认目标站点设置，不承担账户身份语义。
    "account_site_id",
    "user_product_seller",
    "listing_model",
    # Global Selling 父账号通过 /marketplace/users/{user_id} 在线派生的
    # 本地站点、物流与 Fully Managed 能力映射。
    "marketplace_bindings",
    # Yandex 在线派生的动态授权/店铺能力（仅存 SQLite store_auth）。
    "business_id",
    "business_name",
    "placement_type",
    "api_availability",
    "api_key_name",
    "auth_scopes",
    "only_default_price",
    "stock_update_mode",
    "warehouse_ids",
    "capabilities_verified_at",
}
_STORE_DB_OWNED_FIELDS = _STORE_CREDENTIAL_FIELDS | _STORE_AUTH_DETAIL_FIELDS | {"auth_status", "auth_checked_at"}

_MERCADOLIBRE_DERIVED_CREDENTIAL_FIELDS = {
    "nickname",
    "seller_id",
    "user_id",
}

# 信任边界：币种与授权派生字段只能由后端授权/币种服务写入，客户端通用保存
# 接口不得提交或伪造（迁移方案 §9.3）。平台段另有注册表凭据白名单兜底。
_CLIENT_DERIVED_STORE_FIELDS = frozenset(
    {
        "allowed_currencies",
        "currency_mode",
        "currency_status",
        "currency_source",
        "currency_verified_at",
        "currency_fingerprint",
        "currency_error_code",
        "currency_error_message",
        "listing_currency",
        "currency_resolution",
        "currency_id",
        "account_site_id",
        "user_product_seller",
        "listing_model",
        "marketplace_bindings",
    }
)
# 平台段允许客户端提交的非敏感静态配置（注册表声明的凭据字段之外）。
# client_secret 是 Mercado Libre app_secret 的别名，保存时由服务端同步。
_STATIC_STORE_SETTING_FIELDS = frozenset(
    {"category_id", "site_id", "client_secret"}
)


def sanitize_client_store_config(
    updates: dict[str, Any] | None,
) -> dict[str, Any]:
    """剥离客户端提交店铺配置中的派生字段。

    平台段只保留平台注册表声明的凭据字段和非敏感静态字段；
    ``allowed_currencies``/``currency_*``/``auth_*``/``listing_currency``/
    ``account_site_id`` 等可信字段只能由后端授权/币种服务写入。其他段
    （如 listing）按派生字段黑名单过滤。
    """

    updates = updates if isinstance(updates, dict) else {}
    sanitized: dict[str, Any] = {}
    for key, section in updates.items():
        if not isinstance(section, dict):
            sanitized[key] = deepcopy(section)
            continue
        spec = marketplace_spec(str(key or "").strip().lower())
        if spec is None:
            sanitized[key] = {
                field: deepcopy(value)
                for field, value in section.items()
                if field not in _CLIENT_DERIVED_STORE_FIELDS
            }
            continue
        allowed = set(spec.credential_keys()) | _STATIC_STORE_SETTING_FIELDS
        sanitized[key] = {
            field: deepcopy(value)
            for field, value in section.items()
            if field in allowed
        }
        if spec.key == "mercadolibre":
            # Global Selling 只有一个 CBT Provider；子市场属于 publication
            # projection，不是独立授权或一级发布站点。
            sanitized[key]["site_id"] = "CBT"
    return sanitized

_APP_RUNTIME_SECRET_NAMESPACE = "app_config"
_SECRET_SELECTOR_FIELDS = (
    "id",
    "source_id",
    "sourceId",
    "provider_id",
    "providerId",
    "model_id",
    "modelId",
    "key",
    "slug",
    "name",
)
_SELECTOR_FIELD_KEY = "$field"
_SELECTOR_VALUE_KEY = "$value"
_SELECTOR_FINGERPRINT_KEY = "$fingerprint"


def _is_app_runtime_secret_field(key: Any) -> bool:
    return is_sensitive_config_key(key)


def _secret_identity_projection(value: Any) -> Any:
    """Build a stable, secret-free value used only for list-item matching."""
    if isinstance(value, dict):
        return {
            str(key): (
                ""
                if _is_app_runtime_secret_field(key)
                or str(key).startswith("masked_")
                else _secret_identity_projection(item)
            )
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_secret_identity_projection(item) for item in value]
    return value


def _secret_item_fingerprint(value: Any) -> str:
    serialized = json.dumps(
        _secret_identity_projection(value),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def _secret_list_selector(value: Any) -> dict[str, str]:
    if isinstance(value, dict):
        for field in _SECRET_SELECTOR_FIELDS:
            candidate = str(value.get(field) or "").strip()
            if candidate:
                return {
                    _SELECTOR_FIELD_KEY: field,
                    _SELECTOR_VALUE_KEY: candidate,
                }
    return {
        _SELECTOR_FINGERPRINT_KEY: _secret_item_fingerprint(value),
    }


def _secret_path(parts: list[Any]) -> str:
    return json.dumps(parts, ensure_ascii=False, separators=(",", ":"))


def _split_app_runtime_secrets(
    config: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return file-safe config and path-addressed secrets for SQLite."""
    static = deepcopy(config if isinstance(config, dict) else {})
    secrets: dict[str, Any] = {}

    def visit(value: Any, path: list[Any]) -> None:
        if isinstance(value, dict):
            for key, item in value.items():
                next_path = [*path, str(key)]
                if _is_app_runtime_secret_field(key):
                    if item not in (None, ""):
                        secrets[_secret_path(next_path)] = deepcopy(item)
                    value[key] = ""
                else:
                    visit(item, next_path)
            return
        if isinstance(value, list):
            for item in value:
                visit(item, [*path, _secret_list_selector(item)])

    visit(static, [])
    return static, secrets


def _apply_app_runtime_secrets(
    config: dict[str, Any],
    secrets: dict[str, Any],
) -> dict[str, Any]:
    def select_list_item(items: list[Any], selector: dict[str, Any]) -> Any:
        field = str(selector.get(_SELECTOR_FIELD_KEY) or "")
        expected = str(selector.get(_SELECTOR_VALUE_KEY) or "")
        if field and expected:
            for item in items:
                if (
                    isinstance(item, dict)
                    and str(item.get(field) or "").strip() == expected
                ):
                    return item
            return None
        fingerprint = str(
            selector.get(_SELECTOR_FINGERPRINT_KEY) or ""
        )
        if fingerprint:
            for item in items:
                if _secret_item_fingerprint(item) == fingerprint:
                    return item
        return None

    runtime = deepcopy(config if isinstance(config, dict) else {})
    for encoded_path, secret in secrets.items():
        try:
            parts = json.loads(encoded_path)
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            raise RuntimeError(
                "runtime_secrets 包含无法识别的 secret_path；"
                "仅接受当前 selector 路径格式"
            ) from exc
        if not isinstance(parts, list) or not parts:
            raise RuntimeError(
                "runtime_secrets 包含无法识别的 secret_path；"
                "仅接受当前 selector 路径格式"
            )
        if any(isinstance(part, int) for part in parts):
            raise RuntimeError(
                "runtime_secrets 包含已退役的列表 index 路径；"
                "请清空开发数据库后使用当前 selector 路径格式"
            )
        if not isinstance(parts[-1], str):
            raise RuntimeError(
                "runtime_secrets 的 secret_path 末段必须是字段名"
            )
        target: Any = runtime
        valid = True
        for part in parts[:-1]:
            if isinstance(part, dict):
                selector_keys = set(part)
                valid_selector = (
                    selector_keys
                    == {_SELECTOR_FIELD_KEY, _SELECTOR_VALUE_KEY}
                    and bool(str(part.get(_SELECTOR_FIELD_KEY) or "").strip())
                    and bool(str(part.get(_SELECTOR_VALUE_KEY) or "").strip())
                ) or (
                    selector_keys == {_SELECTOR_FINGERPRINT_KEY}
                    and bool(
                        str(
                            part.get(_SELECTOR_FINGERPRINT_KEY) or ""
                        ).strip()
                    )
                )
                if not valid_selector:
                    raise RuntimeError(
                        "runtime_secrets 包含无法识别的 selector"
                    )
                if not isinstance(target, list):
                    valid = False
                    break
                selected = select_list_item(target, part)
                if selected is None:
                    valid = False
                    break
                target = selected
            elif isinstance(part, str):
                if not isinstance(target, dict) or part not in target:
                    valid = False
                    break
                target = target[part]
            else:
                raise RuntimeError(
                    "runtime_secrets 包含无法识别的 secret_path 段"
                )
        if not valid:
            continue
        last = parts[-1]
        if isinstance(target, dict):
            target[last] = deepcopy(secret)
    return runtime


def _strip_db_owned_store_fields(config: dict[str, Any] | None) -> dict[str, Any]:
    """Drop credential/auth-state keys from platform sections (file side only)."""
    stripped = deepcopy(config if isinstance(config, dict) else {})
    for platform in _STORE_AUTH_PLATFORMS:
        section = stripped.get(platform)
        if not isinstance(section, dict):
            continue
        stripped[platform] = {
            key: value for key, value in section.items() if key not in _STORE_DB_OWNED_FIELDS
        }
    return stripped


def _non_empty_db_owned_store_fields(
    config: dict[str, Any] | None,
) -> list[str]:
    """Return file paths that illegally contain DB-owned runtime values."""
    violations: list[str] = []
    source = config if isinstance(config, dict) else {}
    for platform in _STORE_AUTH_PLATFORMS:
        section = source.get(platform)
        if not isinstance(section, dict):
            continue
        for key in _STORE_DB_OWNED_FIELDS:
            if key not in section:
                continue
            value = section[key]
            if value not in (None, ""):
                violations.append(f"{platform}.{key}")
    return sorted(violations)


def _sync_mercadolibre_secret_aliases(store: dict[str, Any]) -> None:
    app_secret = str(store.get("app_secret") or "").strip()
    client_secret = str(store.get("client_secret") or "").strip()
    if client_secret and not app_secret:
        store["app_secret"] = client_secret
    if app_secret and not client_secret:
        store["client_secret"] = app_secret


class ConfigStore:
    """配置与授权的统一入口；秘密及授权态只存主库，JSON 保存应用静态设置。"""

    def __init__(self, paths: AppPaths, db: ErpDatabase) -> None:
        self.shared_config = self
        self.managed_models: list[dict[str, Any]] | None = None
        self._app_dir = paths.app_dir
        self._app_config_path = paths.app_config_path
        self._store_config_path = paths.store_config_path
        self._db = db
        self._save_lock = threading.RLock()

    # -- 集成授权与订单回调配置 --------------------------------------------------

    def begin_mercadolibre_oauth(self, owner: str) -> str:
        state = secrets.token_urlsafe(32)
        if owner:
            state = f"account.{owner}.{state}"
        with self._save_lock:
            self._db.set_runtime_secret("oauth:mercadolibre", "pending", {
                "state_hash": hashlib.sha256(state.encode()).hexdigest(),
                "expires_at": time.time() + 600,
            })
        return state

    def consume_mercadolibre_oauth(self, state: str, *, allow_existing_pkce=False) -> None:
        with self._save_lock:
            pending = self._db.runtime_secret("oauth:mercadolibre", "pending", {})
            if (not pending and not state and allow_existing_pkce
                    and self.load_store_config().get("mercadolibre", {}).get("code_verifier")):
                # 已发出的旧链接仍由原 PKCE verifier 和平台换码校验。
                return
            if (not state or not secrets.compare_digest(pending.get("state_hash", ""), hashlib.sha256(state.encode()).hexdigest())
                    or pending.get("expires_at", 0) <= time.time()):
                raise ValueError("Mercado Libre 授权请求已失效或不匹配，请重新生成授权链接。")
            self._db.set_runtime_secret("oauth:mercadolibre", "pending", {})

    def integration_credentials(self, provider: str, record_id: str = "active") -> dict:
        if provider not in {"crossborderbus", "wechat"}:
            raise ValueError("不支持的集成授权类型")
        return self._db.runtime_secret("credentials:" + provider, record_id, {})

    def save_integration_credentials(self, provider: str, credentials: dict, record_id: str = "active") -> None:
        if provider not in {"crossborderbus", "wechat"} or not record_id:
            raise ValueError("无效的集成授权记录")
        self._db.set_runtime_secret("credentials:" + provider, record_id, credentials)

    def crossborderbus_credentials(self) -> dict:
        """解析共享企业配置；企业变更后旧授权失效，既有凭据保留读取。"""
        credentials = self.integration_credentials("crossborderbus")
        if self._uses_legacy_bus_secret():
            return credentials
        application = self.enterprise_application("crossborderbus")
        secret = application.get("client_secret", "")
        if not secret:
            return {}
        fingerprint = self._bus_fingerprint(application)
        previous = credentials.get("client_secret_fingerprint")
        if credentials.get("client_secret") and not application.get("credential_generation"):
            previous = hashlib.sha256(credentials["client_secret"].encode()).hexdigest()
        if previous != fingerprint:
            return {"client_secret": secret, "client_secret_fingerprint": fingerprint}
        return {**credentials, "client_secret": secret, "client_secret_fingerprint": fingerprint}

    def save_crossborderbus_credentials(self, credentials: dict) -> None:
        """用户授权只保存共享企业配置的指纹，拒绝迟到的旧代次回执。"""
        value = dict(credentials)
        with self.shared_config._save_lock:
            application = self.enterprise_application("crossborderbus")
            secret = application.get("client_secret", "")
            fingerprint = self._bus_fingerprint(application)
            if (value.get("client_secret") != secret
                    or value.get("client_secret_fingerprint", fingerprint) != fingerprint):
                raise ValueError("跨境巴士服务配置已变化，请重试授权")
            if secret and not self._uses_legacy_bus_secret():
                value.pop("client_secret", None)
                value["client_secret_fingerprint"] = fingerprint
            self.save_integration_credentials("crossborderbus", value)

    def _uses_legacy_bus_secret(self):
        return (self.shared_config is self and not os.environ.get("ERP_CROSSBORDERBUS_CLIENT_SECRET", "").strip()
                and "crossborderbus" not in self._db.runtime_secret("enterprise_applications", "active", {}))

    @staticmethod
    def _bus_fingerprint(application):
        value = application.get("client_secret", "") + application.get("credential_generation", "")
        return hashlib.sha256(value.encode()).hexdigest()

    def enterprise_application(self, provider: str) -> dict:
        """共享应用凭据只由根配置持有，用户 Token 留在各自数据库。"""
        from erp_web.schemas.onebound_quota import DEFAULT_INITIAL_GRANT

        if self.shared_config is not self:
            return self.shared_config.enterprise_application(provider)
        saved = self._db.runtime_secret("enterprise_applications", "active", {})
        if provider not in {"alibaba", "alibaba_crossborder", "onebound", "crossborderbus"}:
            raise ValueError("不支持的企业应用")
        if provider in saved:
            value = dict(saved[provider])
            if provider == "onebound":
                value["initial_grant"] = self._normalize_onebound_initial_grant(value.get("initial_grant", DEFAULT_INITIAL_GRANT))
            return value
        if provider == "onebound":
            return {"api_key": os.environ.get("ERP_ONEBOUND_API_KEY", "").strip(),
                    "api_secret": os.environ.get("ERP_ONEBOUND_API_SECRET", "").strip(),
                    "initial_grant": DEFAULT_INITIAL_GRANT}
        if provider == "crossborderbus":
            secret = os.environ.get("ERP_CROSSBORDERBUS_CLIENT_SECRET", "").strip()
            return {"client_secret": secret or self.integration_credentials("crossborderbus").get("client_secret", "")}
        prefix = "ERP_ALIBABA_CROSSBORDER_" if provider == "alibaba_crossborder" else "ERP_ALIBABA_"
        application = {} if provider == "alibaba_crossborder" else dict(self.archive_legacy_alibaba_credentials().get("application", {}))
        key, secret = (os.environ.get(prefix + name, "").strip() for name in ("APP_KEY", "APP_SECRET"))
        if provider == "alibaba_crossborder" or key or secret:
            application = {"app_key": key, "app_secret": secret}
        application["redirect_uri"] = os.environ.get(prefix + "REDIRECT_URI", application.get("redirect_uri", "")).strip()
        return application

    @staticmethod
    def _normalize_onebound_initial_grant(raw) -> int:
        from erp_web.schemas.onebound_quota import DEFAULT_INITIAL_GRANT, MAX_INITIAL_GRANT

        try:
            if isinstance(raw, bool):
                return DEFAULT_INITIAL_GRANT
            return max(0, min(MAX_INITIAL_GRANT, int(raw)))
        except (TypeError, ValueError):
            return DEFAULT_INITIAL_GRANT

    def alibaba_api_application(self) -> str:
        """管理员本人使用的 1688 方案；普通用户固定使用万邦，未设置时默认企业自用应用。"""
        return self.shared_config._db.runtime_secret("enterprise_applications", "active", {}).get("alibaba_api_application", "alibaba")

    def gemini_canvas_url(self) -> str:
        """管理员统一配置的 Google Gemini Canvas 修图项目地址；所有账号共享。"""
        from erp_shared.browser_ai import DEFAULT_GEMINI_CANVAS_URL, normalize_canvas_url

        saved = str(
            self.shared_config._db.runtime_secret("enterprise_applications", "active", {}).get("gemini_canvas_url") or ""
        ).strip()
        candidate = saved or os.environ.get("ERP_GEMINI_CANVAS_URL", "").strip()
        if candidate:
            try:
                return normalize_canvas_url(candidate)
            except ValueError:
                pass
        return DEFAULT_GEMINI_CANVAS_URL

    def managed_settings(self) -> dict:
        owner = self.shared_config
        applications = {provider: owner.enterprise_application(provider)
                        for provider in ("alibaba", "alibaba_crossborder", "onebound", "crossborderbus")}
        rates = {key: owner.load_app_config()["pricing_defaults"][key] for key in EXCHANGE_RATE_FIELDS}
        selected = owner.alibaba_api_application()
        canvas_url = owner.gemini_canvas_url()
        revision = hashlib.sha256(json.dumps([applications, rates, selected, canvas_url], sort_keys=True).encode()).hexdigest()
        public = {provider: {"app_key": value.get("app_key", ""), "redirect_uri": value.get("redirect_uri", ""),
                             "secret_configured": bool(value.get("app_secret"))}
                  for provider, value in applications.items() if provider in {"alibaba", "alibaba_crossborder"}}
        public["onebound"] = {"api_key": applications["onebound"].get("api_key", ""),
                              "secret_configured": bool(applications["onebound"].get("api_secret")),
                              "initial_grant": self._normalize_onebound_initial_grant(applications["onebound"].get("initial_grant"))}
        return {"ok": True, "revision": revision, "exchange_rates": rates, **public,
                "alibaba_api_application": selected,
                "crossborderbus_secret_configured": bool(applications["crossborderbus"].get("client_secret")),
                "gemini_canvas_url": canvas_url}

    def save_managed_settings(self, incoming: dict) -> dict:
        request = ManagedSettingsRequest.model_validate(incoming)
        owner = self.shared_config
        with owner._save_lock:
            if request.revision != owner.managed_settings()["revision"]:
                raise RequestValidationError("共享设置已更新，请重新读取后保存。", status_code=409)
            previous = owner._db.runtime_secret("enterprise_applications", "active", {})
            applications = dict(previous)
            for provider in ("alibaba", "alibaba_crossborder", "onebound", "crossborderbus"):
                old = owner.enterprise_application(provider)
                if provider == "crossborderbus":
                    changes = {"client_secret": request.crossborderbus_client_secret}
                else:
                    settings = getattr(request, provider)
                    if settings is None:
                        continue
                    changes = settings.model_dump()
                value = {**old, **{key: val for key, val in changes.items() if val is not None}}
                if provider == "onebound":
                    old_cred = (old.get("api_key", ""), old.get("api_secret", ""))
                    new_cred = (value.get("api_key", ""), value.get("api_secret", ""))
                    if new_cred != old_cred and any(new_cred) and not all(new_cred):
                        raise ValueError("万邦 API Key 和 Secret 须填写完整")
                    value["initial_grant"] = self._normalize_onebound_initial_grant(value.get("initial_grant"))
                    if new_cred != old_cred:
                        value["credential_generation"] = uuid4().hex
                else:
                    if provider in {"alibaba", "alibaba_crossborder"} and value != old and any(value.get(key) for key in ("app_key", "app_secret", "redirect_uri")):
                        if not all(value.get(key) for key in ("app_key", "app_secret", "redirect_uri")):
                            raise ValueError("1688 应用编号、密钥和回调地址须填写完整")
                    if value != old:
                        value["credential_generation"] = uuid4().hex
                applications[provider] = value
            applications["alibaba_api_application"] = request.alibaba_api_application or owner.alibaba_api_application()
            if request.gemini_canvas_url is not None:
                if request.gemini_canvas_url:
                    applications["gemini_canvas_url"] = request.gemini_canvas_url
                else:
                    applications.pop("gemini_canvas_url", None)
            config = owner.load_app_config()
            # 旧汇率表没有来源字段，接管配置时先归属到原 API，避免换地址后复用。
            owner._db.set_runtime_secret("exchange_rates", "source", config["pricing_defaults"]["exchange_rate_api_url"], only_if_missing=True)
            rates = {key: str(value) for key, value in request.exchange_rates.model_dump().items()}
            config["pricing_defaults"].update(rates)
            owner._db.set_runtime_secret("enterprise_applications", "active", applications)
            try:
                owner.save_app_config(config)
            except BaseException:
                owner._db.set_runtime_secret("enterprise_applications", "active", previous)
                raise
            return owner.managed_settings()

    def delete_integration_credentials(self, provider: str, record_id: str) -> None:
        if provider not in {"crossborderbus", "wechat"} or not record_id:
            raise ValueError("无效的集成授权记录")
        self._db.set_runtime_secret("credentials:" + provider, record_id, None)

    def alibaba_credentials(self, provider=None) -> dict:
        provider = provider or self.alibaba_api_application()
        if provider == "onebound":
            return self._db.runtime_secret("credentials:alibaba", "onebound", {})
        if provider == "alibaba":
            return self.archive_legacy_alibaba_credentials()
        legacy = self.load_app_config().get("1688_api", {})
        if any(legacy.get(key) for key in ("app_key", "app_secret", "access_token")):
            self.archive_legacy_alibaba_credentials()
        return self._db.runtime_secret("credentials:alibaba", "crossborder", {})

    def archive_legacy_alibaba_credentials(self) -> dict:
        """首次读取拆分旧凭据；先原子保存新记录，再清理旧位置，重启可续迁。"""
        from erp_web.services.alibaba_credentials import application_fingerprint, legacy_account_scope

        with self._save_lock:
            state = self._db.runtime_secret("credentials:alibaba", "state", None)
            config = self.load_app_config()
            legacy = config.get("1688_api", {})
            if state is None:
                application = {key: legacy.get(key, "") for key in ("app_key", "app_secret")}
                authorization = {}
                if legacy.get("access_token"):
                    authorization = {"access_token": legacy["access_token"], "app_key": application["app_key"],
                        "application_fingerprint": application_fingerprint(application),
                        "account_scope": legacy_account_scope(legacy), "member_id": "", "expires_at": 0}
                state = {"application": application, "authorization": authorization}
                self._db.set_runtime_secret("credentials:alibaba", "state", state)
            if any(legacy.get(key) for key in ("app_key", "app_secret", "access_token")):
                config["1688_api"] = {**legacy, "app_key": "", "app_secret": "", "access_token": ""}
                self.save_app_config(config)
            return state

    def alibaba_application(self, provider=None) -> dict:
        selected = provider or self.alibaba_api_application()
        return {**self.enterprise_application(selected), "application_type": selected}

    def update_alibaba_credentials(self, update, *, expected=None, application=None, provider=None) -> dict:
        """网络操作后短锁校验，防止迟到的授权/刷新回执覆盖新账号。"""
        with self._save_lock, self.shared_config._save_lock:
            state = self.alibaba_credentials(provider)
            if expected is not None and state != expected:
                raise ValueError("1688 授权已变化，请重新操作")
            if application is not None and self.alibaba_application(provider) != application:
                raise ValueError("1688 应用配置已变化，请重新授权")
            state.update(update)
            record_id = {"alibaba": "state", "alibaba_crossborder": "crossborder", "onebound": "onebound"}[provider or self.alibaba_api_application()]
            self._db.set_runtime_secret("credentials:alibaba", record_id, state)
            return state

    def order_notification_token(self, platform: str) -> str:
        from erp_web.schemas.orders import PLATFORMS

        if platform not in PLATFORMS:
            raise ValueError("不支持的订单通知平台")
        return self._db.set_runtime_secret("order_notifications", "token:" + platform,
                                           secrets.token_urlsafe(32), only_if_missing=True)

    def order_notification_public_url(self) -> str:
        return self._db.runtime_secret("order_notifications", "public_url", "")

    def save_order_notification_public_url(self, value: str) -> None:
        self._db.set_runtime_secret("order_notifications", "public_url", value)

    # -- app config -----------------------------------------------------------
    def default_app_config(self) -> dict[str, Any]:
        return app_config_runtime.default_app_config()

    def normalize_app_config(self, config: dict[str, Any]) -> dict[str, Any]:
        return app_config_runtime.normalize_app_config(config)

    def load_app_config(self) -> dict[str, Any]:
        with self._save_lock:
            config = self._load_app_config_unlocked()
            if self.shared_config is not self:
                shared = self.shared_config.load_app_config()
                config["forbidden_categories"] = shared["forbidden_categories"]
                config["pricing_defaults"].update({key: shared["pricing_defaults"][key] for key in EXCHANGE_RATE_FIELDS})
                config["image_hosting"] = deepcopy(shared["image_hosting"])
            if self.managed_models is not None:
                stored = {row["id"]: row for row in config["ai_models"]}
                system_rows = []
                for template in self.managed_models:
                    row = stored.pop(template["id"], {})
                    system_rows.append({**template, **row, **{
                        field: template[field] for field in ai_model_config.SYSTEM_CONNECTION_FIELDS
                    }})
                for row in stored.values():
                    template = ai_model_config.system_template(row, self.managed_models)
                    if template:
                        row.update({field: template[field] for field in ai_model_config.SYSTEM_CONNECTION_FIELDS})
                config["ai_models"] = [*system_rows, *stored.values()]
            config["ai_models"] = ai_model_config.ensure_fixed_canvas_model(
                config["ai_models"],
                canvas_url=self.gemini_canvas_url(),
            )
            return config

    def check_system_models(self, models) -> list[dict]:
        """验证整表保存包含每条系统模型，桌面和网页共用此规则。"""
        required = {row["id"] for row in self.managed_models or ()}
        result = []
        seen = set()
        for row in models if isinstance(models, list) else ():
            if not isinstance(row, dict):
                raise ValueError("模型配置必须是对象。")
            model_id = str(row.get("id") or "").strip()
            if model_id and model_id in seen:
                raise ai_model_config.SystemModelError("不能重复使用模型 ID。")
            seen.add(model_id)
            template = ai_model_config.system_template(row, self.managed_models)
            if template:
                row = ai_model_config.system_model_input(row, template)
            elif row.get("system_managed") or row.get("api_key_env") == ai_model_config.MANAGED_KEY_SOURCE:
                raise ai_model_config.SystemModelError("个人模型不能使用系统模型凭据。")
            result.append(row)
        if not required.issubset(seen):
            raise ai_model_config.SystemModelError("不能删除系统模型。")
        return result

    def _load_app_config_unlocked(self) -> dict[str, Any]:
        if self._app_config_path.exists():
            try:
                raw = json.loads(
                    self._app_config_path.read_text(encoding="utf-8")
                )
            except (OSError, UnicodeError, json.JSONDecodeError) as exc:
                raise RuntimeError(
                    f"{self._app_config_path.name} 不是有效的当前 JSON 配置"
                ) from exc
        else:
            raw = self.default_app_config()
        normalized = self.normalize_app_config(raw)
        static_config, file_secrets = _split_app_runtime_secrets(normalized)
        if file_secrets:
            raise RuntimeError(
                f"{self._app_config_path.name} 含有非空明文秘密字段；"
                "当前格式要求秘密仅存 SQLite runtime_secrets"
            )
        stored_secrets = self._db.load_runtime_secrets(
            _APP_RUNTIME_SECRET_NAMESPACE
        )
        if not self._app_config_path.exists():
            write_json(self._app_config_path, static_config)
        runtime = _apply_app_runtime_secrets(static_config, stored_secrets)
        normalized_runtime = self.normalize_app_config(runtime)
        _, canonical_secrets = _split_app_runtime_secrets(
            normalized_runtime
        )
        # 只读打开旧配置时不删除原有授权。下次保存时凭据随退役配置段一起移除。
        retired = app_config_runtime.RETIRED_APP_CONFIG_SECTIONS.intersection(raw)
        if retired:
            canonical_secrets.update({
                path: value for path, value in stored_secrets.items()
                if json.loads(path)[0] in retired
            })
        if canonical_secrets != stored_secrets:
            self._db.replace_runtime_secrets(
                _APP_RUNTIME_SECRET_NAMESPACE,
                canonical_secrets,
            )
        return normalized_runtime

    def save_app_config(
        self,
        config: dict[str, Any],
        *,
        approval_mode: AiToolApprovalMode | None = None,
        sku_strategy_default: AiSkuStrategyDefault | None = None,
    ) -> None:
        with self._save_lock:
            # 普通设置保存可能持有旧快照；审批偏好与默认经营策略只通过专用受信入口更新。
            config = {
                **config,
                "ai_tool_approval_mode": (
                    self.ai_tool_approval_mode() if approval_mode is None
                    else normalize_ai_tool_approval_mode(approval_mode)
                ),
                "ai_sku_strategy_default": (
                    self.ai_sku_strategy_default() if sku_strategy_default is None
                    else normalize_ai_sku_strategy_default(sku_strategy_default)
                ),
            }
            if self.managed_models is not None:
                config["ai_models"] = self.check_system_models(config.get("ai_models"))
            if isinstance(config.get("ai_models"), list):
                # 管理员共享的 Gemini Canvas 项目地址只保存在根库，不落盘到个人 app_config.json。
                config["ai_models"] = [
                    {key: value for key, value in row.items() if key != "canvas_url"}
                    if isinstance(row, dict) and "canvas_url" in row
                    else row
                    for row in config["ai_models"]
                ]
            if self.shared_config is not self:
                defaults = self.default_app_config()
                config["forbidden_categories"] = defaults["forbidden_categories"]
                config["pricing_defaults"] = {**config.get("pricing_defaults", {}),
                                              **{key: defaults["pricing_defaults"][key] for key in EXCHANGE_RATE_FIELDS}}
                config["image_hosting"] = defaults["image_hosting"]
            config = self.normalize_app_config(config)
            hosting = config["image_hosting"]
            if hosting["default_profile_id"]:
                require_ready(next(item for item in hosting["profiles"] if item["id"] == hosting["default_profile_id"]))
            static_config, secrets = _split_app_runtime_secrets(config)
            previous_secrets = self._db.load_runtime_secrets(
                _APP_RUNTIME_SECRET_NAMESPACE
            )
            try:
                self._db.replace_runtime_secrets(
                    _APP_RUNTIME_SECRET_NAMESPACE,
                    secrets,
                )
                write_json(self._app_config_path, static_config)
            except BaseException:
                self._db.replace_runtime_secrets(
                    _APP_RUNTIME_SECRET_NAMESPACE,
                    previous_secrets,
                )
                raise

    def ai_tool_approval_mode(self) -> AiToolApprovalMode:
        """审批时读取最新偏好，避免长运行继续沿用已撤回的完全授权。"""
        with self._save_lock:
            return normalize_ai_tool_approval_mode(self.load_app_config()["ai_tool_approval_mode"])

    def ai_sku_strategy_default(self) -> AiSkuStrategyDefault:
        """读取当前账号的默认经营策略偏好。"""
        with self._save_lock:
            return normalize_ai_sku_strategy_default(self.load_app_config().get("ai_sku_strategy_default"))

    def system_settings(self) -> dict:
        return self.load_app_config()["system_settings"]

    def user_agents(self) -> dict:
        from erp_web.services.user_agents import read_user_agents
        return read_user_agents(self._app_dir)

    def save_user_agents(self, body: dict) -> dict:
        from erp_web.schemas.agent_instructions import UserAgentsSaveRequest
        from erp_web.services.user_agents import save_user_agents
        request = UserAgentsSaveRequest.model_validate(body)
        with self._save_lock:
            return save_user_agents(self._app_dir, **request.model_dump())

    def forbidden_categories(self) -> dict:
        return self.load_app_config()["forbidden_categories"]

    def save_forbidden_categories(self, settings: dict) -> dict:
        from erp_web.schemas.forbidden_categories import ForbiddenCategoryConfiguration

        validated = ForbiddenCategoryConfiguration.model_validate(settings).model_dump()
        with self._save_lock:
            config = self.load_app_config()
            self.save_app_config({**config, "forbidden_categories": validated})
        return validated

    def save_system_settings(self, settings: dict) -> dict:
        from erp_web.schemas.config import SystemSettingsRequest
        from erp_web.services.watermark_service import validate_watermark

        changes = SystemSettingsRequest.model_validate(settings).model_dump(exclude_unset=True)
        if "watermark" in changes:
            changes["watermark"] = validate_watermark(changes["watermark"])
        with self._save_lock:
            config = self.load_app_config()
            validated = {**config["system_settings"], **changes}
            self.save_app_config({**config, "system_settings": validated})
            return validated

    def image_presets_view(self, *, include_system_prompt: bool = True) -> dict:
        from erp_web.services.image_preset_service import list_image_presets
        return list_image_presets(self.load_app_config(), include_system_prompt=include_system_prompt)

    def save_image_presets(self, payload: dict) -> dict:
        from erp_web.schemas.image_presets import ImagePresetsConfiguration
        from erp_web.services.image_preset_service import list_image_presets

        validated = ImagePresetsConfiguration.model_validate(payload).model_dump()
        with self._save_lock:
            config = self.load_app_config()
            merged = {**config, "image_presets": validated}
            self.save_app_config(merged)
            return list_image_presets(merged, include_system_prompt=True)

    def save_ai_tool_approval_mode(self, mode: AiToolApprovalMode) -> AiToolApprovalMode:
        """在同一配置锁内更新单项，保留模型与店铺等其他配置。"""
        with self._save_lock:
            config = self.load_app_config()
            self.save_app_config(config, approval_mode=mode)
            return self.ai_tool_approval_mode()

    def save_ai_sku_strategy_default(self, value: Any) -> AiSkuStrategyDefault:
        """在同一配置锁内更新账号默认经营策略，保留模型、审批模式与店铺等其他配置。"""
        normalized = normalize_ai_sku_strategy_default(value)
        with self._save_lock:
            config = self.load_app_config()
            self.save_app_config(config, sku_strategy_default=normalized)
            return self.ai_sku_strategy_default()

    def save_global_chat_preferences(
        self,
        *,
        model_id: Any = _UNSET,
        effort: Any = _UNSET,
    ) -> dict[str, Any]:
        """在同一配置锁内原子切换全局 AI 对话模型或思考深度，保留其余配置。"""
        if model_id is _UNSET and effort is _UNSET:
            raise ValueError("请至少提供 model_id 或 effort。")
        with self._save_lock:
            config = self.load_app_config()
            models = ai_model_config.normalize_ai_models(config.get("ai_models"))
            bindings = ai_model_config.normalize_ai_use_case_bindings(
                config.get("ai_use_case_bindings")
            )
            chat_binding = deepcopy(bindings.get("global.chat") or {})
            reasoning_reset = False

            if model_id is not _UNSET:
                if not isinstance(model_id, str):
                    raise ValueError("model_id 必须是字符串。")
                target_id = model_id.strip()
                if target_id:
                    target_model = next(
                        (row for row in models if str(row.get("id") or "") == target_id),
                        None,
                    )
                    if target_model is None or not target_model.get("enabled", True):
                        raise ValueError(f"AI 模型不存在或未启用：{target_id}")
                    label = str(target_model.get("name") or target_id).strip()
                    if (
                        target_model.get("canvas_managed")
                        or ai_model_config.model_connection_type(target_model)
                        != ai_model_config.CONNECTION_TYPE_API
                    ):
                        raise ValueError(
                            f"AI 模型「{label}」不是 API 模型，不能用于全局 AI 对话。"
                        )
                    required = ai_model_config.ai_use_case_required_capabilities("global.chat")
                    missing = ai_model_config.missing_model_capabilities(target_model, required)
                    if missing:
                        raise ValueError(
                            f"AI 模型「{label}」不满足能力要求，缺少："
                            f"{ai_model_config._format_capability_names(missing)}"
                        )
                    chat_binding["model_id"] = target_id
                else:
                    chat_binding.pop("model_id", None)

            candidate_bindings = dict(bindings)
            if chat_binding:
                candidate_bindings["global.chat"] = chat_binding
            else:
                candidate_bindings.pop("global.chat", None)
            candidate_config = {**config, "ai_use_case_bindings": candidate_bindings}
            try:
                resolved_model = ai_model_config.resolve_ai_model(
                    candidate_config,
                    "global.chat",
                )
            except RuntimeError as exc:
                raise ValueError(str(exc)) from None
            if (
                ai_model_config.model_connection_type(resolved_model)
                != ai_model_config.CONNECTION_TYPE_API
            ):
                raise ValueError("全局 AI 对话需要 API 模型，请在模型设置中调整绑定。")

            if effort is not _UNSET:
                target_reasoning = ai_generation_settings.normalize_chat_effort_to_reasoning(
                    effort
                )
                validated_reasoning = ai_generation_settings.validate_reasoning_for_model(
                    resolved_model,
                    target_reasoning,
                )
                generation = dict(chat_binding.get("generation") or {})
                if validated_reasoning is None:
                    generation.pop("reasoning", None)
                else:
                    generation["reasoning"] = validated_reasoning
                if generation:
                    chat_binding["generation"] = generation
                else:
                    chat_binding.pop("generation", None)
            elif model_id is not _UNSET:
                generation = dict(chat_binding.get("generation") or {})
                existing_reasoning = generation.get("reasoning")
                if isinstance(existing_reasoning, dict) and existing_reasoning:
                    try:
                        ai_generation_settings.validate_reasoning_for_model(
                            resolved_model,
                            existing_reasoning,
                        )
                    except ValueError:
                        generation.pop("reasoning", None)
                        if generation:
                            chat_binding["generation"] = generation
                        else:
                            chat_binding.pop("generation", None)
                        reasoning_reset = True

            if chat_binding:
                candidate_bindings["global.chat"] = chat_binding
            else:
                candidate_bindings.pop("global.chat", None)
            merged = {**config, "ai_use_case_bindings": candidate_bindings}
            self.save_app_config(merged)
            saved = self.load_app_config()
            saved_models = ai_model_config.normalize_ai_models(saved.get("ai_models"))
            saved_bindings = ai_model_config.normalize_ai_use_case_bindings(
                saved.get("ai_use_case_bindings")
            )
            saved_resolved = ai_model_config.resolve_ai_model(saved, "global.chat")
            return {
                "chat_binding": dict(saved_bindings.get("global.chat") or {}),
                "resolved_model": saved_resolved,
                "reasoning_reset": reasoning_reset,
                "models": saved_models,
                "bindings": saved_bindings,
                "app_config": saved,
            }

    def _merge_client_ai_config(self, current, incoming):
        if self.managed_models is not None and "ai_models" in incoming:
            incoming = {**incoming, "ai_models": self.check_system_models(incoming["ai_models"])}
            previous = {row["id"]: row for row in current.get("ai_models", [])}
            for row in incoming["ai_models"]:
                stored = previous.get(str(row.get("id") or "").strip())
                if stored and ai_model_config.added_system_model(stored) != ai_model_config.added_system_model(row):
                    raise ai_model_config.SystemModelError("不能更换现有模型的托管类型。")
                source = previous.get(str(row.get("copy_source_id") or "").strip())
                if source and source.get("api_key_env") == ai_model_config.MANAGED_KEY_SOURCE:
                    raise ai_model_config.SystemModelError("不能复制系统模型的托管连接。")
        if isinstance(incoming.get("ai_models"), list):
            incoming = {
                **incoming,
                "ai_models": [
                    {key: value for key, value in row.items() if key != "canvas_url"}
                    if isinstance(row, dict) and "canvas_url" in row
                    else row
                    for row in incoming["ai_models"]
                ],
            }
        desktop_connected = bool(current_desktop_connection())
        if desktop_connected and "ai_models" in incoming and isinstance(incoming.get("ai_models"), list):
            current_canvas = next((row for row in current.get("ai_models", []) if row.get("canvas_managed")), None)
            if current_canvas is not None:
                canvas_id = str(current_canvas.get("id") or ai_model_config.CANVAS_FIXED_MODEL_ID)
                matched = [row for row in incoming["ai_models"] if isinstance(row, dict) and str(row.get("id") or "").strip() == canvas_id]
                if not matched:
                    raise ai_model_config.SystemModelError("不能删除内置的 Gemini Canvas 模型。")
                if len(matched) > 1:
                    raise ai_model_config.SystemModelError("不能重复使用内置的 Gemini Canvas 模型 ID。")
                target = matched[0]
                if (
                    str(target.get("connection_type") or "").strip().lower() != ai_model_config.CONNECTION_TYPE_BROWSER
                    or not ai_model_config.is_canvas_model(target)
                ):
                    raise ai_model_config.SystemModelError("内置 Gemini Canvas 模型的接入方式和服务商不可修改。")
                incoming = {
                    **incoming,
                    "ai_models": [
                        {**row, "canvas_managed": True, "capabilities": [ai_model_config.CAP_IMAGE_EDIT]}
                        if isinstance(row, dict) and str(row.get("id") or "").strip() == canvas_id
                        else row
                        for row in incoming["ai_models"]
                    ],
                }
        merged = merge_ai_config(self._app_dir, current, incoming, preserve_local_models=not desktop_connected)
        if isinstance(incoming.get("ai_use_case_bindings"), dict):
            previous = ai_model_config.normalize_ai_use_case_bindings(current.get("ai_use_case_bindings"))
            for use_case, binding in merged["ai_use_case_bindings"].items():
                model_id = binding.get("model_id")
                if model_id and model_id != previous.get(use_case, {}).get("model_id"):
                    require_model_platform(merged, use_case)
        return merged

    def save_client_app_config(self, incoming, *, ai_only=False):
        current = self.load_app_config()
        if "image_hosting" in incoming:
            raise RequestValidationError("图片托管由管理员在共享设置中维护。", status_code=403)
        pricing = incoming.get("pricing_defaults", {})
        if not isinstance(pricing, dict):
            raise RequestValidationError("汇率配置必须为对象。")
        for key in EXCHANGE_RATE_FIELDS:
            if key in pricing and str(pricing[key]) != str(current["pricing_defaults"][key]):
                raise RequestValidationError("汇率 API 由管理员在共享设置中维护。", status_code=403)
        merged = self._merge_client_ai_config(current, incoming) if ai_only else self.merge_app_config_fields(current, incoming)
        # 本机配置指纹可能需要网络往返；只在最终比较和写入期间持有配置锁。
        with self._save_lock:
            if self.load_app_config() != current:
                raise RequestValidationError("设置已由其他操作更新，请刷新后重试。", status_code=409, error_code="APP_CONFIG_CHANGED")
            self.save_app_config(merged)
        return merged

    def merge_app_config_fields(
        self,
        current: dict[str, Any] | None,
        incoming: dict[str, Any] | None,
    ) -> dict[str, Any]:
        """Whitelist merge for client-supplied appConfig payloads (no mass assignment).

        Only known top-level app-config keys are accepted; nested dict sections
        (e.g. 1688_api / ai_use_case_bindings) are shallow-merged so a
        partial update does not wipe sibling fields. Unknown keys are ignored with
        a warning.
        """
        merged = deepcopy(current if isinstance(current, dict) else self.default_app_config())
        incoming = incoming if isinstance(incoming, dict) else {}
        if "ai_use_case_prompts" in incoming:
            raise RequestValidationError("功能提示词由系统维护，不能通过用户配置修改。请刷新页面。",
                                         status_code=403, error_code="SYSTEM_PROMPT_READ_ONLY")
        allowed_keys = set(self.default_app_config()) | set(app_config_runtime.PRESERVED_APP_CONFIG_KEYS)
        for key, value in incoming.items():
            if key in {"ai_models", "ai_use_case_bindings"}:
                continue
            if key in {"1688_api", "system_settings", "pricing_templates", "yandex_warehouses", "forbidden_categories", "image_hosting", "image_presets"}:
                # 专用入口维护这些配置，避免授权页的旧快照覆盖最新设置。
                continue
            if key not in allowed_keys:
                logger.warning("merge_app_config_fields 忽略未知 appConfig 顶层键: %s", key)
                continue
            section = merged.get(key)
            if isinstance(value, dict) and isinstance(section, dict):
                for field, field_value in value.items():
                    existing = section.get(field)
                    if (
                        str(existing or "").strip()
                        and mask_nested_config(existing, field) == field_value
                    ):
                        continue
                    section[field] = deepcopy(field_value)
            else:
                merged[key] = deepcopy(value)
        ai_changes = {key: incoming[key] for key in ("ai_models", "ai_use_case_bindings") if key in incoming}
        if isinstance(ai_changes.get("ai_use_case_bindings"), dict):
            ai_changes["ai_use_case_bindings"] = {**(current or {}).get("ai_use_case_bindings", {}), **ai_changes["ai_use_case_bindings"]}
        if ai_changes:
            merged = self._merge_client_ai_config(merged, ai_changes)
        return merged

    def save_yandex_warehouse_catalog(self, value: dict) -> None:
        catalog = YandexWarehouseCatalog.model_validate(value).model_dump()
        with self._save_lock:
            config = self.load_app_config()
            config['yandex_warehouses']['catalog'] = catalog
            self.save_app_config(config)

    def save_yandex_warehouse_bindings(self, incoming: dict) -> None:
        request = SaveYandexWarehouses.model_validate(incoming)
        with self._save_lock:
            store = self.load_store_config().get('yandex', {})
            if any(str(store.get(key) or '') != getattr(request, key) for key in ('business_id', 'campaign_id')):
                raise ValueError('Yandex 店铺已变化，请刷新后重新配置')
            config = self.load_app_config()
            accounts = config['yandex_warehouses']['accounts']
            key = account_key(request.model_dump())
            current = accounts.get(key, {'revision': 0})
            if current['revision'] != request.revision:
                raise ValueError('发布仓库物流配置已更新，请刷新后重试')
            accounts[key] = {'revision': request.revision + 1, 'bindings': [item.model_dump() for item in request.bindings]}
            self.save_app_config(config)

    def mutate_pricing_template(self, operation: str, incoming: dict) -> dict:
        """在同一配置短锁内修改模板，避免覆盖其他模板或应用设置。"""
        with self._save_lock:
            config = self.load_app_config()
            settings = config["pricing_templates"]
            identity = str(incoming.get("id") or "")
            saved = next((item for item in settings["items"] if item["id"] == identity), None)
            if operation == "save":
                request = SavePricingTemplate.model_validate(incoming)
                if identity and saved is None:
                    raise ValueError("核价模板不存在，请刷新列表")
                identity = identity or uuid4().hex
                template = {"id": identity, "name": request.name,
                            "parameters": request.parameters.model_dump(exclude_none=True),
                            "updated_at": datetime.now(timezone.utc).isoformat()}
                for target in template["parameters"]["targets"].values():
                    if target["shipping_quote_mode"] == "auto":
                        target["shipping_amount"] = 0
                    if target["pricing_mode"] != "manual":
                        target.pop("manual_price", None)
                settings["items"] = [template if item["id"] == identity else item for item in settings["items"]] if saved else [*settings["items"], template]
                if request.set_default:
                    settings["default_template_id"] = identity
                elif settings["default_template_id"] == identity:
                    settings["default_template_id"] = ""
            elif operation == "default":
                if identity and saved is None:
                    raise ValueError("核价模板不存在，请刷新列表")
                settings["default_template_id"] = identity
            elif operation == "delete":
                if saved is None:
                    raise ValueError("核价模板不存在，请刷新列表")
                settings["items"] = [item for item in settings["items"] if item["id"] != identity]
                if settings["default_template_id"] == identity:
                    settings["default_template_id"] = ""
            else:
                raise ValueError("不支持的核价模板操作")
            self.save_app_config(config)
            return {**deepcopy(settings), "saved_id": identity}

    def save_image_hosting_profile(self, incoming: dict) -> str:
        owner = self.shared_config
        with owner._save_lock:
            config = owner.load_app_config()
            hosting = config["image_hosting"]
            identity = str(incoming.get("id") or "")
            saved = next((item for item in hosting["profiles"] if item["id"] == identity), None)
            if identity and saved is None:
                raise ImageHostingError("IMAGE_HOSTING_CONFIG_INVALID", "托管配置不存在，请刷新列表")
            profile = merge_profile(saved, incoming)
            hosting["profiles"] = [profile if item["id"] == identity else item for item in hosting["profiles"]] if saved else [*hosting["profiles"], profile]
            owner.save_app_config(config)
            return profile["id"]

    def set_image_hosting_default(self, identity: str) -> None:
        owner = self.shared_config
        with owner._save_lock:
            config = owner.load_app_config()
            config["image_hosting"]["default_profile_id"] = identity
            owner.save_app_config(config)

    def delete_image_hosting_profile(self, identity: str) -> None:
        owner = self.shared_config
        with owner._save_lock:
            config = owner.load_app_config()
            hosting = config["image_hosting"]
            if identity == hosting["default_profile_id"]:
                raise ImageHostingError("IMAGE_HOSTING_CONFIG_INVALID", "请先解除或切换默认配置，再删除")
            if not any(item["id"] == identity for item in hosting["profiles"]):
                raise ImageHostingError("IMAGE_HOSTING_CONFIG_INVALID", "托管配置不存在")
            hosting["profiles"] = [item for item in hosting["profiles"] if item["id"] != identity]
            owner.save_app_config(config)
            tests = owner._db.load_runtime_secrets("image_hosting_tests")
            tests.pop(identity, None)
            owner._db.replace_runtime_secrets("image_hosting_tests", tests)

    def image_hosting_test_profile(self, incoming: dict) -> dict:
        owner = self.shared_config
        with owner._save_lock:
            identity = str(incoming.get("id") or "")
            saved = next((item for item in owner.load_app_config()["image_hosting"]["profiles"] if item["id"] == identity), None)
            if identity and saved is None:
                raise ImageHostingError("IMAGE_HOSTING_CONFIG_INVALID", "托管配置不存在")
            return require_ready(merge_profile(saved, incoming))

    def record_image_hosting_test(self, result: dict) -> None:
        owner = self.shared_config
        with owner._save_lock:
            identity = result["profile_id"]
            saved = next((item for item in owner.load_app_config()["image_hosting"]["profiles"] if item["id"] == identity), None)
            if saved and config_version(saved) == result["config_version"]:
                tests = owner._db.load_runtime_secrets("image_hosting_tests")
                tests[identity] = result
                owner._db.replace_runtime_secrets("image_hosting_tests", tests)

    def public_image_hosting(self) -> dict:
        owner = self.shared_config
        is_owner = owner is self
        with owner._save_lock:
            hosting = owner.load_app_config()["image_hosting"]
            tests = owner._db.load_runtime_secrets("image_hosting_tests")
            default_id = str(hosting.get("default_profile_id") or "")
            profiles = []
            for profile in hosting["profiles"]:
                if not is_owner and profile["id"] != default_id:
                    continue
                version = config_version(profile)
                test = tests.get(profile["id"])
                valid_test = test if test and test.get("config_version") == version else None
                if is_owner:
                    public = {key: value for key, value in profile.items() if key not in {"access_key_id", "secret_access_key"}}
                    public.update({key + "_configured": bool(profile.get(key)) for key in ("access_key_id", "secret_access_key")})
                    public["config_version"] = version
                    public["last_test"] = valid_test
                else:
                    # 普通账号只读共享默认目标公开状态，不暴露管理员 S3 端点、桶名、前缀或备选配置。
                    public = {
                        "id": profile["id"],
                        "name": profile["name"],
                        "type": profile["type"],
                        "public_base_url": profile["public_base_url"],
                        "access_key_id_configured": bool(profile.get("access_key_id")),
                        "secret_access_key_configured": bool(profile.get("secret_access_key")),
                        "last_test": (
                            {key: valid_test[key] for key in ("checked_at", "upload_ok", "upload_attempted",
                                                              "public_access_ok", "public_access_attempted",
                                                              "error_code", "message")
                             if key in valid_test}
                            if valid_test else None
                        ),
                    }
                profiles.append(public)
            return {"default_profile_id": default_id, "profiles": profiles}

    # -- store config -----------------------------------------------------------

    def default_store_config(self) -> dict[str, Any]:
        return publisher.load_store_config(self._store_config_path.with_name("__default_store_config__.json"))

    def load_store_config(self) -> dict[str, Any]:
        """Compose the runtime store config: static file + store_auth table.

        读侧唯一入口：所有取 access_token / api_key / app_secret 的调用方拿到的
        值均来自 store_auth 表；文件只贡献 site_id、listing 等静态项。
        """
        file_config = publisher.load_store_config(self._store_config_path)
        violations = _non_empty_db_owned_store_fields(file_config)
        if violations:
            raise RuntimeError(
                f"{self._store_config_path.name} 含有已退役的文件凭据或"
                "授权状态字段："
                + ", ".join(violations)
                + "；当前格式要求这些值仅存 SQLite store_auth"
            )
        static_config = _strip_db_owned_store_fields(file_config)
        raw = static_config
        db_records = self._db.list_store_auth()
        for platform in _STORE_AUTH_PLATFORMS:
            record = db_records.get(platform)
            if not record:
                continue
            section = raw.setdefault(platform, {})
            if not isinstance(section, dict):
                section = {}
                raw[platform] = section
            for key, value in record["credentials"].items():
                if str(value if value is not None else "").strip():
                    section[key] = value
            for key, value in record["auth_detail"].items():
                section[key] = value
            if record["auth_status"]:
                section["auth_status"] = record["auth_status"]
            if record["checked_at"]:
                section["auth_checked_at"] = record["checked_at"]
        return self.normalize_store_config(raw)

    def merge_store_config_fields(
        self,
        base: dict[str, Any] | None,
        updates: dict[str, Any] | None,
        *,
        preserve_empty_sensitive: bool = True,
    ) -> dict[str, Any]:
        merged = deepcopy(base if isinstance(base, dict) else self.default_store_config())
        updates = updates if isinstance(updates, dict) else {}
        for section_key, section_updates in updates.items():
            if not isinstance(section_updates, dict):
                merged[section_key] = deepcopy(section_updates)
                continue
            section = merged.setdefault(section_key, {})
            if not isinstance(section, dict):
                section = {}
                merged[section_key] = section
            for field, value in section_updates.items():
                if (
                    preserve_empty_sensitive
                    and field in _STORE_SENSITIVE_FIELDS
                    and str(section.get(field) or "").strip()
                    and (
                        value in (None, "")
                        or mask_nested_config(section.get(field), field) == value
                    )
                ):
                    continue
                section[field] = deepcopy(value)
            if section_key == "mercadolibre":
                _sync_mercadolibre_secret_aliases(section)
        return merged

    def normalize_store_config(self, config: dict[str, Any] | None) -> dict[str, Any]:
        normalized = self.merge_store_config_fields(self.default_store_config(), config, preserve_empty_sensitive=False)
        ml = normalized.get("mercadolibre") if isinstance(normalized.get("mercadolibre"), dict) else {}
        if isinstance(ml, dict) and not str(ml.get("code_verifier") or "").strip():
            ml.pop("code_verifier", None)
        return normalized

    def update_store_config_fields(self, platform: str, fields: dict[str, Any], *, preserve_empty_sensitive: bool = True) -> dict[str, Any]:
        platform = str(platform or "").strip().lower()
        # 方法会读改写完整 store config；即使目标是其他
        # 平台，也不能用锁外读到的旧 ML token 覆盖并发刷新。
        with MERCADOLIBRE_AUTH_LOCK:
            config = self.load_store_config()
            updated = self.merge_store_config_fields(config, {platform: fields}, preserve_empty_sensitive=preserve_empty_sensitive)
            self.save_store_config(updated)
            return updated

    def _invalidate_auth_on_identity_change(
        self,
        config: dict[str, Any],
        *,
        preserve_empty_sensitive: bool,
    ) -> None:
        """凭据或稳定店铺身份变化时原子清除旧授权能力、币种态与成功态。

        对所有注册平台：真实凭据（token、Client ID、Campaign ID 等）任一变化
        时，在同一次保存中清除旧授权明细（含发布币种 ready 状态），并把状态
        置为“已保存，未测试”。这样即使保存后、重新测试前进程退出，新凭据/新
        Campaign ID 也不会继承旧店铺的授权证明或旧币种可信状态。
        """

        stored_config: dict[str, Any] | None = None
        for spec in MARKETPLACE_SPECS:
            platform = spec.key
            section = config.get(platform)
            if not isinstance(section, dict):
                continue
            if stored_config is None:
                try:
                    stored_config = self.load_store_config()
                except RuntimeError:
                    stored_config = {}
            stored_section = stored_config.get(platform)
            stored_section = (
                stored_section if isinstance(stored_section, dict) else {}
            )
            # 只比较用户可输入的凭据字段；business_id 等在线派生身份由
            # tester 写回，不参与保存时的身份切换判定。部分提交时，未出现
            # 在入参中的字段视为保留原值，不构成身份切换。
            identity_fields = tuple(spec.credential_fields)
            stored_identity_present = any(
                str(stored_section.get(field.key) or "").strip()
                for field in identity_fields
            )
            if not stored_identity_present:
                # 首次保存没有可继承的旧授权/币种状态，无需失效处理。
                continue
            changed = False
            for field in identity_fields:
                if field.key not in section:
                    continue
                incoming_value = section.get(field.key)
                stored_value = stored_section.get(field.key)
                if (
                    (field.secret or field.key in _STORE_SENSITIVE_FIELDS)
                    and preserve_empty_sensitive
                    and str(stored_value or "").strip()
                    and (
                        incoming_value in (None, "")
                        or mask_nested_config(stored_value, field.key)
                        == incoming_value
                    )
                ):
                    # 空值或脱敏回显视为保留原秘密，不构成身份切换。
                    continue
                if str(
                    incoming_value if incoming_value is not None else ""
                ) != str(stored_value if stored_value is not None else ""):
                    changed = True
                    break
            if not changed:
                continue
            for field_name in _STORE_AUTH_DETAIL_FIELDS:
                section[field_name] = ""
            section["allowed_currencies"] = []
            section["marketplace_bindings"] = []
            section["auth_status"] = "已保存，未测试"
            section["auth_checked_at"] = ""

    def _save_store_auth_sections(self, config: dict[str, Any], *, preserve_empty_sensitive: bool) -> None:
        """Route secrets and dynamic auth state of each platform into store_auth."""
        for platform in _STORE_AUTH_PLATFORMS:
            section = config.get(platform)
            if not isinstance(section, dict):
                continue
            if platform == "mercadolibre":
                _sync_mercadolibre_secret_aliases(section)
            credentials = {key: section[key] for key in _STORE_CREDENTIAL_FIELDS if key in section}
            auth_detail = {key: section[key] for key in _STORE_AUTH_DETAIL_FIELDS if key in section}
            auth_status = section.get("auth_status") if "auth_status" in section else None
            checked_at = section.get("auth_checked_at") if "auth_checked_at" in section else None
            if not credentials and not auth_detail and auth_status is None and checked_at is None:
                continue
            self._db.update_store_auth(
                platform,
                credentials=credentials if credentials else None,
                replace_credentials=not preserve_empty_sensitive,
                auth_status=None if auth_status is None else str(auth_status),
                auth_detail=auth_detail if auth_detail else None,
                checked_at=None if checked_at is None else str(checked_at),
            )

    def commit_mercadolibre_oauth_credentials(
        self,
        section: dict[str, Any],
        *,
        oauth_user_id: str = "",
        consume_code_verifier: bool = False,
    ) -> None:
        """在 SQLite 中原子提交已被远端轮换的 OAuth 凭据。

        Mercado Libre 的 refresh token 为单次凭据。远端成功后必须
        先将新 token 落入数据库，不能与非敏感静态 JSON 文件写入绑在
        同一个可回滚操作中。身份、币种和发布能力会在第二阶段
        重新发现，因此本次提交同时清除旧派生状态。
        """

        incoming = dict(section) if isinstance(section, dict) else {}
        _sync_mercadolibre_secret_aliases(incoming)
        credentials = {
            key: incoming[key]
            for key in _STORE_CREDENTIAL_FIELDS
            if key in incoming
        }
        if consume_code_verifier:
            credentials.pop("code_verifier", None)
            for key in _MERCADOLIBRE_DERIVED_CREDENTIAL_FIELDS:
                credentials.pop(key, None)
        normalized_user_id = str(oauth_user_id or "").strip()
        if normalized_user_id:
            credentials["user_id"] = normalized_user_id

        auth_detail: dict[str, Any] = {
            key: "" for key in _STORE_AUTH_DETAIL_FIELDS
        }
        auth_detail["allowed_currencies"] = []
        auth_detail["marketplace_bindings"] = []
        with MERCADOLIBRE_AUTH_LOCK, self._save_lock:
            self._db.update_store_auth(
                "mercadolibre",
                credentials=credentials,
                replace_credentials=True,
                auth_status="已保存，未测试",
                auth_detail=auth_detail,
                checked_at="",
            )

    def save_store_config(self, config: dict[str, Any], *, preserve_empty_sensitive: bool = True) -> None:
        config = config if isinstance(config, dict) else {}
        write_lock = (
            MERCADOLIBRE_AUTH_LOCK
            if isinstance(config.get("mercadolibre"), dict)
            else nullcontext()
        )
        with write_lock, self._save_lock:
            previous_auth = self._db.list_store_auth()
            try:
                self._invalidate_auth_on_identity_change(
                    config,
                    preserve_empty_sensitive=preserve_empty_sensitive,
                )
                self._save_store_auth_sections(
                    config,
                    preserve_empty_sensitive=preserve_empty_sensitive,
                )
                self._store_config_path.parent.mkdir(
                    parents=True,
                    exist_ok=True,
                )
                static_config = _strip_db_owned_store_fields(config)
                if preserve_empty_sensitive:
                    existing = (
                        publisher.load_store_config(
                            self._store_config_path
                        )
                        if self._store_config_path.exists()
                        else self.default_store_config()
                    )
                    merged = self.merge_store_config_fields(
                        _strip_db_owned_store_fields(existing),
                        static_config,
                        preserve_empty_sensitive=True,
                    )
                else:
                    merged = self.normalize_store_config(static_config)
                publisher.save_store_config(
                    self._store_config_path,
                    _strip_db_owned_store_fields(merged),
                )
            except BaseException:
                self._db.replace_store_auth_snapshot(previous_auth)
                raise

    def clear_store_auth(self, platform: str) -> dict[str, Any]:
        """Clear credentials/auth state without deleting non-sensitive settings."""

        platform = str(platform or "").strip().lower()
        if marketplace_spec(platform) is None:
            raise ValueError(f"未注册的平台：{platform or '(空)'}")
        write_lock = (
            MERCADOLIBRE_AUTH_LOCK
            if platform == "mercadolibre"
            else nullcontext()
        )
        with write_lock:
            self._db.delete_store_auth(platform)
            return self.load_store_config()

    def mercadolibre_auth_checklist(self, config: dict[str, Any] | None = None) -> dict[str, Any]:
        ml = config if isinstance(config, dict) else self.load_store_config().get("mercadolibre", {})
        app_id = str(ml.get("app_id") or ml.get("client_id") or "").strip()
        app_secret = str(ml.get("app_secret") or ml.get("client_secret") or "").strip()
        redirect_uri = str(ml.get("redirect_uri") or "").strip()
        site_id = str(ml.get("site_id") or "CBT").strip() or "CBT"
        code_verifier = str(ml.get("code_verifier") or "").strip()
        access_token = str(ml.get("access_token") or "").strip()
        refresh_token = str(ml.get("refresh_token") or "").strip()
        missing: list[str] = []
        if not app_id:
            missing.append("APP_ID_MISSING")
        if not app_secret:
            missing.append("CLIENT_SECRET_MISSING")
        if not redirect_uri:
            missing.append("REDIRECT_URI_MISSING")
        elif not redirect_uri.lower().startswith("https://"):
            missing.append("REDIRECT_URI_MUST_BE_HTTPS")
        ready_for_auth_link = not any(code in missing for code in {"APP_ID_MISSING", "CLIENT_SECRET_MISSING", "REDIRECT_URI_MISSING", "REDIRECT_URI_MUST_BE_HTTPS"})
        token_ready = bool(access_token and refresh_token)
        if not ready_for_auth_link:
            if "APP_ID_MISSING" in missing:
                next_action = "填写 Mercado Libre Developers 里的 App ID / Client ID。"
            elif "CLIENT_SECRET_MISSING" in missing:
                next_action = "填写 Mercado Libre Developers 里的 Client Secret。"
            elif "REDIRECT_URI_MISSING" in missing:
                next_action = "填写 Redirect URI，默认可用 https://example.com/callback。"
            else:
                next_action = "Redirect URI 必须以 https:// 开头，并与 Developers 后台完全一致。"
        elif not token_ready:
            next_action = "生成授权链接，用店铺主账号浏览器打开，复制 code 回 ERP 换 token。"
        elif ml.get("listing_model") == "traditional_global_items":
            next_action = "授权配置已具备；当前账号将使用传统 CBT Global Items 模型发布。"
        else:
            next_action = "授权配置已具备。到草稿的类目/属性页实时匹配 Mercado Libre 类目，并按选中类目读取必填属性。"
        fields = [
            {"key": "app_id", "label": "App ID / Client ID", "ok": bool(app_id), "value": mask_secret(app_id) if app_id else "缺失"},
            {"key": "app_secret", "label": "Client Secret", "ok": bool(app_secret), "value": mask_secret(app_secret) if app_secret else "缺失"},
            {"key": "redirect_uri", "label": "Redirect URI", "ok": bool(redirect_uri) and redirect_uri.lower().startswith("https://"), "value": redirect_uri or "缺失"},
            {"key": "site_id", "label": "Site", "ok": bool(site_id), "value": site_id},
        ]
        if not token_ready or code_verifier:
            fields.append(
                {
                    "key": "code_verifier",
                    "label": "code_verifier",
                    "ok": bool(code_verifier),
                    "value": (
                        "已生成，等待 code 换 token"
                        if code_verifier
                        else "未生成"
                    ),
                }
            )
        fields.extend(
            [
                {"key": "access_token", "label": "Access Token", "ok": bool(access_token), "value": mask_secret(access_token) if access_token else "未保存"},
                {"key": "refresh_token", "label": "Refresh Token", "ok": bool(refresh_token), "value": mask_secret(refresh_token) if refresh_token else "未保存"},
            ]
        )
        lines = ["Mercado Libre 授权配置检查清单"]
        lines.extend([f"- {item['label']}：{'OK' if item['ok'] else '缺失/需检查'}（{item['value']}）" for item in fields])
        lines.append(f"- 下一步：{next_action}")
        return {
            "platform": "mercadolibre",
            "ready_for_auth_link": ready_for_auth_link,
            "token_ready": token_ready,
            "missing_codes": missing,
            "fields": fields,
            "next_action": next_action,
            "copy_text": "\n".join(lines),
        }


# -- pure auth-status presentation helpers -----------------------------------

# 未注册平台的兜底凭证判断键；已注册平台一律用
# ``MarketplaceSpec.credential_fields`` 判断，不再往这里追加新平台凭据。
_LEGACY_CREDENTIAL_KEYS = (
    "access_token",
    "refresh_token",
    "app_id",
    "app_secret",
    "code_verifier",
    "content_token",
    "prices_token",
    "marketplace_token",
    "stocks_token",
    "client_id",
    "api_key",
)

_DEFAULT_STORE_SECTION_CACHE: dict[str, Any] | None = None


def _default_store_section(platform: str) -> dict[str, Any]:
    """返回平台在默认 store config 中的静态字段，用于排除默认值凭证。"""

    global _DEFAULT_STORE_SECTION_CACHE
    if _DEFAULT_STORE_SECTION_CACHE is None:
        _DEFAULT_STORE_SECTION_CACHE = publisher.load_store_config(
            Path("__default_store_config_probe__.json")
        )
    section = _DEFAULT_STORE_SECTION_CACHE.get(platform)
    return section if isinstance(section, dict) else {}


def _has_registry_credentials(platform: str, store: dict[str, Any]) -> bool:
    """按注册表凭据描述符判断是否存在已保存凭证。

    与默认值相同的字段（例如 ML 的 ``site_id=CBT``）不算凭证，避免未配置
    平台永远显示“已保存，未测试”。
    """

    spec = marketplace_spec(platform)
    if spec is None:
        return any(
            str(store.get(key) or "").strip() for key in _LEGACY_CREDENTIAL_KEYS
        )
    defaults = _default_store_section(platform)
    for field in spec.credential_fields:
        value = str(store.get(field.key) or "").strip()
        if not value:
            continue
        if value == str(defaults.get(field.key) or "").strip():
            continue
        return True
    return False


def _auth_status_label(status: Any, store: dict[str, Any], has_credentials: bool = False) -> str:
    text = str(status or "").strip().lower()
    error_code = str(store.get("auth_error_code") or "").strip().lower()
    error_message = str(store.get("auth_error_message") or "").strip().lower()
    if text in {"ok", "success", "tested", "测试成功"}:
        return "测试成功"
    if text in {"failed", "error", "测试失败"}:
        if "429" in error_code or "429" in error_message or "420" in error_code or "420" in error_message or "rate" in error_code or "too many requests" in error_message or "限流" in error_message:
            return "被限流"
        if "expired" in error_code or "expired" in error_message:
            return "Token 过期"
        if "permission" in error_code or "401" in error_message or "403" in error_message or "unauthorized" in error_message:
            return "权限不足"
        return "测试失败"
    if text in {"saved", "pending", "saved_not_tested", "已保存，未测试"}:
        return "已保存，未测试"
    if has_credentials:
        return "已保存，未测试"
    return "未配置"


def auth_next_action(platform: str, status_label: str, error_code: str, error_message: str) -> str:
    platform = str(platform or "").strip().lower()
    error_code_l = str(error_code or "").strip().lower()
    error_message_l = str(error_message or "").strip().lower()
    if status_label == "测试成功":
        return "已可用于发布"
    if status_label == "被限流":
        return "等待一段时间后重新测试"
    if status_label == "Token 过期":
        return {
            "mercadolibre": "使用刷新 token 更新 access token",
        }.get(platform, "重新生成并保存 token")
    if status_label == "权限不足":
        return {
            "mercadolibre": "检查 App 权限和授权范围",
        }.get(platform, "检查 Token 权限是否包含当前接口")
    if "redirect_uri" in error_code_l or "redirect_uri" in error_message_l:
        return "检查 Redirect URI 是否与开发者后台完全一致"
    if "invalid_client" in error_code_l:
        return "检查 App ID / Client Secret 是否正确"
    if "invalid_grant" in error_code_l or "refresh token invalid" in error_message_l:
        return "重新生成授权链接并重新授权"
    if "callback" in error_code_l or "callback" in error_message_l:
        return "确认回调地址可访问且已正确注册"
    if "network" in error_code_l or "ssl" in error_message_l or "unexpected_eof" in error_message_l or "eof occurred" in error_message_l:
        return "检查本机网络、代理或防火墙后重试 Mercado Libre 授权接口"
    return {
        "mercadolibre": "重新发起授权并检查回调地址",
        "yandex": "确认 Yandex API Token 已保存且具备目标接口权限",
        "ozon": "确认 Client ID 和 API Key 已保存且未过期",
    }.get(platform, "检查配置后重新测试")


def explain_mercadolibre_auth_error(error_code: str = "", error_message: str = "") -> dict[str, str]:
    # Function-level import: publish_logs_runtime sits above the stores in the
    # import graph, so a top-level import here would be a circular dependency.
    from erp_web.runtime_units.publish_logs_runtime import mercadolibre_test_error_code

    code = str(error_code or "").strip()
    message = str(error_message or "").strip()
    text = f"{code} {message}".lower()
    normalized = mercadolibre_test_error_code(text) if code.lower() not in {
        "invalid_grant",
        "redirect_uri_mismatch",
        "code_verifier_missing",
        "token_expired",
        "refresh_token_invalid",
        "invalid_client",
    } else code.lower()
    if "code_verifier" in text:
        normalized = "code_verifier_missing"
    if "redirect_uri" in text and ("mismatch" in text or "different" in text or "does not match" in text):
        normalized = "redirect_uri_mismatch"
    if "expired" in text and "token" in text:
        normalized = "token_expired"
    if "ssl" in text or "unexpected_eof" in text or "eof occurred" in text or "urlopen error" in text:
        normalized = "network_tls_failed"
    if normalized == "invalid_grant":
        return {
            "platform": "mercadolibre",
            "code": "invalid_grant",
            "title": "授权 code 已失效或已被使用",
            "plain_message": "Mercado Libre 的 code 是一次性的，通常几分钟内有效；粘贴慢了、重复使用、或重新生成过授权链接都会导致这个错误。",
            "next_action": "重新生成授权链接，用已登录店铺主账号的浏览器打开，授权后立刻复制地址栏里的 code 回 ERP 换 token。",
        }
    if normalized == "redirect_uri_mismatch":
        return {
            "platform": "mercadolibre",
            "code": "redirect_uri_mismatch",
            "title": "Redirect URI 不一致",
            "plain_message": "ERP 里填写的 Redirect URI 必须和 Mercado Libre Developers 后台应用里保存的地址完全一致，包括 https、路径和末尾斜杠。",
            "next_action": "检查 ERP 和 Mercado Libre Developers 后台的 Redirect URI，保持完全一致后重新生成授权链接。",
        }
    if normalized == "code_verifier_missing":
        return {
            "platform": "mercadolibre",
            "code": "CODE_VERIFIER_MISSING",
            "title": "缺少本次授权链接对应的 code_verifier",
            "plain_message": "PKCE 授权要求“生成授权链接”和“用 code 换 token”必须来自同一次流程。重启 ERP、清空配置或直接粘旧 code 都可能缺这个值。",
            "next_action": "重新生成授权链接，不要复用旧 code；授权后直接回到当前 ERP 页面换 token。",
        }
    if normalized in {"token_expired", "refresh_token_invalid"}:
        return {
            "platform": "mercadolibre",
            "code": normalized,
            "title": "Token 已过期或 Refresh Token 不可用",
            "plain_message": "当前保存的 Mercado Libre token 不能继续调用接口，可能是过期、被后台撤销，或复制了不完整的 token。",
            "next_action": "先点击刷新 token；如果仍失败，重新生成授权链接并重新授权。",
        }
    if normalized == "invalid_client":
        return {
            "platform": "mercadolibre",
            "code": "invalid_client",
            "title": "App ID 或 Client Secret 不正确",
            "plain_message": "Mercado Libre 不认可当前应用信息，通常是 App ID、Client Secret 填错，或复制时多了空格。",
            "next_action": "回 Mercado Libre Developers 应用详情复制 App ID 和 Client Secret，保存后重新生成授权链接。",
        }
    if normalized in {"NETWORK_BLOCKED", "NETWORK_TIMEOUT", "network_tls_failed"}:
        return {
            "platform": "mercadolibre",
            "code": normalized,
            "title": "Mercado Libre 授权接口网络连接失败",
            "plain_message": "ERP 已请求 Mercado Libre token 接口，但 HTTPS/TLS 连接在读取响应时被提前断开，常见原因是代理、VPN、公司网络 TLS 拦截、防火墙或临时网络抖动。",
            "next_action": "确认当前电脑能稳定访问 https://api.mercadolibre.com，关闭会拦截 HTTPS 的代理/抓包工具后重试；如果必须走代理，请让 Python/系统网络也使用同一代理。",
        }
    return {
        "platform": "mercadolibre",
        "code": normalized or code or "mercadolibre_auth_failed",
        "title": "Mercado Libre 授权失败",
        "plain_message": message or "授权接口返回失败，但没有提供更具体的错误原因。",
        "next_action": auth_next_action("mercadolibre", "测试失败", normalized or code, message),
    }


def summarize_store_auth(platform: str, store: dict[str, Any]) -> dict[str, Any]:
    platform = str(platform or "").strip().lower()
    store = store if isinstance(store, dict) else {}
    status_label = _auth_status_label(
        store.get("auth_status"),
        store,
        _has_registry_credentials(platform, store),
    )
    error_code = str(store.get("auth_error_code") or "").strip()
    error_message = str(store.get("auth_error_message") or "").strip()
    masked_account = str(store.get("auth_masked_account") or "").strip()
    spec = marketplace_spec(platform)
    if not masked_account:
        secret_fields = frozenset(spec.secret_credential_keys()) if spec else frozenset()
        for field in spec.masked_account_fields if spec else ():
            value = str(store.get(field) or "").strip()
            if value:
                masked_account = mask_secret(value) if field in secret_fields else value
                break
    if not masked_account:
        candidate_keys = (
            spec.secret_credential_keys()
            if spec
            else ("access_token", "refresh_token", "api_token", "api_key", "app_secret")
        )
        candidates = [store.get(key) for key in candidate_keys]
        for candidate in candidates:
            if str(candidate or "").strip():
                masked_account = mask_secret(candidate)
                break
    return {
        "platform": platform,
        "status": status_label,
        "checked_at": str(store.get("auth_checked_at") or "").strip(),
        "masked_account": masked_account,
        "error_code": error_code,
        "error_message": error_message,
        "next_action": str(store.get("auth_next_action") or auth_next_action(platform, status_label, error_code, error_message)).strip(),
        "shop_name": str(store.get("shop_name") or "").strip(),
        "site_id": str(store.get("site_id") or store.get("country") or "").strip(),
        "bound": status_label in {"测试成功", "已绑定"},
    }


def summarize_store_auth_states(store_config: dict[str, Any]) -> dict[str, Any]:
    store_config = store_config if isinstance(store_config, dict) else {}
    return {
        platform: summarize_store_auth(platform, store_config.get(platform, {}))
        for platform in _STORE_AUTH_PLATFORMS
    }


def store_auth_failure_code(platform: str, message: str) -> str:
    text = str(message or "").lower()
    platform = str(platform or "").strip().lower()
    # Yandex 用 HTTP 420 表示限流；不能只识别 429。
    if (
        "429" in text
        or "420" in text
        or "too many requests" in text
        or "限流" in text
        or "rate limit" in text
    ):
        return "rate_limited"
    if "401" in text or "403" in text or "unauthorized" in text:
        return "permission_denied"
    if platform == "mercadolibre":
        if "redirect_uri" in text and "mismatch" in text:
            return "redirect_uri_mismatch"
        if "invalid_client" in text or "client_id" in text and "invalid" in text:
            return "invalid_client"
        if "invalid_grant" in text:
            return "invalid_grant"
        if "refresh token" in text and "invalid" in text:
            return "refresh_token_invalid"
        if "expired" in text and "token" in text:
            return "token_expired"
        if "callback" in text:
            return "callback_not_received"
    spec = marketplace_spec(platform)
    return spec.auth_failure_code if spec else "auth_failed"


def _store_auth_result_fields(
    platform: str,
    status: str,
    account: str = "",
    error_code: str = "",
    error_message: str = "",
    next_action: str = "",
) -> dict[str, str]:
    from erp_web.runtime_units.collect_helpers import collect_time_iso

    platform = str(platform or "").strip().lower()
    account_text = str(account or "").strip()
    error_code_text = str(error_code or "").strip()
    error_message_text = str(error_message or "").strip()
    next_action_text = str(next_action or "").strip()
    return {
        "auth_status": status,
        "auth_checked_at": collect_time_iso(),
        "auth_masked_account": account_text,
        "auth_error_code": error_code_text,
        "auth_error_message": error_message_text,
        "auth_next_action": next_action_text or auth_next_action(platform, status, error_code_text, error_message_text),
    }


__all__ = [
    "ConfigStore",
    "auth_next_action",
    "explain_mercadolibre_auth_error",
    "store_auth_failure_code",
    "summarize_store_auth",
    "summarize_store_auth_states",
]
