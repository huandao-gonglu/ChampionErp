"""离线导出：官方模板结构、源身份、字段事实与生成前的并发校验。"""
import base64
import io
import json
import zipfile
from types import SimpleNamespace
from xml.etree import ElementTree as ET

import pytest

from erp_web.context import get_context
from erp_web.schemas.online_products import OnlineListing, PriceScope
from erp_web.services.online_ozon_export import OnlineOzonExportService
from erp_web.services.ozon_category_template import MAIN, OzonCategoryTemplate
from erp_web.stores.online_product_store import OnlineConflict, OnlineProductStore


def template_bytes(*, category="43429543", category_name="圣诞装饰品", type_id="95421", currency="CNY", populated=False, changed_required=False, type_options=None, default_type=None, brand_values=None, oversized=False, no_brand="无品牌"):
    names = {"list_name": "模板", "offer_id": "货号", "name": "商品名称", "price": "非促销最高价格，CNY",
             "barcode": "条形码（序列号/EAN）", "weight": "毛重，克", "width": "包装宽度，毫米",
             "height": "包装高度，毫米", "depth": "包装长度，毫米", "picture": "主图链接",
             "pictures": "附加图片链接", "desc_type": "类型", "review_promo": "加速评价收集", "promotion_no": "否", "no_brand": no_brand}
    info = {"name": category_name, "additional_column_by_name": names,
            "attributes": {"85": {"Name": "品牌", "IsRequired": True, "IsOversized": oversized,
                                   "LookupData": {"Values": {str(i): {"Value": value} for i, value in enumerate(brand_values or [])}}},
                           "9048": {"Name": "型号名称（针对合并为一张商品卡片）", "IsRequired": True},
                           "8229": {"IsRequired": True, "LookupData": {"Values": {type_id: {"ID": int(type_id), "Value": category_name}}}}}}
    if type_options is not None:
        info["attributes"]["8229"]["LookupData"]["Values"] = {str(i): {"ID": i, "Value": value} for i, value in enumerate(type_options)}
    if changed_required:
        info["attributes"]["123"] = {"Name": "套装件数", "IsRequired": True, "Type": "Integer"}
    encoded = base64.b64encode(json.dumps(info, ensure_ascii=False).encode()).decode()
    def sheet(rows, *, main=False):
        root = ET.Element("worksheet", {"xmlns": MAIN})
        if main: ET.SubElement(root, "dimension", {"ref": "A1:AU100"})
        data = ET.SubElement(root, "sheetData")
        for index, values in enumerate(rows, 1):
            row = ET.SubElement(data, "row", {"r": str(index)})
            for column, value in values.items():
                cell = ET.SubElement(row, "c", {"r": f"{column}{index}", "s": "1", "t": "inlineStr"})
                ET.SubElement(ET.SubElement(cell, "is"), "t").text = value
        if main:
            ET.SubElement(root, "autoFilter", {"ref": "A4:AU5"})
            rules = ET.SubElement(root, "dataValidations", {"count": "1"})
            rule = ET.SubElement(rules, "dataValidation", {"sqref": "F5:F500002", "type": "list"})
            ET.SubElement(rule, "formula1").text = "name5"
        return ET.tostring(root)
    headers = {"A": "№", "B": names["offer_id"]+"*", "C": names["name"], "D": names["price"]+"*",
               "F": names["review_promo"], "G": "SKU", "H": names["barcode"], "J": names["weight"]+"*",
               "K": names["width"]+"*", "L": names["height"]+"*", "M": names["depth"]+"*", "N": names["picture"]+"*",
               "O": names["pictures"], "Q": "品牌*", "R": "型号名称（针对合并为一张商品卡片）*", "S": "长度，厘米",
               "U": "颜色名称", "W": names["desc_type"]+"*", "AT": "材料*" if changed_required else "材料", "AU": "套装件数" if changed_required else "缺点"}
    if category_name == "海绵":
        # 海绵模板在促销列后多一列，实际品牌、型号及条码等字段均随之右移。
        shifted = {"G": "H", "H": "I", "J": "K", "K": "L", "L": "M", "M": "N",
                   "N": "O", "O": "P", "Q": "R", "R": "S", "U": "T"}
        headers = {shifted.get(column, column): value for column, value in headers.items() if column != "S"}
        headers["G"] = "收集首批评价"
    configs = [{"A": key, "B": value} for key, value in {
        "CURRENCY": currency, "DESCRIPTION_CATEGORY_ID": category, "PRODUCTS_FIRST_DATA_ROW_INDEX": "5", "PRODUCTS_TITLE_ROW_INDEX": "2"}.items()]
    parts = {"xl/workbook.xml": f'<workbook xmlns="{MAIN}" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="模板" sheetId="1" r:id="r1"/><sheet name="configs" sheetId="2" r:id="r2" state="hidden"/><sheet name="info" sheetId="3" r:id="r3" state="hidden"/><sheet name="validation" sheetId="4" r:id="r4" state="hidden"/></sheets><definedNames><definedName name="name5">validation!$F$1:$F$3</definedName><definedName localSheetId="0" name="_xlnm._FilterDatabase">模板!$A$4:$AU$5</definedName></definedNames></workbook>'.encode(),
             "xl/_rels/workbook.xml.rels": b'<Relationships>'+b''.join(f'<Relationship Id="r{i}" Target="worksheets/sheet{i}.xml"/>'.encode() for i in range(1, 5))+b'</Relationships>',
             "xl/worksheets/sheet1.xml": sheet([{"B": "官方说明"}, headers, {"B": "必填字段"}, {"B": "填写帮助"}, {"B": "", "D": "", "F": "Да", "W": category_name if default_type is None else default_type, **({"B": "已有商品"} if populated else {})}], main=True),
             "xl/worksheets/sheet2.xml": sheet(configs),
             "xl/worksheets/sheet3.xml": sheet([{"A": encoded[:80], "B": encoded[80:]}]),
             "xl/worksheets/sheet4.xml": sheet([{"F": ""}, {"F": "是"}, {"F": "否"}]),
             "xl/styles.xml": b'<styleSheet xmlns="'+MAIN.encode()+b'"/>',
             "[Content_Types].xml": b'<Types/>'}
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in parts.items(): archive.writestr(name, content)
    return output.getvalue()


@pytest.fixture
def exporter():
    store = OnlineProductStore(get_context().db)
    for index in range(2):
        row = OnlineListing(id=f"listing-{index}", platform="yandex", account_id="business:campaign", remote_id=f"SELL-{index}",
            model="business_offer", seller_sku=f"SELL-{index}", title="Новогодняя подвеска DIY 20×20 см", sale_state="active",
            prices=[PriceScope(id="business", label="账号基础价", kind="base_price", amount="37.00", currency="CNY")],
            content={"attributes": [{"parameterId": 23679910, "unitId": 8, "value": "25"},
                                    {"parameterId": 14805336, "unitId": 8, "value": "25"}, {"parameterId": 14871214, "value": "EE031"}]},
            snapshot={"offer": {"vendor": "诚实", "groupId": "圣诞组合", "barcodes": ["0012345678905"] if index else [],
                "weightDimensions": {"length": 26, "width": 26, "height": 2, "weight": 0.1801},
                "mediaFiles": {"pictures": [{"url": "https://origin.example.com/image.jpg", "marketUrl": "https://images.yandex.example/image.jpg", "uploadState": "UPLOADED"},
                                           {"url": "https://images.example.com/failed.jpg", "uploadState": "FAILED"}]}}})
        store.save(row)
    service = OnlineOzonExportService(store, lambda: "business:campaign")
    body = {"account_id": "business:campaign", "listing_ids": ["listing-0", "listing-1"], "template_name": "圣诞装饰品.xlsx", "template_base64": base64.b64encode(template_bytes()).decode()}
    return service, body


def read_cells(data):
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        root = ET.fromstring(archive.read("xl/worksheets/sheet1.xml"))
        return {c.get("r"): "".join(c.itertext()) for c in root.findall("{*}sheetData/{*}row/{*}c")}, archive.read("xl/workbook.xml")


def test_selected_single_and_multiple_export_preserve_official_contract_and_sources(exporter, monkeypatch):
    service, body = exporter
    originals = [service.store.get(i).model_dump() for i in body["listing_ids"]]
    # 任何网络或业务写入都不应成为导出的依赖。
    monkeypatch.setattr(service.store, "save", lambda *_a, **_k: pytest.fail("导出不应写回快照"))
    monkeypatch.setattr("urllib.request.urlopen", lambda *_a, **_k: pytest.fail("导出不应访问网络"))
    preview = service.preview(body)
    assert preview["summary"] == {"total": 2, "ready": 2, "missing": 0, "barcode_missing": 1, "title_changed": 2}
    result = service.download({**body, "preview_fingerprint": preview["preview_fingerprint"]})
    data = base64.b64decode(result["file_base64"])
    cells, workbook = read_cells(data)
    assert cells["B5"] == "SELL-0" and cells["B6"] == "SELL-1"
    assert cells["C5"] == "Новогодняя подвеска DIY 25×25 см"
    assert cells["D5"] == "37" and cells["J5"] == "181" and cells["K5"] == "260"
    assert cells["F5"] == cells["F6"] == "否"
    assert cells["R5"] == cells["R6"] == originals[0]["title"]
    assert "G5" not in cells and "H5" not in cells and cells["H6"] == "0012345678905"
    assert cells["N5"] == "https://images.yandex.example/image.jpg" and "O5" not in cells
    assert "$AU$6".encode() in workbook
    with zipfile.ZipFile(io.BytesIO(data)) as result_zip, zipfile.ZipFile(io.BytesIO(template_bytes())) as original:
        for name in original.namelist():
            if name not in {"xl/workbook.xml", "xl/worksheets/sheet1.xml"}:
                assert result_zip.read(name) == original.read(name)
        root = ET.fromstring(result_zip.read("xl/worksheets/sheet1.xml"))
        assert root.find("{*}autoFilter").get("ref") == "A4:AU6"
        assert root.find("{*}dataValidations/{*}dataValidation/{*}formula1").text == "name5"
        assert root.find('{*}sheetData/{*}row[@r="5"]/{*}c[@r="B5"]').get("s") == "1"
    single = {**body, "listing_ids": ["listing-1"]}
    p = service.preview(single)
    one = service.download({**single, "preview_fingerprint": p["preview_fingerprint"]})
    one_cells, _ = read_cells(base64.b64decode(one["file_base64"]))
    assert one_cells["B5"] == "SELL-1" and "B6" not in one_cells
    assert one_cells["R5"] == cells["R5"]
    assert [service.store.get(i).model_dump() for i in body["listing_ids"]] == originals


def test_sponge_template_uses_its_columns_type_and_original_titles(exporter):
    service, body = exporter
    row = service.store.get("listing-0")
    row.title = "Губка для посуды 20×20 см"
    row.snapshot["offer"]["groupId"] = "Sponge"
    service.store.save(row)
    body.update(listing_ids=[row.id], template_base64=base64.b64encode(template_bytes(
        category="17030271", category_name="海绵", type_id="96009")).decode())
    preview = service.preview(body)
    assert preview["template"]["category"] == "海绵"
    assert preview["summary"]["ready"] == 1 and not preview["rows"][0]["title_changed"]
    assert preview["rows"][0]["fields"]["type"] == "海绵"
    result = service.download({**body, "preview_fingerprint": preview["preview_fingerprint"]})
    assert result["filename"].startswith("Ozon_海绵_1个SKU_")
    cells, _ = read_cells(base64.b64decode(result["file_base64"]))
    assert (cells["C5"], cells["R5"], cells["S5"], cells["W5"]) == (row.title, "诚实", "Sponge", "海绵")
    assert cells["K5"] == "181" and cells["F5"] == "否"
    assert not {"G5", "H5", "T5"} & cells.keys()


def test_new_category_with_extra_fields_and_multiple_types(exporter):
    service, body = exporter
    body.update(listing_ids=["listing-0"], template_base64=base64.b64encode(template_bytes(
        category="888", category_name="餐具", type_options=["汤勺", "餐叉"],
        default_type="", changed_required=True)).decode())
    preview = service.preview(body)
    assert preview["template"]["extra_fields"] == {"AT": "材料", "AU": "套装件数", "type": "类型"}
    assert preview["template"]["type_options"] == ["汤勺", "餐叉"]
    assert {"缺少材料", "缺少套装件数", "缺少类型"} <= set(preview["rows"][0]["errors"])
    with pytest.raises(ValueError, match="必填"):
        service.download({**body, "preview_fingerprint": preview["preview_fingerprint"]})
    extra = {"AT": "钢", "AU": "1.5", "type": "其他"}
    body["overrides"] = {"listing-0": {"template_fields": extra}}
    assert {"套装件数须为整数", "请选择模板字典中的商品类型"} <= set(service.preview(body)["rows"][0]["errors"])
    extra.update(AU="2", type="餐叉")
    preview = service.preview(body)
    assert preview["summary"]["ready"] == 1
    result = service.download({**body, "preview_fingerprint": preview["preview_fingerprint"]})
    cells, _ = read_cells(base64.b64decode(result["file_base64"]))
    assert (cells["AT5"], cells["AU5"], cells["W5"]) == ("钢", "2", "餐叉")
    extra["B"] = "错误货号"
    with pytest.raises(ValueError, match="当前模板"):
        service.preview(body)


@pytest.mark.parametrize("choices,default,expected", [
    (["茶杯", "马克杯"], "马克杯", "马克杯"), (["马克杯"], "", "马克杯"),
    (["茶杯", "马克杯"], "无效", ""), ([], "", "")])
def test_product_type_comes_from_template_not_category(choices, default, expected):
    template = OzonCategoryTemplate(template_bytes(category="998", category_name="杯具",
        type_options=choices, default_type=default))
    assert template.product_type == expected


@pytest.mark.parametrize("kwargs,message", [({"currency": "RUB"}, "CNY"), ({"populated": True}, "空白")])
def test_rejects_incompatible_or_populated_templates(kwargs, message):
    with pytest.raises(ValueError, match=message): OzonCategoryTemplate(template_bytes(**kwargs))


@pytest.mark.parametrize("sale_state", ["unknown", "paused", "active"])
def test_list_snapshot_exports_by_template_fields_without_opening_details(exporter, sale_state):
    service, body = exporter
    body["template_base64"] = base64.b64encode(template_bytes(
        category="17030271", category_name="海绵", type_id="96009")).decode()
    for listing_id in body["listing_ids"]:
        listing = service.store.get(listing_id)
        listing.details_state, listing.sale_state = "unloaded", sale_state
        listing.title = "Губка для посуды"
        service.store.save(listing)
    preview = service.preview(body)
    assert preview["summary"]["ready"] == 2
    result = service.download({**body, "preview_fingerprint": preview["preview_fingerprint"]})
    cells, _ = read_cells(base64.b64decode(result["file_base64"]))
    assert cells["S5"] == cells["S6"] == "Губка для посуды"
    assert cells["W5"] == "海绵"
    listing.snapshot["offer"]["weightDimensions"].pop("weight")
    service.store.save(listing)
    assert "缺少毛重" in service.preview(body)["rows"][1]["errors"]


@pytest.mark.parametrize("state,message", [("pending", "正在同步"), ("failed", "读取失败")])
def test_unavailable_basic_data_still_blocks_export(exporter, state, message):
    service, body = exporter
    listing = service.store.get(body["listing_ids"][0])
    listing.details_state = state
    service.store.save(listing)
    preview = service.preview(body)
    assert any(message in error for error in preview["rows"][0]["errors"])
    with pytest.raises(ValueError, match="必填资料"):
        service.download({**body, "preview_fingerprint": preview["preview_fingerprint"]})


def test_explicit_edits_are_export_only_and_missing_values_block_generation(exporter):
    service, body = exporter
    original = service.store.get("listing-0").model_dump()
    missing = {**body, "overrides": {"listing-0": {"price": "", "brand": ""}}}
    p = service.preview(missing)
    assert p["summary"]["missing"] == 1 and "缺少价格" in p["rows"][0]["errors"]
    with pytest.raises(ValueError, match="必填资料"): service.download({**missing, "preview_fingerprint": p["preview_fingerprint"]})
    corrected = {**body, "overrides": {"listing-0": {"title": '=HYPERLINK("恶意")', "price": "39.50", "barcode": "000123"}}}
    p = service.preview(corrected)
    data = base64.b64decode(service.download({**corrected, "preview_fingerprint": p["preview_fingerprint"]})["file_base64"])
    cells, _ = read_cells(data)
    assert cells["C5"] == '=HYPERLINK("恶意")' and cells["D5"] == "39.5" and cells["H5"] == "000123"
    with zipfile.ZipFile(io.BytesIO(data)) as archive: assert b"<f>" not in archive.read("xl/worksheets/sheet1.xml")
    assert service.store.get("listing-0").model_dump() == original


@pytest.mark.parametrize("changes", [{"weight_g": "NaN"}, {"width_mm": "1.5"}, {"price": "0"}, {"price": "1e99999"}, {"title": "坏\x00名称"}])
def test_invalid_values_cannot_be_exported(exporter, changes):
    service, body = exporter
    preview = service.preview({**body, "overrides": {"listing-0": changes}})
    assert preview["rows"][0]["errors"] and preview["summary"]["missing"] == 1


def test_snapshot_package_change_and_account_switch_require_review(exporter):
    service, body = exporter
    p = service.preview(body)
    current = service.store.get("listing-0")
    current.snapshot["offer"]["weightDimensions"]["weight"] = 0.32
    service.store.save(current)
    with pytest.raises(OnlineConflict, match="已变化"): service.download({**body, "preview_fingerprint": p["preview_fingerprint"]})
    service.current_account = lambda: "another:shop"
    with pytest.raises(OnlineConflict, match="店铺已切换"): service.preview(body)


def test_currency_category_and_image_problems_are_visible_before_export(exporter):
    service, body = exporter
    row = service.store.get("listing-0")
    row.prices[0].currency = "USD"
    row.title = "普通手机支架"
    row.snapshot["offer"]["groupId"] = "普通商品"
    row.snapshot["offer"]["mediaFiles"]["pictures"][0]["uploadState"] = "FAILED"
    service.store.save(row)
    preview = service.preview(body)
    errors = preview["rows"][0]["errors"]
    assert any("币种" in message for message in errors) and any("类目" in message for message in preview["rows"][0]["warnings"]) and "缺少主图" in errors


def test_rejects_wrong_platform_other_account_and_unselected_overrides(exporter):
    service, body = exporter
    with pytest.raises(ValueError): service.preview({**body, "listing_ids": ["listing-0", "listing-0"]})
    with pytest.raises(ValueError, match="本次选中"): service.preview({**body, "overrides": {"unknown": {"price": "1"}}})
    for field, value in (("platform", "ozon"), ("account_id", "other")):
        row = service.store.get("listing-0"); setattr(row, field, value); service.store.save(row)
        with pytest.raises(ValueError, match="当前 Yandex"): service.preview(body)


def test_route_validates_body_and_returns_download_or_conflict(exporter, monkeypatch):
    from erp_web.facades import online_product_facade
    from erp_web.http_route_units.online_product_routes import POST_HANDLERS
    service, body = exporter
    monkeypatch.setattr(online_product_facade, "get_context", lambda: SimpleNamespace(online_products=SimpleNamespace(ozon_export=service)))
    responses = []
    handler = SimpleNamespace(path="/api/online-products/ozon-export/preview", read_body=lambda: body, send_json=lambda data, status: responses.append((data, status)))
    POST_HANDLERS[handler.path](handler)
    preview, status = responses[-1]
    assert status == 200
    handler.path = "/api/online-products/ozon-export/download"
    handler.read_body = lambda: {**body, "preview_fingerprint": preview["preview_fingerprint"]}
    POST_HANDLERS[handler.path](handler)
    assert responses[-1][1] == 200 and responses[-1][0]["filename"].endswith(".xlsx")
    handler.read_body = lambda: {**body, "preview_fingerprint": "stale"}
    POST_HANDLERS[handler.path](handler)
    assert responses[-1][1] == 409


@pytest.mark.parametrize("data", [b"not a zip", b"PK", b"", b"{\"not\":\"a workbook\"}"])
def test_invalid_upload_is_a_validation_error(data):
    with pytest.raises(ValueError): OzonCategoryTemplate(data)


@pytest.mark.parametrize("brand", ["其他", "无品牌", "Без бренда", " Нет бренда "])
def test_no_brand_uses_template_value_without_changing_yandex(exporter, brand):
    service, body = exporter
    row = service.store.get("listing-0")
    row.snapshot["offer"]["vendor"] = brand
    service.store.save(row)
    body["template_base64"] = base64.b64encode(template_bytes(no_brand="Нет бренда")).decode()
    preview = service.preview(body)
    assert preview["rows"][0]["fields"]["brand"] == "Нет бренда"
    data = service.download({**body, "preview_fingerprint": preview["preview_fingerprint"]})
    cells, _ = read_cells(base64.b64decode(data["file_base64"]))
    assert cells["Q5"] == "Нет бренда"
    assert service.store.get("listing-0").snapshot["offer"]["vendor"] == brand


def test_unknown_brand_is_blocked_only_with_complete_dictionary(exporter):
    service, body = exporter
    body["overrides"] = {"listing-0": {"brand": "Acme"}, "listing-1": {"brand": "其他"}}
    for values, oversized, blocked in [(["Acme"], False, False), (["Another"], False, True),
                                       ([], False, False), (["Another"], True, False)]:
        body["template_base64"] = base64.b64encode(template_bytes(brand_values=values, oversized=oversized)).decode()
        p = service.preview(body)
        assert p["rows"][0]["fields"]["brand"] == "Acme"
        assert bool(p["rows"][0]["errors"]) is blocked
        assert p["rows"][1]["fields"]["brand"] == "无品牌"
        if blocked:
            with pytest.raises(ValueError, match="必填资料"):
                service.download({**body, "preview_fingerprint": p["preview_fingerprint"]})
        elif "Acme" not in values:
            assert any("未包含完整品牌字典" in message for message in p["rows"][0]["warnings"])


def test_registered_brand_is_not_replaced_by_no_brand(exporter):
    service, body = exporter
    body["template_base64"] = base64.b64encode(template_bytes(brand_values=["其他"])).decode()
    body["overrides"] = {"listing-0": {"brand": "其他"}}
    assert service.preview(body)["rows"][0]["fields"]["brand"] == "其他"


def test_chinese_model_override_and_long_model_cannot_be_downloaded(exporter):
    service, body = exporter
    for model in ("圣诞组合", "模型\U00020000", "Я" * 256):
        # 超长覆盖值由请求 Schema 拒绝；中文在预览中逐行报告。
        edited = {**body, "overrides": {"listing-0": {"model": model}}}
        if len(model) > 255:
            with pytest.raises(ValueError): service.preview(edited)
            continue
        p = service.preview(edited)
        assert any("型号名称含中文" in message for message in p["rows"][0]["errors"])
        with pytest.raises(ValueError, match="必填资料"):
            service.download({**edited, "preview_fingerprint": p["preview_fingerprint"]})
    edited = {**body, "overrides": {key: {"model": "Сова"} for key in body["listing_ids"]}}
    p = service.preview(edited)
    cells, _ = read_cells(base64.b64decode(service.download({**edited, "preview_fingerprint": p["preview_fingerprint"]})["file_base64"]))
    assert cells["R5"] == cells["R6"] == "Сова"


@pytest.mark.parametrize("title,state", [("Другая новогодняя подвеска", "ready"), ("圣诞装饰", "ready"),
                                        ("", "ready"), ("Новогодняя подвеска DIY 20×20 см", "pending")])
def test_unselected_group_members_prevent_unsafe_title_fallback(exporter, title, state):
    service, body = exporter
    row = service.store.get("listing-1")
    row.title, row.details_state = title, state
    service.store.save(row)
    body["listing_ids"] = ["listing-0"]
    p = service.preview(body)
    assert p["summary"]["missing"] == 1
    assert any("型号名称含中文" in message for message in p["rows"][0]["errors"])


def test_different_groups_with_same_title_are_not_merged(exporter):
    service, body = exporter
    row = service.store.get("listing-1")
    row.snapshot["offer"]["groupId"] = "另一圣诞组合"
    service.store.save(row)
    p = service.preview(body)
    assert p["summary"]["missing"] == 2
    assert p["rows"][0]["fields"]["model"] != p["rows"][1]["fields"]["model"]


@pytest.mark.parametrize("group", ["Новогодняя сова", "MODEL-001", ""])
def test_valid_source_models_and_ungrouped_skus_are_preserved(exporter, group):
    service, body = exporter
    for listing_id in body["listing_ids"]:
        row = service.store.get(listing_id)
        row.snapshot["offer"]["groupId"] = group
        service.store.save(row)
    p = service.preview(body)
    assert p["summary"]["missing"] == 0
    assert [row["fields"]["model"] for row in p["rows"]] == [group or f"SELL-{i}" for i in range(2)]


def test_unselected_group_title_change_invalidates_preview(exporter):
    service, body = exporter
    body["listing_ids"] = ["listing-0"]
    p = service.preview(body)
    row = service.store.get("listing-1")
    row.title = "Другая новогодняя подвеска"
    service.store.save(row)
    with pytest.raises(OnlineConflict, match="已变化"):
        service.download({**body, "preview_fingerprint": p["preview_fingerprint"]})


def _bundled_ogl_snapshot():
    from pathlib import Path
    return json.loads((Path(__file__).resolve().parents[1] / "erp_web/international_shipping/ogl_20260824.json").read_text(encoding="utf-8"))


def _save_published_yandex_product(context, *, product_id="prod-recalc", offer_id="SELL-0", cost_cny="12.00", domestic_freight_cny="2", packaging_cost_cny="1"):
    draft_id = f"draft-{product_id}"
    pub_state = {"offer_id": offer_id, "business_id": "business", "campaign_id": "campaign"}
    draft = {
        "draft_id": draft_id,
        "platform": "yandex",
        "site": "global",
        "title": "Новогодняя подвеска",
        "target_sites": [{"platform": "yandex", "site": "global"}],
        "pricing": {"common": {"domestic_freight_cny": domestic_freight_cny, "packaging_cost_cny": packaging_cost_cny}},
        "sku_items": [{
            "sku_id": "sku-1",
            "sku": offer_id,
            "selected": True,
            "publications": {"yandex:global": {"status": "published", "result": pub_state}},
        }],
    }
    saved = context.products.save_product({
        "product_id": product_id,
        "name": "圣诞装饰品",
        "sku_items": [{"id": "sku-1", "name": "规格 1", "cost_cny": cost_cny, "active": True}],
        "drafts": {"yandex": draft},
    })
    context.products.save_sku_publication(draft_id, "sku-1", "yandex:global", {"status": "published", "result": pub_state})
    return saved["product_id"]


def test_recalculate_zero_negative_and_positive_margins_with_local_cost_and_ogl(exporter):
    from decimal import Decimal
    from erp_web.services.ozon_export_pricing import OzonExportPricingEngine

    service, body = exporter
    context = get_context()
    _save_published_yandex_product(context, offer_id="SELL-0", cost_cny="12.00", domestic_freight_cny="2", packaging_cost_cny="1")
    engine = OzonExportPricingEngine(
        db=context.db,
        ogl_snapshot_loader=_bundled_ogl_snapshot,
        rub_cny_rate_loader=lambda _cfg: Decimal("12.5"),
        ozon_category_lookup=lambda _t, _d: None,
    )
    service.pricing_engine = engine
    single = {
        **body,
        "listing_ids": ["listing-0"],
        "pricing": {
            "mode": "recalculate",
            "target_margin_percent": "0",
            "commission_percent": "19",
        },
    }
    p_zero = service.preview(single)
    assert p_zero["summary"]["missing"] == 0
    assert p_zero["pricing"]["mode"] == "recalculate"
    assert p_zero["pricing"]["matched_local_cost"] == 1
    assert p_zero["pricing"]["commission_status"] == "manual"
    row_zero = p_zero["rows"][0]
    rp_zero = row_zero["pricing"]
    assert rp_zero["status"] == "calculated"
    assert rp_zero["cost_cny"] == "12.00"
    assert rp_zero["cost_source"] == "local"
    assert rp_zero["source_price_cny"] == "37"
    assert rp_zero["ogl_group"] == "Extra Small"
    assert Decimal(rp_zero["shipping_cny"]) > 0
    assert Decimal(rp_zero["electronic_fee_cny"]) > 0
    assert Decimal("0") <= Decimal(rp_zero["profit_cny"]) < Decimal("0.05")
    assert rp_zero["is_loss"] is False
    price_zero = Decimal(row_zero["fields"]["price"])
    assert price_zero != Decimal("37")

    # 下载生成的文件写入重算后的 0 利润价，不改动 Yandex 快照。
    downloaded = service.download({**single, "preview_fingerprint": p_zero["preview_fingerprint"]})
    cells, _ = read_cells(base64.b64decode(downloaded["file_base64"]))
    assert Decimal(cells["D5"]) == price_zero
    assert service.store.get("listing-0").prices[0].amount == "37.00"

    # 负利润（-5% 冲单）：价格更低，提示亏损但不阻断生成。
    neg = {**single, "pricing": {**single["pricing"], "target_margin_percent": "-5"}}
    p_neg = service.preview(neg)
    assert p_neg["summary"]["missing"] == 0
    assert p_neg["pricing"]["loss_count"] == 1
    row_neg = p_neg["rows"][0]
    assert Decimal(row_neg["fields"]["price"]) < price_zero
    assert row_neg["pricing"]["is_loss"] is True
    assert Decimal(row_neg["pricing"]["profit_cny"]) < 0
    assert any("预计亏损" in w for w in row_neg["warnings"])
    neg_dl = service.download({**neg, "preview_fingerprint": p_neg["preview_fingerprint"]})
    neg_cells, _ = read_cells(base64.b64decode(neg_dl["file_base64"]))
    assert Decimal(neg_cells["D5"]) == Decimal(row_neg["fields"]["price"])

    # 正利润（15%）：价格更高且利润率达标。
    pos = {**single, "pricing": {**single["pricing"], "target_margin_percent": "15"}}
    p_pos = service.preview(pos)
    assert Decimal(p_pos["rows"][0]["fields"]["price"]) > price_zero
    assert Decimal(p_pos["rows"][0]["pricing"]["margin_percent"]) >= Decimal("14.99")


def test_recalculate_auto_official_commission_and_manual_fallback(exporter):
    from decimal import Decimal
    from erp_web.services.ozon_export_pricing import OzonExportPricingEngine

    service, body = exporter
    context = get_context()
    _save_published_yandex_product(context, offer_id="SELL-0", cost_cny="15.00")

    # 场景 1：无本地类目缓存（Ozon API 不可用）→ 不崩溃，提示手填佣金率。
    service.pricing_engine = OzonExportPricingEngine(
        db=context.db,
        ogl_snapshot_loader=_bundled_ogl_snapshot,
        rub_cny_rate_loader=lambda _cfg: Decimal("12.5"),
        ozon_category_lookup=lambda _t, _d: None,
    )
    req = {**body, "listing_ids": ["listing-0"], "pricing": {"mode": "recalculate", "target_margin_percent": "0"}}
    p_missing = service.preview(req)
    assert p_missing["pricing"]["commission_status"] == "manual_required"
    assert p_missing["summary"]["missing"] == 1
    assert any("佣金率" in err for err in p_missing["rows"][0]["errors"])
    assert "缺少价格" not in p_missing["rows"][0]["errors"]
    with pytest.raises(ValueError, match="必填资料"):
        service.download({**req, "preview_fingerprint": p_missing["preview_fingerprint"]})

    # 场景 2：命中本地 SQLite 类目缓存 + 官方公开佣金表（零 Ozon Seller API 请求）→ 自动按卢布价格档匹配。
    class StubTariffs:
        def __init__(self):
            self.bands = [
                ("L", Decimal("0"), Decimal("300")),
                ("M", Decimal("300.01"), None),
            ]

        def _load(self):
            return None

        def quote(self, _cat, _brand, rub_price):
            rate = Decimal("0.14") if rub_price <= Decimal("300") else Decimal("0.20")
            return rate, {"source": "official_tariff"}

    service.pricing_engine = OzonExportPricingEngine(
        db=context.db,
        ogl_snapshot_loader=_bundled_ogl_snapshot,
        rub_cny_rate_loader=lambda _cfg: Decimal("12.5"),
        ozon_category_lookup=lambda type_id, desc_id: (
            {"type_id": type_id, "description_category_id": desc_id, "name_original": "Елочное украшение", "path_original": ["Дом", "Декор", "Елочное украшение"]}
            if type_id == "95421" and desc_id == "43429543" else None
        ),
        commission_tariffs_factory=StubTariffs,
    )
    p_auto = service.preview(req)
    assert p_auto["summary"]["missing"] == 0
    assert p_auto["pricing"]["commission_status"] == "official"
    assert p_auto["rows"][0]["pricing"]["commission_source"] == "official"
    # 售价约 30+ CNY (> 300 RUB)，应自动命中 20% 档位。
    assert p_auto["rows"][0]["pricing"]["commission_percent"] == "20.00"


def test_recalculate_missing_local_cost_overrides_non_cny_and_fingerprint(exporter):
    from decimal import Decimal
    from erp_web.services.ozon_export_pricing import OzonExportPricingEngine

    service, body = exporter
    context = get_context()
    # listing-1 没有任何本地草稿关联，且 Yandex 原价为 RUB。
    row1 = service.store.get("listing-1")
    row1.prices[0].currency = "RUB"
    row1.prices[0].amount = "599"
    service.store.save(row1)

    service.pricing_engine = OzonExportPricingEngine(
        db=context.db,
        ogl_snapshot_loader=_bundled_ogl_snapshot,
        rub_cny_rate_loader=lambda _cfg: Decimal("12.5"),
        ozon_category_lookup=lambda _t, _d: None,
    )
    base_req = {
        **body,
        "listing_ids": ["listing-1"],
        "pricing": {"mode": "recalculate", "target_margin_percent": "0", "commission_percent": "18"},
    }
    p_no_cost = service.preview(base_req)
    assert p_no_cost["pricing"]["missing_local_cost"] == 1
    assert any("未找到本地采购成本" in err for err in p_no_cost["rows"][0]["errors"])
    assert not any("币种" in err for err in p_no_cost["rows"][0]["errors"])

    # 手填单品采购成本 → 自动算出 Ozon CNY 价格，并可下载。
    with_cost = {**base_req, "overrides": {"listing-1": {"cost_cny": "10.00"}}}
    p_cost = service.preview(with_cost)
    assert p_cost["summary"]["missing"] == 0
    assert p_cost["rows"][0]["pricing"]["cost_source"] == "override"
    assert Decimal(p_cost["rows"][0]["fields"]["price"]) > Decimal("10")

    # 更改目标利润率后再用旧指纹下载 → 触发 OnlineConflict。
    with pytest.raises(OnlineConflict, match="已变化"):
        service.download({
            **with_cost,
            "pricing": {**with_cost["pricing"], "target_margin_percent": "10"},
            "preview_fingerprint": p_cost["preview_fingerprint"],
        })

    # 同时传采购成本和手动售价 → 保留手动售价并核算真实盈亏。
    with_manual_price = {**base_req, "overrides": {"listing-1": {"cost_cny": "10.00", "price": "40.00"}}}
    p_manual = service.preview(with_manual_price)
    assert p_manual["summary"]["missing"] == 0
    assert p_manual["rows"][0]["fields"]["price"] == "40"
    assert p_manual["rows"][0]["pricing"]["status"] == "manual"
    assert Decimal(p_manual["rows"][0]["pricing"]["profit_cny"]) > 0

    # 重算时仅填售价仍缺成本，不能把未核算的结果作为已核价文件导出。
    only_price = {**base_req, "overrides": {"listing-1": {"price": "35.00"}}}
    p_only = service.preview(only_price)
    assert p_only["summary"]["missing"] == 1
    assert p_only["rows"][0]["fields"]["price"] == "35"
    assert any("手动价格" in w for w in p_only["rows"][0]["errors"])
    with pytest.raises(ValueError, match="必填资料"):
        service.download({**only_price, "preview_fingerprint": p_only["preview_fingerprint"]})


@pytest.mark.parametrize("pricing", [
    {"mode": "recalculate", "target_margin_percent": "-99"},
    {"mode": "recalculate", "target_margin_percent": "100"},
    {"mode": "recalculate", "commission_percent": "100"},
    {"mode": "recalculate", "rub_cny_rate": "0"},
    {"mode": "recalculate", "commission_percent": "9", "commission_bands_percent": ["12", "9", "14"]},
    {"mode": "recalculate", "commission_bands_percent": ["9", "100", "9"]},
    {"mode": "recalculate", "commission_bands_percent": ["9", "", "9"]},
    {"mode": "recalculate", "commission_bands_percent": ["9", "9"]},
])
def test_recalculate_rejects_invalid_pricing_parameters(exporter, pricing):
    service, body = exporter
    with pytest.raises(ValueError):
        service.preview({**body, "pricing": pricing})


def test_online_product_service_wires_context_recalculate_engine(monkeypatch):
    from datetime import datetime, timezone
    from decimal import Decimal
    from erp_web.services.online_product_service import OnlineProductService

    context = get_context()
    monkeypatch.setattr(context.config, "load_store_config", lambda: {
        "yandex": {"business_id": "business", "campaign_id": "campaign"},
    })
    context.db.save_exchange_rates(
        {"USD/CNY": 7.2, "USD/MXN": 17.5, "USD/RUB": 90.0},
        datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        source=context.config.load_app_config()["pricing_defaults"]["exchange_rate_api_url"],
    )
    _save_published_yandex_product(context, product_id="prod-ctx", offer_id="SELL-CTX", cost_cny="14.00")
    service = OnlineProductService(context, adapter_factories={}, start_worker=False)
    try:
        listing = OnlineListing(
            id="listing-ctx",
            platform="yandex",
            account_id="business:campaign",
            remote_id="SELL-CTX",
            model="business_offer",
            seller_sku="SELL-CTX",
            title="Губка для посуды",
            sale_state="active",
            prices=[PriceScope(id="business", label="账号基础价", kind="base_price", amount="45.00", currency="CNY")],
            snapshot={"offer": {
                "vendor": "诚实",
                "groupId": "Sponge-CTX",
                "weightDimensions": {"length": 20, "width": 15, "height": 5, "weight": 0.15},
                "mediaFiles": {"pictures": [{"url": "https://images.yandex.example/ctx.jpg", "uploadState": "UPLOADED"}]},
            }},
        )
        service.store.save(listing)
        body = {
            "account_id": "business:campaign",
            "listing_ids": ["listing-ctx"],
            "template_name": "海绵.xlsx",
            "template_base64": base64.b64encode(template_bytes(category="17030271", category_name="海绵", type_id="96009")).decode(),
            "pricing": {"mode": "recalculate", "target_margin_percent": "0", "commission_percent": "18"},
        }
        preview = service.ozon_export.preview(body)
        assert preview["summary"]["missing"] == 0
        assert preview["pricing"]["matched_local_cost"] == 1
        assert preview["pricing"]["rub_cny_rate"] == "12.5"
        assert preview["pricing"]["ogl_tariff_version"]
        assert Decimal("0") <= Decimal(preview["rows"][0]["pricing"]["profit_cny"]) < Decimal("0.05")
    finally:
        service.close()


def _rich_slicer_template_bytes() -> bytes:
    names = {
        "list_name": "模板", "offer_id": "货号", "name": "商品名称", "price": "最高价格，CNY",
        "barcode": "条形码（序列号/EAN）", "weight": "毛重，克", "width": "包装宽度，毫米",
        "height": "包装高度，毫米", "depth": "包装长度，毫米", "picture": "主图链接",
        "pictures": "附加图片链接", "desc_type": "类型", "review_promo": "加速评价收集",
        "promotion_no": "否", "no_brand": "无品牌",
    }
    info = {
        "name": "水果和蔬菜切片机",
        "additional_column_by_name": names,
        "attributes": {
            "85": {"Name": "品牌", "IsRequired": True, "IsOversized": True, "LookupData": {"Values": {}}},
            "9048": {"Name": "型号名称（针对合并为一张商品卡片）", "IsRequired": False},
            "8229": {"Name": "类型", "IsRequired": True, "LookupData": {"Values": {"1": {"ID": 1, "Value": "水果和蔬菜切片机"}}}},
            "4191": {"Name": "简介", "Type": "multiline", "IsRequired": False},
            "10096": {
                "Name": "商品颜色", "Type": "String", "IsRequired": False, "IsCollection": True,
                "LookupData": {"Values": {"1": {"ID": 1, "Value": "灰色"}, "2": {"ID": 2, "Value": "绿色"}, "3": {"ID": 3, "Value": "红色"}}},
            },
            "10097": {"Name": "颜色名称", "Type": "String", "IsRequired": False},
            "6949": {"Name": "物品数量", "Type": "Integer", "IsRequired": False},
            "4383": {"Name": "商品重量，克", "Type": "Decimal", "IsRequired": False},
            "4382": {"Name": "尺寸，毫米", "Type": "String", "IsRequired": False},
            "8415": {"Name": "长度，厘米", "Type": "Decimal", "IsRequired": False},
            "4384": {"Name": "配套", "Type": "multiline", "IsRequired": False},
            "4389": {
                "Name": "原产国", "Type": "String", "IsRequired": False, "IsCollection": True,
                "LookupData": {"Values": {"90296": {"ID": 90296, "Value": "中国"}, "90295": {"ID": 90295, "Value": "俄罗斯"}}},
            },
            "6383": {
                "Name": "材料", "Type": "String", "IsRequired": False, "IsCollection": True,
                "LookupData": {"Values": {"1": {"ID": 1, "Value": "不锈钢"}, "2": {"ID": 2, "Value": "ABS塑料"}, "3": {"ID": 3, "Value": "硅胶"}}},
            },
            "23333": {
                "Name": "厨房工具的类型", "Type": "String", "IsRequired": False, "IsCollection": False, "MaxValueCount": 1,
                "LookupData": {"Values": {"1": {"ID": 1, "Value": "刨丝碗"}, "2": {"ID": 2, "Value": "螺旋切屑机"}}},
            },
            "11912": {
                "Name": "刨丝器功能", "Type": "String", "IsRequired": False, "IsCollection": True,
                "LookupData": {"Values": {"1": {"ID": 1, "Value": "带容器"}, "2": {"ID": 2, "Value": "带一组喷嘴"}}},
            },
            "23171": {"Name": "#主题标签", "Type": "String", "IsRequired": False},
            "22232": {
                "Name": "欧亚经济联盟的HS编码", "Type": "String", "IsRequired": False,
                "LookupData": {"Values": {"1": {"ID": 1, "Value": "8205510090"}}},
            },
        },
    }
    encoded = base64.b64encode(json.dumps(info, ensure_ascii=False).encode()).decode()

    def sheet(rows, *, main=False):
        root = ET.Element("worksheet", {"xmlns": MAIN})
        if main:
            ET.SubElement(root, "dimension", {"ref": "A1:AQ100"})
        data = ET.SubElement(root, "sheetData")
        for index, values in enumerate(rows, 1):
            row = ET.SubElement(data, "row", {"r": str(index)})
            for column, value in values.items():
                cell = ET.SubElement(row, "c", {"r": f"{column}{index}", "s": "1", "t": "inlineStr"})
                ET.SubElement(ET.SubElement(cell, "is"), "t").text = value
        if main:
            ET.SubElement(root, "autoFilter", {"ref": "A4:AQ5"})
        return ET.tostring(root)

    headers = {
        "A": "№", "B": "货号*", "C": "商品名称", "D": "最高价格，CNY*", "F": "加速评价收集",
        "I": "条形码（序列号/EAN）", "J": "欧亚经济联盟的HS编码",
        "K": "毛重，克*", "L": "包装宽度，毫米*", "M": "包装高度，毫米*", "N": "包装长度，毫米*",
        "O": "主图链接*", "P": "附加图片链接", "R": "品牌*", "S": "型号名称（针对合并为一张商品卡片）",
        "T": "商品颜色", "U": "颜色名称", "V": "物品数量", "W": "类型*", "X": "商品重量，克",
        "AB": "厨房工具的类型", "AC": "#主题标签", "AD": "简介", "AG": "尺寸，毫米", "AH": "长度，厘米",
        "AJ": "刨丝器功能", "AM": "材料", "AO": "原产国", "AQ": "配套",
    }
    configs = [{"A": key, "B": value} for key, value in {
        "CURRENCY": "CNY", "DESCRIPTION_CATEGORY_ID": "17035002",
        "PRODUCTS_FIRST_DATA_ROW_INDEX": "5", "PRODUCTS_TITLE_ROW_INDEX": "2",
    }.items()]
    parts = {
        "xl/workbook.xml": f'<workbook xmlns="{MAIN}" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="模板" sheetId="1" r:id="r1"/><sheet name="configs" sheetId="2" r:id="r2" state="hidden"/><sheet name="info" sheetId="3" r:id="r3" state="hidden"/></sheets><definedNames><definedName localSheetId="0" name="_xlnm._FilterDatabase">模板!$A$4:$AQ$5</definedName></definedNames></workbook>'.encode(),
        "xl/_rels/workbook.xml.rels": b'<Relationships>' + b''.join(f'<Relationship Id="r{i}" Target="worksheets/sheet{i}.xml"/>'.encode() for i in range(1, 4)) + b'</Relationships>',
        "xl/worksheets/sheet1.xml": sheet([{"B": "官方说明"}, headers, {"B": "必填字段"}, {"B": "填写帮助"}, {"A": "1", "F": "Да", "W": "水果和蔬菜切片机"}], main=True),
        "xl/worksheets/sheet2.xml": sheet(configs),
        "xl/worksheets/sheet3.xml": sheet([{"A": encoded[:80], "B": encoded[80:]}]),
        "xl/styles.xml": b'<styleSheet xmlns="' + MAIN.encode() + b'"/>',
        "[Content_Types].xml": b'<Types/>',
    }
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in parts.items():
            archive.writestr(name, content)
    return output.getvalue()


def test_deterministic_attribute_mapping_and_xlsx_write(exporter):
    service, body = exporter
    row = service.store.get("listing-0")
    row.title = "Многофункциональная овощерезка-терка 14 предметов"
    row.content = {
        "description": "Удобная кухонная овощерезка из нержавеющей стали с контейнером.",
        "attributes": [
            {"parameterId": 13887626, "value": "серый", "name": "Цвет для фильтра"},
            {"parameterId": 14871214, "value": "серый 14 в 1", "name": "Название цвета от производителя"},
            {"parameterId": 14805583, "unitId": 6145205, "value": "14", "name": "Единиц в одной упаковке"},
            {"parameterId": 16064056, "value": "Китай", "name": "Страна производства"},
            {"parameterId": 17352854, "value": "нержавеющая сталь", "name": "Материал"},
            {"parameterId": 17352854, "value": "ABS пластик", "name": "Материал"},
            {"parameterId": 16382542, "value": "Контейнер, 7 насадок, держатель", "name": "Подробная комплектация"},
            {"parameterId": 23674510, "unitId": 6146429, "value": "520", "name": "Вес"},
            {"parameterId": 23674610, "unitId": 8, "value": "31.5", "name": "Длина"},
            {"parameterId": 23679910, "unitId": 8, "value": "11.5", "name": "Ширина"},
            {"parameterId": 14805336, "unitId": 8, "value": "11", "name": "Высота"},
        ],
    }
    row.snapshot["offer"]["vendor"] = "无品牌"
    row.snapshot["offer"]["groupId"] = "Slicer-14"
    row.snapshot["offer"]["description"] = row.content["description"]
    service.store.save(row)

    req = {
        "account_id": "business:campaign",
        "listing_ids": ["listing-0"],
        "template_name": "切片机.xlsx",
        "template_base64": base64.b64encode(_rich_slicer_template_bytes()).decode(),
    }
    preview = service.preview(req)
    assert preview["summary"]["missing"] == 0
    fields = preview["rows"][0]["fields"]
    sources = preview["rows"][0]["field_sources"]
    assert fields["AD"] == "Удобная кухонная овощерезка из нержавеющей стали с контейнером."
    assert fields["T"] == "灰色"
    assert fields["U"] == "серый 14 в 1"
    assert fields["V"] == "14"
    assert fields["X"] == "520"
    assert fields["AH"] == "31.5"
    assert fields["AG"] == "315x115x110"
    assert fields["AM"] == "不锈钢;ABS塑料"
    assert fields["AO"] == "中国"
    assert fields["AQ"] == "Контейнер, 7 насадок, держатель"
    assert sources["AD"] == sources["T"] == sources["AM"] == "rule"

    # 验证可选属性与人工覆盖均正确写入最终 XLSX
    req["overrides"] = {"listing-0": {"template_fields": {"AB": "刨丝碗", "AJ": "带容器;带一组喷嘴"}}}
    preview2 = service.preview(req)
    assert preview2["rows"][0]["field_sources"]["AB"] == "override"
    result = service.download({**req, "preview_fingerprint": preview2["preview_fingerprint"]})
    cells, _ = read_cells(base64.b64decode(result["file_base64"]))
    assert cells["AD5"] == fields["AD"]
    assert cells["T5"] == "灰色"
    assert cells["U5"] == "серый 14 в 1"
    assert cells["V5"] == "14"
    assert cells["X5"] == "520"
    assert cells["AG5"] == "315x115x110"
    assert cells["AH5"] == "31.5"
    assert cells["AB5"] == "刨丝碗"
    assert cells["AJ5"] == "带容器;带一组喷嘴"
    assert cells["AM5"] == "不锈钢;ABS塑料"
    assert cells["AO5"] == "中国"
    assert cells["AQ5"] == "Контейнер, 7 насадок, держатель"


def test_ai_fill_groups_skus_validates_dictionary_and_blocks_non_ai_columns(exporter, monkeypatch):
    from erp_web.facades import online_product_facade
    from erp_web.http_route_units.online_product_routes import POST_HANDLERS
    from erp_web.services import ai_gateway_providers
    from erp_web.services.ozon_export_ai_fill import OzonExportAiFiller, _AiAttrEntry, _AiGroupFillOutput, _AiSkuAttributes

    service, _ = exporter
    for index, (color, count) in enumerate([("серый", "14"), ("зеленый", "16")]):
        row = service.store.get(f"listing-{index}")
        row.title = f"Многофункциональная овощерезка-терка {count} предметов"
        row.content = {
            "description": "Овощерезка с контейнером и набором насадок для овощей.",
            "attributes": [{"parameterId": 13887626, "value": color}],
        }
        row.snapshot["offer"]["vendor"] = "无品牌"
        row.snapshot["offer"]["groupId"] = "Slicer-Group"
        row.snapshot["offer"]["description"] = row.content["description"]
        service.store.save(row)

    calls = []

    def fake_chat_structured(_app_dir, _cfg, use_case_id, messages, *, output_type, **_kwargs):
        calls.append((use_case_id, messages))
        return _AiGroupFillOutput(
            shared=[
                _AiAttrEntry(column="AB", value="刨丝碗"),
                _AiAttrEntry(column="AJ", value="带容器;带一组喷嘴;不存在的幻觉项"),
                _AiAttrEntry(column="AC", value="#овощерезка #терка_для_овощей 无效词 #кухня"),
                _AiAttrEntry(column="J", value="8205510090"),  # HS 编码不允许 AI 填
                _AiAttrEntry(column="AD", value="篡改简介"),     # 简介不允许 AI 填
                _AiAttrEntry(column="T", value="红色"),          # 规则已填颜色，不应被覆盖
            ],
            per_sku=[
                _AiSkuAttributes(seller_sku="SELL-0", attributes=[_AiAttrEntry(column="V", value="14")]),
                _AiSkuAttributes(seller_sku="SELL-1", attributes=[_AiAttrEntry(column="V", value="16")]),
            ],
        )

    monkeypatch.setattr(ai_gateway_providers, "resolve_model_for_use_case", lambda *_a, **_k: {"id": "m1", "name": "mock-llm"})
    service.ai_filler = OzonExportAiFiller(app_dir=".", load_app_config=lambda: {}, chat_structured=fake_chat_structured)

    monkeypatch.setattr(online_product_facade, "get_context", lambda: SimpleNamespace(online_products=SimpleNamespace(ozon_export=service)))
    responses = []
    req = {
        "account_id": "business:campaign",
        "listing_ids": ["listing-0", "listing-1"],
        "template_name": "切片机.xlsx",
        "template_base64": base64.b64encode(_rich_slicer_template_bytes()).decode(),
    }
    handler = SimpleNamespace(
        path="/api/online-products/ozon-export/ai-fill",
        read_body=lambda: req,
        send_json=lambda data, status: responses.append((data, status)),
    )
    POST_HANDLERS[handler.path](handler)
    payload, status = responses[-1]
    assert status == 200
    assert payload["ok"] is True
    assert payload["model_name"] == "mock-llm"
    # 同 groupId 2 个 SKU 合并为 1 次 AI 调用
    assert payload["groups_processed"] == 1 and len(calls) == 1
    row0, row1 = payload["rows"]
    assert row0["template_fields"] == {
        "AB": "刨丝碗",
        "AJ": "带容器;带一组喷嘴",
        "AC": "#овощерезка #терка_для_овощей #кухня",
        "V": "14",
    }
    assert row1["template_fields"] == {
        "AB": "刨丝碗",
        "AJ": "带容器;带一组喷嘴",
        "AC": "#овощерезка #терка_для_овощей #кухня",
        "V": "16",
    }
    # 非 AI 属性（HS 编码 J、简介 AD）及规则已填属性（颜色 T）均未被写入
    assert not ({"J", "AD", "T"} & set(row0["template_fields"]))


@pytest.mark.parametrize("original,cost,grams,shipping,profit,target,with_vat", [
    ("335", "20.08", 3100, "85.66", "181.56", "155.13", "206.02"),
    ("309", "18.24", 2800, "80.74", "165.44", "128.65", "193.72"),
    ("367", "21.91", 3500, "92.22", "201.33", "166.62", "221.28"),
    ("417", "27.54", 4000, "100.42", "231.50", "185.57", "246.44"),
    ("376", "23.75", 3600, "93.86", "205.77", "171.39", "227.61"),
    ("465", "41.72", 4300, "105.34", "254.64", "211.73", "281.19"),
    ("567", "44.02", 5600, "126.66", "320.78", "244.09", "324.16"),
])
def test_ozon_cart_reprice_from_snapshot_and_hand_checked_rates(exporter, original, cost, grams, shipping, profit, target, with_vat):
    """用固定 9% 情景复算七款手推车，保本、目标、含税价各自重新选档。"""
    from erp_web.services.ozon_export_pricing import OzonExportPricingEngine

    service, body = exporter
    listing = service.store.get("listing-0")
    listing.prices[0].amount = original
    listing.snapshot["offer"]["weightDimensions"] = {"length": 60, "width": 31, "height": 12, "weight": grams / 1000}
    service.store.save(listing)
    service.pricing_engine = OzonExportPricingEngine(ogl_snapshot_loader=_bundled_ogl_snapshot)
    pricing = {"mode": "recalculate", "target_margin_percent": "15", "commission_percent": "9",
               "vat_mode": "excluded", "domestic_freight_cny": "5", "packaging_cost_cny": "2.5", "rub_cny_rate": "12.37"}
    req = {**body, "listing_ids": ["listing-0"], "pricing": pricing, "overrides": {"listing-0": {"cost_cny": cost}}}
    manual = service.preview({**req, "overrides": {"listing-0": {"cost_cny": cost, "price": original}}})
    receipt = manual["rows"][0]["pricing"]
    assert manual["pricing"]["default_payment_fee_percent"] == "1"
    assert receipt["shipping_cny"] == shipping and receipt["profit_cny"] == profit
    assert receipt["volume_weight_g"] == "1860" and receipt["billable_weight_g"] == str(grams)
    result = service.preview(req)
    row = result["rows"][0]
    assert not row["errors"]
    assert row["fields"]["price"] == target and row["pricing"]["source_price_cny"] == original
    assert row["pricing"]["break_even_cny"] == receipt["break_even_cny"]
    if original == "309":
        assert row["pricing"]["ogl_group"] == "Budget" and row["pricing"]["shipping_cny"] == "68.17"
    tax_req = {**req, "pricing": {**pricing, "vat_mode": "ru_22"}}
    tax = service.preview(tax_req)
    assert tax["pricing"]["import_vat_percent"] == "22"
    assert tax["rows"][0]["fields"]["price"] == with_vat
    if original == "335":
        assert row["pricing"]["break_even_cny"] == "114.40"
        assert any("跨佣金档" in warning for warning in row["warnings"])
        assert tax["rows"][0]["pricing"]["import_vat_cny"] == "37.15"
        with pytest.raises(OnlineConflict):
            service.download({**tax_req, "preview_fingerprint": result["preview_fingerprint"]})
        data = service.download({**tax_req, "preview_fingerprint": tax["preview_fingerprint"]})
        assert read_cells(base64.b64decode(data["file_base64"]))[0]["D5"] == with_vat
        assert service.store.get("listing-0").prices[0].amount == original


def test_ozon_export_seller_bands_reprice_break_even_and_manual_boundaries(exporter):
    from erp_web.services.ozon_export_pricing import OzonExportPricingEngine

    service, body = exporter
    service.pricing_engine = OzonExportPricingEngine(ogl_snapshot_loader=_bundled_ogl_snapshot)
    pricing = {"mode": "recalculate", "target_margin_percent": "15", "commission_bands_percent": ["12", "9", "14"],
               "vat_mode": "excluded", "domestic_freight_cny": "5", "packaging_cost_cny": "2.5", "rub_cny_rate": "12.5"}
    changes = {"cost_cny": "20.08", "weight_g": "3100"}
    req = {**body, "listing_ids": ["listing-0"], "pricing": pricing, "overrides": {"listing-0": changes}}
    result = service.preview(req)
    row = result["rows"][0]
    assert not row["errors"]
    assert row["fields"]["price"] == "155.13"
    assert row["pricing"]["commission_percent"] == "9.00"
    assert row["pricing"]["break_even_cny"] == "118.44"
    assert row["pricing"]["commission_band_rub"] == "1500.01–5000"
    assert not any("跨佣金档" in warning for warning in row["warnings"])
    for price, expected in [("120", "12.00"), ("120.01", "9.00"), ("400", "9.00"), ("400.01", "14.00")]:
        manual = service.preview({**req, "overrides": {"listing-0": {**changes, "price": price}}})
        assert manual["rows"][0]["pricing"]["commission_percent"] == expected
    no_fee = service.preview({**req, "pricing": {**pricing, "payment_fee_percent": "0"}})
    assert no_fee["rows"][0]["pricing"]["payment_fee_cny"] == "0.00"


def test_ozon_export_vat_auto_date_and_template_defaults():
    from datetime import date
    from erp_web.services.ozon_export_pricing import _extract_pricing_defaults, _import_vat_percent

    assert _import_vat_percent("auto", date(2026, 12, 31)) == 0
    assert _import_vat_percent("auto", date(2027, 1, 1)) == 22
    assert _import_vat_percent("excluded", date(2027, 1, 1)) == 0
    cfg = {"pricing_templates": {"default_template_id": "a", "items": [
        {"id": "a", "parameters": {"targets": {"ozon:global": {"payment_fee_percent": 0}}}},
    ]}}
    assert _extract_pricing_defaults(cfg).payment_fee_percent == 0


def test_ozon_export_matches_unique_master_sku_but_never_foreign_or_ambiguous(exporter):
    from erp_web.services.ozon_export_pricing import OzonExportPricingEngine

    service, body = exporter
    sku = {"id": "s", "master_sku": "SELL-0", "cost_cny": "20.08", "package_estimates": {"weight_kg": {"high": 4.5}}}
    sku_row = {"sku_id": "s", "sku": "SELL-0", "selected": True}
    draft = {"product_id": "p1", "sku_items": [sku_row]}
    records = [{"platforms": ["yandex"], "raw": draft}]
    db = SimpleNamespace(iter_draft_records=lambda scope: records, load_product_model=lambda pid: {"sku_items": [sku]})
    service.pricing_engine = OzonExportPricingEngine(db=db, ogl_snapshot_loader=_bundled_ogl_snapshot)
    req = {**body, "listing_ids": ["listing-0"],
           "pricing": {"mode": "recalculate", "rub_cny_rate": "12", "commission_percent": "9", "vat_mode": "excluded"}}
    row = service.preview(req)["rows"][0]
    assert row["pricing"]["cost_source"] == "sku" and row["pricing"]["cost_cny"] == "20.08"
    assert row["pricing"]["billable_weight_g"] == "181"
    assert any("包装待核定" in w for w in row["warnings"])
    sku_row["publications"] = {"yandex:global": {"result": {"business_id": "other", "campaign_id": "other", "offer_id": "SELL-0"}}}
    assert service.preview(req)["rows"][0]["pricing"]["cost_source"] == "missing"
    sku_row.pop("publications")
    records.append({"platforms": ["yandex"], "raw": {**draft, "product_id": "p2"}})
    ambiguous = service.preview(req)["rows"][0]
    assert not ambiguous["fields"]["price"] and "冲突" in ambiguous["pricing"]["error"]
