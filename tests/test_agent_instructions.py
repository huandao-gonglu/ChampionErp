"""用户偏好跨对话加载与系统规则隔离。"""

import asyncio
import json
import shutil

import pytest
from pydantic_ai.messages import UserPromptPart
from pydantic_ai.models.function import FunctionModel

from erp_web.ai_capability_composition import GLOBAL_CHAT_TOOL_NAMES
from erp_web.schemas.agent_instructions import MAX_USER_AGENTS_BYTES
from erp_web.services import agent_instructions, ai_prompt_templates
from erp_web.services.user_agents import (
    USER_AGENTS_PATH,
    load_user_agent_instructions,
)
from tests.test_native_agent_integration import CONVERSATION, body, service


def sections_for_test(user=""):
    return agent_instructions.load_instruction_sections(
        user=user, tool_names=GLOBAL_CHAT_TOOL_NAMES
    )


@pytest.fixture
def prompt_package(tmp_path, monkeypatch):
    assets = tmp_path / "assets"
    root = ai_prompt_templates.SYSTEM_PROMPT_DIR.parent
    shutil.copytree(root / "prompts", assets / "prompts")
    shutil.copyfile(root / "systemAgents.md", assets / "systemAgents.md")
    monkeypatch.setattr(ai_prompt_templates, "SYSTEM_PROMPT_DIR", assets / "prompts")
    return assets / "prompts" / "global_chat"


def test_domain_manifest_has_exactly_one_owner_for_each_resource(
    prompt_package, monkeypatch
):
    modules = agent_instructions.DOMAIN_MODULES
    names = {"execution", *modules, "response"}
    assert names == {p.stem for p in prompt_package.glob("*.md")}
    titles = [
        (prompt_package / f"{name}.md").read_text(encoding="utf-8").splitlines()[0]
        for name in names
    ]
    assert len(titles) == len(set(titles))
    marker = "我的参数 {input_text} 和 {{tool:unknown}}"
    result = sections_for_test(marker)
    assert result["user"] == marker
    assert "{{tool:" not in "".join(
        text for key, text in result.items() if key != "user"
    )
    for keys in ((*modules, modules[0]), ("response",), ("../escape",)):
        monkeypatch.setattr(agent_instructions, "DOMAIN_MODULES", keys)
        with pytest.raises(ValueError, match="重复或无效"):
            sections_for_test()


@pytest.mark.parametrize(
    "value",
    [
        None,
        " ",
        "{{tool:product_save}}",
        "{{tool:missing}}",
        "{$message}",
        "{name}",
        "{{tool:}}",
    ],
)
def test_broken_module_prevents_run(prompt_package, value):
    path = prompt_package / "drafts.md"
    if value is None:
        path.unlink()
    else:
        path.write_text(value, encoding="utf-8")
    with pytest.raises(ValueError, match="drafts.md"):
        sections_for_test()


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("user", "{$unknown}"),
        ("user", "{$input_text}{$input_text}"),
        ("system", "{input_text}"),
    ],
)
def test_chat_template_has_one_input_and_no_system_variables(
    prompt_package, key, value
):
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
    (config / "prompts/global_chat.json").write_text(
        '{"system":"已退役旧提示词标记","user":""}'
    )
    observed = []

    async def model(messages, info):
        observed.append(info.instructions)
        yield "已读取"

    ui = service(tmp_path, FunctionModel(stream_function=model))
    asyncio.run(ui.prepare_run(body("准备草稿", "u1")).stream(lambda _: None))
    sections = ui.chat_service.instruction_sections()
    assert list(sections) == ["business", "execution", "system", "user", "response"]
    assert ui.chat_service.instructions() in observed[0]
    assert (
        sections["business"]
        == ai_prompt_templates.load_ai_use_case_prompt_pair("global.chat")["system"]
    )
    assert len(ui.chat_service.instructions()) < 8000
    for capability in (
        "draft_images_prepare",
        "draft_videos_prepare",
        "draft_videos_wait",
        "video.bgm_library",
        "product.sku_ocr",
        "order_buyer_chat_send",
    ):
        assert capability in sections["system"]
        assert (
            capability
            not in sections["business"] + sections["execution"] + sections["response"]
        )
    assert "draft_images_prepare" in observed[0] and "systemAgents.md" in observed[0]
    assert "套图和视频、仅套图、仅视频、都不做" in observed[0]
    assert "无字幕保留原片即停" in observed[0]
    assert "已退役旧" not in observed[0]


def test_instruction_modules_keep_order_and_resolve_tools_once(
    prompt_package, tmp_path
):
    """替换成标记文本，锁定分段、分隔符和顺序，不冻结业务措辞。"""
    modules = (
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
    for key in ("execution", *modules, "response"):
        (prompt_package / f"{key}.md").write_text(
            f"  {key} {{{{tool:draft_read}}}}\n", encoding="utf-8"
        )
    prompt_package.with_suffix(".json").write_text(
        json.dumps({"system": ["一", "二"], "user": "{$input_text}"}),
        encoding="utf-8",
    )
    (prompt_package.parents[1] / "systemAgents.md").write_text(
        "开头\n", encoding="utf-8"
    )
    write_memory(tmp_path, "原样保留 {user} 和 {{tool:unknown}}")
    ui = service(tmp_path, FunctionModel(lambda *_: None))
    expected = [
        "一二",
        "execution draft_read",
        "ERP 系统级规则（systemAgents.md，随版本发布）：",
        "开头",
        *(f"{key} draft_read" for key in modules),
        load_user_agent_instructions(tmp_path),
        "response draft_read",
    ]
    assert ui.chat_service.instructions() == "\n\n".join(expected)


def test_package_workflow_tool_references_are_scoped_and_ordered():
    sections = sections_for_test()
    workflow = (
        "product_image_read",
        "product_sku_facts_update",
        "draft_package_estimates_preview",
        "draft_package_estimates_propose",
        "draft_package_estimates_confirm",
    )
    offsets = [sections["system"].index(name) for name in workflow]
    assert offsets == sorted(offsets)
    assert all(
        name not in sections[part]
        for name in workflow
        for part in ("execution", "response", "business")
    )
    assert (
        "request_user_input" in sections["execution"]
        and "run_code" in sections["execution"]
    )
    assert "run_code" not in sections["system"]


def test_memory_reloads_between_runs_and_is_independent_of_page_background(tmp_path):
    observed = []
    observed_prompts = []

    async def model(messages, info):
        observed.append(info.instructions)
        observed_prompts.append(
            "\n".join(
                part.content if isinstance(part.content, str) else "\n".join(str(x) for x in part.content)
                for msg in messages
                for part in getattr(msg, "parts", ())
                if isinstance(part, UserPromptPart)
            )
        )
        yield "已读取本轮要求"

    ui = service(tmp_path, FunctionModel(stream_function=model))
    path = write_memory(tmp_path, "长期规则甲：无品牌优先。")
    asyncio.run(
        ui.prepare_run(
            body(
                "填写属性",
                "u1",
                page_context={
                    "page": "draft_editor",
                    "draft_id": "draft-a",
                },
            )
        ).stream(lambda _: None)
    )
    path.write_text("长期规则乙：公共属性与 SKU 特殊属性分开。", encoding="utf-8")
    asyncio.run(ui.prepare_run(body("继续", "u2")).stream(lambda _: None))
    path.write_text("\n", encoding="utf-8")
    asyncio.run(ui.prepare_run(body("查看情况", "u3")).stream(lambda _: None))

    assert "长期规则甲" in observed[0]
    assert "当前草稿 ID：draft-a" not in observed[0]
    assert "当前草稿 ID：draft-a" in observed_prompts[0]
    assert "长期规则乙" in observed[1]
    assert "长期规则甲" not in observed[1]
    assert "当前草稿 ID：draft-a" not in observed[1]
    assert "未附带当前页面背景" in observed_prompts[1]
    assert "用户自定义全局偏好（userAgents.md）" not in observed[2]
    history = ui.chat_service.trusted_history(CONVERSATION)
    assert [
        p.content for m in history for p in m.parts if isinstance(p, UserPromptPart)
    ] == [
        "填写属性",
        "继续",
        "查看情况",
    ]


def test_new_conversation_reads_persisted_memory(tmp_path):
    write_memory(tmp_path, "记住公共属性适用于所有已选 SKU。")
    observed = []

    async def model(messages, info):
        observed.append(info.instructions)
        yield "已读取"

    ui = service(tmp_path, FunctionModel(stream_function=model))
    first = body("检查属性", "u1")
    second = first.replace(
        CONVERSATION.encode(), ("conversation_global_chat_" + "8" * 32).encode()
    )
    for payload in (first, second):
        asyncio.run(ui.prepare_run(payload).stream(lambda _: None))
    assert len(observed) == 2
    assert all("记住公共属性适用于所有已选 SKU。" in item for item in observed)


@pytest.mark.parametrize(
    "raw, message",
    [
        (b"x" * (MAX_USER_AGENTS_BYTES + 1), "不能超过 32 KiB"),
        (b"\xff", "必须使用 UTF-8"),
    ],
)
def test_invalid_memory_is_not_silently_truncated_or_ignored(tmp_path, raw, message):
    path = write_memory(tmp_path, "原始规则")
    path.write_bytes(raw)
    with pytest.raises(ValueError, match=message):
        load_user_agent_instructions(tmp_path)


def test_global_chat_prompt_guards_ownership_budget_copy_and_online_batch():
    """验证 6 处核心提示词边界：结果所有权、预算停止、SKU 调整授权边界、在线 ids 合批与受阻交接。"""
    sections = sections_for_test()
    assert "对用户授权的结果负责" in sections["business"]
    assert "预算已耗尽时停止该预算下的调用" in sections["execution"]
    assert "并发上限不代表可用请求预算" in sections["execution"]
    assert "当前文案覆盖范围" in sections["system"]
    assert "仅要求调整 SKU 时，完成指定修改并说明后续受影响的资料，不擅自生成或发布" in sections["system"]
    assert "online_products_read 的 ids 合批读取所需字段" in sections["system"]
    assert "未完成时主动说明已查明的原因" in sections["response"]
    total = sum(len(sections[k]) for k in ("business", "execution", "system", "response"))
    assert total < 8000, f"global chat prompt grew too large: {total}"
