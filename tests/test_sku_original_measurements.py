"""远程原图与批量精读共享图片内容，写入证据仍由每个 SKU 的关联决定。"""
from copy import deepcopy
from io import BytesIO
import json
import os

from PIL import Image
import pytest
from pydantic import ValidationError

from erp_web.facades.product_facade import prepare_ocr_originals, save_sku_ocr_payload
from erp_web.runtime_units.image_capabilities import ImageCapabilityScope, product_image_read
from erp_web.runtime_units.sku_image_readings import SkuImageReadings
from erp_web.schemas.ai_trace import AiExecutionContext
from erp_web.schemas.image_capabilities import ProductImageReadRequest, ProductImageReadResult
from erp_web.schemas.product_facts import ProductSkuFactsUpdateRequest
from erp_web.schemas.requests import validate_request_payload
from erp_web.schemas.sku_ocr import OCR_VERSION
from tests.test_sku_dimension_checks import _change, _payload, _setup
from tests.test_sku_ocr import _line, _page


def _remote(monkeypatch):
    app, _, product = _setup()
    for i, item in enumerate(product["source"]["image_pool"]):
        item.update(url=f"https://example.com/pic{i}", path="", preview_url="", content_sha256="",
                    status="ready", origin="1688", derived_from_id="")
    product = app.products.save_product(product)
    downloads = []

    def download(path, source_url, **kwargs):
        assert not path and kwargs["timeout"] > 0
        downloads.append(source_url)
        index = int(source_url[-1])
        if index == 4:
            raise OSError("未取到图片")
        buf = BytesIO()
        Image.new("RGB", (10, 10), "red" if index < 2 else "blue").save(buf, "PNG")
        return buf.getvalue()

    monkeypatch.setattr("erp_web.services.sku_originals.read_source_image", download)
    return app, product, downloads


def test_remote_ocr_preparation_is_explicit_bounded_and_does_not_edit_product(monkeypatch):
    app, product, downloads = _remote(monkeypatch)
    pid = product["product_id"]
    assert all(row["status"] == "unavailable" for row in _page(product)) and not downloads
    params = {"product_id": pid, "sku_ids": ["sku-0", "sku-1", "sku-4"]}
    assert prepare_ocr_originals({**params, "url": "https://example.com/"})[1] == 400
    assert prepare_ocr_originals({**params, "sku_ids": ["foreign"]})[1] == 409
    assert prepare_ocr_originals({**params, "sku_ids": ["sku-0"] * 25})[1] == 400
    assert not downloads
    clean = validate_request_payload(params, endpoint="/api/products/sku-ocr/originals")
    assert prepare_ocr_originals(clean) == ({"ok": True, "available": 2}, 200)
    rows = _page(product)
    assert [r["status"] for r in rows] == ["pending", "pending", "unavailable", "unavailable", "unavailable"]
    assert rows[0]["sha256"] == rows[1]["sha256"] and rows[0]["image_url"].startswith("/file?")
    payload = dict(product_id=pid, version=OCR_VERSION, items=[dict(
        sku_id="sku-0", asset_id="img_0", sha256=rows[0]["sha256"], lines=[_line("宽 12cm")],
    )])
    assert save_sku_ocr_payload(payload)[1] == 200
    assert [r["candidates"] for r in _page(product)[:2]] == [{"width_cm": 12}] * 2
    assert len(downloads) == 3
    assert app.products.load_product_from_index(pid)["updated_at"] == product["updated_at"]
    first = product["source"]["image_pool"][0]
    assert not first.get("path")
    different_image = deepcopy(product)
    different_image["source"]["image_pool"][0]["content_sha256"] = "f" * 64
    assert app.sku_ocr.rows(different_image)[0]["status"] == "unavailable"
    assert not app.sku_ocr.originals.cached({**first, "url": "https://example.com/changed"})
    os.utime(app.sku_ocr.originals.cached(first), (1, 1))
    assert save_sku_ocr_payload(payload)[1] == 409
    assert _page(product)[0]["status"] == "unavailable" and len(downloads) == 3


def _measure(app, product, run, ids):
    config = {"ai_models": [{"id": "v", "capabilities": ["chat", "tool_calling", "image_understanding"]}],
              "ai_use_case_bindings": {"global.chat": {"model_id": "v"}}}
    return product_image_read(
        ProductImageReadRequest(product_id=product["product_id"], mode="measure", asset_ids=ids),
        ImageCapabilityScope(context=app, chat_config=config), run,
    )


def test_batch_deduplicates_files_while_preserving_own_evidence_and_rechecks_on_reply(monkeypatch):
    app, product, downloads = _remote(monkeypatch)
    pid = product["product_id"]
    run = AiExecutionContext.create(budget_profile="test", timeout_seconds=60, business_scope={"conversation_id": "one"})
    calls = []

    def vision(**kw):
        calls.append([kw["image"], *kw["images"]])
        return json.dumps([dict(index=i, body=dict(length_cm=value), note=f"长 {value} cm")
                           for i, value in enumerate((12, 14), 1)])

    monkeypatch.setattr("erp_web.runtime_units.image_capabilities._call_image_read_model", vision)
    result = _measure(app, product, run, ["img_0", "img_2", "img_1", "img_4", "img_1"])
    assert len(calls) == 1 and len(calls[0]) == 2 and len(downloads) == 4
    assert result.failed_asset_ids == ["img_4"]
    assert result.scanned_asset_ids == ["img_0", "img_2", "img_1"]
    assert len({m.evidence_key for m in result.measurements.values()}) == 3
    for aid in ("img_0", "img_1"):
        assert "2 张绑定原图内容相同（首图 img_0）" in result.measurements[aid].note
    assert "内容相同" not in result.measurements["img_2"].note
    assert [m.body["length_cm"] for m in result.measurements.values()] == [12, 14, 12]
    prior = ProductImageReadResult.model_validate_json(result.model_dump_json())
    readings = SkuImageReadings(history=lambda _: [prior], digest=app.sku_ocr.originals.digest)
    request = ProductSkuFactsUpdateRequest.model_validate(_payload(product, *[
        _change(i, {"length_cm": size}) for i, size in enumerate((12, 12, 14))
    ]))
    recovered, _ = readings.for_write(run, request, lambda _: product)
    assert set(recovered) == set(result.scanned_asset_ids)
    other = deepcopy(product)
    other["source"]["image_pool"][1]["url"] = "https://example.com/other"
    assert set(readings.for_write(run, request, lambda _: other)[0]) == {"img_0", "img_2"}
    app.products.update_product_sku_facts(request.model_dump(exclude_unset=True), image_readings=recovered)
    rows = app.db.load_product_model(pid)["sku_items"]
    assert [row["product_dimension_sources"]["length_cm"]["asset_id"] for row in rows[:3]] == ["img_0", "img_1", "img_2"]
    assert len(downloads) == 4


@pytest.mark.parametrize("values", [[1], [2, 1], [1, 1], [0, 1]])
def test_incomplete_or_misaligned_batch_is_not_evidence(monkeypatch, values):
    app, product, _ = _remote(monkeypatch)
    run = AiExecutionContext.create(budget_profile="test", timeout_seconds=60)
    monkeypatch.setattr("erp_web.runtime_units.image_capabilities._call_image_read_model",
                        lambda **kw: json.dumps([dict(index=i, body={"length_cm": 9}, note="长9cm") for i in values]))
    result = _measure(app, product, run, ["img_0", "img_2"])
    assert not result.measurements and result.failed_asset_ids == ["img_0", "img_2"]
    with pytest.raises(ValidationError):
        ProductImageReadRequest(product_id="p", mode="measure", source_only=False, asset_ids=["img_0"])


def test_draft_exposes_original_package_independently_of_current_values():
    from erp_web.runtime_units.product_capabilities import ProductCapabilityScope, draft_attributes_read
    from erp_web.schemas.product_capabilities import DraftAttributesReadRequest

    app, draft_id, product = _setup()
    first, second = product["sku_items"][:2]
    first["source_snapshot"] = {"supplier_package_dimensions": {"length_cm": "20", "weight_kg": ""},
                                "package_dimensions": {"length_cm": "32"}}
    second["source_snapshot"] = {"package_dimensions": {"weight_kg": "0.8"}}
    app.products.save_product(product)
    result = draft_attributes_read(DraftAttributesReadRequest(draft_id=draft_id, scope="sku"),
                                   ProductCapabilityScope(app.products))
    values = {row["sku_id"]: row["source_package_dimensions"] for row in result.skus}
    assert values["sku-0"] == {"length_cm": "20"}
    assert values["sku-1"] == {"weight_kg": "0.8"}


def test_remote_measurement_survives_native_deferred_reply_with_a_new_toolset(monkeypatch):
    import asyncio
    from pydantic_ai.models.function import DeltaToolCall, FunctionModel
    from erp_web.facades.agent_capability_facade import build_global_chat_toolset
    from tests.ai_code_mode_helpers import business_returns, discovering_tools, python_call
    from tests.test_native_agent_integration import body, service

    app, product, downloads = _remote(monkeypatch)
    pid = product["product_id"]
    config = {"ai_models": [{"id": "vision", "capabilities": ["chat", "tool_calling", "image_understanding"]}],
              "ai_use_case_bindings": {"global.chat": {"model_id": "vision"}}}
    answers = iter(['[{"index":1,"body":{"width_cm":12},"note":"主体宽度 12 cm"}]'])
    monkeypatch.setattr("erp_web.runtime_units.image_capabilities._call_image_read_model", lambda **kw: next(answers))
    arguments = dict(product_id=pid, mode="measure", asset_ids=["img_0", "img_1"])
    updates = _payload(product, _change(0, {"width_cm": 12}), _change(1, {"width_cm": 12}))
    steps = iter([
        python_call(name="product_image_read", json_args=json.dumps(arguments), tool_call_id="measure"),
        DeltaToolCall(name="request_user_input", json_args='{"title":"确认规格","question":"是否采用已读宽度？"}',
                      tool_call_id="ask"),
        DeltaToolCall(name="product_sku_facts_update", json_args=json.dumps(updates), tool_call_id="save"),
    ])
    returns = []

    @discovering_tools("product_image_read", "product_sku_facts_update")
    async def model(messages, info):
        returns[:] = business_returns(messages)
        if step := next(steps, None):
            yield {0: step}
        else:
            yield "完成"

    for payload in (body("读取宽度"), body("采用", "reply", answer_to="ask")):
        tools = build_global_chat_toolset(app, chat_config=config)
        ui = service(app.paths.app_dir, FunctionModel(stream_function=model), tools)
        asyncio.run(ui.prepare_run(payload).stream(lambda _: None))
    assert len(downloads) == 2
    assert returns[-1].content.get("changed_count") == 2, returns[-1].content
    assert all(float(s["product_dimensions"]["width_cm"]) == 12
               for s in app.db.load_product_model(pid)["sku_items"][:2])


def test_unbound_detail_cannot_be_relabelled_as_a_shared_reference(monkeypatch):
    from erp_web.runtime_units.product_write_capabilities import ProductWriteCapabilityScope, product_sku_facts_update
    from erp_web.services.capability_errors import BusinessCapabilityError

    app, product, _ = _remote(monkeypatch)
    for i, row in enumerate(product["sku_items"]):
        row["name"] = f"水泵 P-{i}"
        row["options"] = {"型号": f"P-{i}"}
    pool = product["source"]["image_pool"]
    pool.append({**pool[0], "id": "specs", "usage": "detail", "url": "https://example.com/pic9"})
    product = app.products.save_product(product)
    pid = product["product_id"]
    config = {"ai_models": [{"id": "v", "capabilities": ["chat", "tool_calling", "image_understanding"]}],
              "ai_use_case_bindings": {"global.chat": {"model_id": "v"}}}
    images = ImageCapabilityScope(context=app, chat_config=config)
    writes = ProductWriteCapabilityScope(products=app.products, sku_readings=images.sku_readings)
    run = AiExecutionContext.create(budget_profile="test", timeout_seconds=60)
    monkeypatch.setattr("erp_web.runtime_units.image_capabilities._call_image_read_model",
                        lambda **kwargs: "P-00 和 P-10，宽 12cm")
    result = product_image_read(ProductImageReadRequest(product_id=pid, asset_id="specs"), images, run)
    assert result.scanned_asset_ids == ["specs"] and not result.evidence_key
    assert "P-00 和 P-10，宽 12cm" in result.content and "SKU_MATCHES=" not in result.content
    assert "无需重复读取或再用 measure" in result.content
    assert "不能用作各款的 image 依据" in result.content
    assert "仅当原文明确对应具体型号时可用 reference" in result.content
    assert "任务允许估算包装时" in result.content and "不可冒充实测发货值" in result.content
    assert app.products.load_product_from_index(pid)["updated_at"] == product["updated_at"]

    def submit(basis):
        changes = [{"sku_id": f"sku-{i}", "product_dimensions": {"width_cm": 12},
                    "dimension_source": {"kind": "reference"}, "product_dimension_basis": basis.format(i)}
                   for i in range(2)]
        return product_sku_facts_update(ProductSkuFactsUpdateRequest.model_validate(_payload(product, *changes)), writes, run)

    for basis in ("详情规格图 specs 明示宽 12cm", "同系列宽度通用", "规格图 specs 标注 P-{} 宽 12cm"):
        with pytest.raises(BusinessCapabilityError, match="跨规格"):
            submit(basis)
        assert app.products.load_product_from_index(pid)["updated_at"] == product["updated_at"]
    images.sku_readings.note_unbound(run, pid, "table", "P-0 宽 12cm，P-1 宽 12cm")
    with pytest.raises(BusinessCapabilityError, match="跨规格"):
        submit("规格表 table 标注 P-{}0 宽 12cm")
    assert submit("规格表 table 标注 P-{} 宽 12cm").changed_count == 2


def test_local_original_uses_current_bytes_for_ocr_batch_and_reply(monkeypatch):
    from hashlib import sha256

    app, _, product = _setup()
    root = app.paths.source_dir
    root.mkdir(parents=True, exist_ok=True)
    path = root / "current.png"
    Image.new("RGB", (12, 8), "red").save(path)
    item = product["source"]["image_pool"][0]
    item.update(path=str(path), content_sha256=sha256(b"old").hexdigest(), status="ready", origin="1688",
                derived_from_id="")
    product = app.products.save_product(product)
    item = product["source"]["image_pool"][0]
    digest = sha256(path.read_bytes()).hexdigest()
    assert app.sku_ocr.rows(product)[0]["sha256"] == app.sku_ocr.originals.digest(item) == digest
    calls = []

    def vision(**kw):
        calls.append(kw["image"].data)
        return '[{"index":1,"body":{"width_cm":16},"note":"宽 16cm"}]'

    monkeypatch.setattr("erp_web.runtime_units.image_capabilities._call_image_read_model", vision)
    run = AiExecutionContext.create(budget_profile="test", timeout_seconds=60, business_scope={"conversation_id": "a"})
    result = _measure(app, product, run, ["img_0"])
    assert calls == [path.read_bytes()] and not result.failed_asset_ids
    session = SkuImageReadings(history=lambda _: [result], digest=app.sku_ocr.originals.digest)
    req = ProductSkuFactsUpdateRequest.model_validate(_payload(product, _change(0, {"width_cm": 16})))
    assert session.for_write(run, req, lambda _: product)[0]["img_0"]["width_cm"] == {16}
    Image.new("RGB", (12, 8), "blue").save(path)
    assert not session.for_write(run, req, lambda _: product)[0]
    path.unlink()
    assert not session.for_write(run, req, lambda _: product)[0]


def test_remote_original_digest_mismatch_must_not_reach_batch_model(monkeypatch):
    app, product, _ = _remote(monkeypatch)
    product["source"]["image_pool"][0]["content_sha256"] = "e" * 64
    product = app.products.save_product(product)
    monkeypatch.setattr("erp_web.runtime_units.image_capabilities._call_image_read_model",
                        lambda **kw: pytest.fail("远程原件摘要不符，不应提交模型"))
    run = AiExecutionContext.create(budget_profile="test", timeout_seconds=60)
    assert _measure(app, product, run, ["img_0"]).failed_asset_ids == ["img_0"]


def _size_chart_product():
    rows = []
    for i, (width, height) in enumerate(((6, 10), (12, 17), (6, 10))):
        rows.append(dict(id=str(i), name=f"款式{i}", source_spec_id=str(i), source_sku_id=f"variant-{i}",
                         source_snapshot=dict(source_spec_id=str(i), package_dimensions={
                             "width_cm": str(width), "height_cm": str(height), "length_cm": str(width),
                         })))
    return dict(product_id="product", updated_at="current", sku_items=rows)


def test_multi_size_chart_matches_by_original_record_and_limits_each_sku():
    from erp_web.runtime_units.sku_image_readings import match_size_labels

    product = _size_chart_product()
    run = AiExecutionContext.create(budget_profile="test", timeout_seconds=60)
    session = SkuImageReadings()
    small, large = {"width_cm": 6, "height_cm": 10}, {"width_cm": 12, "height_cm": 17}
    text = "本体宽高\nSKU_SIZES=" + json.dumps([large, small])
    assert session.note_unbound(run, "product", "chart", text, product=product) == {"0": small, "1": large, "2": small}

    def verify(fields):
        req = ProductSkuFactsUpdateRequest.model_validate(_payload(product, {
            "sku_id": "0", "product_dimensions": fields, "dimension_source": {"kind": "reference"},
            "product_dimension_basis": "详情图 chart 明示本体尺寸",
        }))
        return session.for_write(run, req, lambda _: product)

    verify(small)
    for mismatch in (large, {"weight_kg": 0.01}, {"length_cm": 6}, {**small, "width_cm": 17}):
        with pytest.raises(ValueError, match="SKU_MATCHES"):
            verify(mismatch)
    product["updated_at"] = "later"
    with pytest.raises(ValueError, match="SKU_MATCHES"):
        verify(small)
    rows = product["sku_items"]
    rows[0]["product_dimensions"] = {"height_cm": "9"}
    assert "0" not in match_size_labels(product, text)
    rows[1]["source_spec_id"] = "changed"
    assert not match_size_labels(product, text)
    rows[1]["source_snapshot"] = {}
    rows[1]["package_dimensions"] = large
    assert not match_size_labels(product, text)


@pytest.mark.parametrize("sizes", [
    [{"width_cm": 6}, {"width_cm": 12}],
    [{"width_cm": 6, "height_cm": 10}] * 2,
    [{"width_cm": 6, "height_cm": 10}, {"width_cm": 12, "height_cm": 17, "weight_kg": 1}],
    [{"width_cm": 6, "height_cm": 10}, {"width_cm": 12, "height_cm": 18}],
])
def test_incomplete_or_ambiguous_size_groups_are_not_shared(sizes):
    from erp_web.runtime_units.sku_image_readings import match_size_labels
    assert not match_size_labels(_size_chart_product(), "SKU_SIZES=" + json.dumps(sizes))
