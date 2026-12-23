"""草稿 6 步准备进度、类目禁售落库与动态名单核对回归。"""

from __future__ import annotations

import pytest

from erp_web.context import get_context
from erp_web.facades import category_facade
from erp_web.runtime_units.category_capabilities import match_category
from erp_web.schemas.draft_capabilities import DraftQueryRequest
from erp_web.schemas.market_prepare_capabilities import CategoryMatchRequest
from erp_web.services.capability_errors import BusinessCapabilityError
from erp_web.services.draft_query_service import query_drafts


def _save_forbidden_list(*pairs: tuple[str, str]) -> None:
    get_context().config.shared_config.save_forbidden_categories(
        {
            "platform": "yandex",
            "filename": "forbidden-test.xlsx",
            "imported_at": "2026-11-28T00:00:00Z",
            "categories": [
                {"category_id": cid, "name": name}
                for cid, name in pairs
            ],
        }
    )


def _seed_product_and_draft(
    product_id: str,
    draft_id: str,
    *,
    platform: str = "yandex",
    site: str = "global",
    target_sites: list[dict] | None = None,
    draft_extra: dict | None = None,
    image_pool: list[dict] | None = None,
) -> dict:
    app = get_context()
    targets = target_sites or [
        {"platform": platform, "site": site, "language": "ru-RU"}
    ]
    draft_payload = {
        "draft_id": draft_id,
        "enabled": True,
        "platform": platform,
        "site": site,
        "language": "ru-RU",
        "target_sites": targets,
        "sku_items": [{"sku_id": "sku-1", "selected": True}],
        **(draft_extra or {}),
    }
    app.products.save_product(
        {
            "product_id": product_id,
            "name": f"测试商品 {product_id}",
            "source": {
                "source_platform": "1688",
                "title": f"测试商品 {product_id}",
                "image_pool": image_pool or [],
            },
            "sku_items": [
                {
                    "id": "sku-1",
                    "name": "默认规格",
                    "cost_cny": "15",
                    "active": True,
                }
            ],
            "drafts": {platform: draft_payload},
        }
    )
    return app.db.load_draft_model(draft_id)


def _row_by_id(rows: list[dict], draft_id: str) -> dict:
    return next(row for row in rows if row["draft_id"] == draft_id)


def test_multimarket_draft_shows_category_forbidden_when_any_market_is_forbidden(monkeypatch) -> None:
    app = get_context()
    _save_forbidden_list(("13793701", "Удобрения и уход за растениями"))
    monkeypatch.setattr(
        app.category_catalog.provider_for("yandex"),
        "cached_category_ancestor_ids",
        lambda category_id, **kw: ("90401", "13793701") if str(category_id) == "60491375" else (),
    )
    _seed_product_and_draft(
        "prod-multi-ban",
        "draft-multi-ban",
        platform="ozon",
        site="global",
        target_sites=[
            {
                "platform": "ozon",
                "site": "global",
                "language": "ru-RU",
                "category_id": "17028922",
                "description_category_id": "17028922",
                "attributes": {"85": "BrandX"},
            },
            {
                "platform": "yandex",
                "site": "global",
                "language": "ru-RU",
                "category_id": "60491375",
            },
        ],
        draft_extra={
            "title": "Локализованный заголовок",
            "description": "Подробное описание товара",
            "images": [{"asset_id": "img-1", "role": "main", "order": 0}],
            "image_preparation": {"mode": "generated", "fingerprint": "fp-1"},
        },
    )

    list_row = _row_by_id(app.products.load_draft_list_rows("all"), "draft-multi-ban")
    full_row = _row_by_id(app.products.load_drafts_index("all"), "draft-multi-ban")
    for row in (list_row, full_row):
        assert row["status"] == "category_forbidden"
        assert row["publish_state"] == "unpublished"
        progress = row["progress"]
        assert progress["forbidden"] is True
        assert progress["status_code"] == "category_forbidden"
        assert progress["status_label"] == "禁售类目"
        assert progress["prep_stage"] == "category_forbidden"
        assert "13793701" in progress["alert"]
        steps_by_key = {step["key"]: step for step in progress["steps"]}
        assert steps_by_key["category"]["state"] == "blocked"
        assert steps_by_key["copy"]["state"] == "done"
        assert steps_by_key["images"]["state"] == "done"
        markets_by_platform = {m["platform"]: m for m in progress["markets"]}
        assert markets_by_platform["yandex"]["forbidden"] is True
        assert markets_by_platform["yandex"]["status_label"] == "禁售类目"
        assert markets_by_platform["ozon"]["forbidden"] is False

    # 移除禁售的 Yandex 市场后，草稿立刻退出「禁售类目」并展示 Ozon 真实准备进度
    current = app.db.load_draft_model("draft-multi-ban")
    _, error, status = app.products.save_draft_content(
        {
            "draft_id": "draft-multi-ban",
            "updated_at": current["updated_at"],
            "target_sites": [current["target_sites"][0]],
        }
    )
    assert error is None and status == 200
    after_row = _row_by_id(app.products.load_draft_list_rows("all"), "draft-multi-ban")
    assert after_row["progress"]["forbidden"] is False
    assert after_row["progress"]["prep_stage"] == "preparing"
    assert after_row["progress"]["completed_steps"] == 4


def test_category_match_persists_forbidden_block_and_unbans_when_rule_removed() -> None:
    app = get_context()
    _save_forbidden_list(("13793701", "Удобрения и уход за растениями"))
    _seed_product_and_draft("prod-ai-ban", "draft-ai-ban", platform="yandex", site="global")

    def fake_matcher(_product, _draft, _target):
        return {
            "ok": True,
            "status": "unresolved",
            "failure": {
                "code": "CATEGORY_FORBIDDEN_NO_ALTERNATIVE",
                "message": "最匹配的类目属于禁售范围，且无合规替代类目：60491375（上级类目 13793701 在禁售名单中）",
                "details": {
                    "matched_category_ids": ["60491375"],
                    "matched_forbidden_ids": ["13793701"],
                },
            },
            "candidates": [],
        }

    with pytest.raises(BusinessCapabilityError) as exc_info:
        match_category(
            CategoryMatchRequest(draft_id="draft-ai-ban", target_platform="yandex", site="global"),
            product_store=app.products,
            matcher=fake_matcher,
        )
    assert exc_info.value.code == "CATEGORY_FORBIDDEN_NO_ALTERNATIVE"

    # 即使未写入 category_id，草稿箱与 AI 查询也能直接识别禁售类目
    row = _row_by_id(app.products.load_draft_list_rows("all"), "draft-ai-ban")
    assert row["status"] == "category_forbidden"
    assert row["progress"]["forbidden"] is True
    assert row["progress"]["status_label"] == "禁售类目"
    assert "13793701" in row["progress"]["alert"]

    query_res = query_drafts(
        DraftQueryRequest(scope="active", view="summary"),
        product_store=app.products,
        snapshot_repository=app.draft_query_snapshots,
    )
    queried = next(item for item in query_res.items if item.draft_id == "draft-ai-ban")
    assert queried.readiness.forbidden is True
    assert queried.readiness.prep_stage == "category_forbidden"

    # 管理员从禁售名单移除 13793701 后，不再误报禁售
    _save_forbidden_list(("999999", "其他禁售类目"))
    unbanned = _row_by_id(app.products.load_draft_list_rows("all"), "draft-ai-ban")
    assert unbanned["progress"]["forbidden"] is False
    assert unbanned["progress"]["prep_stage"] == "pending"


def test_http_category_match_facade_persists_forbidden_block(monkeypatch) -> None:
    app = get_context()
    _save_forbidden_list(("13793701", "Удобрения и уход за растениями"))
    _seed_product_and_draft("prod-http-ban", "draft-http-ban", platform="yandex", site="global")
    monkeypatch.setattr(category_facade, "require_model_platform", lambda *a, **k: None)
    monkeypatch.setattr(
        category_facade,
        "match_category",
        lambda *a, **k: {
            "ok": True,
            "status": "unresolved",
            "failure": {
                "code": "CATEGORY_FORBIDDEN_NO_ALTERNATIVE",
                "message": "最匹配的类目属于禁售范围：13793701",
                "details": {"matched_forbidden_ids": ["13793701"]},
            },
            "candidates": [],
        },
    )
    payload, status = category_facade.category_match_payload(
        {"draft_id": "draft-http-ban", "platform": "yandex", "site": "global"}
    )
    assert status == 200 and payload["status"] == "unresolved"
    row = _row_by_id(app.products.load_draft_list_rows("all"), "draft-http-ban")
    assert row["progress"]["forbidden"] is True
    assert row["status"] == "category_forbidden"


def test_draft_progress_tracks_all_six_steps_and_keeps_precheck_not_ready_in_unpublished() -> None:
    app = get_context()
    # 1. 待准备
    _seed_product_and_draft("prod-pending", "draft-pending", platform="ozon", site="global")
    pending_row = _row_by_id(app.products.load_draft_list_rows("all"), "draft-pending")
    assert pending_row["progress"]["prep_stage"] == "pending"
    assert pending_row["progress"]["completed_steps"] == 0

    # 2. 待确认（图片手工改动 + 属性待复核）
    _seed_product_and_draft(
        "prod-attn",
        "draft-attn",
        platform="ozon",
        site="global",
        target_sites=[
            {
                "platform": "ozon",
                "site": "global",
                "language": "ru-RU",
                "category_id": "17028922",
                "attributes": {"85": "BrandX"},
                "validation_errors": [
                    {"code": "NEED_REVIEW_ATTRIBUTES", "field": "attributes.85", "message": "请复核品牌"}
                ],
            }
        ],
        draft_extra={
            "title": "Заголовок",
            "description": "Описание",
            "images": [{"asset_id": "img-1", "role": "main", "order": 0}],
            "images_manually_modified_at": "2026-11-28T08:00:00Z",
        },
    )
    attn_row = _row_by_id(app.products.load_draft_list_rows("all"), "draft-attn")
    assert attn_row["progress"]["prep_stage"] == "needs_confirmation"
    attn_steps = {s["key"]: s["state"] for s in attn_row["progress"]["steps"]}
    assert attn_steps["images"] == "attention"
    assert attn_steps["attributes"] == "attention"

    # 3. 预检未通过留在「待发布」，而非归入「发布失败」
    _seed_product_and_draft(
        "prod-not-ready",
        "draft-not-ready",
        platform="ozon",
        site="global",
        target_sites=[
            {
                "platform": "ozon",
                "site": "global",
                "language": "ru-RU",
                "category_id": "17028922",
                "attributes": {"85": "BrandX"},
                "status": "not_ready",
                "publish_status": "not_ready",
                "last_precheck": {
                    "ok": False,
                    "errors": [
                        {"code": "REQUIRED_ATTRIBUTE_MISSING", "field": "attributes.99", "message": "缺少必填属性"},
                    ],
                },
            }
        ],
        draft_extra={
            "status": "not_ready",
            "publish_status": "not_ready",
            "title": "Заголовок",
            "description": "Описание",
            "images": [{"asset_id": "img-1", "role": "main", "order": 0}],
            "image_preparation": {"mode": "kept", "fingerprint": "fp-2"},
            "sku_items": [
                {
                    "sku_id": "sku-1",
                    "selected": True,
                    "pricing": {"applied": True, "targets": {"ozon:global": {"applied_price": {"amount": "999", "currency": "RUB"}}}},
                }
            ],
        },
    )
    nr_row = _row_by_id(app.products.load_draft_list_rows("all"), "draft-not-ready")
    assert nr_row["publish_state"] == "unpublished"
    assert nr_row["progress"]["prep_stage"] == "not_ready"
    assert nr_row["progress"]["status_label"] == "预检未通过 (1)"
    nr_steps = {s["key"]: s["state"] for s in nr_row["progress"]["steps"]}
    assert nr_steps["attributes"] == "blocked"
    assert nr_steps["pricing"] == "done"
    assert nr_steps["precheck"] == "blocked"

    # 4. 可发布（6/6 全绿）
    _seed_product_and_draft(
        "prod-ready",
        "draft-ready",
        platform="ozon",
        site="global",
        target_sites=[
            {
                "platform": "ozon",
                "site": "global",
                "language": "ru-RU",
                "category_id": "17028922",
                "attributes": {"85": "BrandX"},
                "status": "ready_to_publish",
                "publish_status": "ready",
                "last_precheck": {"ok": True, "errors": []},
            }
        ],
        draft_extra={
            "status": "ready_to_publish",
            "publish_status": "ready",
            "title": "Заголовок",
            "description": "Описание",
            "images": [{"asset_id": "img-1", "role": "main", "order": 0}],
            "image_preparation": {"mode": "generated", "fingerprint": "fp-3"},
            "sku_items": [
                {
                    "sku_id": "sku-1",
                    "selected": True,
                    "pricing": {"applied": True, "targets": {"ozon:global": {"applied_price": {"amount": "999", "currency": "RUB"}}}},
                }
            ],
        },
    )
    ready_row = _row_by_id(app.products.load_draft_list_rows("all"), "draft-ready")
    assert ready_row["progress"]["prep_stage"] == "ready_to_publish"
    assert ready_row["progress"]["completed_steps"] == 6
    assert all(step["state"] == "done" for step in ready_row["progress"]["steps"])


def test_draft_image_progress_turns_green_on_ui_adopted_processed_images_and_confirm_keep() -> None:
    from erp_web.facades import image_facade, product_facade
    from erp_web.product_model.draft_progress import compute_draft_progress

    app = get_context()
    # 1. 页面采用 AI 生成图（即使写入了 images_manually_modified_at 且无 image_preparation），图步直接变绿
    _seed_product_and_draft("prod-ui-gen", "draft-ui-gen", platform="ozon", site="global")
    prod = app.products.load_product_from_index("prod-ui-gen", "")
    prod["source"]["image_pool"] = [
        {"id": "raw-1", "url": "https://img.test/raw-1.jpg", "origin": "1688"},
        {"id": "raw-2", "url": "https://img.test/raw-2.jpg", "origin": "1688"},
        {"id": "gen-1", "url": "https://img.test/gen-1.jpg", "origin": "ai_generated"},
    ]
    app.products.save_product(prod)

    draft = app.products.draft_record("draft-ui-gen")
    assert draft is not None
    saved, status = product_facade.save_draft_payload(
        {"draft": {**draft, "images": [{"asset_id": "gen-1", "role": "main", "order": 0}]}}
    )
    assert status == 200 and saved["draft"]["images_manually_modified_at"]
    gen_row = _row_by_id(app.products.load_draft_list_rows("all"), "draft-ui-gen")
    gen_steps = {s["key"]: s for s in gen_row["progress"]["steps"]}
    assert gen_steps["images"]["state"] == "done"
    assert "加工/上传图" in gen_steps["images"]["summary"]

    # 2. 仅有原图时为 partial；手工确认保留原图后立即变绿（mode='kept'）
    _seed_product_and_draft(
        "prod-raw-keep",
        "draft-raw-keep",
        platform="ozon",
        site="global",
        draft_extra={"images": [{"asset_id": "raw-1", "role": "main", "order": 0}]},
    )
    raw_row = _row_by_id(app.products.load_draft_list_rows("all"), "draft-raw-keep")
    assert {s["key"]: s["state"] for s in raw_row["progress"]["steps"]}["images"] == "partial"

    keep_draft = app.products.draft_record("draft-raw-keep")
    assert keep_draft is not None
    kept_res, keep_status = image_facade.confirm_keep_draft_images_payload(
        {"draft_id": "draft-raw-keep", "updated_at": keep_draft["updated_at"]}
    )
    assert keep_status == 200
    assert kept_res["draft"]["image_preparation"]["mode"] == "kept"
    kept_row = _row_by_id(app.products.load_draft_list_rows("all"), "draft-raw-keep")
    assert {s["key"]: s["state"] for s in kept_row["progress"]["steps"]}["images"] == "done"

    # 3. 确认保留后，如再次手工换成另一张未加工原图，旧 kept 状态被清空并回到 attention，不误报绿色
    latest_keep = app.products.draft_record("draft-raw-keep")
    assert latest_keep is not None
    swapped, swap_status = product_facade.save_draft_payload(
        {"draft": {**latest_keep, "images": [{"asset_id": "raw-2", "role": "main", "order": 0}]}}
    )
    assert swap_status == 200 and swapped["draft"]["image_preparation"] == {}
    swapped_row = _row_by_id(app.products.load_draft_list_rows("all"), "draft-raw-keep")
    assert {s["key"]: s["state"] for s in swapped_row["progress"]["steps"]}["images"] == "attention"

    # 4. 清空全部图片时始终为 pending，即使历史残留 image_preparation 也不误报绿色
    assert compute_draft_progress(
        {
            "title": "T",
            "has_description": True,
            "image_count": 0,
            "processed_image_count": 0,
            "image_preparation_mode": "generated",
            "images_manually_modified_at": "",
            "selected_sku_pricing": [],
            "targets": [{"platform": "ozon", "site": "global"}],
        }
    )["steps"][2]["state"] == "pending"


def test_reset_draft_images_restores_original_images_clears_state_and_dismisses_batches() -> None:
    import pytest
    from erp_web.facades import image_facade, product_facade
    from erp_web.product_model.image_preparation import image_preparation_status
    from erp_web.schemas.image_batches import ImageBatch, ImageBatchItem
    from erp_web.schemas.requests import RequestValidationError

    app = get_context()
    _seed_product_and_draft("prod-reset-img", "draft-reset-img", platform="ozon", site="global")
    prod = app.products.load_product_from_index("prod-reset-img", "")
    prod["source"]["image_pool"] = [
        {"id": "raw-1", "url": "https://img.test/raw-1.jpg", "origin": "1688", "is_main": True, "order": 0},
        {"id": "raw-2", "url": "https://img.test/raw-2.jpg", "origin": "1688", "order": 1},
        {"id": "sku-raw-1", "url": "https://img.test/sku-raw-1.jpg", "origin": "1688", "is_sku": True, "order": 2},
        {"id": "gen-1", "url": "https://img.test/gen-1.jpg", "origin": "ai_generated", "derived_from_id": "raw-1", "order": 3},
        {"id": "gen-sku-1", "url": "https://img.test/gen-sku-1.jpg", "origin": "ai_generated", "derived_from_id": "sku-raw-1", "order": 4},
        {"id": "upload-1", "url": "https://img.test/upload-1.jpg", "origin": "local_upload", "order": 5},
    ]
    prod["sku_items"] = [
        {"id": "sku-1", "name": "红色", "image_asset_id": "sku-raw-1", "active": True},
    ]
    app.products.save_product(prod)

    draft = app.products.draft_record("draft-reset-img")
    assert draft is not None
    saved, status = product_facade.save_draft_payload(
        {
            "draft": {
                **draft,
                "images": [
                    {"asset_id": "gen-1", "role": "main", "order": 0},
                    {"asset_id": "upload-1", "role": "detail", "order": 1},
                ],
                "sku_items": [
                    {
                        "sku_id": "sku-1",
                        "selected": True,
                        "overrides": {"image_asset_id": "gen-sku-1"},
                    }
                ],
            }
        }
    )
    assert status == 200
    assert saved["draft"]["images_manually_modified_at"]

    # 版本冲突拒绝重置
    conflict_res, conflict_status = image_facade.reset_draft_images_payload(
        {"draft_id": "draft-reset-img", "updated_at": "stale-version"}
    )
    assert conflict_status == 409
    assert conflict_res["error_code"] == "VERSION_CONFLICT"

    # 有进行中图片批次时拒绝重置
    running_batch = ImageBatch(
        conversation_id="batch-reset-running",
        product_id="prod-reset-img",
        draft_id="draft-reset-img",
        prompt="生成套图",
        items=[ImageBatchItem(index=0, source_id="raw-1", status="running")],
        created_at="2026-12-01T00:00:00+00:00",
        updated_at="2026-12-01T00:00:00+00:00",
    )
    app.image_batches.create(running_batch)
    with pytest.raises(RequestValidationError) as exc_info:
        image_facade.reset_draft_images_payload(
            {"draft_id": "draft-reset-img", "updated_at": saved["draft"]["updated_at"]}
        )
    assert exc_info.value.status_code == 409
    assert exc_info.value.error_code == "DRAFT_IMAGES_BUSY"

    # 批次结束后执行恢复原图
    app.image_batches.update_item("batch-reset-running", 0, status="success", result_asset_ids=["gen-1"])
    reset_res, reset_status = image_facade.reset_draft_images_payload(
        {"draft_id": "draft-reset-img", "updated_at": saved["draft"]["updated_at"]}
    )
    assert reset_status == 200
    assert reset_res["image_batch"] is None
    reset_draft = reset_res["draft"]
    assert [ref["asset_id"] for ref in reset_draft["images"]] == ["raw-1", "raw-2"]
    assert "image_asset_id" not in (reset_draft["sku_items"][0].get("overrides") or {})
    assert reset_draft["images_manually_modified_at"] == ""
    assert reset_draft["image_preparation"] == {}

    # 素材池保留已生成素材，不影响其他草稿与素材复用
    latest_product = app.products.load_product_from_index("prod-reset-img", "")
    pool_ids = {item["id"] for item in latest_product["source"]["image_pool"]}
    assert {"raw-1", "raw-2", "sku-raw-1", "gen-1", "gen-sku-1", "upload-1"} <= pool_ids

    # 历史批次从当前草稿工作台隐藏，但仍可按 conversation_id 追溯
    assert app.image_batches.latest_for_draft("draft-reset-img") is None
    assert app.image_batches.get("batch-reset-running") is not None

    # 准备状态与列表进度彻底回到未加工初始状态
    prep = image_preparation_status(latest_product, reset_draft)
    assert prep["status"] == "unprocessed"
    assert prep["manually_modified"] is False
    reset_row = _row_by_id(app.products.load_draft_list_rows("all"), "draft-reset-img")
    assert {s["key"]: s["state"] for s in reset_row["progress"]["steps"]}["images"] == "partial"


def test_draft_progress_tracks_copy_basis_staleness_and_manual_confirmation() -> None:
    app = get_context()
    from erp_web.product_model.merge_model import apply_copy_payload_to_draft

    product_payload = {
        "product_id": "prod-copy-cov",
        "name": "密封盒",
        "source": {"source_platform": "1688", "title": "密封盒"},
        "sku_items": [
            {"id": "s1", "name": "500ml", "options": {"容量": "500ml"}, "cost_cny": "10", "active": True},
            {"id": "s2", "name": "1000ml", "options": {"容量": "1000ml"}, "cost_cny": "15", "active": True},
        ],
        "drafts": {
            "yandex": {
                "draft_id": "draft-copy-cov",
                "enabled": True,
                "platform": "yandex",
                "site": "global",
                "language": "ru-RU",
                "target_sites": [{"platform": "yandex", "site": "global", "language": "ru-RU"}],
                "sku_items": [
                    {"sku_id": "s1", "selected": True, "sku": "S1"},
                    {"sku_id": "s2", "selected": False, "sku": "S2"},
                ],
            }
        },
    }
    saved = app.products.save_product(product_payload)
    draft = app.db.load_draft_model("draft-copy-cov")
    apply_copy_payload_to_draft(
        draft,
        "yandex",
        {"title": "Контейнер 500 мл", "description": "Герметичный контейнер 500 мл."},
        product=saved,
    )
    _, err, status = app.products.save_draft_content(draft)
    assert err is None and status == 200

    # 1. 初始有效 copy_basis -> 文案步骤为 done
    row_ok = _row_by_id(app.products.load_draft_list_rows("all"), "draft-copy-cov")
    assert {s["key"]: s["state"] for s in row_ok["progress"]["steps"]}["copy"] == "done"

    # 2. 扩选 s2 后，SKU 勾选回执显式标明 copy_invalidated，且草稿列表与完整索引均把文案标为 attention
    cur = app.db.load_draft_model("draft-copy-cov")
    sel_res, sel_err, sel_status = app.products.update_draft_sku_selection(
        "draft-copy-cov",
        ["s1", "s2"],
        expected_draft_updated_at=cur["updated_at"],
    )
    assert sel_status == 200 and sel_err is None
    assert sel_res["copy_invalidated"] is True
    assert "copy" in sel_res["invalidated_items"]

    list_stale = _row_by_id(app.products.load_draft_list_rows("all"), "draft-copy-cov")
    full_stale = _row_by_id(app.products.load_drafts_index("all"), "draft-copy-cov")
    for row in (list_stale, full_stale):
        assert {s["key"]: s["state"] for s in row["progress"]["steps"]}["copy"] == "attention"

    # 3. 局部微调一处标点不自动宣告全组已核对 -> 仍为 attention
    cur2 = app.db.load_draft_model("draft-copy-cov")
    _, err2, status2 = app.products.save_draft_content(
        {
            "draft_id": "draft-copy-cov",
            "updated_at": cur2["updated_at"],
            "title": "Контейнер 500 мл!",
        }
    )
    assert err2 is None and status2 == 200
    still_stale = _row_by_id(app.products.load_draft_list_rows("all"), "draft-copy-cov")
    assert {s["key"]: s["state"] for s in still_stale["progress"]["steps"]}["copy"] == "attention"

    # 4. 显式人工核对（confirm_copy_coverage=True）后 -> 恢复 done
    cur3 = app.db.load_draft_model("draft-copy-cov")
    _, err3, status3 = app.products.save_draft_content(
        {
            "draft_id": "draft-copy-cov",
            "updated_at": cur3["updated_at"],
            "confirm_copy_coverage": True,
        }
    )
    assert err3 is None and status3 == 200
    confirmed_row = _row_by_id(app.products.load_draft_list_rows("all"), "draft-copy-cov")
    assert {s["key"]: s["state"] for s in confirmed_row["progress"]["steps"]}["copy"] == "done"

    # 5. 同 SKU ID 修改规格（500ml -> 750ml）同步刷新列表投影 -> 再次变为 attention
    profile = app.products.find_indexed_product("prod-copy-cov", include_drafts=False)
    profile["sku_items"][0]["options"] = {"容量": "750ml"}
    app.products.save_product_profile(profile)
    fact_changed_row = _row_by_id(app.products.load_draft_list_rows("all"), "draft-copy-cov")
    assert {s["key"]: s["state"] for s in fact_changed_row["progress"]["steps"]}["copy"] == "attention"
