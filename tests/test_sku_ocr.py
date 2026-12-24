"""本机识别仅产生原图证据，SKU 归属和可引用的数值由业务层重新核对。"""
import asyncio
from copy import deepcopy
from decimal import Decimal
from hashlib import sha256
import json

import pytest
from pydantic import ValidationError
from pydantic_ai.messages import ToolReturnPart
from pydantic_ai.models.function import DeltaToolCall, FunctionModel

from erp_web.business_query_composition import build_business_data_catalog
from erp_web.facades.agent_capability_facade import build_global_chat_toolset
from erp_web.facades.business_data_facade import business_query_payload
from erp_web.facades.product_facade import save_sku_ocr_payload
from erp_web.product_model.ocr_candidates import ocr_candidates
from erp_web.schemas.product_facts import DimensionSource, ProductSkuFactsChange
from erp_web.schemas.requests import validate_request_payload
from erp_web.schemas.sku_ocr import OCR_VERSION, OcrReceipts
from erp_web.services.sku_ocr import SkuOcrCache
from tests.ai_code_mode_helpers import business_returns, discovering_tools
from tests.test_business_data import read
from tests.test_native_agent_integration import CONVERSATION, body as chat_body, service
from tests.test_sku_dimension_checks import _change, _payload, _setup


def _line(text, score=0.96):
    return dict(text=text, score=score, poly=[[0, 0], [50, 0], [50, 20], [0, 20]])


def _seed():
    app, _, product = _setup()
    root = app.paths.source_dir
    root.mkdir(parents=True, exist_ok=True)
    for i, asset in enumerate(product["source"]["image_pool"]):
        path = root / f"image-{i}.jpg"
        path.write_bytes(b"same" if i in (0, 2) else bytes([i]))
        asset.update(path=str(path), origin="1688", status="ready", derived_from_id="")
    product = app.products.save_product(product)
    item = dict(sku_id="sku-0", asset_id="img_0", sha256=sha256(b"same").hexdigest(),
                lines=[_line("16 × 16 × 7.5 cm"), _line("重量：约 820 克")])
    return app, product, dict(product_id=product["product_id"], version=OCR_VERSION, items=[item])


def _page(product):
    data, status = business_query_payload("product.sku_ocr", {
        "product_id": [product["product_id"]], "include_urls": ["true"],
    })
    assert status == 200
    return data["rows"]


def test_shared_query_and_cache_are_scoped_to_current_product_images(tmp_path):
    app, product, body = _seed()
    first = _page(product)[0]
    assert first["status"] == "pending" and first["image_url"].startswith("/file?")
    catalog = build_business_data_catalog(app)
    params = {"product_id": product["product_id"], "include_urls": True}
    before = read(catalog, resource="product.sku_ocr", params=params, fields=["image_url"])
    assert all(not row["image_url"] for row in before.data)
    request = validate_request_payload(body, endpoint="/api/products/sku-ocr")
    assert save_sku_ocr_payload(request) == ({"ok": True}, 200)
    rows = _page(product)
    assert [r["status"] for r in rows[:3]] == ["ready", "pending", "ready"]
    assert rows[0]["lines"] == rows[2]["lines"] == body["items"][0]["lines"]
    assert rows[2]["asset_id"] == "img_2" and rows[2]["sku_id"] == "sku-2"
    assert rows[0]["candidates"] == dict(length_cm=16, width_cm=16, height_cm=7.5, weight_kg=0.82)
    result = read(catalog, resource="product.sku_ocr", params=params, fields=["candidates", "lines"], limit=1)
    assert result.data == [dict(candidates=rows[0]["candidates"], lines=rows[0]["lines"])]
    assert app.db.load_product_model(product["product_id"])["updated_at"] == product["updated_at"]
    other = SkuOcrCache(type(app.paths).from_app_dir(tmp_path))
    assert other.rows(product)[0]["status"] == "unavailable"
    same_bytes = tmp_path / "data/images/source/other.jpg"
    same_bytes.parent.mkdir(parents=True, exist_ok=True)
    same_bytes.write_bytes(b"same")
    product["source"]["image_pool"][0]["path"] = str(same_bytes)
    assert other.rows(product)[0]["status"] == "pending"


def test_targeted_ocr_reads_only_selected_files_and_keeps_raw_lines(monkeypatch):
    from erp_web.services import sku_ocr

    app, product, body = _seed()
    lines = [_line("波西米亚 ６寸"), _line("树纹碗 - 深红"), _line("重量：约 820 克"), _line("高7.5厘米", .863)]
    body["items"][0]["lines"] = lines
    assert save_sku_ocr_payload(body)[1] == 200
    hashed = []
    original = sku_ocr.file_content_sha256
    monkeypatch.setattr(sku_ocr, "file_content_sha256", lambda path: hashed.append(path.name) or original(path))
    params = {"product_id": product["product_id"], "sku_ids": ["sku-0"]}
    data, status = business_query_payload("product.sku_ocr", {**params, "product_id": [params["product_id"]]})
    assert status == 200 and hashed == ["image-0.jpg"]
    row, = data["rows"]
    assert row["match_text"] == "波西米亚6寸树纹碗-深红重量:约820克高7.5厘米"
    assert row["lines"] == lines and row["candidates"] == {"weight_kg": .82}
    catalog = build_business_data_catalog(app)
    fields = ["sku_id", "match_text", "candidates"]
    result = read(catalog, resource="product.sku_ocr", params=params, fields=fields)
    assert result.data == [{key: row[key] for key in fields}]
    assert hashed == ["image-0.jpg"] * 2
    assert result.metadata["updated_at"] == data["updated_at"] == product["updated_at"]
    hashed.clear()
    change = {**_change(0, {"weight_kg": .82}),
              "dimension_source": {"kind": "ocr", "asset_id": row["asset_id"], "sha256": row["sha256"]}}
    app.products.update_product_sku_facts(_payload(product, change))
    assert hashed == ["image-0.jpg"]


def test_group_inference_checks_conflicting_ocr_outside_write_scope():
    app, product, body = _seed()
    assert save_sku_ocr_payload(body)[1] == 200
    # 仅提交 1、3 两款，未提交的同规格款 0、2 已有不同净重标注。
    dims = {"weight_kg": .5}
    with pytest.raises(ValueError, match="同组 weight_kg 已知值冲突"):
        app.products.update_product_sku_facts(
            _payload(product, _change(1, dims), _change(3, dims, 1)),
            image_readings={"img_1": {"weight_kg": {Decimal(".5")}}},
        )
    assert app.db.load_product_model(product["product_id"])["updated_at"] == product["updated_at"]


@pytest.mark.parametrize(("resource", "key"), [("product.skus", "id"), ("product.sku_ocr", "sku_id")])
def test_sku_subset_preserves_product_order_and_rejects_invalid_scope(resource, key):
    app, product, _ = _seed()
    catalog = build_business_data_catalog(app)
    params = {"product_id": product["product_id"], "sku_ids": ["sku-2", "sku-0"]}
    result = read(catalog, resource=resource, params=params, fields=[key])
    assert result.total == 2 and result.data == [{key: "sku-0"}, {key: "sku-2"}]
    assert result.metadata["updated_at"] == product["updated_at"]
    for invalid in ([], [""], ["sku-0", "sku-0"], ["sku-0", "unknown"]):
        with pytest.raises(ValueError):
            read(catalog, resource=resource, params={**params, "sku_ids": invalid})


def test_unavailable_or_stale_originals_do_not_reuse_receipts():
    app, product, body = _seed()
    assert save_sku_ocr_payload(body)[1] == 200
    (app.paths.source_dir / "image-0.jpg").write_bytes(b"replacement")
    assert save_sku_ocr_payload(body)[1] == 409
    assert _page(product)[0]["status"] == "pending"
    pool = product["source"]["image_pool"]
    pool[1]["origin"] = "ai"
    pool[2]["derived_from_id"] = "img_0"
    pool[3]["path"] = str(app.paths.cache_dir / "private.jpg")
    pool[4].update(path="", preview_url="", url="https://example.com/4.jpg")
    assert all(r["status"] == "unavailable" for r in app.sku_ocr.rows(product)[1:])
    pool.append(deepcopy(pool[0]))
    assert app.sku_ocr.rows(product)[0]["status"] == "unavailable"


def test_wrong_receipt_rejects_entire_batch_and_empty_results_are_cached():
    app, product, body = _seed()
    item = body["items"][0]
    assert save_sku_ocr_payload({**body, "items": [item, item]})[1] == 400
    assert save_sku_ocr_payload({**body, "version": "other"})[1] == 400
    assert save_sku_ocr_payload({**body, "items": [{**item, "lines": [_line("高7cm", 1.1)]}]})[1] == 400
    wrong = {**item, "sku_id": "sku-1", "sha256": "a" * 64}
    assert save_sku_ocr_payload({**body, "items": [item, wrong]})[1] == 409
    assert _page(product)[0]["status"] == "pending"
    item["lines"] = []
    app.sku_ocr.save(product, OcrReceipts.model_validate(body))
    assert _page(product)[0]["status"] == "empty"


def test_only_exact_sku_asset_hash_and_field_values_can_be_used_as_ocr_evidence():
    app, product, body = _seed()
    assert save_sku_ocr_payload(body)[1] == 200
    source = dict(kind="ocr", asset_id="img_0", sha256=body["items"][0]["sha256"])
    dims = {"length_cm": 16, "weight_kg": 0.82}
    change = {**_change(0, dims), "dimension_source": source}
    with pytest.raises(ValidationError):
        DimensionSource(kind="ocr", asset_id="img_0")
    with pytest.raises(ValidationError, match="实测发货包装"):
        ProductSkuFactsChange.model_validate({**change, "package_dimensions": {"weight_kg": 1.1}})
    for wrong in (dict(sku_id="sku-1"), dict(dimension_source={**source, "sha256": "0" * 64}),
                  dict(product_dimensions={"weight_kg": 820})):
        with pytest.raises(ValueError, match="OCR"):
            app.products.update_product_sku_facts(_payload(product, {**change, **wrong}))
    with pytest.raises(ValueError, match="冲突"):
        app.products.update_product_sku_facts(_payload(product, change),
            image_readings={"img_0": {"length_cm": {Decimal(18)}}})
    with pytest.raises(ValueError, match="不能转引"):
        app.products.update_product_sku_facts(_payload(product, change, _change(1, dims, 0)))
    app.products.update_product_sku_facts(_payload(product, change))
    row = app.db.load_product_model(product["product_id"])["sku_items"][0]
    assert row["package_dimensions"] == product["sku_items"][0]["package_dimensions"]
    fact = row["product_dimension_sources"]["weight_kg"]
    assert fact["kind"] == "ocr" and fact["ocr_version"] == OCR_VERSION and fact["sha256"] == source["sha256"]


def test_independent_reference_cannot_replace_this_skus_ocr_with_another_weight():
    app, product, body = _seed()
    body["items"][0]["lines"] = [_line("重量：约260克")]
    assert save_sku_ocr_payload(body)[1] == 200
    reference = {
        **_change(0, {"weight_kg": 0.5}), "dimension_source": {"kind": "reference"},
        "product_dimension_basis": "规格表标注 500 克",
    }
    unrelated = {**reference, "sku_id": "sku-1"}
    with pytest.raises(ValueError, match="sku-0.*weight_kg.*0.5.*OCR.*0.26.*精读"):
        app.products.update_product_sku_facts(_payload(product, unrelated, reference))
    assert app.db.load_product_model(product["product_id"])["updated_at"] == product["updated_at"]
    # 真实精读可以纠正错误的 OCR。同批没有 OCR 的款式仍然可引用独立资料。
    app.products.update_product_sku_facts(
        _payload(product, unrelated, _change(0, {"weight_kg": 0.28})),
        image_readings={"img_0": {"weight_kg": {Decimal("0.28")}}},
    )
    saved = app.db.load_product_model(product["product_id"])
    assert [r["product_dimension_sources"]["weight_kg"]["kind"] for r in saved["sku_items"][:2]] == [
        "image", "reference",
    ]
    for source in ({"kind": "reference"}, {"kind": "ocr", "asset_id": "img_0", "sha256": body["items"][0]["sha256"]}):
        stale = {**reference, "product_dimensions": {"weight_kg": 0.26}, "dimension_source": source}
        with pytest.raises(ValueError, match="已保存的原图标注冲突"):
            app.products.update_product_sku_facts(_payload(saved, stale))


def test_native_script_keeps_each_skus_weight_across_ocr_pages(tmp_path):
    """83 款逐图识别，回执乱序。特殊款在第二页，不能沿用其他款的多数重量。"""
    app, product, batch = _seed()
    rows, assets, receipts = [], [], []
    expected = {}
    for n in range(83):
        sid, aid = f"sku-{n}", f"img_{n}"
        grams = 260 if n == 62 else 500
        expected[sid] = grams / 1000
        data = f"original-{n}".encode()
        path = app.paths.source_dir / f"image-{n}.jpg"
        path.write_bytes(data)
        asset = product["source"]["image_pool"][0]
        assets.append({**asset, "id": aid, "path": str(path), "url": f"https://example.com/{n}.jpg"})
        template = product["sku_items"][1 if n == 62 else 0]
        rows.append({**template, "id": sid, "image_asset_id": aid})
        receipts.append(dict(sku_id=sid, asset_id=aid, sha256=sha256(data).hexdigest(), lines=[_line(f"重量约{grams}克")]))
    product["sku_items"] = rows
    product["source"]["image_pool"] = assets
    product = app.products.save_product(product)
    receipts.reverse()
    for start in range(0, len(receipts), 12):
        assert save_sku_ocr_payload({**batch, "items": receipts[start:start + 12]})[1] == 200
    script = f"""
pid = {product['product_id']!r}
offset = 0
changes: list[ProductSkuFactsChange] = []
while True:
    page = await business_data_read(
        resource='product.sku_ocr', params={{'product_id': pid}},
        fields=['sku_id', 'asset_id', 'sha256', 'status', 'candidates', 'match_text'], limit=40, offset=offset,
    )
    assert page.get('ok') is not False
    assert page['metadata']['updated_at'] == {product['updated_at']!r}
    for row in page['data']:
        assert row['status'] == 'ready'
        assert row['match_text'] == ('重量约260克' if row['sku_id'] == 'sku-62' else '重量约500克')
        changes.append({{
            'sku_id': row['sku_id'],
            'product_dimensions': {{'weight_kg': row['candidates']['weight_kg']}},
            'product_dimension_basis': '本款单件规格图标注重量',
            'dimension_source': {{'kind': 'ocr', 'asset_id': row['asset_id'], 'sha256': row['sha256']}},
        }})
    nxt = page['next_offset']
    if nxt is None:
        break
    offset = nxt
assert len(changes) == page['total']
saved = await product_sku_facts_update(product_id=pid, expected_updated_at={product['updated_at']!r}, changes=changes)
assert saved.get('ok') is not False
len(changes), saved['changed_count'], len(set(saved['sku_ids']))
"""
    results = []

    @discovering_tools("product_sku_facts_update")
    async def model(messages, info):
        if not any(getattr(p, "tool_name", "") == "run_code" for m in messages for p in m.parts):
            yield {0: DeltaToolCall(name="run_code", tool_call_id="facts", json_args=json.dumps({"code": script}))}
        else:
            results.extend(p.content for p in messages[-1].parts if isinstance(p, ToolReturnPart))
            yield "已核对保存范围。"

    ui = service(tmp_path, FunctionModel(stream_function=model), build_global_chat_toolset(app))
    chunks = []
    asyncio.run(ui.prepare_run(chat_body("核对商品全部规格图的单件重量并写入净重")).stream(chunks.append))
    assert results == [[83, 83, 83]], b"".join(chunks).decode()[-2400:]
    calls = business_returns(ui.chat_service.trusted_history(CONVERSATION))
    assert [p.tool_name for p in calls] == ["business_data_read"] * 3 + ["product_sku_facts_update"]
    rows = app.db.load_product_model(product["product_id"])["sku_items"]
    assert {row["id"]: float(row["product_dimensions"]["weight_kg"]) for row in rows} == expected
    for row in rows:
        fact = row["product_dimension_sources"]["weight_kg"]
        assert fact["asset_id"] == row["image_asset_id"] and fact["source_sku_id"] == row["id"]


def test_candidates_respect_units_ambiguity_and_confidence():
    assert ocr_candidates([_line("约重 260g")]) == {"weight_kg": .26}
    assert ocr_candidates([_line("单品重约 500 克")]) == {"weight_kg": .5}
    assert not ocr_candidates([_line("含盒约重 500 克")])
    assert not ocr_candidates([_line("整箱重量 500 克")])
    assert not ocr_candidates([_line("2 件合计约重 500 克")])
    assert not ocr_candidates([_line("承重约 500 克")])
    assert not ocr_candidates([_line("整套净重 3.7kg")])
    assert not ocr_candidates([_line("砝码"), _line("重量 500g")])
    assert ocr_candidates([_line("直径160毫米"), _line("高7.5厘米"), _line("净重0.82kg")]) == {
        "length_cm": 16, "width_cm": 16, "diameter_cm": 16, "height_cm": 7.5, "weight_kg": .82,
    }
    assert ocr_candidates([_line("直径80mm")]) == {"diameter_cm": 8}
    assert ocr_candidates([_line("厚度3mm"), _line("深度12cm")]) == {"thickness_cm": .3, "depth_cm": 12}
    assert ocr_candidates([_line("刀片厚度3mm"), _line("孔深10mm")]) == {}
    assert ocr_candidates([_line("直径16cm"), _line("高7.5厘米", .863), _line("净重820g")]) == {"weight_kg": .82}
    assert ocr_candidates([_line("包装"), _line("16x16x7.5cm"), _line("重量1kg")]) == {}
    assert ocr_candidates([_line("重量100g-200g"), _line("10-12×16×3cm")]) == {}
    assert ocr_candidates([_line("16x16x7.5"), _line("820g")]) == {}
    assert ocr_candidates([_line("16x16x7.5cm"), _line("高6cm"), _line("净重1kg"), _line("重量820克")]) == {}


def test_partial_ocr_edges_require_a_standalone_unambiguous_label():
    assert ocr_candidates([_line("宽：125mm"), _line("长 20厘米")]) == {"width_cm": 12.5, "length_cm": 20}
    assert not ocr_candidates([_line("把手宽 5cm")])
    assert not ocr_candidates([_line("升降范围"), _line("高 30cm")])
    assert not ocr_candidates([_line("宽6cm"), _line("宽7cm")])
    assert not ocr_candidates([_line("工具箱"), _line("长 20cm")])


def test_consecutive_dimension_labels_ignore_volume_and_reject_part_or_unclear_text():
    assert ocr_candidates([_line("高15cm 宽 85mm 容量：0.4L")]) == {"height_cm": 15, "width_cm": 8.5}
    assert ocr_candidates([_line("宽：9厘米、高约12厘米，容量350毫升")]) == {"width_cm": 9, "height_cm": 12}
    for text in ("把手宽4cm高9cm", "宽7cm 高9cm（内胆）", "宽7cm高9cm容量300ml-450ml",
                 "高8cm 宽7cm 高9cm", "包装宽7cm高9cm", "宽7cm高9cm 350g"):
        assert not ocr_candidates([_line(text)])
    assert not ocr_candidates([_line("宽7cm 高9cm 容量300ml", score=0.7)])
