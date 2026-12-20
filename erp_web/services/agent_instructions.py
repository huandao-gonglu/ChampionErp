"""装配主对话的发布资源。用户偏好作为纯文本单独传入。"""

import re
from collections.abc import Collection

from erp_web.services import ai_prompt_templates

# 顺序是模型输入的一部分。禁止从目录遍历或用户配置推断模块。
DOMAIN_MODULES = (
    "context",
    "sku_strategy",
    "drafts",
    "attributes",
    "packaging",
    "measurements",
    "estimates",
    "online",
    "buyers",
)
_NATIVE_TOOLS = frozenset({"search_tools", "run_code", "request_user_input"})
_TOOL = re.compile(r"\{\{tool:([a-z][a-z0-9_]*)\}\}")


def _render(source: str, name: str, tools: Collection[str]) -> str:
    def tool_reference(match: re.Match[str]) -> str:
        tool = match[1]
        if tool not in tools and tool not in _NATIVE_TOOLS:
            raise ValueError(f"{name} 引用了主对话未声明的工具 {tool}")
        return tool

    text = _TOOL.sub(tool_reference, source)
    if "{" in text or "}" in text:
        raise ValueError(f"{name} 中存在未解析的模板变量或工具引用")
    return text


def _read(relative: str, tools: Collection[str]) -> str:
    assets = ai_prompt_templates.SYSTEM_PROMPT_DIR.parent
    path = assets / relative
    if not path.resolve().is_relative_to(assets):
        raise ValueError(f"系统规则路径超出发布目录 {relative}")
    try:
        source = path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError) as exc:
        raise ValueError(f"无法读取系统规则 {relative}，请检查应用安装文件。") from exc
    if not source:
        raise ValueError(f"系统规则 {relative} 不能为空")
    return _render(source, relative, tools)


def load_instruction_sections(
    *, user: str, tool_names: Collection[str]
) -> dict[str, str]:
    """按固定顺序装配。校验发布版完整工具集合，不受单轮工具发现和预算影响。"""
    pair = ai_prompt_templates.load_ai_use_case_prompt_pair("global.chat")
    if pair["user"] != "{$input_text}":
        raise ValueError("global_chat.json 的用户模板必须为 {$input_text}")
    names = ("execution", *DOMAIN_MODULES, "response")
    if len(set(names)) != len(names) or not all(
        re.fullmatch("[a-z][a-z_]*", key) for key in names
    ):
        raise ValueError("主对话提示词模块名称重复或无效")
    modules = {key: _read(f"prompts/global_chat/{key}.md", tool_names) for key in names}
    system = [
        "ERP 系统级规则（systemAgents.md，随版本发布）：",
        _read("systemAgents.md", tool_names),
        *(modules[key] for key in DOMAIN_MODULES),
    ]
    return {
        "business": _render(pair["system"], "global_chat.json", tool_names),
        "execution": modules["execution"],
        "system": "\n\n".join(system),
        "user": user,
        "response": modules["response"],
    }


__all__ = ["DOMAIN_MODULES", "load_instruction_sections"]
