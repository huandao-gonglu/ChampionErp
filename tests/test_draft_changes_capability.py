"""成组提交验证原子保存、并发保护、字段范围及原生脚本回执。"""

import asyncio
import json
from copy import deepcopy
from dataclasses import replace
from unittest.mock import Mock

import pytest
from pydantic import ValidationError
from pydantic_ai.models.function import FunctionModel, DeltaToolCall

from erp_web.facades.agent_capability_facade import build_global_chat_toolset
from erp_web.runtime_units import category_attribute_updates as validation
from erp_web.runtime_units.draft_changes_capability import apply_draft_changes
from erp_web.schemas.ai_tools import AiToolExecutionError
from erp_web.schemas.draft_changes import DraftChangesApplyRequest
from erp_web.services.capability_errors import BusinessCapabilityError
from tests.ai_code_mode_helpers import discovering_tools, business_returns
from tests.test_draft_edit_capabilities import execution
from tests.test_main_chat_attributes import subject, enum
from tests.test_native_agent_integration import service, body, CONVERSATION


def request(app, draft_id, changes, **kwargs):
    return DraftChangesApplyRequest(draft_id=draft_id, expected_updated_at=app.products.draft_record(draft_id)["updated_at"],
        platform="ozon", site="global", category_id="94765", changes=changes, **kwargs)


def run(app, req, **kwargs):
    context = replace(execution(req.draft_id), permissions=frozenset({"product.write", "draft.write"}), **kwargs)
    return apply_draft_changes(req, product_store=app.products, execution=context)


def test_mixed_changes_save_once_and_preserve_unrelated_fields(subject, monkeypatch):
    app, draft_id, _ = subject
    before = app.products.draft_record(draft_id)
    product = app.db.load_product_model(before["product_id"])
    save = Mock(wraps=app.products.save_draft_content)
    definitions = Mock(wraps=validation.fetch_category_record)
    monkeypatch.setattr(app.products, "save_draft_content", save)
    monkeypatch.setattr(validation, "fetch_category_record", definitions)
    changes = [
        {"sku_id": "s0", "attributes": {"color": "Black"}, "stock": 0},
        {"attributes": {"7199": "Steel"}},
        {"sku_id": "s1", "attributes": {"color": "White"}, "stock": 13},
    ]
    result = run(app, request(app, draft_id, changes))
    assert result.changed_count == 3 and result.previous_updated_at == before["updated_at"]
    assert result.updated_at != before["updated_at"]
    assert save.call_count == definitions.call_count == 1
    saved = app.products.draft_record(draft_id)
    for index, (color, stock) in enumerate((("Black", "0"), ("White", "13"))):
        row = saved["sku_items"][index]
        assert row["attributes_by_target"]["ozon:global"] == {"color": color}
        assert row["attributes_by_target"]["yandex:global"] == {"old": "保留"}
        assert row["stock"] == stock
        assert row["pricing"] == before["sku_items"][index]["pricing"]
        assert "package_dimensions" not in row["overrides"]
    assert result.changes[0].stock == "0"
    assert saved["attributes"]["7199"] == "Steel"
    assert saved["title"] == before["title"]
    assert app.db.load_product_model(before["product_id"])["sku_items"] == product["sku_items"]
    repeated = run(app, request(app, draft_id, changes))
    assert not repeated.changed and repeated.updated_at == result.updated_at
    assert save.call_count == 1


@pytest.mark.parametrize("invalid,code", [
    ({"sku_id": "s1", "attributes": {"readonly": "bad"}}, "ATTRIBUTE_OUTSIDE_SCOPE"),
    ({"sku_id": "foreign", "stock": 9}, "SKU_OUTSIDE_DRAFT"),
    ({"attributes": {"85": enum("invented", "Fake")}}, "ATTRIBUTE_CANDIDATE_UNVERIFIED"),
    ({"sku_id": "s1", "attributes": {"color": "黑色复合丁腈【20只】 / S"}}, "ATTRIBUTE_LANGUAGE_INVALID"),
])
def test_one_invalid_change_prevents_entire_commit(subject, invalid, code):
    app, draft_id, _ = subject
    before = app.products.draft_record(draft_id)
    with pytest.raises(BusinessCapabilityError) as error:
        run(app, request(app, draft_id, [{"sku_id": "s0", "attributes": {"color": "Black"}}, invalid]))
    assert error.value.code == code
    assert app.products.draft_record(draft_id) == before


def test_stale_version_and_write_during_validation_never_overwrite(subject, monkeypatch):
    app, draft_id, record = subject
    req = request(app, draft_id, [{"sku_id": "s0", "attributes": {"color": "Black"}}])
    def concurrent(*args, **kwargs):
        draft = app.products.draft_record(draft_id)
        draft["title"] = "并发编辑的新标题"
        app.products.save_draft_content(draft)
        return deepcopy(record)
    monkeypatch.setattr(validation, "fetch_category_record", concurrent)
    with pytest.raises(BusinessCapabilityError) as error:
        run(app, req)
    assert error.value.code == "DRAFT_VERSION_CONFLICT"
    saved = app.products.draft_record(draft_id)
    assert saved["title"] == "并发编辑的新标题"
    assert "color" not in saved["sku_items"][0]["attributes_by_target"].get("ozon:global", {})
    monkeypatch.setattr(validation, "fetch_category_record", Mock(side_effect=AssertionError("旧版本不应继续查平台")))
    with pytest.raises(BusinessCapabilityError, match="草稿已被修改"):
        run(app, req)


def test_permission_and_selected_draft_boundaries(subject):
    app, draft_id, _ = subject
    req = request(app, draft_id, [{"sku_id": "s0", "attributes": {"color": "Black"}}])
    with pytest.raises(BusinessCapabilityError) as error:
        apply_draft_changes(req, product_store=app.products, execution=execution(draft_id))
    assert error.value.code == "TOOL_PERMISSION_DENIED"
    other_id = app.products.duplicate_draft_from_index(draft_id)[0]["draft"]["draft_id"]
    tool = build_global_chat_toolset(app).bindings["draft_changes_apply"]
    with pytest.raises(AiToolExecutionError) as error:
        tool.executor(request(app, other_id, [{"sku_id": "s0", "stock": 2}]).model_dump(exclude_none=True), execution(draft_id))
    assert error.value.code == "DRAFT_OUTSIDE_AUTHORIZED_SCOPE"


@pytest.mark.parametrize("case", ["unselected", "inactive", "published", "sku_publication"])
def test_uneditable_sku_rejects_entire_group(subject, case):
    app, draft_id, _ = subject
    draft = app.products.draft_record(draft_id)
    if case == "unselected": draft["sku_items"][1]["selected"] = False
    elif case == "published": draft["target_sites"][0]["publish_status"] = "published"
    elif case == "sku_publication": app.db.update_sku_publication(draft_id, "s1", "ozon:global", {"remote_item_id": "remote", "status": "published"})
    else:
        product = app.products.load_product_from_index(draft["product_id"])
        product["sku_items"][1]["active"] = False
        app.products.save_product(product)
    app.db.upsert_draft_model(draft["product_id"], draft["platform"], draft)
    before = app.products.draft_record(draft_id)
    with pytest.raises(BusinessCapabilityError):
        run(app, request(app, draft_id, [{"sku_id": "s0", "stock": 1}, {"sku_id": "s1", "stock": 2}]))
    assert app.products.draft_record(draft_id) == before


def test_cancel_after_network_validation_never_commits(subject, monkeypatch):
    app, draft_id, record = subject
    before = app.products.draft_record(draft_id)
    canceled = False
    def check():
        if canceled: raise RuntimeError("用户取消")
    def fetch(*args, **kwargs):
        nonlocal canceled
        canceled = True
        return deepcopy(record)
    monkeypatch.setattr(validation, "fetch_category_record", fetch)
    with pytest.raises(RuntimeError, match="用户取消"):
        run(app, request(app, draft_id, [{"sku_id": "s0", "attributes": {"color": "New"}}]), cancellation_check=check)
    assert app.products.draft_record(draft_id) == before


@pytest.mark.parametrize("changes", [
    [{"sku_id": "s0", "stock": -1}], [{"sku_id": "s0", "stock": True}],
    [{"sku_id": "s0", "package_dimensions": {"length_cm": 0}}], [{"stock": 5}],
    [{"sku_id": "s0", "stock": 1}, {"sku_id": "s0", "stock": 2}],
])
def test_invalid_shapes_are_rejected_before_executor(subject, changes):
    app, draft_id, _ = subject
    with pytest.raises(ValidationError): request(app, draft_id, changes)


def test_native_python_group_returns_actual_receipt(subject, tmp_path):
    app, draft_id, _ = subject
    @discovering_tools('draft_attributes_read', 'draft_changes_apply')
    async def model(messages, info):
        if not business_returns(messages):
            code = f'''data = await draft_attributes_read(draft_id={draft_id!r}, platform="ozon", site="global", scope="sku")
changes: list[DraftChange] = [{{"sku_id": row["sku_id"], "stock": index + 3}} for index, row in enumerate(data["skus"])]
result = await draft_changes_apply(draft_id={draft_id!r}, platform="ozon", site="global", expected_updated_at=data["updated_at"], changes=changes)
{{"saved": result["changed_count"]}}'''
            yield {0: DeltaToolCall(name="run_code", json_args=json.dumps({"code": code}), tool_call_id="group")}
        else:
            assert business_returns(messages)[-1].content["changed_count"] == 2
            yield "两个 SKU 库存已保存。"
    ui = service(tmp_path, FunctionModel(stream_function=model), build_global_chat_toolset(app))
    app._agent_calls = ui.call_store
    asyncio.run(ui.prepare_run(body("将两个 SKU 库存改为 3 和 4", target_draft_ids=[draft_id])).stream(lambda _: None))
    history = ui.chat_service.trusted_history(CONVERSATION)
    result = business_returns(history)[-1].content
    assert result["changes"][0]["stock"] == "3"
    assert result["changes"][1]["stock"] == "4"
    assert [row["stock"] for row in app.products.draft_record(draft_id)["sku_items"]] == ["3", "4"]


def test_198_skus_share_platform_validation_and_one_persistence(subject, monkeypatch):
    app, draft_id, record = subject
    product = app.products.load_product_from_index("product-native-0")
    product["sku_items"] = [{"id": f"s{i}", "active": True} for i in range(198)]
    product["drafts"]["ozon"]["sku_items"] = [
        {"sku_id": f"s{i}", "selected": True, "attributes_by_target": {"ozon:global": {"color": "原值"}}}
        for i in range(198)
    ]
    app.products.save_product(product)
    color = next(item for item in record["attributes"]["required"] if item["id"] == "color")
    color.update(value_mode="strict_enum", dictionary_id=7)
    candidates = Mock(return_value={"values": [{"id": "black", "value": "Черный"}], "has_more": False})
    definitions = Mock(return_value=record)
    save = Mock(wraps=app.products.save_draft_content)
    monkeypatch.setattr(validation, "fetch_category_attribute_values", candidates)
    monkeypatch.setattr(validation, "fetch_category_record", definitions)
    monkeypatch.setattr(app.products, "save_draft_content", save)
    result = run(app, request(app, draft_id, [{"sku_id": f"s{i}", "attributes": {"color": enum("black", "Черный")}} for i in range(198)]))
    assert result.changed_count == len(result.changes) == 198
    assert save.call_count == definitions.call_count == candidates.call_count == 1
    assert all(row["attributes_by_target"]["ozon:global"]["color"] == enum("black", "Черный")
               for row in app.products.draft_record(draft_id)["sku_items"])


def test_group_can_clear_attributes_without_losing_other_targets(subject):
    app, draft_id, _ = subject
    run(app, request(app, draft_id, [{"sku_id": "s0", "attributes": {"color": "Black"}}, {"attributes": {"7199": "Steel"}}]))
    result = run(app, request(app, draft_id, [{"sku_id": "s0", "attributes": {"color": None}}, {"attributes": {"7199": None}}]))
    assert result.changed_count == 2
    assert result.changes[0].attributes == {} and result.changes[0].changed_keys == ["color"]
    assert result.changes[1].attributes == {} and result.changes[1].changed_keys == ["7199"]
    assert app.products.draft_record(draft_id)["sku_items"][0]["attributes_by_target"]["yandex:global"] == {"old": "保留"}


@pytest.mark.parametrize("split_for_model_decision", [False, True])
def test_74_skus_multiple_attributes_read_once_save_once_and_verify_receipts(
    subject, tmp_path, monkeypatch, split_for_model_decision,
):
    """受控模型验证单脚本合并和跨脚本复用，不用模型理解能力替代执行断言。"""
    app, draft_id, record = subject
    record["attributes"]["required"].append({
        "id": "version", "name": "规格", "required": True, "variation_role": "variant",
    })
    product = app.products.load_product_from_index("product-native-0")
    product["sku_items"] = [
        {"id": f"s{i}", "active": True, "options": {"颜色": "Black" if i % 2 else "White", "规格": f"Set-{i // 2}"}}
        for i in range(74)
    ]
    product["drafts"]["ozon"]["sku_items"] = [
        {"sku_id": f"s{i}", "selected": True, "stock": "5", "attributes_by_target": {
            "ozon:global": {"other": "保留", "color": row["options"]["颜色"] if i % 2 == 0 or i % 5 == 0 else "OldColor",
                            **({"version": row["options"]["规格"]} if i % 5 == 0 else {})},
            "yandex:global": {"old": "保留"},
        }} for i, row in enumerate(product["sku_items"])
    ]
    app.products.save_product(product)
    save = Mock(wraps=app.products.save_draft_content)
    monkeypatch.setattr(app.products, "save_draft_content", save)
    read_code = f'''draft_data = await draft_attributes_read(draft_id={draft_id!r}, platform="ozon", site="global", scope="sku")
assert draft_data.get("ok") is not False
assert len(draft_data["skus"]) == draft_data["sku_count"] and draft_data["next_offset"] is None
'''
    update_code = f'''changes: list[DraftChange] = []
for row in draft_data["skus"]:
    attributes = {{}}
    for field, source in [("color", "颜色"), ("version", "规格")]:
        if row["attributes"].get(field) != row["options"][source]:
            attributes[field] = row["options"][source]
    if attributes:
        changes.append({{"sku_id": row["sku_id"], "attributes": attributes}})
saved = await draft_changes_apply(draft_id={draft_id!r}, platform="ozon", site="global", category_id="94765", expected_updated_at=draft_data["updated_at"], changes=changes)
assert saved.get("ok") is not False
assert len(saved["changes"]) == len(changes)
rows_by_id = {{row["sku_id"]: row for row in draft_data["skus"]}}
for receipt in saved["changes"]:
    rows_by_id[receipt["sku_id"]]["attributes"].update(receipt["attributes"])
draft_data["updated_at"] = saved["updated_at"]
verified = 0
for row in draft_data["skus"]:
    assert row["attributes"]["color"] == row["options"]["颜色"]
    assert row["attributes"]["version"] == row["options"]["规格"]
    verified += 1
{{"verified": verified, "changed": saved["changed_count"]}}
'''
    steps = [read_code + '{"sku_count": draft_data["sku_count"]}', update_code] if split_for_model_decision else [read_code + update_code]
    model_steps = iter(steps)
    outputs = []
    @discovering_tools("draft_attributes_read", "draft_changes_apply")
    async def model(messages, info):
        code = next(model_steps, None)
        if code is not None:
            yield {0: DeltaToolCall(name="run_code", json_args=json.dumps({"code": code}))}
        else:
            from pydantic_ai.messages import ToolReturnPart
            outputs.extend(p.content for m in messages for p in m.parts
                           if isinstance(p, ToolReturnPart) and p.tool_name == "run_code")
            yield "74 个 SKU 的颜色和规格已核对，59 个 SKU 已更新。"
    ui = service(tmp_path, FunctionModel(stream_function=model), build_global_chat_toolset(app))
    app._agent_calls = ui.call_store
    asyncio.run(ui.prepare_run(body("按商品规格为全部 SKU 同时填写颜色和规格，保留其他字段", target_draft_ids=[draft_id])).stream(lambda _: None))
    assert outputs[-1] == {"verified": 74, "changed": 59}
    returns = business_returns(ui.chat_service.trusted_history(CONVERSATION))
    assert [p.tool_name for p in returns] == ["draft_attributes_read", "draft_changes_apply"]
    assert save.call_count == 1
    saved = app.products.draft_record(draft_id)
    for i, row in enumerate(saved["sku_items"]):
        assert row["attributes_by_target"]["ozon:global"] == {
            "other": "保留", "color": "Black" if i % 2 else "White", "version": f"Set-{i // 2}",
        }
        assert row["attributes_by_target"]["yandex:global"] == {"old": "保留"}
        assert row["stock"] == "5"


def test_draft_changes_apply_collects_all_validation_errors_across_common_and_skus(subject):
    """一次提交含多个错误属性（公共 + 多 SKU）时收集并去重全部错误，给出精确格式诊断且整组不保存。"""
    app, draft_id, _ = subject
    before = app.products.draft_record(draft_id)
    changes = [
        {"attributes": {"85": "Нет бренда", "7199": ["Сталь"], "readonly": "bad"}},
        {"sku_id": "s0", "attributes": {"color": "黑色"}},
        {"sku_id": "s1", "attributes": {"color": "黑色"}},
    ]
    with pytest.raises(BusinessCapabilityError) as exc:
        run(app, request(app, draft_id, changes))
    assert app.products.draft_record(draft_id) == before
    details = exc.value.details or {}
    errors = details.get("errors") or []
    assert details.get("error_count") == 4
    by_attr = {item["attribute_id"]: item for item in errors}
    assert set(by_attr) == {"85", "7199", "readonly", "color"}
    assert "严格枚举" in by_attr["85"]["message"]
    assert "不接受裸列表" in by_attr["7199"]["message"]
    assert by_attr["7199"]["write_format"] == "string"
    assert by_attr["readonly"]["code"] == "ATTRIBUTE_OUTSIDE_SCOPE"
    # s0 与 s1 相同错误去重合并并记录受影响 SKU 数量。
    assert by_attr["color"]["code"] == "ATTRIBUTE_LANGUAGE_INVALID"
    assert by_attr["color"]["sku_count"] == 2
    assert by_attr["color"]["sku_ids"] == ["s0", "s1"]
    assert "本次属性提交有 4 项未通过校验" in str(exc.value)


def test_attribute_value_invalid_message_diagnoses_collection_and_unit_mistakes():
    """裸列表、单值多传、超 max_value_count、拼接多值与带单位非数字值均应返回精确原因与期望 write_format。"""
    collection_def = {
        "id": "17352891",
        "name": "Материал",
        "value_mode": "dictionary_with_custom",
        "is_collection": True,
        "max_value_count": 2,
        "options": ["пластик", "сталь", "силикон"],
    }
    msg_list = validation._attribute_value_invalid_message("17352891", collection_def, ["пластик"])
    assert "不接受裸列表" in msg_list and '{"values": [{"value": "..."}]}' in msg_list

    msg_max = validation._attribute_value_invalid_message(
        "17352891",
        collection_def,
        {"values": [{"value": "пластик"}, {"value": "сталь"}, {"value": "силикон"}]},
    )
    assert "最多允许 2 个值" in msg_max

    msg_joined = validation._attribute_value_invalid_message("17352891", collection_def, "пластик, сталь")
    assert "请勿用逗号/分号拼接" in msg_joined

    single_def = {
        "id": "200",
        "name": "Форма",
        "value_mode": "free_text",
        "is_collection": False,
    }
    msg_single = validation._attribute_value_invalid_message(
        "200",
        single_def,
        {"values": [{"value": "круг"}, {"value": "квадрат"}]},
    )
    assert "仅允许 1 个值" in msg_single

    num_unit_def = {
        "id": "300",
        "name": "Длина",
        "value_type": "number_unit",
        "unit_options": [{"id": 1, "name": "см"}],
    }
    msg_bad_num = validation._attribute_value_invalid_message(
        "300", num_unit_def, {"value": "15 см", "unit": "см"},
    )
    assert "纯有限数值" in msg_bad_num and "15 см" in msg_bad_num


def test_draft_changes_apply_updates_and_clears_yandex_guarantee_period(subject, monkeypatch):
    """draft_changes_apply 支持仅修改/清空 Yandex 草稿 guarantee_period，并拒绝非 Yandex 或非法值。"""
    app, draft_id, _ = subject
    # 给该草稿增加 yandex:global 目标。
    draft = app.products.draft_record(draft_id)
    draft["target_sites"] = [
        *draft.get("target_sites", []),
        {"platform": "yandex", "site": "global", "category_id": "60932597", "attributes": {}},
    ]
    saved_init, err, _ = app.products.save_draft_content(draft)
    assert err is None
    updated_at = saved_init["draft"]["updated_at"]

    # 仅需 draft.write 权限即可设置 Yandex 保修期限（如 0 天表示不提供保修）。
    draft_only_ctx = replace(execution(draft_id), permissions=frozenset({"draft.write"}))
    save = Mock(wraps=app.products.save_draft_content)
    monkeypatch.setattr(app.products, "save_draft_content", save)

    req_zero = DraftChangesApplyRequest(
        draft_id=draft_id,
        expected_updated_at=updated_at,
        platform="yandex",
        site="global",
        guarantee_period={"timePeriod": 0, "timeUnit": "DAY"},
    )
    res_zero = apply_draft_changes(req_zero, product_store=app.products, execution=draft_only_ctx)
    assert res_zero.changed is True and res_zero.changed_count == 1
    assert res_zero.guarantee_period == {"timePeriod": 0, "timeUnit": "DAY"}
    assert app.products.draft_record(draft_id)["guarantee_period"] == {"timePeriod": 0, "timeUnit": "DAY"}
    assert save.call_count == 1

    # 幂等重复提交不触发再次落库。
    req_same = req_zero.model_copy(update={"expected_updated_at": res_zero.updated_at})
    res_same = apply_draft_changes(req_same, product_store=app.products, execution=draft_only_ctx)
    assert res_same.changed is False and res_same.changed_count == 0
    assert res_same.guarantee_period == {"timePeriod": 0, "timeUnit": "DAY"}
    assert save.call_count == 1

    # 设置带说明的保修期，再传 {} 清空。
    req_year = DraftChangesApplyRequest(
        draft_id=draft_id,
        expected_updated_at=res_zero.updated_at,
        platform="yandex",
        site="global",
        guarantee_period={"timePeriod": 12, "timeUnit": "MONTH", "comment": "12 мес"},
    )
    res_year = apply_draft_changes(req_year, product_store=app.products, execution=draft_only_ctx)
    assert res_year.guarantee_period == {"timePeriod": 12, "timeUnit": "MONTH", "comment": "12 мес"}

    req_clear = DraftChangesApplyRequest(
        draft_id=draft_id,
        expected_updated_at=res_year.updated_at,
        platform="yandex",
        site="global",
        guarantee_period={},
    )
    res_clear = apply_draft_changes(req_clear, product_store=app.products, execution=draft_only_ctx)
    assert res_clear.changed is True and res_clear.guarantee_period == {}
    assert app.products.draft_record(draft_id)["guarantee_period"] == {}

    # 非 Yandex 平台拒绝。
    with pytest.raises(BusinessCapabilityError) as unsupported:
        apply_draft_changes(
            DraftChangesApplyRequest(
                draft_id=draft_id,
                expected_updated_at=res_clear.updated_at,
                platform="ozon",
                site="global",
                guarantee_period={"timePeriod": 0, "timeUnit": "DAY"},
            ),
            product_store=app.products,
            execution=draft_only_ctx,
        )
    assert unsupported.value.code == "GUARANTEE_PERIOD_UNSUPPORTED"

    # 非法保修参数拒绝。
    with pytest.raises(BusinessCapabilityError) as invalid:
        apply_draft_changes(
            DraftChangesApplyRequest(
                draft_id=draft_id,
                expected_updated_at=res_clear.updated_at,
                platform="yandex",
                site="global",
                guarantee_period={"timePeriod": -1, "timeUnit": "DAY"},
            ),
            product_store=app.products,
            execution=draft_only_ctx,
        )
    assert invalid.value.code == "YANDEX_GUARANTEE_PERIOD_INVALID"

    # changes 和 guarantee_period 同时省略时由 Schema 拒绝。
    with pytest.raises(ValidationError):
        DraftChangesApplyRequest(
            draft_id=draft_id,
            expected_updated_at=res_clear.updated_at,
            platform="yandex",
            site="global",
        )


def test_search_tools_discovers_draft_changes_apply_for_yandex_guarantee_period():
    """模型按保修期限或 guarantee_period 搜索工具时应命中 draft_changes_apply。"""
    from types import SimpleNamespace
    from pydantic_ai.tools import ToolDefinition
    from erp_web.ai_capability_composition import APPLICATION_CAPABILITY_CATALOG
    from erp_web.services.ai_tool_discovery import match_tool_queries

    defs = [
        ToolDefinition(name=binding.definition.name, description=binding.definition.description)
        for binding in APPLICATION_CAPABILITY_CATALOG.tools.values()
    ]
    ctx = SimpleNamespace(discovered_tool_names=())
    for query in ("保修期限", "guarantee_period", "Yandex warranty"):
        matched = set(match_tool_queries(ctx, [query], defs))
        assert "draft_changes_apply" in matched, f"query={query!r} 未命中 draft_changes_apply，命中：{matched}"
