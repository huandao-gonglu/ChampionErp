"""用户偏好跨对话加载与系统规则隔离。"""

import asyncio
import json
import shutil

import pytest
from pydantic_ai.messages import UserPromptPart
from pydantic_ai.models.function import FunctionModel

from erp_web.services.user_agents import (
    USER_AGENTS_PATH,
    load_user_agent_instructions,
)
from erp_web.schemas.agent_instructions import MAX_USER_AGENTS_BYTES
from erp_web.ai_capability_composition import GLOBAL_CHAT_TOOL_NAMES
from erp_web.services import agent_instructions, ai_prompt_templates
from tests.test_native_agent_integration import CONVERSATION, body, service


def sections_for_test(user=""):
    return agent_instructions.load_instruction_sections(user=user, tool_names=GLOBAL_CHAT_TOOL_NAMES)


@pytest.fixture
def prompt_package(tmp_path, monkeypatch):
    assets = tmp_path / "assets"
    root = agent_instructions._ASSETS
    shutil.copytree(root / "prompts", assets / "prompts")
    shutil.copyfile(root / "systemAgents.md", assets / "systemAgents.md")
    monkeypatch.setattr(agent_instructions, "_ASSETS", assets)
    monkeypatch.setattr(ai_prompt_templates, "SYSTEM_PROMPT_DIR", assets / "prompts")
    return assets / "prompts" / "global_chat"


def test_domain_manifest_has_exactly_one_owner_for_each_resource(prompt_package, monkeypatch):
    modules = agent_instructions.DOMAIN_MODULES
    names = {"execution", *modules, "response"}
    assert names == {p.stem for p in prompt_package.glob("*.md")}
    marker = "我的参数 {input_text} 和 {{tool:unknown}}"
    result = sections_for_test(marker)
    assert result["user"] == marker
    assert "{{tool:" not in "".join(text for key, text in result.items() if key != "user")
    for keys in ((*modules, modules[0]), ("response",), ("../escape",)):
        monkeypatch.setattr(agent_instructions, "DOMAIN_MODULES", keys)
        with pytest.raises(ValueError, match="重复或无效"):
            sections_for_test()


@pytest.mark.parametrize("value", [None, " ", "{{tool:product_save}}", "{{tool:missing}}", "{$message}", "{name}", "{{tool:}}"])
def test_broken_module_prevents_run(prompt_package, value):
    path = prompt_package / "drafts.md"
    if value is None:
        path.unlink()
    else:
        path.write_text(value, encoding="utf-8")
    with pytest.raises(ValueError, match="drafts.md"):
        sections_for_test()


@pytest.mark.parametrize(("key", "value"), [("user", "{$unknown}"), ("user", "{$input_text}{$input_text}"), ("system", "{input_text}")])
def test_chat_template_has_one_input_and_no_system_variables(prompt_package, key, value):
    path = prompt_package.with_suffix(".json")
    data = json.loads(path.read_text(encoding="utf-8"))
    data[key] = value
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError, match="global_chat.json"):
        sections_for_test()


def write_memory(app_dir, text):
    path = app_dir / USER_AGENTS_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def test_memory_is_instance_local_and_never_reads_development_agents(tmp_path):
    (tmp_path / "AGENTS.md").write_text("仅供开发 Agent 阅读", encoding="utf-8")
    assert load_user_agent_instructions(tmp_path) == ""
    write_memory(tmp_path, "品牌优先平台真实无品牌。")
    instructions = load_user_agent_instructions(tmp_path)
    assert "品牌优先平台真实无品牌。" in instructions
    assert "仅供开发 Agent 阅读" not in instructions
    other = tmp_path / "另一实例"
    other.mkdir()
    assert load_user_agent_instructions(other) == ""


def test_instance_copies_cannot_override_system_rules(tmp_path):
    (tmp_path / "config").mkdir()
    for name in ("agents.md", "systemAgents.md"):
        (tmp_path / "config" / name).write_text("实例旧规则标记", encoding="utf-8")
    instructions = sections_for_test()["system"]
    assert "实例旧规则标记" not in instructions
    assert "买家沟通" in instructions and "系统级" in instructions


def test_native_run_uses_current_system_prompts_and_ignores_legacy_copies(tmp_path):
    config = tmp_path / "config"
    (config / "prompts").mkdir(parents=True)
    (config / "agents.md").write_text("已退役旧记忆标记", encoding="utf-8")
    (config / "prompts/global_chat.json").write_text('{"system":"已退役旧提示词标记","user":""}')
    observed = []
    async def model(messages, info):
        observed.append(info.instructions)
        yield "已读取"
    ui = service(tmp_path, FunctionModel(stream_function=model))
    asyncio.run(ui.prepare_run(body("准备草稿", "u1")).stream(lambda _: None))
    sections = ui.chat_service.instruction_sections()
    assert list(sections) == ["business", "execution", "system", "user", "response"]
    assert ui.chat_service.instructions() in observed[0]
    assert "判断与验收" in sections["business"]
    assert len(ui.chat_service.instructions()) < 8000
    for capability in ("draft_images_prepare", "product.sku_ocr", "order_buyer_chat_send"):
        assert capability in sections["system"]
        assert capability not in sections["business"] + sections["execution"] + sections["response"]
    assert "draft_images_prepare" in observed[0] and "systemAgents.md" in observed[0]
    assert "已退役旧" not in observed[0]


def test_dimension_rules_distinguish_color_labels_from_measurement_conflicts():
    """色名差异的处理仅适用于尺寸和重量，真实冲突仍需逐字段核实。"""
    rules = sections_for_test()["system"].partition("## 商品事实与包装")[2].partition("\n## ")[0]
    assert "“红色”和“深红”" in rules and "不因此额外精读、提示异常或询问" in rules
    assert "图上色名与实拍明显不符" in rules and "无需用户确认色名" in rules
    assert "不得据此修改 SKU 名称、颜色属性或图片绑定" in rules
    assert "关键冲突无法消解" in rules and "只问受影响的差异项" in rules


def test_draft_dimension_completion_includes_estimates_within_user_scope():
    """处理尺寸重量默认推进到运费试算和送审，查询和限制来源时遵守用户范围。"""
    rules = sections_for_test()["system"].partition("## 商品事实与包装")[2].partition("\n## ")[0]
    assert "主动估算缺失的发货包装尺寸和毛重" in rules
    assert "只问现状时只读不写" in rules and "仅按原始标注或禁止估算时不估算" in rules
    assert "归属未明的标注不得写成商品事实" in rules and "作为包装估算参考" in rules
    assert "require_full_coverage=false" in rules and "列明剩余缺口" in rules
    assert "缺费率说明限制，估算仍可送审" in rules
    assert (
        rules.index("draft_package_estimates_preview")
        < rules.index("draft_package_estimates_propose")
        < rules.index("draft_package_estimates_confirm")
    )


def test_draft_instructions_leave_python_optional_for_native_operations(tmp_path):
    ui = service(tmp_path, FunctionModel(lambda *_: None))
    sections = ui.chat_service.instruction_sections()
    execution = sections["execution"]
    assert "优先直接调用业务工具" in execution
    assert "可选 run_code" in execution and "批量从首次取数就用" not in execution
    dimensions = sections["system"].partition("## 商品事实与包装")[2].partition("\n## ")[0]
    assert "draft_attributes_read" in dimensions and "product_sku_facts_update" in dimensions
    assert "用 run_code 先" not in dimensions and "合入短 run_code" not in dimensions


def test_memory_reloads_between_runs_and_is_independent_of_page_background(tmp_path):
    observed = []

    async def model(messages, info):
        observed.append(info.instructions)
        yield "已读取本轮要求"

    ui = service(tmp_path, FunctionModel(stream_function=model))
    path = write_memory(tmp_path, "长期规则甲：无品牌优先。")
    asyncio.run(ui.prepare_run(body("填写属性", "u1", page_context={
        "page": "draft_editor", "draft_id": "draft-a",
    })).stream(lambda _: None))
    path.write_text("长期规则乙：公共属性与 SKU 特殊属性分开。", encoding="utf-8")
    asyncio.run(ui.prepare_run(body("继续", "u2")).stream(lambda _: None))
    path.write_text("\n", encoding="utf-8")
    asyncio.run(ui.prepare_run(body("查看情况", "u3")).stream(lambda _: None))

    assert "长期规则甲" in observed[0]
    assert "当前草稿 ID：draft-a" in observed[0]
    assert "长期规则乙" in observed[1]
    assert "长期规则甲" not in observed[1]
    assert "当前草稿 ID：draft-a" not in observed[1]
    assert "用户自定义全局偏好（userAgents.md）" not in observed[2]
    history = ui.chat_service.trusted_history(CONVERSATION)
    assert [p.content for m in history for p in m.parts if isinstance(p, UserPromptPart)] == [
        "填写属性", "继续", "查看情况",
    ]


def test_new_conversation_reads_persisted_memory(tmp_path):
    write_memory(tmp_path, "记住公共属性适用于所有已选 SKU。")
    observed = []

    async def model(messages, info):
        observed.append(info.instructions)
        yield "已读取"

    ui = service(tmp_path, FunctionModel(stream_function=model))
    first = body("检查属性", "u1")
    second = first.replace(CONVERSATION.encode(), ("conversation_global_chat_" + "8" * 32).encode())
    for payload in (first, second):
        asyncio.run(ui.prepare_run(payload).stream(lambda _: None))
    assert len(observed) == 2
    assert all("记住公共属性适用于所有已选 SKU。" in item for item in observed)


@pytest.mark.parametrize("raw, message", [
    (b"x" * (MAX_USER_AGENTS_BYTES + 1), "不能超过 32 KiB"),
    (b"\xff", "必须使用 UTF-8"),
])
def test_invalid_memory_is_not_silently_truncated_or_ignored(tmp_path, raw, message):
    path = write_memory(tmp_path, "原始规则")
    path.write_bytes(raw)
    with pytest.raises(ValueError, match=message):
        load_user_agent_instructions(tmp_path)
