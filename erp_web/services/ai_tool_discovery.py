"""原生 Tool Search 的检索参数与目录匹配策略，不执行工具、不管理发现状态。"""

import json
import re
from collections.abc import Sequence
from typing import Any

from pydantic_ai import RunContext
from pydantic_ai.messages import ToolCallPart
from pydantic_ai.tools import ToolDefinition


def close_search_arguments(
    ctx: RunContext[Any], *, call: ToolCallPart, tool_def: ToolDefinition, args: str | dict[str, Any],
) -> str | dict[str, Any]:
    """仅补齐工具目录检索缺失的末尾右花括号。保留原生参数校验和原始调用历史。"""
    if tool_def.name != "search_tools" or not isinstance(args, str) or not args.rstrip().endswith("]"):
        return args
    candidate = args + "}"
    try:
        payload = json.loads(candidate)
    except (ValueError, RecursionError):
        return args
    if isinstance(payload, dict) and payload.keys() == {"queries"} and isinstance(payload["queries"], list):
        return candidate
    return args


def _ascii_tokens(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", text.lower()))


def _cjk_bigrams(term: str) -> set[str]:
    if len(term) <= 2:
        return set()
    return {term[index : index + 2] for index in range(len(term) - 1)}


def match_tool_queries(
    ctx: RunContext[Any], queries: Sequence[str], tools: Sequence[ToolDefinition],
) -> list[str]:
    """完整工具名支持下划线和空格分词；关键词支持英文名优先与中文说明，未发现工具优先。

    原生 keywords 仅提取 ASCII 单词，而且完整工具名会召回提及该名称的
    其他工具；自定义 strategy 需自行将未发现工具排在已发现工具之前。
    只适配这些匹配缺口，权限、结果上限与恢复均交给原生 ToolSearch。
    """
    discovered = set(getattr(ctx, "discovered_tool_names", ()) or ())
    names = {tool.name for tool in tools}
    exact: list[str] = []
    best_scores: dict[str, int] = {}
    total_scores: dict[str, int] = {}
    indexed = [
        (tool.name, _ascii_tokens(tool.name), _ascii_tokens(tool.description or ""), (tool.description or "").lower())
        for tool in tools
    ]
    for query in queries:
        query = query.strip()
        if not query:
            continue
        name = query if query in names else "_".join(query.lower().split())
        if name in names:
            if name not in exact:
                exact.append(name)
            continue
        terms = set(re.findall(r"[a-z0-9]+|[\u3400-\u9fff]+", query.lower()))
        ascii_terms = {term for term in terms if term.isascii()}
        query_hits: list[tuple[str, int, int, bool]] = []
        for tool_name, name_words, desc_words, desc_text in indexed:
            base_score = 0
            strong_hit = False
            for term in terms:
                if not term.isascii():
                    if term in desc_text:
                        base_score += 4
                        strong_hit = True
                    else:
                        bigram_hits = sum(1 for bigram in _cjk_bigrams(term) if bigram in desc_text)
                        if bigram_hits:
                            base_score += min(bigram_hits * 2, 6)
                            strong_hit = True
                elif term in name_words:
                    base_score += 4
                    strong_hit = True
                elif term in desc_words:
                    base_score += 1
            if base_score:
                rank_score = base_score + (8 if (name_words and name_words <= ascii_terms) else 0)
                query_hits.append((tool_name, base_score, rank_score, strong_hit))
        if not query_hits:
            continue
        if any(strong for _, _, _, strong in query_hits):
            query_hits = [hit for hit in query_hits if hit[3]]
        max_base = max(base for _, base, _, _ in query_hits)
        # 存在强命中时剔除纯 1 分说明词及低于本查询最高基分 2/3 的弱匹配，避免通用词/凑数词污染上下文。
        min_base = (max_base * 2 + 2) // 3
        for tool_name, base_score, rank_score, _strong in query_hits:
            if base_score < min_base:
                continue
            if rank_score > best_scores.get(tool_name, 0):
                best_scores[tool_name] = rank_score
            total_scores[tool_name] = total_scores.get(tool_name, 0) + rank_score
    exact_set = set(exact)
    scored = [name for name in best_scores if name not in exact_set]
    scored.sort(key=lambda name: (-best_scores[name], -total_scores[name], name))
    ordered = exact + scored
    # 与原生 keywords 一致：未发现工具始终排在已发现工具之前，避免重复召回挤占名额。
    return [name for name in ordered if name not in discovered] + [name for name in ordered if name in discovered]
