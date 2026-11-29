"""长批量任务上下文收口与官方 Harness 分层压缩（仅作用于模型请求投影，不改写原生历史）。

分层顺序：
0. 阶段边界收口（主力）：类目 → 文案 → 属性/变体 → 包装 → 核价 → 预检，
   当后续阶段已启动且前序已完成阶段超过最小回收阈值时，将前序阶段整段替换为确定性阶段回执，
   保留所有用户原话、系统工具发现公告及最近活动尾部。
1. 40% 窗口兜底：复用官方 ``pydantic_ai_harness.compaction.ClearToolResults`` 清理旧工具回执。
2. 60% 窗口兜底：复用官方 ``pydantic_ai_harness.compaction.SummarizingCompaction`` 摘要更早对话，
   并按切分点缓存结果以避免每轮重复摘要或反复击穿前缀缓存。
3. 85% 窗口收尾提醒：临近窗口上限时附加中文阶段汇总提醒，防止模型在满窗时退化。
"""

from __future__ import annotations

from dataclasses import replace
import json
import logging
from typing import Any, Mapping, Sequence

from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    RetryPromptPart,
    SystemPromptPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.models import ModelRequestContext
from pydantic_ai.tools import RunContext
from pydantic_ai_harness.compaction import (
    ClearToolResults,
    ContextUsageEvent,
    ReportContextUsage,
    SummarizingCompaction,
)
from pydantic_ai_harness.compaction._context_window import (
    DEFAULT_CONTEXT_WINDOW,
    resolve_context_window as resolve_harness_context_window,
)
from pydantic_ai_harness.compaction._shared import (
    estimate_context_tokens,
    estimate_token_count,
    find_safe_cutoff,
)

from .ai_code_mode import iter_message_parts
from .ai_context_diagnostics import record_compaction_event, resolve_model_context_window


def build_context_usage_capability(
    *,
    window_tokens: int,
    resolved: bool,
) -> ReportContextUsage[Any]:
    """统一由 Compaction 边界装配官方 ReportContextUsage，避免散落导入 pydantic_ai_harness。"""
    return ReportContextUsage(
        context_window=window_tokens if resolved else None,
        fallback_context_window=window_tokens,
    )

_logger = logging.getLogger(__name__)

STAGE_ORDER: tuple[str, ...] = ("category", "copy", "attributes", "package", "pricing", "validate")
STAGE_LABELS: dict[str, str] = {
    "category": "类目与禁售筛查",
    "copy": "文案生成",
    "attributes": "属性与变体",
    "package": "包装尺寸与重量",
    "pricing": "核价与售价应用",
    "validate": "发布预检",
}
_TOOL_STAGE: dict[str, str] = {
    "category_match": "category",
    "category_match_batch": "category",
    "copy_generate": "copy",
    "copy_generate_batch": "copy",
    "draft_changes_apply": "attributes",
    "product_attributes_update": "attributes",
    "draft_sku_attributes_update": "attributes",
    "draft_sku_variants_check": "attributes",
    "draft_sku_variants_check_batch": "attributes",
    "draft_package_estimates_propose": "package",
    "draft_package_estimates_confirm": "package",
    "product_sku_facts_update": "package",
    "draft_pricing_preview": "pricing",
    "draft_pricing_preview_batch": "pricing",
    "draft_pricing_apply": "pricing",
    "draft_pricing_apply_batch": "pricing",
    "product_publish_validate": "validate",
    "product_publish_validate_batch": "validate",
}

STAGE_CLOSURE_MIN_CHARS = 12_000
CLEAR_TOOL_RESULTS_FRACTION = 0.40
SUMMARIZING_COMPACTION_FRACTION = 0.60
WARN_NEAR_LIMIT_FRACTION = 0.85
MIN_TAIL_MESSAGES = 4

_ERP_SUMMARY_PROMPT = """\
你是 ERP 批量工作流的上下文压缩助手。下方对话将被你的中文摘要替换，必须完整保留续跑所需事实。

请严格按以下标题输出紧凑中文摘要（无内容的栏目可省略，不要输出 Markdown 代码围栏或寒暄）：

## 用户目标与约束
用户的原始任务、排除范围（如跳过图片）及中途做出的关键决定。

## 目标对象
所有目标 draft_id / product_id 清单。

## 已完成写入回执
按阶段列出已实际保存的成功/跳过/禁售/失败对象、失败原因及最新 updated_at（仅依据真实工具回执，不推测）。

## 未完成与待确认事项
尚未完成的阶段或仍需用户确认的缺口（如缺库存、待审批项）。

## 续跑方式
提醒模型：压缩后 REPL 变量已清空，继续前先通过 draft_attributes_read_batch / drafts_query 按草稿 ID 核对当前进度，不要重放已完成的写操作。

<messages>
{messages}
</messages>\
"""


def _returned_call_ids(messages: Sequence[ModelMessage]) -> set[str]:
    returned: set[str] = set()
    for message in messages:
        for part in getattr(message, "parts", ()) or ():
            if isinstance(part, ToolReturnPart):
                returned.add(str(part.tool_call_id))
    return returned


def _protected_suffix_start(messages: Sequence[ModelMessage], *, min_tail: int = MIN_TAIL_MESSAGES) -> int:
    """计算不可压缩的活动尾部起点：保护未闭合工具调用、suspended、待回答提问及最近若干条消息。"""
    n = len(messages)
    if n <= min_tail:
        return 0
    returned = _returned_call_ids(messages)
    limit = n - min_tail
    for idx, message in enumerate(messages):
        if idx >= limit:
            break
        state = str(getattr(message, "state", "") or "")
        if state == "suspended":
            return idx
        for part in getattr(message, "parts", ()) or ():
            if isinstance(part, ToolCallPart) and str(part.tool_call_id) not in returned:
                return idx
            if isinstance(part, ToolCallPart) and part.tool_name == "request_user_input" and str(part.tool_call_id) not in returned:
                return idx
    return limit


def _is_safe_split(messages: Sequence[ModelMessage], cutoff: int) -> bool:
    """确保 cutoff 之前的每个 ToolCallPart 在 cutoff 之前均已有对应的 ToolReturnPart，且不会以孤立 ToolReturnPart 开头。"""
    if cutoff <= 0 or cutoff >= len(messages):
        return False
    prefix_calls: set[str] = set()
    prefix_returns: set[str] = set()
    for msg in messages[:cutoff]:
        for part in getattr(msg, "parts", ()) or ():
            if isinstance(part, ToolCallPart):
                prefix_calls.add(str(part.tool_call_id))
            elif isinstance(part, ToolReturnPart):
                prefix_returns.add(str(part.tool_call_id))
    if not prefix_calls.issubset(prefix_returns):
        return False
    next_msg = messages[cutoff]
    if isinstance(next_msg, ModelRequest) and any(
        isinstance(part, ToolReturnPart) for part in next_msg.parts
    ):
        return False
    return True


def _message_chars(messages: Sequence[ModelMessage]) -> int:
    total = 0
    for message in messages:
        for part in getattr(message, "parts", ()) or ():
            if isinstance(part, ToolCallPart):
                raw = part.args
            else:
                raw = getattr(part, "content", None)
            if isinstance(raw, str):
                total += len(raw)
            elif raw is not None:
                try:
                    total += len(json.dumps(raw, ensure_ascii=False, default=str))
                except Exception:
                    total += len(str(raw))
    return total


def _stage_receipts_summary(messages: Sequence[ModelMessage]) -> tuple[list[str], str]:
    """从实际工具回执中提取各已完成阶段的确定性摘要（不依赖模型自述）。"""
    stages_seen: list[str] = []
    stage_stats: dict[str, dict[str, Any]] = {}
    latest_updated: dict[str, str] = {}
    target_drafts: set[str] = set()

    for message in messages:
        for part in iter_message_parts(message):
            if not isinstance(part, ToolReturnPart):
                continue
            tool_name = str(part.tool_name or "")
            stage = _TOOL_STAGE.get(tool_name)
            if stage is None:
                continue
            if stage not in stages_seen:
                stages_seen.append(stage)
            bucket = stage_stats.setdefault(
                stage,
                {"ok": set(), "failed": {}, "forbidden": set(), "tools": set()},
            )
            bucket["tools"].add(tool_name)
            content = part.content
            if not isinstance(content, Mapping):
                continue
            if isinstance(content.get("draft_id"), str) and content["draft_id"]:
                did = content["draft_id"]
                target_drafts.add(did)
                if content.get("ok") is False or content.get("error"):
                    err = content.get("error")
                    code = err.get("code") if isinstance(err, Mapping) else str(err or "ERROR")
                    bucket["failed"][did] = str(code)[:60]
                else:
                    bucket["ok"].add(did)
                if isinstance(content.get("updated_at"), str) and content["updated_at"]:
                    latest_updated[did] = content["updated_at"]
            if isinstance(content.get("product_id"), str) and content["product_id"]:
                pid = content["product_id"]
                if isinstance(content.get("updated_at"), str) and content["updated_at"]:
                    latest_updated[f"product:{pid}"] = content["updated_at"]
                if content.get("ok") is False or content.get("error"):
                    err = content.get("error")
                    code = err.get("code") if isinstance(err, Mapping) else str(err or "ERROR")
                    bucket["failed"][f"product:{pid}"] = str(code)[:60]
                else:
                    bucket["ok"].add(f"product:{pid}")
            items = content.get("items")
            if isinstance(items, list):
                for item in items:
                    if not isinstance(item, Mapping):
                        continue
                    did = str(item.get("draft_id") or "")
                    if not did:
                        continue
                    target_drafts.add(did)
                    status = str(item.get("status") or "").lower()
                    if status == "forbidden":
                        bucket["forbidden"].add(did)
                    elif item.get("ok") is False or item.get("error") or item.get("error_code"):
                        code = item.get("error_code") or (
                            item["error"].get("code") if isinstance(item.get("error"), Mapping) else item.get("error")
                        )
                        bucket["failed"][did] = str(code or "ERROR")[:60]
                    else:
                        bucket["ok"].add(did)
                    upd = item.get("updated_at") or (
                        item.get("result", {}).get("updated_at")
                        if isinstance(item.get("result"), Mapping)
                        else ""
                    )
                    if isinstance(upd, str) and upd:
                        latest_updated[did] = upd

    lines = ["[阶段边界收口回执 — 前序已完成阶段的脚本、思考与中间回执已省略以节省上下文]"]
    if target_drafts:
        sorted_ids = sorted(target_drafts)
        preview = ", ".join(sorted_ids[:40])
        suffix = f" 等共 {len(sorted_ids)} 份" if len(sorted_ids) > 40 else ""
        lines.append(f"- 涉及草稿：{preview}{suffix}")
    for stage in STAGE_ORDER:
        if stage not in stage_stats:
            continue
        stat = stage_stats[stage]
        label = STAGE_LABELS[stage]
        parts = [f"成功 {len(stat['ok'])} 项"]
        if stat["forbidden"]:
            parts.append(f"禁售排除 {len(stat['forbidden'])} 项（{', '.join(sorted(stat['forbidden'])[:10])}）")
        if stat["failed"]:
            failed_sample = "; ".join(f"{k}:{v}" for k, v in list(stat["failed"].items())[:8])
            parts.append(f"失败 {len(stat['failed'])} 项（{failed_sample}）")
        lines.append(f"- {label}：{'；'.join(parts)}")
    if latest_updated:
        recent_versions = "; ".join(f"{k}={v}" for k, v in list(latest_updated.items())[:25])
        lines.append(f"- 已知最新版本号（局部参考，写入前如不确定请重读）：{recent_versions}")
    lines.append(
        "- 如需查看已完成阶段的详细字段、属性或最新进度，请调用 `draft_attributes_read_batch` / `drafts_query` 重新读取；"
        "不要重放已成功的写操作。"
    )
    return stages_seen, "\n".join(lines)


def _find_stage_closure_cutoff(messages: Sequence[ModelMessage], protected_start: int) -> tuple[int, list[str]]:
    """查找可安全收口的已完成前序阶段切分点。"""
    if protected_start <= 2:
        return 0, []
    stage_last_index: dict[str, int] = {}
    stage_rank = {name: idx for idx, name in enumerate(STAGE_ORDER)}
    highest_rank = -1
    for idx, message in enumerate(messages):
        for part in iter_message_parts(message):
            if not isinstance(part, ToolReturnPart):
                continue
            stage = _TOOL_STAGE.get(str(part.tool_name or ""))
            if stage is None:
                continue
            stage_last_index[stage] = idx
            if stage_rank[stage] > highest_rank:
                highest_rank = stage_rank[stage]
    if highest_rank <= 0:
        return 0, []
    # 只收口严格早于当前最高阶段的已完成阶段，避免打断正在推进的当前阶段。
    candidate_cutoff = 0
    closed_stages: list[str] = []
    for stage in STAGE_ORDER[:highest_rank]:
        end_idx = stage_last_index.get(stage)
        if end_idx is not None and end_idx + 1 <= protected_start:
            candidate_cutoff = max(candidate_cutoff, end_idx + 1)
            closed_stages.append(stage)
    if candidate_cutoff <= 0:
        return 0, []
    # 向下回退到最近的安全消息边界（不割裂 tool-call / tool-return 对）。
    cutoff = min(candidate_cutoff, protected_start)
    while cutoff > 0 and not _is_safe_split(messages, cutoff):
        cutoff -= 1
    if cutoff <= 0:
        return 0, []
    return cutoff, closed_stages


def _extract_preserved_prefix_messages(prefix: Sequence[ModelMessage], summary_text: str) -> list[ModelMessage]:
    """保留前序中的所有系统公告与用户原话，用一条确定性阶段回执替代中间执行过程。"""
    system_parts: list[SystemPromptPart] = []
    kept_user_messages: list[ModelMessage] = []
    for message in prefix:
        if not isinstance(message, ModelRequest):
            continue
        user_parts = []
        for part in message.parts:
            if isinstance(part, SystemPromptPart):
                if not str(part.content or "").startswith("[阶段边界收口回执"):
                    system_parts.append(part)
            elif isinstance(part, UserPromptPart):
                user_parts.append(part)
        if user_parts:
            kept_user_messages.append(ModelRequest(parts=user_parts, metadata=message.metadata))
    summary_request = ModelRequest(parts=[*system_parts, SystemPromptPart(content=summary_text)])
    return [summary_request, *kept_user_messages]


def compact_completed_stages(
    messages: list[ModelMessage],
    *,
    conversation_id: str = "",
    support: Any = None,
    min_chars: int = STAGE_CLOSURE_MIN_CHARS,
) -> tuple[list[ModelMessage], bool]:
    """Tier 0：在已完成阶段边界收口前序上下文（按切分点缓存，单阶段仅断一次前缀缓存）。"""
    protected_start = _protected_suffix_start(messages)
    cutoff, closed_stages = _find_stage_closure_cutoff(messages, protected_start)
    if cutoff <= 0 or not closed_stages:
        return messages, False
    prefix = messages[:cutoff]
    if _message_chars(prefix) < min_chars:
        return messages, False

    cache = getattr(support, "_stage_closure_cache", None) if support is not None else None
    if isinstance(cache, dict) and cache.get("cutoff") == cutoff and isinstance(cache.get("prefix"), list):
        return [*cache["prefix"], *messages[cutoff:]], True

    stages_seen, summary_text = _stage_receipts_summary(prefix)
    compacted_prefix = _extract_preserved_prefix_messages(prefix, summary_text)
    compacted = [*compacted_prefix, *messages[cutoff:]]
    before_tokens = estimate_token_count(messages)
    after_tokens = estimate_token_count(compacted)
    if after_tokens >= before_tokens:
        return messages, False

    if support is not None:
        support._stage_closure_cache = {"cutoff": cutoff, "prefix": compacted_prefix}
    stage_label = " / ".join(STAGE_LABELS[s] for s in closed_stages if s in STAGE_LABELS) or ",".join(stages_seen)
    record_compaction_event(
        conversation_id,
        tier="阶段边界收口",
        strategy="StageBoundaryClosure",
        stage=stage_label,
        before_tokens=before_tokens,
        after_tokens=after_tokens,
        replaced_start=0,
        replaced_end=cutoff - 1,
        detail=f"收口已完成阶段（{stage_label}），保留用户原话与最新回执",
    )
    return compacted, True


async def apply_tiered_context_compaction(
    ctx: RunContext[Any],
    request_context: ModelRequestContext,
    messages: list[ModelMessage],
    *,
    window_tokens: int | None = None,
) -> list[ModelMessage]:
    """在模型请求副本上依次执行：阶段收口 → 40% ClearToolResults → 60% SummarizingCompaction → 85% 收尾提醒。"""
    if len(messages) <= MIN_TAIL_MESSAGES:
        return messages
    deps = getattr(ctx, "deps", None)
    business_scope = getattr(getattr(deps, "execution_context", None), "business_scope", None) or {}
    conversation_id = str(business_scope.get("conversation_id") or "")
    tool_runtime = getattr(deps, "tool_runtime", None)
    support = getattr(tool_runtime, "run_support", None)

    resolved_window = window_tokens
    if resolved_window is None or resolved_window <= 0:
        model_name = str(getattr(request_context.model, "model_name", "") or "")
        resolved_window, _ = resolve_model_context_window(model_name=model_name)

    # Tier 0: 阶段边界收口（主力）
    current, _ = compact_completed_stages(
        messages,
        conversation_id=conversation_id,
        support=support,
    )

    estimated = estimate_context_tokens(
        current,
        model_request_parameters=request_context.model_request_parameters,
    )

    # Tier 1: 40% 窗口兜底 — 官方 ClearToolResults（不调模型）
    if estimated > int(resolved_window * CLEAR_TOOL_RESULTS_FRACTION):
        protected = _protected_suffix_start(current)
        if protected > 2:
            prefix = current[:protected]
            suffix = current[protected:]
            cleaner = ClearToolResults(
                max_fraction=CLEAR_TOOL_RESULTS_FRACTION,
                context_window=resolved_window,
                keep_pairs=3,
                exclude_tools=frozenset({"request_user_input"}),
                placeholder="[旧工具结果已省略；如需当前字段请调用对应读取工具重新读取]",
                min_clear_tokens=1500,
            )
            before_tokens = estimate_token_count(current)
            cleared_prefix = await cleaner.compact(prefix, ctx)
            candidate = [*cleared_prefix, *suffix]
            after_tokens = estimate_token_count(candidate)
            if after_tokens < before_tokens:
                current = candidate
                estimated = max(0, estimated - (before_tokens - after_tokens))
                last_clear_sig = (protected, before_tokens - after_tokens)
                prev_sig = getattr(support, "_last_clear_compaction_sig", None) if support is not None else None
                if prev_sig != last_clear_sig:
                    if support is not None:
                        support._last_clear_compaction_sig = last_clear_sig
                    record_compaction_event(
                        conversation_id,
                        tier="40% 工具回执清理",
                        strategy="ClearToolResults",
                        before_tokens=before_tokens,
                        after_tokens=after_tokens,
                        replaced_start=0,
                        replaced_end=protected - 1,
                        detail="清理较早工具回执，保留最近 3 组调用",
                    )

    # Tier 2: 60% 窗口兜底 — 官方 SummarizingCompaction（带切分点缓存，避免每轮重压）
    if estimated > int(resolved_window * SUMMARIZING_COMPACTION_FRACTION):
        protected = _protected_suffix_start(current, min_tail=6)
        cutoff = find_safe_cutoff(current[:protected], 0) if protected > 2 else 0
        # 尽量只压到 protected 之前的安全边界
        cutoff = protected
        while cutoff > 0 and not _is_safe_split(current, cutoff):
            cutoff -= 1
        if cutoff >= 2:
            summary_cache = getattr(support, "_summary_compaction_cache", None) if support is not None else None
            if (
                isinstance(summary_cache, dict)
                and summary_cache.get("cutoff") == cutoff
                and isinstance(summary_cache.get("prefix"), list)
            ):
                compacted = [*summary_cache["prefix"], *current[cutoff:]]
                estimated = estimate_context_tokens(
                    compacted,
                    model_request_parameters=request_context.model_request_parameters,
                )
                current = compacted
            else:
                before_tokens = estimate_token_count(current)
                summarized_prefix: list[ModelMessage] | None = None
                try:
                    summarizer = SummarizingCompaction(
                        max_fraction=SUMMARIZING_COMPACTION_FRACTION,
                        context_window=resolved_window,
                        keep_messages=0,
                        keep_user_messages=True,
                        preserve_first_user_message=True,
                        summary_prompt=_ERP_SUMMARY_PROMPT,
                        receipts=False,
                    )
                    summarized_prefix = await summarizer.compact(current[:cutoff], ctx)
                except Exception as exc:
                    _logger.warning("SummarizingCompaction 降级为确定性阶段摘要：%s", exc)
                    _, fallback_text = _stage_receipts_summary(current[:cutoff])
                    summarized_prefix = _extract_preserved_prefix_messages(current[:cutoff], fallback_text)
                if summarized_prefix:
                    candidate = [*summarized_prefix, *current[cutoff:]]
                    after_tokens = estimate_token_count(candidate)
                    if after_tokens < before_tokens:
                        current = candidate
                        estimated = max(0, estimated - (before_tokens - after_tokens))
                        if support is not None:
                            support._summary_compaction_cache = {
                                "cutoff": cutoff,
                                "prefix": summarized_prefix,
                            }
                        record_compaction_event(
                            conversation_id,
                            tier="60% 对话摘要压缩",
                            strategy="SummarizingCompaction",
                            before_tokens=before_tokens,
                            after_tokens=after_tokens,
                            replaced_start=0,
                            replaced_end=cutoff - 1,
                            detail="将前序整段对话压缩为中文续跑摘要并保留用户原话",
                        )

    # Tier 3: 85% 临近满窗收尾提醒
    if estimated > int(resolved_window * WARN_NEAR_LIMIT_FRACTION) and current and isinstance(current[-1], ModelRequest):
        warn_text = (
            "[上下文窗口接近上限] 当前上下文已超过窗口的 85%。请停止发散读取，"
            "若当前关键步骤无法在 1–2 步内结束，请立即用清晰中文输出阶段汇总（已完成、跳过、失败及待确认清单），"
            "切勿输出英文分析模板或原始标签。"
        )
        last = current[-1]
        if not any(isinstance(p, UserPromptPart) and "[上下文窗口接近上限]" in str(p.content or "") for p in last.parts):
            current = [*current[:-1], replace(last, parts=[*last.parts, UserPromptPart(warn_text)])]

    return current


__all__ = [
    "CLEAR_TOOL_RESULTS_FRACTION",
    "ContextUsageEvent",
    "DEFAULT_CONTEXT_WINDOW",
    "STAGE_CLOSURE_MIN_CHARS",
    "STAGE_LABELS",
    "STAGE_ORDER",
    "SUMMARIZING_COMPACTION_FRACTION",
    "WARN_NEAR_LIMIT_FRACTION",
    "apply_tiered_context_compaction",
    "build_context_usage_capability",
    "compact_completed_stages",
    "resolve_harness_context_window",
]
