"""通过已绑定的桌面执行一次模型 HTTP 请求。协议编解码、工具和流事件仍由原生 SDK 处理。"""
from __future__ import annotations

import base64
from collections.abc import AsyncGenerator, AsyncIterator

import httpx2

from .desktop_connection_service import DesktopUnavailable


class _ResponseBody(httpx2.AsyncByteStream):
    def __init__(self, parts: AsyncGenerator[dict]):
        self.parts = parts

    async def __aiter__(self) -> AsyncIterator[bytes]:
        try:
            async for part in self.parts:
                yield base64.b64decode(part["data"], validate=True)
        finally:
            await self.aclose()

    async def aclose(self):
        await self.parts.aclose()


class DesktopApiTransport(httpx2.AsyncBaseTransport):
    """只把模型请求交给实际保存连接的电脑，不建立服务端网络连接。"""

    def __init__(self, model: dict):
        self.device = model["api_device_id"]
        self.reference = model["api_connection_id"]
        self.provider = model["provider_id"]
        self.base = model["base_url"]
        self.timeout = float(model.get("timeout_seconds") or 180)

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        from erp_web.context import get_context

        # 不转交 SDK 的凭据、Cookie、代理或自定义认证头，真实凭据仅在桌面端注入。
        params = {
            "reference": self.reference,
            "provider": self.provider,
            "base": self.base,
            "url": str(request.url),
            "method": request.method,
            "headers": {name: request.headers[name] for name in (
                "content-type", "accept", "anthropic-version", "anthropic-beta"
            ) if name in request.headers},
            "data": base64.b64encode(await request.aread()).decode("ascii"),
        }
        read_timeout = request.extensions.get("timeout", {}).get("read")
        timeout = min(float(read_timeout or self.timeout), 7200)
        parts = get_context().desktop_connections.api_parts(self.device, params, timeout)
        try:
            head = await anext(parts)
            status = head.get("status")
            if type(status) is not int or not 200 <= status <= 599 or 300 <= status < 400:
                raise DesktopUnavailable("本机 API 返回了无效的响应状态。")
            response = httpx2.Response(
                status, stream=_ResponseBody(parts),
                headers={"content-type": head["content_type"], "x-should-retry": "false"},
            )
            # 普通 JSON 必须收到完整回执，避免 SDK 把读到一半的断线当作可重试的网络异常。
            if head["content_type"].partition(";")[0].strip().lower() != "text/event-stream":
                await response.aread()
            return response
        except (DesktopUnavailable, StopAsyncIteration) as exc:
            # 未收到完整回执时返回不可重试的错误，防止 SDK 重放结果未知的请求。
            await parts.aclose()
            return httpx2.Response(
                424, json={"error": {"message": str(exc) or "本机 API 未返回响应。"}},
                headers={"x-should-retry": "false"},
            )
        except BaseException:
            await parts.aclose()
            raise
