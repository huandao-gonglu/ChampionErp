"""组合方案批量模拟核价引擎（单一计算路径，严格只读商品、草稿和正式报价）。

候选以内存“虚拟组合 SKU”形式复用 ``draft_pricing._prepare``、
``_build_estimate_plan``、``PricingSession.calculate_many``、
``unify_yandex_warehouse`` 和 ``_attach_package_estimate_checks``，
保证与正式 ``draft_pricing_preview`` 同输入逐项一致。
"""

from __future__ import annotations

from collections.abc import Callable
from copy import deepcopy
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import math
from typing import Any
from uuid import uuid4

from erp_web.product_model.bundle_model import (
    bundle_package_bounds,
    bundle_total_units,
    is_bundle_sku,
    normalize_bundle_components,
    validate_and_recompute_bundle_skus,
)
from erp_web.product_model.dimension_checks import gross_weight_error
from erp_web.product_model.package_facts import (
    EDGE_FIELDS,
    PACKAGE_FIELDS,
    PACKAGING_PROFILE_RULES,
    derive_package_estimates,
    package_field_state,
    resolve_packaging_profile,
    rigid_capacity_ml,
    sku_has_active_estimate,
)
from erp_web.product_model.sku_model import positive_measurement
from erp_web.runtime_units.draft_pricing import (
    DraftPricingStore,
    _attach_package_estimate_checks,
    _build_estimate_plan,
    _configuration_basis,
    _default_template,
    _fingerprint,
    _prepare,
    _pricing_environment,
    _store_config,
    target_key,
)
from erp_web.runtime_units.market_capability_support import load_draft
from erp_web.runtime_units.pricing_runtime import PricingSession
from erp_web.schemas.bundle_simulation import (
    BundleSimulationCandidateInput,
    BundleSimulationCandidateResult,
    BundleSimulationCoPublishCandidateResult,
    BundleSimulationCoPublishGroupResult,
    BundleSimulationComponentView,
    BundleSimulationDisplacedSku,
    BundleSimulationMarketSummary,
    BundleSimulationQuoteResult,
    DraftBundlePricingSimulateRequest,
    DraftBundlePricingSimulateResult,
    PackageSource,
    TempPackageRangeInput,
)
from erp_web.schemas.draft_pricing import DraftPricingRequest
from erp_web.services.ai_run_cancellation import check_cancellation
from erp_web.services.capability_errors import BusinessCapabilityError
from erp_web.services.pricing_basis import draft_pricing_basis_fingerprint
from erp_web.services.yandex_pricing_selection import common_warehouse, unify_yandex_warehouse
from erp_web.stores.bundle_simulation_store import BundleSimulationStore


def _safe_float(value: Any) -> float | None:
    if value in (None, ""):
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) else None


def _non_negative_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    raw = str(value if value is not None else "").strip()
    if not raw or not raw.isdigit():
        return None
    return int(raw)


def _positive_decimal(value: Any) -> Decimal | None:
    raw = str(value if value is not None else "").strip()
    if not raw:
        return None
    try:
        parsed = Decimal(raw)
    except InvalidOperation:
        return None
    return parsed if parsed.is_finite() and parsed > 0 else None


def _fmt_decimal(value: Decimal) -> str:
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return "0" if text in {"", "-0"} else text


def _extract_quote_fees_cny(quote: dict[str, Any]) -> float | None:
    total = 0.0
    found = False
    for key in ("commission_cny", "payment_fee_cny", "other_fee_cny", "electronic_service_fee_fee_cny", "electronic_service_fee_cny"):
        val = _safe_float(quote.get(key))
        if val is not None:
            total += val
            found = True
    return round(total, 2) if found else None


def _has_verified_net_weight(
    virtual_sku: dict[str, Any],
    by_id: dict[str, dict[str, Any]],
) -> bool:
    """判断本候选（单品或组合全部子件）是否已具备经核实的本体净重来源。"""
    if is_bundle_sku(virtual_sku):
        comps = virtual_sku.get("bundle_components") or []
        return bool(comps) and all(
            bool(((by_id.get(str(comp.get("sku_id") or "")) or {}).get("product_dimension_sources") or {}).get("weight_kg"))
            for comp in comps
        )
    return bool((virtual_sku.get("product_dimension_sources") or {}).get("weight_kg"))


def _validate_temp_package(
    temp: TempPackageRangeInput,
    virtual_product: dict[str, Any],
    virtual_sku: dict[str, Any],
    by_id: dict[str, dict[str, Any]],
) -> tuple[str, str]:
    """校验临时包装区间物理合理性；返回 (excluded_reason, basis_note)。"""
    edges_suggested = [Decimal(str(getattr(temp, field).suggested)) for field in EDGE_FIELDS]
    if any(val < Decimal("0.1") for val in edges_suggested):
        return "临时包装边长建议值小于 0.1 cm，物理不合理", ""
    sorted_edges = sorted(edges_suggested, reverse=True)
    volume = sorted_edges[0] * sorted_edges[1] * sorted_edges[2]
    capacity = rigid_capacity_ml(virtual_sku, by_id)
    if capacity > 0 and volume < capacity:
        return f"临时包装体积 {float(volume):.1f} cm³ 小于刚性容量 {float(capacity):.1f} mL", ""
    if is_bundle_sku(virtual_sku):
        bounds = bundle_package_bounds(virtual_product, virtual_sku)
        if bounds and bounds["source_kind"] == "product":
            minimum = bounds["min_edges_cm"]
            if any(float(v) + 0.05 < m for v, m in zip(sorted_edges, minimum)) or float(volume) + 1e-6 < bounds["min_volume_cm3"]:
                return f"临时包装小于子件本体下限（{minimum} cm，{bounds['min_volume_cm3']} cm³）", ""
    basis_note = ""
    if temp.weight_kg is not None:
        if err := gross_weight_error(virtual_sku, temp.weight_kg.low, estimated=True):
            if _has_verified_net_weight(virtual_sku, by_id):
                return f"临时包装毛重下限不合理：{err}", ""
            # 采集写入的统一默认净重（无 product_dimension_sources 依据）不应阻断只读试算；保留显式提醒。
            basis_note = f"（注：临时毛重低于未核实的采集净重，{err}落地前须按原图或实测核实）"
        density = Decimal(str(temp.weight_kg.suggested)) * Decimal("1000") / volume
        if density > Decimal("25"):
            return f"临时包装密度 {float(density):.1f} g/cm³ 超过 25 g/cm³ 上限", ""
    else:
        existing_w = _positive_decimal((virtual_sku.get("package_dimensions") or {}).get("weight_kg"))
        if existing_w is not None and volume > 0:
            density = existing_w * Decimal("1000") / volume
            if density > Decimal("25"):
                return f"派生毛重与临时包装体积密度 {float(density):.1f} g/cm³ 超过 25 g/cm³ 上限", ""
    return "", basis_note


def _apply_temp_package(
    virtual_sku: dict[str, Any],
    temp: TempPackageRangeInput,
) -> tuple[PackageSource, str]:
    dims = dict(virtual_sku.get("package_dimensions") or {})
    estimates = dict(virtual_sku.get("package_estimates") or {})
    if temp.packaging_profile is not None:
        virtual_sku["packaging_profile"] = temp.packaging_profile
    if temp.package_mode is not None:
        virtual_sku["package_mode"] = temp.package_mode
    for field in EDGE_FIELDS:
        edge = getattr(temp, field)
        dims[field] = _fmt_decimal(Decimal(str(edge.suggested)))
        estimates[field] = {
            **edge.model_dump(),
            "origin": "ai",
            "basis": f"试算临时估算：{temp.basis}",
        }
    if temp.weight_kg is not None:
        dims["weight_kg"] = _fmt_decimal(Decimal(str(temp.weight_kg.suggested)))
        estimates["weight_kg"] = {
            **temp.weight_kg.model_dump(),
            "origin": "ai",
            "basis": f"试算临时估算：{temp.basis}",
        }
        if is_bundle_sku(virtual_sku):
            virtual_sku["weight_override"] = True
    virtual_sku["package_dimensions"] = dims
    virtual_sku["package_estimates"] = estimates
    return "temp_estimate", temp.basis


def _apply_child_package_reference(
    virtual_product: dict[str, Any],
    virtual_sku: dict[str, Any],
) -> tuple[PackageSource, str] | None:
    """子件无本体尺寸但具备完整包装尺寸时，按子件包装尺寸与包材余量生成仅内存临时区间。"""
    bounds = bundle_package_bounds(virtual_product, virtual_sku, prefer_source="package")
    if not bounds:
        return None
    feasible = [Decimal(str(v)) for v in bounds["feasible_cm"]]
    stack_upper = [Decimal(str(v)) for v in bounds["stack_upper_cm"]]
    profile, profile_label = resolve_packaging_profile(virtual_product, virtual_sku)
    rule = PACKAGING_PROFILE_RULES[profile]
    lw_low, lw_sug, lw_high = rule["lw_margin_cm"]
    h_scale_low, h_scale_sug, h_scale_high = rule["h_scale"]
    h_m_low, h_m_sug, h_m_high = rule["h_margin_cm"]

    low_edges = sorted((feasible[0] + lw_low, feasible[1] + lw_low, feasible[2] * h_scale_low + h_m_low), reverse=True)
    sug_edges = sorted((feasible[0] + lw_sug, feasible[1] + lw_sug, feasible[2] * h_scale_sug + h_m_sug), reverse=True)
    high_edges = sorted((stack_upper[0] + lw_high, stack_upper[1] + lw_high, stack_upper[2] * h_scale_high + h_m_high), reverse=True)

    dims = dict(virtual_sku.get("package_dimensions") or {})
    estimates = dict(virtual_sku.get("package_estimates") or {})
    basis = (
        f"试算参考子件包装尺寸推导（可行摆法 {'×'.join(_fmt_decimal(v) for v in feasible)} cm，"
        f"叠放上界 {'×'.join(_fmt_decimal(v) for v in stack_upper)} cm，{profile_label}）"
    )
    changed = False
    for idx, field in enumerate(EDGE_FIELDS):
        if package_field_state(virtual_sku, field) != "missing":
            continue
        lo = max(Decimal("0.1"), low_edges[idx]).quantize(Decimal("0.1"))
        su = max(lo, sug_edges[idx].quantize(Decimal("0.1")))
        hi = max(su, high_edges[idx].quantize(Decimal("0.1")))
        dims[field] = _fmt_decimal(su)
        estimates[field] = {
            "low": float(lo),
            "suggested": float(su),
            "high": float(hi),
            "origin": "ai",
            "basis": basis,
        }
        changed = True
    if not changed:
        return None
    virtual_sku["package_dimensions"] = dims
    virtual_sku["package_estimates"] = estimates
    return "child_package_reference", basis


def _resolve_candidate_package(
    candidate: BundleSimulationCandidateInput,
    virtual_product: dict[str, Any],
    virtual_sku: dict[str, Any],
    by_id: dict[str, dict[str, Any]],
) -> tuple[PackageSource, str, str]:
    """为虚拟 SKU 解析尺寸来源。返回 (package_source, package_basis, excluded_reason)。"""
    if candidate.temp_package is not None:
        if candidate.temp_package.packaging_profile is not None:
            virtual_sku["packaging_profile"] = candidate.temp_package.packaging_profile
        if candidate.temp_package.package_mode is not None:
            virtual_sku["package_mode"] = candidate.temp_package.package_mode
        if is_bundle_sku(virtual_sku) and candidate.temp_package.weight_kg is None:
            derive_package_estimates(virtual_product, copy_input=False)
        err, basis_note = _validate_temp_package(candidate.temp_package, virtual_product, virtual_sku, by_id)
        if err:
            return "temp_estimate", candidate.temp_package.basis, err
        src, basis = _apply_temp_package(virtual_sku, candidate.temp_package)
        if basis_note:
            basis = f"{basis}{basis_note}"
        dims = virtual_sku.get("package_dimensions") or {}
        if positive_measurement(dims.get("weight_kg")) is None:
            return src, basis, "缺少有效毛重（请补充子件重量或传入 temp_package.weight_kg）"
        return src, basis, ""

    derive_package_estimates(virtual_product, copy_input=False)
    dims = virtual_sku.get("package_dimensions") or {}
    missing = [f for f in PACKAGE_FIELDS if positive_measurement(dims.get(f)) is None]
    if not missing:
        if any(sku_has_active_estimate(virtual_sku, f) for f in PACKAGE_FIELDS):
            est_origins = {
                (virtual_sku.get("package_estimates") or {}).get(f, {}).get("origin", "")
                for f in PACKAGE_FIELDS
                if sku_has_active_estimate(virtual_sku, f)
            }
            if candidate.sku_id is None and est_origins <= {"derived"}:
                return "derived_from_body", "由子件本体尺寸与包材模板规则派生（仅内存试算）", ""
            return "product_estimate", "使用商品已有估算区间", ""
        return "product_measured", "使用商品实测包装尺寸与毛重", ""

    if is_bundle_sku(virtual_sku) and any(f in missing for f in EDGE_FIELDS):
        ref = _apply_child_package_reference(virtual_product, virtual_sku)
        if ref is not None:
            src, basis = ref
            dims_after = virtual_sku.get("package_dimensions") or {}
            still_missing = [f for f in PACKAGE_FIELDS if positive_measurement(dims_after.get(f)) is None]
            if not still_missing:
                return src, basis, ""
            return src, basis, f"仍缺少有效包装字段：{'、'.join(still_missing)}"

    return (
        "missing",
        "",
        f"缺少有效包装字段（{'、'.join(missing)}），且未提供 temp_package 临时估算区间",
    )


def _package_dict(row: dict[str, Any]) -> dict[str, str]:
    dims = row.get("package_dimensions") or {}
    return {field: str(dims.get(field) or "") for field in PACKAGE_FIELDS}


def _low_package_dict(row: dict[str, Any]) -> dict[str, str]:
    dims = row.get("package_dimensions") or {}
    estimates = row.get("package_estimates") or {}
    result: dict[str, str] = {}
    for field in PACKAGE_FIELDS:
        est = estimates.get(field)
        if sku_has_active_estimate(row, field) and isinstance(est, dict) and est.get("low") is not None:
            result[field] = str(est["low"])
        else:
            result[field] = str(dims.get(field) or "")
    return result


def _endpoint_unit_metrics(
    price_amount: Any,
    profit_cny: Any,
    comparable_units: float,
) -> tuple[float | None, float | None]:
    price = _safe_float(price_amount)
    profit = _safe_float(profit_cny)
    unit_price = round(price / comparable_units, 4) if price is not None and comparable_units > 0 else None
    unit_profit = round(profit / comparable_units, 4) if profit is not None and comparable_units > 0 else None
    return unit_price, unit_profit


def _build_quote_models(
    high_calc: dict[str, Any],
    low_by_target: dict[str, dict[str, Any]],
    comparable_units: float,
    eligible_quotes_by_target: dict[str, list[dict[str, Any]]],
) -> list[BundleSimulationQuoteResult]:
    quote_models: list[BundleSimulationQuoteResult] = []
    for quote in high_calc.get("results") or []:
        if not isinstance(quote, dict):
            continue
        t_key = target_key(quote)
        err_msgs = [
            str(err.get("message") if isinstance(err, dict) else err)
            for err in (quote.get("errors") or [])
            if err
        ]
        is_loss = bool(quote.get("is_loss"))
        applied_money = quote.get("applied_price") if isinstance(quote.get("applied_price"), dict) else {}
        total_price = _safe_float(applied_money.get("amount"))
        currency = str(applied_money.get("currency") or quote.get("listing_currency") or "")
        order_profit = _safe_float(quote.get("profit_cny"))
        margin_pct = _safe_float(quote.get("margin_percent"))
        shipping_cny = _safe_float(quote.get("shipping_cost_cny"))
        fees_cny = _extract_quote_fees_cny(quote)
        basis = quote.get("calculation_basis") if isinstance(quote.get("calculation_basis"), dict) else {}
        evidence = basis.get("shipping_evidence") if isinstance(basis.get("shipping_evidence"), dict) else {}
        plan = evidence.get("fulfillment_plan") if isinstance(evidence.get("fulfillment_plan"), dict) else {}
        route = str(
            evidence.get("route")
            or plan.get("route_name")
            or ("手动运费" if quote.get("shipping_quote_mode") == "manual" else "")
        )
        warehouse_id = str(plan.get("publish_warehouse_id") or "")
        eligible_wh = sorted({
            str(c.get("fulfillment_plan", {}).get("publish_warehouse_id"))
            for c in (quote.get("shipping_candidates") or [])
            if isinstance(c, dict) and c.get("fulfillment_plan", {}).get("publish_warehouse_id") is not None
        })
        unit_price, unit_profit = _endpoint_unit_metrics(
            total_price, order_profit, comparable_units
        )
        est_check = quote.get("package_estimate_check") if isinstance(quote.get("package_estimate_check"), dict) else {}
        est_status = str(est_check.get("status") or "")
        est_reason = str(est_check.get("reason") or "")
        low_q = low_by_target.get(t_key)
        low_price_val = None
        low_profit_val = None
        low_ship = None
        low_route = ""
        low_wh = ""
        if isinstance(low_q, dict):
            low_money = low_q.get("applied_price") if isinstance(low_q.get("applied_price"), dict) else {}
            low_price_val, low_profit_val = _endpoint_unit_metrics(
                low_money.get("amount"), low_q.get("profit_cny"), comparable_units
            )
            low_ship = _safe_float(low_q.get("shipping_cost_cny"))
            low_ev = (low_q.get("calculation_basis") or {}).get("shipping_evidence") or {}
            low_plan = low_ev.get("fulfillment_plan") or {}
            low_route = str(low_ev.get("route") or low_plan.get("route_name") or "")
            low_wh = str(low_plan.get("publish_warehouse_id") or "")

        q_feasible = not err_msgs and quote.get("ok") is not False and total_price is not None and total_price > 0 and not is_loss
        q_reason = ""
        if err_msgs:
            q_reason = "；".join(dict.fromkeys(err_msgs))
        elif quote.get("ok") is False:
            q_reason = "核价未成功完成"
        elif is_loss:
            q_reason = "该售价利润为负（亏损）"
        elif total_price is None or total_price <= 0:
            q_reason = "核价缺少有效售价"
        else:
            eligible_quotes_by_target.setdefault(t_key, []).append(quote)

        crossed_tier = (
            isinstance(low_q, dict)
            and (
                (bool(route or low_route) and route != low_route)
                or (bool(warehouse_id or low_wh) and warehouse_id != low_wh)
            )
        )
        quote_models.append(
            BundleSimulationQuoteResult(
                target_key=t_key,
                feasible=q_feasible,
                excluded_reason=q_reason,
                currency=currency,
                total_price=round(total_price, 2) if total_price is not None else None,
                unit_price=unit_price,
                order_profit_cny=round(order_profit, 2) if order_profit is not None else None,
                unit_profit_cny=unit_profit,
                margin_percent=margin_pct,
                shipping_cost_cny=shipping_cny,
                platform_fees_cny=fees_cny,
                shipping_route=route,
                warehouse_id=warehouse_id,
                eligible_warehouse_ids=eligible_wh,
                crosses_tier=crossed_tier,
                estimate_needs_review=est_status == "pending_review",
                low_endpoint_unit_price=low_price_val,
                low_endpoint_unit_profit_cny=low_profit_val,
                low_endpoint_shipping_cost_cny=low_ship,
                low_endpoint_route=low_route,
                low_endpoint_warehouse_id=low_wh,
                estimate_check_status=est_status,
                estimate_check_reason=est_reason,
                is_loss=is_loss,
            )
        )
    return quote_models


def _extract_warehouse_selection(
    group_high_calcs: list[dict[str, Any]],
    vid_to_cid: dict[str, str],
) -> tuple[str, list[BundleSimulationDisplacedSku], str]:
    """从统一选仓后的 Yandex 报价中提取发布仓、被挤占 SKU 及无共同仓错误。"""
    for calc in group_high_calcs:
        if calc.get("error_code") == "YANDEX_NO_COMMON_WAREHOUSE":
            return "", [], str(calc.get("error") or "所选 SKU 没有共同可用的发布仓库，不能拆仓核价")
    warehouse_id = ""
    displaced: list[BundleSimulationDisplacedSku] = []
    seen_displaced: set[str] = set()
    for calc in group_high_calcs:
        for quote in calc.get("results") or []:
            if not isinstance(quote, dict) or quote.get("platform") != "yandex":
                continue
            evidence = (quote.get("calculation_basis") or {}).get("shipping_evidence") or {}
            decision = evidence.get("decision") if isinstance(evidence, dict) else {}
            ws = decision.get("warehouse_selection") if isinstance(decision, dict) else None
            if not isinstance(ws, dict):
                continue
            if not warehouse_id and ws.get("warehouse_id") is not None:
                warehouse_id = str(ws.get("warehouse_id") or "")
            for item in ws.get("displaced_skus") or []:
                if not isinstance(item, dict):
                    continue
                raw_sid = str(item.get("sku_id") or "")
                cid = vid_to_cid.get(raw_sid, raw_sid)
                if cid in seen_displaced:
                    continue
                seen_displaced.add(cid)
                displaced.append(
                    BundleSimulationDisplacedSku(
                        candidate_id=cid,
                        preferred_warehouse_id=str(item.get("preferred_warehouse_id") or ""),
                        preferred_amount_cny=_safe_float(item.get("preferred_amount_cny")),
                        selected_amount_cny=_safe_float(item.get("selected_amount_cny")),
                        delta_cny=_safe_float(item.get("delta_cny")),
                    )
                )
    return warehouse_id, displaced, ""


def _build_market_summaries(
    target_keys: list[str],
    candidates: list[BundleSimulationCandidateResult],
    eligible_quotes_by_target: dict[str, list[dict[str, Any]]],
) -> list[BundleSimulationMarketSummary]:
    summaries: list[BundleSimulationMarketSummary] = []
    for t_key in target_keys:
        feasible_rows: list[tuple[BundleSimulationCandidateResult, BundleSimulationQuoteResult]] = []
        excluded_count = 0
        for cand in candidates:
            quote = next((q for q in cand.quotes if q.target_key == t_key), None)
            if cand.feasible and quote is not None and quote.feasible:
                feasible_rows.append((cand, quote))
            else:
                excluded_count += 1

        lowest_id = ""
        lowest_val: float | None = None
        highest_profit_id = ""
        highest_profit_val: float | None = None
        sensitive: set[str] = set()

        by_unit_price = [
            (cand, quote)
            for cand, quote in feasible_rows
            if quote.unit_price is not None
        ]
        if by_unit_price:
            winner_c, winner_q = min(
                by_unit_price,
                key=lambda pair: (pair[1].unit_price, pair[0].total_units, pair[0].candidate_id),
            )
            lowest_id = winner_c.candidate_id
            lowest_val = winner_q.unit_price
            w_low = winner_q.low_endpoint_unit_price if winner_q.low_endpoint_unit_price is not None else winner_q.unit_price
            w_high = winner_q.unit_price
            for cand, quote in by_unit_price:
                if cand.candidate_id == lowest_id:
                    continue
                c_low = quote.low_endpoint_unit_price if quote.low_endpoint_unit_price is not None else quote.unit_price
                c_high = quote.unit_price
                if c_low is not None and w_low is not None and c_high is not None and w_high is not None:
                    # 临时/估算区间若可能逆转最低均价排序，则标出敏感候选。
                    if (
                        quote.crosses_tier
                        or quote.estimate_needs_review
                        or winner_q.crosses_tier
                        or winner_q.estimate_needs_review
                    ) and min(c_low, c_high) <= max(w_low, w_high):
                        sensitive.add(cand.candidate_id)
                        sensitive.add(lowest_id)

        by_unit_profit = [
            (cand, quote)
            for cand, quote in feasible_rows
            if quote.unit_profit_cny is not None
        ]
        if by_unit_profit:
            # 利润优先：单件利润最高者优先；同分时取件数少者。
            p_winner_c, p_winner_q = max(
                by_unit_profit,
                key=lambda pair: (pair[1].unit_profit_cny, -pair[0].total_units, pair[0].candidate_id),
            )
            highest_profit_id = p_winner_c.candidate_id
            highest_profit_val = p_winner_q.unit_profit_cny
            pw_low = min(
                p_winner_q.unit_profit_cny,
                p_winner_q.low_endpoint_unit_profit_cny
                if p_winner_q.low_endpoint_unit_profit_cny is not None
                else p_winner_q.unit_profit_cny,
            )
            pw_high = max(
                p_winner_q.unit_profit_cny,
                p_winner_q.low_endpoint_unit_profit_cny
                if p_winner_q.low_endpoint_unit_profit_cny is not None
                else p_winner_q.unit_profit_cny,
            )
            for cand, quote in by_unit_profit:
                if cand.candidate_id == highest_profit_id:
                    continue
                c_vals = [quote.unit_profit_cny]
                if quote.low_endpoint_unit_profit_cny is not None:
                    c_vals.append(quote.low_endpoint_unit_profit_cny)
                if (
                    quote.crosses_tier
                    or quote.estimate_needs_review
                    or p_winner_q.crosses_tier
                    or p_winner_q.estimate_needs_review
                ) and max(c_vals) >= pw_low and min(c_vals) <= pw_high:
                    sensitive.add(cand.candidate_id)
                    sensitive.add(highest_profit_id)

        common_wh = ""
        if t_key.startswith("yandex:") and eligible_quotes_by_target.get(t_key):
            picked = common_warehouse(eligible_quotes_by_target[t_key])
            common_wh = str(picked) if picked is not None else ""

        summaries.append(
            BundleSimulationMarketSummary(
                target_key=t_key,
                feasible_count=len(feasible_rows),
                excluded_count=excluded_count,
                lowest_unit_price_candidate_id=lowest_id,
                lowest_unit_price=lowest_val,
                highest_unit_profit_candidate_id=highest_profit_id,
                highest_unit_profit_cny=highest_profit_val,
                ranking_sensitive_candidate_ids=sorted(sensitive),
                common_yandex_warehouse_for_feasible=common_wh,
            )
        )
    return summaries


def simulate_bundle_pricing(
    request: DraftBundlePricingSimulateRequest,
    *,
    product_store: DraftPricingStore,
    simulation_store: BundleSimulationStore,
    session_factory: Callable[[], PricingSession] | None = None,
    store_config_loader: Callable[[], dict[str, Any]] = _store_config,
) -> DraftBundlePricingSimulateResult:
    """在内存副本上构造虚拟组合 SKU，复用正式核价引擎批量试算并持久化只读试算记录。"""
    check_cancellation()
    with product_store.mutation_scope({"draft_id": request.draft_id}):
        original_draft, original_product = load_draft(product_store, request.draft_id)
        if request.expected_product_updated_at and request.expected_product_updated_at != str(original_product.get("updated_at") or ""):
            raise BusinessCapabilityError("PRODUCT_CHANGED", "商品资料已更新，请重新读取后再试算。")
        if request.expected_draft_updated_at and request.expected_draft_updated_at != str(original_draft.get("updated_at") or ""):
            raise BusinessCapabilityError("DRAFT_CHANGED", "草稿已更新，请重新读取后再试算。")
        base_draft = deepcopy(original_draft)
        base_product = deepcopy(original_product)
        product_updated_at = str(original_product.get("updated_at") or "")
        draft_updated_at = str(original_draft.get("updated_at") or "")
        product_id = str(original_product.get("product_id") or original_draft.get("product_id") or "")

    source_by_id = {
        str(row.get("id") or "").strip(): row
        for row in (base_product.get("sku_items") or [])
        if isinstance(row, dict) and str(row.get("id") or "").strip()
    }
    draft_row_by_id = {
        str(row.get("sku_id") or "").strip(): row
        for row in (base_draft.get("sku_items") or [])
        if isinstance(row, dict) and str(row.get("sku_id") or "").strip()
    }

    pricing_req = DraftPricingRequest(
        draft_id=request.draft_id,
        target_keys=list(request.target_keys),
        common=request.common,
        targets=request.targets,
    )
    default_template = _default_template(pricing_req, base_draft)
    available_targets = {target_key(t): t for t in base_draft.get("target_sites", [])}
    target_keys = [k.lower() for k in request.target_keys] or list(available_targets)
    if not target_keys or not set(target_keys) <= set(available_targets):
        raise BusinessCapabilityError("PRICING_TARGET_SCOPE_INVALID", "试算市场必须属于当前草稿。")
    category_overrides = {str(k).lower(): str(v).strip() for k, v in request.target_category_ids.items()}
    if not set(category_overrides) <= set(target_keys):
        raise BusinessCapabilityError("PRICING_TARGET_SCOPE_INVALID", "临时类目覆盖的市场必须属于本次试算范围。")
    if category_overrides:
        for t_key, cat_id in category_overrides.items():
            available_targets[t_key]["category_id"] = cat_id
            if str(base_draft.get("platform") or "").lower() == str(available_targets[t_key].get("platform") or "").lower():
                base_draft["category_id"] = cat_id

    # 仅在内存虚拟商品副本内组装候选，绝不写回 ProductStore。
    virtual_product = deepcopy(base_product)
    virtual_sku_items = list(virtual_product.get("sku_items") or [])
    virtual_by_id = {
        str(row.get("id") or "").strip(): row
        for row in virtual_sku_items
        if isinstance(row, dict) and str(row.get("id") or "").strip()
    }
    virtual_draft_rows: list[dict[str, Any]] = []
    candidate_records: list[dict[str, Any]] = []
    feasible_entries: list[dict[str, Any]] = []

    for cand in request.candidates:
        check_cancellation()
        components_view: list[BundleSimulationComponentView] = []
        is_bundle = False
        total_units = 1
        available_stock: int | None = None
        cost_cny: float | None = None
        package_source: PackageSource = "missing"
        package_basis = ""
        high_pkg: dict[str, str] = {}
        low_pkg: dict[str, str] = {}
        excluded_reason = ""
        virtual_sku_id = ""
        source_sku_id = ""

        # 每个候选使用独立深拷贝，避免临时尺寸或包装模式互相污染。
        cand_product = deepcopy(virtual_product)
        cand_items = list(cand_product.get("sku_items") or [])
        cand_by_id = {
            str(row.get("id") or "").strip(): row
            for row in cand_items
            if isinstance(row, dict) and str(row.get("id") or "").strip()
        }
        cand_sku: dict[str, Any] | None = None

        if cand.sku_id is not None:
            source_sku_id = cand.sku_id
            existing_sku = cand_by_id.get(cand.sku_id)
            if existing_sku is None:
                excluded_reason = f"商品中不存在 SKU：{cand.sku_id}"
            elif existing_sku.get("active") is False:
                excluded_reason = f"SKU 已停用：{cand.sku_id}"
            else:
                cand_sku = existing_sku
                virtual_sku_id = cand.sku_id
                is_bundle = is_bundle_sku(cand_sku)
                total_units = bundle_total_units(cand_sku)
                if is_bundle:
                    for comp in cand_sku.get("bundle_components") or []:
                        cid = str(comp.get("sku_id") or "")
                        child = source_by_id.get(cid)
                        if child is None or child.get("active") is False:
                            excluded_reason = f"组合子 SKU 缺失或已停用：{cid}"
                            break
                        components_view.append(
                            BundleSimulationComponentView(
                                sku_id=cid,
                                name=str(child.get("name") or cid),
                                quantity=int(comp.get("quantity") or 0),
                            )
                        )
                else:
                    components_view.append(
                        BundleSimulationComponentView(
                            sku_id=cand.sku_id,
                            name=str(cand_sku.get("name") or cand.name),
                            quantity=1,
                        )
                    )
        else:
            is_bundle = True
            try:
                norm_comps = normalize_bundle_components(
                    [{"sku_id": c.sku_id, "quantity": c.quantity} for c in cand.bundle_components]
                )
            except ValueError as exc:
                excluded_reason = str(exc)
                norm_comps = []
            if not excluded_reason:
                for comp in norm_comps:
                    cid = comp["sku_id"]
                    child = cand_by_id.get(cid)
                    if child is None:
                        excluded_reason = f"子 SKU 不属于当前商品：{cid}"
                        break
                    if child.get("active") is False:
                        excluded_reason = f"子 SKU 已停用：{cid}"
                        break
                    if is_bundle_sku(child):
                        excluded_reason = f"禁止嵌套组合子 SKU：{cid}"
                        break
                    components_view.append(
                        BundleSimulationComponentView(
                            sku_id=cid,
                            name=str(child.get("name") or cid),
                            quantity=int(comp["quantity"]),
                        )
                    )
            if not excluded_reason:
                virtual_sku_id = f"__sim_{cand.candidate_id}"
                cand_sku = {
                    "id": virtual_sku_id,
                    "source_sku_id": "",
                    "source_offer_id": "",
                    "source_spec_id": "",
                    "name": cand.name,
                    "options": {},
                    "cost_cny": "",
                    "supplier_stock": "",
                    "image_asset_id": "",
                    "barcode": "",
                    "package_dimensions": {"length_cm": "", "width_cm": "", "height_cm": "", "weight_kg": ""},
                    "battery": False,
                    "liquid": False,
                    "active": True,
                    "source_snapshot": {},
                    "bundle_components": norm_comps,
                }
                cand_items.append(cand_sku)
                cand_by_id[virtual_sku_id] = cand_sku
                cand_product["sku_items"] = cand_items
                try:
                    validate_and_recompute_bundle_skus(cand_items)
                except ValueError as exc:
                    excluded_reason = str(exc)
                total_units = bundle_total_units(cand_sku)

        comparable_units = float(cand.comparable_units) if cand.comparable_units is not None else float(total_units)

        if not excluded_reason and cand_sku is not None:
            available_stock = _non_negative_int(cand_sku.get("supplier_stock"))
            if available_stock is not None and available_stock <= 0:
                excluded_reason = "供应商可拼套库存不足（0 套）"

        if not excluded_reason and cand_sku is not None:
            cost_cny = _safe_float(cand_sku.get("cost_cny"))
            if cost_cny is None or cost_cny < 0:
                excluded_reason = "缺少有效的采购成本（子件成本未填或无效）"

        if not excluded_reason and cand_sku is not None:
            package_source, package_basis, pkg_err = _resolve_candidate_package(
                cand, cand_product, cand_sku, cand_by_id
            )
            high_pkg = _package_dict(cand_sku)
            low_pkg = _low_package_dict(cand_sku)
            if pkg_err:
                excluded_reason = pkg_err

        # 为避免虚拟 ID 冲突，为本候选生成单候选临时草稿并使用正式 _prepare 派生计算输入。
        record: dict[str, Any] = {
            "candidate": cand,
            "virtual_sku_id": virtual_sku_id,
            "source_sku_id": source_sku_id,
            "is_bundle": is_bundle,
            "total_units": total_units,
            "comparable_units": comparable_units,
            "comparable_unit_label": cand.comparable_unit_label,
            "components": components_view,
            "available_stock": available_stock,
            "cost_cny": cost_cny,
            "package_source": package_source,
            "package_basis": package_basis,
            "high_package": high_pkg,
            "low_package": low_pkg,
            "excluded_reason": excluded_reason,
            "quotes": [],
        }
        candidate_records.append(record)

        if not excluded_reason and cand_sku is not None:
            # 复用正式 draft_pricing._prepare 与 _build_estimate_plan（单候选独立构建以防子件污染）。
            single_draft = deepcopy(base_draft)
            existing_row = draft_row_by_id.get(cand.sku_id) if cand.sku_id else None
            draft_row = deepcopy(existing_row) if existing_row else {
                "sku_id": virtual_sku_id,
                "selected": True,
                "stock": str(available_stock) if available_stock is not None else "",
                "overrides": {},
                "attributes_by_target": {},
                "pricing": {},
                "pricing_overrides": {},
                "publications": {},
            }
            draft_row["sku_id"] = virtual_sku_id
            draft_row["selected"] = True
            single_draft["sku_items"] = [draft_row]
            try:
                inputs, _template, _targets = _prepare(pricing_req, single_draft, cand_product, default_template)
                low_inputs, estimate_meta = _build_estimate_plan(inputs, cand_product)
            except BusinessCapabilityError as exc:
                record["excluded_reason"] = str(exc)
                continue
            if estimate_meta.get(virtual_sku_id):
                record["high_package"] = dict(estimate_meta[virtual_sku_id]["high_package"])
                record["low_package"] = dict(estimate_meta[virtual_sku_id]["low_package"])
            feasible_entries.append({
                "record": record,
                "input_item": inputs[0],
                "low_input_item": low_inputs[0] if low_inputs else None,
                "estimate_meta": estimate_meta,
            })

    # 使用单一 PricingSession 批量计算所有可行候选（共享汇率、物流发现与平台佣金批查）。
    eligible_quotes_by_target: dict[str, list[dict[str, Any]]] = {t_key: [] for t_key in target_keys}
    raw_results: list[dict[str, Any]] = []
    raw_low_by_idx: dict[int, dict[str, Any]] = {}
    session: PricingSession | None = None
    if feasible_entries:
        check_cancellation()
        session = (
            session_factory()
            if session_factory is not None
            else getattr(PricingSession, "for_simulation", PricingSession)()
        )
        flat_inputs = [entry["input_item"]["input"] for entry in feasible_entries]
        flat_low_indices: list[int] = []
        flat_low_inputs: list[dict[str, Any]] = []
        for idx, entry in enumerate(feasible_entries):
            if entry["low_input_item"] is not None:
                flat_low_indices.append(idx)
                flat_low_inputs.append(entry["low_input_item"]["input"])
        # 合并高/低端点一次送入 calculate_many，减少 Yandex 佣金批量请求次数。
        combined_results = session.calculate_many([*flat_inputs, *flat_low_inputs])
        all_results = combined_results[:len(flat_inputs)]
        all_low_results = combined_results[len(flat_inputs):]
        low_result_by_idx = dict(zip(flat_low_indices, all_low_results, strict=True))
        if request.co_publish_groups:
            raw_results = deepcopy(all_results)
            raw_low_by_idx = deepcopy(low_result_by_idx)

        for idx, entry in enumerate(feasible_entries):
            check_cancellation()
            rec = entry["record"]
            vid = rec["virtual_sku_id"]
            # 逐候选独立选仓，避免大件/超重候选连坐拉垮轻小件候选；同卡组合由 co_publish_groups 单独统一选仓。
            high_calc = unify_yandex_warehouse(session, [entry["input_item"]], [all_results[idx]])[0]
            batch = {"ok": True, "items": [{"sku_id": vid, "result": high_calc}]}
            low_batch = None
            low_by_target: dict[str, dict[str, Any]] = {}
            if idx in low_result_by_idx:
                low_calc = unify_yandex_warehouse(
                    session, [entry["low_input_item"]], [low_result_by_idx[idx]]
                )[0]
                low_batch = {"ok": True, "items": [{"sku_id": vid, "result": low_calc}]}
                for q in low_calc.get("results") or []:
                    if isinstance(q, dict):
                        low_by_target[target_key(q)] = q
            _attach_package_estimate_checks(batch, low_batch, entry["estimate_meta"])
            rec["quotes"] = _build_quote_models(
                high_calc, low_by_target, rec["comparable_units"], eligible_quotes_by_target
            )

    candidate_models: list[BundleSimulationCandidateResult] = []
    for rec in candidate_records:
        cand = rec["candidate"]
        quotes = rec["quotes"]
        overall_feasible = not rec["excluded_reason"] and any(q.feasible for q in quotes)
        reason = rec["excluded_reason"]
        if not reason and not overall_feasible:
            first_err = next((q.excluded_reason for q in quotes if q.excluded_reason), "")
            reason = first_err or "所有目标市场均不可行"
        candidate_models.append(
            BundleSimulationCandidateResult(
                candidate_id=cand.candidate_id,
                name=cand.name,
                source_sku_id=rec["source_sku_id"],
                is_bundle=rec["is_bundle"],
                total_units=rec["total_units"],
                comparable_units=rec["comparable_units"],
                comparable_unit_label=rec["comparable_unit_label"],
                components=rec["components"],
                available_stock=rec["available_stock"],
                cost_cny=round(rec["cost_cny"], 2) if rec["cost_cny"] is not None else None,
                package_source=rec["package_source"],
                package_basis=rec["package_basis"],
                high_package=rec["high_package"],
                low_package=rec["low_package"],
                feasible=overall_feasible,
                excluded_reason=reason,
                quotes=quotes,
            )
        )

    cand_model_by_id = {model.candidate_id: model for model in candidate_models}
    feasible_idx_by_cid = {
        entry["record"]["candidate"].candidate_id: idx
        for idx, entry in enumerate(feasible_entries)
    }
    co_publish_results: list[BundleSimulationCoPublishGroupResult] = []
    for group in request.co_publish_groups:
        check_cancellation()
        excluded_members = [
            cid for cid in group.candidate_ids
            if cid not in feasible_idx_by_cid
        ]
        if excluded_members:
            details = "；".join(
                f"{cid}：{cand_model_by_id[cid].excluded_reason or '不可行'}"
                for cid in excluded_members
            )
            co_publish_results.append(
                BundleSimulationCoPublishGroupResult(
                    group_id=group.group_id,
                    name=group.name,
                    candidate_ids=list(group.candidate_ids),
                    feasible=False,
                    excluded_reason=f"同卡组含前置不可行成员：{details}",
                    candidates=[
                        BundleSimulationCoPublishCandidateResult(
                            candidate_id=cid,
                            name=cand_model_by_id[cid].name,
                            feasible=cand_model_by_id[cid].feasible,
                            excluded_reason=cand_model_by_id[cid].excluded_reason,
                            quotes=list(cand_model_by_id[cid].quotes),
                        )
                        for cid in group.candidate_ids
                    ],
                )
            )
            continue

        assert session is not None
        group_indices = [feasible_idx_by_cid[cid] for cid in group.candidate_ids]
        group_inputs = [feasible_entries[idx]["input_item"] for idx in group_indices]
        group_high_raw = [deepcopy(raw_results[idx]) for idx in group_indices]
        group_high_calcs = unify_yandex_warehouse(session, group_inputs, group_high_raw)
        vid_to_cid = {
            feasible_entries[idx]["record"]["virtual_sku_id"]: cid
            for idx, cid in zip(group_indices, group.candidate_ids, strict=True)
        }
        group_batch = {
            "ok": True,
            "items": [
                {"sku_id": feasible_entries[idx]["record"]["virtual_sku_id"], "result": calc}
                for idx, calc in zip(group_indices, group_high_calcs, strict=True)
            ],
        }
        group_estimate_meta: dict[str, dict[str, Any]] = {}
        for idx in group_indices:
            group_estimate_meta.update(feasible_entries[idx]["estimate_meta"])
        low_by_cid_target: dict[str, dict[str, dict[str, Any]]] = {cid: {} for cid in group.candidate_ids}
        if group_estimate_meta:
            group_low_inputs: list[dict[str, Any]] = []
            group_low_raw: list[dict[str, Any]] = []
            group_low_vids: list[str] = []
            for idx in group_indices:
                entry = feasible_entries[idx]
                vid = entry["record"]["virtual_sku_id"]
                if entry["low_input_item"] is not None:
                    group_low_inputs.append(entry["low_input_item"])
                    group_low_raw.append(deepcopy(raw_low_by_idx[idx]))
                    group_low_vids.append(vid)
                else:
                    non_mercado_targets = [
                        deepcopy(t)
                        for t in entry["input_item"]["input"].get("targets") or []
                        if str(t.get("platform") or "").lower() != "mercadolibre"
                    ]
                    if non_mercado_targets:
                        group_low_inputs.append({
                            "sku_id": vid,
                            "input": {**entry["input_item"]["input"], "targets": non_mercado_targets},
                        })
                        raw_res = deepcopy(raw_results[idx])
                        filtered = [
                            q for q in (raw_res.get("results") or [])
                            if str(q.get("platform") or "").lower() != "mercadolibre"
                        ]
                        raw_res["results"] = filtered
                        raw_res["targets"] = filtered
                        group_low_raw.append(raw_res)
                        group_low_vids.append(vid)
            group_low_batch = None
            if group_low_inputs:
                group_low_calcs = unify_yandex_warehouse(session, group_low_inputs, group_low_raw)
                group_low_batch = {
                    "ok": True,
                    "items": [
                        {"sku_id": vid, "result": calc}
                        for vid, calc in zip(group_low_vids, group_low_calcs, strict=True)
                    ],
                }
                for vid, calc in zip(group_low_vids, group_low_calcs, strict=True):
                    cid = vid_to_cid[vid]
                    for q in calc.get("results") or []:
                        if isinstance(q, dict):
                            low_by_cid_target[cid][target_key(q)] = q
            _attach_package_estimate_checks(group_batch, group_low_batch, group_estimate_meta)

        group_wh_id, displaced_skus, wh_error = _extract_warehouse_selection(group_high_calcs, vid_to_cid)
        group_eligible_quotes: dict[str, list[dict[str, Any]]] = {t_key: [] for t_key in target_keys}
        group_members: list[BundleSimulationCoPublishCandidateResult] = []
        summary_candidates: list[BundleSimulationCandidateResult] = []
        for idx, cid, calc in zip(group_indices, group.candidate_ids, group_high_calcs, strict=True):
            base_model = cand_model_by_id[cid]
            g_quotes = _build_quote_models(
                calc,
                low_by_cid_target[cid],
                base_model.comparable_units,
                group_eligible_quotes,
            )
            m_feasible = not wh_error and any(q.feasible for q in g_quotes)
            m_reason = wh_error if wh_error else (
                "" if m_feasible else (next((q.excluded_reason for q in g_quotes if q.excluded_reason), "") or "所有目标市场均不可行")
            )
            group_members.append(
                BundleSimulationCoPublishCandidateResult(
                    candidate_id=cid,
                    name=base_model.name,
                    feasible=m_feasible,
                    excluded_reason=m_reason,
                    quotes=g_quotes,
                )
            )
            summary_candidates.append(
                base_model.model_copy(update={
                    "feasible": m_feasible,
                    "excluded_reason": m_reason,
                    "quotes": g_quotes,
                })
            )
        group_summaries = _build_market_summaries(target_keys, summary_candidates, group_eligible_quotes)
        group_feasible = not wh_error and all(member.feasible for member in group_members)
        group_reason = wh_error
        if not group_reason and not group_feasible:
            first_bad = next((m for m in group_members if not m.feasible), None)
            group_reason = f"{first_bad.candidate_id}：{first_bad.excluded_reason}" if first_bad else "同卡组存在不可行成员"
        co_publish_results.append(
            BundleSimulationCoPublishGroupResult(
                group_id=group.group_id,
                name=group.name,
                candidate_ids=list(group.candidate_ids),
                feasible=group_feasible,
                excluded_reason=group_reason,
                yandex_warehouse_id=group_wh_id,
                displaced_skus=displaced_skus,
                market_summaries=group_summaries,
                candidates=group_members,
            )
        )

    market_summaries = _build_market_summaries(target_keys, candidate_models, eligible_quotes_by_target)
    feasible_count = sum(1 for item in candidate_models if item.feasible)
    simulation_id = uuid4().hex[:16]
    created_at = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    result = DraftBundlePricingSimulateResult(
        simulation_id=simulation_id,
        draft_id=request.draft_id,
        product_id=product_id,
        product_updated_at=product_updated_at,
        draft_updated_at=draft_updated_at,
        created_at=created_at,
        target_keys=target_keys,
        target_category_ids=category_overrides,
        candidate_count=len(candidate_models),
        feasible_count=feasible_count,
        excluded_count=len(candidate_models) - feasible_count,
        market_summaries=market_summaries,
        candidates=candidate_models,
        co_publish_groups=co_publish_results,
    )
    simulation_store.save(
        simulation_id=simulation_id,
        draft_id=request.draft_id,
        product_id=product_id,
        product_updated_at=product_updated_at,
        draft_updated_at=draft_updated_at,
        environment_fingerprint=_pricing_environment(),
        configuration_fingerprint=_fingerprint(_configuration_basis(store_config_loader())),
        pricing_basis_fingerprint=draft_pricing_basis_fingerprint(original_draft, target_keys),
        target_keys=target_keys,
        payload=result.model_dump(mode="json"),
    )
    return result


__all__ = ["simulate_bundle_pricing"]
