"""核价指纹与环境摘要纯函数（供 runtime_units 与 services 共用，避免反向依赖）。"""

from __future__ import annotations

import hashlib
import json
from typing import Any

_IGNORED_STORE_CONFIG_KEYS = frozenset({
    "access_token",
    "refresh_token",
    "expires_at",
    "token_updated_at",
    "updated_at",
    "last_auth_at",
    "checked_at",
    "currency_verified_at",
    "auth_checked_at",
})


def pricing_target_key(target: dict[str, Any]) -> str:
    return f"{target.get('platform', '')}:{target.get('site', '')}".lower()


def pricing_json_fingerprint(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False, default=str).encode()
    ).hexdigest()


def clean_store_configuration_basis(config: dict[str, Any]) -> dict[str, Any]:
    """剥离易变授权令牌与时间戳，保留影响核价语义的配置。"""
    def clean(value: Any) -> Any:
        if isinstance(value, dict):
            return {
                key: clean(item)
                for key, item in value.items()
                if key not in _IGNORED_STORE_CONFIG_KEYS
            }
        if isinstance(value, list):
            return [clean(item) for item in value]
        return value

    return clean(config)


def pricing_environment_fingerprint(pricing_defaults: Any, tariff_versions: Any) -> str:
    return pricing_json_fingerprint([pricing_defaults, tariff_versions])


def draft_pricing_basis_fingerprint(draft: dict[str, Any], target_keys: list[str]) -> str:
    """计算草稿持久化核价条件指纹（不包含单次试算的临时请求覆盖）。"""
    targets_by_key: dict[str, dict[str, Any]] = {}
    for target in draft.get("target_sites") or []:
        if not isinstance(target, dict):
            continue
        key = pricing_target_key(target)
        targets_by_key[key] = {
            "category_id": target.get("category_id"),
            "listing_currency": target.get("listing_currency"),
            "sites_to_sell": target.get("sites_to_sell"),
        }
    wanted = [str(k).lower() for k in target_keys] or list(targets_by_key)
    return pricing_json_fingerprint({
        "stored_pricing": draft.get("pricing") or {},
        "target_keys": wanted,
        "targets_meta": {key: targets_by_key.get(key) for key in wanted},
    })


__all__ = [
    "clean_store_configuration_basis",
    "draft_pricing_basis_fingerprint",
    "pricing_environment_fingerprint",
    "pricing_json_fingerprint",
    "pricing_target_key",
]
