"""把 ERP ToolSet 安全转换为 Pydantic AI FunctionToolset。"""

from __future__ import annotations

from dataclasses import dataclass, replace
import json
from typing import Any, Mapping

from pydantic_ai import FunctionToolset, ModelRetry, RunContext, Tool
from pydantic_ai.exceptions import ApprovalRequired, CallDeferred
from pydantic_ai.tools import ToolDefinition
from pydantic_ai.toolsets import AbstractToolset

from erp_web.schemas.ai_tools import (
    AiToolCommand,
    AiToolDefinition,
    AiToolSchemaError,
    AiToolExecutionError,
    validate_json_schema,
)

from .ai_agent_dependencies import AiAgentDependencies
from .ai_tool_registry import AiToolSet
from .ai_tool_contract_description import parameter_constraints
from .capability_errors import BusinessCapabilityError
from .desktop_connection_service import (
    bind_desktop_connection,
    current_desktop_connection,
    delegate_connection_id,
    delegate_desktop_connection,
    is_desktop_connected,
)
from erp_web.db import utc_now


class AiToolArgumentRetry(ModelRetry):
    """安全参数错误；纠正、次数限制和工具消息闭合由原生 Agent 负责。"""

    def __init__(self, *, code: str, message: str, tool_name: str) -> None:
        self.code = code
        self.validation_message = message
        self.tool_name = tool_name
        super().__init__(f"{code}: {message}")


def tool_argument_retry_error(exc: Exception) -> AiToolArgumentRetry | None:
    cause: BaseException | None = exc
    seen: set[int] = set()
    while cause is not None and id(cause) not in seen:
        seen.add(id(cause))
        if isinstance(cause, AiToolArgumentRetry):
            return cause
        cause = cause.__cause__ or cause.__context__
    return None


class AiToolBridgeError(RuntimeError):
    """ERP Runtime 拒绝或无法完成一次 Pydantic tool call。"""

    def __init__(
        self,
        *,
        code: str,
        message: str,
        tool_name: str,
        tool_call_id: str,
        retryable: bool = False,
        model_visible: bool = False,
    ) -> None:
        self.code = str(code or "TOOL_EXECUTION_FAILED")
        self.retryable = bool(retryable)
        self.tool_name = tool_name
        self.tool_call_id = tool_call_id
        self.model_visible = bool(model_visible)
        super().__init__(str(message or "").strip() or f"工具 {tool_name} 执行失败。")


@dataclass(frozen=True)
class PydanticToolBridge:
    """固定 Pydantic schema 与 ERP Runtime allowlist 的一一对应关系。"""

    toolset: AiToolSet

    def _require_runtime_binding(self, dependencies: AiAgentDependencies) -> None:
        if dependencies.tool_runtime.toolset is not self.toolset:
            raise AiToolBridgeError(
                code="TOOLSET_BINDING_MISMATCH",
                message="Agent ToolSet 与 Runtime 绑定不一致。",
                tool_name=self.toolset.toolset_id,
                tool_call_id="unbound",
            )

    def execute(
        self,
        *,
        dependencies: AiAgentDependencies,
        tool_name: str,
        tool_call_id: str,
        arguments: Mapping[str, Any],
        round_number: int,
        execution_context: Any = None,
    ) -> Any:
        """唯一执行入口；不会读取或调用 ToolSet binding.executor。"""

        self._require_runtime_binding(dependencies)
        call_id = str(tool_call_id or "").strip()
        if not call_id:
            raise AiToolBridgeError(
                code="TOOL_CALL_INVALID",
                message="工具调用缺少 call_id。",
                tool_name=tool_name,
                tool_call_id="missing",
            )
        binding = self.toolset.get(tool_name)
        if binding is None:
            raise AiToolBridgeError(
                code="TOOL_NOT_ALLOWED",
                message=f"当前 ToolSet 未允许工具 {tool_name}。",
                tool_name=tool_name,
                tool_call_id=call_id,
            )
        result = dependencies.tool_runtime.execute(
            AiToolCommand(
                call_id=call_id,
                tool_name=tool_name,
                tool_version=binding.definition.version,
                arguments=dict(arguments),
                round=max(1, int(round_number)),
            ),
            execution_context=execution_context,
        )
        payload = result.to_dict()
        if not result.ok:
            error = (
                payload.get("error") if isinstance(payload.get("error"), dict) else {}
            )
            error_code = str(error.get("code") or "TOOL_EXECUTION_FAILED")
            if error_code == "TOOL_OUTPUT_TOO_LARGE" and binding.definition.side_effect == "none":
                # 读取可通过缩小范围安全纠正；由原生重试返回模型决定参数。
                # 写入已经发生的输出错误仍走未知结果处理，不能触发重放。
                raise ModelRetry(
                    f"{error.get('message') or error_code}。请缩小读取范围；"
                    "工具支持分页时设置较小的 limit 并按游标分段处理，不要原样重试。"
                )
            if dependencies.tool_runtime.is_model_visible_error(call_id) or error.get(
                "details", {}
            ).get("outcome_unknown"):
                return payload
            raise AiToolBridgeError(
                code=error_code,
                message=str(error.get("message") or ""),
                tool_name=tool_name,
                tool_call_id=call_id,
                retryable=bool(error.get("retryable")),
                model_visible=dependencies.tool_runtime.is_model_visible_error(call_id),
            )
        return payload.get("output")

    def _pydantic_tool(
        self,
        definition: AiToolDefinition,
    ) -> Tool[AiAgentDependencies]:
        def validate_arguments(
            ctx: RunContext[AiAgentDependencies], **arguments: Any
        ) -> None:
            self._require_runtime_binding(ctx.deps)
            try:
                validate_json_schema(arguments, definition.input_schema)
                binding = self.toolset.bindings[definition.name]
                if binding.arguments_validator is not None:
                    binding.arguments_validator(arguments)
            except AiToolExecutionError as exc:
                raise AiToolArgumentRetry(
                    code=exc.code, message=str(exc), tool_name=definition.name
                ) from exc
            except AiToolSchemaError as exc:
                raise AiToolArgumentRetry(
                    code="TOOL_INPUT_SCHEMA_INVALID",
                    message=f"工具参数不符合定义：{exc}",
                    tool_name=definition.name,
                ) from exc

        def recorded_write(receipt, arguments, call_id):
            if receipt and (receipt["tool_name"] != definition.name or json.loads(receipt["arguments_json"]) != arguments):
                raise AiToolBridgeError(
                    code="TOOL_CALL_ID_CONFLICT", message="工具调用 ID 已用于其他参数，不能重新执行。",
                    tool_name=definition.name, tool_call_id=call_id,
                )
            if receipt and receipt["output_json"]:
                return json.loads(receipt["output_json"])
            return {"ok": False, "error": {
                "code": "TOOL_OUTCOME_UNKNOWN", "message": "该调用已开始但缺少完成回执，请先查询业务状态。",
                "details": {"outcome_unknown": True},
            }}

        def invoke(ctx: RunContext[AiAgentDependencies], **arguments: Any) -> Any:
            runtime = ctx.deps.tool_runtime
            support = runtime.run_support
            writing = definition.side_effect == "write"
            if support is not None:
                support.before_tool(ctx, writing=writing)
                execution = support.execution(ctx, arguments)
            else:
                execution = replace(
                    ctx.deps.execution_context,
                    approved_tool_call_ids=frozenset({str(ctx.tool_call_id)})
                    if ctx.tool_call_approved
                    else frozenset(),
                )
            metadata = dict(ctx.tool_call_metadata or {})
            # 审批只能使用原调用保存的连接，旧回执没有来源时按无本机能力处理。
            origin = support.desktop_connection if support is not None else current_desktop_connection()
            metadata.setdefault("desktop_connection", "" if ctx.tool_call_approved else origin)
            if support is not None and writing:
                unknown = support.store.unresolved_outcome(
                    support.conversation_id, definition.name, arguments
                )
                if unknown is not None:
                    return unknown
            binding = self.toolset.bindings[definition.name]
            if binding.unavailable_reason:
                with bind_desktop_connection(metadata["desktop_connection"]):
                    reason = binding.unavailable_reason(arguments)
                if reason:
                    if support is not None and writing and definition.execution_mode == "sync":
                        receipt = support.store.receipt(support.conversation_id, str(ctx.tool_call_id))
                        if receipt:
                            return recorded_write(receipt, arguments, str(ctx.tool_call_id))
                    return {"ok": False, "error": {"code": "OPERATION_UNAVAILABLE", "message": reason}}
            if definition.approval_required and not ctx.tool_call_approved:
                from .tool_approval import approval_binding_digest

                binding = self.toolset.bindings[definition.name]
                try:
                    snapshot = binding.approval_preparer(arguments)
                except (AiToolExecutionError, BusinessCapabilityError) as exc:
                    return {
                        "ok": False,
                        "error": {
                            "code": exc.code,
                            "message": str(exc),
                            "details": exc.details,
                        },
                    }
                revision = support.version if support is not None else 1
                metadata = {
                    **metadata,
                    "summary": snapshot.summary,
                    "approval_tier": snapshot.approval_tier,
                    **(
                        {"review": snapshot.canonical_payload["review"]}
                        if isinstance(snapshot.canonical_payload.get("review"), dict)
                        else {}
                    ),
                    "approval_revision": revision,
                    "approval_digest": approval_binding_digest(
                        snapshot=snapshot,
                        capability_name=definition.name,
                        capability_version=definition.version,
                        operation_key=execution.idempotency_context.get(
                            "operation_key", ""
                        ),
                        tool_call_id=str(ctx.tool_call_id),
                        approval_revision=revision,
                    ),
                }
                raise ApprovalRequired(metadata=metadata)
            if definition.execution_mode == "persistent_job":
                # 先由原生 Agent 产生请求，history/request/投递记录同事务提交后才运行。
                raise CallDeferred(metadata=metadata)
            desktop_context = bind_desktop_connection(metadata["desktop_connection"])
            if binding.desktop_policy is not None:
                with bind_desktop_connection(metadata["desktop_connection"]):
                    policy = binding.desktop_policy(arguments)
                if policy is not None:
                    conn_id = metadata["desktop_connection"]
                    has_direct = bool(conn_id) and is_desktop_connected(conn_id)
                    if not has_direct:
                        if not conn_id and policy.get("delegatable") and delegate_connection_id():
                            desktop_context = delegate_desktop_connection()
                        elif not conn_id and support is not None and support.web_input and not ctx.tool_call_approved:
                            deferred_meta = {
                                **metadata,
                                "desktop_launch": True,
                                "desktop_delegatable": bool(policy.get("delegatable")),
                                "desktop_reason": str(policy.get("reason") or ""),
                                "desktop_error_code": str(policy.get("error_code") or "DESKTOP_UNAVAILABLE"),
                                "summary": str(policy.get("summary") or definition.name),
                                "desktop_requested_at": utc_now(),
                            }
                            if policy.get("handoff_request") is not None:
                                deferred_meta["desktop_handoff_request"] = policy["handoff_request"]
                            raise CallDeferred(metadata=deferred_meta)
            if support is not None and writing:
                if not support.store.begin_write(
                    support.conversation_id,
                    str(ctx.tool_call_id),
                    definition.name,
                    arguments,
                    execution_metadata=metadata,
                ):
                    receipt = support.store.receipt(
                        support.conversation_id, str(ctx.tool_call_id)
                    )
                    return recorded_write(receipt, arguments, str(ctx.tool_call_id))
            try:
                with desktop_context:
                    output = self.execute(
                        dependencies=ctx.deps,
                        tool_name=definition.name,
                        tool_call_id=str(ctx.tool_call_id or ""),
                        arguments=arguments,
                        round_number=ctx.run_step,
                        execution_context=execution,
                    )
            except Exception:
                if support is not None and writing:
                    support.store.mark_unknown(
                        support.conversation_id, str(ctx.tool_call_id)
                    )
                raise
            if support is not None and writing:
                support.store.finish(
                    support.conversation_id, str(ctx.tool_call_id), output
                )
            return output

        invoke.__name__ = definition.name
        # 可信 Injected 参数不暴露给模型；from_schema 仅保留机械参数适配。
        # 同步函数由 Pydantic 在线程中执行，独立调用使用原生并发调度。
        contract = definition.to_dict()

        def prepare_contract(
            ctx: RunContext[AiAgentDependencies], tool_def: ToolDefinition,
        ) -> ToolDefinition | None:
            binding = self.toolset.bindings[definition.name]
            if binding.unavailable_reason:
                support = ctx.deps.tool_runtime.run_support
                origin = support.desktop_connection if support is not None else current_desktop_connection()
                with bind_desktop_connection(origin):
                    # 原生 Deferred 恢复需要找到原定义，invoke 会按原设备返回实际回执。
                    resuming = support is not None and definition.name in support.resuming_tools
                    if not resuming and binding.unavailable_reason(None):
                        return None
            # from_schema 不接收返回 Schema；通过原生 prepare 交给 CodeMode
            # 生成返回类型，避免模型靠试写猜测回执字段。
            return replace(tool_def, return_schema=contract["output_schema"])

        tool = Tool.from_schema(
            invoke,
            name=definition.name,
            description="\n\n".join(filter(None, (
                definition.description, parameter_constraints(contract["input_schema"]),
            ))),
            json_schema=contract["input_schema"],
            takes_ctx=True,
            sequential=False,
            args_validator=validate_arguments,
        )
        tool.prepare = prepare_contract
        tool.defer_loading = self.toolset.defer_loading
        return tool

    def as_toolset(self) -> FunctionToolset[AiAgentDependencies]:
        return FunctionToolset(
            tools=[self._pydantic_tool(item) for item in self.toolset.definitions],
            id=self.toolset.toolset_id,
        )


def build_pydantic_toolset(
    toolset: AiToolSet,
) -> AbstractToolset[AiAgentDependencies]:
    native = PydanticToolBridge(toolset).as_toolset()
    return native.prepared(toolset.prepare_tools) if toolset.prepare_tools else native


__all__ = [
    "AiToolBridgeError",
    "tool_argument_retry_error",
    "PydanticToolBridge",
    "build_pydantic_toolset",
]
