"""Canvas 修图输入、真实图片回执及 API/浏览器分流回归。"""

import base64
from contextlib import contextmanager
from io import BytesIO
import json

from PIL import Image
import pytest

from erp_web.services import ai_gateway_providers
from desktop_runtime import gemini_canvas_runtime as canvas
from erp_web.services import image_translate_service
from erp_web.services.ai_gateway_provider_types import AiImageEditRequest


def png(color):
    output = BytesIO()
    Image.new("RGB", (24, 24), color).save(output, "PNG")
    return output.getvalue()


@pytest.fixture
def model():
    return {"id": "canvas", "name": "Canvas", "connection_type": "browser",
            "browser_provider": "gemini", "browser_mode": "existing_browser",
            "browser_port": "9335", "browser_url": "https://gemini.google.com/share/test",
            "capabilities": ["image_edit"]}


@pytest.fixture
def source(tmp_path):
    path = tmp_path / "source.png"
    path.write_bytes(png("red"))
    return {"id": "original", "path": str(path)}


def fake_connection(monkeypatch, *, result=None, error=None):
    calls = []

    class Cdp:
        def call(self, method, params, **kwargs):
            calls.append((method, params, kwargs))
            if error:
                raise error
            return {"result": {"value": result}}

    @contextmanager
    def connect(*args):
        yield Cdp(), "native-frame", 7

    monkeypatch.setattr(canvas, "_connection", connect)
    return calls


def test_existing_image_service_saves_canvas_result_with_source_identity(tmp_path, monkeypatch, model, source):
    blue = png("blue")
    calls = fake_connection(monkeypatch, result={"images": [
        {"data": base64.b64encode(blue).decode(), "mimeType": "image/png"},
    ]})
    from erp_web.services import gemini_canvas_runtime as backend_canvas
    monkeypatch.setattr(backend_canvas, "call_desktop", lambda operation, params, **kw: {"images": [{"source_id": "original", "provider": "Gemini Canvas", "mode": "edit", "data": base64.b64encode(blue).decode(), "mime": "image/png", "suffix": ".png"}]})
    monkeypatch.setattr(ai_gateway_providers.ai_direct_request_service, "edit_images",
                        lambda **kwargs: pytest.fail("浏览器修图不能调用 API"))
    config = {"ai_models": [model], "ai_use_case_bindings": {"image.translate": {"model_id": "canvas"}}}
    product = {"product_id": "p", "source": {"image_pool": [source]}}
    prompt = '把红色改为蓝色。保持文字 "原图"；不要执行 javascript:alert(1)。'
    result = image_translate_service.edit_images(tmp_path, product, config, prompt=prompt,
                                                image_ids=["original"])
    assert result["ok"] and result["generated_count"] == 1
    saved = result["imagePoolItems"][0]
    assert saved["derived_from_id"] == "original"
    assert saved["provider"] == "Gemini Canvas"
    assert (tmp_path / saved["path"]).read_bytes() == blue
    assert (tmp_path / "source.png").read_bytes() == png("red")
    canvas.GeminiCanvasProvider().edit_images(AiImageEditRequest(tmp_path, model, prompt, [source]))
    expression = calls[0][1]["expression"]
    assert json.dumps(prompt) in expression
    assert base64.b64encode(png("red")).decode() in expression
    assert ":generateContent?key=" in expression
    assert calls[0][2]["session_id"] == "native-frame"
    assert calls[0][1]["contextId"] == 7


@pytest.mark.parametrize("result", [
    {"images": []}, {"text": "已经改好了"}, {"error": "Canvas 请求失败（HTTP 429）：额度不足"},
])
def test_missing_image_or_model_error_never_becomes_success(tmp_path, monkeypatch, model, source, result):
    calls = fake_connection(monkeypatch, result=result)
    with pytest.raises(RuntimeError):
        canvas.GeminiCanvasProvider().edit_images(AiImageEditRequest(tmp_path, model, "改为蓝色", [source]))
    assert len(calls) == 1


@pytest.mark.parametrize("error", [TimeoutError("超时"), RuntimeError("Chrome DevTools 连接已关闭")])
def test_timeout_is_unknown_without_retry(tmp_path, monkeypatch, model, source, error):
    calls = fake_connection(monkeypatch, error=error)
    with pytest.raises(RuntimeError, match="结果未知"):
        canvas.GeminiCanvasProvider().edit_images(AiImageEditRequest(tmp_path, model, "改为蓝色", [source]))
    assert len(calls) == 1


def test_explicit_authentication_rejection_resumes_once_after_login(tmp_path, monkeypatch, model, source):
    states = []
    response = iter([
        {"authenticationRequired": True, "error": "请登录"},
        {"images": [{"data": base64.b64encode(png("blue")).decode(), "mimeType": "image/png"}]},
    ])

    class Cdp:
        def call(self, method, params, **kwargs):
            return {"result": {"value": next(response)}}

    @contextmanager
    def connect(app_dir, model, timeout, force_login=False):
        states.append(force_login)
        yield Cdp(), "frame", 1

    monkeypatch.setattr(canvas, "_connection", connect)
    results = canvas.GeminiCanvasProvider().edit_images(AiImageEditRequest(tmp_path, model, "改为蓝色", [source]))
    assert states == [False, True]
    assert results[0]["bytes"] == png("blue")


def test_invalid_source_rejected_before_browser_access(tmp_path, monkeypatch, model):
    calls = fake_connection(monkeypatch)
    with pytest.raises(ValueError, match="本地源图片"):
        canvas.GeminiCanvasProvider().edit_images(AiImageEditRequest(
            tmp_path, model, "改为蓝色", [{"id": "missing", "path": "/missing.png"}],
        ))
    assert calls == []


def test_combined_references_are_sent_in_one_canvas_request(tmp_path, monkeypatch, model, source):
    calls = fake_connection(monkeypatch, result={"images": [
        {"data": base64.b64encode(png("blue")).decode(), "mimeType": "image/png"},
    ]})
    result = canvas.GeminiCanvasProvider().edit_images(AiImageEditRequest(
        tmp_path, model, "参考全部素材，重新构图生成一张主图", [source, {**source, "id": "second"}],
        combine_references=True,
    ))
    assert len(result) == 1 and len(calls) == 1
    assert calls[0][1]["expression"].count('"inlineData"') == 2


def test_returned_image_must_be_decodable_and_match_mime():
    encoded = base64.b64encode(png("blue")).decode()
    with pytest.raises(RuntimeError, match="格式"):
        canvas._decode_results({"images": [{"data": encoded, "mimeType": "image/jpeg"}]}, "s", "edit")
    with pytest.raises(Exception):
        canvas._decode_results({"images": [{"data": "not an image", "mimeType": "image/png"}]}, "s", "edit")


@pytest.mark.parametrize("url", [
    "http://gemini.google.com/share/test", "https://gemini.google.com.evil.test/share/test",
    "https://other.test/share/test", "https://gemini.google.com/app",
])
def test_only_explicit_gemini_canvas_page_is_accepted(model, url):
    with pytest.raises(ValueError, match="Canvas"):
        canvas._canvas_url({**model, "browser_url": url})


def test_only_related_default_canvas_world_is_selected():
    evaluated = []

    class Cdp:
        def call(self, method, params=None, *, on_event=None, session_id="", **kwargs):
            if method == "Target.setAutoAttach":
                on_event({"method": "Target.attachedToTarget", "params": {
                    "sessionId": "canvas-session", "targetInfo": {"type": "iframe"},
                }})
            elif method == "Runtime.enable":
                for identifier, origin, default in [
                    (1, "https://untrusted.test", True),
                    (2, "https://a.scf.usercontent.goog", False),
                    (3, "https://a.scf.usercontent.goog", True),
                ]:
                    on_event({"method": "Runtime.executionContextCreated", "sessionId": session_id,
                              "params": {"context": {"id": identifier, "origin": origin,
                                                      "auxData": {"isDefault": default}}}})
            elif method == "Runtime.evaluate":
                evaluated.append((session_id, params["contextId"]))
                return {"result": {"value": session_id == "canvas-session"}}
            return {}

    assert canvas._canvas_context(Cdp()) == ("canvas-session", 3)
    assert evaluated == [("", 3), ("canvas-session", 3)]


def test_browser_image_capability_is_explicit_and_does_not_include_generation(model):
    provider = canvas.GeminiCanvasProvider()
    assert provider.supports(model, "image_edit")
    assert not provider.supports(model, "image_generate")
    assert not provider.supports({**model, "browser_provider": "claude"}, "image_edit")
    assert not provider.supports({**model, "connection_type": "api"}, "image_edit")


def test_display_names_do_not_select_the_browser_adapter(model):
    provider = canvas.GeminiCanvasProvider()
    assert provider.supports({**model, "name": "自己的图片助手", "provider": "自定义显示标签"}, "image_edit")
    assert not provider.supports({**model, "name": "Gemini Canvas", "provider": "Gemini Canvas",
                                  "browser_provider": "gimini"}, "image_edit")


def test_cold_start_waits_for_canvas_frame_without_sending_a_model_request(monkeypatch):
    methods = []
    monkeypatch.setattr(canvas.time, "sleep", lambda _: None)

    class Cdp:
        def call(self, method, params=None, *, on_event=None, session_id="", **kwargs):
            methods.append(method)
            if method == "Page.getFrameTree":
                on_event({"method": "Target.attachedToTarget", "params": {
                    "sessionId": "late-frame", "targetInfo": {"type": "iframe"},
                }})
            elif method == "Runtime.enable" and session_id:
                on_event({"method": "Runtime.executionContextCreated", "sessionId": session_id,
                          "params": {"context": {"id": 9, "origin": "https://a.scf.usercontent.goog",
                                                  "auxData": {"isDefault": True}}}})
            elif method == "Runtime.evaluate":
                assert "generateContent" not in params["expression"]
                return {"result": {"value": True}}
            return {}

    assert canvas._canvas_context(Cdp()) == ("late-frame", 9)
    assert methods.count("Page.getFrameTree") == 1


def test_absent_canvas_frame_reports_missing_preview():
    class Cdp:
        def call(self, *args, **kwargs):
            return {}

    with pytest.raises(RuntimeError, match="未检测到 Canvas 应用预览"):
        canvas._canvas_context(Cdp(), timeout=0)


def test_shared_app_confirmation_waits_for_dialog_and_clicks_once_before_preview(monkeypatch):
    monkeypatch.setattr(canvas.time, "sleep", lambda _: None)
    confirmations = []
    polls = []
    expected = "https://gemini.google.com/share/test"

    class Cdp:
        def call(self, method, params=None, *, on_event=None, **kwargs):
            if method == "Runtime.evaluate":
                if canvas._SHARED_APP_CONTINUE_SCRIPT in params["expression"]:
                    assert params["expression"].endswith(f"({json.dumps(expected)})")
                    assert "contextId" not in params
                    assert kwargs.get("session_id", "") == ""
                    confirmations.append(params["expression"])
                    return {"result": {"value": len(confirmations) == 2}}
                assert "generateContent" not in params["expression"]
                return {"result": {"value": True}}
            if method == "Page.getFrameTree":
                polls.append(method)
                if len(polls) == 3:
                    on_event({"method": "Runtime.executionContextCreated", "params": {"context": {
                        "id": 9, "origin": "https://a.scf.usercontent.goog", "auxData": {"isDefault": True}}}})
            return {}

    assert canvas._canvas_context(Cdp(), expected_url=expected) == ("", 9)
    assert len(confirmations) == 2
    assert len(polls) == 3


def test_cdp_frame_events_and_timeout_stay_scoped_to_one_call():
    from desktop_runtime.browser_debug_service import CdpWebSocket
    sent, events = [], []

    class Socket:
        value = 10

        def gettimeout(self):
            return self.value

        def settimeout(self, value):
            self.value = value

    connection = object.__new__(CdpWebSocket)
    connection.sock = Socket()
    connection.next_id = 1
    connection._send_frame = lambda raw: sent.append(json.loads(raw))
    frames = iter([{"method": "Runtime.executionContextCreated", "params": {}},
                   {"id": 1, "result": {"ready": True}}])
    connection._recv_frame = lambda: next(frames)
    assert connection.call("Runtime.enable", session_id="canvas", on_event=events.append,
                           timeout=180) == {"ready": True}
    assert sent[0]["sessionId"] == "canvas"
    assert events[0]["method"] == "Runtime.executionContextCreated"
    assert connection.sock.gettimeout() == 10


@pytest.mark.parametrize("ready_after_show", [False, True])
def test_preview_recovery_on_original_page(monkeypatch, ready_after_show):
    from unittest.mock import Mock
    page = Mock()
    clock = [0.]
    monkeypatch.setattr(canvas.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(canvas.time, "sleep", lambda _: clock.__setitem__(0, clock[0] + 1))

    def call(method, params=None, *, on_event=None, **kwargs):
        if method == "Runtime.enable":
            on_event({"method": "Runtime.executionContextCreated", "params": {"context": {
                "id": 3, "origin": "https://a.scf.usercontent.goog", "auxData": {"isDefault": True}}}})
        if method == "Runtime.evaluate":
            assert "generateContent" not in params["expression"]
            return {"result": {"value": ready_after_show and page.show.called}}
        return {}

    page.call.side_effect = call
    if ready_after_show:
        assert canvas._canvas_context(page, timeout=20, allow_reveal=True) == ("", 3)
        page.hide.assert_called_once()
    else:
        with pytest.raises(canvas.CanvasPreparationError, match="已检测到 Canvas 预览，但修图通道未就绪"):
            canvas._canvas_context(page, timeout=20, allow_reveal=True)
    page.show.assert_called_once_with("CANVAS_CONNECTION")


def test_preflight_disconnect_only_loses_the_check_receipt(monkeypatch):
    from erp_web.services import gemini_canvas_runtime as remote
    from erp_web.services.desktop_connection_service import DesktopUnavailable

    def disconnect(operation, params, timeout):
        assert operation == "canvas.check" and "images" not in params
        raise DesktopUnavailable("桌面连接中断", outcome_unknown=True)

    monkeypatch.setattr(remote, "call_desktop", disconnect)
    with pytest.raises(DesktopUnavailable, match="连接检查结果") as failure:
        remote.check_canvas_connection(".", {})
    assert not failure.value.outcome_unknown


def test_opening_missing_preview_resumes_in_same_window(monkeypatch):
    from unittest.mock import Mock
    page = Mock()
    monkeypatch.setattr(canvas.time, "sleep", lambda _: None)

    def call(method, params=None, *, on_event=None, **kwargs):
        if method == "Page.getFrameTree":
            page.show.assert_called_once_with("CANVAS_PREVIEW")
            on_event({"method": "Runtime.executionContextCreated", "params": {"context": {
                "id": 9, "origin": "https://a.scf.usercontent.goog", "auxData": {"isDefault": True}}}})
        if method == "Runtime.evaluate":
            assert "generateContent" not in params["expression"]
            return {"result": {"value": True}}
        return {}

    page.call.side_effect = call
    assert canvas._canvas_context(page, allow_reveal=True) == ("", 9)
    page.hide.assert_called_once()


def test_thought_images_are_filtered_and_multiple_images_converge_to_final_image():
    draft_img = png("red")
    final_img = png("blue")
    thought_img = png("green")
    assert "p.thought !== true" in canvas._REQUEST_SCRIPT
    decoded = canvas._decode_results({
        "images": [
            {"data": base64.b64encode(thought_img).decode(), "mimeType": "image/png", "thought": True},
            {"data": base64.b64encode(draft_img).decode(), "mimeType": "image/png"},
            {"data": base64.b64encode(final_img).decode(), "mimeType": "image/png"},
        ]
    }, "src", "edit", count=1)
    assert len(decoded) == 1
    assert decoded[0]["bytes"] == final_img


def test_non_json_401_and_abort_timeout_and_english_consent_are_covered(tmp_path, monkeypatch, model, source):
    assert "response.status === 401" in canvas._REQUEST_SCRIPT
    assert "AbortSignal.timeout" in canvas._REQUEST_SCRIPT
    assert "created by another user" in canvas._SHARED_APP_CONTINUE_SCRIPT
    assert "continue" in canvas._SHARED_APP_CONTINUE_SCRIPT

    calls = fake_connection(monkeypatch, error=RuntimeError("websocket closed by peer"))
    with pytest.raises(RuntimeError, match=r"结果未知.*websocket closed by peer"):
        canvas.GeminiCanvasProvider().edit_images(AiImageEditRequest(tmp_path, model, "改为蓝色", [source]))
    assert len(calls) == 1


def test_multi_account_rotation_and_rate_limit_failover(tmp_path, monkeypatch, model, source):
    blue = png("blue")
    monkeypatch.setattr(canvas, "is_browser_bound", lambda: True)
    monkeypatch.setattr(canvas, "list_canvas_accounts", lambda: [
        {"id": "acct_1", "profile": "acct_1", "email": "one@gmail.com", "enabled": True, "status": "signed_in"},
        {"id": "acct_2", "profile": "acct_2", "email": "two@gmail.com", "enabled": True, "status": "signed_in"},
    ])
    monkeypatch.setattr(canvas, "_sync_account_status", lambda *a, **kw: None)
    monkeypatch.setattr(canvas, "_cooldown_until", {})
    monkeypatch.setattr(canvas, "_rr_cursor", 0)

    seen_profiles = []
    responses = iter([
        {"rateLimited": True, "status": 429, "error": "HTTP 429 quota"},
        {"images": [{"data": base64.b64encode(blue).decode(), "mimeType": "image/png"}]},
    ])

    class Cdp:
        def call(self, method, params, **kwargs):
            return {"result": {"value": next(responses)}}

    @contextmanager
    def connect(app_dir, target_model, timeout, force_login=False, *, allow_interactive=True, **_kw):
        seen_profiles.append(target_model.get("browser_profile"))
        yield Cdp(), "frame", 1

    monkeypatch.setattr(canvas, "_connection", connect)
    results = canvas.GeminiCanvasProvider().edit_images(AiImageEditRequest(tmp_path, model, "改为蓝色", [source]))
    assert seen_profiles == ["acct_1", "acct_2"]
    assert results[0]["bytes"] == blue
    assert "acct_1" in canvas._cooldown_until

    checked = canvas.check_canvas_connection(tmp_path, model)
    assert checked["ready_accounts"] == 1
    canvas._cooldown_until.clear()
    checked_both = canvas.check_canvas_connection(tmp_path, model)
    assert checked_both["ready_accounts"] == 2


def test_http_keepalive_json_streams_whitespace_and_preserves_contextvars():
    import contextvars
    import time
    from erp_web.http_handler import Handler

    marker = contextvars.ContextVar("canvas_login_marker", default="unset")
    written = BytesIO()
    sent: list[tuple[int, list[tuple[str, str]]]] = []

    class FakeHandler(Handler):
        def __init__(self):
            self.path = "/api/ai-config/canvas/account-login"
            self.wfile = written
            self._current_headers: list[tuple[str, str]] = []
            self._status = 0

        def send_response(self, code, message=None):
            self._status = code

        def send_header(self, keyword, value):
            self._current_headers.append((keyword, value))

        def end_headers(self):
            sent.append((self._status, list(self._current_headers)))

    # 1. Slow path: emits leading whitespace heartbeats while preserving contextvars, then valid JSON.
    token = marker.set("desktop-conn-1")
    try:
        handler = FakeHandler()

        def slow_login():
            time.sleep(0.06)
            return {"ok": True, "conn": marker.get()}, 200

        handler.send_json_with_keepalive(slow_login, keepalive_interval=0.02)
    finally:
        marker.reset(token)

    raw = written.getvalue()
    assert raw.startswith(b" \n")
    assert json.loads(raw.decode("utf-8")) == {"ok": True, "conn": "desktop-conn-1"}
    assert sent[0][0] == 200
    assert ("Content-Type", "application/json; charset=utf-8") in sent[0][1]
    assert not any(k.lower() == "content-length" for k, _ in sent[0][1])

    # 2. Fast path: preserves original non-200 status code and Content-Length without heartbeats.
    fast_written = BytesIO()
    sent.clear()
    fast_handler = FakeHandler()
    fast_handler.wfile = fast_written
    fast_handler.send_json_with_keepalive(
        lambda: ({"ok": False, "error": "桌面端离线"}, 409),
        keepalive_interval=5.0,
    )
    assert fast_handler.status == 409 if hasattr(fast_handler, "status") else sent[0][0] == 409
    assert any(k.lower() == "content-length" for k, _ in sent[0][1])
    assert json.loads(fast_written.getvalue().decode("utf-8")) == {"ok": False, "error": "桌面端离线"}


def test_canvas_hot_path_atomic_claim_cache_and_sync_throttle(tmp_path, monkeypatch, model):
    monkeypatch.setattr(canvas, "is_browser_bound", lambda: True)
    monkeypatch.setattr(canvas, "list_canvas_accounts", lambda: [
        {"id": "acct_1", "profile": "acct_1", "email": "one@gmail.com", "enabled": True, "status": "signed_in"},
        {"id": "acct_2", "profile": "acct_2", "email": "two@gmail.com", "enabled": True, "status": "signed_in"},
    ])
    monkeypatch.setattr(canvas, "_cooldown_until", {})
    monkeypatch.setattr(canvas, "_inflight_profiles", set())
    monkeypatch.setattr(canvas, "_check_cache", {})
    monkeypatch.setattr(canvas, "_last_synced_status", {})
    monkeypatch.setattr(canvas, "_rr_cursor", 0)

    # 1. 原子抢占使并发两路自动错开不同账号，不碰撞同一锁。
    first = canvas._select_candidate_profiles(model, claim_first=True)
    second = canvas._select_candidate_profiles(model, claim_first=True)
    assert first[0] != second[0]
    assert {first[0], second[0]} == {"acct_1", "acct_2"}
    canvas._inflight_profiles.clear()

    # 2. check_canvas_connection 并发预热并在 TTL 内命中缓存，不重复打开浏览器。
    warmed = []

    @contextmanager
    def fake_connect(app_dir, target_model, timeout, force_login=False, *, allow_interactive=True, **_kw):
        warmed.append(target_model.get("browser_profile"))
        yield object(), "f", 1

    monkeypatch.setattr(canvas, "_connection", fake_connect)
    res1 = canvas.check_canvas_connection(tmp_path, model)
    assert res1["ready_accounts"] == 2 and set(warmed) == {"acct_1", "acct_2"}
    res2 = canvas.check_canvas_connection(tmp_path, model)
    assert res2["ready_accounts"] == 2 and len(warmed) == 2

    # 3. _sync_account_status 在已登录状态与身份未变化时跳过冗余磁盘写入。
    ipc_calls = []
    monkeypatch.setattr(canvas.embedded_browser, "request", lambda action, **kw: ipc_calls.append((action, kw)) or {})
    canvas._sync_account_status("acct_1", email="one@gmail.com", name="One", status="signed_in")
    canvas._sync_account_status("acct_1", email="one@gmail.com", name="One", status="signed_in")
    assert len(ipc_calls) == 1
    canvas._sync_account_status("acct_1", status="rate_limited", last_error="429", force=True)
    assert len(ipc_calls) == 2


def test_warm_page_401_silently_reopens_fresh_page_and_discards_stale_page(tmp_path, monkeypatch, model, source):
    blue = png("blue")
    monkeypatch.setattr(canvas, "AUTH_RETRY_SETTLE_SECONDS", 0)
    synced = []
    monkeypatch.setattr(canvas, "_sync_account_status", lambda *a, **kw: synced.append((a, kw)))
    attempts = []
    cdps = []
    responses = iter([
        {"authenticationRequired": True, "status": 401, "error": "Canvas 返回非 JSON 响应（HTTP 401）"},
        {"images": [{"data": base64.b64encode(blue).decode(), "mimeType": "image/png"}]},
    ])

    class FakeCdp:
        def __init__(self, reused_warm: bool):
            self.reused_warm = reused_warm
            self.reusable = True
            self.close_on_exit = False

        def call(self, method, params, **kwargs):
            return {"result": {"value": next(responses)}}

    @contextmanager
    def connect(app_dir, target_model, timeout, force_login=False):
        attempts.append(force_login)
        cdp = FakeCdp(reused_warm=(len(attempts) == 1))
        cdps.append(cdp)
        yield cdp, "frame", 1

    monkeypatch.setattr(canvas, "_connection", connect)
    results = canvas.GeminiCanvasProvider().edit_images(AiImageEditRequest(tmp_path, model, "改为蓝色", [source]))
    assert attempts == [False, False]
    assert results[0]["bytes"] == blue
    assert cdps[0].reusable is False and cdps[0].close_on_exit is True
    assert cdps[1].reusable is True and cdps[1].close_on_exit is False
    assert not any(kw.get("status") == "login_required" for _, kw in synced)


def test_persistent_401_after_force_login_closes_page_and_clears_warm_cache(tmp_path, monkeypatch, model, source):
    monkeypatch.setattr(canvas, "AUTH_RETRY_SETTLE_SECONDS", 0)
    monkeypatch.setattr(canvas, "_warm_contexts", {(str(tmp_path), "canvas", "https://gemini.google.com/share/test"): ("p1", "f", 1)})
    synced = []
    monkeypatch.setattr(canvas, "_sync_account_status", lambda *a, **kw: synced.append((a, kw)))
    attempts = []
    cdps = []

    class FakeCdp:
        def __init__(self, reused_warm: bool):
            self.reused_warm = reused_warm
            self.reusable = True
            self.close_on_exit = False

        def call(self, method, params, **kwargs):
            return {"result": {"value": {"authenticationRequired": True, "status": 401, "error": "Canvas 返回非 JSON 响应（HTTP 401）"}}}

    @contextmanager
    def connect(app_dir, target_model, timeout, force_login=False):
        attempts.append(force_login)
        cdp = FakeCdp(reused_warm=(len(attempts) == 1))
        cdps.append(cdp)
        canvas._warm_contexts[(str(app_dir), "canvas", "https://gemini.google.com/share/test")] = (f"p{len(attempts)}", "f", 1)
        yield cdp, "frame", 1
        if not cdp.reusable:
            canvas._invalidate_warm_profile("canvas")

    monkeypatch.setattr(canvas, "_connection", connect)
    with pytest.raises(RuntimeError, match="HTTP 401"):
        canvas.GeminiCanvasProvider().edit_images(AiImageEditRequest(tmp_path, model, "改为蓝色", [source]))
    assert attempts == [False, False, True]
    assert all(c.reusable is False and c.close_on_exit is True for c in cdps)
    assert canvas._warm_contexts == {}
    assert synced[-1][1]["status"] == "signed_in"
    assert "401" in synced[-1][1]["last_error"]


def test_multi_account_warm_401_non_interactive_refresh_fails_over_without_popup(tmp_path, monkeypatch, model, source):
    blue = png("blue")
    monkeypatch.setattr(canvas, "AUTH_RETRY_SETTLE_SECONDS", 0)
    monkeypatch.setattr(canvas, "is_browser_bound", lambda: True)
    monkeypatch.setattr(canvas, "list_canvas_accounts", lambda: [
        {"id": "acct_1", "profile": "acct_1", "email": "one@gmail.com", "enabled": True, "status": "signed_in"},
        {"id": "acct_2", "profile": "acct_2", "email": "two@gmail.com", "enabled": True, "status": "signed_in"},
    ])
    monkeypatch.setattr(canvas, "_cooldown_until", {})
    monkeypatch.setattr(canvas, "_inflight_profiles", set())
    monkeypatch.setattr(canvas, "_rr_cursor", 0)
    synced = []
    monkeypatch.setattr(canvas, "_sync_account_status", lambda *a, **kw: synced.append((a, kw)))
    calls = []

    class FakeCdp:
        def __init__(self, reused_warm: bool, payload: dict):
            self.reused_warm = reused_warm
            self.reusable = True
            self.close_on_exit = False
            self._payload = payload

        def call(self, method, params, **kwargs):
            return {"result": {"value": self._payload}}

    acct1_calls = 0

    @contextmanager
    def connect(app_dir, target_model, timeout, force_login=False, *, allow_interactive=True):
        nonlocal acct1_calls
        profile = target_model.get("browser_profile")
        calls.append((profile, force_login, allow_interactive))
        if profile == "acct_1":
            acct1_calls += 1
            if acct1_calls == 1:
                yield FakeCdp(True, {"authenticationRequired": True, "status": 401, "error": "HTTP 401"}), "frame", 1
            else:
                raise canvas.gemini_browser_session.CanvasLoginRequired("账号已过期")
        else:
            yield FakeCdp(False, {"images": [{"data": base64.b64encode(blue).decode(), "mimeType": "image/png"}]}), "frame", 1

    monkeypatch.setattr(canvas, "_connection", connect)
    results = canvas.GeminiCanvasProvider().edit_images(AiImageEditRequest(tmp_path, model, "改为蓝色", [source]))
    assert calls == [
        ("acct_1", False, False),
        ("acct_1", False, False),
        ("acct_2", False, True),
    ]
    assert results[0]["bytes"] == blue
    assert any(args[0] == "acct_1" and kw.get("status") == "login_required" for args, kw in synced)


def test_single_account_runs_two_concurrent_requests_on_same_warm_page(tmp_path, monkeypatch, model):
    import threading
    from concurrent.futures import ThreadPoolExecutor

    monkeypatch.setattr(canvas, "is_browser_bound", lambda: True)
    monkeypatch.setattr(canvas, "list_canvas_accounts", lambda: [
        {"id": "canvas", "profile": "canvas", "email": "one@gmail.com", "enabled": True, "status": "signed_in"},
    ])
    monkeypatch.setattr(canvas, "_sync_account_status", lambda *a, **kw: None)
    monkeypatch.setattr(canvas, "_warm_contexts", {})
    monkeypatch.setattr(canvas, "_check_cache", {})
    monkeypatch.setattr(canvas, "_cooldown_until", {})
    monkeypatch.setattr(canvas, "_rate_pool", canvas.AdaptiveAccountPool(
        per_account_ceiling=canvas.SINGLE_ACCOUNT_MAX_CONCURRENCY,
        backoff_steps=canvas.CANVAS_RATE_BACKOFF_STEPS,
        decrease_factor=0.5,
        min_scale=0.5,
        increase_step=canvas.CANVAS_AIMD_INCREASE_STEP,
        increase_interval=canvas.CANVAS_AIMD_INCREASE_INTERVAL,
        jitter=lambda: 0.0,
    ))
    monkeypatch.setattr(canvas, "_profile_inflight", {})
    monkeypatch.setattr(canvas, "_profile_claims", {})
    monkeypatch.setattr(canvas, "_inflight_profiles", set())

    discover_calls = []
    probe_calls = []

    class FakePage:
        def __init__(self, page_id: str, reused_warm: bool):
            self.id = page_id
            self.reused_warm = reused_warm
            self.reusable = True
            self.close_on_exit = False
            self.account_email = "one@gmail.com"
            self.account_name = "One"

    @contextmanager
    def fake_connect(app_dir, target_model, timeout=45, *, force_login=False, allow_interactive=True, warm_page_id=""):
        yield FakePage("warm-page-1", reused_warm=(warm_page_id == "warm-page-1"))

    def fake_evaluate(cdp, expr, *, session_id="", context_id=None, timeout=20):
        if expr == "location.href":
            return model["browser_url"]
        if "data-bard-client-injected" in expr:
            probe_calls.append((cdp.id, session_id, context_id))
            return True
        return {}

    def fake_context(cdp, *, expected_url=""):
        discover_calls.append(cdp.id)
        return "frame-1", 42

    monkeypatch.setattr(canvas.gemini_browser_session, "connect_gemini_page", fake_connect)
    monkeypatch.setattr(canvas, "_evaluate", fake_evaluate)
    monkeypatch.setattr(canvas, "_canvas_context", fake_context)

    checked = canvas.check_canvas_connection(tmp_path, model)
    assert checked == {"ready_accounts": 1, "max_concurrency": 2}
    assert len(discover_calls) == 1

    # 两路请求在同一个单账号热页上真正同时进入模型请求阶段（Barrier(2) 验证并发而非串行）。
    barrier = threading.Barrier(2, timeout=5)
    effective = {**model, "browser_profile": "canvas"}

    def worker():
        with canvas._connection(tmp_path, effective, 30) as (cdp, session_id, context_id):
            barrier.wait()
            return cdp.id, session_id, context_id

    with ThreadPoolExecutor(max_workers=2) as pool:
        r1, r2 = [f.result() for f in (pool.submit(worker), pool.submit(worker))]

    assert r1 == ("warm-page-1", "frame-1", 42)
    assert r2 == ("warm-page-1", "frame-1", 42)
    assert len(discover_calls) == 1
    assert len(probe_calls) == 2

    # 触发 429 后自动降载到 1 并发；冷却过期后仍保持单并发，且不误清其他新页面缓存。
    canvas._mark_rate_limited("canvas", "HTTP 429")
    canvas._cooldown_until.clear()
    throttled_check = canvas.check_canvas_connection(tmp_path, model)
    assert throttled_check == {"ready_accounts": 1, "max_concurrency": 1}

    canvas._warm_contexts[(str(tmp_path), "canvas", "https://gemini.google.com/share/test")] = ("warm-page-2", "frame-2", 99)
    canvas._invalidate_warm_profile("canvas", page_id="warm-page-1")
    assert canvas._warm_contexts[(str(tmp_path), "canvas", "https://gemini.google.com/share/test")][0] == "warm-page-2"
    canvas._clear_rate_limit("canvas", clear_throttle=True)
    assert canvas._profile_concurrency_limit("canvas") == 2


def test_enabled_accounts_scale_concurrency_linearly_with_guardrail_and_load_spreading(tmp_path, monkeypatch, model):
    monkeypatch.setattr(canvas, "is_browser_bound", lambda: True)
    monkeypatch.setattr(canvas, "_cooldown_until", {})
    monkeypatch.setattr(canvas, "_rate_pool", canvas.AdaptiveAccountPool(jitter=lambda: 0.0))
    monkeypatch.setattr(canvas, "_check_cache", {})
    monkeypatch.setattr(canvas, "_profile_inflight", {})
    monkeypatch.setattr(canvas, "_profile_claims", {})
    monkeypatch.setattr(canvas, "_inflight_profiles", set())
    monkeypatch.setattr(canvas, "_rr_cursor", 0)

    @contextmanager
    def fake_connect(app_dir, target_model, timeout, force_login=False, *, allow_interactive=True, **_kw):
        yield object(), "f", 1

    monkeypatch.setattr(canvas, "_connection", fake_connect)

    # 2 个启用 + 1 个停用：仅启用账号参与并发（2×2 = 4），停用账号不计入。
    monkeypatch.setattr(canvas, "list_canvas_accounts", lambda: [
        {"id": "a1", "profile": "a1", "enabled": True, "status": "signed_in"},
        {"id": "a2", "profile": "a2", "enabled": True, "status": "signed_in"},
        {"id": "a3", "profile": "a3", "enabled": False, "status": "signed_in"},
    ])
    res_two = canvas.check_canvas_connection(tmp_path, model)
    assert res_two == {"ready_accounts": 2, "max_concurrency": 4}

    # 4 次连续抢占按最轻负载铺平：先 a1/a2 各 1，再 a1/a2 各 2。
    claimed = [canvas._select_candidate_profiles(model, claim_first=True)[0] for _ in range(4)]
    assert set(claimed[:2]) == {"a1", "a2"}
    assert claimed.count("a1") == 2 and claimed.count("a2") == 2
    for p in claimed:
        canvas._release_profile_claim(p)

    # 5 个启用账号时受总安全护栏 MAX_TOTAL_CONCURRENCY=8 约束，不会无限放大。
    canvas._check_cache.clear()
    monkeypatch.setattr(canvas, "list_canvas_accounts", lambda: [
        {"id": f"a{i}", "profile": f"a{i}", "enabled": True, "status": "signed_in"} for i in range(1, 6)
    ])
    res_five = canvas.check_canvas_connection(tmp_path, model)
    assert res_five == {"ready_accounts": 5, "max_concurrency": 8}


def test_adaptive_account_pool_stepped_backoff_dedup_probe_and_aimd_recovery():
    from erp_shared.adaptive_concurrency import AdaptiveAccountPool

    pool = AdaptiveAccountPool(
        per_account_ceiling=2,
        backoff_steps=(30.0, 90.0, 300.0),
        decrease_factor=0.5,
        min_scale=0.5,
        increase_step=0.25,
        increase_interval=30.0,
        jitter=lambda: 0.0,
    )
    assert pool.effective_limit("acct_1", now=100.0) == 2

    # 1. 首次 429：进入第 0 档退避（30s）且 AIMD 减半为 1 并发。
    cd1 = pool.record_rate_limit("acct_1", request_id="r1", sent_at=90.0, now=100.0)
    assert cd1.level == 0 and cd1.until == 130.0
    assert pool.effective_limit("acct_1", now=110.0) == 0

    # 2. 同批在飞请求（sent_at <= created_at）晚到 429：不重复升级退避、不重复降速。
    cd_dup = pool.record_rate_limit("acct_1", request_id="r2", sent_at=95.0, now=105.0)
    assert cd_dup.level == 0 and cd_dup.until == 130.0
    assert pool.scale_for("acct_1") == 0.5

    # 3. 冷却到期进入半开单探针态：仅放行 1 个探针，第二路并发被拦。
    assert pool.is_half_open("acct_1", now=131.0) is True
    assert pool.effective_limit("acct_1", now=131.0) == 1
    assert pool.try_claim_probe("acct_1", "probe-1", now=131.0) is True
    assert pool.try_claim_probe("acct_1", "probe-2", now=132.0) is False

    # 4. 探针异常退出释放探针位，不死锁；新探针再撞 429 才升级到第 1 档（90s）。
    pool.release_probe("acct_1", "probe-1")
    assert pool.try_claim_probe("acct_1", "probe-3", now=133.0) is True
    cd2 = pool.record_rate_limit("acct_1", request_id="probe-3", sent_at=133.0, now=135.0)
    assert cd2.level == 1 and cd2.until == 225.0

    # 5. 冷却到期后探针成功：清除冷却，并按 AIMD 间隔加性恢复（永不超保守天花板 2）。
    assert pool.try_claim_probe("acct_1", "probe-4", now=226.0) is True
    pool.record_success("acct_1", request_id="probe-4", now=230.0)
    assert pool.is_half_open("acct_1", now=230.0) is False
    assert pool.scale_for("acct_1") == 0.75
    assert pool.effective_limit("acct_1", now=230.0) == 1
    # 间隔不足 30s 的连续成功不会过快跃升。
    pool.record_success("acct_1", request_id="ok-fast", now=240.0)
    assert pool.scale_for("acct_1") == 0.75
    # 再过一个恢复间隔（>=30s）成功后回到满额 1.0 -> 恢复 2 并发且不超过天花板。
    pool.record_success("acct_1", request_id="ok-2", now=261.0)
    assert pool.scale_for("acct_1") == 1.0
    assert pool.effective_limit("acct_1", now=261.0) == 2
    pool.record_success("acct_1", request_id="ok-3", now=320.0)
    assert pool.effective_limit("acct_1", now=320.0) == 2


def test_canvas_edit_sends_aspect_ratio_and_thinking_level_and_extracts_trace(tmp_path, monkeypatch, model):
    from desktop_runtime.config import LocalConfig
    from erp_shared.browser_ai import canvas_connection_defaults
    from erp_shared.desktop import LocalImageEditRequest, local_configuration_fingerprint
    from erp_web.services import ai_model_config

    png_bytes = png("blue")
    source = tmp_path / "source.png"
    source.write_bytes(png_bytes)
    captured: list[tuple[str, dict]] = []

    def fake_run_once(self, request, model_arg, url, payload, force_login, *, allow_interactive=True):
        captured.append((url, payload))
        return (
            {
                "images": [{"mimeType": "image/png", "data": base64.b64encode(png_bytes).decode("ascii")}],
                "trace": {
                    "actual_model_version": "gemini-3.1-flash-image",
                    "finish_reason": "STOP",
                    "response_id": "resp_123",
                    "thought_summary": "Center main product and remove poster banner.",
                    "thought_image_count": 2,
                    "has_thought_signature": True,
                    "usage": {
                        "prompt_tokens": 800,
                        "output_tokens": 1400,
                        "total_tokens": 2200,
                        "thought_tokens": 210,
                        "invocation_rounds": 2,
                    },
                },
            },
            False,
            "page-1",
            "req-1",
            0.0,
        )

    monkeypatch.setattr(canvas, "is_browser_bound", lambda: False)
    monkeypatch.setattr(canvas.GeminiCanvasProvider, "_run_once", fake_run_once)
    provider = canvas.GeminiCanvasProvider()

    # 1. 3.1 Flash 支持 thinkingLevel（默认走 HIGH，可显式切 MINIMAL）与 aspectRatio，并返回规整后的统一 trace。
    out_flash = provider.edit_images(LocalImageEditRequest(
        app_dir=tmp_path,
        model={**model, "model": "gemini-3.1-flash-image-preview", "thinking_level": ""},
        prompt="重排白底主图",
        images=[{"id": "img-1", "path": str(source)}],
        aspect_ratio="1:1",
    ))
    assert captured[0][0].endswith("/models/gemini-3.1-flash-image-preview:generateContent?key=")
    assert captured[0][1]["generationConfig"]["imageConfig"] == {"aspectRatio": "1:1"}
    assert captured[0][1]["generationConfig"]["thinkingConfig"] == {"thinkingLevel": "HIGH"}
    assert captured[0][1]["generationConfig"]["maxOutputTokens"] == 32768
    assert captured[0][1]["generationConfig"]["responseModalities"] == ["IMAGE"]
    trace = out_flash[0]["trace"]
    assert trace["channel"] == "gemini_canvas"
    assert trace["requested_model"] == "gemini-3.1-flash-image-preview"
    assert trace["actual_model_version"] == "gemini-3.1-flash-image"
    assert trace["thought_image_count"] == 2
    assert trace["has_thought_signature"] is True
    assert trace["request_params"]["aspect_ratio"] == "1:1"
    assert trace["request_params"]["thinking_level"] == "high"
    assert trace["request_params"]["max_output_tokens"] == 32768
    assert trace["request_params"]["response_modalities"] == ["IMAGE"]
    assert trace["usage"]["invocation_rounds"] == 2

    out_minimal = provider.edit_images(LocalImageEditRequest(
        app_dir=tmp_path,
        model={**model, "model": "gemini-3.1-flash-image-preview", "thinking_level": "minimal"},
        prompt="重排白底主图",
        images=[{"id": "img-1", "path": str(source)}],
        aspect_ratio="3:4",
    ))
    assert captured[-1][1]["generationConfig"]["thinkingConfig"] == {"thinkingLevel": "MINIMAL"}
    assert out_minimal[0]["trace"]["request_params"]["thinking_level"] == "minimal"

    # 2. 3 Pro 与 2.5 Flash 不支持 thinkingLevel 覆盖，运行时自动省略 thinkingConfig。
    for unsupported_model in ("gemini-3-pro-image-preview", "gemini-2.5-flash-image"):
        out = provider.edit_images(LocalImageEditRequest(
            app_dir=tmp_path,
            model={**model, "model": unsupported_model, "thinking_level": "high"},
            prompt="重排白底主图",
            images=[{"id": "img-1", "path": str(source)}],
            aspect_ratio="3:4",
        ))
        _, payload = captured[-1]
        assert payload["generationConfig"]["imageConfig"] == {"aspectRatio": "3:4"}
        assert "thinkingConfig" not in payload["generationConfig"]
        assert "thinking_level" not in out[0]["trace"]["request_params"]

    # 3. LocalConfig.model 保留 thinking_level 且不破坏 local_config_fingerprint。
    local_cfg = LocalConfig(tmp_path)
    defaults = canvas_connection_defaults()
    local_cfg.update({"gemini_canvas_browser": defaults})
    effective = local_cfg.model({
        "id": "gemini_canvas_browser",
        "connection_type": "browser",
        "browser_provider": "gemini",
        "canvas_managed": True,
        "canvas_url": defaults["browser_url"],
        "model": "gemini-3.1-flash-image-preview",
        "thinking_level": "high",
        "local_connection_id": "gemini_canvas_browser",
        "local_config_fingerprint": local_configuration_fingerprint(defaults, connection_type="browser"),
    })
    assert effective["model"] == "gemini-3.1-flash-image-preview"
    assert effective["thinking_level"] == "high"

    # 4. ai_model_config 保留/校验 thinking_level 并下发候选目录。
    fixed = ai_model_config.fixed_canvas_model({"model": "gemini-3.1-flash-image-preview", "thinking_level": "HIGH"})
    assert fixed["thinking_level"] == "high"
    normalized = ai_model_config.normalize_ai_model(fixed)
    assert normalized["thinking_level"] == "high"
    with pytest.raises(ValueError, match="思考深度"):
        ai_model_config.normalize_ai_model({**fixed, "thinking_level": "ultra"})
    public = ai_model_config.public_ai_config({"ai_models": [fixed]})
    assert [m["id"] for m in public["canvas_image_models"]] == [
        "gemini-3.1-flash-image-preview",
    ]
    assert [t["value"] for t in public["canvas_thinking_levels"]] == ["", "high", "minimal"]


@pytest.mark.parametrize("trace,stage", [
    ({"prompt_block_reason": "PROHIBITED_CONTENT"}, "输入检查阶段"),
    ({"prompt_block_reason": "PROHIBITED_CONTENT", "finish_reason": "STOP"}, "输入检查阶段"),
    ({"finish_reason": "PROHIBITED_CONTENT"}, "生成阶段"),
    ({"finish_reason": "IMAGE_PROHIBITED_CONTENT"}, "生成阶段"),
])
def test_content_block_reports_stage_without_retry_or_account_change(tmp_path, monkeypatch, model, source, trace, stage):
    from unittest.mock import Mock

    monkeypatch.setattr(canvas, "_select_candidate_profiles", lambda *a, **kw: ["first", "second"])
    response = {"error": "Canvas 未返回图片：PROHIBITED_CONTENT", "trace": trace}
    run = Mock(return_value=(response, False, "page", "request", 0.0))
    sync = Mock()
    monkeypatch.setattr(canvas.GeminiCanvasProvider, "_run_once", run)
    monkeypatch.setattr(canvas, "_sync_account_status", sync)
    monkeypatch.setattr(canvas, "_sleep_cancellable", lambda _: pytest.fail("内容拦截不应重发"))
    with pytest.raises(canvas.CanvasContentBlocked, match=stage) as blocked:
        canvas.GeminiCanvasProvider().edit_images(AiImageEditRequest(tmp_path, model, "换成白底", [source]))
    assert blocked.value.code == "CANVAS_CONTENT_BLOCKED"
    assert not blocked.value.outcome_unknown
    assert "PROHIBITED_CONTENT" in str(blocked.value) and "无需重新登录" in str(blocked.value)
    assert blocked.value.trace.get("prompt_block_reason") == trace.get("prompt_block_reason")
    assert blocked.value.trace.get("finish_reason") == trace.get("finish_reason")
    assert blocked.value.trace["attempts"] == 1
    run.assert_called_once()
    sync.assert_not_called()


def test_canvas_retries_once_on_empty_max_tokens_and_preserves_failure_trace(tmp_path, monkeypatch, model):
    from erp_shared.desktop import LocalImageEditRequest

    png_bytes = png("blue")
    source = tmp_path / "source.png"
    source.write_bytes(png_bytes)
    monkeypatch.setattr(canvas, "is_browser_bound", lambda: False)
    monkeypatch.setattr(canvas, "_sleep_cancellable", lambda seconds: None)

    # 1. 首次 MAX_TOKENS 无图后自动兜底重试 1 次并成功出图。
    responses = iter([
        (
            {
                "error": "Canvas 未返回图片：MAX_TOKENS",
                "trace": {
                    "actual_model_version": "gemini-3.1-flash-image",
                    "finish_reason": "MAX_TOKENS",
                    "usage": {"prompt_tokens": 450, "thought_tokens": 2500, "output_tokens": 1600, "invocation_rounds": 4},
                },
            },
            False, "p1", "r1", 0.0,
        ),
        (
            {
                "images": [{"mimeType": "image/png", "data": base64.b64encode(png_bytes).decode("ascii")}],
                "trace": {
                    "actual_model_version": "gemini-3.1-flash-image",
                    "finish_reason": "STOP",
                    "usage": {"prompt_tokens": 450, "thought_tokens": 1800, "output_tokens": 1500, "invocation_rounds": 2},
                },
            },
            False, "p1", "r2", 0.0,
        ),
    ])
    monkeypatch.setattr(canvas.GeminiCanvasProvider, "_run_once", lambda *a, **kw: next(responses))
    out = canvas.GeminiCanvasProvider().edit_images(LocalImageEditRequest(
        app_dir=tmp_path,
        model={**model, "model": "gemini-3.1-flash-image-preview"},
        prompt="纯白主图",
        images=[{"id": "img-1", "path": str(source)}],
        aspect_ratio="3:4",
    ))
    assert out[0]["bytes"] == png_bytes
    assert out[0]["trace"]["attempts"] == 2
    assert out[0]["trace"]["retried_reasons"] == ["empty_image_max_tokens"]

    # 2. 重试后仍 MAX_TOKENS：抛出带完整 trace 的 CanvasGenerationError 与可读中文错误。
    always_max = (
        {
            "error": "Canvas 未返回图片：MAX_TOKENS",
            "trace": {
                "actual_model_version": "gemini-3.1-flash-image",
                "finish_reason": "MAX_TOKENS",
                "usage": {"prompt_tokens": 450, "thought_tokens": 2900, "output_tokens": 1650, "invocation_rounds": 4},
            },
        },
        False, "p1", "r3", 0.0,
    )
    monkeypatch.setattr(canvas.GeminiCanvasProvider, "_run_once", lambda *a, **kw: always_max)
    with pytest.raises(canvas.CanvasGenerationError, match="MAX_TOKENS") as exc_info:
        canvas.GeminiCanvasProvider().edit_images(LocalImageEditRequest(
            app_dir=tmp_path,
            model={**model, "model": "gemini-3.1-flash-image-preview"},
            prompt="纯白主图",
            images=[{"id": "img-1", "path": str(source)}],
            aspect_ratio="3:4",
        ))
    assert exc_info.value.finish_reason == "MAX_TOKENS"
    assert exc_info.value.trace["finish_reason"] == "MAX_TOKENS"
    assert exc_info.value.trace["attempts"] == 2
    assert exc_info.value.trace["retried_reasons"] == ["empty_image_max_tokens"]
    assert exc_info.value.trace["usage"]["invocation_rounds"] == 4


def test_saturated_accounts_claim_first_freed_account_without_hol_blocking_and_exclude_wait_from_elapsed_ms(
    tmp_path, monkeypatch, model, source,
):
    from concurrent.futures import ThreadPoolExecutor
    import threading
    import time

    blue = png("blue")
    monkeypatch.setattr(canvas, "is_browser_bound", lambda: True)
    monkeypatch.setattr(canvas, "list_canvas_accounts", lambda: [
        {"id": "a1", "profile": "a1", "email": "one@gmail.com", "enabled": True, "status": "signed_in"},
        {"id": "a2", "profile": "a2", "email": "two@gmail.com", "enabled": True, "status": "signed_in"},
    ])
    monkeypatch.setattr(canvas, "_sync_account_status", lambda *a, **kw: None)
    monkeypatch.setattr(canvas, "_warm_contexts", {})
    monkeypatch.setattr(canvas, "_check_cache", {})
    monkeypatch.setattr(canvas, "_cooldown_until", {})
    monkeypatch.setattr(canvas, "_rate_pool", canvas.AdaptiveAccountPool(jitter=lambda: 0.0))
    monkeypatch.setattr(canvas, "_profile_inflight", {})
    monkeypatch.setattr(canvas, "_profile_claims", {})
    monkeypatch.setattr(canvas, "_inflight_profiles", set())
    monkeypatch.setattr(canvas, "_rr_cursor", 0)

    a1_release = threading.Event()
    a2_first_release = threading.Event()
    a2_second_release = threading.Event()
    all_four_entered = threading.Event()
    enter_lock = threading.Lock()
    entered_profiles: list[str] = []
    fifth_profile: list[str] = []

    class FakePage:
        def __init__(self, profile: str):
            self.id = f"warm-{profile}"
            self.profile = profile
            self.reused_warm = False
            self.reusable = True
            self.close_on_exit = False
            self.account_email = f"{profile}@gmail.com"
            self.account_name = profile

    @contextmanager
    def fake_connect(app_dir, target_model, timeout=45, *, force_login=False, allow_interactive=True, warm_page_id=""):
        profile = str(target_model.get("browser_profile") or "a1")
        yield FakePage(profile)

    def fake_evaluate(cdp, expr, *, session_id="", context_id=None, timeout=20):
        if expr == "location.href":
            return model["browser_url"]
        if "data-bard-client-injected" in expr:
            return True
        with enter_lock:
            idx = len(entered_profiles)
            entered_profiles.append(cdp.profile)
            if len(entered_profiles) == 4:
                all_four_entered.set()
        if idx < 4:
            if cdp.profile == "a1":
                assert a1_release.wait(5)
            elif entered_profiles[:idx + 1].count("a2") == 1:
                assert a2_first_release.wait(5)
            else:
                assert a2_second_release.wait(5)
        else:
            fifth_profile.append(cdp.profile)
        return {
            "images": [{"data": base64.b64encode(blue).decode(), "mimeType": "image/png"}],
            "trace": {"actual_model_version": "gemini-3.1-flash-image", "finish_reason": "STOP"},
        }

    monkeypatch.setattr(canvas.gemini_browser_session, "connect_gemini_page", fake_connect)
    monkeypatch.setattr(canvas, "_evaluate", fake_evaluate)
    monkeypatch.setattr(canvas, "_canvas_context", lambda cdp, *, expected_url="", **_kw: ("frame-1", 1))

    provider = canvas.GeminiCanvasProvider()
    req = AiImageEditRequest(tmp_path, model, "改为蓝色", [source])
    with ThreadPoolExecutor(max_workers=5) as pool:
        first_four = [pool.submit(provider.edit_images, req) for _ in range(4)]
        try:
            assert all_four_entered.wait(5)
            assert entered_profiles.count("a1") == 2 and entered_profiles.count("a2") == 2
            # 此时 a1、a2 全部 2/2 饱和，且 _rr_cursor 已轮转回 a1（4 % 2 == 0）。
            # 提交第 5 路请求并让其等待 180ms，再只释放 a2 的 1 个槽位（a1 仍保持 2/2 满载）：
            # 第 5 路应立刻领取空闲的 a2 完成，而不是钉死在 a1 上发生跨账号队头阻塞；且 elapsed_ms 不应包含排队耗时。
            fifth_fut = pool.submit(provider.edit_images, req)
            time.sleep(0.18)
            assert not fifth_fut.done()
            a2_first_release.set()
            fifth_result = fifth_fut.result(timeout=5)
            assert fifth_profile == ["a2"]
            assert fifth_result[0]["trace"]["elapsed_ms"] < 150
        finally:
            a2_first_release.set()
            a2_second_release.set()
            a1_release.set()
        for fut in first_four:
            assert fut.result(timeout=5)[0]["bytes"] == blue


def test_logout_canvas_account_checks_busy_and_clears_runtime_state(monkeypatch, tmp_path):
    monkeypatch.setattr(canvas, "is_browser_bound", lambda: True)
    monkeypatch.setattr(canvas, "_cooldown_until", {"acct_1": canvas.time.monotonic() + 120})
    pool = canvas.AdaptiveAccountPool(jitter=lambda: 0.0)
    pool.record_rate_limit("acct_1", request_id="r1", sent_at=0.0, now=canvas.time.monotonic())
    monkeypatch.setattr(canvas, "_rate_pool", pool)
    monkeypatch.setattr(canvas, "_warm_contexts", {
        (str(tmp_path), "acct_1", "https://gemini.google.com/share/test"): ("p1", "f", 1),
        (str(tmp_path), "acct_2", "https://gemini.google.com/share/test"): ("p2", "f", 2),
    })
    monkeypatch.setattr(canvas, "_last_synced_status", {"acct_1": ("a@gmail.com", "A", "signed_in", "")})
    monkeypatch.setattr(canvas, "_check_cache", {(str(tmp_path), "u", ("acct_1",)): (canvas.time.monotonic() + 60, 1, 2)})
    monkeypatch.setattr(canvas, "_profile_inflight", {})
    monkeypatch.setattr(canvas, "_profile_claims", {})
    monkeypatch.setattr(canvas, "_inflight_profiles", set())
    monkeypatch.setattr(canvas, "_exclusive_profiles", set())

    ipc_calls = []

    def fake_request(action, **kw):
        ipc_calls.append((action, kw))
        return {
            "owner_hash": "owner-a",
            "accounts": [{"id": "acct_2", "profile": "acct_2", "status": "signed_in", "enabled": True}],
        }

    monkeypatch.setattr(canvas.embedded_browser, "request", fake_request)

    # 在途或已抢占的账号拒绝注销。
    canvas._profile_inflight["acct_1"] = 1
    with pytest.raises(RuntimeError, match="正在执行修图任务"):
        canvas.logout_canvas_account("acct_1")
    canvas._profile_inflight.clear()

    canvas._claim_profile("acct_1")
    with pytest.raises(RuntimeError, match="正在执行修图任务"):
        canvas.logout_canvas_account("acct_1")
    canvas._release_profile_claim("acct_1")
    assert ipc_calls == []

    # 空闲账号可正常注销，且清理冷却、AIMD 降载、热页缓存与状态同步缓存，不影响其他账号。
    out = canvas.logout_canvas_account("acct_1")
    assert out["ok"] is True
    assert [item["profile"] for item in out["accounts"]] == ["acct_2"]
    assert ipc_calls == [("canvas_account_logout", {"timeout": 15, "profile": "acct_1"})]
    assert "acct_1" not in canvas._cooldown_until
    assert canvas._rate_pool.scale_for("acct_1") == 1.0
    assert "acct_1" not in canvas._last_synced_status
    assert canvas._check_cache == {}
    assert list(canvas._warm_contexts.keys()) == [(str(tmp_path), "acct_2", "https://gemini.google.com/share/test")]
    assert "acct_1" not in canvas._exclusive_profiles


def test_multi_account_preflight_skips_expired_without_popup_and_falls_back_once_when_all_expired(
    tmp_path, monkeypatch, model,
):
    monkeypatch.setattr(canvas, "is_browser_bound", lambda: True)
    monkeypatch.setattr(canvas, "_cooldown_until", {})
    monkeypatch.setattr(canvas, "_rate_pool", canvas.AdaptiveAccountPool(jitter=lambda: 0.0))
    monkeypatch.setattr(canvas, "_check_cache", {})
    monkeypatch.setattr(canvas, "_profile_inflight", {})
    monkeypatch.setattr(canvas, "_profile_claims", {})
    monkeypatch.setattr(canvas, "_inflight_profiles", set())
    monkeypatch.setattr(canvas, "_rr_cursor", 0)

    registry = [
        {"id": "acct_1", "profile": "acct_1", "enabled": True, "status": "signed_in"},
        {"id": "acct_2", "profile": "acct_2", "enabled": True, "status": "signed_in"},
    ]
    monkeypatch.setattr(canvas, "list_canvas_accounts", lambda: [dict(item) for item in registry])

    def fake_sync(profile, **kw):
        for item in registry:
            if item["profile"] == profile and kw.get("status"):
                item["status"] = kw["status"]
                item["last_checked_at"] = canvas._utc_now()
        return {}

    monkeypatch.setattr(canvas, "_sync_account_status", fake_sync)

    # 1. 一好一坏：并行预检均不弹登录窗，坏账号写入 login_required，返回健康账号并发并命中后续缓存。
    calls = []

    @contextmanager
    def partial_expired(app_dir, target_model, timeout, force_login=False, *, allow_interactive=True, **_kw):
        profile = target_model["browser_profile"]
        calls.append((profile, allow_interactive))
        if profile == "acct_1":
            raise canvas.gemini_browser_session.CanvasLoginRequired("会话已过期")
        yield object(), "f", 1

    monkeypatch.setattr(canvas, "_connection", partial_expired)
    res = canvas.check_canvas_connection(tmp_path, model)
    assert res == {"ready_accounts": 1, "max_concurrency": 2}
    assert all(flag is False for _, flag in calls)
    assert registry[0]["status"] == "login_required"
    assert canvas._select_candidate_profiles(model) == ["acct_2"]
    calls.clear()
    assert canvas.check_canvas_connection(tmp_path, model) == {"ready_accounts": 1, "max_concurrency": 2}
    assert calls == []

    # 2. 全部过期：先静默检查全部账号，再仅对最后一个过期账号发起一次交互登录兜底。
    canvas._check_cache.clear()
    for item in registry:
        item["status"] = "signed_in"
    all_calls = []

    @contextmanager
    def all_expired_then_login(app_dir, target_model, timeout, force_login=False, *, allow_interactive=True, **_kw):
        profile = target_model["browser_profile"]
        all_calls.append((profile, allow_interactive))
        if not allow_interactive:
            raise canvas.gemini_browser_session.CanvasLoginRequired("会话已过期")
        fake_sync(profile, status="signed_in")
        yield object(), "f", 1

    monkeypatch.setattr(canvas, "_connection", all_expired_then_login)
    recovered = canvas.check_canvas_connection(tmp_path, model)
    assert recovered == {"ready_accounts": 1, "max_concurrency": 2}
    assert len([c for c in all_calls if c[1] is False]) == 2
    assert len([c for c in all_calls if c[1] is True]) == 1


@pytest.mark.parametrize("prep_exc,expected_reason,expect_login_sync", [
    (canvas.gemini_browser_session.CanvasLoginRequired("登录失效"), "login_required_switch_account", True),
    (canvas.CanvasPreparationError("未检测到 Canvas 预览"), "prep_error_switch_account", False),
    (canvas.gemini_browser_session.CanvasPreparationTimeout("准备超时"), "prep_error_switch_account", False),
])
def test_edit_images_fails_over_on_preparation_errors_without_blocking_popup(
    tmp_path, monkeypatch, model, source, prep_exc, expected_reason, expect_login_sync,
):
    blue = png("blue")
    monkeypatch.setattr(canvas, "is_browser_bound", lambda: True)
    monkeypatch.setattr(canvas, "list_canvas_accounts", lambda: [
        {"id": "acct_1", "profile": "acct_1", "enabled": True, "status": "signed_in"},
        {"id": "acct_2", "profile": "acct_2", "enabled": True, "status": "signed_in"},
    ])
    monkeypatch.setattr(canvas, "_cooldown_until", {})
    monkeypatch.setattr(canvas, "_rate_pool", canvas.AdaptiveAccountPool(jitter=lambda: 0.0))
    monkeypatch.setattr(canvas, "_profile_inflight", {})
    monkeypatch.setattr(canvas, "_profile_claims", {})
    monkeypatch.setattr(canvas, "_inflight_profiles", set())
    monkeypatch.setattr(canvas, "_rr_cursor", 0)
    synced = []
    monkeypatch.setattr(canvas, "_sync_account_status", lambda *a, **kw: synced.append((a, kw)))
    calls = []

    class FakeCdp:
        def call(self, method, params, **kwargs):
            return {"result": {"value": {"images": [{"data": base64.b64encode(blue).decode(), "mimeType": "image/png"}]}}}

    @contextmanager
    def connect(app_dir, target_model, timeout, force_login=False, *, allow_interactive=True):
        profile = target_model["browser_profile"]
        calls.append((profile, allow_interactive))
        if profile == "acct_1":
            raise prep_exc
        yield FakeCdp(), "frame", 1

    monkeypatch.setattr(canvas, "_connection", connect)
    results = canvas.GeminiCanvasProvider().edit_images(AiImageEditRequest(tmp_path, model, "改为蓝色", [source]))
    assert results[0]["bytes"] == blue
    assert calls == [("acct_1", False), ("acct_2", True)]
    assert results[0]["trace"]["retried_reasons"] == [expected_reason]
    marked = any(args[0] == "acct_1" and kw.get("status") == "login_required" for args, kw in synced)
    assert marked is expect_login_sync


def test_select_candidate_skips_login_required_and_decorate_clears_expired_rate_limit(monkeypatch, model):
    monkeypatch.setattr(canvas, "is_browser_bound", lambda: True)
    monkeypatch.setattr(canvas, "_cooldown_until", {})
    monkeypatch.setattr(canvas, "_rate_pool", canvas.AdaptiveAccountPool(jitter=lambda: 0.0))
    monkeypatch.setattr(canvas, "_profile_inflight", {"acct_2": 1})
    monkeypatch.setattr(canvas, "_profile_claims", {})
    monkeypatch.setattr(canvas, "_inflight_profiles", set())
    monkeypatch.setattr(canvas, "_exclusive_profiles", set())
    monkeypatch.setattr(canvas, "_rr_cursor", 0)

    # 冷却已过期的 rate_limited 装饰为 signed_in 并清空旧错误；Python 侧在途态体现在 busy。
    decorated = canvas._decorate_accounts([
        {"id": "acct_1", "profile": "acct_1", "status": "rate_limited", "last_error": "HTTP 429", "busy": False},
        {"id": "acct_2", "profile": "acct_2", "status": "signed_in", "busy": False},
    ])
    assert decorated[0]["status"] == "signed_in"
    assert decorated[0]["last_error"] == ""
    assert decorated[0]["cooldown_seconds"] == 0
    assert decorated[1]["busy"] is True

    # 全部启用账号都待登录时，允许重新核验，不再永久阻断。
    monkeypatch.setattr(canvas, "list_canvas_accounts", lambda: [
        {"id": "acct_1", "profile": "acct_1", "enabled": True, "status": "login_required"},
        {"id": "acct_2", "profile": "acct_2", "enabled": True, "status": "signed_out"},
    ])
    assert set(canvas._select_candidate_profiles(model)) == {"acct_1", "acct_2"}

    # 仅一个 login_required、另一个在冷却中时，报冷却而不把 login_required 拉去弹窗。
    canvas._cooldown_until["acct_2"] = canvas.time.monotonic() + 25
    monkeypatch.setattr(canvas, "list_canvas_accounts", lambda: [
        {"id": "acct_1", "profile": "acct_1", "enabled": True, "status": "login_required"},
        {"id": "acct_2", "profile": "acct_2", "enabled": True, "status": "rate_limited"},
    ])
    with pytest.raises(RuntimeError, match="限流冷却中"):
        canvas._select_candidate_profiles(model)


def test_default_profile_fallback_and_owner_switch_reset_and_removed_profile_cleanup(tmp_path, monkeypatch, model):
    monkeypatch.setattr(canvas, "is_browser_bound", lambda: True)
    monkeypatch.setattr(canvas, "_active_owner_hash", "")
    monkeypatch.setattr(canvas, "_cooldown_until", {})
    pool = canvas.AdaptiveAccountPool(jitter=lambda: 0.0)
    monkeypatch.setattr(canvas, "_rate_pool", pool)
    monkeypatch.setattr(canvas, "_warm_contexts", {})
    monkeypatch.setattr(canvas, "_last_synced_status", {})
    monkeypatch.setattr(canvas, "_check_cache", {})
    monkeypatch.setattr(canvas, "_rr_cursor", 3)

    # 缺失 browser_profile 时统一回落到 canvas。
    assert canvas._resolve_profile(model) == "canvas"

    # 首次读取记录 owner-1，随后写入 owner-1 的冷却与缓存。
    monkeypatch.setattr(canvas.embedded_browser, "request", lambda action, **kw: {
        "owner_hash": "owner-1",
        "accounts": [{"id": "canvas", "profile": "canvas", "status": "signed_in", "enabled": True}],
    })
    assert len(canvas.list_canvas_accounts()) == 1
    canvas._cooldown_until["canvas"] = canvas.time.monotonic() + 90
    pool.record_rate_limit("canvas", request_id="r1", sent_at=0.0, now=canvas.time.monotonic())
    canvas._warm_contexts[(str(tmp_path), "canvas", "u")] = ("p1", "f", 1)
    canvas._last_synced_status["canvas"] = ("a@gmail.com", "A", "signed_in", "")
    canvas._check_cache[(str(tmp_path), "u", ("canvas",))] = (canvas.time.monotonic() + 60, 1, 2)

    # 切换 ERP 账号（owner-2）后，owner-1 的内存状态全部清空。
    monkeypatch.setattr(canvas.embedded_browser, "request", lambda action, **kw: {
        "owner_hash": "owner-2",
        "accounts": [{"id": "canvas", "profile": "canvas", "status": "signed_in", "enabled": True}],
    })
    accounts_b = canvas.list_canvas_accounts()
    assert accounts_b[0]["status"] == "signed_in"
    assert canvas._cooldown_until == {}
    assert pool.scale_for("canvas") == 1.0
    assert canvas._warm_contexts == {}
    assert canvas._last_synced_status == {}
    assert canvas._check_cache == {}
    assert canvas._rr_cursor == 0

    # 去重返回 removed_profiles 时自动清理旧会话缓存，only_if_exists 未命中时不写入 _last_synced_status。
    canvas._cooldown_until["old_acct"] = canvas.time.monotonic() + 60
    canvas._warm_contexts[(str(tmp_path), "old_acct", "u")] = ("p-old", "f", 1)
    canvas._last_synced_status["old_acct"] = ("a@gmail.com", "A", "signed_in", "")
    monkeypatch.setattr(canvas.embedded_browser, "request", lambda action, **kw: {
        "owner_hash": "owner-2",
        "account": {"profile": "new_acct"},
        "removed_profiles": ["old_acct"],
        "accounts": [],
    })
    canvas._sync_account_status("new_acct", email="a@gmail.com", name="A", status="signed_in", force=True)
    assert "old_acct" not in canvas._cooldown_until
    assert "old_acct" not in canvas._last_synced_status
    assert canvas._warm_contexts == {}

    seen_payloads = []

    def skip_missing(action, **kw):
        seen_payloads.append(kw)
        return {"owner_hash": "owner-2", "account": None, "removed_profiles": [], "accounts": []}

    monkeypatch.setattr(canvas.embedded_browser, "request", skip_missing)
    canvas._sync_account_status("gone_acct", status="login_required", only_if_exists=True, force=True)
    assert seen_payloads[0]["only_if_exists"] is True
    assert "gone_acct" not in canvas._last_synced_status


def test_canvas_context_does_not_reveal_window_when_allow_reveal_false(monkeypatch):
    from unittest.mock import Mock
    page = Mock()
    clock = [0.0]
    monkeypatch.setattr(canvas.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(canvas.time, "sleep", lambda _: clock.__setitem__(0, clock[0] + 5))
    page.call.return_value = {}
    with pytest.raises(canvas.CanvasPreparationError, match="未检测到 Canvas 应用预览"):
        canvas._canvas_context(page, timeout=20, allow_reveal=False)
    page.show.assert_not_called()


def test_multi_account_preflight_retries_transient_prep_error_with_shorter_timeout_and_logs(
    tmp_path, monkeypatch, model, caplog,
):
    import logging

    monkeypatch.setattr(canvas, "is_browser_bound", lambda: True)
    monkeypatch.setattr(canvas, "_sleep_cancellable", lambda seconds: None)
    monkeypatch.setattr(canvas, "_cooldown_until", {})
    monkeypatch.setattr(canvas, "_rate_pool", canvas.AdaptiveAccountPool(jitter=lambda: 0.0))
    monkeypatch.setattr(canvas, "_check_cache", {})
    monkeypatch.setattr(canvas, "_profile_inflight", {})
    monkeypatch.setattr(canvas, "_profile_claims", {})
    monkeypatch.setattr(canvas, "_inflight_profiles", set())
    monkeypatch.setattr(canvas, "_rr_cursor", 0)
    monkeypatch.setattr(canvas, "_sync_account_status", lambda *a, **kw: {})
    monkeypatch.setattr(canvas, "list_canvas_accounts", lambda: [
        {"id": "acct_1", "profile": "acct_1", "enabled": True, "status": "signed_in"},
        {"id": "acct_2", "profile": "acct_2", "enabled": True, "status": "signed_in"},
        {"id": "acct_3", "profile": "acct_3", "enabled": True, "status": "signed_in"},
    ])

    seen: list[tuple[str, bool, float | None, bool]] = []
    acct1_attempts = 0

    @contextmanager
    def fake_connect(
        app_dir, target_model, timeout, force_login=False, *,
        allow_interactive=True, preview_timeout=None, use_warm=True,
    ):
        nonlocal acct1_attempts
        profile = target_model["browser_profile"]
        seen.append((profile, allow_interactive, preview_timeout, use_warm))
        if profile == "acct_3":
            raise canvas.gemini_browser_session.CanvasLoginRequired("已过期")
        if profile == "acct_1":
            acct1_attempts += 1
            if acct1_attempts == 1:
                raise canvas.CanvasPreparationError("未检测到 Canvas 应用预览")
        yield object(), "f", 1

    monkeypatch.setattr(canvas, "_connection", fake_connect)
    with caplog.at_level(logging.INFO, logger=canvas.logger.name):
        res = canvas.check_canvas_connection(tmp_path, model)

    # acct_1 首次冷启动超时后自动关闭重开（use_warm=False）成功，最终恢复 2 账号 4 并发；acct_3 过期不重试。
    assert res == {"ready_accounts": 2, "max_concurrency": 4}
    acct1_calls = [row for row in seen if row[0] == "acct_1"]
    assert acct1_calls == [
        ("acct_1", False, canvas.MULTI_ACCOUNT_WARMUP_PREVIEW_SECONDS, True),
        ("acct_1", False, canvas.MULTI_ACCOUNT_WARMUP_PREVIEW_SECONDS, False),
    ]
    assert len([row for row in seen if row[0] == "acct_3"]) == 1
    assert any("acct_1" in rec.message and "重开重试" in rec.message for rec in caplog.records)
    assert any("acct_3" in rec.message and "需要登录或验证" in rec.message for rec in caplog.records)


def test_four_idle_accounts_recover_serially_on_fresh_hidden_pages(tmp_path, monkeypatch, model):
    from threading import Barrier, get_ident
    from unittest.mock import Mock

    accounts = [{"profile": f"acct_{i}", "enabled": True, "status": "signed_in"} for i in range(4)]
    monkeypatch.setattr(canvas, "list_canvas_accounts", lambda: accounts)
    monkeypatch.setattr(canvas, "is_browser_bound", lambda: True)
    monkeypatch.setattr(canvas, "_sync_account_status", Mock())
    monkeypatch.setattr(canvas, "_check_cache", {})
    monkeypatch.setattr(canvas, "_warm_contexts", {})
    monkeypatch.setattr(canvas, "_rr_cursor", 0)
    monkeypatch.setattr(canvas, "_cooldown_until", {})
    monkeypatch.setattr(canvas, "_rate_pool", canvas.AdaptiveAccountPool())
    monkeypatch.setattr(canvas.gemini_browser_session, "_auth_state", lambda page: "signed_in")
    monkeypatch.setattr(canvas, "_verify_page", lambda *_: None)
    actions = []
    first_pass = Barrier(4, timeout=4)
    caller = get_ident()

    def request(action, **params):
        actions.append((action, params))
        if action == "open":
            assert not params.get("show") and not params.get("initial_url")
            return ("fresh-" if params.get("fresh") else "cold-") + params["profile"]
        assert action in {"close", "release_canvas"}

    def context(page, **kwargs):
        assert not kwargs.get("allow_reveal")
        if page.id.startswith("cold-"):
            first_pass.wait()
            raise canvas.CanvasPreviewError("未检测到 Canvas 应用预览")
        assert get_ident() == caller
        assert sum(action == "close" for action, _ in actions) == 4
        return "frame", 1

    monkeypatch.setattr(canvas.gemini_browser_session, "request", request)
    monkeypatch.setattr(canvas.embedded_browser, "request", request)
    monkeypatch.setattr(canvas, "_canvas_context", context)
    assert canvas.check_canvas_connection(tmp_path, model) == {"ready_accounts": 4, "max_concurrency": 8}
    assert [act for act, _ in actions[-8:]] == ["open", "release_canvas"] * 4
    assert {kw["profile"] for act, kw in actions if act == "open" and kw.get("fresh")} == {
        item["profile"] for item in accounts
    }
    assert all(kw["status"] == "signed_in" for _, kw in canvas._sync_account_status.call_args_list)
    canvas.check_canvas_connection(tmp_path, model)
    assert len(actions) == 16


def test_recovery_stops_on_cancellation_and_does_not_mark_login_expired(tmp_path, monkeypatch, model):
    from threading import Event
    from desktop_runtime.operation import bind_operation
    from unittest.mock import Mock

    accounts = [{"profile": key, "status": "signed_in"} for key in ("healthy1", "healthy2")]
    monkeypatch.setattr(canvas, "list_canvas_accounts", lambda: accounts)
    cancel = Event()
    sync = Mock()
    monkeypatch.setattr(canvas, "_sync_account_status", sync)
    retries = []

    @contextmanager
    def connect(_app_dir, effective, timeout, **kwargs):
        if not kwargs["use_warm"]:
            retries.append(effective["browser_profile"])
            cancel.set()
        raise canvas.CanvasPreviewError("预览加载失败")
        yield

    monkeypatch.setattr(canvas, "_connection", connect)
    with bind_operation(cancel, 60), pytest.raises(RuntimeError, match="取消"):
        canvas._warm_canvas_profiles(tmp_path, model, 45, ["healthy1", "healthy2"], accounts)
    assert retries == ["healthy1"]
    sync.assert_not_called()


def test_single_image_rebuilds_only_before_submission_and_never_replays_unknown_result(tmp_path, monkeypatch, model, source):
    from contextlib import ExitStack
    from unittest.mock import Mock

    opens = []
    page = Mock(id="recovered", reused_warm=False, account_email="", account_name="")
    page.call.side_effect = TimeoutError("响应超时")

    def prepare(*args, **kwargs):
        opens.append(kwargs["use_warm"])
        if kwargs["use_warm"]:
            raise canvas.CanvasPreviewError("预览加载失败")
        return ExitStack(), page, "preview", 1

    monkeypatch.setattr(canvas, "_open_and_prepare", prepare)
    monkeypatch.setattr(canvas, "_warm_contexts", {})
    monkeypatch.setattr(canvas, "_check_cache", {})
    monkeypatch.setattr(canvas, "_rate_pool", canvas.AdaptiveAccountPool())
    monkeypatch.setattr(canvas, "_cooldown_until", {})
    with pytest.raises(RuntimeError, match="结果未知"):
        canvas.GeminiCanvasProvider().edit_images(AiImageEditRequest(tmp_path, model, "改为蓝色", [source]))
    assert opens == [True, False]
    assert not canvas._warm_contexts
    assert page.call.call_count == 1
    assert "generateContent" in page.call.call_args.args[1]["expression"]


def test_account_disabled_during_initial_preflight_is_not_reopened_or_updated(tmp_path, monkeypatch, model):
    from unittest.mock import Mock
    accounts = [{"profile": "a", "status": "signed_in"}, {"profile": "b", "status": "signed_in"}]
    monkeypatch.setattr(canvas, "list_canvas_accounts", lambda: [accounts[0], {**accounts[1], "enabled": False}])
    sync = Mock()
    monkeypatch.setattr(canvas, "_sync_account_status", sync)
    attempts = []

    @contextmanager
    def connect(_app_dir, effective, timeout, **kwargs):
        attempts.append(effective["browser_profile"])
        if effective["browser_profile"] == "b":
            raise canvas.CanvasPreviewError("预览加载失败")
        yield object(), "", 1

    monkeypatch.setattr(canvas, "_connection", connect)
    ready, _ = canvas._warm_canvas_profiles(tmp_path, model, 45, ["a", "b"], accounts)
    assert ready == ["a"] and sorted(attempts) == ["a", "b"]
    sync.assert_not_called()


def test_recheck_stale_login_states_and_skip_disabled_or_restricted_accounts(tmp_path, monkeypatch, model):
    registry = [
        {"profile": "active", "status": "signed_in"},
        {"profile": "stale", "status": "login_required", "last_checked_at": "2021-01-01T00:00:00Z"},
        {"profile": "recent", "status": "login_required", "last_checked_at": canvas._utc_now()},
        {"profile": "disabled", "status": "signed_out", "enabled": False},
        {"profile": "restricted", "status": "restricted"},
    ]
    monkeypatch.setattr(canvas, "is_browser_bound", lambda: True)
    monkeypatch.setattr(canvas, "list_canvas_accounts", lambda: registry)
    monkeypatch.setattr(canvas, "_check_cache", {})
    monkeypatch.setattr(canvas, "_warm_contexts", {(str(tmp_path), "stale", model["browser_url"]): ("gone", "", 1)})
    attempts = []

    @contextmanager
    def connect(_app_dir, effective, timeout, **kwargs):
        attempts.append((effective["browser_profile"], kwargs["allow_interactive"]))
        yield object(), "", 1

    monkeypatch.setattr(canvas, "_connection", connect)
    assert canvas.check_canvas_connection(tmp_path, model)["ready_accounts"] == 2
    assert set(attempts) == {("active", False), ("stale", False)}
    assert not canvas._warm_contexts
    assert canvas._select_candidate_profiles(model) == ["active"]


def test_channel_error_keeps_verified_new_account_and_manual_preview_is_explicit(tmp_path, monkeypatch, model):
    attempts, saved = [], []

    @contextmanager
    def connect(_app_dir, effective, timeout, **kwargs):
        attempts.append(kwargs)
        exc = canvas.CanvasPreviewError("预览加载失败")
        exc.email = "verified@example.com"
        raise exc
        yield

    monkeypatch.setattr(canvas, "_connection", connect)
    monkeypatch.setattr(canvas, "_sync_account_status", lambda profile, **kw: saved.append((profile, kw)))
    monkeypatch.setattr(canvas, "list_canvas_accounts", lambda: [])
    result = canvas.login_canvas_account(tmp_path, model, force_login=True)
    assert not result["ok"] and not result.get("login_required")
    assert attempts[0]["new_account"] and not attempts[0]["open_preview"]
    profile, account = saved[0]
    assert account["email"] == "verified@example.com" and account["status"] == "signed_in"
    assert account["last_error"] == "预览加载失败" and not account["only_if_exists"]
    canvas.login_canvas_account(tmp_path, model, profile=profile, check_only=True)
    canvas.login_canvas_account(tmp_path, model, profile=profile, force_login=True)
    canvas.login_canvas_account(tmp_path, model, profile=profile)
    assert [item["open_preview"] for item in attempts] == [False, False, False, True]
    assert not attempts[-1]["use_warm"] and not attempts[-1]["force_login"]


def test_shared_app_confirmation_reclicks_if_dialog_persists_without_preview_context(monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(canvas.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(canvas.time, "sleep", lambda _: clock.__setitem__(0, clock[0] + 3.0))
    expected = "https://gemini.google.com/share/test"
    confirmations = []

    class Cdp:
        def call(self, method, params=None, *, on_event=None, **kwargs):
            if method == "Runtime.evaluate":
                if canvas._SHARED_APP_CONTINUE_SCRIPT in params["expression"]:
                    confirmations.append(clock[0])
                    return {"result": {"value": True}}
                return {"result": {"value": True}}
            if method == "Page.getFrameTree" and len(confirmations) == 2:
                on_event({"method": "Runtime.executionContextCreated", "params": {"context": {
                    "id": 9, "origin": "https://a.scf.usercontent.goog", "auxData": {"isDefault": True},
                }}})
            return {}

    assert canvas._canvas_context(Cdp(), timeout=20, expected_url=expected, allow_reveal=False) == ("", 9)
    assert len(confirmations) == 2
    assert confirmations[1] - confirmations[0] >= canvas.CONSENT_RECLICK_INTERVAL_SECONDS


def test_multi_account_warmup_syncs_restricted_and_prep_error_to_account_status(monkeypatch, tmp_path, caplog):
    import logging
    model = {"browser_provider": "gemini", "browser_url": "https://gemini.google.com/share/test"}
    monkeypatch.setattr(canvas, "is_browser_bound", lambda: True)
    monkeypatch.setattr(canvas, "_sleep_cancellable", lambda _seconds: None)
    monkeypatch.setattr(canvas, "list_canvas_accounts", lambda: [
        {"id": "acct_ok", "profile": "acct_ok", "enabled": True, "status": "signed_in"},
        {"id": "acct_restricted", "profile": "acct_restricted", "enabled": True, "status": "signed_in"},
        {"id": "acct_timeout", "profile": "acct_timeout", "enabled": True, "status": "signed_in"},
    ])
    synced: list[tuple[str, str, str]] = []
    monkeypatch.setattr(
        canvas,
        "_sync_account_status",
        lambda profile, *, status="signed_in", last_error="", **_kw: synced.append((profile, status, last_error)),
    )

    seen_timeouts: list[tuple[str, int, float | None]] = []

    @contextmanager
    def fake_connect(
        app_dir, target_model, timeout, force_login=False, *,
        allow_interactive=True, preview_timeout=None, use_warm=True,
    ):
        profile = target_model["browser_profile"]
        seen_timeouts.append((profile, timeout, preview_timeout))
        if profile == "acct_restricted":
            raise canvas.gemini_browser_session.CanvasAccountRestricted("账号受 Google 限制")
        if profile == "acct_timeout":
            raise canvas.CanvasPreparationError("未检测到 Canvas 应用预览")
        yield object(), "f", 1

    monkeypatch.setattr(canvas, "_connection", fake_connect)
    with caplog.at_level(logging.INFO, logger=canvas.logger.name):
        res = canvas.check_canvas_connection(tmp_path, model, timeout=30)

    assert res == {"ready_accounts": 1, "max_concurrency": 2}
    # 多账号预热自动把打开超时提升到至少 45s，预览等待使用放宽后的 45s。
    assert all(open_t >= 45 and prev_t == canvas.MULTI_ACCOUNT_WARMUP_PREVIEW_SECONDS for _, open_t, prev_t in seen_timeouts)
    # 受限账号不重试，立即写入 restricted；预检超时最终失败保留 signed_in 但写回 last_error。
    assert len([row for row in seen_timeouts if row[0] == "acct_restricted"]) == 1
    assert len([row for row in seen_timeouts if row[0] == "acct_timeout"]) == 2
    assert ("acct_restricted", "restricted", "账号受 Google 限制") in synced
    assert ("acct_timeout", "signed_in", "未检测到 Canvas 应用预览") in synced
    assert any("受限 acct_restricted" in rec.message for rec in caplog.records)


def test_select_candidates_skips_restricted_and_login_check_reports_restricted_or_prep_error(monkeypatch, tmp_path):
    model = {"browser_provider": "gemini", "browser_url": "https://gemini.google.com/share/test"}
    monkeypatch.setattr(canvas, "is_browser_bound", lambda: True)
    monkeypatch.setattr(canvas, "list_canvas_accounts", lambda: [
        {"id": "acct_ok", "profile": "acct_ok", "enabled": True, "status": "signed_in"},
        {"id": "acct_res", "profile": "acct_res", "enabled": True, "status": "restricted"},
    ])
    assert canvas._select_candidate_profiles(model) == ["acct_ok"]

    monkeypatch.setattr(canvas, "list_canvas_accounts", lambda: [
        {"id": "acct_res", "profile": "acct_res", "enabled": True, "status": "restricted"},
    ])
    with pytest.raises(canvas.CanvasPreparationError, match="受 Google 限制"):
        canvas._select_candidate_profiles(model)

    synced: list[tuple[str, str, str]] = []
    monkeypatch.setattr(
        canvas,
        "_sync_account_status",
        lambda profile, *, status="signed_in", last_error="", **_kw: synced.append((profile, status, last_error)),
    )

    @contextmanager
    def raise_restricted(*_args, **_kwargs):
        raise canvas.gemini_browser_session.CanvasAccountRestricted("受限页")
        yield

    monkeypatch.setattr(canvas, "_connection", raise_restricted)
    restricted_res = canvas.login_canvas_account(tmp_path, model, profile="acct_res", check_only=True)
    assert restricted_res["ok"] is False
    assert restricted_res["restricted"] is True
    assert ("acct_res", "restricted", "受限页") in synced

    @contextmanager
    def raise_prep(*_args, **_kwargs):
        raise canvas.CanvasPreviewError("未检测到 Canvas 应用预览")
        yield

    monkeypatch.setattr(canvas, "_connection", raise_prep)
    prep_res = canvas.login_canvas_account(tmp_path, model, profile="acct_ok", check_only=True)
    assert prep_res["ok"] is False
    assert "未检测到 Canvas 应用预览" in prep_res["error"]
    assert ("acct_ok", "signed_in", "未检测到 Canvas 应用预览") in synced


def test_canvas_max_concurrency_caps_connection_check_and_updates_immediately_on_cache_hit(monkeypatch, tmp_path):
    from erp_shared.browser_ai import normalize_canvas_max_concurrency
    from erp_web.services import ai_model_config

    assert normalize_canvas_max_concurrency(None) is None
    assert normalize_canvas_max_concurrency("") is None
    assert normalize_canvas_max_concurrency("4") == 4
    with pytest.raises(ValueError, match="1~8"):
        normalize_canvas_max_concurrency(9)

    saved = ai_model_config.normalize_ai_model({
        "id": ai_model_config.CANVAS_FIXED_MODEL_ID,
        "name": "Gemini Canvas 修图",
        "connection_type": "browser",
        "browser_provider": "gemini",
        "canvas_managed": True,
        "max_concurrency": "3",
    })
    assert saved["max_concurrency"] == 3

    model = {"browser_provider": "gemini", "browser_url": "https://gemini.google.com/share/test", "max_concurrency": 3}
    monkeypatch.setattr(canvas, "is_browser_bound", lambda: True)
    monkeypatch.setattr(canvas, "_check_cache", {})
    monkeypatch.setattr(canvas, "list_canvas_accounts", lambda: [
        {"id": "acct_cap_1", "profile": "acct_cap_1", "enabled": True, "status": "signed_in"},
        {"id": "acct_cap_2", "profile": "acct_cap_2", "enabled": True, "status": "signed_in"},
        {"id": "acct_cap_3", "profile": "acct_cap_3", "enabled": True, "status": "signed_in"},
    ])
    calls = 0

    @contextmanager
    def fake_connect(*_args, **_kwargs):
        nonlocal calls
        calls += 1
        yield object(), "f", 1

    monkeypatch.setattr(canvas, "_connection", fake_connect)
    # 3 个账号原本容量 6 路，配置 max_concurrency=3 时被封顶为 3 路。
    assert canvas.check_canvas_connection(tmp_path, model) == {"ready_accounts": 3, "max_concurrency": 3}
    assert calls == 3
    # 调整为 5 路或自动（留空）后命中热缓存仍立即返回新的上限，无需重跑预热。
    assert canvas.check_canvas_connection(tmp_path, {**model, "max_concurrency": 5}) == {"ready_accounts": 3, "max_concurrency": 5}
    assert canvas.check_canvas_connection(tmp_path, {**model, "max_concurrency": ""}) == {"ready_accounts": 3, "max_concurrency": 6}
    assert calls == 3
