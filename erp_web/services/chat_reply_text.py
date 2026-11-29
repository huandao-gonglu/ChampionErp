"""主对话可见正文的边界，文本中的标记永远不执行。"""
import re

_HIDDEN_BLOCK_TAGS = ("think", "thinking", "analysis", "summary")
_OPEN_TAG_RE = re.compile(r"^<(think|thinking|analysis|summary)>", re.IGNORECASE)
_INTERNAL_SUMMARY_PREFIX_RE = re.compile(r"^<(?:analysis|summary)>", re.IGNORECASE)


def _strip_leading_hidden_blocks(text: str) -> tuple[str, bool]:
    """剥离正文开头的思考/内部摘要标签块，返回 (剩余可见正文, 是否存在未闭合标签)。"""
    rest = text
    while True:
        stripped = rest.lstrip()
        match = _OPEN_TAG_RE.match(stripped)
        if not match:
            return stripped.strip(), False
        tag = match.group(1).lower()
        close_re = re.compile(rf"</{tag}>", re.IGNORECASE)
        end_match = close_re.search(stripped, match.end())
        if end_match is None:
            return "", True
        rest = stripped[end_match.end():]


def visible_reply(text: str) -> str:
    """与网页一致，隐藏开头的思考/内部摘要标签及未执行工具协议封装；不改写原生历史。"""
    reply, _ = _strip_leading_hidden_blocks(text)
    if _TOOL_CALL_PREFIX_RE.match(reply) is not None or _LEAKED_TOOL_MARKUP_RE.search(reply) is not None:
        return ""
    return reply


def has_unclosed_think(text: str) -> bool:
    """检查正文开头是否存在未闭合的 <think>/<thinking>/<analysis>/<summary> 标签。"""
    _, unclosed = _strip_leading_hidden_blocks(text)
    return unclosed


def is_internal_summary_markup(text: str) -> bool:
    """识别模型误把内部上下文分析/压缩摘要模板（<analysis>/<summary>）当作最终回复。"""
    return _INTERNAL_SUMMARY_PREFIX_RE.match(text.lstrip()) is not None


_TOOL_CALL_PREFIX_RE = re.compile(
    r"<run_code>\s*<code>"
    r"|<[｜|]{1,2}DSML[｜|]{1,2}\s*(?:function_calls|calls|invoke)\b"
    r"|<final>\s*<parameter\b"
    r"|<parameter\s+name=[\"'][^\"']+[\"']\s*>",
    re.IGNORECASE,
)
_LEAKED_TOOL_MARKUP_RE = re.compile(
    r"</?[｜|]{1,2}DSML[｜|]{1,2}\s*(?:function_calls|calls|invoke|parameter)\b"
    r"|</parameter>\s*</result>",
    re.IGNORECASE,
)


def is_tool_call_text(text: str) -> bool:
    """识别工具协议封装或残留的 DSML/<final><parameter> 标记（含未闭合 <think> 后的泄露），普通说明和围栏内的代码示例可原样显示。"""
    reply, _ = _strip_leading_hidden_blocks(text)
    return _TOOL_CALL_PREFIX_RE.match(reply) is not None or _LEAKED_TOOL_MARKUP_RE.search(text) is not None


__all__ = [
    "has_unclosed_think",
    "is_internal_summary_markup",
    "is_tool_call_text",
    "visible_reply",
]
