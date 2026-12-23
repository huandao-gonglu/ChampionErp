"""Pydantic Agent 的集中装配与同步/流式运行入口。"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import get_args, Any, Callable, Generic, Mapping, Sequence, TypeVar
from uuid import uuid4

from pydantic_ai import (
    Agent,
    AgentRunResult,
    RunContext,
    RunCancelled,
    UsageLimits,
    capture_run_messages,
)
from pydantic_ai.capabilities import AbstractCapability, HandleDeferredToolCalls, Hooks, PrepareTools, ToolSearch
from pydantic_ai.usage import RunUsage
from .agent_run_storage import checkpoint_model_inputs, receive_user_updates
from .ai_approval_policy import handle_configured_tool_approvals
from .ai_run_cancellation import current_cancellation_token, check_cancellation
from pydantic_ai.exceptions import (
    AgentRunError,
    ModelAPIError,
    ModelHTTPError,
    UnexpectedModelBehavior,
    UserError,
)
from pydantic_ai.messages import (
    AgentStreamEvent,
    ModelMessage,
    ModelRequest,
    ModelResponse,
    UserPromptPart,
    UserContent,
)
from pydantic_ai.models import Model
from pydantic_ai.run import AgentRunResultEvent
from pydantic_ai.settings import ModelSettings, ToolOrOutput
from pydantic_ai.tools import DeferredToolRequests, DeferredToolResults, ToolDefinition

from erp_web.schemas.ai_trace import AiExecutionContext
from erp_web.stores.pydantic_message_store import PydanticMessageStoreError

from .chat_user_input import USER_INPUT_TOOL
from .ai_agent_budget import agent_budget_error, agent_budget_instructions
from .ai_agent_dependencies import AiAgentDependencies
from .ai_code_mode import build_python_capabilities
from .ai_context_compaction import build_context_usage_capability
from .ai_context_diagnostics import resolve_model_context_window
from .ai_tool_discovery import close_search_arguments, match_tool_queries
from .ai_agent_instrumentation import AiAgentInstrumentation, AiAgentTrace
from .ai_model_factory import (
    AiModelFactoryError,
    PydanticModelBinding,
    create_pydantic_model_binding_for_use_case,
)
from .ai_model_context_projection import project_model_request
from .ai_model_errors import (
    AI_FATAL_MODEL_HTTP_STATUSES,
    direct_model_error_payload,
    format_model_http_error_message,
    model_error_attribution,
    model_http_error_payload,
    model_payment_required,
    safe_model_error_text,
)
from .ai_conversation_scope import bind_ai_conversation, current_ai_conversation
from .ai_tool_bridge import (
    AiToolBridgeError,
    build_pydantic_toolset,
    tool_argument_retry_error,
)
from .ai_tool_registry import AiToolSet
from .ai_tool_runtime import AiToolRuntime
from .image_batch_service import ImageBatchStartedEvent, bind_image_batch_started_emitter


_IMAGE_BATCH_TOOL_NAMES = frozenset({"image_edit", "image_translate", "run_code"})


@dataclass
class _ImageBatchProgressCapability(AbstractCapability[AiAgentDependencies]):
    """在图片编辑/翻译工具建批后立即经原生 CapabilityEvent 推送 batch_id 给前端。"""

    async def wrap_tool_execute(
        self,
        ctx: RunContext[AiAgentDependencies],
        *,
        call: Any,
        tool_def: ToolDefinition,
        args: dict[str, Any],
        handler: Callable[[dict[str, Any]], Any],
    ) -> Any:
        del tool_def
        if getattr(call, "tool_name", "") not in _IMAGE_BATCH_TOOL_NAMES:
            return await handler(args)
        loop = asyncio.get_running_loop()
        raw_call_id = str(getattr(call, "tool_call_id", "") or "")
        parent_call_id = (
            raw_call_id.split("__", 1)[0]
            if "__" in raw_call_id and getattr(call, "tool_name", "") != "run_code"
            else raw_call_id
        )
        pending_tasks: list[asyncio.Task[Any]] = []

        def notify(batch_id: str, draft_id: str = "") -> None:
            event = ImageBatchStartedEvent(
                parent_tool_call_id=parent_call_id,
                batch_id=batch_id,
                draft_id=draft_id,
            )

            def _schedule() -> None:
                async def _emit() -> None:
                    try:
                        await ctx.emit(event)
                    except Exception:
                        pass

                pending_tasks.append(loop.create_task(_emit()))

            try:
                loop.call_soon_threadsafe(_schedule)
            except RuntimeError:
                pass

        with bind_image_batch_started_emitter(notify):
            result = await handler(args)
        if pending_tasks:
            await asyncio.gather(*pending_tasks, return_exceptions=True)
        return result


_logger = logging.getLogger(__name__)

OutputT = TypeVar("OutputT")
OutputValidator = Callable[[RunContext[AiAgentDependencies], OutputT], OutputT]
ModelBindingFactory = Callable[..., PydanticModelBinding]


def _prepare_tools_within_usage_limit(
    ctx: RunContext[AiAgentDependencies],
    tool_defs: list[ToolDefinition],
) -> list[ToolDefinition]:
    """用原生使用量停用已耗尽的工具，保留最终输出工具供模型提交结果。"""
    limit = ctx.deps.tool_runtime.max_tool_calls
    if limit is not None and ctx.usage.tool_calls >= limit:
        return []
    return tool_defs


@dataclass(frozen=True)
class AiAgentExecutionProfile(Generic[OutputT]):
    """项目稳定的 Agent execution profile，不透传任意 Agent 参数。

    ``output_type`` 允许单一类型或官方 union（例如
    ``str | DeferredToolRequests``）：包含 ``DeferredToolRequests`` 时 Pydantic
    才接受 external deferred tool call，并以它作为 run output 暂停 Agent。
    """

    use_case_id: str
    output_type: Any
    toolset_id: str
    budget_profile: str
    permissions: frozenset[str]
    timeout_seconds: float  # 单次模型或工具 I/O 时限，不限制 Agent 整轮运行时长。
    max_model_requests: int
    max_tool_calls: int
    max_tool_output_bytes: int
    retries: int = 2
    result_version: str = "v1"
    allow_write: bool = False
    python_tools: bool = False
    # run_code 的类型检查失败只消耗一次模型修正，单独放宽，不影响其他工具和输出校验的重试。
    python_retries: int = 2
    user_input_tool: bool = False

    def __post_init__(self) -> None:
        if not self.use_case_id or not self.toolset_id or not self.budget_profile:
            raise ValueError("Agent execution profile 的标识不能为空")
        if self.timeout_seconds <= 0:
            raise ValueError("Agent execution profile timeout_seconds 必须大于 0")
        if self.max_model_requests < 1 or self.max_tool_calls < 1:
            raise ValueError("Agent execution profile 的调用上限必须大于 0")
        if self.max_tool_output_bytes < 1:
            raise ValueError("Agent execution profile 的输出上限必须大于 0")
        if self.retries < 0:
            raise ValueError("Agent execution profile retries 不能小于 0")
        object.__setattr__(self, "permissions", frozenset(self.permissions))


class AiAgentExecutionError(RuntimeError):
    """Agent 边界的安全错误；不保留 Provider/Pydantic 原始异常链。"""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        retryable: bool = False,
        conversation_id: str = "",
        task_run_id: str = "",
        run_id: str = "",
        trace_id: str = "",
        details: Mapping[str, Any] | None = None,
    ) -> None:
        self.details = dict(details or {})
        self.code = str(code or "AI_AGENT_RUN_FAILED")
        self.retryable = bool(retryable)
        self.conversation_id = str(conversation_id or "")
        self.task_run_id = str(task_run_id or "")
        self.run_id = str(run_id or "")
        self.trace_id = str(trace_id or "")
        super().__init__(message)


@dataclass
class AiAgentRunOutcome(Generic[OutputT]):
    """从 Pydantic 边界返回的项目类型；终态由业务终检决定。"""

    output: OutputT
    conversation_id: str
    task_run_id: str
    attempt_id: str
    run_id: str
    trace_id: str
    usage: dict[str, int]
    messages: list[ModelMessage] = field(repr=False)


def _safe_usage(value: Any) -> dict[str, int]:
    try:
        payload = asdict(value)
    except (TypeError, ValueError):
        return {}
    return {
        key: int(item)
        for key, item in payload.items()
        if isinstance(item, int) and not isinstance(item, bool)
    }


def _safe_agent_error(
    exc: Exception,
    *,
    validator: Any,
    model_messages: list[ModelMessage] | None = None,
    conversation_id: str,
    task_run_id: str,
    run_id: str = "",
    trace_id: str = "",
    tool_call_limit: int | None = None,
    tool_calls_used: int = 0,
    use_case_id: str = "",
    model_id: str = "",
    model_name: str = "",
    domain_deadline_expired: bool = False,
) -> AiAgentExecutionError:
    correlation = {
        "conversation_id": conversation_id,
        "task_run_id": task_run_id,
        "run_id": run_id,
        "trace_id": trace_id,
    }
    direct_error = direct_model_error_payload(
        exc,
        use_case_id=use_case_id,
        model_id=model_id,
        model_name=model_name,
    )
    if direct_error is not None:
        # 输出校验中的翻译等 Direct Model 调用已在集中请求边界转换过异常。
        # 保留该服务的实际失败原因，不能归为模型输出无效或通用 Agent 错误。
        return AiAgentExecutionError(**direct_error, **correlation)
    if isinstance(exc, ModelHTTPError):
        provider_error = model_http_error_payload(exc)
        status_code = int(provider_error["status_code"])
        effective_model_name = model_name or str(getattr(exc, "model_name", "") or "").strip()
        attribution = model_error_attribution(
            use_case_id=use_case_id,
            model_id=model_id,
            model_name=effective_model_name,
        )
        raw_message = f"HTTP {provider_error['status_code']}: {provider_error['message']}"
        raw_message += f" (code={provider_error['code']})"
        if provider_error["request_id"]:
            raw_message += f" (request_id={provider_error['request_id']})"
        payment = model_payment_required(status_code, raw_message)
        if status_code in AI_FATAL_MODEL_HTTP_STATUSES or status_code in {404, 429} or payment:
            message = format_model_http_error_message(
                status_code=status_code,
                raw_detail=raw_message,
                use_case_id=use_case_id,
                model_id=model_id,
                model_name=effective_model_name,
            )
        else:
            message = raw_message
        return AiAgentExecutionError(
            "AI_PROVIDER_PAYMENT_REQUIRED" if payment else str(provider_error["code"]),
            message,
            retryable=not payment and (status_code in {408, 425, 429} or status_code >= 500),
            details={**provider_error, **attribution},
            **correlation,
        )
    if isinstance(exc, ModelAPIError):
        return AiAgentExecutionError(
            exc.__class__.__name__,
            safe_model_error_text(exc.message) or exc.__class__.__name__,
            retryable=True,
            details=model_error_attribution(
                use_case_id=use_case_id,
                model_id=model_id,
                model_name=model_name,
            ),
            **correlation,
        )
    if isinstance(exc, UnexpectedModelBehavior):
        empty_response = next(
            (
                message
                for message in reversed(model_messages or [])
                if isinstance(message, ModelResponse) and not message.parts
            ),
            None,
        )
        if empty_response is not None:
            details = empty_response.provider_details or {}
            usage = _safe_usage(empty_response.usage)
            return AiAgentExecutionError(
                "AI_PROVIDER_RESPONSE_INVALID",
                "Provider 返回无法使用的空响应："
                f"provider={empty_response.provider_name or 'unknown'}; "
                f"background={str(bool(details.get('background'))).lower()}; "
                f"response_id={empty_response.provider_response_id or 'null'}; "
                f"finish_reason={empty_response.finish_reason or 'null'}; "
                f"state={empty_response.state}; parts=0; "
                f"input_tokens={usage.get('input_tokens', 0)}; "
                f"output_tokens={usage.get('output_tokens', 0)}。",
                **correlation,
            )
    budget_error = agent_budget_error(
        exc,
        tool_call_limit=tool_call_limit,
        tool_calls_used=tool_calls_used,
        model_requests_used=sum(
            isinstance(message, ModelResponse) for message in model_messages or []
        ),
    )
    if budget_error is not None:
        message, details = budget_error
        return AiAgentExecutionError(
            "AI_AGENT_USAGE_LIMIT_EXCEEDED",
            message,
            details=details,
            **correlation,
        )
    input_retry = tool_argument_retry_error(exc)
    if input_retry is not None:
        return AiAgentExecutionError(
            "AI_AGENT_TOOL_ARGUMENTS_INVALID",
            "模型多次提交不符合工具约束的参数，任务未完成："
            + (safe_model_error_text(input_retry.validation_message) or "参数无效。"),
            details={
                "origin": "local",
                "stage": "tool_validation",
                "tool_name": input_retry.tool_name,
                "validation_code": input_retry.code,
            },
            **correlation,
        )
    validation_code = str(getattr(validator, "error_code", "") or "")
    if validation_code:
        return AiAgentExecutionError(
            validation_code,
            "模型输出未满足当前业务约束。",
            **correlation,
        )
    if isinstance(exc, AiModelFactoryError):
        return AiAgentExecutionError(
            exc.code,
            safe_model_error_text(str(exc)) or "当前 AI 模型配置无效。",
            **correlation,
        )
    if isinstance(exc, PydanticMessageStoreError):
        return AiAgentExecutionError(
            exc.code,
            str(exc),
            **correlation,
        )
    if isinstance(exc, AiToolBridgeError):
        return AiAgentExecutionError(
            exc.code,
            str(exc),
            retryable=exc.retryable,
            **correlation,
        )
    if isinstance(exc, (TimeoutError,)):
        if domain_deadline_expired:
            return AiAgentExecutionError(
                "TASK_DEADLINE_EXCEEDED",
                "领域操作截止时间已到，本次任务尚未完成。",
                retryable=True,
                **correlation,
            )
        return AiAgentExecutionError(
            "AI_REQUEST_TIMEOUT",
            "AI 请求或工具等待超时，本次任务尚未完成。",
            retryable=True,
            **correlation,
        )
    if isinstance(exc, UserError):
        return AiAgentExecutionError(
            "AI_MODEL_REQUEST_UNSUPPORTED",
            safe_model_error_text(str(exc)) or "模型请求参数不受支持。",
            retryable=False,
            details=model_error_attribution(
                use_case_id=use_case_id,
                model_id=model_id,
                model_name=model_name,
            ),
            **correlation,
        )
    if isinstance(exc, (UnexpectedModelBehavior, AgentRunError)):
        return AiAgentExecutionError(
            exc.__class__.__name__,
            safe_model_error_text(str(exc)) or exc.__class__.__name__,
            **correlation,
        )
    exc_module = str(getattr(exc.__class__, "__module__", "") or "")
    if exc_module.startswith(("openai", "anthropic", "google.genai", "httpx", "httpcore")):
        raw_status = getattr(exc, "status_code", None)
        status_int = raw_status if isinstance(raw_status, int) else None
        is_retryable = status_int is None or status_int in {408, 425, 429} or status_int >= 500
        detail = safe_model_error_text(getattr(exc, "message", None) or str(exc))
        message = (
            f"模型服务接口异常（{exc.__class__.__name__}）：{detail}"
            if detail
            else f"模型服务接口异常（{exc.__class__.__name__}）。"
        )
        return AiAgentExecutionError(
            "AI_PROVIDER_API_ERROR",
            message,
            retryable=is_retryable,
            details={
                **model_error_attribution(
                    use_case_id=use_case_id,
                    model_id=model_id,
                    model_name=model_name,
                ),
                "exception_type": f"{exc_module}.{exc.__class__.__name__}",
                **({"status_code": status_int} if status_int is not None else {}),
            },
            **correlation,
        )
    return AiAgentExecutionError(
        "AI_AGENT_RUN_FAILED",
        "AI Agent 运行失败。",
        retryable=True,
        **correlation,
    )


class AiAgentStreamSession(Generic[OutputT]):
    """一次流式 run 的 opaque owner。

    协议层只能通过 ``events()`` 拿到已脱敏边界的 native event iterator 和相关
    ID；raw Agent、deps、usage limits 不外泄，``agent.run_stream_events()``
    也只发生在这里。
    """

    def __init__(
        self,
        *,
        profile: AiAgentExecutionProfile[OutputT],
        agent: Agent[AiAgentDependencies, OutputT],
        dependencies: AiAgentDependencies,
        execution_context: AiExecutionContext,
        conversation_id: str,
        message_history: list[ModelMessage],
        captured_messages: list[ModelMessage],
        technical_trace: AiAgentTrace,
        output_validator: OutputValidator[OutputT] | None = None,
        deferred_tool_results: DeferredToolResults | None = None,
        run_support: Any = None,
        usage: RunUsage | None = None,
        model_id: str = "",
        model_name: str = "",
    ) -> None:
        """只有绑定会话存储的运行负责提交原生历史与 Deferred。"""

        self._profile = profile
        self._agent = agent
        self._dependencies = dependencies
        self._execution_context = execution_context
        self._conversation_id = conversation_id
        self._message_history = list(message_history)
        self._captured_messages = captured_messages
        self._technical_trace = technical_trace
        self._output_validator = output_validator
        self._deferred_tool_results = deferred_tool_results
        self._run_support = run_support
        self._usage = usage
        self._model_id = str(model_id or "").strip()
        self._model_name = str(model_name or "").strip()
        self._run_id = execution_context.attempt_id
        self._started = False
        self._history_persisted = False
        self._completed = False
        self._failure_error: AiAgentExecutionError | None = None
        self.cancelled = False
        self._result: AgentRunResult[Any] | None = None
        self._events: (
            AsyncIterator[AgentStreamEvent | AgentRunResultEvent[Any]] | None
        ) = None

    @property
    def conversation_id(self) -> str:
        return self._conversation_id

    @property
    def task_run_id(self) -> str:
        return self._execution_context.task_run_id

    @property
    def attempt_id(self) -> str:
        return self._execution_context.attempt_id

    @property
    def run_id(self) -> str:
        return self._run_id

    @property
    def trace_id(self) -> str:
        return self._technical_trace.trace_id

    @property
    def history_persisted(self) -> bool:
        return self._history_persisted

    @property
    def completed(self) -> bool:
        """原生 run 已正常完成。"""

        return self._completed

    @property
    def failure_error(self) -> AiAgentExecutionError | None:
        """流被协议适配器消费后仍可读取的稳定失败终态。"""

        return self._failure_error

    def events(
        self,
        new_messages: Sequence[ModelMessage],
    ) -> AsyncIterator[AgentStreamEvent | AgentRunResultEvent[Any]]:
        """启动本轮原生流；同一 session 只允许调用一次。"""
        if self._started:
            raise AiAgentExecutionError(
                "AI_AGENT_STREAM_ALREADY_STARTED",
                "当前流式运行已经启动，不能再次注入消息。",
                conversation_id=self._conversation_id,
                task_run_id=self.task_run_id,
            )
        self._started = True
        self._new_input_messages = list(new_messages)
        self._events = self._stream(self._new_input_messages)
        return self._events

    async def aclose_events(self) -> None:
        """关闭未消费完的 native event iterator，幂等。"""

        iterator = self._events
        if iterator is not None:
            self._events = None
            try:
                await iterator.aclose()
            except Exception:
                pass

    @asynccontextmanager
    async def _domain_deadline_scope(self) -> AsyncIterator[None]:
        if self._execution_context.deadline_at is None:
            yield
            return
        remaining = self._execution_context.remaining_seconds()
        async with asyncio.timeout(max(0.0, float(remaining or 0.0))):
            yield

    async def _stream(
        self,
        new_messages: list[ModelMessage],
    ) -> AsyncIterator[AgentStreamEvent | AgentRunResultEvent[Any]]:
        try:
            # 交互主对话不设整轮倒计时；仅显式携带 domain_deadline_seconds 的后台 focused Agent 施加静音截止保护。
            with bind_ai_conversation(self._conversation_id):
                async with self._domain_deadline_scope():
                    async with self._agent.run_stream_events(
                        None,
                        message_history=[*self._message_history, *new_messages],
                        deferred_tool_results=self._deferred_tool_results,
                        conversation_id=self._conversation_id,
                        run_id=self._execution_context.attempt_id,
                        cancellation_token=current_cancellation_token(),
                        deps=self._dependencies,
                        usage=self._usage,
                        usage_limits=UsageLimits(
                            request_limit=self._profile.max_model_requests,
                            tool_calls_limit=self._profile.max_tool_calls,
                        ),
                    ) as native_events:
                        async for event in native_events:
                            if isinstance(event, AgentRunResultEvent):
                                self._complete_with_result(event.result)
                            yield event
        except RunCancelled as exc:
            self.cancelled = True
            # 原生快照保留部分输出与已完成工具结果；悬空调用由框架在下轮修复。
            if self._run_support is not None and not self._history_persisted:
                self._run_support.fail(exc.all_messages(), self._run_id)
                self._history_persisted = True
            raise
        except Exception as exc:
            error = exc if isinstance(exc, AiAgentExecutionError) else _safe_agent_error(
                exc,
                validator=self._output_validator,
                model_messages=self._captured_messages,
                conversation_id=self._conversation_id,
                task_run_id=self.task_run_id,
                run_id=self._run_id,
                trace_id=self.trace_id,
                tool_call_limit=self._profile.max_tool_calls,
                tool_calls_used=self._dependencies.tool_runtime.unique_call_count,
                use_case_id=self._profile.use_case_id,
                model_id=self._model_id,
                model_name=self._model_name,
                domain_deadline_expired=self._execution_context.expired(),
            )
            if self._run_support is not None:
                summary = self._run_support.failure_summary()
                if summary:
                    error.args = (str(error) + "\n" + summary,)
            diagnostic = {"code": error.code, "message": str(error), "details": error.details}
            # 已发生的原生消息和已消费输入一起持久化，失败不自动重放副作用。
            if self._run_support is not None and not self._history_persisted:
                self._run_support.fail(self._captured_messages, self._run_id, error=diagnostic)
                self._history_persisted = True
            self._failure_error = error
            raise error from None

    def _complete_with_result(self, result: AgentRunResult[Any]) -> None:
        self._run_id = str(result.run_id or "") or self._run_id
        if self._run_support is not None:
            self._run_support.finish(result)
            self._history_persisted = True
        self._technical_trace.set_agent_run_id(self._run_id)
        self._execution_context.bounded_timeout_seconds()
        self._result = result
        self._completed = True

    @property
    def result(self) -> AgentRunResult[Any] | None:
        """完成后的官方 run result；未完成返回 None。"""

        return self._result

    @property
    def deferred_output(self) -> DeferredToolRequests | None:
        """run 以 external deferred tool call 暂停时的官方请求对象。"""

        result = self._result
        if result is not None and isinstance(result.output, DeferredToolRequests):
            return result.output
        return None

    def require_outcome(self) -> AiAgentRunOutcome[OutputT]:
        """返回原生执行结果与诊断关联。"""

        if self._result is None or not self._completed:
            raise AiAgentExecutionError(
                "AI_AGENT_STREAM_RESULT_UNAVAILABLE",
                "流式运行尚未产生类型化完成结果。",
                conversation_id=self._conversation_id,
                task_run_id=self.task_run_id,
                run_id=self._run_id,
                trace_id=self.trace_id,
            )
        result = self._result
        return AiAgentRunOutcome(
            output=result.output,
            conversation_id=self._conversation_id,
            task_run_id=self.task_run_id,
            attempt_id=self._execution_context.attempt_id,
            run_id=self._run_id,
            trace_id=self.trace_id,
            usage=_safe_usage(result.usage),
            messages=[
                *self._message_history,
                *self._new_input_messages,
                *result.new_messages(),
            ],
        )


class AiAgentFactory:
    """唯一 Pydantic Agent 装配 owner。"""

    def __init__(
        self,
        *,
        app_dir: Path | str,
        app_config: dict[str, Any] | None,
        model_binding_factory: ModelBindingFactory = (
            create_pydantic_model_binding_for_use_case
        ),
        instrumentation: AiAgentInstrumentation | None = None,
    ) -> None:
        self.app_dir = Path(app_dir)
        self.app_config = dict(app_config or {})
        self.model_binding_factory = model_binding_factory
        self.instrumentation = instrumentation or AiAgentInstrumentation(
            self.app_dir / "data" / "logs" / "ai_traces" / "agent_spans.jsonl"
        )

    @staticmethod
    def _bounded_model_settings(
        base: ModelSettings,
        *,
        allow_text_output: bool = True,
    ) -> Callable[[RunContext[AiAgentDependencies]], ModelSettings]:
        base_settings = dict(base)

        def settings(ctx: RunContext[AiAgentDependencies]) -> ModelSettings:
            request_timeout = ctx.deps.execution_context.bounded_timeout_seconds()
            configured = base_settings.get("timeout")
            if isinstance(configured, (int, float)) and configured > 0:
                request_timeout = min(request_timeout, float(configured))
            current = ModelSettings(**{**base_settings, "timeout": request_timeout})
            limit = ctx.deps.tool_runtime.max_tool_calls
            if limit is not None and limit - ctx.usage.tool_calls <= 1:
                current["parallel_tool_calls"] = False
            if allow_text_output and limit is not None and ctx.usage.tool_calls >= limit:
                # 文本输出 Agent 在收尾时约束 tool_choice，避免模型继续调用历史里已隐藏的查询工具或空壳 run_code。
                # 纯结构化输出 Agent 已由 PrepareTools 清空 function_tools，只保留 output_tools；
                # 若显式传 ToolOrOutput(function_tools=[])，思考/不支持 required 的模型会被 SDK 视为强制 tool_choice 而抛 UserError。
                current["tool_choice"] = ToolOrOutput(function_tools=[])
            return current

        return settings

    def _build_agent(
        self,
        *,
        profile: AiAgentExecutionProfile[OutputT],
        binding: PydanticModelBinding,
        instructions: str,
        toolset: AiToolSet,
        output_validator: OutputValidator[OutputT] | None,
        model_override: Model | None,
    ) -> Agent[AiAgentDependencies, OutputT]:
        """集中装配唯一 Agent 定义；审批与 Deferred 使用原生工具机制。"""

        if any(
            item.approval_required for item in toolset.definitions
        ) and DeferredToolRequests not in get_args(profile.output_type):
            raise AiAgentExecutionError(
                "TOOL_APPROVAL_REQUIRED", "当前 focused Agent 不提供人工审批入口。"
            )

        def run_dynamic_instructions(ctx: RunContext[AiAgentDependencies]) -> str | None:
            # 静态业务规则以字面量指令段前置（dynamic=False），本函数仅提供会话级动态背景与预算提示，
            # 避免每轮页面切换或工具发现改写系统前缀。脚本异常回执与页面背景在 project_model_request 投影。
            support = ctx.deps.tool_runtime.run_support
            background = support.context_instructions() if support is not None else ""
            return "\n\n".join(filter(None, (background, agent_budget_instructions(ctx)))) or None

        allow_text_output = profile.output_type is str or str in get_args(profile.output_type)
        configured_window, window_resolved = resolve_model_context_window(
            self.app_config,
            model_name=str(binding.model_name or binding.model_id or ""),
            model_config=binding.model_config,
        )
        context_usage_capabilities = (
            [
                build_context_usage_capability(
                    window_tokens=configured_window,
                    resolved=window_resolved,
                )
            ]
            if profile.python_tools
            else []
        )
        agent: Agent[AiAgentDependencies, OutputT] = Agent(
            model_override or binding.model,
            output_type=profile.output_type,
            instructions=[instructions, run_dynamic_instructions] if instructions else run_dynamic_instructions,
            deps_type=AiAgentDependencies,
            model_settings=self._bounded_model_settings(
                binding.model_settings,
                allow_text_output=allow_text_output,
            ),
            retries=profile.retries,
            tools=[USER_INPUT_TOOL] if profile.user_input_tool else [],
            toolsets=[build_pydantic_toolset(toolset)],
            name=profile.use_case_id.replace(".", "_"),
            capabilities=[
                ToolSearch(strategy=match_tool_queries, max_results=10),
                Hooks(before_node_run=receive_user_updates, before_model_request=checkpoint_model_inputs,
                      model_request=project_model_request, before_tool_validate=close_search_arguments),
                HandleDeferredToolCalls(handler=handle_configured_tool_approvals),
                PrepareTools(_prepare_tools_within_usage_limit),
                _ImageBatchProgressCapability(),
                *(build_python_capabilities(
                    toolset, max_tool_calls=profile.max_tool_calls, retries=profile.python_retries,
                    max_output_bytes=profile.max_tool_output_bytes,
                ) if profile.python_tools else []),
                *context_usage_capabilities,
            ],
        )
        agent.instrument = self.instrumentation.settings
        if output_validator is not None:
            agent.output_validator(output_validator)
        return agent

    def run_sync(
        self,
        *,
        profile: AiAgentExecutionProfile[OutputT],
        instructions: str,
        user_prompt: str | Sequence[UserContent],
        toolset: AiToolSet,
        use_case_state: Any = None,
        output_validator: OutputValidator[OutputT] | None = None,
        actor_id: str = "local-user",
        tenant_id: str = "local",
        business_scope: Mapping[str, str] | None = None,
        idempotency_context: Mapping[str, str] | None = None,
        timeout_seconds: float | None = None,
        domain_deadline_seconds: float | None = None,
        model_override: Model | None = None,
    ) -> AiAgentRunOutcome[OutputT]:
        """执行 focused Agent，消费原生事件并返回结果；业务调用不创建会话。"""
        conversation_id = current_ai_conversation() or f"focused_{uuid4().hex}"

        async def execute() -> AiAgentRunOutcome[OutputT]:
            async with self.open_stream_run(
                profile=profile, instructions=instructions, toolset=toolset,
                conversation_id=conversation_id, use_case_state=use_case_state,
                output_validator=output_validator, actor_id=actor_id, tenant_id=tenant_id,
                business_scope=business_scope, idempotency_context=idempotency_context,
                timeout_seconds=timeout_seconds,
                domain_deadline_seconds=domain_deadline_seconds,
                model_override=model_override,
            ) as session:
                async for _event in session.events([ModelRequest(parts=[UserPromptPart(user_prompt)])]):
                    pass
                return session.require_outcome()

        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(execute())
        context = copy_context()
        with ThreadPoolExecutor(max_workers=1) as executor:
            return executor.submit(context.run, asyncio.run, execute()).result()

    @asynccontextmanager
    async def open_stream_run(
        self,
        *,
        profile: AiAgentExecutionProfile[OutputT],
        instructions: str,
        toolset: AiToolSet,
        conversation_id: str,
        message_history: Sequence[ModelMessage] | None = None,
        deferred_tool_results: DeferredToolResults | None = None,
        run_support: Any = None,
        usage: RunUsage | None = None,
        use_case_state: Any = None,
        output_validator: OutputValidator[OutputT] | None = None,
        actor_id: str = "local-user",
        tenant_id: str = "local",
        business_scope: Mapping[str, str] | None = None,
        idempotency_context: Mapping[str, str] | None = None,
        timeout_seconds: float | None = None,
        domain_deadline_seconds: float | None = None,
        model_override: Model | None = None,
    ) -> AsyncIterator[AiAgentStreamSession[OutputT]]:
        """协议无关的流式运行入口，装配语义与 ``run_sync`` 完全一致。

        一次用户发送不是向正在运行的 Agent 注入消息，而是用服务端可信历史
        加本轮用户输入启动一次新 run；run 完成后用 ``result.all_messages()``
        原子替换该 conversation 的完整历史。

        ``deferred_tool_results`` 供后台 continuation 使用：同一
        ``conversation_id``、新 run_id、不注入新的 ``UserPromptPart``，用官方
        结果闭合上一轮悬空的 external deferred tool call。Factory 不维护第二套
        deferred 状态机；关联、屏障与提交状态由 link ledger 负责。
        """

        if toolset.toolset_id != profile.toolset_id:
            raise AiAgentExecutionError(
                "TOOLSET_BINDING_MISMATCH",
                "Agent execution profile 与 ToolSet 不一致。",
            )
        normalized_conversation_id = str(conversation_id or "").strip()
        if not normalized_conversation_id:
            raise AiAgentExecutionError(
                "AI_CHAT_CONVERSATION_ID_INVALID",
                "流式运行必须携带 conversation ID。",
            )
        effective_timeout = min(
            profile.timeout_seconds,
            float(timeout_seconds or profile.timeout_seconds),
        )
        effective_business_scope: dict[str, str] = dict(business_scope or {})
        execution_context = AiExecutionContext.create(
            timeout_seconds=domain_deadline_seconds,
            io_timeout_seconds=effective_timeout,
            budget_profile=profile.budget_profile,
            cancellation_check=check_cancellation,
            actor_id=actor_id,
            tenant_id=tenant_id,
            permissions=profile.permissions,
            business_scope=effective_business_scope,
            idempotency_context=idempotency_context,
            allow_write=profile.allow_write,
        )
        run_id = execution_context.attempt_id
        trace_id = ""
        captured_messages: list[ModelMessage] = []
        session: AiAgentStreamSession[OutputT] | None = None
        binding_model_id = ""
        binding_model_name = ""
        try:
            binding = self.model_binding_factory(
                self.app_dir,
                self.app_config,
                profile.use_case_id,
                timeout_seconds=effective_timeout,
                default_timeout_seconds=profile.timeout_seconds,
            )
            binding_model_id = str(binding.model_id or "").strip()
            binding_model_name = str(
                binding.model_config.get("name") or binding.model_name or binding.model_id or ""
            ).strip()
            runtime = AiToolRuntime(
                toolset=toolset,
                execution_context=execution_context,
                max_tool_calls=profile.max_tool_calls,
                max_output_bytes=profile.max_tool_output_bytes,
            )
            runtime.run_support = run_support
            configured_window, _ = resolve_model_context_window(
                self.app_config,
                model_name=str(binding.model_name or binding.model_id or ""),
                model_config=binding.model_config,
            )
            runtime.context_window = configured_window
            runtime.compaction_enabled = bool(profile.python_tools)
            dependencies = AiAgentDependencies(
                use_case_id=profile.use_case_id,
                execution_context=execution_context,
                tool_runtime=runtime,
                use_case_state=use_case_state,
                invocation_id=execution_context.attempt_id,
            )
            agent = self._build_agent(
                profile=profile,
                binding=binding,
                instructions=instructions,
                toolset=toolset,
                output_validator=output_validator,
                model_override=model_override,
            )
            entity_ids = {
                key: value
                for key, value in dict(business_scope or {}).items()
                if str(key).endswith("_id")
            }
            with capture_run_messages() as captured_messages:
                with self.instrumentation.start_run_span(
                    use_case_id=profile.use_case_id,
                    conversation_id=normalized_conversation_id,
                    invocation_id=execution_context.attempt_id,
                    business_entity_ids=entity_ids,
                ) as technical_trace:
                    trace_id = technical_trace.trace_id
                    technical_trace.set_agent_run_id(run_id)
                    session = AiAgentStreamSession(
                        profile=profile,
                        agent=agent,
                        dependencies=dependencies,
                        execution_context=execution_context,
                        conversation_id=normalized_conversation_id,
                        message_history=list(message_history or []),
                        captured_messages=captured_messages,
                        technical_trace=technical_trace,
                        output_validator=output_validator,
                        deferred_tool_results=deferred_tool_results,
                        run_support=run_support,
                        usage=usage,
                        model_id=binding_model_id,
                        model_name=binding_model_name,
                    )
                    try:
                        yield session
                    finally:
                        await session.aclose_events()
        except RunCancelled:
            raise
        except Exception as exc:
            error = exc if isinstance(exc, AiAgentExecutionError) else _safe_agent_error(
                exc,
                validator=output_validator,
                model_messages=captured_messages,
                conversation_id=normalized_conversation_id,
                task_run_id=execution_context.task_run_id,
                run_id=run_id,
                trace_id=trace_id,
                use_case_id=profile.use_case_id,
                model_id=binding_model_id,
                model_name=binding_model_name,
                domain_deadline_expired=execution_context.expired(),
            )
            if session is None and run_support is not None:
                run_support.fail([], run_id, error={
                    "code": error.code, "message": str(error), "details": error.details,
                })
            raise error from None
        finally:
            # 流提前关闭时仍保存原生历史；全局对话使用同一 CAS 提交边界。
            if (
                run_support is not None
                and session is not None
                and captured_messages
                and not session.history_persisted
            ):
                try:
                    run_support.fail(captured_messages, session.run_id)
                except Exception as persistence_exc:
                    _logger.warning(
                        "流式运行捕获消息持久化失败：%s",
                        persistence_exc,
                    )


__all__ = [
    "AiAgentExecutionError",
    "AiAgentExecutionProfile",
    "AiAgentFactory",
    "AiAgentRunOutcome",
]
