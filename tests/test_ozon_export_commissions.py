"""逐款按目标利润率反推价格，验证自动佣金、店铺修正和写入的 XLSX 一致。"""
import base64
from decimal import Decimal
import json
from types import SimpleNamespace

import pytest

from erp_web.business_query_composition import build_business_data_catalog
from erp_web.context import get_context
from erp_web.facades.online_product_facade import ozon_commission
from erp_web.http_route_units.online_product_routes import POST_HANDLERS
from erp_web.schemas.ozon_template_export import OzonCommissionCommand, OzonCommissionQuery
from erp_web.services.ozon_commission_library import OzonCommissionLibrary
from erp_web.services.ozon_export_ai_fill import OzonExportAiFiller
from erp_web.services.ozon_export_pricing import OzonExportPricingEngine
from erp_web.stores.online_product_store import OnlineConflict
from erp_web.stores.ozon_commission_store import OzonCommissionStore
from tests.test_ozon_commission_tariffs import official_table, workbook_bytes
from tests.test_ozon_template_export import exporter, _bundled_ogl_snapshot, read_cells

ITEM = dict(A="Игрушка", B="圣诞装饰品", C="Decoration", D="Праздник", E="节日", F="Holiday",
            J="All", K="0.12", L="0.14", M="0.18")
TYPE = {"category_id": "43429543", "type_id": "95421"}


def encoded(*rows, effective="01/12/2025"):
    return base64.b64encode(workbook_bytes(effective=effective, entries=list(rows))).decode()


def command(action, revision, **kwargs):
    return OzonCommissionCommand(action=action, revision=revision, **TYPE, **kwargs)


@pytest.fixture
def library(tmp_path):
    return OzonCommissionLibrary(OzonCommissionStore(tmp_path / "commissions.sqlite3"))


@pytest.fixture
def automatic(exporter, library, official_table):
    service, body = exporter
    official_table["xlsx"] = workbook_bytes(entries=[ITEM])
    service.pricing_engine = OzonExportPricingEngine(
        commission_snapshot_loader=lambda: library.snapshot(initialize=True), ogl_snapshot_loader=_bundled_ogl_snapshot,
    )
    body.update(pricing=dict(mode="recalculate", rub_cny_rate="12.5", vat_mode="excluded"),
                overrides={"listing-0": {"cost_cny": "12"}, "listing-1": {"cost_cny": "180"}})
    return service, body


def test_export_strategies_download_prices_and_only_fetch_once(automatic, official_table, library):
    service, body = automatic
    prices = []
    for margin in ("-5", "0", "5", "15"):
        body["pricing"]["target_margin_percent"] = margin
        preview = service.preview(body)
        assert preview["summary"]["missing"] == 0, preview["rows"]
        assert preview["pricing"]["commission_version"] and preview["pricing"]["commission_origin"] == "官方在线"
        assert preview["template"]["type_ids"] == {"圣诞装饰品": "95421"}
        output = service.download({**body, "preview_fingerprint": preview["preview_fingerprint"]})
        cells, _ = read_cells(base64.b64decode(output["file_base64"]))
        for i, row in enumerate(preview["rows"]):
            assert row["fields"]["price"] == cells[f"D{i + 5}"]
            result = row["pricing"]
            assert result["commission_source"] == "official" and "名称精确匹配" in result["commission_detail"]
            assert Decimal(result["commission_percent"]) == (12 if i == 0 else 14)
            assert Decimal(margin) <= Decimal(result["margin_percent"]) < Decimal(margin) + Decimal(".06")
            assert result["is_loss"] == (margin == "-5")
        prices.append([Decimal(row["fields"]["price"]) for row in preview["rows"]])
    assert all(a < b < c < d for a, b, c, d in zip(*prices))
    assert len(official_table["calls"]) == 2
    assert OzonCommissionLibrary(library.store).snapshot(initialize=True).revision == 1
    assert len(official_table["calls"]) == 2
    assert service.store.get("listing-0").prices[0].amount == "37.00"


def test_verified_rate_only_applies_to_matching_shop_brand_range_and_dates(automatic, library, monkeypatch):
    service, body = automatic
    monkeypatch.setattr("erp_web.services.ozon_commission_library._today", lambda: "2026-12-24")
    body["pricing"]["ozon_shop"] = "目标店"
    preview = service.preview(body)
    rule = dict(shop="目标店", brand=preview["rows"][0]["fields"]["brand"], band="1500.01–5000",
                percent="9", valid_from="2026-12-24", valid_until="2026-12-24", evidence="后台已核实")
    library.execute(command("correct", 1, **rule))
    with pytest.raises(OnlineConflict):
        service.download({**body, "preview_fingerprint": preview["preview_fingerprint"]})
    current = service.preview(body)
    low, high = [r["pricing"] for r in current["rows"]]
    assert low["commission_source"] == "official" and low["commission_percent"] == "12.00"
    assert high["commission_source"] == "shop" and high["commission_percent"] == "9.00"
    assert high["official_commission_percent"] == "14" and rule["evidence"] in high["commission_detail"]
    assert Decimal(current["rows"][1]["fields"]["price"]) < Decimal(preview["rows"][1]["fields"]["price"])
    assert not library.snapshot().corrections("43429543", "95421", "目标店", "其他品牌")
    body["pricing"]["ozon_shop"] = "另一家店"
    assert service.preview(body)["rows"][1]["pricing"]["commission_source"] == "official"
    body["pricing"].update(ozon_shop="目标店", commission_percent="8")
    assert service.preview(body)["rows"][1]["pricing"]["commission_source"] == "manual"
    body["pricing"]["commission_percent"] = ""
    monkeypatch.setattr("erp_web.services.ozon_commission_library._today", lambda: "2026-12-25")
    assert service.preview(body)["rows"][1]["pricing"]["commission_percent"] == "14.00"
    with pytest.raises(OnlineConflict):
        service.download({**body, "preview_fingerprint": current["preview_fingerprint"]})
    library.execute(command("remove", 2, **rule))
    assert library.query(OzonCommissionQuery(shop="目标店", **TYPE))["corrections"] == []


def test_conflict_requires_confirmation_persists_identity_not_rates(automatic, library, official_table):
    service, body = automatic
    other = {**ITEM, "D": "Другое", "K": "0.16"}
    official_table["xlsx"] = workbook_bytes(entries=[ITEM, other])
    blocked = service.preview(body)
    assert blocked["summary"]["missing"] == 2
    assert "确认映射" in blocked["pricing"]["commission_message"]
    with pytest.raises(ValueError, match="必填"):
        service.download({**body, "preview_fingerprint": blocked["preview_fingerprint"]})
    exact = library.query(OzonCommissionQuery(q="Праздник", **TYPE))["items"][0]
    assert "12" in exact["rates"][0]
    assert library.query(OzonCommissionQuery(q="DECORATION", limit=1, offset=1))["total"] == 2
    assert library.execute(command("recommend", 1, type_name="圣诞装饰品"),
                           recommend=lambda *_: [99, -1, 0, 0])["items"] == [exact]
    assert library.snapshot().revision == 1
    with pytest.raises(ValueError, match="官方表"):
        library.execute(command("map", 1, candidate_id="invalid"))
    library.execute(command("map", 1, candidate_id=exact["id"]))
    assert "已确认映射" in service.preview(body)["rows"][0]["pricing"]["commission_detail"]
    with pytest.raises(ValueError, match="已变化"):
        library.execute(command("unmap", 1))
    library.execute(command("import", 2, xlsx_base64=encoded({**ITEM, "K": "0.11"}, other)))
    service.pricing_engine.commission_snapshot_loader = OzonCommissionLibrary(library.store).snapshot
    assert service.preview(body)["rows"][0]["pricing"]["commission_percent"] == "11.00"
    library.execute(command("import", 3, xlsx_base64=encoded(other)))
    assert "重新确认" in service.preview(body)["pricing"]["commission_message"]
    library.execute(command("unmap", 4))
    assert service.preview(body)["rows"][0]["pricing"]["commission_percent"] == "16.00"


def test_no_guessed_type_or_cross_brand_fees(library):
    library.execute(command("import", 0, xlsx_base64=encoded(ITEM, {**ITEM, "D": "Другое"})))
    snap = library.snapshot()
    assert "同名同费率" in snap.resolve("1", "2", "圣诞装饰品", None)[1]
    with pytest.raises(ValueError, match="未精确匹配"):
        snap.resolve("1", "2", "装饰", None)
    library.execute(command("import", 1, xlsx_base64=encoded(ITEM, {**ITEM, "D": "Другое", "J": "Apple"})))
    with pytest.raises(ValueError, match="多种"):
        library.snapshot().resolve("1", "2", "圣诞装饰品", None)


def test_invalid_update_does_not_destroy_active_table(library, official_table):
    official_table["xlsx"] = b"invalid"
    assert "首次获取" in library.snapshot(initialize=True).error
    official_table["xlsx"] = workbook_bytes(entries=[ITEM])
    library.execute(command("refresh", 0))
    for xlsx in ("!!", encoded(ITEM, effective="01/12/2024"), encoded(ITEM, effective="01/12/2099"),
                 encoded({**ITEM, "K": "1.01"})):
        with pytest.raises(ValueError):
            library.execute(command("import", 1, xlsx_base64=xlsx))
    assert library.snapshot().revision == 1 and library.snapshot().index


def test_read_query_and_authorized_export_action_have_same_personal_library():
    catalog = build_business_data_catalog(get_context())
    name = "pricing.ozon_commissions"
    assert catalog.load(name)["revision"] == 0
    responses = []
    handler = SimpleNamespace(
        path="/api/online-products/ozon-export/commission",
        read_body=lambda: {"command": {"action": "import", "revision": 0, "xlsx_base64": encoded(ITEM)}},
        send_json=lambda data, status: responses.append((data, status)),
    )
    POST_HANDLERS[handler.path](handler)
    result, status = responses[-1]
    assert status == 200 and result["revision"] == 1
    data = catalog.load(name, {"q": "圣诞", "offset": "0", "limit": "1"})
    assert data["items"][0]["name_ru"] == ITEM["A"] and data["origin"] == "手动导入"
    assert ozon_commission({"command": {"action": "import", "revision": 0}})[1] == 400


def test_cart_shortlist_uses_title_but_model_never_receives_prices_or_store(library, tmp_path):
    # 中文模板和费率表翻译不同，不能让名字更像的配件占完候选名额。
    cart = {**ITEM, "A": "Сумка-тележка", "B": "拉杆包", "D": "Аксессуары"}
    distractors = [{**ITEM, "A": f"Ключ {i}", "B": f"购物车钥匙{i}"} for i in range(60)]
    library.execute(command("import", 0, xlsx_base64=encoded(*distractors, cart)))

    def chat(_app_dir, _config, _use_case, messages, *, output_type, **kwargs):
        data = json.loads(messages[-1]["content"])
        assert set(data) == {"type", "title", "candidates"}
        assert all(set(c) == {"index", "name_ru", "name_zh", "name_en", "category_ru", "category_zh", "category_en"}
                   for c in data["candidates"])
        choice = next(c for c in data["candidates"] if c["name_zh"] == "拉杆包")
        return output_type(indexes=[choice["index"], -1, 999])

    filler = OzonExportAiFiller(app_dir=tmp_path, load_app_config=dict, chat_structured=chat)
    cmd = command("recommend", 1, type_name="购物车袋", title="Складная ручная тележка для покупок", shop="店铺一")
    result = library.execute(cmd, recommend=filler.recommend_commission)
    assert [item["name_zh"] for item in result["items"]] == ["拉杆包"]
    assert not library.snapshot().mapping(**TYPE)


def test_context_auto_pricing_skips_remote_when_manual_and_reuses_import(exporter, official_table):
    service, body = exporter
    context = get_context()
    service.pricing_engine = OzonExportPricingEngine.from_context(context)
    body.update(listing_ids=["listing-0"], overrides={"listing-0": {"cost_cny": "12"}},
                pricing={"mode": "recalculate", "rub_cny_rate": "12.5", "commission_percent": "9"})
    assert service.preview(body)["rows"][0]["pricing"]["commission_source"] == "manual"
    context.ozon_commissions.execute(command("import", 0, xlsx_base64=encoded(ITEM)))
    body["pricing"]["commission_percent"] = ""
    row = service.preview(body)["rows"][0]
    assert not row["errors"] and row["pricing"]["commission_source"] == "official"
    assert official_table["calls"] == []
