"""长批量任务上下文收口与官方 Harness 分层压缩（仅作用于模型请求投影，不改写原生历史）。

分层顺序（所有前序改写均受最小净回收缓存 ROI 守卫约束，避免为省少量 token 击穿大前缀 KV 缓存）：
0. 55% 阶段边界收口（主力）：类目 → 文案 → 属性/变体 → 包装 → 核价 → 预检，
   当后续阶段已启动且前序已完成阶段超过最小回收阈值时，将前序阶段整段替换为确定性阶段回执，
   保留所有用户原话、系统工具发现公告及最近活动尾部。
1. 65% 窗口兜底：复用官方 ``pydantic_ai_harness.compaction.ClearToolResults``（带 ``min_clear_tokens``）清理旧工具回执。
2. 78% 窗口兜底：复用官方 ``pydantic_ai_harness.compaction.SummarizingCompaction`` 摘要更早对话，
   并按切分点缓存结果以避免每轮重复摘要或反复击穿前缀缓存。
3. 90% 窗口收尾提醒：临近窗口上限时附加中文阶段汇总提醒，防止模型在满窗时退化（并放宽回收下限避免爆窗）。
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
# 只读准备/核对工具不推进阶段，且在其服务的阶段尚未结束前禁止被前序阶段收口误删。
_STAGE_PREP_READ_TOOLS: dict[str, str] = {
    "category_attributes_query": "attributes",
    "category_attributes_query_batch": "attributes",
    "category_attribute_values_query": "attributes",
    "draft_sku_variants_check": "attributes",
    "draft_sku_variants_check_batch": "attributes",
}
_SKU_READ_TOOLS = frozenset({"draft_attributes_read", "draft_attributes_read_batch"})

STAGE_CLOSURE_MIN_CHARS = 12_000
STAGE_CLOSURE_TRIGGER_FRACTION = 0.55
CLEAR_TOOL_RESULTS_FRACTION = 0.65
SUMMARIZING_COMPACTION_FRACTION = 0.78
WARN_NEAR_LIMIT_FRACTION = 0.90
MIN_RECLAIM_WINDOW_FRACTION = 0.06
MIN_RECLAIM_TOKENS_FLOOR = 1_500
MIN_TAIL_MESSAGES = 4
_MAX_LISTED_RECEIPT_ITEMS = 100
_CLEARED_TOOL_PLACEHOLDER = "[旧工具结果已省略；如需当前字段请调用对应读取工具重新读取]"


def _min_reclaim_tokens(window_tokens: int, *, emergency: bool = False) -> int:
    """缓存 ROI 守卫：常规水位要求净回收至少窗口的 6%（下限 1500），临近满窗放宽至下限防爆窗。"""
    if emergency or window_tokens <= 0:
        return MIN_RECLAIM_TOKENS_FLOOR
    return max(MIN_RECLAIM_TOKENS_FLOOR, int(window_tokens * MIN_RECLAIM_WINDOW_FRACTION))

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


def _parse_tool_args(raw: Any) -> Mapping[str, Any]:
    if isinstance(raw, Mapping):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
        except Exception:
            return {}
        if isinstance(parsed, Mapping):
            return parsed
    return {}


def _tool_call_args_map(messages: Sequence[ModelMessage]) -> dict[str, Mapping[str, Any]]:
    args_by_call_id: dict[str, Mapping[str, Any]] = {}
    for message in messages:
        for part in iter_message_parts(message):
            if isinstance(part, ToolCallPart) and part.tool_call_id:
                args_by_call_id[str(part.tool_call_id)] = _parse_tool_args(part.args)
    return args_by_call_id


def _effective_context_tokens(
    messages: Sequence[ModelMessage],
    *,
    model_request_parameters: Any = None,
) -> int:
    """结合字符估算与最近一轮 Provider 实测 input_tokens，避免低估中文/JSON 上下文水位。"""
    estimated = estimate_context_tokens(
        list(messages),
        model_request_parameters=model_request_parameters,
    )
    observed = 0
    for idx in range(len(messages) - 1, -1, -1):
        msg = messages[idx]
        if not isinstance(msg, ModelResponse):
            continue
        usage = getattr(msg, "usage", None)
        input_tokens = int(getattr(usage, "input_tokens", 0) or 0)
        if input_tokens > 0:
            observed = input_tokens + estimate_token_count(list(messages[idx:]))
            break
    return max(estimated, observed)


def _short_product_name(name: Any) -> str:
    text = str(name or "").strip()
    if not text:
        return ""
    return text[:20] + ("…" if len(text) > 20 else "")


def _format_draft_ref(did: str, draft_names: Mapping[str, str]) -> str:
    name = draft_names.get(did, "")
    return f"{did}({name})" if name else did


def _extract_initial_target_drafts(messages: Sequence[ModelMessage]) -> list[str]:
    ordered: list[str] = []
    seen: set[str] = set()
    for message in messages:
        if not isinstance(message, ModelRequest):
            continue
        metadata = getattr(message, "metadata", None)
        if not isinstance(metadata, Mapping):
            continue
        page_ctx = metadata.get("page_context")
        candidates: list[Any] = []
        if isinstance(page_ctx, Mapping):
            if page_ctx.get("draft_id"):
                candidates.append(page_ctx.get("draft_id"))
            selected = page_ctx.get("selected_draft_ids")
            if isinstance(selected, (list, tuple)):
                candidates.extend(selected)
        explicit_targets = metadata.get("target_draft_ids")
        if isinstance(explicit_targets, (list, tuple)):
            candidates.extend(explicit_targets)
        for raw in candidates:
            did = str(raw or "").strip()
            if did and did not in seen:
                seen.add(did)
                ordered.append(did)
    return ordered


def _stage_receipts_summary(messages: Sequence[ModelMessage]) -> tuple[list[str], str]:
    """从实际工具回执中提取各已完成阶段的确定性、无损清单摘要（不依赖模型自述）。"""
    stages_seen: list[str] = []
    stage_stats: dict[str, dict[str, Any]] = {}
    latest_updated: dict[str, str] = {}
    initial_drafts = _extract_initial_target_drafts(messages)
    target_drafts: list[str] = list(initial_drafts)
    target_seen: set[str] = set(initial_drafts)
    draft_names: dict[str, str] = {}
    read_errors: dict[str, str] = {}

    def _remember_draft(did: str) -> None:
        if did and did not in target_seen:
            target_seen.add(did)
            target_drafts.append(did)

    def _record_product_name(did: str, payload: Mapping[str, Any]) -> None:
        if not did or did in draft_names:
            return
        product = payload.get("product")
        if isinstance(product, Mapping):
            short = _short_product_name(product.get("name"))
            if short:
                draft_names[did] = short
                return
        short = _short_product_name(payload.get("title") or payload.get("name"))
        if short:
            draft_names[did] = short

    for message in messages:
        for part in iter_message_parts(message):
            if not isinstance(part, ToolReturnPart):
                continue
            tool_name = str(part.tool_name or "")
            content = part.content
            if not isinstance(content, Mapping):
                continue

            # 记录草稿读取中的商品名与读取异常（如拼错 draft_id 导致 DRAFT_NOT_FOUND），防止收口后遗忘。
            if tool_name in _SKU_READ_TOOLS:
                single_did = str(content.get("draft_id") or "")
                if single_did:
                    _remember_draft(single_did)
                    _record_product_name(single_did, content)
                    if content.get("ok") is False or content.get("error") or content.get("error_code"):
                        code = content.get("error_code") or (
                            content["error"].get("code") if isinstance(content.get("error"), Mapping) else content.get("error")
                        )
                        read_errors[single_did] = str(code or "READ_ERROR")[:60]
                    else:
                        read_errors.pop(single_did, None)
                items = content.get("items")
                if isinstance(items, list):
                    for item in items:
                        if not isinstance(item, Mapping):
                            continue
                        did = str(item.get("draft_id") or "")
                        if not did:
                            continue
                        _remember_draft(did)
                        res = item.get("result")
                        if isinstance(res, Mapping):
                            _record_product_name(did, res)
                        if item.get("ok") is False or item.get("error") or item.get("error_code"):
                            code = item.get("error_code") or (
                                item["error"].get("code") if isinstance(item.get("error"), Mapping) else item.get("error")
                            )
                            read_errors[did] = str(code or "READ_ERROR")[:60]
                        else:
                            read_errors.pop(did, None)
                continue

            stage = _TOOL_STAGE.get(tool_name)
            if stage is None:
                continue
            if stage not in stages_seen:
                stages_seen.append(stage)
            bucket = stage_stats.setdefault(
                stage,
                {"ok": set(), "failed": {}, "forbidden": set(), "unresolved": {}, "tools": set()},
            )
            bucket["tools"].add(tool_name)
            if isinstance(content.get("draft_id"), str) and content["draft_id"]:
                did = content["draft_id"]
                _remember_draft(did)
                _record_product_name(did, content)
                status = str(content.get("status") or "").lower()
                if status == "forbidden":
                    bucket["forbidden"].add(did)
                    bucket["failed"].pop(did, None)
                elif status == "unresolved":
                    code = content.get("error_code") or "UNRESOLVED"
                    bucket["unresolved"][did] = str(code)[:60]
                elif content.get("ok") is False or content.get("error"):
                    err = content.get("error")
                    code = err.get("code") if isinstance(err, Mapping) else str(err or "ERROR")
                    bucket["failed"][did] = str(code)[:60]
                else:
                    bucket["ok"].add(did)
                    bucket["failed"].pop(did, None)
                    bucket["unresolved"].pop(did, None)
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
                    bucket["failed"].pop(f"product:{pid}", None)
            items = content.get("items")
            if isinstance(items, list):
                for item in items:
                    if not isinstance(item, Mapping):
                        continue
                    did = str(item.get("draft_id") or "")
                    if not did:
                        continue
                    _remember_draft(did)
                    _record_product_name(did, item)
                    status = str(item.get("status") or "").lower()
                    if status == "forbidden":
                        bucket["forbidden"].add(did)
                        bucket["failed"].pop(did, None)
                    elif status == "unresolved" or item.get("needs_confirmation"):
                        code = item.get("error_code") or "UNRESOLVED"
                        bucket["unresolved"][did] = str(code)[:60]
                    elif item.get("ok") is False or item.get("error") or item.get("error_code"):
                        code = item.get("error_code") or (
                            item["error"].get("code") if isinstance(item.get("error"), Mapping) else item.get("error")
                        )
                        bucket["failed"][did] = str(code or "ERROR")[:60]
                    else:
                        bucket["ok"].add(did)
                        bucket["failed"].pop(did, None)
                        bucket["unresolved"].pop(did, None)
                    upd = item.get("updated_at") or (
                        item.get("result", {}).get("updated_at")
                        if isinstance(item.get("result"), Mapping)
                        else ""
                    )
                    if isinstance(upd, str) and upd:
                        latest_updated[did] = upd

    lines = ["[阶段边界收口回执 — 前序已完成阶段的脚本、思考与中间回执已省略以节省上下文]"]
    if target_drafts:
        shown = target_drafts[:_MAX_LISTED_RECEIPT_ITEMS]
        preview = ", ".join(shown)
        suffix = f" 等共 {len(target_drafts)} 份" if len(target_drafts) > _MAX_LISTED_RECEIPT_ITEMS else ""
        lines.append(f"- 初始/涉及草稿（共 {len(target_drafts)} 份）：{preview}{suffix}")
    if read_errors:
        err_items = [
            f"{_format_draft_ref(k, draft_names)}:{v}"
            for k, v in list(read_errors.items())[:_MAX_LISTED_RECEIPT_ITEMS]
        ]
        lines.append(f"- 草稿读取异常（{len(read_errors)} 项）：{'；'.join(err_items)}")
    for stage in STAGE_ORDER:
        if stage not in stage_stats:
            continue
        stat = stage_stats[stage]
        label = STAGE_LABELS[stage]
        ok_sorted = sorted(stat["ok"])
        ok_detail = (
            f"（{', '.join(ok_sorted[:_MAX_LISTED_RECEIPT_ITEMS])}）"
            if ok_sorted and (stat["failed"] or stat["forbidden"] or stat["unresolved"])
            else ""
        )
        parts = [f"成功 {len(ok_sorted)} 项{ok_detail}"]
        if stat["forbidden"]:
            forb_refs = [_format_draft_ref(d, draft_names) for d in sorted(stat["forbidden"])[:_MAX_LISTED_RECEIPT_ITEMS]]
            parts.append(f"禁售排除 {len(stat['forbidden'])} 项（{'、'.join(forb_refs)}）")
        if stat["unresolved"]:
            unres_refs = [
                f"{_format_draft_ref(k, draft_names)}:{v}"
                for k, v in list(stat["unresolved"].items())[:_MAX_LISTED_RECEIPT_ITEMS]
            ]
            parts.append(f"待人工确认 {len(stat['unresolved'])} 项（{'；'.join(unres_refs)}）")
        if stat["failed"]:
            # 按错误码分组并保留全部草稿 ID（上限 100），紧凑且不丢失未完成清单。
            by_code: dict[str, list[str]] = {}
            for did, code in list(stat["failed"].items())[:_MAX_LISTED_RECEIPT_ITEMS]:
                by_code.setdefault(code, []).append(_format_draft_ref(did, draft_names))
            grouped = "；".join(
                f"{code}×{len(refs)}: {'、'.join(refs)}"
                for code, refs in by_code.items()
            )
            parts.append(f"失败 {len(stat['failed'])} 项（{grouped}）")
        lines.append(f"- {label}：{'；'.join(parts)}")
    if latest_updated:
        recent_versions = "; ".join(f"{k}={v}" for k, v in list(latest_updated.items())[:40])
        lines.append(f"- 已知最新版本号（局部参考，写入前如不确定请重读）：{recent_versions}")
    lines.append(
        "- 最终向用户汇总时，必须完整交代全部初始目标草稿的处理结果（含已完成、禁售排除、待确认、失败及读取异常草稿），"
        "不得只汇报成功子集。"
    )
    lines.append(
        "- 如需查看已完成阶段的详细字段、属性或最新进度，请调用 `draft_attributes_read_batch` / `drafts_query` 重新读取；"
        "不要重放已成功的写操作。"
    )
    return stages_seen, "\n".join(lines)


def _prep_read_needed_stage(
    tool_name: str,
    call_id: str,
    args_by_call_id: Mapping[str, Mapping[str, Any]],
) -> str | None:
    """返回只读准备工具在哪个阶段结束前仍被需要，防止在活跃阶段中途被前序收口误删。"""
    if tool_name in _STAGE_PREP_READ_TOOLS:
        return _STAGE_PREP_READ_TOOLS[tool_name]
    if tool_name in _SKU_READ_TOOLS:
        args = args_by_call_id.get(call_id, {})
        if str(args.get("scope") or "").strip().lower() == "sku":
            return "package"
    return None


def _find_stage_closure_cutoff(messages: Sequence[ModelMessage], protected_start: int) -> tuple[int, list[str]]:
    """查找可安全收口的已完成前序阶段切分点（保护当前活跃阶段依赖的只读查询）。"""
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

    # 查找当前最高阶段仍依赖的只读查询（例如属性阶段的类目属性定义与 SKU 事实），禁止切分点越过它们。
    args_by_call_id = _tool_call_args_map(messages)
    active_dep_start = protected_start
    for idx, message in enumerate(messages):
        if idx >= active_dep_start:
            break
        for part in iter_message_parts(message):
            if not isinstance(part, (ToolCallPart, ToolReturnPart)):
                continue
            needed_stage = _prep_read_needed_stage(
                str(part.tool_name or ""),
                str(getattr(part, "tool_call_id", "") or ""),
                args_by_call_id,
            )
            if needed_stage is not None and stage_rank[needed_stage] >= highest_rank:
                active_dep_start = idx
                break

    # 只收口严格早于当前最高阶段、且不越过活跃只读依赖的已完成阶段。
    max_allowed = min(protected_start, active_dep_start)
    candidate_cutoff = 0
    for stage in STAGE_ORDER[:highest_rank]:
        end_idx = stage_last_index.get(stage)
        if end_idx is not None and end_idx + 1 <= max_allowed:
            candidate_cutoff = max(candidate_cutoff, end_idx + 1)
    if candidate_cutoff <= 0:
        return 0, []
    # 向下回退到最近的安全消息边界（不割裂 tool-call / tool-return 对）。
    cutoff = min(candidate_cutoff, max_allowed)
    while cutoff > 0 and not _is_safe_split(messages, cutoff):
        cutoff -= 1
    if cutoff <= 0:
        return 0, []
    closed_stages = [
        stage
        for stage in STAGE_ORDER[:highest_rank]
        if (end_idx := stage_last_index.get(stage)) is not None and end_idx < cutoff
    ]
    if not closed_stages:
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
    min_total_tokens: int = 0,
    min_reclaim_tokens: int = 0,
    model_request_parameters: Any = None,
) -> tuple[list[ModelMessage], bool]:
    """Tier 0：在高水位时于已完成阶段边界收口前序上下文（按切分点单调缓存，带净回收守卫保住前缀缓存）。"""
    protected_start = _protected_suffix_start(messages)
    cutoff, closed_stages = _find_stage_closure_cutoff(messages, protected_start)

    cache = getattr(support, "_stage_closure_cache", None) if support is not None else None
    has_valid_cache = (
        isinstance(cache, dict)
        and isinstance(cache.get("cutoff"), int)
        and 0 < cache["cutoff"] <= protected_start
        and isinstance(cache.get("prefix"), list)
    )

    if cutoff <= 0 or not closed_stages:
        if has_valid_cache:
            return [*cache["prefix"], *messages[cache["cutoff"]:]], True
        return messages, False

    cached_view: list[ModelMessage] | None = None
    if has_valid_cache:
        cached_cutoff = int(cache["cutoff"])
        cached_view = [*cache["prefix"], *messages[cached_cutoff:]]
        if cutoff <= cached_cutoff:
            return cached_view, True
        # 已有收口前缀时，仅当当前投影水位再次达到门槛才推进到更晚切分点，避免反复击穿前缀缓存。
        if min_total_tokens > 0:
            current_tokens = _effective_context_tokens(
                cached_view,
                model_request_parameters=model_request_parameters,
            )
            if current_tokens < min_total_tokens:
                return cached_view, True
    elif min_total_tokens > 0:
        total_tokens = _effective_context_tokens(
            messages,
            model_request_parameters=model_request_parameters,
        )
        if total_tokens < min_total_tokens:
            return messages, False

    prefix = messages[:cutoff]
    if _message_chars(prefix) < min_chars:
        if cached_view is not None:
            return cached_view, True
        return messages, False

    stages_seen, summary_text = _stage_receipts_summary(prefix)
    compacted_prefix = _extract_preserved_prefix_messages(prefix, summary_text)
    compacted = [*compacted_prefix, *messages[cutoff:]]
    # 若已有缓存收口前缀，净回收必须相对当前活跃前缀计算，防止为省几百 token 推进切分点击穿已有缓存。
    baseline = cached_view if cached_view is not None else messages
    before_tokens = estimate_token_count(baseline)
    after_tokens = estimate_token_count(compacted)
    required_reclaim = max(1, int(min_reclaim_tokens))
    if before_tokens - after_tokens < required_reclaim:
        if cached_view is not None:
            return cached_view, True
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
        detail=f"收口已完成阶段（{stage_label}），保留用户原话与完整回执",
    )
    return compacted, True


def _apply_cleared_tool_call_ids(
    messages: list[ModelMessage],
    cleared_ids: set[str],
) -> list[ModelMessage]:
    """单调回放已清理的 tool_call_id，确保投影式清理永不回弹、避免奇数/偶数轮锯齿乒乓。"""
    if not cleared_ids:
        return messages
    projected: list[ModelMessage] = []
    for message in messages:
        if not isinstance(message, ModelRequest):
            projected.append(message)
            continue
        changed = False
        new_parts = []
        for part in message.parts:
            if (
                isinstance(part, ToolReturnPart)
                and str(part.tool_call_id) in cleared_ids
                and part.content != _CLEARED_TOOL_PLACEHOLDER
            ):
                new_parts.append(replace(part, content=_CLEARED_TOOL_PLACEHOLDER))
                changed = True
            else:
                new_parts.append(part)
        projected.append(replace(message, parts=new_parts) if changed else message)
    return projected


def _collect_cleared_tool_call_ids(messages: Sequence[ModelMessage]) -> set[str]:
    cleared: set[str] = set()
    for message in messages:
        if not isinstance(message, ModelRequest):
            continue
        for part in message.parts:
            if isinstance(part, ToolReturnPart) and part.content == _CLEARED_TOOL_PLACEHOLDER:
                cleared.add(str(part.tool_call_id))
    return cleared


def _active_prep_read_tool_names(messages: Sequence[ModelMessage]) -> set[str]:
    """返回当前活跃阶段仍依赖的只读准备工具名，供 Tier 1 在 60% 以下水位保护免被提前清空。"""
    stage_rank = {name: idx for idx, name in enumerate(STAGE_ORDER)}
    highest_rank = -1
    for message in messages:
        for part in iter_message_parts(message):
            if not isinstance(part, ToolReturnPart):
                continue
            stage = _TOOL_STAGE.get(str(part.tool_name or ""))
            if stage is not None and stage_rank[stage] > highest_rank:
                highest_rank = stage_rank[stage]
    args_by_call_id = _tool_call_args_map(messages)
    protected_names: set[str] = set()
    for message in messages:
        for part in iter_message_parts(message):
            if not isinstance(part, ToolReturnPart):
                continue
            tool_name = str(part.tool_name or "")
            needed_stage = _prep_read_needed_stage(
                tool_name,
                str(part.tool_call_id or ""),
                args_by_call_id,
            )
            if needed_stage is not None and stage_rank[needed_stage] >= highest_rank:
                protected_names.add(tool_name)
    return protected_names


async def apply_tiered_context_compaction(
    ctx: RunContext[Any],
    request_context: ModelRequestContext,
    messages: list[ModelMessage],
    *,
    window_tokens: int | None = None,
) -> list[ModelMessage]:
    """在模型请求副本上依次执行：55% 阶段收口 → 65% ClearToolResults → 78% SummarizingCompaction → 90% 收尾提醒。"""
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

    warn_threshold = int(resolved_window * WARN_NEAR_LIMIT_FRACTION)
    initial_tokens = _effective_context_tokens(
        messages,
        model_request_parameters=request_context.model_request_parameters,
    )
    tier0_min_reclaim = _min_reclaim_tokens(resolved_window, emergency=initial_tokens >= warn_threshold)

    # Tier 0: 阶段边界收口（主力，仅当上下文水位达到 55% 门槛且净回收达标后触发，避免击穿前缀缓存）
    current, _ = compact_completed_stages(
        messages,
        conversation_id=conversation_id,
        support=support,
        min_total_tokens=int(resolved_window * STAGE_CLOSURE_TRIGGER_FRACTION),
        min_reclaim_tokens=tier0_min_reclaim,
        model_request_parameters=request_context.model_request_parameters,
    )

    # Tier 1 单调回放：若之前轮次已清理过旧工具回执，先无条件维持其已清理态，防止锚点回落引发锯齿乒乓。
    existing_cleared_ids: set[str] = (
        set(getattr(support, "_cleared_tool_call_ids", ()) or ())
        if support is not None
        else set()
    )
    if existing_cleared_ids:
        current = _apply_cleared_tool_call_ids(current, existing_cleared_ids)

    estimated = max(
        estimate_context_tokens(
            current,
            model_request_parameters=request_context.model_request_parameters,
        ),
        estimate_token_count(current),
    )

    # Tier 1: 65% 窗口兜底 — 官方 ClearToolResults（不调模型；78% 以下保护活跃阶段只读依赖，单调记录已清理 ID + 净回收 ROI 守卫）
    clear_threshold = int(resolved_window * CLEAR_TOOL_RESULTS_FRACTION)
    summary_threshold = int(resolved_window * SUMMARIZING_COMPACTION_FRACTION)
    if estimated > clear_threshold:
        protected = _protected_suffix_start(current)
        if protected > 2:
            prefix = current[:protected]
            suffix = current[protected:]
            exclude_tools = {"request_user_input"}
            if estimated < summary_threshold:
                exclude_tools.update(_active_prep_read_tool_names(current))
            tier1_min_reclaim = _min_reclaim_tokens(resolved_window, emergency=estimated >= warn_threshold)
            cleaner = ClearToolResults(
                max_fraction=CLEAR_TOOL_RESULTS_FRACTION,
                context_window=resolved_window,
                keep_pairs=3,
                exclude_tools=frozenset(exclude_tools),
                placeholder=_CLEARED_TOOL_PLACEHOLDER,
                min_clear_tokens=tier1_min_reclaim,
            )
            before_tokens = estimate_token_count(current)
            cleared_prefix = await cleaner.compact(prefix, ctx)
            candidate = [*cleared_prefix, *suffix]
            after_tokens = estimate_token_count(candidate)
            if before_tokens - after_tokens >= tier1_min_reclaim:
                current = candidate
                estimated = max(0, estimated - (before_tokens - after_tokens))
                newly_cleared = _collect_cleared_tool_call_ids(cleared_prefix) - existing_cleared_ids
                if newly_cleared:
                    merged_cleared = existing_cleared_ids | newly_cleared
                    if support is not None:
                        support._cleared_tool_call_ids = merged_cleared
                    record_compaction_event(
                        conversation_id,
                        tier=f"{int(CLEAR_TOOL_RESULTS_FRACTION * 100)}% 工具回执清理",
                        strategy="ClearToolResults",
                        before_tokens=before_tokens,
                        after_tokens=after_tokens,
                        replaced_start=0,
                        replaced_end=protected - 1,
                        detail=f"清理 {len(newly_cleared)} 组较早工具回执，保留最近 3 组调用",
                    )

    # Tier 2 单调回放：若之前已做过 78% 摘要压缩，按原始消息索引沿用已缓存前缀，兼容 Tier 0 长度变化且绝不回弹。
    summary_cache = getattr(support, "_summary_compaction_cache", None) if support is not None else None
    cached_raw_cutoff = 0
    if (
        isinstance(summary_cache, dict)
        and isinstance(summary_cache.get("raw_cutoff"), int)
        and 0 < summary_cache["raw_cutoff"] <= len(messages)
        and isinstance(summary_cache.get("prefix"), list)
    ):
        cached_raw_cutoff = int(summary_cache["raw_cutoff"])
        replayed_suffix = _apply_cleared_tool_call_ids(
            list(messages[cached_raw_cutoff:]),
            set(getattr(support, "_cleared_tool_call_ids", ()) or ()) if support is not None else existing_cleared_ids,
        )
        current = [*summary_cache["prefix"], *replayed_suffix]
        estimated = max(
            estimate_context_tokens(
                current,
                model_request_parameters=request_context.model_request_parameters,
            ),
            estimate_token_count(current),
        )

    # Tier 2: 78% 窗口兜底 — 官方 SummarizingCompaction（仅在水位再次超 78% 且净回收达标时推进切分点）
    if estimated > summary_threshold:
        protected = _protected_suffix_start(current, min_tail=6)
        cutoff = find_safe_cutoff(current[:protected], 0) if protected > 2 else 0
        # 尽量只压到 protected 之前的安全边界
        cutoff = protected
        while cutoff > 0 and not _is_safe_split(current, cutoff):
            cutoff -= 1
        new_raw_cutoff = len(messages) - (len(current) - cutoff)
        tier2_min_reclaim = _min_reclaim_tokens(resolved_window, emergency=estimated >= warn_threshold)
        prefix_tokens = estimate_token_count(current[:cutoff]) if cutoff >= 2 else 0
        if cutoff >= 2 and new_raw_cutoff > cached_raw_cutoff and prefix_tokens >= tier2_min_reclaim + 400:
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
                if before_tokens - after_tokens >= tier2_min_reclaim:
                    current = candidate
                    estimated = max(0, estimated - (before_tokens - after_tokens))
                    if support is not None:
                        support._summary_compaction_cache = {
                            "raw_cutoff": new_raw_cutoff,
                            "prefix": summarized_prefix,
                        }
                    record_compaction_event(
                        conversation_id,
                        tier=f"{int(SUMMARIZING_COMPACTION_FRACTION * 100)}% 对话摘要压缩",
                        strategy="SummarizingCompaction",
                        before_tokens=before_tokens,
                        after_tokens=after_tokens,
                        replaced_start=0,
                        replaced_end=new_raw_cutoff - 1,
                        detail="将前序整段对话压缩为中文续跑摘要并保留用户原话",
                    )

    # Tier 3: 90% 临近满窗收尾提醒
    if estimated > warn_threshold and current and isinstance(current[-1], ModelRequest):
        warn_pct = int(WARN_NEAR_LIMIT_FRACTION * 100)
        warn_text = (
            f"[上下文窗口接近上限] 当前上下文已超过窗口的 {warn_pct}%。请停止发散读取，"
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
    "MIN_RECLAIM_TOKENS_FLOOR",
    "MIN_RECLAIM_WINDOW_FRACTION",
    "STAGE_CLOSURE_MIN_CHARS",
    "STAGE_CLOSURE_TRIGGER_FRACTION",
    "STAGE_LABELS",
    "STAGE_ORDER",
    "SUMMARIZING_COMPACTION_FRACTION",
    "WARN_NEAR_LIMIT_FRACTION",
    "apply_tiered_context_compaction",
    "build_context_usage_capability",
    "compact_completed_stages",
    "resolve_harness_context_window",
]
