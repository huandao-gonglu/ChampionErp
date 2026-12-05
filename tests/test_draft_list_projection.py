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
from erp_web.db import ErpDatabase, _SCHEMA_SQL, SCHEMA_VERSION, json_loads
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
    assert summary["v"] == 1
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
    assert json_loads(after_row["list_summary_json"], {}).get("v") == 1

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
    assert json_loads(pub_summary, {}).get("v") == 1


def test_legacy_db_without_list_summary_column_auto_adds_column_without_data_loss(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy.sqlite3"
    legacy_sql = _SCHEMA_SQL.replace(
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
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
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
    assert "location = /api/drafts-index {" in cf_conf
    idx = cf_conf.index("location = /api/drafts-index {")
    end_idx = cf_conf.index("}", idx)
    block = cf_conf[idx:end_idx]
    assert "no-store" not in block
    assert "proxy_pass http://127.0.0.1:5050;" in block
