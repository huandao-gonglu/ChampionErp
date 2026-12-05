"""包装外尺寸估算只在副本上试算；先生成短期提议校验覆盖，再经顶层确认按商品版本写入。"""
from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass, field
from decimal import Decimal
import hashlib
import json
from typing import Annotated, Any, Protocol
from uuid import uuid4

from erp_web.international_shipping.tables import extra_small_size_excess
from erp_web.product_model.sku_model import PACKAGE_FIELDS, positive_measurement
from erp_web.runtime_units.draft_pricing import DraftPricingStore, prepare_pricing_inputs
from erp_web.runtime_units.market_capability_support import load_draft
from erp_web.runtime_units.pricing_batch import calculate_sku_prices
from erp_web.schemas.ai_tools import ToolApprovalSnapshot
from erp_web.schemas.ai_trace import AiExecutionContext
from erp_web.schemas.draft_pricing import DraftPricingRequest
from erp_web.schemas.package_estimates import (
    EdgeEstimate,
    FreightSample,
    FreightScenario,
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
from erp_web.services.pricing_cache import ExpiringCache
from erp_web.services.tool_approval import verify_execution_approval

PROPOSE = "draft_package_estimates_propose"
CONFIRM = "draft_package_estimates_confirm"
EDGE_LABELS = {"length_cm": "长", "width_cm": "宽", "height_cm": "高"}
_WRITE_CHUNK_SIZE = 500


class PackageEstimateStore(DraftPricingStore, Protocol):
    def update_product_sku_facts(
        self, payload: dict[str, Any], *, confirmed_estimates: dict[str, dict[str, ConfirmedEdgeEstimate]],
    ) -> dict[str, Any]: ...


@dataclass(frozen=True)
class PackageEstimateScope:
    products: PackageEstimateStore
    load_tariff: Callable[..., dict]
    proposals: ExpiringCache = field(default_factory=lambda: ExpiringCache(ttl=1800, capacity=256))


def _validate_estimates(
    *,
    draft_id: str,
    expected_product_updated_at: str,
    estimates: list[SkuPackageEstimate],
    scope: PackageEstimateScope,
    require_full_coverage: bool = False,
):
    draft, product = load_draft(scope.products, draft_id)
    if product["updated_at"] != expected_product_updated_at:
        raise BusinessCapabilityError("PACKAGE_ESTIMATE_STALE", "商品资料已更新，请重新读取并核对估算。")
    selected = {row["sku_id"] for row in draft["sku_items"] if row.get("selected")}
    rows = {row["id"]: row for row in product["sku_items"] if row.get("active", True)}
    covered_edges: dict[str, set[str]] = {}
    for item in estimates:
        if item.sku_id not in selected or item.sku_id not in rows:
            raise BusinessCapabilityError("PACKAGE_ESTIMATE_SCOPE", "估算只能用于当前草稿已选且启用的 SKU。")
        row = rows[item.sku_id]
        if item.sku_name and item.sku_name != row.get("name"):
            raise BusinessCapabilityError("PACKAGE_ESTIMATE_SKU_NAME", "规格名称与 SKU ID 不匹配，请核对估算对象。")
        dims = row["package_dimensions"]
        allow_bundle_overwrite = bool(item.allow_overwrite and row.get("bundle_components"))
        for key in item.dimensions:
            if positive_measurement(dims.get(key)) is not None and not allow_bundle_overwrite:
                raise BusinessCapabilityError(
                    "PACKAGE_DIMENSION_EXISTS",
                    f"{item.sku_id} 已有包装{EDGE_LABELS[key]}，请保留已有值；错误资料需单独更正。",
                )
        covered_edges[item.sku_id] = set(item.dimensions.keys())
    if require_full_coverage:
        missing_skus = []
        for sku_id in selected:
            row = rows.get(sku_id)
            if not row:
                continue
            dims = row["package_dimensions"]
            needed = [
                edge for edge in PACKAGE_FIELDS[:3]
                if positive_measurement(dims.get(edge)) is None
            ]
            if not needed:
                continue
            uncovered = [edge for edge in needed if edge not in covered_edges.get(sku_id, set())]
            if uncovered:
                missing_skus.append({
                    "sku_id": sku_id,
                    "sku_name": str(row.get("name") or ""),
                    "missing_edges": uncovered,
                })
        if missing_skus:
            sample = "、".join(
                f"{item['sku_name'] or item['sku_id']}({item['sku_id']})" for item in missing_skus[:5]
            )
            raise BusinessCapabilityError(
                "PACKAGE_ESTIMATE_INCOMPLETE",
                f"提议未覆盖全部缺失包装尺寸的已选 SKU：仍缺 {len(missing_skus)} 个（如 {sample}）。请补齐后重新提议。",
                details={"missing_count": len(missing_skus), "missing_skus": missing_skus[:30]},
            )
    return draft, product, rows


def _estimate_context(request, scope):
    return _validate_estimates(
        draft_id=request.draft_id,
        expected_product_updated_at=request.expected_product_updated_at,
        estimates=list(request.estimates),
        scope=scope,
        require_full_coverage=False,
    )


def _expand_proposal_request(
    request: PackageEstimatesProposeRequest,
    rows: dict[str, dict[str, Any]],
) -> tuple[list[SkuPackageEstimate], list[dict[str, Any]]]:
    """把分组与单项统一展开为逐 SKU 估算与审批分组展示结构。"""
    expanded: list[SkuPackageEstimate] = []
    review_groups: list[dict[str, Any]] = []
    for group in request.groups:
        items_meta = []
        for sku_id in group.sku_ids:
            expanded.append(
                SkuPackageEstimate(
                    sku_id=sku_id,
                    dimensions=group.dimensions,
                    basis=group.basis,
                    allow_overwrite=group.allow_overwrite,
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
                "items": items_meta,
            }
        )
    if request.estimates:
        buckets: dict[str, dict[str, Any]] = {}
        for item in request.estimates:
            expanded.append(item)
            dims_json = {key: edge.model_dump(mode="json") for key, edge in item.dimensions.items()}
            sig = json.dumps({"d": dims_json, "b": item.basis}, ensure_ascii=False, sort_keys=True)
            row_name = item.sku_name or str((rows.get(item.sku_id) or {}).get("name") or "")
            bucket = buckets.get(sig)
            if bucket is None:
                bucket = {
                    "label": row_name or item.sku_id,
                    "dimensions": dims_json,
                    "basis": item.basis,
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
    return ToolApprovalSnapshot(
        summary=f"将建议的包装外尺寸保存到 {group_names}{suffix}的商品资料，供引用该商品的草稿核价。",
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
        "在 run_code 内生成并校验包装外尺寸估算提议（不写入商品资料），返回 proposal_id 供顶层 "
        "draft_package_estimates_confirm(proposal_id=...) 审批写入。优先用 groups 按同尺寸规格分组提交，"
        "服务端自动展开到逐 SKU 并校验完整覆盖、范围、版本与区间合法性（不受 100 项限制）。"
        "估算组合 SKU（bundle_components 非空）外箱尺寸时，须先核对各子 SKU 尺寸与实物图形态："
        "可叠放/嵌套品（如盘碗/衣物/收纳盒）长宽取最大、厚度按叠放增量估算；不可叠放刚体按并排装箱排布并留外箱余量。"
        "仅组合 SKU 支持传 allow_overwrite=true 重估已有边长（审批卡片会显示旧值对比）。"
    ),
)
def draft_package_estimates_propose(
    request: PackageEstimatesProposeRequest,
    scope: Annotated[PackageEstimateScope, Injected()],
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
        "审批框按组展示各规格尺寸区间与依据；审批通过后（询问审批需用户确认，自动审批或完全授权自动批准）服务端逐 SKU 保存"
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
            origins[item.sku_id] = {
                key: {**edge.model_dump(), "basis": item.basis}
                for key, edge in item.dimensions.items()
            }
        expected_updated_at = stored["expected_product_updated_at"]
        total_changed = 0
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
            updated_sku_ids.extend(last_result.get("sku_ids") or [])
        scope.proposals.discard(request.proposal_id)
        return ProductSkuFactsUpdateResult.model_validate(
            {
                "product_id": product["product_id"],
                "updated_at": expected_updated_at,
                "changed_count": total_changed,
                "sku_ids": updated_sku_ids,
            }
        )


def _size_check(item, dims, policy):
    weight = positive_measurement(dims.get("weight_kg"))
    if weight is not None and weight * 1000 > Decimal(policy["max_g"]):
        return "包装毛重已超过轻小件上限"
    low, high = [], []
    for key in EDGE_LABELS:
        edge = item.dimensions.get(key)
        if edge:
            low.append(Decimal(str(edge.low)))
            high.append(Decimal(str(edge.high)))
        elif (known := positive_measurement(dims.get(key))) is not None:
            low.append(known)
            high.append(known)
        else:
            return "缺少有效的包装边长"
    if extra_small_size_excess(low, policy):
        return "整个区间超过轻小件尺寸限制"
    crossed = extra_small_size_excess(high, policy)
    if crossed:
        return "区间跨过尺寸门槛，请核实" + "、".join(crossed)
    return "整个区间符合轻小件尺寸限制，重量、货值及渠道另行核对"


def _scenario_quote(endpoint, inputs, estimated_ids):
    quotes, errors = [], []
    result = calculate_sku_prices({"items": inputs})
    for item in result["items"]:
        sku_id = item["sku_id"]
        result_row = item["result"]
        if result_row.get("error"):
            errors.append(f"{sku_id}：{result_row['error']}")
        for issue in result_row.get("errors") or []:
            errors.append(f"{sku_id}：{issue.get('message', '')}")
        for quote in result_row.get("results") or []:
            market = quote.get("target_key") or f"{quote.get('platform', '')}:{quote.get('site', '')}"
            if not quote.get("ok"):
                errors.extend(f"{sku_id} {market}：{issue['message']}" for issue in quote.get("errors", []))
                continue
            if sku_id not in estimated_ids:
                continue
            basis = quote["calculation_basis"]
            destinations = basis.get("destination_shipping") or [{"basis": basis}]
            for destination in destinations:
                part = destination["basis"]
                evidence = part.get("shipping_evidence") or {}
                plan = evidence.get("fulfillment_plan") or {}
                quotes.append(FreightSample(
                    sku_id=sku_id, market="/".join(filter(None, [market, destination.get("site_id"), destination.get("logistic_type")])),
                    route=evidence.get("route") or ("手动运费" if part["shipping_quote_mode"] == "manual" else "自动报价"), warehouse=str(plan.get("publish_warehouse_id") or ""),
                    amount=float(part["shipping_amount"]), currency=part["shipping_currency"],
                ))
    return _scenario(endpoint, quotes, errors)


def _scenario(endpoint, quotes, errors):
    # 整组选仓仍覆盖全部已选 SKU，模型回执保留总数并限制明细体量。
    unique_errors = list(dict.fromkeys(errors))
    return FreightScenario(
        endpoint=endpoint, quote_count=len(quotes), quotes=quotes[:40],
        error_count=len(unique_errors), errors=[message[:240] for message in unique_errors[:20]],
    )


@ai_tool(
    name="draft_package_estimates_preview", permission="pricing.read",
    description="仅用于已选 SKU 缺失包装边长的估算，不接受已有有效值的边长，不用于查询已有运费的渠道明细。按草稿已保存的核价设置、全部已选 SKU、当前运费规则分别试算包装尺寸区间的两个端点，返回渠道、仓库和费用。需要时传 target_keys 限定市场。每端返回估算范围的报价总数、前 40 条报价及前 20 条异常；只比较已返回的明细。相同端点只算一次。结果只用于比较，不产生可应用的核价预览。缺重量或成本时仍可向用户展示尺寸建议。"
)
def draft_package_estimates_preview(
    request: PackageFreightPreviewRequest, scope: Annotated[PackageEstimateScope, Injected()],
) -> PackageFreightPreview:
    with scope.products.mutation_scope({"draft_id": request.draft_id}):
        draft, product, rows = _estimate_context(request, scope)
    pricing = DraftPricingRequest(draft_id=request.draft_id, target_keys=request.target_keys)
    targets = request.target_keys or [f"{t['platform']}:{t['site']}" for t in draft["target_sites"]]
    checks = {}
    if any(key.lower().startswith("yandex:") for key in targets):
        try:
            policy = scope.load_tariff("yandex")["content"]["policies"]["extra_small"]
        except (ValueError, FileNotFoundError):
            policy = None
        if policy:
            checks = {item.sku_id: _size_check(item, rows[item.sku_id]["package_dimensions"], policy)
                      for item in request.estimates}
    scenarios = []
    estimated_ids = {item.sku_id for item in request.estimates}
    for endpoint in ("low", "high"):
        if scenarios and all(edge.low == edge.high for item in request.estimates for edge in item.dimensions.values()):
            scenarios.append(scenarios[0].model_copy(update={"endpoint": "high"}))
            break
        for item in request.estimates:
            rows[item.sku_id]["package_dimensions"].update({key: getattr(edge, endpoint) for key, edge in item.dimensions.items()})
        try:
            inputs, _, _ = prepare_pricing_inputs(pricing, deepcopy(draft), product)
        except BusinessCapabilityError as exc:
            issues = (exc.details or {}).get("errors") or []
            errors = [str(issue["message"]) for issue in issues] or [str(exc)]
            scenarios.append(_scenario(endpoint, [], errors))
            continue
        scenarios.append(_scenario_quote(endpoint, inputs, estimated_ids))
    return PackageFreightPreview(yandex_extra_small_checks=checks, scenarios=scenarios)


PACKAGE_ESTIMATE_CAPABILITIES = (
    draft_package_estimates_preview,
    draft_package_estimates_propose,
    draft_package_estimates_confirm,
)
