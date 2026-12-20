# -*- coding: utf-8 -*-
from __future__ import annotations

from typing import Callable

from erp_web.schemas.requests import validate_request_payload

from .common import JsonRequestHandler
from ..facades import auth_config_facade
from ..facades import ai_approval_facade
from ..facades import ai_sku_strategy_facade


PostHandler = Callable[[JsonRequestHandler], None]
APPROVAL_TOKEN_HEADER = "X-Approval-Token"


def _approval_token(handler: JsonRequestHandler) -> str:
    headers = getattr(handler, "headers", None)
    get = getattr(headers, "get", None)
    return (
        str(get(APPROVAL_TOKEN_HEADER) or "").strip()
        if callable(get)
        else ""
    )


def _send(
    handler: JsonRequestHandler,
    result: tuple[dict, int],
) -> None:
    payload, status = result
    handler.send_json(payload, status)


def handle_ai_approval_mode_save(handler: JsonRequestHandler) -> None:
    _send(handler, ai_approval_facade.save_approval_mode_payload(
        validate_request_payload(handler.read_body(), endpoint=handler.path),
        approval_token=_approval_token(handler),
    ))


def handle_ai_sku_strategy_default_save(handler: JsonRequestHandler) -> None:
    _send(handler, ai_sku_strategy_facade.save_sku_strategy_default_payload(
        validate_request_payload(handler.read_body(), endpoint=handler.path),
    ))


def handle_ai_chat_preferences_save(handler: JsonRequestHandler) -> None:
    _send(
        handler,
        auth_config_facade.save_global_chat_preferences_payload(
            validate_request_payload(handler.read_body(), endpoint=handler.path)
        ),
    )


def handle_ai_config_save(handler: JsonRequestHandler) -> None:
    _send(
        handler,
        auth_config_facade.save_ai_config_payload(
            validate_request_payload(handler.read_body(), endpoint=handler.path)
        ),
    )


def handle_canvas_account_login(handler: JsonRequestHandler) -> None:
    body = validate_request_payload(handler.read_body(), endpoint=handler.path)
    keepalive = getattr(handler, "send_json_with_keepalive", None)
    if callable(keepalive):
        keepalive(lambda: auth_config_facade.canvas_account_login_payload(body))
        return
    _send(handler, auth_config_facade.canvas_account_login_payload(body))


def handle_canvas_account_logout(handler: JsonRequestHandler) -> None:
    _send(
        handler,
        auth_config_facade.canvas_account_logout_payload(
            validate_request_payload(handler.read_body(), endpoint=handler.path)
        ),
    )


def handle_canvas_account_toggle(handler: JsonRequestHandler) -> None:
    _send(
        handler,
        auth_config_facade.canvas_account_toggle_payload(
            validate_request_payload(handler.read_body(), endpoint=handler.path)
        ),
    )


def handle_system_settings_save(handler: JsonRequestHandler) -> None:
    _send(handler, auth_config_facade.save_system_settings_payload(
        validate_request_payload(handler.read_body(), endpoint=handler.path),
    ))


def handle_user_agents_save(handler: JsonRequestHandler) -> None:
    _send(handler, auth_config_facade.save_user_agents_payload(
        validate_request_payload(handler.read_body(), endpoint=handler.path),
    ))


def handle_forbidden_categories_import(handler: JsonRequestHandler) -> None:
    _send(handler, auth_config_facade.import_forbidden_categories_payload(
        validate_request_payload(handler.read_body(), endpoint=handler.path),
    ))


def handle_watermark_preview(handler: JsonRequestHandler) -> None:
    _send(handler, auth_config_facade.watermark_preview_payload(
        validate_request_payload(handler.read_body(), endpoint=handler.path),
    ))


def handle_mercadolibre_auth_link(handler: JsonRequestHandler) -> None:
    _send(
        handler,
        auth_config_facade.mercadolibre_auth_link_payload(
            validate_request_payload(handler.read_body(), endpoint=handler.path)
        ),
    )


def handle_mercadolibre_auth_checklist(handler: JsonRequestHandler) -> None:
    _send(handler, auth_config_facade.mercadolibre_auth_checklist_payload())


def handle_open_auth_link(handler: JsonRequestHandler) -> None:
    _send(
        handler,
        auth_config_facade.open_auth_link_payload(
            validate_request_payload(handler.read_body(), endpoint=handler.path)
        ),
    )


def handle_mercadolibre_exchange_code(handler: JsonRequestHandler) -> None:
    _send(
        handler,
        auth_config_facade.exchange_mercadolibre_code_payload(
            validate_request_payload(handler.read_body(), endpoint=handler.path)
        ),
    )


def handle_mercadolibre_refresh_token(handler: JsonRequestHandler) -> None:
    _send(
        handler,
        auth_config_facade.refresh_mercadolibre_token_payload(
            validate_request_payload(handler.read_body(), endpoint=handler.path)
        ),
    )


def handle_mercadolibre_real_auth_test(handler: JsonRequestHandler) -> None:
    _send(
        handler,
        auth_config_facade.run_mercadolibre_auth_test_payload(
            validate_request_payload(handler.read_body(), endpoint=handler.path)
        ),
    )


def handle_test_store_auth(handler: JsonRequestHandler) -> None:
    _send(
        handler,
        auth_config_facade.test_store_auth_payload(
            validate_request_payload(handler.read_body(), endpoint=handler.path)
        ),
    )


def handle_store_currency_selection(handler: JsonRequestHandler) -> None:
    _send(
        handler,
        auth_config_facade.store_currency_selection_payload(
            validate_request_payload(handler.read_body(), endpoint=handler.path)
        ),
    )


def handle_test_api_config(handler: JsonRequestHandler) -> None:
    _send(
        handler,
        auth_config_facade.test_api_config_payload(
            validate_request_payload(handler.read_body(), endpoint=handler.path)
        ),
    )


def handle_save_settings(handler: JsonRequestHandler) -> None:
    _send(
        handler,
        auth_config_facade.save_settings_payload(
            validate_request_payload(handler.read_body(), endpoint=handler.path),
            approval_token=_approval_token(handler),
        ),
    )


def handle_clear_store_auth(handler: JsonRequestHandler) -> None:
    _send(
        handler,
        auth_config_facade.clear_store_auth_payload(
            validate_request_payload(handler.read_body(), endpoint=handler.path)
        ),
    )


POST_HANDLERS: dict[str, PostHandler] = {
    "/api/system-settings/user-agents": handle_user_agents_save,
    "/api/system-settings/forbidden-categories/import": handle_forbidden_categories_import,
    "/api/ai/approval-mode": handle_ai_approval_mode_save,
    "/api/ai/sku-strategy-default": handle_ai_sku_strategy_default_save,
    "/api/ai/chat-preferences": handle_ai_chat_preferences_save,
    "/api/system-settings": handle_system_settings_save,
    "/api/system-settings/watermark-preview": handle_watermark_preview,
    "/api/ai-config/save": handle_ai_config_save,
    "/api/ai-config/canvas/account-login": handle_canvas_account_login,
    "/api/ai-config/canvas/account-logout": handle_canvas_account_logout,
    "/api/ai-config/canvas/account-toggle": handle_canvas_account_toggle,
    "/api/mercadolibre/auth-link": handle_mercadolibre_auth_link,
    "/api/mercadolibre/auth-checklist": handle_mercadolibre_auth_checklist,
    "/api/open-auth-link": handle_open_auth_link,
    "/api/mercadolibre/exchange-code": handle_mercadolibre_exchange_code,
    "/api/mercadolibre/refresh-token": handle_mercadolibre_refresh_token,
    "/api/mercadolibre/real-auth-test": handle_mercadolibre_real_auth_test,
    "/api/test-store-auth": handle_test_store_auth,
    "/api/store-auth/currency": handle_store_currency_selection,
    "/api/test-api-config": handle_test_api_config,
    "/api/save-settings": handle_save_settings,
    "/api/store-auth/clear": handle_clear_store_auth,
}
HANDLED_PATHS = frozenset(POST_HANDLERS)


def handle_post(handler: JsonRequestHandler, parsed: object) -> bool:
    route_handler = POST_HANDLERS.get(parsed.path)
    if route_handler is None:
        return False
    route_handler(handler)
    return True
