"""组合商品展示按真实平台关系分页，筛选不扩张操作范围。"""
from types import SimpleNamespace

import pytest

from erp_web.context import get_context
from erp_web.schemas.online_product_capabilities import OnlineReadRequest, OnlineReadResult
from erp_web.schemas.online_products import MarketSnapshot, OnlineListing, PlatformIssue, snapshot_version
from erp_web.services.online_product_listing import listing_page, listing_summary_page, project_listing_fields
from erp_web.services.online_product_service import OnlineProductService


def product(number, group=None, **overrides):
    return OnlineListing(id=f"id-{number}", remote_id=f"sku-{number}", platform="yandex",
                         account_id="business:campaign", model="business_offer", title="同名商品",
                         snapshot={"offer": {"groupId": group}}, **overrides)


def page(rows, **overrides):
    return listing_page(rows, **{"query": "", "status": "", "market": "", "page": 1, **overrides})


def test_large_group_stays_on_one_page_and_each_listing_appears_once():
    variants = [product(i, "组合 A") for i in range(198)]
    singles = [product(i) for i in range(198, 224)]
    rows = [variants[0], *singles[:12], *variants[1:], *singles[12:]]
    first, second = page(rows), page(rows, page=2)
    assert first["total"] == 27
    assert first["listing_total"] == 224
    assert len(first["groups"]) == 25
    assert len(second["groups"]) == 2
    group = first["groups"][0]
    assert group["kind"] == "group" and group["total_count"] == 198
    assert group["item_ids"] == [row.id for row in variants]
    returned = [r["id"] for p in (first, second) for r in p["items"]]
    assert len(returned) == len(set(returned)) == 224
    assert set(returned) == {row.id for row in rows}
    assert all("snapshot" not in row for row in first["items"])


@pytest.mark.parametrize("group", [None, "", "  ", [], {}, True])
def test_matching_titles_and_sku_prefixes_do_not_invent_groups(group):
    result = page([product(1, group), product(2, group)])
    assert result["total"] == 2
    assert all(row["kind"] == "single" for row in result["groups"])


def test_platform_and_account_scopes_are_part_of_group_identity():
    yandex = [product(i, "shared") for i in range(2)]
    other_shop = [row.model_copy(update={"id": "other-" + row.id, "account_id": "other"}) for row in yandex]
    mercado = [row.model_copy(update={"id": "ml-" + row.id, "platform": "mercadolibre", "model": "user_products",
                                    "snapshot": {"user_product": {"family_id": "shared"}}}) for row in yandex]
    result = page(yandex + other_shop + mercado)
    assert result["total"] == 3
    assert len({group["id"] for group in result["groups"]}) == 3
    assert all(group["total_count"] == 2 for group in result["groups"])


def test_filter_keeps_parent_and_counts_but_only_returns_matching_skus():
    rows = [product(1, "组合", raw_status="PUBLISHED", markets=[MarketSnapshot(id="1", site_id="RU")]),
            product(2, "组合", raw_status="DISABLED"), product(3)]
    group_id = page(rows)["groups"][0]["id"]
    result = page(rows, query=" SKU-1 ", status="PUBLISHED", market="RU")
    assert result["total"] == result["listing_total"] == 1
    assert result["groups"] == [{"id": group_id, "kind": "group", "title": "同名商品", "item_ids": ["id-1"], "total_count": 2,
                                 "feedback_summary": {"affected_sku_count": 0, "error_count": 0, "warning_count": 0}}]
    assert [row["id"] for row in result["items"]] == ["id-1"]
    assert page(rows, query="不存在")["groups"] == []
    assert page(rows, page=2)["items"] == []


def test_group_feedback_counts_all_members_and_keeps_issue_counts_separate_from_sku_counts():
    rows = [product(1, '组合', platform_issues=[PlatformIssue(severity='error', message='格式错误'),
                                                   PlatformIssue(severity='error', message='缺少属性'),
                                                   PlatformIssue(severity='warning', message='配送警告')]),
            product(2, '组合', platform_issues=[PlatformIssue(severity='warning', message='配送警告')]),
            product(3, '组合'),
            product(4, platform_issues=[PlatformIssue(severity='error', message='其他商品错误')])]
    before = [row.model_dump() for row in rows]
    result = page(rows, query='sku-3')
    assert [row['id'] for row in result['items']] == ['id-3']
    group = result['groups'][0]
    assert group['total_count'] == 3 and group['item_ids'] == ['id-3']
    assert group['feedback_summary'] == {'affected_sku_count': 2, 'error_count': 2, 'warning_count': 2}
    assert [row.model_dump() for row in rows] == before


def test_group_feedback_updates_when_a_member_has_new_platform_feedback():
    rows = [product(1, '组合', platform_issues=[PlatformIssue(severity='warning', message='配送警告')]), product(2, '组合')]
    assert page(rows)['groups'][0]['feedback_summary'] == {'affected_sku_count': 1, 'error_count': 0, 'warning_count': 1}
    rows[0].platform_issues = []
    assert page(rows)['groups'][0]['feedback_summary'] == {'affected_sku_count': 0, 'error_count': 0, 'warning_count': 0}


def test_existing_snapshots_support_grouped_http_and_ai_without_migration():
    context = SimpleNamespace(db=get_context().db, config=SimpleNamespace(load_store_config=lambda: {
        "yandex": {"business_id": "business", "campaign_id": "campaign"},
    }))
    service = OnlineProductService(context, adapter_factories={}, start_worker=False)
    try:
        rows = [service.store.save(product(i, "组合")) for i in range(30)]
        result = service.list("yandex")
        assert result["total"] == 1 and result["listing_total"] == result["summary"]["total"] == 30
        assert len(result["items"]) == 30
        compact = service.read_page("yandex", limit=1)
        validated = OnlineReadResult.model_validate(compact)
        assert validated.total == 1 and validated.listing_total == 30
        assert len(validated.items) == 1 and validated.groups[0].total_count == 30
        assert validated.items[0].id == result["items"][0]["id"]
        assert service.list("yandex", page=2)["items"] == []
        assert service.detail(rows[0].id)["item"]["id"] == rows[0].id
        for row in rows:
            stored = service.store.get(row.id)
            assert stored.version == snapshot_version(row)
            assert stored.synced_at == row.synced_at
    finally:
        service.close()


def compact_page(rows, **overrides):
    return listing_summary_page(rows, **{"query": "", "status": "", "market": "", "page": 1,
                                         "limit": 25, "view": "groups", **overrides})


def test_summary_pages_split_large_groups_without_losing_order_or_members():
    variants = [product(i, "组合 A", content={"description": "商品说明" * 10000}) for i in range(198)]
    singles = [product(i) for i in range(198, 224)]
    rows = [variants[0], *singles[:12], *variants[1:], *singles[12:]]
    first = compact_page(rows, limit=1)
    assert first["total"] == 27 and first["listing_total"] == 224 and first["next_page"] == 2
    assert len(first["items"]) == len(first["groups"]) == 1
    group = first["groups"][0]
    assert group["total_count"] == group["matched_count"] == 198
    assert group["representative_id"] == first["items"][0]["id"] == "id-0"
    assert "item_ids" not in group and "content" not in first["items"][0]
    expected = [row["id"] for number in (1, 2) for row in page(rows, page=number)["items"]]
    actual = []
    number = 1
    while number is not None:
        result = compact_page(rows, view="listings", page=number, limit=17)
        assert result["total"] == 224 and len(result["items"]) <= 17
        actual.extend(row["id"] for row in result["items"])
        number = result["next_page"]
    assert actual == expected and len(set(actual)) == 224
    members = compact_page(rows, view="listings", group_id=group["id"], page=4, limit=50)
    assert members["total"] == 198 and members["next_page"] is None
    assert [row["id"] for row in members["items"]] == [row.id for row in variants[150:]]


def test_summary_group_filters_preserve_counts_and_do_not_expand_matches():
    rows = [product(1, "组合", raw_status="PUBLISHED", markets=[MarketSnapshot(id="1", site_id="RU")]),
            product(2, "组合", raw_status="DISABLED"), product(3)]
    group_id = compact_page(rows)["groups"][0]["id"]
    for view in ("groups", "listings"):
        result = compact_page(rows, view=view, group_id=group_id, query="sku-1", status="PUBLISHED", market="RU")
        assert [item["id"] for item in result["items"]] == ["id-1"]
        assert result["groups"][0]["total_count"] == 2
        assert result["groups"][0]["matched_count"] == 1
        assert result["next_page"] is None
        assert compact_page(rows, view=view, group_id="不存在")["items"] == []
        assert compact_page(rows, view=view, page=100)["next_page"] is None


def test_field_pages_keep_scope_order_and_only_serialize_requested_business_values():
    rows = [product(i, "组合", content={"description": "不需要的长说明" * 10000,
                                       "attributes": [{"name": "尺寸", "value": str(i), "unit": "cm"}]})
            for i in range(4)]
    rows.append(product(5, "其他组合"))
    group_id = compact_page(rows)["groups"][0]["id"]
    before = [row.model_dump() for row in rows]
    first = compact_page(rows, view="listings", group_id=group_id, limit=2,
                         fields=["content.attributes", "buyer_links"])
    second = compact_page(rows, view="listings", group_id=group_id, limit=2, page=2,
                          fields=["content.attributes", "buyer_links"])
    validated = OnlineReadResult.model_validate({"ok": True, **first})
    assert validated.records[0].values == {"content.attributes": rows[0].content["attributes"], "buyer_links": []}
    assert validated.items == []
    assert first["next_page"] == 2 and second["next_page"] is None
    assert first["listing_total"] == first["total"] == 4
    assert [row["id"] for p in (first, second) for row in p["records"]] == ["id-0", "id-1", "id-2", "id-3"]
    assert all(row["group_id"] == group_id for p in (first, second) for row in p["records"])
    assert not {"snapshot", "content", "prices", "stocks", "capabilities"} & first["records"][0].keys()
    assert "不需要的长说明" not in validated.model_dump_json()
    assert [row.model_dump() for row in rows] == before


def test_field_projection_preserves_arrays_null_zero_and_missing_paths():
    row = product(1, "组合", content={"zero": 0, "unknown": None, "empty": "", "flag": False,
                                   "attributes": [{"name": "尺寸", "value": "25", "unit": "cm"}]},
                  prices=[{"id": "base", "label": "基础价", "amount": "0", "currency": "CNY"}],
                  stocks=[{"id": "warehouse", "label": "仓库", "quantity": None, "warehouse_id": "W1"}],
                  details_state="failed", errors=["详情读取失败，保留旧快照"])
    result = project_listing_fields(row, ["prices", "stocks", "content.zero", "content.unknown",
                                         "content.empty", "content.flag", "content.absent", "content.attributes"])
    assert result["values"]["content.zero"] == 0
    assert result["values"]["content.unknown"] is None
    assert result["values"]["content.empty"] == "" and result["values"]["content.flag"] is False
    assert "content.absent" not in result["values"] and result["missing_fields"] == ["content.absent"]
    assert result["values"]["prices"][0]["currency"] == "CNY"
    assert result["values"]["stocks"][0]["warehouse_id"] == "W1"
    assert result["values"]["content.attributes"] == row.content["attributes"]
    assert result["details_state"] == "failed" and result["errors"] == row.errors
    with pytest.raises(ValueError, match="整体读取 content.attributes"):
        project_listing_fields(row, ["content.attributes.value"])
    with pytest.raises(ValueError, match="整体读取 prices"):
        project_listing_fields(row, ["prices.amount"])


@pytest.mark.parametrize("path", ["snapshot", "snapshot.offer", "credentials", "content..title",
                                 "content.attributes[0]", "content.*", " content.title"])
def test_field_selection_rejects_private_or_expression_paths_even_with_empty_results(path):
    with pytest.raises(ValueError):
        OnlineReadRequest(fields=[path])
    with pytest.raises(ValueError):
        compact_page([], fields=[path])


def test_field_selection_accepts_public_fields_without_scenario_enumerations():
    assert OnlineReadRequest(fields=["content.unanticipated_field", "title", "title"]).fields == [
        "content.unanticipated_field", "title"]
    assert compact_page([], fields=["content.unanticipated_field"])["records"] == []


@pytest.mark.parametrize("fields,parent,child", [
    (["content", "content.attributes"], "content", "content.attributes"),
    (["content.attributes", "stocks", "content"], "content", "content.attributes"),
    (["capabilities.stock.enabled", "capabilities.stock"], "capabilities.stock", "capabilities.stock.enabled"),
    (["content.extra.nested", "content"], "content", "content.extra.nested"),
])
def test_overlapping_fields_rejected_before_read_even_for_empty_pages(fields, parent, child):
    for read in (lambda: OnlineReadRequest(fields=fields), lambda: compact_page([], fields=fields)):
        with pytest.raises(ValueError) as exc:
            read()
        assert f"{parent} 已包含 {child}" in str(exc.value)
        assert f"删除 {parent} 并保留所需子路径" in str(exc.value)


def test_sibling_paths_and_similar_prefixes_do_not_overlap():
    fields = ["content.title", "content.title_extra", "content.titles.value",
              "capabilities.stock", "capabilities.content", "stocks", "stocks"]
    assert OnlineReadRequest(fields=fields).fields == fields[:-1]


def test_warranty_and_stock_projection_pages_all_skus_without_unrelated_content():
    """74 个 SKU 的读取保留版本和逐项权限，不受无关长描述、图片及属性影响。"""
    from erp_web.schemas.online_products import Capability

    fields = ["content.guarantee_period", "stocks", "capabilities.content", "capabilities.stock"]
    rows = [product(i, "组合", version=f"version-{i}",
        content={"description": "无关长描述" * 1000, "pictures": ["https://example.com/" + "x" * 200] * 30,
                 "attributes": [{"name": "无关属性", "value": "x" * 1000}],
                 "guarantee_period": None if i == 73 else {"timePeriod": 1, "timeUnit": "MONTH"}},
        stocks=[{"id": "warehouse", "label": "仓库", "quantity": None if i == 73 else 0,
                 "warehouse_id": "W1", "writable": i != 73}],
        capabilities={"stock": Capability(enabled=i != 73, reason="库存不可写" if i == 73 else ""),
                      "content": Capability(enabled=True, fields=["guarantee_period"]),
                      "price": Capability(enabled=True, scope="无关价格能力")}) for i in range(74)]
    group_id = compact_page(rows)["groups"][0]["id"]
    pages = [OnlineReadResult.model_validate({"ok": True, **compact_page(
        rows, view="listings", group_id=group_id, fields=fields, page=number, limit=50)}) for number in (1, 2)]
    assert [p.next_page for p in pages] == [2, None]
    records = [r for p in pages for r in p.records]
    assert [(r.id, r.version) for r in records] == [(r.id, r.version) for r in rows]
    assert all(set(r.values) == set(fields) and not r.missing_fields for r in records)
    assert records[0].values["stocks"][0]["quantity"] == 0
    assert records[-1].values["stocks"][0]["quantity"] is None
    assert records[-1].values["content.guarantee_period"] is None
    assert records[-1].values["capabilities.stock"]["enabled"] is False
    assert records[-1].values["capabilities.stock"]["reason"] == "库存不可写"
    for p in pages:
        encoded = p.model_dump_json()
        assert len(encoded.encode()) < 64 * 1024
        assert "无关" not in encoded and "example.com" not in encoded


@pytest.mark.parametrize(('express_status', 'expected'), [('PUBLISHED', 'PUBLISHED'), ('CHECKING', 'CHECKING'), ('NO_STOCKS', 'NO_STOCKS')])
def test_warehouse_status_summary_respects_scope_and_priority_without_changing_saved_facts(monkeypatch, express_status, expected):
    app = get_context()
    monkeypatch.setattr(app.config, 'load_store_config', lambda: {'yandex': {'business_id': '1', 'campaign_id': '2'}})
    service = OnlineProductService(app, adapter_factories={}, start_worker=False)
    row = product(1)
    row.account_id = '1:2'
    row.raw_status = 'NO_STOCKS'
    row.sale_state = 'unknown'
    row.markets = [MarketSnapshot(id='2', site_id='2', raw_status='NO_STOCKS'),
                   MarketSnapshot(id='3', site_id='3', raw_status=express_status)]
    row.snapshot['warehouse_catalog'] = [{'id':'economy','name':'Economy','campaign_id':'2'},
                                         {'id':'express','name':'Express','campaign_id':'3'}]
    from erp_web.schemas.online_products import StockScope
    row.stocks = [StockScope(id='economy', label='Economy', quantity=0, campaign_id='2'),
                  StockScope(id='express', label='Express', quantity=576, campaign_id='3')]
    original = service.store.save(row)
    all_rows = service.list('yandex')
    assert all_rows['items'][0]['raw_status'] == expected
    assert all_rows['summary']['active'] == (1 if expected == 'PUBLISHED' else 0)
    assert service.list('yandex', status=expected)['listing_total'] == 1
    assert service.list('yandex', warehouse_id='economy')['items'][0]['raw_status'] == 'NO_STOCKS'
    assert service.list('yandex', warehouse_id='express')['items'][0]['raw_status'] == expected
    assert OnlineReadResult.model_validate(service.read_page('yandex')).items[0].raw_status == expected
    assert service.store.get(row.id) == original
    assert all_rows['items'][0]['version'] == original.version
    service.close()


def test_positive_stock_with_missing_other_campaign_states_is_unconfirmed_instead_of_default_stockout():
    from erp_web.schemas.online_products import StockScope
    from erp_web.services.online_product_listing import warehouse_projection
    row = product(1, raw_status='NO_STOCKS', markets=[MarketSnapshot(id='2', site_id='2', raw_status='NO_STOCKS')],
        stocks=[StockScope(id='economy', label='Economy', quantity=None), StockScope(id='express', label='Express', quantity=576)])
    assert warehouse_projection(row).raw_status == 'unknown'
    assert warehouse_projection(row).sale_state == 'unknown'
    assert row.raw_status == 'NO_STOCKS'


def test_hidden_market_does_not_override_visible_published_market():
    from erp_web.services.online_product_listing import warehouse_projection
    row = product(1, sale_state='paused', markets=[
        MarketSnapshot(id='2', site_id='2', raw_status='PUBLISHED', raw_sub_status=['hidden']),
        MarketSnapshot(id='3', site_id='3', raw_status='PUBLISHED')])
    assert warehouse_projection(row).sale_state == 'active'
    assert warehouse_projection(row).raw_status == 'PUBLISHED'


def test_campaign_group_uses_its_confirmed_hidden_state():
    from erp_web.services.online_product_listing import warehouse_projection
    row = product(1, sale_state='paused', markets=[MarketSnapshot(id='2', site_id='2', raw_status='NO_STOCKS')],
                  stocks=[{'id':'campaign','label':'仓库组','quantity':0}],
                  raw_status='NO_STOCKS')
    row.account_id = '1:2'
    row.snapshot['hidden'] = True
    assert warehouse_projection(row).sale_state == 'paused'


def test_listing_page_and_summary_sort_newest_published_first_across_timezones_and_groups():
    """跨时区发布时间按 UTC 倒序排列；合卡按组内最新发布 SKU 排序且组内成员同步倒序，缺失发布时间排后。"""
    def priced(number, updated_at, group=None):
        row = product(number, group)
        row.snapshot["offer"]["basicPrice"] = {"updatedAt": updated_at}
        return row

    rows = [
        product(1, synced_at="2026-12-05T00:00:00Z"),  # 无发布时间，尽管同步最新仍排最后
        priced(2, "2026-11-01T15:00:00+03:00", "组-旧"),  # 12:00Z
        priced(3, "2026-10-01T00:00:00Z", "组-新"),
        priced(4, "2026-11-01T21:30:00+08:00", "组-新"),  # 13:30Z
        priced(5, "2026-11-01T12:30:00Z"),  # 12:30Z
        product(6, synced_at="", basic_synced_at="2026-12-06T00:00:00Z"),  # 无发布时间，基础同步更新，排在 id-1 前
    ]
    before = [row.model_dump() for row in rows]
    listed = page(rows)
    assert [row["id"] for row in listed["items"]] == ["id-4", "id-3", "id-5", "id-2", "id-6", "id-1"]
    assert listed["groups"][0]["kind"] == "group" and listed["groups"][0]["item_ids"] == ["id-4", "id-3"]
    assert listed["items"][0]["published_at"] == "2026-11-01T13:30:00Z"
    assert listed["items"][0]["published_at_source"] == "price_updated"
    summary_groups = compact_page(rows, view="groups")
    assert [item["id"] for item in summary_groups["items"]] == ["id-4", "id-5", "id-2", "id-6", "id-1"]
    assert summary_groups["items"][0]["published_at"] == "2026-11-01T13:30:00Z"
    summary_listings = compact_page(rows, view="listings")
    assert [item["id"] for item in summary_listings["items"]] == ["id-4", "id-3", "id-5", "id-2", "id-6", "id-1"]
    projected = project_listing_fields(rows[3], ["published_at", "published_at_source"])
    assert projected["values"] == {"published_at": "2026-11-01T13:30:00Z", "published_at_source": "price_updated"}
    # 纯投影不得原地修改调用方入参。
    assert [row.model_dump() for row in rows] == before


def test_legacy_mercadolibre_and_ozon_snapshots_sort_by_platform_created_at_in_list_only(monkeypatch):
    """历史快照无顶层 published_at 时，list_only 投影仍能读取平台原生创建时间并按最新在前排序。"""
    import json

    app = get_context()
    monkeypatch.setattr(app.config, "load_store_config", lambda: {
        "mercadolibre": {"user_id": "ml-1"},
        "ozon": {"client_id": "oz-1"},
    })
    service = OnlineProductService(app, adapter_factories={}, start_worker=False)
    try:
        legacy_rows = [
            ("ml-old", "mercadolibre", "ml-1", "CBT100", "2026-12-02T00:00:00Z", {
                "id": "ml-old", "platform": "mercadolibre", "account_id": "ml-1", "remote_id": "CBT100",
                "model": "traditional_global_items", "title": "旧款", "synced_at": "2026-12-02T00:00:00Z",
                "snapshot": {"parent": {"date_created": "2026-05-04T02:23:36.33Z"}},
            }),
            ("ml-new", "mercadolibre", "ml-1", "CBT200", "2026-12-01T00:00:00Z", {
                "id": "ml-new", "platform": "mercadolibre", "account_id": "ml-1", "remote_id": "CBT200",
                "model": "traditional_global_items", "title": "新款", "synced_at": "2026-12-01T00:00:00Z",
                "snapshot": {"parent": {"date_created": "2026-09-01T14:05:17.275Z"}},
            }),
            ("ml-up", "mercadolibre", "ml-1", "CBT300", "2026-11-30T00:00:00Z", {
                "id": "ml-up", "platform": "mercadolibre", "account_id": "ml-1", "remote_id": "CBT300",
                "model": "user_products", "title": "最新 UP", "synced_at": "2026-11-30T00:00:00Z",
                "snapshot": {"parent": {}, "user_product": {"family_id": "fam-1", "date_created": "2026-10-10T08:00:00Z"}},
            }),
            ("oz-old", "ozon", "oz-1", "1001", "2026-12-02T00:00:00Z", {
                "id": "oz-old", "platform": "ozon", "account_id": "oz-1", "remote_id": "1001",
                "model": "ozon_product", "title": "Ozon 旧款", "synced_at": "2026-12-02T00:00:00Z",
                "snapshot": {"info": {"id": 1001, "created_at": "2026-06-01T00:00:00Z"}},
            }),
            ("oz-new", "ozon", "oz-1", "1002", "2026-12-01T00:00:00Z", {
                "id": "oz-new", "platform": "ozon", "account_id": "oz-1", "remote_id": "1002",
                "model": "ozon_product", "title": "Ozon 新款", "synced_at": "2026-12-01T00:00:00Z",
                "snapshot": {"info": {"id": 1002, "created_at": "2026-11-15T10:30:00Z"}},
            }),
        ]
        with app.db._connect() as conn:
            for lid, plat, acc, rid, sa, payload in legacy_rows:
                conn.execute(
                    "INSERT INTO online_listings(id,platform,account_id,remote_id,version,snapshot_json,synced_at) VALUES(?,?,?,?,?,?,?)",
                    (lid, plat, acc, rid, "v1", json.dumps(payload), sa),
                )
            conn.commit()
        ml_list = service.list("mercadolibre", list_only=True)
        assert [row["id"] for row in ml_list["items"]] == ["ml-up", "ml-new", "ml-old"]
        assert all(row["published_at_source"] == "platform" for row in ml_list["items"])
        assert [row.id for row in OnlineReadResult.model_validate(service.read_page("mercadolibre")).items] == ["ml-up", "ml-new", "ml-old"]
        oz_list = service.list("ozon", list_only=True)
        assert [row["id"] for row in oz_list["items"]] == ["oz-new", "oz-old"]
        assert oz_list["items"][0]["published_at"] == "2026-11-15T10:30:00Z"
        assert oz_list["items"][0]["published_at_source"] == "platform"
    finally:
        service.close()


def test_yandex_price_edit_keeps_initial_published_at_and_local_publish_beats_price_time(monkeypatch):
    """Yandex 后续改价不覆盖首次同步的基础价参考时间；本地发布任务按 business_id 严格隔离且优先级高于改价时间。"""
    import json

    app = get_context()
    monkeypatch.setattr(app.config, "load_store_config", lambda: {
        "yandex": {"business_id": "biz-1", "campaign_id": "camp-1"},
    })
    service = OnlineProductService(app, adapter_factories={}, start_worker=False)
    try:
        old_item = OnlineListing(
            id="yx-old", remote_id="SKU-OLD", platform="yandex", account_id="biz-1:camp-1",
            model="business_offer", title="老商品",
            snapshot={"offer": {"offerId": "SKU-OLD", "basicPrice": {"updatedAt": "2026-10-10T10:00:00+03:00"}}},
        )
        new_item = OnlineListing(
            id="yx-new", remote_id="SKU-NEW", platform="yandex", account_id="biz-1:camp-1",
            model="business_offer", title="新商品",
            snapshot={"offer": {"offerId": "SKU-NEW", "basicPrice": {"updatedAt": "2026-11-20T10:00:00+03:00"}}},
        )
        unpriced_local = OnlineListing(
            id="yx-local", remote_id="SKU-LOCAL", platform="yandex", account_id="biz-1:camp-1",
            model="business_offer", title="本地已发无价商品",
            snapshot={"offer": {"offerId": "SKU-LOCAL"}},
        )
        service.store.save_many([old_item, new_item, unpriced_local])
        version_before = service.store.get("yx-old").version

        # 模拟老商品后续调价：basicPrice.updatedAt 变为 2026-12-06，但首次参考时间保持 2026-10-10T07:00:00Z。
        job = service.store.enqueue("yandex", "biz-1:camp-1", "sync", "*", {"catalog": "current"}, "lease-key-1")
        lease = service.store.claim(service.owner)
        assert lease and lease["id"] == job["id"]
        edited_old = old_item.model_copy(deep=True)
        edited_old.snapshot = {"offer": {"offerId": "SKU-OLD", "basicPrice": {"updatedAt": "2026-12-06T12:00:00+03:00"}}}
        service.store.save_basic_many([edited_old], lease=lease)
        hot_old = old_item.model_copy(deep=True)
        hot_old.snapshot = {"default_price": {"updatedAt": "2026-12-07T12:00:00+03:00"}}
        service.store.save_hot_many([hot_old], lease=lease)
        stored_old = service.store.get("yx-old")
        assert stored_old.published_at == "2026-10-10T07:00:00Z"
        assert stored_old.published_at_source == "price_updated"
        assert stored_old.version == version_before

        # 写入本地发布任务：
        # 1) 同 business_id 成功/待确认记录 -> 生效（SKU-LOCAL=2026-11-05Z，SKU-OLD 优先取 offer_mapping.at=2026-09-20Z）
        # 2) 不同 business_id 记录 -> 忽略（不得串店覆盖 SKU-NEW）
        # 3) 失败 SKU 且未完成 offer_mapping -> 忽略
        with app.db._connect() as conn:
            conn.execute(
                """INSERT INTO publish_jobs(job_id,idempotency_key,product_id,draft_id,platform,status,stage,attempts,error,payload_json,created_at,updated_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                ("pj-1", "k-1", "p1", "d1", "yandex", "completed", "finished", 1, "", json.dumps({
                    "platforms": {"yandex": {"status": "partial", "result": {"sku_results": [
                        {"offer_id": "SKU-OLD", "status": "published", "result": {
                            "business_id": "biz-1",
                            "checkpoint": {"business_id": "biz-1", "completed_steps": ["offer_mapping"],
                                           "evidence": {"offer_mapping": {"at": "2026-09-20T08:00:00Z"}}},
                        }},
                        {"offer_id": "SKU-NEW", "status": "failed", "result": {"business_id": "biz-1"}},
                    ]}}},
                    "approved_publications": {"yandex": {"payload": {"items": [
                        {"sku": "SKU-OLD", "payload": {"business_id": "biz-1", "offer_id": "SKU-OLD"}},
                        {"sku": "SKU-NEW", "payload": {"business_id": "biz-1", "offer_id": "SKU-NEW"}},
                    ]}}},
                }), "2026-09-20T07:59:00Z", "2026-09-20T08:05:00Z"),
            )
            conn.execute(
                """INSERT INTO publish_jobs(job_id,idempotency_key,product_id,draft_id,platform,status,stage,attempts,error,payload_json,created_at,updated_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                ("pj-2", "k-2", "p2", "d2", "yandex", "outcome_unknown", "outcome_unknown", 1, "", json.dumps({
                    "platforms": {"yandex": {"status": "outcome_unknown"}},
                    "approved_publications": {"yandex": {"payload": {"items": [
                        {"sku": "SKU-LOCAL", "payload": {"business_id": "biz-1", "offer_id": "SKU-LOCAL"}},
                    ]}}},
                }), "2026-11-05T04:00:00Z", "2026-11-05T04:01:00Z"),
            )
            conn.execute(
                """INSERT INTO publish_jobs(job_id,idempotency_key,product_id,draft_id,platform,status,stage,attempts,error,payload_json,created_at,updated_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                ("pj-other", "k-3", "p3", "d3", "yandex", "completed", "finished", 1, "", json.dumps({
                    "platforms": {"yandex": {"status": "success"}},
                    "approved_publications": {"yandex": {"payload": {"items": [
                        {"sku": "SKU-NEW", "payload": {"business_id": "biz-OTHER", "offer_id": "SKU-NEW"}},
                    ]}}},
                }), "2025-01-01T00:00:00Z", "2025-01-01T00:01:00Z"),
            )
            conn.commit()

        listed = service.list("yandex", list_only=True)
        assert [(row["id"], row["published_at"], row["published_at_source"]) for row in listed["items"]] == [
            ("yx-new", "2026-11-20T07:00:00Z", "price_updated"),
            ("yx-local", "2026-11-05T04:00:00Z", "local_publish"),
            ("yx-old", "2026-09-20T08:00:00Z", "local_publish"),
        ]
        # detail 与 AI read_page 保持一致，且只读查询不改写数据库快照。
        assert service.detail("yx-old")["item"]["published_at"] == "2026-09-20T08:00:00Z"
        assert [row.id for row in OnlineReadResult.model_validate(service.read_page("yandex")).items] == [
            "yx-new", "yx-local", "yx-old",
        ]
        assert service.store.get("yx-old").published_at_source == "price_updated"
    finally:
        service.close()


def test_selection_is_intersection_across_pages_and_never_expands_group():
    rows = [product(i, "A", raw_status="active" if i < 3 else "paused") for i in range(10)]
    rows.extend(product(i, raw_status="active") for i in range(10, 40))
    ids = tuple(row.id for row in rows[:10]) + ("id-39", "removed")
    result = page(rows, selection_ids=ids, status="active")
    assert result["groups"][0]["total_count"] == 10
    assert result["groups"][0]["item_ids"] == list(ids[:3])
    assert result["matched_ids"] == [*ids[:3], "id-39"]
    assert result["hidden_ids"] == list(ids[3:10])
    assert result["unavailable_ids"] == ["removed"]
    assert all("snapshot" not in row for row in result["selected_items"])
    reset = page(rows, page=99, clamp_page=True, selection_ids=tuple(result["matched_ids"]))
    assert reset["page"] == 2
    assert reset["matched_ids"] == result["matched_ids"]
