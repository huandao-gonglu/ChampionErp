"""预览或迁移存量商品的「产品本体尺寸 / 发货包装尺寸」语义；默认 dry-run，--apply 前自动备份数据库。"""
from __future__ import annotations

import argparse
from collections import Counter
from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import sys
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from erp_web.product_model.merge_model import normalize_product_model
from erp_web.product_model.package_facts import (
    PACKAGE_FIELDS,
    derive_package_estimates,
    normalize_estimate_origin,
    supplier_declared_package_estimates,
)
from erp_web.product_model.sku_model import positive_measurement
from erp_web.product_model.source_facts import invalidate_source_changes


def _text(value: Any) -> str:
    return str(value if value is not None else "").strip()


def _record(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _same_package(left: dict[str, Any], right: dict[str, Any]) -> bool:
    return all(_text(left.get(field)) == _text(right.get(field)) for field in PACKAGE_FIELDS)


def migrate_product_dimension_semantics(
    product: dict[str, Any],
    drafts: list[dict[str, Any]],
) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    """对单个商品及其草稿执行尺寸语义分类迁移（纯函数，便于测试与审计）。"""
    before = deepcopy(product)
    updated = normalize_product_model(product)
    source = _record(updated.get("source"))
    source_skus_by_id = {
        _text(row.get("id")): row
        for row in (source.get("skus") or [])
        if isinstance(row, dict) and _text(row.get("id"))
    }
    actions: list[dict[str, Any]] = []
    product_id = _text(updated.get("product_id"))

    for sku in updated.get("sku_items") or []:
        if not isinstance(sku, dict) or sku.get("bundle_components"):
            continue
        sku_id = _text(sku.get("id"))
        pkg = _record(sku.get("package_dimensions"))
        if not any(positive_measurement(pkg.get(field)) is not None for field in PACKAGE_FIELDS):
            continue
        existing_est = _record(sku.get("package_estimates"))
        if existing_est:
            changed_origin = False
            for key, est in existing_est.items():
                if isinstance(est, dict) and not est.get("origin"):
                    est["origin"] = normalize_estimate_origin(est.get("origin"))
                    changed_origin = True
            actions.append({
                "product_id": product_id,
                "sku_id": sku_id,
                "action": "已有估算补齐来源" if changed_origin else "已有估算保留",
            })
            continue

        snapshot = _record(sku.get("source_snapshot"))
        snap_pkg = _record(snapshot.get("package_dimensions"))
        if not snap_pkg or not _same_package(pkg, snap_pkg):
            actions.append({
                "product_id": product_id,
                "sku_id": sku_id,
                "action": "用户实测保留",
            })
            continue

        source_sku_id = _text(sku.get("source_sku_id"))
        if source_sku_id == "single" and sku["package_mode"] == "derived":
            prod_dims = dict(_record(sku.get("product_dimensions")))
            for field in PACKAGE_FIELDS:
                if not _text(prod_dims.get(field)) and _text(pkg.get(field)):
                    prod_dims[field] = _text(pkg.get(field))
            sku["product_dimensions"] = prod_dims
            if not _text(sku.get("product_dimension_basis")):
                sku["product_dimension_basis"] = "历史单规格采集尺寸迁移"
            sku["package_dimensions"] = {field: "" for field in PACKAGE_FIELDS}
            sku.pop("package_estimates", None)
            actions.append({
                "product_id": product_id,
                "sku_id": sku_id,
                "action": "单规格移至产品尺寸并派生",
            })
            continue

        raw_source_sku = source_skus_by_id.get(source_sku_id)
        raw_source_pkg = _record(raw_source_sku.get("package_dimensions")) if raw_source_sku else {}
        if raw_source_pkg and _same_package(pkg, raw_source_pkg):
            accepted_dims, accepted_est, rejected = supplier_declared_package_estimates(
                pkg,
                _record(sku.get("product_dimensions")),
                source_label="1688 件重尺",
                compare_body=sku["package_mode"] == "derived",
            )
            sku["package_dimensions"] = accepted_dims
            if accepted_est:
                sku["package_estimates"] = accepted_est
            else:
                sku.pop("package_estimates", None)
            actions.append({
                "product_id": product_id,
                "sku_id": sku_id,
                "action": "件重尺转供应商申报" if accepted_est else "件重尺未通过合理性检查已清空",
                **({"rejected_reasons": rejected} if rejected else {}),
            })
            continue

        actions.append({
            "product_id": product_id,
            "sku_id": sku_id,
            "action": "无法判定保持原状",
        })

    derive_package_estimates(updated)
    updated_drafts: list[dict[str, Any]] = []
    affected_draft_ids: list[str] = []
    for draft in drafts:
        next_draft = invalidate_source_changes(before, updated, draft)
        updated_drafts.append(next_draft)
        if next_draft != draft:
            did = _text(draft.get("draft_id"))
            if did:
                affected_draft_ids.append(did)
    return updated, updated_drafts, actions, affected_draft_ids


def migrate(connection: sqlite3.Connection, *, apply: bool = False) -> dict[str, Any]:
    counts: Counter[str] = Counter()
    affected_drafts: list[str] = []
    unresolved_samples: list[dict[str, Any]] = []
    now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    for product_id, raw in connection.execute("SELECT product_id, product_json FROM products").fetchall():
        product = json.loads(raw)
        records = connection.execute(
            "SELECT draft_id, draft_json FROM platform_drafts WHERE product_id = ?",
            (product_id,),
        ).fetchall()
        drafts = [json.loads(row[1]) for row in records]
        updated, next_drafts, actions, draft_ids = migrate_product_dimension_semantics(product, drafts)
        counts.update(item["action"] for item in actions)
        affected_drafts.extend(draft_ids)
        for item in actions:
            if item["action"] in {"无法判定保持原状", "件重尺未通过合理性检查已清空"} and len(unresolved_samples) < 50:
                unresolved_samples.append(item)
        if updated != product:
            counts["商品更新"] += 1
            if apply:
                connection.execute(
                    "UPDATE products SET product_json = ?, source_json = ?, updated_at = ? WHERE product_id = ?",
                    (
                        json.dumps(updated, ensure_ascii=False),
                        json.dumps(updated.get("source", {}), ensure_ascii=False),
                        now,
                        product_id,
                    ),
                )
        for (draft_id, _), before_draft, after_draft in zip(records, drafts, next_drafts, strict=True):
            if before_draft == after_draft:
                continue
            counts["受影响草稿失效"] += 1
            if apply:
                connection.execute(
                    "UPDATE platform_drafts SET draft_json = ?, updated_at = ? WHERE draft_id = ?",
                    (json.dumps(after_draft, ensure_ascii=False), now, draft_id),
                )
    return {
        "counts": dict(counts),
        "affected_draft_ids": sorted(set(affected_drafts)),
        "unresolved_samples": unresolved_samples,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, default=Path("erp.sqlite3"))
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    database = args.database.resolve()
    connection = sqlite3.connect(f"{database.as_uri()}?mode={'rw' if args.apply else 'ro'}", uri=True, timeout=30)
    report: dict[str, Any] = {"apply": args.apply, "database": str(database)}
    directory: Path | None = None
    try:
        connection.execute("BEGIN IMMEDIATE" if args.apply else "BEGIN")
        if args.apply:
            directory = (
                database.parent
                / "data"
                / "audits"
                / "sku-dimension-semantics"
                / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
            )
            directory.mkdir(parents=True, mode=0o700)
            backup = directory / database.name
            backup.touch(mode=0o600)
            with sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True) as source_conn, sqlite3.connect(backup) as destination:
                source_conn.backup(destination)
            report["backup"] = str(backup)
        report["result"] = migrate(connection, apply=args.apply)
        if args.apply and directory is not None:
            connection.commit()
            (directory / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(report, ensure_ascii=False, indent=2))
    finally:
        connection.close()


if __name__ == "__main__":
    main()
