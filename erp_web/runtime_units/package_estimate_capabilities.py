"""包装外尺寸估算只在副本上试算；先生成短期提议校验覆盖，再经顶层确认按商品版本写入。"""
from collections.abc import Callable
from contextlib import AbstractContextManager
from copy import deepcopy
from dataclasses import dataclass, field
from decimal import Decimal
import hashlib
import json
from typing import Annotated, Any, Protocol
from uuid import uuid4

from erp_web.international_shipping.tables import extra_small_size_excess
from erp_web.product_model.bundle_model import bundle_package_bounds, is_bundle_sku, validate_and_recompute_bundle_skus
from erp_web.product_model.dimension_checks import FIELD_NAMES, gross_weight_error, package_warnings
from erp_web.product_model.package_facts import EDGE_FIELDS, package_endpoint_product, rigid_capacity_ml, sku_has_active_estimate
from erp_web.product_model.sku_model import PACKAGE_FIELDS, positive_measurement
from erp_web.runtime_units.market_capability_support import load_draft
from erp_web.schemas.ai_tools import ToolApprovalSnapshot
from erp_web.schemas.ai_trace import AiExecutionContext
from erp_web.schemas.package_estimates import (
    EdgeEstimate,
    PackageEstimateGroupSummary,
    PackageEstimatesConfirmRequest,
    PackageEstimatesProposeRequest,
    PackageEstimatesProposeResult,
    PackageFreightPreview,
    PackageFreightPreviewRequest,
    SkuPackageEstimate,
)
from erp_web.schemas.product import ConfirmedEdgeEstimate
from erp_web.schemas.product_facts import ProductSkuFactsUpdateResult
from erp_web.services.ai_tool_declaration import Injected, ai_tool
from erp_web.services.capability_errors import BusinessCapabilityError
from erp_web.services.package_freight_preview import local_freight_preview
from erp_web.services.pricing_cache import ExpiringCache
from erp_web.services.tool_approval import verify_execution_approval

PROPOSE = "draft_package_estimates_propose"
CONFIRM = "draft_package_estimates_confirm"
_WRITE_CHUNK_SIZE = 500


class PackageEstimateStore(Protocol):
    def mutation_scope(self, arguments: dict[str, Any]) -> AbstractContextManager: ...
    def load_draft_content(self, draft_id: str) -> tuple[dict[str, Any], dict[str, Any] | None, int]: ...
    def update_product_sku_facts(
        self, payload: dict[str, Any], *, confirmed_estimates: dict[str, dict[str, ConfirmedEdgeEstimate]],
    ) -> dict[str, Any]: ...


@dataclass(frozen=True)
class PackageEstimateScope:
    products: PackageEstimateStore
    load_tariff: Callable[..., dict]
    proposals: ExpiringCache = field(default_factory=lambda: ExpiringCache(ttl=1800, capacity=256))


def _check_package_bounds(
    product: dict[str, Any], candidates: dict[str, dict[str, Decimal]],
) -> None:
    """按本次改动的 SKU 汇总可核实的冲突，描述文字不参与判定。"""
    if not candidates:
        return
    by_id = {row["id"]: row for row in product["sku_items"]}
    violations = []
    for sku_id, dimensions in candidates.items():
        row = by_id[sku_id]
        edges = sorted((dimensions[k] for k in EDGE_FIELDS), reverse=True)
        volume = edges[0] * edges[1] * edges[2]
        capacity = rigid_capacity_ml(row, by_id)
        name = row.get("name") or sku_id
        if volume < capacity:
            violations.append({
                "sku_id": sku_id, "sku_name": name, "code": "PACKAGE_ESTIMATE_VOLUME_TOO_SMALL",
                "rated_capacity_ml": float(capacity), "proposed_box_volume_cm3": float(volume),
                "message": f"{name} 建议包装体积 {volume} cm³ 小于本款已确认的刚性容量 {capacity} mL",
            })
            continue
        if not is_bundle_sku(row):
            continue
        bounds = bundle_package_bounds(product, row)
        # 单品独立外箱大小不能作为多件合箱的硬下限。
        if not bounds or bounds["source_kind"] != "product":
            continue
        minimum = bounds["min_edges_cm"]
        if any(float(v) + 0.05 < m for v, m in zip(edges, minimum)) or float(volume) + 1e-6 < bounds["min_volume_cm3"]:
            violations.append({
                "sku_id": sku_id, "sku_name": name, "code": "PACKAGE_ESTIMATE_BUNDLE_TOO_SMALL",
                "suggested_edges_cm": [float(v) for v in edges], "suggested_volume_cm3": float(volume),
                **bounds,
                "message": f"{name} 建议包装小于子件本体下限（各边 {minimum} cm，体积 {bounds['min_volume_cm3']} cm³）",
            })
    if violations:
        sample = "；".join(v["message"] for v in violations[:4])
        raise BusinessCapabilityError(
            violations[0]["code"],
            f"共 {len(violations)} 款包装尺寸需复核，{sample}。请核对发货内容和尺寸，不能按本体合箱时先将组合设为独立估算。",
            retryable=True, details={"violation_count": len(violations), "violations": violations[:20]},
        )


def _validate_overwrite_reasons(row: dict[str, Any], item: SkuPackageEstimate) -> None:
    reasons = item.overwrite_reasons
    if reasons.keys() - item.dimensions.keys():
        raise BusinessCapabilityError("PACKAGE_OVERWRITE_REASON", "替换依据只能填写本次提交的字段。")
    if len(item.dimensions) == 1:
        return
    missing = [
        FIELD_NAMES[key] for key in item.dimensions
        if positive_measurement(row["package_dimensions"].get(key)) and key not in reasons
    ]
    if missing:
        raise BusinessCapabilityError(
            "PACKAGE_OVERWRITE_REASON",
            f"{item.sku_id} 缺少{'、'.join(missing)}的替换依据，请逐项填写 overwrite_reasons，保留无依据的原值。",
            retryable=True,
        )
    if "weight_kg" in reasons and any(reasons["weight_kg"] == reasons.get(k) for k in PACKAGE_FIELDS[:3]):
        raise BusinessCapabilityError("PACKAGE_OVERWRITE_REASON", "毛重须单独说明净重和包材依据，不能沿用边长的更正理由。", retryable=True)


def _confirmed_edges(item: SkuPackageEstimate) -> dict[str, ConfirmedEdgeEstimate]:
    return {
        key: {
            **edge.model_dump(), "origin": "ai",
            "basis": item.basis + ("。更正依据为" + item.overwrite_reasons[key] if key in item.overwrite_reasons else ""),
        }
        for key, edge in item.dimensions.items()
    }


def _overlay_estimate(row: dict[str, Any], item: SkuPackageEstimate) -> dict[str, Any]:
    return {
        **row,
        "package_dimensions": {**row["package_dimensions"], **{k: str(e.suggested) for k, e in item.dimensions.items()}},
        "package_estimates": {**(row.get("package_estimates") or {}), **_confirmed_edges(item)},
    }


def _validate_estimates(
    *,
    draft_id: str,
    expected_product_updated_at: str,
    estimates: list[SkuPackageEstimate],
    scope: PackageEstimateScope,
    require_full_coverage: bool = False,
    preview_only: bool = False,
):
    draft, product = load_draft(scope.products, draft_id)
    if product["updated_at"] != expected_product_updated_at:
        raise BusinessCapabilityError("PACKAGE_ESTIMATE_STALE", "商品资料已更新，请重新读取并核对估算。")
    selected = {row["sku_id"] for row in draft["sku_items"] if row.get("selected")}
    rows = {row["id"]: row for row in product["sku_items"] if row.get("active", True)}
    bundle_child_ids = {
        str(comp.get("sku_id") or "").strip()
        for sku_id in selected
        for comp in ((rows.get(sku_id) or {}).get("bundle_components") or [])
        if isinstance(comp, dict) and str(comp.get("sku_id") or "").strip()
    }
    covered_edges: dict[str, set[str]] = {}
    candidates: dict[str, dict[str, Decimal]] = {}
    for item in estimates:
        row = rows.get(item.sku_id)
        in_selected = item.sku_id in selected
        is_bundle_child_weight_only = (
            row is not None
            and not in_selected
            and item.sku_id in bundle_child_ids
            and not is_bundle_sku(row)
            and set(item.dimensions.keys()) == {"weight_kg"}
        )
        if row is None or (not in_selected and not is_bundle_child_weight_only):
            raise BusinessCapabilityError(
                "PACKAGE_ESTIMATE_SCOPE",
                "估算只能用于当前草稿已选且启用的 SKU（或已选组合 SKU 引用的原子子 SKU 的毛重）。",
            )
        if item.sku_name and item.sku_name != row.get("name"):
            raise BusinessCapabilityError("PACKAGE_ESTIMATE_SKU_NAME", "规格名称与 SKU ID 不匹配，请核对估算对象。")
        if is_bundle_sku(row) and "weight_kg" in item.dimensions:
            raise BusinessCapabilityError(
                "PACKAGE_ESTIMATE_BUNDLE_WEIGHT",
                f"{item.sku_id} 是组合 SKU，毛重默认按原子子 SKU 自动求和派生；请对对应子 SKU 估算毛重，如需单独覆盖组合重量请通过组合 SKU 编辑设置手动微调。",
            )
        dims = row["package_dimensions"]
        for key in item.dimensions:
            if positive_measurement(dims.get(key)) is not None and not item.allow_overwrite:
                raise BusinessCapabilityError(
                    "PACKAGE_DIMENSION_EXISTS",
                    f"{item.sku_id} 已有包装{FIELD_NAMES[key]}，如需比较或纠正，请传 allow_overwrite=true。"
                    "试算不写入，正式提议再说明旧值疑点和新依据，经审批后保存。",
                )
        weight = item.dimensions.get("weight_kg")
        if weight and (error := gross_weight_error(row, weight.low, estimated=True)):
            raise BusinessCapabilityError("PACKAGE_WEIGHT_BELOW_NET", f"{item.sku_id} 区间下限不合理，{error}", retryable=True)
        if not preview_only:
            _validate_overwrite_reasons(row, item)
        merged_dims: dict[str, Decimal] = {}
        for field_key in PACKAGE_FIELDS:
            if field_key in item.dimensions:
                merged_dims[field_key] = Decimal(str(item.dimensions[field_key].suggested))
            elif (existing_val := positive_measurement(dims.get(field_key))) is not None:
                merged_dims[field_key] = existing_val
        tiny_edges = [
            FIELD_NAMES[edge]
            for edge in PACKAGE_FIELDS[:3]
            if edge in item.dimensions and merged_dims[edge] < Decimal("0.1")
        ]
        if tiny_edges:
            raise BusinessCapabilityError(
                "PACKAGE_ESTIMATE_MEASUREMENT_SUSPICIOUS",
                f"{item.sku_id} 包装{'、'.join(tiny_edges)}建议值小于 0.1 cm，请核对单位（cm）及是否误用商品本体厚度。",
                retryable=True,
            )
        if all(field_key in merged_dims for field_key in PACKAGE_FIELDS):
            volume_cm3 = merged_dims["length_cm"] * merged_dims["width_cm"] * merged_dims["height_cm"]
            density_g_per_cm3 = merged_dims["weight_kg"] * Decimal("1000") / volume_cm3
            if density_g_per_cm3 > Decimal("25"):
                raise BusinessCapabilityError(
                    "PACKAGE_ESTIMATE_MEASUREMENT_SUSPICIOUS",
                    f"{item.sku_id} 建议毛重与包装体积密度达 {density_g_per_cm3:.1f} g/cm³（超过 25 g/cm³），请核对 g/kg 与 mm/cm 单位换算。",
                    retryable=True,
                )
        if not item.dimensions.keys().isdisjoint(EDGE_FIELDS) and all(k in merged_dims for k in EDGE_FIELDS):
            candidates[item.sku_id] = merged_dims
        covered_edges[item.sku_id] = set(item.dimensions.keys())
    if require_full_coverage:
        proposed_fields = {key for item in estimates for key in item.dimensions}
        coverage_edges = tuple(PACKAGE_FIELDS[:3]) if proposed_fields.intersection(PACKAGE_FIELDS[:3]) else ()
        check_weight = "weight_kg" in proposed_fields
        missing_by_sku: dict[str, dict[str, Any]] = {}

        def _record_missing(target_id: str, target_row: dict[str, Any], field_key: str) -> None:
            entry = missing_by_sku.setdefault(
                target_id,
                {"sku_id": target_id, "sku_name": str(target_row.get("name") or ""), "missing_edges": []},
            )
            if field_key not in entry["missing_edges"]:
                entry["missing_edges"].append(field_key)

        for sku_id in selected:
            row = rows.get(sku_id)
            if not row:
                continue
            dims = row["package_dimensions"]
            for edge in coverage_edges:
                if positive_measurement(dims.get(edge)) is None and edge not in covered_edges.get(sku_id, set()):
                    _record_missing(sku_id, row, edge)
            if check_weight and positive_measurement(dims.get("weight_kg")) is None:
                if is_bundle_sku(row):
                    for comp in row.get("bundle_components") or []:
                        child_id = str(comp.get("sku_id") or "").strip() if isinstance(comp, dict) else ""
                        child_row = rows.get(child_id)
                        if not child_row:
                            continue
                        if (
                            positive_measurement(child_row["package_dimensions"].get("weight_kg")) is None
                            and "weight_kg" not in covered_edges.get(child_id, set())
                        ):
                            _record_missing(child_id, child_row, "weight_kg")
                elif "weight_kg" not in covered_edges.get(sku_id, set()):
                    _record_missing(sku_id, row, "weight_kg")
        missing_skus = list(missing_by_sku.values())
        if missing_skus:
            sample = "、".join(
                f"{item['sku_name'] or item['sku_id']}({item['sku_id']})" for item in missing_skus[:5]
            )
            raise BusinessCapabilityError(
                "PACKAGE_ESTIMATE_INCOMPLETE",
                f"提议未覆盖本次估算所需的全部缺失包装字段：仍缺 {len(missing_skus)} 个（如 {sample}）。请补齐后重新提议。",
                details={"missing_count": len(missing_skus), "missing_skus": missing_skus[:30]},
            )
    _check_package_bounds(product, candidates)
    return draft, product, rows


def _preview_context(request: PackageFreightPreviewRequest, scope: PackageEstimateScope):
    return _validate_estimates(
        draft_id=request.draft_id,
        expected_product_updated_at=request.expected_product_updated_at,
        estimates=list(request.estimates),
        scope=scope,
        preview_only=True,
    )


def _expand_proposal_request(
    request: PackageEstimatesProposeRequest,
    rows: dict[str, dict[str, Any]],
) -> tuple[list[SkuPackageEstimate], list[dict[str, Any]]]:
    """把分组与单项统一展开为逐 SKU 估算与审批分组展示结构。"""
    expanded: list[SkuPackageEstimate] = []
    review_groups: list[dict[str, Any]] = []
    for group in request.groups:
        for key in group.dimensions:
            known = {
                val for sid in group.sku_ids
                if (val := positive_measurement(((rows.get(sid) or {}).get("product_dimensions") or {}).get(key))) is not None
            }
            if len(known) > 1:
                raise BusinessCapabilityError(
                    "PACKAGE_GROUP_CONFLICT",
                    f"{group.label} 的本体 {key} 存在不同数值，请拆分该字段的估算或逐 SKU 提议。",
                    retryable=True,
                )
        items_meta = []
        for sku_id in group.sku_ids:
            expanded.append(
                SkuPackageEstimate(
                    sku_id=sku_id,
                    dimensions=group.dimensions,
                    basis=group.basis,
                    allow_overwrite=group.allow_overwrite,
                    overwrite_reasons=group.overwrite_reasons,
                )
            )
            sku_row = rows.get(sku_id) or {}
            name = str(sku_row.get("name") or "")
            old_dims = sku_row.get("package_dimensions") if isinstance(sku_row.get("package_dimensions"), dict) else {}
            prev = {
                key: str(old_dims.get(key) or "")
                for key in group.dimensions
                if positive_measurement(old_dims.get(key)) is not None
            }
            meta: dict[str, Any] = {"sku_id": sku_id, "sku_name": name}
            if prev:
                meta["previous_dimensions"] = prev
            items_meta.append(meta)
        review_groups.append(
            {
                "label": group.label,
                "sku_count": len(group.sku_ids),
                "sample_names": [
                    item["sku_name"] or item["sku_id"] for item in items_meta[:3]
                ],
                "dimensions": {
                    key: edge.model_dump(mode="json")
                    for key, edge in group.dimensions.items()
                },
                "basis": group.basis,
                "overwrite_reasons": group.overwrite_reasons,
                "items": items_meta,
            }
        )
    if request.estimates:
        buckets: dict[str, dict[str, Any]] = {}
        for item in request.estimates:
            expanded.append(item)
            dims_json = {key: edge.model_dump(mode="json") for key, edge in item.dimensions.items()}
            sig = json.dumps({"d": dims_json, "b": item.basis, "r": item.overwrite_reasons}, ensure_ascii=False, sort_keys=True)
            row_name = item.sku_name or str((rows.get(item.sku_id) or {}).get("name") or "")
            bucket = buckets.get(sig)
            if bucket is None:
                bucket = {
                    "label": row_name or item.sku_id,
                    "dimensions": dims_json,
                    "basis": item.basis,
                    "overwrite_reasons": item.overwrite_reasons,
                    "items": [],
                }
                buckets[sig] = bucket
            sku_row = rows.get(item.sku_id) or {}
            old_dims = sku_row.get("package_dimensions") if isinstance(sku_row.get("package_dimensions"), dict) else {}
            prev = {
                key: str(old_dims.get(key) or "")
                for key in item.dimensions
                if positive_measurement(old_dims.get(key)) is not None
            }
            meta = {"sku_id": item.sku_id, "sku_name": row_name}
            if prev:
                meta["previous_dimensions"] = prev
            bucket["items"].append(meta)
        for idx, bucket in enumerate(buckets.values(), start=1):
            items_meta = bucket["items"]
            label = (
                items_meta[0]["sku_name"] or items_meta[0]["sku_id"]
                if len(items_meta) == 1
                else f"规格组 {idx}"
            )
            review_groups.append(
                {
                    "label": label,
                    "sku_count": len(items_meta),
                    "sample_names": [
                        item["sku_name"] or item["sku_id"] for item in items_meta[:3]
                    ],
                    "dimensions": bucket["dimensions"],
                    "basis": bucket["basis"],
                    "overwrite_reasons": bucket["overwrite_reasons"],
                    "items": items_meta,
                }
            )
    return expanded, review_groups


def _estimates_digest(estimates: list[dict[str, Any]]) -> str:
    encoded = json.dumps(estimates, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _load_stored_proposal(proposal_id: str, scope: PackageEstimateScope) -> dict[str, Any]:
    stored = scope.proposals.get(proposal_id)
    if not isinstance(stored, dict):
        raise BusinessCapabilityError(
            "PACKAGE_ESTIMATE_PROPOSAL_EXPIRED",
            "包装估算提议不存在或已过期，请重新调用 draft_package_estimates_propose 生成。",
        )
    return stored


def _review_snapshot_from_proposal(stored: dict[str, Any], product: dict[str, Any]) -> ToolApprovalSnapshot:
    groups = stored["review_groups"]
    group_names = "、".join(
        f"{group['label']}（{group['sku_count']} 个）" for group in groups[:3]
    )
    suffix = f"等 {len(groups)} 组，共 {stored['sku_count']} 个规格" if len(groups) > 3 else f"（共 {stored['sku_count']} 个规格）"
    overwrite_count = sum(
        1
        for group in groups
        for item in group.get("items") or []
        if item.get("previous_dimensions")
    )
    overwrite_note = f"，其中 {overwrite_count} 个规格将覆盖已有值" if overwrite_count else ""
    review_count = sum(1 for group in groups for item in group["items"] if item.get("package_warnings"))
    review_note = f" 有 {review_count} 个规格存在包装疑点，请展开复核。" if review_count else ""
    return ToolApprovalSnapshot(
        summary=f"将建议的包装尺寸或毛重保存到 {group_names}{suffix}{overwrite_note}的商品资料，供引用该商品的草稿核价。{review_note}",
        approval_tier="local",
        canonical_payload={
            "proposal_id": stored["proposal_id"],
            "draft_id": stored["draft_id"],
            "product_id": product["product_id"],
            "expected_product_updated_at": stored["expected_product_updated_at"],
            "sku_count": stored["sku_count"],
            "estimates_digest": stored["estimates_digest"],
            "review": {
                "proposal_id": stored["proposal_id"],
                "draft_id": stored["draft_id"],
                "product_id": product["product_id"],
                "sku_count": stored["sku_count"],
                "groups": groups,
            },
        },
    )


def _prepare_review(request: PackageEstimatesConfirmRequest, scope: PackageEstimateScope) -> ToolApprovalSnapshot:
    stored = _load_stored_proposal(request.proposal_id, scope)
    estimates = [SkuPackageEstimate.model_validate(item) for item in stored["estimates"]]
    with scope.products.mutation_scope({"draft_id": stored["draft_id"]}):
        _, product, _ = _validate_estimates(
            draft_id=stored["draft_id"],
            expected_product_updated_at=stored["expected_product_updated_at"],
            estimates=estimates,
            scope=scope,
            require_full_coverage=False,
        )
        return _review_snapshot_from_proposal(stored, product)


@ai_tool(
    name=PROPOSE,
    permission="product.read",
    side_effect="none",
    version="1",
    description=(
        "生成包装尺寸（cm）或毛重（kg）估算及纠正提议，不写入商品，返回 proposal_id 供 "
        "draft_package_estimates_confirm 审批保存。用于包装缺口、拆装或折叠发货、纠正已有包装。即使已有本体尺寸也可估算。"
        "先用 product_sku_facts_update 保存本体及适用的装箱策略，核对派生结果。独立估算按部件摆放和包装标注计算。"
        "可直接提交单款或多款，同一估算适用的规格可合并到 groups。校验范围、版本、区间、按本次字段类型的缺失覆盖及本款已确认的刚性容量和适用的子件下限。"
        "先复用可靠且适用的资料；证据不足或冲突时按需读图，数值模糊时精读，不要求读完所有关联图片。"
        "basis 写明来源、原值单位、对应规格与包装假设。毛重下限须计入包材增量并大于已知净重。"
        "不同规格仅在同一估算确实适用时分组；组合须说明数量、套叠/并排方式，组合毛重对原子子 SKU 估算由系统自动求和派生。"
        "纠正已有值须 allow_overwrite=true，多字段时逐项填写 overwrite_reasons，毛重单独举证。核对 package_warnings 再送审。"
    ),
)
def draft_package_estimates_propose(
    request: PackageEstimatesProposeRequest,
    scope: Annotated[PackageEstimateScope, Injected()],
    execution: Annotated[AiExecutionContext, Injected()] = None,  # type: ignore[assignment]
) -> PackageEstimatesProposeResult:
    with scope.products.mutation_scope({"draft_id": request.draft_id}):
        draft, product = load_draft(scope.products, request.draft_id)
        rows = {row["id"]: row for row in product["sku_items"] if row.get("active", True)}
        expanded, review_groups = _expand_proposal_request(request, rows)
        _validate_estimates(
            draft_id=request.draft_id,
            expected_product_updated_at=request.expected_product_updated_at,
            estimates=expanded,
            scope=scope,
            require_full_coverage=request.require_full_coverage,
        )
    warnings = {
        item.sku_id: issues for item in expanded
        if (issues := package_warnings(product, _overlay_estimate(rows[item.sku_id], item)))
    }
    for group in review_groups:
        for meta in group["items"]:
            if meta["sku_id"] in warnings:
                meta["package_warnings"] = warnings[meta["sku_id"]]
    estimates_dump = [item.model_dump(mode="json") for item in expanded]
    proposal_id = f"pkg_{uuid4().hex}"
    stored = {
        "proposal_id": proposal_id,
        "draft_id": request.draft_id,
        "product_id": product["product_id"],
        "expected_product_updated_at": request.expected_product_updated_at,
        "sku_count": len(expanded),
        "estimates": estimates_dump,
        "estimates_digest": _estimates_digest(estimates_dump),
        "review_groups": review_groups,
    }
    scope.proposals.put(proposal_id, stored)
    return PackageEstimatesProposeResult(
        package_warnings=warnings,
        proposal_id=proposal_id,
        draft_id=request.draft_id,
        product_id=product["product_id"],
        expected_product_updated_at=request.expected_product_updated_at,
        sku_count=len(expanded),
        group_count=len(review_groups),
        groups=[
            PackageEstimateGroupSummary(
                label=group["label"],
                sku_count=group["sku_count"],
                sample_names=group["sample_names"],
                dimensions={
                    key: EdgeEstimate.model_validate(edge)
                    for key, edge in group["dimensions"].items()
                },
                basis=group["basis"],
            )
            for group in review_groups
        ],
    )


@ai_tool(
    name=CONFIRM,
    permission="product.write",
    side_effect="write",
    approval_required=True,
    approval_snapshot=_prepare_review,
    idempotency="required",
    idempotency_keys=("operation_key",),
    recovery_policy="manual",
    version="2",
    description=(
        "提交由 draft_package_estimates_propose 生成的包装估算提议（只传 proposal_id）等待审批并写入商品资料。"
        "审批框按组展示各规格尺寸/毛重区间、依据及已有值对比；审批通过后（询问审批需用户确认，自动审批或完全授权自动批准）服务端逐 SKU 保存"
        "建议值、区间与依据；拒绝后按用户要求重新生成提议。不要用普通商品写工具保存推断。"
    ),
)
def draft_package_estimates_confirm(
    request: PackageEstimatesConfirmRequest,
    scope: Annotated[PackageEstimateScope, Injected()],
    execution: Annotated[AiExecutionContext, Injected()],
) -> ProductSkuFactsUpdateResult:
    stored = _load_stored_proposal(request.proposal_id, scope)
    estimates = [SkuPackageEstimate.model_validate(item) for item in stored["estimates"]]
    with scope.products.mutation_scope({"draft_id": stored["draft_id"]}):
        execution.bounded_timeout_seconds()
        _, product, _ = _validate_estimates(
            draft_id=stored["draft_id"],
            expected_product_updated_at=stored["expected_product_updated_at"],
            estimates=estimates,
            scope=scope,
            require_full_coverage=False,
        )
        verify_execution_approval(
            execution,
            snapshot=_review_snapshot_from_proposal(stored, product),
            capability_name=CONFIRM,
            capability_version="2",
            stale_code="PACKAGE_ESTIMATE_STALE",
        )
        changes = []
        origins = {}
        for item in estimates:
            changes.append({
                "sku_id": item.sku_id,
                "package_dimensions": {
                    key: edge.suggested for key, edge in item.dimensions.items()
                },
            })
            origins[item.sku_id] = _confirmed_edges(item)
        expected_updated_at = stored["expected_product_updated_at"]
        total_changed = 0
        warnings = {}
        updated_sku_ids: list[str] = []
        last_result: dict[str, Any] = {}
        for start in range(0, len(changes), _WRITE_CHUNK_SIZE):
            chunk = changes[start : start + _WRITE_CHUNK_SIZE]
            chunk_origins = {row["sku_id"]: origins[row["sku_id"]] for row in chunk}
            last_result = scope.products.update_product_sku_facts(
                {
                    "product_id": product["product_id"],
                    "expected_updated_at": expected_updated_at,
                    "changes": chunk,
                },
                confirmed_estimates=chunk_origins,
            )
            expected_updated_at = last_result["updated_at"]
            total_changed += int(last_result.get("changed_count") or 0)
            warnings.update(last_result.get("package_warnings") or {})
            updated_sku_ids.extend(last_result.get("sku_ids") or [])
        scope.proposals.discard(request.proposal_id)
        return ProductSkuFactsUpdateResult.model_validate(
            {
                "product_id": product["product_id"],
                "updated_at": expected_updated_at,
                "changed_count": total_changed,
                "package_warnings": warnings,
                "sku_ids": updated_sku_ids,
            }
        )


def _size_check_endpoints(
    low_dims: dict[str, Any],
    high_dims: dict[str, Any],
    *,
    has_weight_interval: bool,
    policy: dict[str, Any],
) -> str:
    max_g = Decimal(policy["max_g"])
    weight_low = positive_measurement(low_dims.get("weight_kg"))
    weight_high = positive_measurement(high_dims.get("weight_kg"))
    weight_crossed = False
    if has_weight_interval and weight_low is not None and weight_high is not None:
        if weight_low * 1000 > max_g:
            return "包装毛重整个区间已超过轻小件上限"
        weight_crossed = weight_high * 1000 > max_g
    elif weight_low is not None and weight_low * 1000 > max_g:
        return "包装毛重已超过轻小件上限"
    low, high = [], []
    for key in PACKAGE_FIELDS[:3]:
        low_val = positive_measurement(low_dims.get(key))
        high_val = positive_measurement(high_dims.get(key))
        if low_val is not None and high_val is not None:
            low.append(low_val)
            high.append(high_val)
        else:
            return "缺少有效的包装边长，且毛重区间跨过轻小件上限" if weight_crossed else "缺少有效的包装边长"
    if extra_small_size_excess(low, policy):
        return "整个区间超过轻小件尺寸限制"
    crossed = list(extra_small_size_excess(high, policy))
    if weight_crossed:
        crossed.append("包装毛重")
    if crossed:
        kind = "轻小件门槛" if weight_crossed else "尺寸门槛"
        return f"区间跨过{kind}，请核实" + "、".join(crossed)
    if has_weight_interval:
        return "整个区间符合轻小件尺寸与毛重限制，货值及渠道另行核对"
    return "整个区间符合轻小件尺寸限制，重量、货值及渠道另行核对"


def _size_check(item, dims, policy):
    low_dims = dict(dims or {})
    high_dims = dict(dims or {})
    for key, edge in item.dimensions.items():
        low_dims[key] = str(edge.low)
        high_dims[key] = str(edge.high)
    return _size_check_endpoints(
        low_dims,
        high_dims,
        has_weight_interval="weight_kg" in item.dimensions,
        policy=policy,
    )


@ai_tool(
    name="draft_package_estimates_preview", permission="pricing.read",
    description=(
        "试算已选 SKU 包装区间，不写入。比较已有值须 allow_overwrite=true，逐字段 overwrite_reasons 留到正式提议。"
        "支持传 sku_ids（直接试算已由 product_dimensions 派生的包装区间）和/或 estimates（试算待提议的 AI 估算区间）；"
        "当估算 SKU 同时缺毛重且有估算依据时，须在同一次 estimates 中一并传入 weight_kg 区间，一次性产出档位判定。"
        "仅按本地费率表比较 Yandex（RUB）和 Ozon（CNY）包装区间的基础运费，不核价、不换汇、不选仓。"
        "货值、实际可用渠道和仓库须正式核价。无本地运费表的平台不请求远端。"
        "tier_verdicts 覆盖所有试算 SKU 和目标市场，scenarios 每端仅展示前 40 条参考费用和前 20 条异常。"
        "crosses 表示参考分组变化，route_changed 为同组渠道变化，amount_changed 为同渠道金额变化，"
        "locked 仅指两端费用和渠道相同，unavailable 表示资料或规则不足。结合 yandex_extra_small_checks 定位跨门槛字段。"
    ),
)
def draft_package_estimates_preview(
    request: PackageFreightPreviewRequest, scope: Annotated[PackageEstimateScope, Injected()],
) -> PackageFreightPreview:
    with scope.products.mutation_scope({"draft_id": request.draft_id}):
        draft, product, rows = _preview_context(request, scope)
    selected = {row["sku_id"] for row in draft["sku_items"] if row.get("selected")}
    invalid_sku_ids = [sid for sid in request.sku_ids if sid not in selected or sid not in rows]
    if invalid_sku_ids:
        raise BusinessCapabilityError(
            "PACKAGE_ESTIMATE_SCOPE",
            "试算 sku_ids 只能包含当前草稿已选且启用的 SKU。",
        )
    preview_sku_ids = list(dict.fromkeys([*(item.sku_id for item in request.estimates), *request.sku_ids]))
    available = {f"{t['platform']}:{t['site']}".lower(): t["platform"].lower() for t in draft["target_sites"]}
    targets = [key.lower() for key in request.target_keys] or list(available)
    if not targets or len(set(targets)) != len(targets) or not set(targets) <= available.keys():
        raise BusinessCapabilityError("PACKAGE_ESTIMATE_SCOPE", "试算市场必须属于当前草稿，且不能重复。")
    snapshots, tariff_errors = {}, {}
    for platform in dict.fromkeys(available[key] for key in targets):
        if platform not in {"yandex", "ozon"}:
            tariff_errors[platform] = "此平台需要在线报价，请在正式核价时查询运费"
            continue
        try:
            snapshots[platform] = scope.load_tariff(platform)
        except FileNotFoundError:
            tariff_errors[platform] = "本地运费版本文件缺失，请检查已导入的运费表"
        except ValueError as exc:
            tariff_errors[platform] = f"本地运费表不可用，{exc}"
    # 把本次待试算估算叠加到商品副本的 package_estimates，统一走 package_endpoint_product 端点投影。
    overlay_product = deepcopy(product)
    overlay_rows = {row["id"]: row for row in overlay_product["sku_items"] if row.get("active", True)}
    for item in request.estimates:
        overlay_rows[item.sku_id].update(_overlay_estimate(rows[item.sku_id], item))

    low_product = package_endpoint_product(overlay_product, "low")
    high_product = package_endpoint_product(overlay_product, "high")
    low_rows = {row["id"]: row for row in low_product["sku_items"] if row.get("active", True)}
    high_rows = {row["id"]: row for row in high_product["sku_items"] if row.get("active", True)}

    checks = {}
    if "yandex" in snapshots:
        policy = snapshots["yandex"]["content"]["policies"]["extra_small"]
        for sid in preview_sku_ids:
            lo_dims = low_rows[sid]["package_dimensions"]
            hi_dims = high_rows[sid]["package_dimensions"]
            checks[sid] = _size_check_endpoints(
                lo_dims, hi_dims, policy=policy,
                has_weight_interval=(
                    sku_has_active_estimate(overlay_rows[sid], "weight_kg")
                    or positive_measurement(lo_dims.get("weight_kg")) != positive_measurement(hi_dims.get("weight_kg"))
                ),
            )
    warnings = {
        sid: issues for sid in preview_sku_ids
        if (issues := package_warnings(product, overlay_rows[sid]))
    }
    return local_freight_preview(
        markets=targets, sku_ids=preview_sku_ids, low_rows=low_rows, high_rows=high_rows,
        snapshots=snapshots, tariff_errors=tariff_errors, checks=checks,
    ).model_copy(update={"package_warnings": warnings})


PACKAGE_ESTIMATE_CAPABILITIES = (
    draft_package_estimates_preview,
    draft_package_estimates_propose,
    draft_package_estimates_confirm,
)
