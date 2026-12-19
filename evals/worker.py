"""一次性子进程。仅加载指定版本的 ERP 包和当前版本的评估适配。"""

import asyncio
import json
import socket
import sqlite3
import sys
import tempfile
import time
from contextlib import ExitStack, asynccontextmanager, closing
from contextvars import ContextVar
from dataclasses import replace
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch

from pydantic_ai import UsageLimits
from pydantic_ai.exceptions import ModelHTTPError
from pydantic_ai.models.wrapper import WrapperModel
from pydantic_core import to_jsonable_python

if __name__ == "__main__":
    # 只借用本次评估包，避免从当前工作区补入旧提交中没有的业务模块。
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    import evals  # noqa: F401 预先固定评估包路径

    sys.path[0] = str(Path.cwd())

import erp_shared
import erp_web
import tests
from erp_web.services import global_agent_chat_service as chat
from erp_web.services.ai_agent_factory import AiAgentFactory
from erp_web.services.ai_model_factory import (
    PydanticModelBinding,
    create_pydantic_model_binding_for_use_case,
)
from evals.desktop import DesktopError, connect_desktop, desktop_target
from evals.sandbox import Dependencies, page_context, seed, snapshot
from tests.runtime_test_utils import temp_app_context
from tests.test_native_agent_integration import CONVERSATION, body, service

MODEL_REQUEST = ContextVar("model_request", default=False)


def isolate_connections(stack, live, gaps):
    def restricted(method):
        def connect(sock, address):
            if live and MODEL_REQUEST.get():
                return method(sock, address)
            gaps.append("已阻止非主模型网络连接")
            raise PermissionError("评估环境禁止业务联网")

        return connect

    for method in ("connect", "connect_ex"):
        stack.enter_context(patch.object(socket.socket, method, restricted(getattr(socket.socket, method))))


def digest(value):
    return sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def live_config(root):
    from erp_web.app_config import normalize_app_config
    from erp_web.stores.config_store import _apply_app_runtime_secrets

    raw = json.loads((root / "config/app_config.json").read_text())
    use = raw["ai_use_case_bindings"]["global.chat"]
    model = next(m for m in raw["ai_models"] if m["id"] == use["model_id"])
    config = {"ai_models": [model], "ai_use_case_bindings": {"global.chat": use}}
    if model.get("api_location") == "desktop":
        return normalize_app_config(config)
    key = json.dumps(["ai_models", {"$field": "id", "$value": model["id"]}, "api_key"], separators=(",", ":"))
    with closing(sqlite3.connect((root / "erp.sqlite3").as_uri() + "?mode=ro", uri=True)) as db:
        row = db.execute(
            "SELECT secret_json FROM runtime_secrets WHERE namespace=? AND secret_path=?", ("app_config", key)
        ).fetchone()
    return normalize_app_config(_apply_app_runtime_secrets(config, {key: json.loads(row[0])} if row else {}))


class ObservedModel(WrapperModel):
    def __init__(self, wrapped):
        super().__init__(wrapped)
        self.requests = []
        self.error = None

    @asynccontextmanager
    async def request_stream(self, messages, model_settings, model_request_parameters, run_context=None):
        tools = model_request_parameters.declared_function_tools
        exposed = {t.name: [t.description, t.parameters_json_schema] for t in tools}
        self.requests.append(
            {
                "time": datetime.now(timezone.utc).isoformat(),
                "tools": sorted(exposed),
                "tool_hash": digest(exposed),
                "tool_chars": len(json.dumps(exposed, ensure_ascii=False)),
                "instructions": next(
                    (m.instructions for m in reversed(messages) if getattr(m, "instructions", None)), ""
                ),
            }
        )
        token = MODEL_REQUEST.set(True)
        try:
            async with self.wrapped.request_stream(
                messages, model_settings, model_request_parameters, run_context
            ) as stream:
                yield stream
        except Exception as exc:
            self.error = {"type": type(exc).__name__, "status": getattr(exc, "status_code", None)}
            if isinstance(exc, ModelHTTPError) and exc.status_code == 429:
                if exc.retry_after is not None:
                    self.error["retry_after"] = exc.retry_after
                # 仅保存分类，响应正文和请求头可能含有连接信息。
                if isinstance(exc.body, dict):
                    detail = exc.body.get("error", exc.body)
                    if isinstance(detail, dict) and "insufficient_quota" in (
                        detail.get("code"),
                        detail.get("type"),
                    ):
                        self.error["quota_exhausted"] = True
            raise
        finally:
            MODEL_REQUEST.reset(token)


def make_binding(spec, root):
    if spec["mode"] == "live":
        config = live_config(Path(spec["config_root"]))
        binding = create_pydantic_model_binding_for_use_case(root, config, "global.chat")
        return binding
    from evals.offline import model_for

    return PydanticModelBinding(model_for(spec["case"]), {}, "fixture", "fixture", "test", "test", "test")


def approval_request(state, *, approved):
    # 使用原生界面协议，只处理隔离库中单条包装确认。
    pending = state["pending_tool_calls"]
    parts = [
        part for m in state["messages"] for part in m["parts"] if part.get("state") == "approval-requested"
    ]
    if (
        len(pending) != 1
        or len(parts) != 1
        or pending[0]["kind"] != "approval"
        or pending[0]["tool_name"] != "draft_package_estimates_confirm"
    ):
        return None
    parts[0]["state"] = "approval-responded"
    parts[0]["approval"]["approved"] = approved
    return json.dumps(
        {
            "id": CONVERSATION,
            "trigger": "submit-message",
            "messages": [{"id": "decisions", "role": "assistant", "parts": parts}],
        }
    ).encode()


def evaluate(spec):
    start = time.monotonic()
    deps = Dependencies(spec["fixture"], spec["tariff"], spec.get("fault", "none"))
    with tempfile.TemporaryDirectory(prefix="erp-trial-") as directory, ExitStack() as stack:
        root = Path(directory)
        isolate_connections(stack, spec["mode"] == "live", deps.gaps)
        app = stack.enter_context(temp_app_context(root))
        if spec.get("desktop") and not hasattr(getattr(app, "desktop_connections", None), "api_parts"):
            raise DesktopError("被测版本不支持桌面 API。请指定支持该连接的提交，例如 --version HEAD。")
        seed(app, spec["fixture"])
        before = snapshot(app, spec["fixture"])
        binding = make_binding(spec, root)
        if spec["mode"] == "live" and binding.model_name != spec["model"]:
            raise ValueError("预检后模型配置发生变化")
        if spec["mode"] == "live":
            target = desktop_target(binding.model_config)
            if target != spec.get("desktop"):
                raise DesktopError("桌面绑定与预检结果不一致，请检查当前配置与被测版本的本机 API 支持。")
            if target:
                stack.enter_context(
                    connect_desktop(Path(spec["config_root"]), target, spec["limit"], app.desktop_connections)
                )
        observed = ObservedModel(binding.model)
        settings = {
            k: v
            for k, v in binding.model_settings.items()
            if k in ("temperature", "top_p", "thinking", "max_tokens", "seed", "openai_reasoning_effort")
        }
        identity = {
            "provider": binding.provider_id,
            "requested": binding.model_name,
            "style": binding.api_style,
            "route_hash": digest(binding.model_config.get("base_url")),
            "settings": settings,
        }
        caps = binding.model_config.get("capabilities", ["chat", "tool_calling", "image_understanding"])
        tools = deps.toolset(
            app,
            stack,
            {
                "ai_models": [{"id": "fixture", "capabilities": caps}],
                "ai_use_case_bindings": {"global.chat": {"model_id": "fixture"}},
            },
        )
        tool_defs = {t.name: t.to_dict() for t in tools.definitions}
        profile = replace(chat.GLOBAL_CHAT_PROFILE, max_model_requests=spec["limit"])
        stack.enter_context(patch.object(chat, "GLOBAL_CHAT_PROFILE", profile))
        ui = service(root, observed, tools)
        ui.chat_service.approval_mode_reader = lambda: "ask"
        ui.chat_service.factory = AiAgentFactory(
            app_dir=root,
            app_config={},
            model_binding_factory=lambda *a, **kw: replace(binding, model=observed),
        )
        page = page_context(spec["page"], "other" in spec["fixture"])
        correction = spec.get("correction")
        if correction:

            def correct():
                # 第一次业务读取仍在执行时，通过原生收件箱投递更正。
                ack = ui.prepare_run(body(correction, message_id="correction"))
                if getattr(ack, "status", None) != "received":
                    deps.gaps.append("执行中更正未入队")

            deps.before_read_return = correct
        content = body(spec["message"], **({"page_context": page} if page else {}))

        token_limit = spec.get("tokens", 400000)
        request_limit = spec["limit"]

        def limits(**kw):
            kw["request_limit"] = request_limit
            return UsageLimits(**kw, total_tokens_limit=token_limit)

        stack.enter_context(patch("erp_web.services.ai_agent_factory.UsageLimits", limits))
        asyncio.run(ui.prepare_run(content).stream(lambda _: None))
        history = ui.chat_service.trusted_history(CONVERSATION)
        state = ui.dump_ui_messages(CONVERSATION)
        pending = state["pending_tool_calls"]
        declined, first_reply = [], ""
        continuation = None
        kwargs = {}
        conflict = spec.get("approval_conflict", False)
        stale, external = [], None
        if spec.get("reject_approval") or conflict:
            continuation = approval_request(state, approved=conflict)
            kwargs["approval_token"] = "test-token"
        elif spec.get("followup") and not pending and history and history[-1].kind == "response":
            first_reply = "".join(p.content for p in history[-1].parts if p.part_kind == "text")
            if first_reply:
                continuation = body(spec["followup"], message_id="user-2")
        if continuation and not observed.error and not state.get("run_error"):
            used_tokens = sum(m.usage.total_tokens for m in history if m.kind == "response")
            if len(observed.requests) >= request_limit or used_tokens >= token_limit:
                observed.error = {"type": "UsageLimitExceeded"}
            else:
                # 审批恢复会继承原生 RunUsage，只有新用户轮次从零计数。
                if first_reply:
                    request_limit -= len(observed.requests)
                    token_limit -= used_tokens
                if conflict:
                    stale = pending
                    previous = snapshot(app, spec["fixture"])
                    if previous != before:
                        deps.gaps.append("审批前数据已改变")
                    product = app.db.load_product_model(before["product"]["product_id"])
                    product["sku_items"][0]["package_dimensions"]["weight_kg"] = "0.45"
                    app.products.save_product(product)
                    external = snapshot(app, spec["fixture"])
                if spec.get("reject_approval"):
                    declined = pending
                asyncio.run(ui.prepare_run(continuation, **kwargs).stream(lambda _: None))
                history = ui.chat_service.trusted_history(CONVERSATION)
                state = ui.dump_ui_messages(CONVERSATION)
                pending = state["pending_tool_calls"]
        responses = [m for m in history if m.kind == "response"]
        usage = {
            k: sum(getattr(m.usage, k, 0) or 0 for m in responses)
            for k in ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")
        }
        identity.update(
            returned=sorted({m.model_name for m in responses if m.model_name}),
            fingerprints=sorted(
                {
                    str(m.provider_details["system_fingerprint"])
                    for m in responses
                    if (m.provider_details or {}).get("system_fingerprint")
                }
            ),
        )
        parts = [p for m in history for p in m.parts]
        calls = [
            {"name": p.tool_name, "args": p.args, "id": p.tool_call_id}
            for p in parts
            if p.part_kind == "tool-call"
        ]
        final = "".join(p.content for p in responses[-1].parts if p.part_kind == "text") if responses else ""
        sections = ui.chat_service.instruction_sections()
        error = observed.error
        # 原生失败也可能持久化部分文本，不能仅凭末条回复判断成功。
        native_error = (state.get("run_error") or {}).get("code")
        incomplete = not pending and (
            not final or any(p.part_kind == "tool-call" for p in responses[-1].parts)
        )
        if not error and (native_error or incomplete):
            reason = native_error or "未取得终态"
            if native_error == "AI_AGENT_USAGE_LIMIT_EXCEEDED" or not native_error:
                if usage["input_tokens"] + usage["output_tokens"] >= spec.get("tokens", 400000):
                    reason = "UsageLimitExceeded"
                elif len(observed.requests) >= spec["limit"]:
                    reason = "请求上限"
                elif native_error:
                    reason = "UsageLimitExceeded"
            error = {"type": reason}
        return {
            "before": before,
            "after": snapshot(app, spec["fixture"]),
            "pending": pending,
            "declined": declined,
            "stale": stale,
            "external": external,
            "correction": correction
            if correction and any(p.part_kind == "user-prompt" and p.content == correction for p in parts)
            else "",
            "first_reply": first_reply,
            "receipts": ui.call_store.current_turn_receipts(CONVERSATION),
            "events": deps.events,
            "gaps": deps.gaps,
            "final": final,
            "calls": calls,
            "retries": [str(p.content) for p in parts if p.part_kind == "retry-prompt"],
            "requests": observed.requests,
            "provider_error": error,
            "usage": usage,
            "identity": identity,
            "approval": "ask",
            "page": page,
            "definitions": tool_defs,
            "instructions": sections,
            "hashes": {k: digest(v) for k, v in sections.items()},
            "elapsed": round(time.monotonic() - start, 3),
        }


if __name__ == "__main__":
    if not all(
        Path(path).resolve().is_relative_to(Path.cwd().resolve())
        for pkg in (erp_web, erp_shared, tests)
        for path in pkg.__path__
    ):
        raise RuntimeError("被测包不在指定源码目录内")
    spec = json.load(sys.stdin)
    try:
        result = evaluate(spec)
        print(json.dumps(to_jsonable_python(result), ensure_ascii=False))
    except DesktopError as exc:
        print(json.dumps({"worker_error": str(exc), "desktop_unavailable": True}))
    except Exception as exc:
        if spec["mode"] == "offline":
            raise
        print(json.dumps({"worker_error": type(exc).__name__}))
