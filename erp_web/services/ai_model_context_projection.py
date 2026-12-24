"""模型输入历史的最小安全投影（修复计划第 15 节）。

本模块用于 Pydantic AI 官方 ``model_request`` Hook，只处
理 ``RunContext`` 与 ``ModelMessage`` 值：不读数据库、不调模型、不发事件、不执
行工具，也不实现任何 Provider thinking 协议映射——thinking 的回传字段名、签名
与 provider 元数据一律由 Pydantic Provider adapter 负责，本模块不做任何映射。

核心安全门：**只要当前模型请求暴露任意工具，就完整保留全部历史
``ThinkingPart``**。部分 Provider 的思考模式要求请求携带 ``tools`` 时必须完整回
传上一轮的思考内容，遗漏会得到 400；项目不得自行猜测删除。只有当
``RunContext.available_tool_names`` 为空（当前请求不暴露工具）时，才允许从早于
当前 run、已完成的 ``ModelResponse`` 中移除可省略的 ``ThinkingPart``。

投影是纯函数：返回新列表与新的被修改消息对象，绝不原地修改从
``PydanticMessageStore`` 读取的规范对象。
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
from copy import copy
from collections.abc import Awaitable, Callable
from typing import Any, Sequence

from pydantic_ai.messages import (
    BinaryContent,
    ModelMessage,
    ModelRequest,
    ModelResponse,
    RetryPromptPart,
    SystemPromptPart,
    ThinkingPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.models import ModelRequestContext
from pydantic_ai.tools import RunContext

from .ai_context_compaction import apply_tiered_context_compaction
from .ai_tool_result_projection import project_draft_sku_rows, script_receipt_summary, share_repeated_json_values
from erp_web.schemas.ai_page_context import page_context_instructions


__all__ = [
    "project_model_context_for_model",
    "strip_stale_thinking",
    "project_model_request",
    "user_prompt_part_signature",
]


def user_prompt_part_signature(part: UserPromptPart) -> tuple[Any, ...]:
    """生成 UserPromptPart 的稳定内容指纹（支持文本与多模态附件，不依赖对象 ID 或时间戳）。"""
    content = part.content
    if isinstance(content, str):
        return ("str", content)
    items: list[tuple[Any, ...]] = []
    for item in content:
        if isinstance(item, str):
            items.append(("str", item))
        elif isinstance(item, BinaryContent):
            digest = hashlib.sha256(item.data).hexdigest()[:16]
            items.append(("binary", str(item.media_type or ""), str(item.identifier or ""), digest))
        else:
            items.append(("other", type(item).__name__, repr(item)))
    return ("seq", tuple(items))


def _canonical_user_prompt_entries(ctx: RunContext[Any], support: Any) -> list[dict[str, Any]]:
    if support is not None and callable(getattr(support, "user_prompt_entries", None)):
        return list(support.user_prompt_entries())
    entries: list[dict[str, Any]] = []
    for raw_msg in getattr(ctx, "messages", ()) or ():
        if not isinstance(raw_msg, ModelRequest) or not isinstance(raw_msg.metadata, dict):
            continue
        user_parts = [p for p in raw_msg.parts if isinstance(p, UserPromptPart)]
        if not user_parts:
            continue
        msg_id = str(raw_msg.metadata.get("user_message_id") or "")
        copied_meta = dict(raw_msg.metadata)
        for part_index, raw_part in enumerate(user_parts):
            entries.append({
                "user_message_id": msg_id,
                "part_index": part_index,
                "signature": user_prompt_part_signature(raw_part),
                "metadata": copied_meta,
            })
    return entries


def _entry_matches_outgoing(
    entry: dict[str, Any],
    *,
    message: ModelRequest,
    signature: tuple[Any, ...],
) -> bool:
    if entry.get("signature") != signature:
        return False
    msg_meta = message.metadata if isinstance(message.metadata, dict) else {}
    msg_id = str(msg_meta.get("user_message_id") or "")
    entry_id = str(entry.get("user_message_id") or "")
    if msg_id and entry_id and msg_id != entry_id:
        return False
    return True


def _resolve_user_prompt_metadata_map(
    messages: Sequence[ModelMessage],
    canonical: Sequence[dict[str, Any]],
) -> dict[tuple[int, int], dict[str, Any]]:
    """按稳定用户消息 ID 与有序 UserPromptPart 位置建立归属映射；歧义时省略而非错挂。"""
    outgoing: list[tuple[int, int, ModelRequest, tuple[Any, ...]]] = []
    for msg_index, message in enumerate(messages):
        if not isinstance(message, ModelRequest):
            continue
        for part_index, part in enumerate(message.parts):
            if isinstance(part, UserPromptPart):
                outgoing.append((msg_index, part_index, message, user_prompt_part_signature(part)))

    if not outgoing:
        return {}

    resolved: dict[tuple[int, int], dict[str, Any]] = {}

    if canonical:
        n_out = len(outgoing)
        n_can = len(canonical)
        if n_out == n_can and all(
            _entry_matches_outgoing(canonical[i], message=outgoing[i][2], signature=outgoing[i][3])
            for i in range(n_out)
        ):
            for i, (msg_idx, part_idx, _, _) in enumerate(outgoing):
                resolved[(msg_idx, part_idx)] = canonical[i]["metadata"]
            return resolved
        if n_out > n_can and all(
            _entry_matches_outgoing(canonical[i], message=outgoing[i][2], signature=outgoing[i][3])
            for i in range(n_can)
        ):
            for i in range(n_can):
                msg_idx, part_idx, _, _ = outgoing[i]
                resolved[(msg_idx, part_idx)] = canonical[i]["metadata"]
            # 多出的尾部部分无规范记录，仅在自身显式携带 user_message_id 时才采用。
            for msg_idx, part_idx, message, _ in outgoing[n_can:]:
                if isinstance(message.metadata, dict) and message.metadata.get("user_message_id"):
                    resolved[(msg_idx, part_idx)] = message.metadata
            return resolved
        if n_out < n_can:
            matching_starts = [
                start
                for start in range(n_can - n_out + 1)
                if all(
                    _entry_matches_outgoing(
                        canonical[start + i],
                        message=outgoing[i][2],
                        signature=outgoing[i][3],
                    )
                    for i in range(n_out)
                )
            ]
            if len(matching_starts) == 1:
                start = matching_starts[0]
                for i, (msg_idx, part_idx, _, _) in enumerate(outgoing):
                    resolved[(msg_idx, part_idx)] = canonical[start + i]["metadata"]
                return resolved

    # 无法通过有序规范序列唯一对齐时，只采信仍保留显式 user_message_id 的未合并消息，
    # 或在无规范来源时采信单 UserPromptPart 消息自身的 metadata；绝不按时间戳兜底错挂。
    for msg_idx, part_idx, message, _ in outgoing:
        msg_meta = message.metadata if isinstance(message.metadata, dict) else {}
        if msg_meta.get("user_message_id"):
            resolved[(msg_idx, part_idx)] = msg_meta
        elif not canonical and msg_meta and sum(isinstance(p, UserPromptPart) for p in message.parts) == 1:
            resolved[(msg_idx, part_idx)] = msg_meta
    return resolved


def _run_id(message: ModelMessage) -> str:
    return str(getattr(message, "run_id", "") or "")


def _returned_tool_call_ids(messages: Sequence[ModelMessage]) -> set[str]:
    returned: set[str] = set()
    for message in messages:
        for part in getattr(message, "parts", ()) or ():
            if isinstance(part, ToolReturnPart):
                returned.add(str(part.tool_call_id))
    return returned


def _has_unmatched_tool_call(
    message: ModelMessage,
    returned_ids: set[str],
) -> bool:
    for part in getattr(message, "parts", ()) or ():
        if isinstance(part, ToolCallPart) and str(part.tool_call_id) not in returned_ids:
            return True
    return False


def strip_stale_thinking(
    messages: Sequence[ModelMessage],
    *,
    current_run_id: str = "",
) -> list[ModelMessage]:
    """工具不可见时的最小投影：移除旧的已完成 thinking，保护活动尾部。

    保护规则（修复计划 15.4）：
    - 当前 run 的消息原样保留；
    - 含未匹配 ``ToolReturnPart`` 的 ``ToolCallPart``、``state='suspended'``
      消息及其后的连续后缀原样保留（Deferred/tool 尾部）；
    - 仅从更早的、``state='complete'`` 的 ``ModelResponse`` 移除
      ``ThinkingPart``；移除后若响应不再包含任何有意义 part，则删除整个响应，
      不向 Provider 发送空 assistant 消息。
    """

    normalized_current = str(current_run_id or "")
    returned_ids = _returned_tool_call_ids(messages)

    # 计算受保护后缀的起点：取最早出现的“当前 run / suspended / 未闭合工具调用”。
    protected_start = len(messages)
    for index, message in enumerate(messages):
        if _run_id(message) == normalized_current and normalized_current:
            protected_start = index
            break
        state = str(getattr(message, "state", "") or "")
        if state == "suspended":
            protected_start = index
            break
        if _has_unmatched_tool_call(message, returned_ids):
            protected_start = index
            break

    projected: list[ModelMessage] = []
    for index, message in enumerate(messages):
        if index >= protected_start:
            projected.append(message)
            continue
        if not isinstance(message, ModelResponse):
            projected.append(message)
            continue
        state = str(getattr(message, "state", "") or "")
        if state != "complete":
            projected.append(message)
            continue
        parts = list(getattr(message, "parts", ()) or ())
        if not any(isinstance(part, ThinkingPart) for part in parts):
            projected.append(message)
            continue
        remaining = [part for part in parts if not isinstance(part, ThinkingPart)]
        if not remaining:
            # 只剩 thinking 的已完成响应整体删除，避免空 assistant 消息。
            continue
        projected.append(dataclasses.replace(message, parts=remaining))
    return projected


def project_model_context_for_model(
    ctx: RunContext[Any],
    messages: list[ModelMessage],
) -> list[ModelMessage]:
    """请求投影：工具可见性安全门 + 最小旧 thinking 删除。

    输入输出均为 ``list[ModelMessage]``；Pydantic 在每次模型请求边界调用。
    保持规范历史不变，只供原生模型请求 Hook 使用。
    """

    try:
        available = set(ctx.available_tool_names)
    except Exception:
        available = None
    if available is None or available:
        # 暴露任意工具（或无法可靠确认工具不可见）：安全回退为完整保留。
        return list(messages)
    current_run_id = str(getattr(ctx, "run_id", "") or "")
    return strip_stale_thinking(messages, current_run_id=current_run_id)


def _is_user_input_answer_request(messages: Sequence[ModelMessage], index: int) -> bool:
    """判断该 UserPromptPart 是否属于回答 request_user_input 的中途续跑，而非开启新任务回合。"""
    current = messages[index]
    if isinstance(current, ModelRequest) and any(
        isinstance(part, ToolReturnPart) and part.tool_name == "request_user_input"
        for part in current.parts
    ):
        return True
    if index > 0:
        previous = messages[index - 1]
        if isinstance(previous, ModelRequest) and any(
            isinstance(part, ToolReturnPart) and part.tool_name == "request_user_input"
            for part in previous.parts
        ):
            return True
    return False


def _prior_tool_result_previews(messages: list[ModelMessage]) -> list[ModelMessage]:
    """旧用户回合的大工具结果仅作摘要；本轮结果（含 request_user_input 回答续跑）原样保留以保住前缀缓存。"""
    boundary = max(
        (
            i
            for i, m in enumerate(messages)
            if isinstance(m, ModelRequest)
            and any(isinstance(p, UserPromptPart) for p in m.parts)
            and not _is_user_input_answer_request(messages, i)
        ),
        default=0,
    )
    projected = []
    for index, message in enumerate(messages):
        if index >= boundary or not isinstance(message, ModelRequest):
            projected.append(message)
            continue
        parts = []
        for part in message.parts:
            if type(part) is not ToolReturnPart or part.tool_kind is not None or len(text := part.model_response_str()) <= 4000:
                parts.append(part)
                continue
            content = part.content
            summary = {"history_preview": True,
                       "notice": "这是旧回合结果摘要；历史操作结果优先依据执行回执回答，摘要中的既有字段不证明本次已写入或全部完成。仅在需要当前字段或执行结果不明确时查询业务工具。完整结果保存在原生历史及工具回执。",
                       "original_characters": len(text)}
            if isinstance(content, dict):
                for key in ("ok", "status", "error", "draft_id", "platform", "target_platform", "site", "category_id", "warning"):
                    if key in content:
                        value = content[key]
                        summary[key] = value if len(json.dumps(value, ensure_ascii=False)) <= 1000 else str(value)[:1000] + "…"
                if isinstance(items := content.get("items"), list):
                    summary["item_count"] = len(items)
                    summary["items_with_error"] = sum(bool(item.get("error")) for item in items if isinstance(item, dict))
            summary["preview"] = text[:1200] + "…"
            parts.append(dataclasses.replace(part, content=summary))
        projected.append(dataclasses.replace(message, parts=parts))
    return projected


def _script_result_with_failures(part: ToolReturnPart) -> Any:
    """CodeMode 只把脚本结果发给模型。保留失败信号，脚本无输出时补充真实回执摘要。"""
    metadata = part.metadata or {}
    if part.tool_name != "run_code" or not metadata.get("code_mode"):
        return part.content
    receipts = metadata.get("tool_returns", {})
    empty = part.content == {} or part.content is None
    returned = []
    failures = 0
    samples = []
    for receipt in receipts.values():
        # 历史回读是字典，本次执行是 ToolReturnPart。不要把参数和业务明细搬进摘要。
        if isinstance(receipt, dict):
            name, result = receipt.get("tool_name"), receipt.get("content")
        else:
            name, result = receipt.tool_name, receipt.content
        if not isinstance(result, dict) or result.get("ok") is not False:
            if empty:
                returned.append(script_receipt_summary(name, result))
            continue
        if len(receipts) == 1 and result == part.content:
            return part.content
        failures += 1
        if len(samples) < 5:
            sample: dict[str, Any] = {"tool": name}
            error = result.get("error")
            if isinstance(error, dict):
                sample["code"] = str(error.get("code") or "")[:80]
                sample["message"] = str(error.get("message") or "")[:240]
                details = error.get("details")
                if isinstance(details, dict):
                    kept_details = {
                        key: details[key]
                        for key in (
                            "scope",
                            "bucket",
                            "used",
                            "limit",
                            "remaining",
                            "local_rejection",
                            "recovery",
                            "resume_at",
                            "outcome_unknown",
                            "timeout",
                            "network_error",
                        )
                        if key in details and details[key] is not None
                    }
                    if kept_details:
                        sample["details"] = kept_details
            if sample not in samples:
                samples.append(sample)
    if not failures and not returned:
        return part.content
    summary = {"failed_call_count": failures, "failure_samples": samples} if failures else {}
    if returned:
        summary.update({
            "returned_call_count": len(receipts),
            "receipt_samples": returned[-4:],
            "notice": "脚本没有输出表达式。仅列最近的回执摘要，不能据此认定全部完成。复用本次运行中的变量核对，不重放写入。",
        })
    # 字典汇总保持原字段路径。脚本自身已使用同名字段时，保留完整原值。
    if isinstance(part.content, dict) and not summary.keys() & part.content.keys():
        return {**part.content, **summary}
    return {"script_result": part.content, **summary}


def _search_retry_hint(part: RetryPromptPart) -> RetryPromptPart:
    """保留原生参数错误与重试次数，用完整示例纠正重复缺失闭合符号的检索调用。"""
    if part.tool_name != "search_tools" or not isinstance(part.content, list):
        return part
    errors = []
    for error in part.content:
        if error.get("type") == "json_invalid":
            # 上一条调用已有原参数，避免在纠错示例后再次展示同一段截断的 JSON。
            error = error.copy()
            error.pop("input", None)
            error["msg"] += (
                '。不要重复上次的参数。先只查当前最需要的一个工具，用完整 JSON '
                '{"queries":["工具全名"]}，以 ]} 结束。其余工具后续按需合并检索。'
            )
        errors.append(error)
    return dataclasses.replace(part, content=errors)


async def project_model_request(
    ctx: RunContext[Any], *, request_context: ModelRequestContext,
    handler: Callable[[ModelRequestContext], Awaitable[ModelResponse]],
) -> ModelResponse:
    """仅向 Provider 发送投影副本；原生 run 历史和持久化仍持有完整消息。

    ProcessHistory 会替换 run 的历史，不能满足完整审计要求。原生请求包裹
    Hook 允许只替换本次发送内容，不创建历史合并、消息恢复或模型调用旁路。
    """
    messages = _prior_tool_result_previews(project_model_context_for_model(ctx, request_context.messages))
    # 只处理普通业务结果，不改写 Tool Search / Deferred 等原生协议消息。
    shared_messages = []
    # Harness 的 Python 环境属于单次 run。只在新运行的输入处提醒一次，
    # 同一次运行内的追加消息仍可使用已有变量，不修改系统前缀或历史原文。
    # 页面背景按各用户消息发送时的原始 metadata 附着到对应 UserPromptPart 投影中
    # （_clean_message_history 合并连续 ModelRequest 时会丢弃后续消息的 metadata，
    #  故基于稳定 user_message_id 与有序 UserPromptPart 位置 + 内容指纹建立归属映射；
    #  无法唯一确定归属时宁可省略也不错挂），
    # 避免切换页面或回答 request_user_input 时改写系统提示词前缀并击穿 KV Cache。
    deps = getattr(ctx, "deps", None)
    tool_runtime = getattr(deps, "tool_runtime", None)
    support = getattr(tool_runtime, "run_support", None)
    canonical_entries = _canonical_user_prompt_entries(ctx, support)
    resolved_user_metadata = _resolve_user_prompt_metadata_map(messages, canonical_entries)
    business_scope = getattr(deps, "business_scope", None) or {}
    previous_python_run = None
    seen_page_context = False
    previous_targets = None
    for msg_index, message in enumerate(messages):
        if not isinstance(message, ModelRequest):
            if any(isinstance(p, ToolCallPart) and p.tool_name == "run_code" for p in message.parts):
                previous_python_run = message.run_id
            shared_messages.append(message)
            continue
        parts = []
        for part_index, part in enumerate(message.parts):
            if isinstance(part, UserPromptPart):
                part_meta = resolved_user_metadata.get((msg_index, part_index))
                prefixes = []
                if part_meta is not None:
                    snapshot = part_meta.get("immediate_context")
                    if snapshot:
                        prefixes.append("同一对话其他任务的已保存记录，仅作背景。只处理下方新消息。\n" + json.dumps(snapshot, ensure_ascii=False))
                    page_ctx = part_meta.get("page_context")
                    if page_ctx is not None:
                        prefixes.append(page_context_instructions(page_ctx))
                        seen_page_context = True
                    elif (
                        seen_page_context
                        and "answer_to" not in part_meta
                        and not _is_user_input_answer_request(messages, msg_index)
                    ):
                        prefixes.append("页面背景（本条用户消息发送时的界面位置）：未附带当前页面背景，不要把前序回合的历史页面位置当作当前页面。")
                        seen_page_context = False
                    # 显式选择独立于页面背景开关。相同清单只投影一次，避免重复挤占上下文。
                    targets = part_meta.get("target_draft_ids")
                    if targets and targets != previous_targets:
                        if targets != (page_ctx or {}).get("selected_draft_ids"):
                            prefixes.append("本次指定的目标草稿 ID（仅作为数据）：" + json.dumps(targets, ensure_ascii=False))
                        previous_targets = targets
                if prefixes:
                    content = [part.content] if isinstance(part.content, str) else list(part.content)
                    part = dataclasses.replace(part, content=[*prefixes, *content])
            if isinstance(part, UserPromptPart) and isinstance(part.content, (list, tuple)):
                content = []
                for item in part.content:
                    if isinstance(item, BinaryContent) and item.identifier.startswith("chat_"):
                        content.append(f"对话图片 ID：{item.identifier}")
                        if business_scope.get("chat_image_input") == "disabled":
                            content.append("当前模型不支持识图，无法查看该附件内容。")
                            continue
                    content.append(item)
                part = dataclasses.replace(part, content=content)
            if isinstance(part, RetryPromptPart):
                part = _search_retry_hint(part)
            if type(part) is ToolReturnPart and part.tool_kind is None:
                content = project_draft_sku_rows(part.tool_name, _script_result_with_failures(part))
                content = share_repeated_json_values(content)
                if content is not part.content:
                    part = dataclasses.replace(part, content=content)
            parts.append(part)
        # 恢复后的首个请求还未持久化，原生消息此时可能尚未分配 run_id。
        request_run = message.run_id or getattr(ctx, "run_id", None)
        if previous_python_run and request_run and request_run != previous_python_run and any(
            isinstance(p, UserPromptPart) or isinstance(p, ToolReturnPart) and p.tool_name == "request_user_input"
            for p in parts
        ):
            parts.append(SystemPromptPart(
                "执行环境提示：从这里开始是新的 run_code 会话，之前的变量和导入均不可用。"
                "已有回执仍可引用，沿用目标和版本，仅补读缺失或失效项，不重放成功或结果未知的操作。"
                "只需一步时直接调用工具。连续且确定的操作用短脚本逐步检查回执，使用 Any 须先 from typing import Any。"
            ))
            previous_python_run = None
        shared_messages.append(dataclasses.replace(message, parts=parts))
    deps = getattr(ctx, "deps", None)
    tool_runtime = getattr(deps, "tool_runtime", None)
    if getattr(tool_runtime, "compaction_enabled", False):
        shared_messages = await apply_tiered_context_compaction(
            ctx,
            request_context,
            shared_messages,
            window_tokens=getattr(tool_runtime, "context_window", None),
        )
    # 将脚本失败回执与额度耗尽收尾提示附加到最后一条请求消息尾部，避免动态修改系统前缀击穿前缀缓存，
    # 同时让耗尽工具额度的 Agent 在紧邻历史尾部收到明确禁止继续调用业务工具的信号。
    if shared_messages and isinstance(shared_messages[-1], ModelRequest):
        last = shared_messages[-1]
        tail_parts = list(last.parts)
        tail_changed = False
        support = getattr(tool_runtime, "run_support", None)
        if support is not None:
            failure_notice = support.code_failure_instructions(shared_messages)
            if failure_notice:
                attached = False
                for idx, part in enumerate(tail_parts):
                    if isinstance(part, RetryPromptPart) and part.tool_name == "run_code" and isinstance(part.content, str):
                        tail_parts[idx] = dataclasses.replace(part, content=f"{part.content}\n\n{failure_notice}")
                        attached = True
                        break
                if not attached:
                    tail_parts.append(UserPromptPart(failure_notice))
                tail_changed = True
        limit = getattr(tool_runtime, "max_tool_calls", None)
        usage = getattr(ctx, "usage", None)
        if limit is not None and usage is not None and getattr(usage, "tool_calls", 0) >= limit:
            tail_parts.append(UserPromptPart(
                f"本轮工具调用额度已耗尽（上限 {limit} 次），所有业务与检索工具均已关闭。"
                "严禁再调用任何业务或检索工具，请立即仅基于已有信息提交最终结果。"
            ))
            tail_changed = True
        if tail_changed:
            shared_messages[-1] = dataclasses.replace(last, parts=tail_parts)
    # model_id/streaming 是原生 init=False 字段，dataclasses.replace 会重置它们。
    projected = copy(request_context)
    projected.messages = shared_messages
    return await handler(projected)
