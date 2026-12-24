"""共用业务查询：读取已保存的组合方案模拟核价记录并实时校验过期状态。"""

from __future__ import annotations

from typing import Any

from erp_web.services.pricing_basis import (
    clean_store_configuration_basis,
    draft_pricing_basis_fingerprint,
    pricing_environment_fingerprint,
    pricing_json_fingerprint,
)


def draft_bundle_simulation_data(context, request) -> dict[str, Any]:
    record = context.bundle_simulations.get(request.draft_id, request.simulation_id)
    history = context.bundle_simulations.list_for_draft(request.draft_id, limit=10)
    if record is None:
        return {
            "has_simulation": False,
            "simulation_id": "",
            "draft_id": request.draft_id,
            "stale": False,
            "stale_reasons": [],
            "target_keys": [],
            "market_summaries": [],
            "candidates": [],
            "co_publish_groups": [],
            "history": history,
        }

    stale_reasons: list[str] = []
    content, error, _ = context.products.load_draft_content(request.draft_id)
    if error:
        stale_reasons.append("草稿已删除或不可读取")
    else:
        draft = content["draft"]
        product = content["product"]
        if str(product.get("updated_at") or "") != record["product_updated_at"]:
            stale_reasons.append("商品资料已更新")
        if str(draft.get("updated_at") or "") != record["draft_updated_at"]:
            stale_reasons.append("草稿已更新")
        current_env = pricing_environment_fingerprint(
            context.config.load_app_config().get("pricing_defaults"),
            context.tariffs.versions(),
        )
        if current_env != record["environment_fingerprint"]:
            stale_reasons.append("核价默认配置或物流费率版本已变化")
        current_cfg_fp = pricing_json_fingerprint(
            clean_store_configuration_basis(context.config.load_store_config())
        )
        if current_cfg_fp != record["configuration_fingerprint"]:
            stale_reasons.append("店铺配置已变化")
        current_basis_fp = draft_pricing_basis_fingerprint(draft, record["target_keys"])
        if current_basis_fp != record["pricing_basis_fingerprint"]:
            stale_reasons.append("草稿核价条件已变化")

    payload = record["payload"]
    summaries = list(payload.get("market_summaries") or [])
    candidates = list(payload.get("candidates") or [])
    co_publish_groups = list(payload.get("co_publish_groups") or [])
    if request.candidate_id:
        candidates = [row for row in candidates if row.get("candidate_id") == request.candidate_id]
    if request.target_key:
        wanted = request.target_key.lower()
        summaries = [row for row in summaries if str(row.get("target_key") or "").lower() == wanted]
        filtered = []
        for row in candidates:
            quotes = [q for q in (row.get("quotes") or []) if str(q.get("target_key") or "").lower() == wanted]
            filtered.append({**row, "quotes": quotes})
        candidates = filtered
        filtered_groups = []
        for group in co_publish_groups:
            g_members = []
            for member in group.get("candidates") or []:
                m_quotes = [q for q in (member.get("quotes") or []) if str(q.get("target_key") or "").lower() == wanted]
                g_members.append({**member, "quotes": m_quotes})
            g_summaries = [
                s for s in (group.get("market_summaries") or [])
                if str(s.get("target_key") or "").lower() == wanted
            ]
            filtered_groups.append({**group, "candidates": g_members, "market_summaries": g_summaries})
        co_publish_groups = filtered_groups

    return {
        "has_simulation": True,
        "simulation_id": record["simulation_id"],
        "draft_id": record["draft_id"],
        "product_id": record["product_id"],
        "product_updated_at": record["product_updated_at"],
        "draft_updated_at": record["draft_updated_at"],
        "created_at": record["created_at"],
        "stale": bool(stale_reasons),
        "stale_reasons": stale_reasons,
        "target_keys": list(record["target_keys"]),
        "target_category_ids": dict(payload.get("target_category_ids") or {}),
        "candidate_count": payload.get("candidate_count", len(candidates)),
        "selected_sku_count": payload.get("selected_sku_count"),
        "unsubmitted_sku_ids": payload.get("unsubmitted_sku_ids"),
        "feasible_count": payload.get("feasible_count", 0),
        "excluded_count": payload.get("excluded_count", 0),
        "market_summaries": summaries,
        "candidates": candidates,
        "co_publish_groups": co_publish_groups,
        "history": history,
    }


__all__ = ["draft_bundle_simulation_data"]
