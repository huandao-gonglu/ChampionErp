"""开发态受控生图试跑接口（POST /api/dev/image-probe）安全门禁与干跑行为回归。"""

from __future__ import annotations

import base64
from copy import deepcopy
from http.client import HTTPMessage
from io import BytesIO
from types import SimpleNamespace

from PIL import Image
import pytest

from erp_web import http_routes
from erp_web.account_runtime import AccountRuntime
from erp_web.context import get_context
from erp_web.services import ai_gateway, dev_image_probe_service
from erp_web.services.account_request import authenticated_request
from erp_web.services.desktop_connection_service import DesktopUnavailable


def _png_bytes(color: tuple[int, int, int]) -> bytes:
    buf = BytesIO()
    Image.new("RGB", (32, 32), color).save(buf, "PNG")
    return buf.getvalue()


def _headers(**items: str) -> HTTPMessage:
    msg = HTTPMessage()
    for key, value in items.items():
        msg[key] = value
    return msg


def _make_handler(
    *,
    peer: str = "127.0.0.1",
    headers: HTTPMessage | None = None,
    server: SimpleNamespace | None = None,
) -> SimpleNamespace:
    sent: list[tuple[dict, int]] = []
    return SimpleNamespace(
        command="POST",
        path="/api/dev/image-probe",
        client_address=(peer, 54321),
        headers=headers or _headers(Host="127.0.0.1:5050"),
        server=server or SimpleNamespace(account_runtime=AccountRuntime(get_context())),
        sent=sent,
        send_json=lambda payload, status=200: sent.append((payload, status)),
    )


def test_dev_image_probe_is_404_fail_closed_without_valid_loopback_token(app_dir, monkeypatch):
    valid_token = "a" * 40
    runtime = AccountRuntime(get_context())
    server = SimpleNamespace(account_runtime=runtime)

    # 1. 未设置环境变量：一律 404（像接口不存在一样）。
    monkeypatch.delenv("ERP_DEV_DEBUG_TOKEN", raising=False)
    h1 = _make_handler(headers=_headers(Host="127.0.0.1:5050", **{"X-Dev-Debug-Token": valid_token}), server=server)
    with authenticated_request(h1, public_pages=http_routes.FRONTEND_PAGE_ROUTES) as allowed:
        assert allowed is False
    assert h1.sent[0][1] == 404

    # 2. 环境变量过短（<32 字节）：拒绝。
    monkeypatch.setenv("ERP_DEV_DEBUG_TOKEN", "short-token")
    h2 = _make_handler(headers=_headers(Host="127.0.0.1:5050", **{"X-Dev-Debug-Token": "short-token"}), server=server)
    with authenticated_request(h2, public_pages=http_routes.FRONTEND_PAGE_ROUTES) as allowed:
        assert allowed is False
    assert h2.sent[0][1] == 404

    # 3. 正确令牌但非回环来源、携带浏览器 Origin / Cookie / 反代头、或令牌错误：一律 404。
    monkeypatch.setenv("ERP_DEV_DEBUG_TOKEN", valid_token)
    bad_cases = [
        ("192.168.1.20", _headers(Host="127.0.0.1:5050", **{"X-Dev-Debug-Token": valid_token})),
        ("127.0.0.1", _headers(Host="127.0.0.1:5050", Origin="http://127.0.0.1:3000", **{"X-Dev-Debug-Token": valid_token})),
        ("127.0.0.1", _headers(Host="127.0.0.1:5050", Cookie="sid=abc", **{"X-Dev-Debug-Token": valid_token})),
        ("127.0.0.1", _headers(Host="127.0.0.1:5050", **{"X-Forwarded-For": "1.2.3.4", "X-Dev-Debug-Token": valid_token})),
        ("127.0.0.1", _headers(Host="127.0.0.1:5050", **{"X-Real-IP": "1.2.3.4", "X-Dev-Debug-Token": valid_token})),
        ("127.0.0.1", _headers(Host="127.0.0.1:5050", **{"X-Dev-Debug-Token": "b" * 40})),
    ]
    for peer, hdrs in bad_cases:
        handler = _make_handler(peer=peer, headers=hdrs, server=server)
        with authenticated_request(handler, public_pages=http_routes.FRONTEND_PAGE_ROUTES) as allowed:
            assert allowed is False
        assert handler.sent[0][1] == 404

    # 4. 本机回环 + 无浏览器/反代头 + 匹配令牌：放行且桌面作用域关闭（只能经 delegate_desktop_connection 委托）。
    ok_handler = _make_handler(
        peer="127.0.0.1",
        headers=_headers(Host="127.0.0.1:5050", **{"X-Dev-Debug-Token": valid_token}),
        server=server,
    )
    with authenticated_request(ok_handler, public_pages=http_routes.FRONTEND_PAGE_ROUTES) as allowed:
        assert allowed is True
        assert ok_handler.desktop_scope_allowed is False


def test_dev_image_probe_dry_run_overrides_model_thinking_and_leaves_config_and_pool_untouched(app_dir, monkeypatch):
    ctx = get_context()
    src_bytes = _png_bytes((220, 40, 40))
    out_bytes = _png_bytes((20, 180, 240))
    img_dir = app_dir / "data" / "images" / "prod_probe"
    img_dir.mkdir(parents=True, exist_ok=True)
    src_file = img_dir / "src_1.png"
    src_file.write_bytes(src_bytes)

    product = ctx.products.save_product(
        {
            "product_id": "prod_probe",
            "name": "测试千斤顶",
            "source": {
                "title": "测试千斤顶",
                "image_pool": [
                    {
                        "id": "src_1",
                        "path": "data/images/prod_probe/src_1.png",
                        "local_path": "data/images/prod_probe/src_1.png",
                        "status": "ready",
                        "selected": True,
                    }
                ],
            },
        }
    )
    before_config = deepcopy(ctx.config.load_app_config())
    before_pool = deepcopy(product["source"]["image_pool"])

    # 未开启开发令牌时 service 自身也拒绝。
    monkeypatch.delenv("ERP_DEV_DEBUG_TOKEN", raising=False)
    payload_404, status_404 = dev_image_probe_service.run_dev_image_probe(
        {"product_id": "prod_probe", "source_image_ids": ["src_1"], "prompt": "白底重绘"}
    )
    assert status_404 == 404 and payload_404["ok"] is False

    monkeypatch.setenv("ERP_DEV_DEBUG_TOKEN", "z" * 40)
    captured: list[dict] = []

    def fake_edit_images(app_dir_arg, app_config_arg, use_case_id, **kwargs):
        resolved = next(
            m for m in app_config_arg["ai_models"] if m["id"] == kwargs["model_id"]
        )
        captured.append({"resolved": resolved, "kwargs": kwargs})
        return [
            {
                "provider": "Gemini Canvas",
                "mode": "edit",
                "bytes": out_bytes,
                "suffix": ".png",
                "mime": "image/png",
                "trace": {
                    "channel": "gemini_canvas",
                    "requested_model": resolved["model"],
                    "actual_model_version": "gemini-3.1-flash-image",
                    "elapsed_ms": 1234,
                    "attempts": 1,
                    "usage": {"prompt_tokens": 300, "output_tokens": 1100, "thought_tokens": 120, "invocation_rounds": 1},
                },
            }
        ]

    monkeypatch.setattr(ai_gateway, "edit_images", fake_edit_images)

    body, status = dev_image_probe_service.run_dev_image_probe(
        {
            "product_id": "prod_probe",
            "source_image_ids": ["src_1"],
            "prompt": "干净白底纯实物主图",
            "model_id": "gemini_canvas_browser",
            "model": "gemini-3.1-flash-image-preview",
            "thinking_level": "high",
            "aspect_ratio": "3:4",
            "combine_references": True,
        }
    )
    assert status == 200 and body["ok"] is True and body["dry_run"] is True
    assert captured[0]["resolved"]["model"] == "gemini-3.1-flash-image-preview"
    assert captured[0]["resolved"]["thinking_level"] == "high"
    assert captured[0]["kwargs"]["aspect_ratio"] == "3:4"
    assert body["effective_model"]["model"] == "gemini-3.1-flash-image-preview"
    assert body["effective_model"]["thinking_level"] == "high"

    img = body["images"][0]
    assert base64.b64decode(img["data"]) == out_bytes
    assert img["width"] == 32 and img["height"] == 32
    assert img["trace"]["channel"] == "gemini_canvas"
    assert img["trace"]["request_params"]["aspect_ratio"] == "3:4"
    assert img["trace"]["request_params"]["thinking_level"] == "high"
    assert img["trace"]["source_diff_mad"] > 8.0
    assert img["trace"]["suspected_unchanged"] is False

    # 确认零落盘污染：app_config 与商品素材池原封不动。
    assert ctx.config.load_app_config() == before_config
    after_product = ctx.products.load_product_from_index("prod_probe", "")
    assert after_product["source"]["image_pool"] == before_pool

    # 失败态同样透传 trace，便于开发期定位 MAX_TOKENS / STOP 无图原因。
    err = DesktopUnavailable("Canvas 思考轮次耗尽输出上限，未返回图片（MAX_TOKENS）")
    err.trace = {
        "channel": "gemini_canvas",
        "finish_reason": "MAX_TOKENS",
        "attempts": 2,
        "usage": {"prompt_tokens": 448, "thought_tokens": 2564, "output_tokens": 1694, "invocation_rounds": 4},
    }
    monkeypatch.setattr(ai_gateway, "edit_images", lambda *a, **kw: (_ for _ in ()).throw(err))
    err_body, err_status = dev_image_probe_service.run_dev_image_probe(
        {
            "product_id": "prod_probe",
            "source_image_ids": ["src_1"],
            "prompt": "干净白底纯实物主图",
            "model_id": "gemini_canvas_browser",
            "aspect_ratio": "1:1",
            "max_output_tokens": 32768,
            "response_modalities": ["IMAGE"],
        }
    )
    assert err_status == 409 and err_body["ok"] is False
    assert err_body["trace"]["finish_reason"] == "MAX_TOKENS"
    assert err_body["trace"]["usage"]["invocation_rounds"] == 4
