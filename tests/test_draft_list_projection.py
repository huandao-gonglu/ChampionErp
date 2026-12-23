"""草稿列表写时投影 list_summary_json、存量懒回填、单次配置读取与集合 ETag/304 契约测试。"""
from __future__ import annotations

from contextlib import contextmanager
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import sqlite3
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import pytest

from erp_web.context import get_context
from erp_web.db import ErpDatabase, json_loads
from scripts.migrate_research_v18 import V17_SCHEMA_SQL, _REBUILDABLE_DERIVED_COLUMNS, migrate
from erp_web.http_handler import Handler
from erp_web.http_route_units import business_query_routes
from erp_web.services import image_media_service
from tests.image_hosting_test_utils import profile as make_s3_profile
from tests.test_erp_db import sample_product


def _seed_rich_draft(ctx) -> tuple[str, str]:
    product = sample_product()
    product["source"]["image_pool"] = [
        {
            "id": "img-src-1",
            "url": "https://example.test/src1.jpg",
            "origin": "source",
            "is_main": True,
            "selected": True,
            "order": 0,
        },
        {
            "id": "img-ai-1",
            "url": "https://example.test/ai1.jpg",
            "origin": "ai_translated",
            "is_main": False,
            "selected": True,
            "order": 1,
        },
    ]
    product["sku_items"] = [
        {
            "id": "sku-1",
            "name": "红色",
            "options": {"颜色": "红色"},
            "cost_cny": "30",
            "supplier_stock": "20",
            "active": True,
        }
    ]
    draft = {
        "draft_id": "d_summary_test",
        "product_id": product["product_id"],
        "source_product_id": product["product_id"],
        "platform": "yandex",
        "site": "global",
        "enabled": True,
        "title": "Умный термос",
        "description": "Подробное описание товара",
        "copy_generated_at": "2026-12-01T00:00:00Z",
        "copy_source": "ai",
        "images": [
            {"asset_id": "img-ai-1", "role": "main", "order": 0},
            {"asset_id": "img-src-1", "role": "detail", "order": 1},
        ],
        "image_preparation": {"mode": "generated"},
        "status": "preparing",
        "target_sites": [
            {
                "platform": "yandex",
                "site": "global",
                "language": "ru",
                "category_id": "90401",
                "category_path": "Товары для дома > Термосы",
                "attributes": {"BRAND": "Champion"},
                "validation_errors": [],
                "last_precheck": {"ok": True, "errors": [], "warnings": []},
                "status": "preparing",
            }
        ],
        "sku_items": [
            {
                "sku_id": "sku-1",
                "selected": True,
                "sku": "SKU-001",
                "stock": "10",
                "overrides": {},
                "attributes_by_target": {},
                "pricing": {
                    "applied": True,
                    "targets": {"yandex:global": {"amount": "1990", "currency": "RUB"}},
                },
                "publications": {},
            }
        ],
    }
    product["drafts"] = {"yandex": draft}
    product_id = ctx.db.upsert_product_model(product)
    return product_id, "d_summary_test"


def test_list_summary_written_on_mutations_and_lazy_backfilled_with_equivalence(app_dir: Path) -> None:
    ctx = get_context()
    product_id, draft_id = _seed_rich_draft(ctx)

    # 1) 写入即落盘 list_summary_json
    with ctx.db._connect() as conn:
        row = conn.execute(
            "SELECT updated_at, list_summary_json FROM platform_drafts WHERE draft_id = ?",
            (draft_id,),
        ).fetchone()
    assert row["list_summary_json"]
    summary = json_loads(row["list_summary_json"], {})
    assert summary["v"] == 2
    assert summary["title"] == "Умный термос"
    assert summary["image_asset_ids"] == ["img-ai-1", "img-src-1"]
    assert "sku_items" not in summary

    # 2) 配置禁售类目后，列表投影与全量读取在 6 步进度、禁售阻断与发布态上完全等价
    ctx.config.save_forbidden_categories(
        {"categories": [{"category_id": "90401", "name": "禁售测试类目"}]}
    )
    list_rows = ctx.products.load_draft_list_rows("all")
    full_rows = ctx.products.load_drafts_index("all")
    assert len(list_rows) == len(full_rows) == 1
    assert list_rows[0]["status"] == full_rows[0]["status"] == "category_forbidden"
    assert list_rows[0]["publish_state"] == full_rows[0]["publish_state"]
    assert list_rows[0]["progress"] == full_rows[0]["progress"]
    assert list_rows[0]["category_id"] == full_rows[0]["category_id"] == "90401"
    assert list_rows[0]["category_path"] == full_rows[0]["category_path"]
    assert list_rows[0]["target_sites"] == [
        {
            "platform": site["platform"],
            "site": site["site"],
            "language": site["language"],
            "sites_to_sell": site["sites_to_sell"],
        }
        for site in full_rows[0]["target_sites"]
    ]

    # 3) 清空 list_summary_json 模拟历史存量旧行，首次读取自动懒回填且不改 updated_at
    original_updated_at = row["updated_at"]
    with ctx.db._connect() as conn:
        conn.execute("UPDATE platform_drafts SET list_summary_json = '' WHERE draft_id = ?", (draft_id,))
        conn.commit()

    backfilled_rows = ctx.products.load_draft_list_rows("all")
    assert backfilled_rows[0]["progress"] == full_rows[0]["progress"]
    with ctx.db._connect() as conn:
        after_row = conn.execute(
            "SELECT updated_at, list_summary_json FROM platform_drafts WHERE draft_id = ?",
            (draft_id,),
        ).fetchone()
    assert after_row["updated_at"] == original_updated_at
    assert json_loads(after_row["list_summary_json"], {}).get("v") == 2

    # 4) update_sku_publication 写点也同步维护 list_summary_json
    ctx.db.update_sku_publication(
        draft_id,
        "sku-1",
        "yandex:global",
        {"status": "published", "offer_id": "OFFER-1"},
    )
    with ctx.db._connect() as conn:
        pub_summary = conn.execute(
            "SELECT list_summary_json FROM platform_drafts WHERE draft_id = ?",
            (draft_id,),
        ).fetchone()["list_summary_json"]
    assert json_loads(pub_summary, {}).get("v") == 2


def test_v17_migration_adds_list_summary_column_without_data_loss(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy.sqlite3"
    legacy_sql = V17_SCHEMA_SQL.replace(
        "    list_summary_json TEXT NOT NULL DEFAULT '',\n",
        "",
        1,
    )
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("BEGIN")
        for stmt in legacy_sql.split(";"):
            sql = stmt.strip()
            if sql:
                conn.execute(sql)
        conn.execute("PRAGMA user_version = 17")
        conn.execute(
            "INSERT INTO products (product_id, title, created_at, updated_at) VALUES (?, ?, ?, ?)",
            ("p-legacy", "老商品", "2026-01-01T00:00:00Z", "2026-01-01T00:00:00Z"),
        )
        conn.execute(
            "INSERT INTO platform_drafts (draft_id, product_id, platform, site, status, draft_json, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "d-legacy",
                "p-legacy",
                "ozon",
                "global",
                "claimed",
                json.dumps({"title": "老草稿标题", "description": "老描述", "sku_items": []}, ensure_ascii=False),
                "2026-01-01T00:00:00Z",
                "2026-01-01T00:00:00Z",
            ),
        )
        conn.commit()
    finally:
        conn.close()

    migrate(tmp_path, database=db_path)
    reopened = ErpDatabase(db_path)
    rows = reopened.list_draft_rows("all")
    assert len(rows) == 1
    assert rows[0]["draft_id"] == "d-legacy"
    assert rows[0]["title"] == "老草稿标题"
    with reopened._connect() as conn:
        backfilled = conn.execute(
            "SELECT list_summary_json, updated_at FROM platform_drafts WHERE draft_id = 'd-legacy'"
        ).fetchone()
    assert json_loads(backfilled["list_summary_json"], {}).get("title") == "老草稿标题"
    assert backfilled["updated_at"] == "2026-01-01T00:00:00Z"


def test_list_draft_rows_never_reads_draft_json_and_handles_large_sku_drafts_fast(app_dir: Path, monkeypatch) -> None:
    ctx = get_context()
    product = sample_product()
    # 构造带 200 个大核价 SKU（~4MB draft_json）的超肥草稿
    huge_candidates = [{"carrier": f"c-{i}", "fee": i * 10, "payload": "x" * 120} for i in range(60)]
    huge_rates = {f"CUR_{i}": 1.2345 for i in range(120)}
    big_skus = [
        {
            "sku_id": f"sku-{i}",
            "selected": True,
            "sku": f"S-{i}",
            "stock": "10",
            "overrides": {},
            "attributes_by_target": {},
            "pricing": {
                "applied": True,
                "exchange_rates": huge_rates,
                "targets": {"yandex:global": {"shipping_candidates": huge_candidates}},
            },
            "publications": {},
        }
        for i in range(200)
    ]
    product["drafts"] = {
        "yandex": {
            "draft_id": "d_huge_skus",
            "product_id": product["product_id"],
            "platform": "yandex",
            "site": "global",
            "enabled": True,
            "title": "大 SKU 草稿",
            "sku_items": big_skus,
            "target_sites": [{"platform": "yandex", "site": "global", "language": "ru", "category_id": "100"}],
        }
    }
    ctx.db.upsert_product_model(product)

    with ctx.db._connect() as conn:
        sizes = conn.execute(
            "SELECT length(draft_json), length(list_summary_json) FROM platform_drafts WHERE draft_id = 'd_huge_skus'"
        ).fetchone()
    assert sizes[0] > 1_500_000  # draft_json > 1.5MB
    assert sizes[1] < 15_000     # list_summary_json 极轻

    # 用 SQL trace 严格断言 list_draft_rows 主路径完全不碰 draft_json
    executed_sql: list[str] = []
    real_connect = ctx.db._connect

    @contextmanager
    def traced_connect():
        with real_connect() as conn:
            conn.set_trace_callback(executed_sql.append)
            yield conn

    monkeypatch.setattr(ctx.db, "_connect", traced_connect)
    started = time.perf_counter()
    rows = ctx.db.list_draft_rows("all")
    elapsed_ms = (time.perf_counter() - started) * 1000
    assert len(rows) == 1
    assert rows[0]["draft_id"] == "d_huge_skus"
    assert not any("draft_json" in sql for sql in executed_sql), f"list_draft_rows 不应读取 draft_json：{executed_sql}"
    assert elapsed_ms < 200.0


def test_load_draft_list_rows_reads_shared_config_once(app_dir: Path, monkeypatch) -> None:
    ctx = get_context()
    _seed_rich_draft(ctx)
    calls = 0
    original = ctx.products._shared_app_config_loader

    def counted_loader():
        nonlocal calls
        calls += 1
        return original()

    monkeypatch.setattr(ctx.products, "_shared_app_config_loader", counted_loader)
    rows = ctx.products.load_draft_list_rows("all")
    assert len(rows) == 1
    assert calls == 1


def test_drafts_index_http_etag_304_and_invalidation_on_all_dependencies(app_dir: Path, monkeypatch) -> None:
    ctx = get_context()
    product_id, draft_id = _seed_rich_draft(ctx)

    load_calls = 0
    real_loader = ctx.products.load_draft_list_rows

    def counted_load(scope: str = "active"):
        nonlocal load_calls
        load_calls += 1
        return real_loader(scope)

    monkeypatch.setattr(ctx.products, "load_draft_list_rows", counted_load)

    class _TestDraftsHandler(Handler):
        def do_GET(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            if business_query_routes.handle_get(self, parsed):
                return
            self.send_json({"ok": True})

        def log_message(self, format: str, *args) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), _TestDraftsHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"
    url = f"{base}/api/drafts-index?scope=all&view=list"
    try:
        # 1) 首次请求 -> 200 + ETag + private, no-cache
        with urllib.request.urlopen(url) as resp:
            assert resp.status == 200
            assert resp.headers["Cache-Control"] == "private, no-cache"
            etag1 = resp.headers["ETag"]
            assert etag1.startswith('"drafts-')
            body1 = json.loads(resp.read().decode("utf-8"))
        assert body1["ok"] is True and len(body1["items"]) == 1
        assert load_calls == 1

        # 2) 带匹配 If-None-Match -> 304，且跳过列表组装
        req_304 = urllib.request.Request(url, headers={"If-None-Match": etag1})
        with pytest.raises(urllib.error.HTTPError) as err_304:
            urllib.request.urlopen(req_304)
        assert err_304.value.code == 304
        assert err_304.value.headers["ETag"] == etag1
        assert err_304.value.headers["Cache-Control"] == "private, no-cache"
        assert load_calls == 1

        # 3) 修改禁售类目 -> ETag 立即失效
        ctx.config.save_forbidden_categories(
            {"categories": [{"category_id": "90401", "name": "禁售类目"}]}
        )
        req_after_forbidden = urllib.request.Request(url, headers={"If-None-Match": etag1})
        with urllib.request.urlopen(req_after_forbidden) as resp:
            assert resp.status == 200
            etag2 = resp.headers["ETag"]
            assert etag2 != etag1

        # 4) 切换共享 S3 目标 -> ETag 立即失效
        profile_id = ctx.config.save_image_hosting_profile(
            {k: v for k, v in make_s3_profile().items() if k != "id"}
        )
        ctx.config.set_image_hosting_default(profile_id)
        etag3 = ctx.products.draft_list_etag("all")
        assert etag3 != etag2

        # 5) 写入发布任务状态变更 -> ETag 立即失效
        with ctx.db._connect() as conn:
            conn.execute(
                "INSERT INTO publish_jobs (job_id, idempotency_key, product_id, draft_id, platform, status, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                ("job-1", "idem-job-1", product_id, draft_id, "yandex", "running", "2026-12-05T00:00:00Z", "2026-12-05T00:00:01Z"),
            )
            conn.commit()
        etag4 = ctx.products.draft_list_etag("all")
        assert etag4 != etag3

        # 6) 修改草稿内容 -> ETag 立即失效
        draft = ctx.db.load_draft_model(draft_id)
        draft["title"] = "新标题"
        ctx.db.upsert_draft_model(product_id, "yandex", draft)
        etag5 = ctx.products.draft_list_etag("all")
        assert etag5 != etag4

        # 7) 完成一次 S3 预览同步 -> ETag 立即失效
        image_media_service.mark_preview_synced(
            ctx.paths.images_dir,
            make_s3_profile(),
            "a" * 64,
            "thumb",
        )
        etag6 = ctx.products.draft_list_etag("all")
        assert etag6 != etag5

        # 8) 其他普通 API 依然严格保持 no-store
        with urllib.request.urlopen(f"{base}/api/other") as resp:
            assert resp.headers["Cache-Control"] == "no-store"
    finally:
        server.shutdown()
        server.server_close()


def test_nginx_cloudflare_config_passthroughs_drafts_index_cache_headers() -> None:
    root = Path(__file__).resolve().parents[1]
    cf_conf = (root / "deploy/nginx/champion-cloudflare.conf").read_text(encoding="utf-8")
    for loc in ("location = /api/drafts-index {", "location = /api/products-index {"):
        assert loc in cf_conf
        idx = cf_conf.index(loc)
        end_idx = cf_conf.index("}", idx)
        block = cf_conf[idx:end_idx]
        assert "no-store" not in block
        assert "proxy_pass http://127.0.0.1:5050;" in block


def test_library_list_and_publish_jobs_projection_zero_big_json_scan_and_legacy_upgrade(
    app_dir: Path, tmp_path: Path
) -> None:
    ctx = get_context()
    product_id, draft_id = _seed_rich_draft(ctx)

    # 1) products.in_library 与 publish_jobs.platform_summary_json 写时同步
    with ctx.db._connect() as conn:
        in_lib = conn.execute(
            "SELECT in_library FROM products WHERE product_id = ?", (product_id,)
        ).fetchone()["in_library"]
    assert in_lib == 1

    big_payload = {"blob": "x" * (200 * 1024)}
    job_state = {
        "job_id": "job-summary-1",
        "idempotency_key": "idem-summary-1",
        "status": "completed",
        "product": {"product_id": product_id, "current_draft_id": draft_id, **big_payload},
        "platforms": {
            "yandex": {"draft_id": draft_id, "status": "published"},
            "ozon": {"draft_id": "other-draft", "status": "failed"},
        },
        "created_at": "2026-12-05T00:00:00Z",
        "updated_at": "2026-12-05T00:00:05Z",
    }
    ctx.db.create_publish_job(job_state)
    with ctx.db._connect() as conn:
        jrow = conn.execute(
            "SELECT updated_at, platform_summary_json FROM publish_jobs WHERE job_id = ?",
            ("job-summary-1",),
        ).fetchone()
    assert jrow["platform_summary_json"]
    parsed_job_summary = json_loads(jrow["platform_summary_json"], {})
    assert parsed_job_summary["v"] == 1
    assert parsed_job_summary["has_platforms"] is True
    assert len(jrow["platform_summary_json"]) < 300

    rows = ctx.products.load_product_list_rows()
    assert len(rows) == 1
    assert rows[0]["product_id"] == product_id
    assert rows[0]["library_stage"] == "published"
    assert rows[0]["published_platforms"] == ["yandex"]
    assert rows[0]["draft_count"] == 1

    # 2) 清空 publish_jobs.platform_summary_json 与 platform_drafts.list_summary_json 模拟旧库行 -> 惰性回填且不改 updated_at
    orig_job_updated = jrow["updated_at"]
    with ctx.db._connect() as conn:
        conn.execute("UPDATE publish_jobs SET platform_summary_json = '' WHERE job_id = ?", ("job-summary-1",))
        conn.execute("UPDATE platform_drafts SET list_summary_json = '' WHERE draft_id = ?", (draft_id,))
        conn.commit()
    rows_after_backfill = ctx.products.load_product_list_rows()
    assert rows_after_backfill[0]["library_stage"] == "published"
    assert rows_after_backfill[0]["published_platforms"] == ["yandex"]
    with ctx.db._connect() as conn:
        jrow_after = conn.execute(
            "SELECT updated_at, platform_summary_json FROM publish_jobs WHERE job_id = ?",
            ("job-summary-1",),
        ).fetchone()
    assert jrow_after["updated_at"] == orig_job_updated
    assert json_loads(jrow_after["platform_summary_json"], {}).get("v") == 1

    # 3) 即使删除已发布草稿，采集箱仍通过 publish_jobs 轻量摘要记住已发布平台
    ctx.db.delete_draft_model(draft_id)
    rows_after_delete_draft = ctx.products.load_product_list_rows()
    assert rows_after_delete_draft[0]["draft_count"] == 0
    assert rows_after_delete_draft[0]["library_stage"] == "published"
    assert rows_after_delete_draft[0]["published_platforms"] == ["yandex"]

    # 4) 验证主查询零扫描 product_json / draft_json / payload_json
    with ctx.db._connect() as conn:
        original_connect = ctx.db._connect
        executed_sqls: list[str] = []

        class _TracingConn:
            def __init__(self, inner):
                self._inner = inner

            def execute(self, sql, *args, **kwargs):
                executed_sqls.append(str(sql))
                return self._inner.execute(sql, *args, **kwargs)

            def __getattr__(self, item):
                return getattr(self._inner, item)

        from contextlib import contextmanager

        @contextmanager
        def _traced_connect():
            with original_connect() as inner:
                yield _TracingConn(inner)

        ctx.db._connect = _traced_connect  # type: ignore[method-assign]
        try:
            ctx.db.list_product_records(list_only=True)
        finally:
            ctx.db._connect = original_connect  # type: ignore[method-assign]

    joined_sql = "\n".join(executed_sqls).lower()
    assert "product_json" not in joined_sql
    assert "draft_json" not in joined_sql
    assert "payload_json" not in joined_sql

    # 5) 移出采集箱同步更新 in_library=0（有关联草稿时 detach）
    draft2 = {
        "draft_id": "d_detach_check",
        "product_id": product_id,
        "platform": "yandex",
        "site": "global",
        "title": "草稿",
    }
    ctx.db.upsert_draft_model(product_id, "yandex", draft2)
    outcome = ctx.db.remove_product_from_library(product_id)
    assert outcome["mode"] == "detached"
    assert ctx.products.load_product_list_rows() == []
    with ctx.db._connect() as conn:
        assert conn.execute(
            "SELECT in_library FROM products WHERE product_id = ?", (product_id,)
        ).fetchone()["in_library"] == 0

    # 6) 构造缺少三列派生列的 v17 旧库，离线迁移时无损补列并回填历史 in_library=false 行
    legacy_db_path = tmp_path / "legacy_v17_all_missing.sqlite3"

    legacy_sql = V17_SCHEMA_SQL
    for _, _, snippet, _ in _REBUILDABLE_DERIVED_COLUMNS:
        legacy_sql = legacy_sql.replace(snippet, "\n" if snippet.startswith(",\n") else "", 1)
    raw_conn = sqlite3.connect(legacy_db_path)
    try:
        raw_conn.execute("BEGIN")
        for stmt in legacy_sql.split(";"):
            if stmt.strip():
                raw_conn.execute(stmt.strip())
        raw_conn.execute("PRAGMA user_version = 17")
        raw_conn.execute(
            "INSERT INTO products (product_id, title, product_json, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
            ("p-in", "在库商品", json.dumps({"in_library": True}), "2026-12-01T00:00:00Z", "2026-12-01T00:00:00Z"),
        )
        raw_conn.execute(
            "INSERT INTO products (product_id, title, product_json, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
            ("p-out", "已移出商品", json.dumps({"in_library": False}), "2026-12-01T00:00:00Z", "2026-12-01T00:00:00Z"),
        )
        raw_conn.commit()
    finally:
        raw_conn.close()

    migrate(tmp_path, database=legacy_db_path)
    upgraded = ErpDatabase(legacy_db_path)
    upgraded_rows = upgraded.list_product_records(list_only=True)
    assert [row["product_id"] for row in upgraded_rows] == ["p-in"]


def test_products_index_http_etag_304_and_invalidation(app_dir: Path, monkeypatch) -> None:
    ctx = get_context()
    product_id, draft_id = _seed_rich_draft(ctx)

    load_calls = 0
    real_loader = ctx.products.load_product_list_rows

    def counted_load():
        nonlocal load_calls
        load_calls += 1
        return real_loader()

    monkeypatch.setattr(ctx.products, "load_product_list_rows", counted_load)

    class _TestProductsHandler(Handler):
        def do_GET(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            if business_query_routes.handle_get(self, parsed):
                return
            self.send_json({"ok": True})

        def log_message(self, format: str, *args) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), _TestProductsHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"
    url = f"{base}/api/products-index?view=list"
    try:
        # 1) 首次请求 -> 200 + ETag + private, no-cache
        with urllib.request.urlopen(url) as resp:
            assert resp.status == 200
            assert resp.headers["Cache-Control"] == "private, no-cache"
            etag1 = resp.headers["ETag"]
            assert etag1.startswith('"products-')
            body1 = json.loads(resp.read().decode("utf-8"))
        assert body1["ok"] is True and len(body1["items"]) == 1
        assert load_calls == 1

        # 2) 带匹配 If-None-Match -> 304，跳过列表组装
        req_304 = urllib.request.Request(url, headers={"If-None-Match": etag1})
        with pytest.raises(urllib.error.HTTPError) as err_304:
            urllib.request.urlopen(req_304)
        assert err_304.value.code == 304
        assert err_304.value.headers["ETag"] == etag1
        assert err_304.value.headers["Cache-Control"] == "private, no-cache"
        assert load_calls == 1

        # 3) 新增发布任务 -> ETag 立即失效
        ctx.db.create_publish_job(
            {
                "job_id": "job-p-etag-1",
                "idempotency_key": "idem-p-etag-1",
                "status": "running",
                "product": {"product_id": product_id, "current_draft_id": draft_id},
                "platforms": {"yandex": {"draft_id": draft_id, "status": "running"}},
                "created_at": "2026-12-05T00:00:00Z",
                "updated_at": "2026-12-05T00:00:02Z",
            }
        )
        etag2 = ctx.products.product_list_etag()
        assert etag2 != etag1

        # 4) 切换共享 S3 目标 -> ETag 立即失效
        profile_id = ctx.config.save_image_hosting_profile(
            {k: v for k, v in make_s3_profile().items() if k != "id"}
        )
        ctx.config.set_image_hosting_default(profile_id)
        etag3 = ctx.products.product_list_etag()
        assert etag3 != etag2

        # 5) 移出采集箱 -> ETag 立即失效，带旧 ETag 重新请求返回 200 空列表
        ctx.db.remove_product_from_library(product_id)
        req_after_detach = urllib.request.Request(url, headers={"If-None-Match": etag3})
        with urllib.request.urlopen(req_after_detach) as resp:
            assert resp.status == 200
            etag4 = resp.headers["ETag"]
            assert etag4 != etag3
            body4 = json.loads(resp.read().decode("utf-8"))
        assert body4["items"] == []
    finally:
        server.shutdown()
        server.server_close()


def test_publish_validate_tool_persists_precheck_with_cas_and_busts_draft_list_etag(
    app_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from datetime import datetime, timedelta, timezone
    from erp_web.runtime_units import publish_capabilities
    from erp_web.runtime_units.draft_publish_context import persist_draft_precheck_if_current
    from erp_web.schemas.ai_trace import AiExecutionContext
    from erp_web.schemas.publish_capabilities import (
        ProductPublishValidateBatchRequest,
        ProductPublishValidateRequest,
    )

    ctx = get_context()
    product_id, draft_id = _seed_rich_draft(ctx)
    # 清除初始预检，模拟 AI 完成类目/文案/图片/属性/核价后尚未预检的状态。
    draft = ctx.db.load_draft_model(draft_id)
    draft["status"] = "category_ready"
    draft["last_precheck"] = {}
    draft["target_sites"][0]["last_precheck"] = {}
    draft["target_sites"][0]["status"] = "category_ready"
    ctx.db.upsert_draft_model(product_id, "yandex", draft)
    before_draft = ctx.db.load_draft_model(draft_id)
    original_updated_at = before_draft["updated_at"]

    rows_before = ctx.products.load_draft_list_rows(scope="all")
    row_before = next(r for r in rows_before if r["draft_id"] == draft_id)
    assert row_before["progress"]["completed_steps"] == 5
    etag_before = ctx.products.draft_list_etag()

    class _PassAdapter:
        def validate_draft(self, _prepared, _cfg):
            return {"platform": "yandex", "ok": True, "errors": [], "warnings": [], "checked_at": "2026-12-09T08:00:00Z"}

        def build_payload(self, _prepared, _cfg):
            return {"offer_id": "SKU-001", "price": "1990"}

        def validate_payload(self, _payload, _cfg, *, allow_pending_images=False, session=None):
            return []

    from types import SimpleNamespace
    monkeypatch.setattr(publish_capabilities, "publishing_adapter_for", lambda _p: _PassAdapter())
    monkeypatch.setattr(
        publish_capabilities,
        "resolve_publish_store_binding",
        lambda _p, _cfg: SimpleNamespace(identity="yandex:shop-1", label="Yandex Shop"),
    )

    scope = publish_capabilities.PublishCapabilityScope(context=ctx, publishing_bus=None)  # type: ignore[arg-type]
    deadline = datetime.now(timezone.utc) + timedelta(minutes=5)

    # 1) 只读会话（allow_write=False）不写回预检状态。
    ro_exec = AiExecutionContext(
        task_run_id="run-ro",
        attempt_id="att-ro",
        deadline_at=deadline,
        budget_profile="global.chat.default",
        actor_id="local-user",
        tenant_id="local",
        permissions=frozenset({"product.publish"}),
        allow_write=False,
    )
    ro_res = publish_capabilities.product_publish_validate(
        ProductPublishValidateRequest(draft_id=draft_id, platform="yandex", site="global"),
        scope=scope,
        execution=ro_exec,
    )
    assert ro_res.passed is True
    assert ctx.db.load_draft_model(draft_id)["target_sites"][0]["last_precheck"] == {}

    # 2) 写权限会话（allow_write=True）调用批量预检后同步派生预检，不改 updated_at 且 ETag 立即刷新。
    rw_exec = AiExecutionContext(
        task_run_id="run-rw",
        attempt_id="att-rw",
        deadline_at=deadline,
        budget_profile="global.chat.default",
        actor_id="local-user",
        tenant_id="local",
        permissions=frozenset({"product.publish"}),
        allow_write=True,
    )
    batch_res = publish_capabilities.product_publish_validate_batch(
        ProductPublishValidateBatchRequest(draft_ids=[draft_id]),
        scope=scope,
        execution=rw_exec,
    )
    assert batch_res.passed_count == 1
    after_draft = ctx.db.load_draft_model(draft_id)
    assert after_draft["updated_at"] == original_updated_at
    assert after_draft["target_sites"][0]["last_precheck"]["ok"] is True
    assert after_draft["target_sites"][0]["status"] == "ready_to_publish"

    rows_after = ctx.products.load_draft_list_rows(scope="all")
    row_after = next(r for r in rows_after if r["draft_id"] == draft_id)
    assert row_after["progress"]["completed_steps"] == 6
    assert row_after["progress"]["prep_stage"] == "ready_to_publish"
    assert ctx.products.draft_list_etag() != etag_before

    # 3) 并发编辑导致版本变化时，CAS 拒绝落盘过期预检结果，绝不覆盖新内容。
    stale_context = {
        "draft": after_draft,
        "target": after_draft["target_sites"][0],
        "platform": "yandex",
        "site": "global",
    }
    edited = ctx.db.load_draft_model(draft_id)
    edited["title"] = "并发修改后的新标题"
    ctx.db.upsert_draft_model(product_id, "yandex", edited)
    persisted = persist_draft_precheck_if_current(
        stale_context,
        {"platform": "yandex", "ok": False, "errors": [{"code": "STALE", "message": "旧预检"}], "warnings": []},
        context=ctx,
    )
    assert persisted is False
    reloaded = ctx.db.load_draft_model(draft_id)
    assert reloaded["title"] == "并发修改后的新标题"
