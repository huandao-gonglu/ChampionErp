from __future__ import annotations

"""店铺凭据与应用设置暴露给 HTTP 层的显式入口。"""

from typing import Any
from pydantic import ValidationError

from erp_web.context import get_context
from erp_web.marketplace_registry import marketplace_spec
from erp_web.services import config_service
from erp_web.services.ai_model_config import SystemModelError
from erp_web.services.approval_session import ApprovalSessionError
from erp_web.services.desktop_connection_service import call_desktop, DesktopUnavailable
from erp_web.schemas.requests import RequestValidationError
from erp_web.services.listing_currency_service import (
    CurrencySelectionError,
    apply_currency_selection,
    public_currency_configuration,
    store_identity_for_platform,
    store_listing_currency_from_auth,
    store_listing_currency_ready,
    write_currency_state,
)
from erp_web.services.mercadolibre_credential_lock import (
    MERCADOLIBRE_AUTH_LOCK,
)
from erp_web.runtime_units.store_credentials import (
    build_mercadolibre_auth_link,
    exchange_mercadolibre_code_from_body,
    refresh_mercadolibre_token_from_body,
    test_api_config,
    test_store_auth,
)
from erp_web.stores.config_store import (
    auth_next_action,
    explain_mercadolibre_auth_error,
    sanitize_client_store_config,
    summarize_store_auth_states,
)
from erp_web.runtime_units.publish_logs_runtime import (
    append_ml_auth_test_log,
    mercadolibre_test_error_code,
)
from erp_web.runtime_units.publish_mercadolibre import run_mercadolibre_07d_test

ResponseWithStatus = tuple[dict[str, Any], int]


def load_app_config() -> dict[str, Any]:
    return get_context().config.load_app_config()


def user_agents_payload() -> ResponseWithStatus:
    try:
        return get_context().config.user_agents(), 200
    except (ValueError, OSError) as exc:
        return {"ok": False, "error": str(exc)}, 500


def save_user_agents_payload(body: dict) -> ResponseWithStatus:
    try:
        return get_context().config.save_user_agents(body), 200
    except RequestValidationError as exc:
        return {"ok": False, "error": str(exc), "error_code": exc.error_code}, exc.status_code
    except (ValidationError, UnicodeError):
        return {"ok": False, "error": "请提供有效的内容和版本号，userAgents.md 须为 UTF-8 且不超过 32 KiB。"}, 400
    except (ValueError, OSError) as exc:
        return {"ok": False, "error": str(exc)}, 400


def import_forbidden_categories_payload(body: dict) -> ResponseWithStatus:
    from erp_web.services.forbidden_category_service import import_configuration

    try:
        settings = import_configuration(body)
        return get_context().config.shared_config.save_forbidden_categories(settings), 200
    except ValidationError:
        return {"ok": False, "error": "导入参数无效：仅支持 Yandex XLSX 禁售名单，文件不能超过 3 MiB"}, 400
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}, 400


def save_system_settings_payload(body: dict) -> ResponseWithStatus:
    try:
        return get_context().config.save_system_settings(body), 200
    except ValidationError:
        return {"ok": False, "error": "系统设置无效：请检查订单自动同步间隔及水印设置"}, 400
    except ValueError as exc:
        return {"ok": False, "error": f"系统设置无效：{exc}"}, 400


def watermark_preview_payload(body: dict) -> ResponseWithStatus:
    from erp_web.services.watermark_preview_service import draft_watermark_preview

    try:
        context = get_context()
        drafts = context.db.iter_draft_records()
        try:
            return draft_watermark_preview(body["watermark"], drafts=drafts,
                load_product=context.db.load_product_model, source_path=context.image_delivery._source_path), 200
        finally:
            drafts.close()
    except ValidationError:
        return {"ok": False, "error": "水印参数无效，请检查水印内容、疏密、大小、透明度和颜色"}, 400
    except (ValueError, OSError) as exc:
        return {"ok": False, "error": f"水印预览失败：{exc}"}, 400


def save_app_config(config: dict[str, Any]) -> None:
    get_context().config.save_app_config(config)


def merge_app_config_fields(
    current: dict[str, Any] | None,
    incoming: dict[str, Any] | None,
) -> dict[str, Any]:
    return get_context().config.merge_app_config_fields(
        current,
        incoming,
    )


def load_store_config() -> dict[str, Any]:
    return get_context().config.load_store_config()


def save_store_config(
    config: dict[str, Any],
    *,
    preserve_empty_sensitive: bool = True,
) -> None:
    get_context().config.save_store_config(
        config,
        preserve_empty_sensitive=preserve_empty_sensitive,
    )


def merge_store_config_fields(
    base: dict[str, Any] | None,
    updates: dict[str, Any] | None,
    *,
    preserve_empty_sensitive: bool = True,
) -> dict[str, Any]:
    return get_context().config.merge_store_config_fields(
        base,
        updates,
        preserve_empty_sensitive=preserve_empty_sensitive,
    )


def clear_store_auth(platform: str) -> dict[str, Any]:
    return get_context().config.clear_store_auth(platform)


def mercadolibre_auth_checklist(
    config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return get_context().config.mercadolibre_auth_checklist(config)


def load_required_product_from_body(
    body: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any] | None, int]:
    return get_context().products.load_required_product_from_body(body)


def _app_dir():
    return get_context().paths.app_dir


def save_ai_config_payload(body: dict[str, Any]) -> ResponseWithStatus:
    app_dir = _app_dir()
    incoming = body.get("config") if isinstance(body.get("config"), dict) else body
    store = get_context().config
    config_service.write_env_template(app_dir)
    try:
        app_config = store.save_client_app_config(incoming, ai_only=True)
    except SystemModelError as exc:
        return {"ok": False, "error": str(exc)}, 403
    config_service.save_config_snapshot(app_dir, app_config)
    return {
        "ok": True,
        "config": config_service.public_ai_config(app_dir, load_app_config()),
    }, 200


def save_global_chat_preferences_payload(body: dict[str, Any]) -> ResponseWithStatus:
    from erp_web.services import config_queries

    unknown = sorted(set(body) - {"model_id", "effort"})
    if unknown:
        return {
            "ok": False,
            "error": "对话模型设置包含未知字段：" + ", ".join(unknown),
            "error_code": "AI_CHAT_PREFERENCE_INVALID",
        }, 400
    kwargs: dict[str, Any] = {}
    if "model_id" in body and body["model_id"] is not None:
        kwargs["model_id"] = body["model_id"]
    if "effort" in body and body["effort"] is not None:
        kwargs["effort"] = body["effort"]
    if not kwargs:
        return {
            "ok": False,
            "error": "请至少提供 model_id 或 effort。",
            "error_code": "AI_CHAT_PREFERENCE_INVALID",
        }, 400
    app_dir = _app_dir()
    store = get_context().config
    try:
        result = store.save_global_chat_preferences(**kwargs)
    except ValueError as exc:
        return {
            "ok": False,
            "error": str(exc),
            "error_code": "AI_CHAT_PREFERENCE_INVALID",
        }, 400
    config_service.save_config_snapshot(app_dir, result["app_config"])
    return {
        "ok": True,
        "chat_binding": result["chat_binding"],
        "resolved_model": config_queries.public_model_summary(result["resolved_model"]),
        "reasoning_reset": bool(result["reasoning_reset"]),
        "models": [
            config_queries.public_model_summary(model)
            for model in result["models"]
        ],
        "bindings": result["bindings"],
    }, 200


def _resolve_canvas_model_for_auth(body: dict[str, Any]) -> dict[str, Any]:
    from erp_web.services import ai_model_config
    from erp_web.services.desktop_model_config_service import prepare_local_model

    managed_url = get_context().config.gemini_canvas_url()
    incoming = body.get("model") if isinstance(body.get("model"), dict) else None
    if incoming is not None:
        normalized = ai_model_config.normalize_ai_model(prepare_local_model(incoming))
        if normalized.get("canvas_managed") or ai_model_config.is_canvas_model(normalized):
            normalized["canvas_managed"] = True
            normalized["canvas_url"] = managed_url
        return normalized
    config = load_app_config()
    model_id = str(body.get("model_id") or "").strip()
    models = config.get("ai_models") if isinstance(config.get("ai_models"), list) else []
    target = next(
        (row for row in models if isinstance(row, dict) and (
            (model_id and str(row.get("id") or "") == model_id)
            or (not model_id and (row.get("canvas_managed") or ai_model_config.is_canvas_model(row)))
        )),
        None,
    )
    if target is None or not ai_model_config.is_canvas_model(target):
        return ai_model_config.fixed_canvas_model(canvas_url=managed_url)
    return {**target, "canvas_managed": True, "canvas_url": managed_url}


def _sync_canvas_model_fingerprint_if_needed(model: dict[str, Any]) -> None:
    """登录成功且本机连接指纹已由桌面端更新时，同步回写后端绑定指纹，避免后续套图因指纹失配被拦截。"""
    from erp_web.services.desktop_connection_service import current_desktop_connection

    if not current_desktop_connection():
        return
    fingerprint = str(model.get("local_config_fingerprint") or "").strip()
    local_id = str(model.get("local_connection_id") or model.get("id") or "").strip()
    model_id = str(model.get("id") or "").strip()
    if not fingerprint or not (model_id or local_id):
        return
    app_dir = _app_dir()
    app_config = load_app_config()
    models = app_config.get("ai_models") if isinstance(app_config.get("ai_models"), list) else []
    changed = False
    for row in models:
        if not isinstance(row, dict) or str(row.get("connection_type") or "") != "browser":
            continue
        row_id = str(row.get("id") or "").strip()
        row_local_id = str(row.get("local_connection_id") or row_id).strip()
        if (model_id and row_id == model_id) or (local_id and row_local_id == local_id):
            if str(row.get("local_config_fingerprint") or "").strip() != fingerprint:
                row["local_config_fingerprint"] = fingerprint
                if local_id:
                    row["local_connection_id"] = local_id
                changed = True
            break
    if changed:
        config_service.save_config_snapshot(app_dir, app_config)


def canvas_account_login_payload(body: dict[str, Any]) -> ResponseWithStatus:
    from erp_web.services import gemini_canvas_runtime
    try:
        model = _resolve_canvas_model_for_auth(body)
        result = gemini_canvas_runtime.login_canvas_account(
            _app_dir(),
            model,
            profile=str(body.get("profile") or "").strip(),
            force_login=bool(body.get("force_login")),
            check_only=bool(body.get("check_only")),
            timeout=int(model.get("timeout_seconds") or 45),
        )
        if isinstance(result, dict) and result.get("ok"):
            _sync_canvas_model_fingerprint_if_needed(model)
        return {
            **result,
            "canvas_status": {
                "scope": "desktop",
                "desktop_online": True,
                "accounts": result.get("accounts") or [],
            },
        }, 200
    except DesktopUnavailable as exc:
        return {"ok": False, "error": str(exc), "error_code": exc.code}, 409
    except Exception as exc:
        return {"ok": False, "error": str(exc)}, 400


def canvas_account_logout_payload(body: dict[str, Any]) -> ResponseWithStatus:
    from erp_web.services import gemini_canvas_runtime
    try:
        result = gemini_canvas_runtime.logout_canvas_account(str(body.get("profile") or "").strip())
        return {
            **result,
            "canvas_status": {
                "scope": "desktop",
                "desktop_online": True,
                "accounts": result.get("accounts") or [],
            },
        }, 200
    except DesktopUnavailable as exc:
        return {"ok": False, "error": str(exc), "error_code": exc.code}, 409
    except Exception as exc:
        return {"ok": False, "error": str(exc)}, 400


def canvas_account_toggle_payload(body: dict[str, Any]) -> ResponseWithStatus:
    from erp_web.services import gemini_canvas_runtime
    try:
        result = gemini_canvas_runtime.toggle_canvas_account(
            str(body.get("profile") or "").strip(),
            bool(body.get("enabled")),
        )
        return {
            **result,
            "canvas_status": {
                "scope": "desktop",
                "desktop_online": True,
                "accounts": result.get("accounts") or [],
            },
        }, 200
    except DesktopUnavailable as exc:
        return {"ok": False, "error": str(exc), "error_code": exc.code}, 409
    except Exception as exc:
        return {"ok": False, "error": str(exc)}, 400


def mercadolibre_auth_link_payload(body: dict[str, Any]) -> ResponseWithStatus:
    try:
        result = build_mercadolibre_auth_link(
            str(body.get("app_id") or ""),
            str(body.get("redirect_uri") or ""),
        )
        return {"ok": True, **result}, 200
    except Exception as exc:
        return {"ok": False, "error": str(exc)}, 400


def mercadolibre_auth_checklist_payload() -> ResponseWithStatus:
    return {"ok": True, "checklist": mercadolibre_auth_checklist()}, 200


def open_auth_link_payload(body: dict[str, Any]) -> ResponseWithStatus:
    try:
        result = call_desktop("auth.open", {"url": str(body.get("url") or ""), "browser": str(body.get("browser") or "default")})
        return result, 200 if result.get("ok") else 400
    except DesktopUnavailable as exc:
        return {"ok": False, "error": str(exc), "error_code": exc.code}, 409
    except Exception as exc:
        return {"ok": False, "error": str(exc)}, 400


def _mercadolibre_error_payload(message: str) -> dict[str, Any]:
    code = mercadolibre_test_error_code(message)
    explanation = explain_mercadolibre_auth_error(code, message)
    return {
        "ok": False,
        "error": message,
        "error_code": explanation["code"],
        "next_action": explanation["next_action"],
        "auth_explanation": explanation,
    }


def exchange_mercadolibre_code_payload(
    body: dict[str, Any],
) -> ResponseWithStatus:
    try:
        return {"ok": True, **exchange_mercadolibre_code_from_body(body)}, 200
    except Exception as exc:
        message = str(exc)
        code = mercadolibre_test_error_code(message)
        append_ml_auth_test_log(
            "exchange_code",
            "failed",
            {
                "redirect_uri": body.get("redirect_uri") or "",
                "code_present": bool(body.get("code_or_url") or body.get("code")),
            },
            {"ok": False, "error_code": code, "error_message": message},
            code,
            message,
            auth_next_action("mercadolibre", "测试失败", code, message),
        )
        return _mercadolibre_error_payload(message), 400


def refresh_mercadolibre_token_payload(
    body: dict[str, Any],
) -> ResponseWithStatus:
    try:
        return {"ok": True, **refresh_mercadolibre_token_from_body(body)}, 200
    except Exception as exc:
        return _mercadolibre_error_payload(str(exc)), 400


def run_mercadolibre_auth_test_payload(
    body: dict[str, Any],
) -> ResponseWithStatus:
    product, error_response, status = load_required_product_from_body(body)
    if error_response:
        return error_response, status
    result = run_mercadolibre_07d_test(
        str(body.get("mode") or "auth_link"),
        product,
        str(body.get("category_id") or ""),
    )
    return result, 200


def test_store_auth_payload(body: dict[str, Any]) -> ResponseWithStatus:
    platform = str(body.get("platform") or "").strip().lower()
    config_override = (
        body.get("config") if isinstance(body.get("config"), dict) else None
    )
    if config_override is not None:
        # preview 测试同样不得接受客户端伪造的派生字段。
        config_override = sanitize_client_store_config(config_override)
    try:
        result = test_store_auth(
            platform,
            str(body.get("scope") or ""),
            config_override=config_override,
        )
        return result, 200
    except Exception as exc:
        message = str(exc)
        if platform == "mercadolibre":
            return _mercadolibre_error_payload(message), 400
        return {"ok": False, "error": message}, 400


def store_currency_selection_payload(body: dict[str, Any]) -> ResponseWithStatus:
    """受控人工币种选择/填写接口（迁移方案 §9.2）。"""

    with MERCADOLIBRE_AUTH_LOCK:
        return _store_currency_selection_payload_unlocked(body)


def _store_currency_selection_payload_unlocked(
    body: dict[str, Any],
) -> ResponseWithStatus:

    platform = str(body.get("platform") or "").strip().lower()
    if marketplace_spec(platform) is None:
        return {"ok": False, "error": "不支持的平台。"}, 400
    config = load_store_config()
    store = config.get(platform)
    if not isinstance(store, dict):
        store = {}
        config[platform] = store
    identity = store_identity_for_platform(platform, store)
    current = store_listing_currency_from_auth(platform, identity, store)
    try:
        state = apply_currency_selection(
            platform,
            identity,
            current,
            str(body.get("listing_currency") or ""),
        )
    except CurrencySelectionError as exc:
        return {
            "ok": False,
            "error": str(exc),
            "error_code": "STORE_CURRENCY_SELECTION_INVALID",
        }, 400
    write_currency_state(store, state)
    save_store_config(config)
    store_config = load_store_config()
    return {
        "ok": True,
        "publish_ready": store_listing_currency_ready(state),
        "storeConfig": config_service.public_store_config(store_config),
        "storeAuthSummary": summarize_store_auth_states(store_config),
        "currencyConfiguration": public_currency_configuration(state),
    }, 200


def test_api_config_payload(body: dict[str, Any]) -> ResponseWithStatus:
    kind = str(body.get("kind") or "").strip().lower()
    if kind in {"exchange_rate", "exchange", "pricing"}:
        body = {**body, "config": get_context().config.load_app_config()["pricing_defaults"]}
    try:
        result = test_api_config(
            kind,
            body.get("config") if isinstance(body.get("config"), dict) else {},
            str(body.get("test_value") or ""),
        )
        return result, 200 if result.get("ok") else 400
    except Exception as exc:
        return {
            "ok": False,
            "channel": kind,
            "error": str(exc),
            "next_action": "请检查当前卡片里的配置后再试一次。",
        }, 400


def save_settings_payload(
    body: dict[str, Any],
    *,
    approval_token: str = "",
) -> ResponseWithStatus:
    # store settings 是完整配置的读改写；在 load 前拿锁，
    # 避免任何平台的设置保存回写旧的 ML token 快照。
    with MERCADOLIBRE_AUTH_LOCK:
        return _save_settings_payload_unlocked(
            body,
            approval_token=approval_token,
        )


def _save_settings_payload_unlocked(
    body: dict[str, Any],
    *,
    approval_token: str = "",
) -> ResponseWithStatus:
    try:
        app_dir = _app_dir()
        incoming_app = body.get("appConfig")
        if isinstance(incoming_app, dict) and incoming_app:
            # 授权偏好和默认经营策略只允许专用受信入口修改，设置页的旧快照不能覆盖。
            incoming_app = {
                key: value
                for key, value in incoming_app.items()
                if key not in {"ai_tool_approval_mode", "ai_sku_strategy_default"}
            }
            get_context().config.save_client_app_config(incoming_app)
        incoming_store = body.get("storeConfig")
        if isinstance(incoming_store, dict) and incoming_store:
            # 信任边界：只接受注册表凭据字段与非敏感静态字段；币种/授权
            # 派生字段一律剥离，只能由后端授权/币种服务写入。
            save_store_config(
                merge_store_config_fields(
                    load_store_config(),
                    sanitize_client_store_config(incoming_store),
                )
            )
        store_config = load_store_config()
        return {
            "ok": True,
            "appConfig": config_service.public_app_config(
                app_dir,
                load_app_config(),
            ),
            "storeConfig": config_service.public_store_config(store_config),
            "storeAuthSummary": summarize_store_auth_states(store_config),
        }, 200
    except ApprovalSessionError as exc:
        return {
            "ok": False,
            "error": str(exc),
            "error_code": exc.code,
        }, 403
    except SystemModelError as exc:
        return {"ok": False, "error": str(exc)}, 403
    except RequestValidationError:
        raise
    except ValueError as exc:
        return {
            "ok": False,
            "error": str(exc),
            "error_code": "APP_CONFIG_INVALID",
        }, 400


def clear_store_auth_payload(body: dict[str, Any]) -> ResponseWithStatus:
    app_dir = _app_dir()
    store_config = clear_store_auth(str(body.get("platform") or ""))
    return {
        "ok": True,
        "appConfig": config_service.public_app_config(app_dir, load_app_config()),
        "storeConfig": config_service.public_store_config(store_config),
        "storeAuthSummary": summarize_store_auth_states(store_config),
    }, 200


__all__ = [
    "user_agents_payload",
    "save_user_agents_payload",
    "import_forbidden_categories_payload",
    "append_ml_auth_test_log",
    "auth_next_action",
    "build_mercadolibre_auth_link",
    "clear_store_auth",
    "clear_store_auth_payload",
    "exchange_mercadolibre_code_from_body",
    "explain_mercadolibre_auth_error",
    "load_app_config",
    "load_required_product_from_body",
    "load_store_config",
    "mercadolibre_auth_checklist",
    "mercadolibre_test_error_code",
    "merge_app_config_fields",
    "merge_store_config_fields",
    "open_auth_link_in_browser",
    "refresh_mercadolibre_token_from_body",
    "run_mercadolibre_07d_test",
    "save_app_config",
    "watermark_preview_payload",
    "save_system_settings_payload",
    "save_store_config",
    "summarize_store_auth_states",
    "test_api_config",
    "test_store_auth",
    "exchange_mercadolibre_code_payload",
    "mercadolibre_auth_checklist_payload",
    "mercadolibre_auth_link_payload",
    "open_auth_link_payload",
    "refresh_mercadolibre_token_payload",
    "run_mercadolibre_auth_test_payload",
    "save_ai_config_payload",
    "save_global_chat_preferences_payload",
    "canvas_account_login_payload",
    "canvas_account_logout_payload",
    "canvas_account_toggle_payload",
    "save_settings_payload",
    "store_currency_selection_payload",
    "test_api_config_payload",
    "test_store_auth_payload",
]
