"""包装外尺寸估算只在副本上试算；先生成短期提议校验覆盖，再经顶层确认按商品版本写入。"""
from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass, field
from decimal import Decimal
import hashlib
import json
import re
from typing import Annotated, Any, Protocol
from uuid import uuid4

from erp_web.international_shipping.tables import extra_small_size_excess
from erp_web.product_model import SOURCE_IMAGE_ORIGINS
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
_REQUIRED_SKU_IMAGE_SCAN_CAP = 16
_CAPACITY_RANGE_RE = re.compile(
    r"(?<![A-Za-z0-9.])\d+(?:\.\d+)?\s*(?:ml|mL|ML|毫升|l|L|升)?\s*[-~～至到]\s*\d+(?:\.\d+)?\s*(?:ml|mL|ML|毫升|l|L|升)(?![A-Za-z])"
)
_CAPACITY_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9.])(\d+(?:\.\d+)?)\s*(ml|mL|ML|毫升|l|L|升)(?![A-Za-z])(?:\s*[*xX×]\s*(\d{1,3})(?![A-Za-z0-9.]))?"
)
_NON_RIGID_OR_ACCESSORY_KEYWORDS = (
    "折叠", "可折叠", "伸缩", "充气", "气囊", "抽真空",
    "真空袋", "压缩袋", "垃圾袋", "收纳袋", "防水袋", "手提袋", "包装袋",
    "购物袋", "保鲜袋", "密封袋", "自封袋", "布袋", "行李袋", "软袋", "水袋", "冰袋", "米袋",
    "背包", "双肩包", "书包", "斜挎包", "旅行包", "帆布包", "无纺布", "软包", "软瓶",
    "平板包装", "平板发货", "拆装", "拼装", "自装",
    "替换芯", "替换装", "补充装", "滤芯", "内胆", "密封圈", "配件", "专用盖",
    "浓缩", "泡腾", "兑水", "适用", "适配",
    "foldable", "collapsible", "inflatable", "backpack", "bag", "pouch", "sack",
    "flat-pack", "unassembled", "replacement", "refill", "filter", "gasket", "concentrate",
)
_NESTABLE_KEYWORDS = (
    "套叠", "嵌套", "叠放", "叠装", "可叠", "堆叠发货", "nestable", "nested", "stackable",
)


class PackageEstimateStore(DraftPricingStore, Protocol):
    def update_product_sku_facts(
        self, payload: dict[str, Any], *, confirmed_estimates: dict[str, dict[str, ConfirmedEdgeEstimate]],
    ) -> dict[str, Any]: ...


@dataclass(frozen=True)
class PackageEstimateScope:
    products: PackageEstimateStore
    load_tariff: Callable[..., dict]
    proposals: ExpiringCache = field(default_factory=lambda: ExpiringCache(ttl=1800, capacity=256))
    vision_available: Callable[[], bool] | None = None
    read_images_loader: Callable[[str, str], set[str]] | None = None


def _valid_source_image_ids(product: dict[str, Any]) -> set[str]:
    source = product.get("source") if isinstance(product.get("source"), dict) else {}
    pool = source.get("image_pool") if isinstance(source.get("image_pool"), list) else []
    origins = SOURCE_IMAGE_ORIGINS | {"local_upload"}
    return {
        str(item.get("id") or "").strip()
        for item in pool
        if isinstance(item, dict)
        and str(item.get("id") or "").strip()
        and item.get("status") not in {"empty", "failed", "error", "pending"}
        and item.get("origin") in origins
        and not item.get("derived_from_id")
    }


def _check_unread_source_images(
    *,
    draft_id: str,
    product: dict[str, Any],
    expanded: list[SkuPackageEstimate],
    scope: PackageEstimateScope,
    execution: AiExecutionContext | None,
) -> None:
    if execution is None or scope.vision_available is None or scope.read_images_loader is None:
        return
    conversation_id = str(execution.business_scope.get("conversation_id") or "").strip()
    if not conversation_id or not scope.vision_available():
        return
    valid_source_ids = _valid_source_image_ids(product)
    if not valid_source_ids:
        return

    all_skus_by_id = {
        str(sku.get("id") or "").strip(): sku
        for sku in product.get("sku_items") or []
        if isinstance(sku, dict) and str(sku.get("id") or "").strip()
    }
    required_assets: dict[str, list[str]] = {}

    def _register_asset(asset_id: str, label: str) -> None:
        if not asset_id or asset_id not in valid_source_ids:
            return
        labels = required_assets.setdefault(asset_id, [])
        if label and label not in labels:
            labels.append(label)

    for item in expanded:
        row = all_skus_by_id.get(item.sku_id)
        if not row:
            continue
        own_asset = str(row.get("image_asset_id") or "").strip()
        _register_asset(own_asset, str(row.get("name") or item.sku_id))
        for comp in row.get("bundle_components") or []:
            if not isinstance(comp, dict):
                continue
            child_id = str(comp.get("sku_id") or "").strip()
            child = all_skus_by_id.get(child_id)
            if not child:
                continue
            child_asset = str(child.get("image_asset_id") or "").strip()
            child_label = f"{str(child.get('name') or child_id)}（组合子件）"
            _register_asset(child_asset, child_label)

    product_id = str(product.get("product_id") or "").strip()
    already_read = scope.read_images_loader(conversation_id, product_id)

    if required_assets:
        required_target = min(len(required_assets), _REQUIRED_SKU_IMAGE_SCAN_CAP)
        covered = sum(1 for aid in required_assets if aid in already_read)
        if covered < required_target:
            unread_ids = [aid for aid in required_assets if aid not in already_read]
            unread_items = [
                {"asset_id": aid, "sku_labels": required_assets[aid][:4]}
                for aid in unread_ids[:20]
            ]
            sample = "、".join(
                f"{aid}（{'/'.join(required_assets[aid][:2])}）" for aid in unread_ids[:4]
            )
            raise BusinessCapabilityError(
                "UNREAD_SKU_SOURCE_IMAGES",
                (
                    f"尚有 {len(unread_ids)} 张目标规格（含组合 SKU 引用的未勾选子 SKU）对应的来源原图未查看：{sample}。"
                    f"请先用 product_image_read(product_id='{product_id}', asset_id=...) 精读这些原图，"
                    f"或调用 product_image_read(product_id='{product_id}', draft_id='{draft_id}', mode='locate') "
                    "网格快筛全部原图核查尺寸标注与外观比例后，再提交估算。"
                ),
                retryable=True,
                details={
                    "product_id": product_id,
                    "draft_id": draft_id,
                    "unread_count": len(unread_ids),
                    "unread_asset_ids": unread_ids[:20],
                    "unread_items": unread_items,
                },
            )
        return

    if not (already_read & valid_source_ids):
        raise BusinessCapabilityError(
            "UNREAD_SKU_SOURCE_IMAGES",
            (
                f"当前商品共有 {len(valid_source_ids)} 张可用来源原图，但尚未查看任何图片。"
                f"请先调用 product_image_read(product_id='{product_id}', draft_id='{draft_id}', mode='locate') "
                "网格快筛（或指定 asset_id 读图）排查详情图/主图中的尺寸标注与外观形态后，再提交估算。"
            ),
            retryable=True,
            details={
                "product_id": product_id,
                "draft_id": draft_id,
                "available_source_image_count": len(valid_source_ids),
            },
        )


def _parse_capacity_text_ml(text: str) -> tuple[float, float, int] | None:
    raw = str(text or "").strip()
    if not raw or _CAPACITY_RANGE_RE.search(raw):
        return None
    segments = [seg.strip() for seg in re.split(r"[+＋]", raw) if seg.strip()]
    if not segments:
        return None
    total_ml = 0.0
    max_single_ml = 0.0
    total_units = 0
    matched_any = False

    for segment in segments:
        matches = list(_CAPACITY_TOKEN_RE.finditer(segment))
        if not matches:
            continue
        parsed_values: list[tuple[float, int]] = []
        for match in matches:
            try:
                amount = float(match.group(1))
            except ValueError:
                return None
            unit = match.group(2).lower()
            single_ml = amount * 1000.0 if unit in {"l", "升"} else amount
            if not (50.0 <= single_ml <= 200_000.0):
                continue
            mult = int(match.group(3)) if match.group(3) else 1
            if mult < 1 or mult > 100:
                continue
            parsed_values.append((single_ml, mult))
        if not parsed_values:
            continue
        if len(parsed_values) > 1:
            base_ml, base_mult = parsed_values[0]
            if all(
                mult == base_mult and abs(val - base_ml) <= max(base_ml * 0.05, 1.0)
                for val, mult in parsed_values[1:]
            ):
                parsed_values = [(base_ml, base_mult)]
            else:
                return None
        single_ml, mult = parsed_values[0]
        total_ml += single_ml * mult
        max_single_ml = max(max_single_ml, single_ml)
        total_units += mult
        matched_any = True

    if not matched_any or total_ml <= 0:
        return None
    return total_ml, max_single_ml, max(1, total_units)


def _sku_rated_capacity_ml(
    row: dict[str, Any],
    all_skus_by_id: dict[str, dict[str, Any]],
    *,
    title_fallback: tuple[float, float, int] | None = None,
    title_label: str = "",
) -> tuple[float, float, int, str] | None:
    components = row.get("bundle_components") or []
    if components:
        total_ml = 0.0
        max_single_ml = 0.0
        total_units = 0
        parts: list[str] = []
        for comp in components:
            if not isinstance(comp, dict):
                continue
            child = all_skus_by_id.get(str(comp.get("sku_id") or "").strip())
            if not child:
                continue
            qty = max(1, int(comp.get("quantity") or 1))
            parsed = _parse_capacity_text_ml(str(child.get("name") or ""))
            if parsed is None and isinstance(child.get("options"), dict):
                parsed = _parse_capacity_text_ml(" ".join(str(v or "") for v in child["options"].values()))
            if parsed is None and title_fallback is not None:
                parsed = title_fallback
            if parsed is None:
                continue
            child_total, child_max_single, child_units = parsed
            total_ml += child_total * qty
            max_single_ml = max(max_single_ml, child_max_single)
            total_units += child_units * qty
            parts.append(f"{child.get('name') or child.get('id')}×{qty}")
        if total_ml > 0:
            return total_ml, max_single_ml, max(1, total_units), " + ".join(parts)
        return None

    name = str(row.get("name") or "").strip()
    parsed = _parse_capacity_text_ml(name)
    if parsed is None and isinstance(row.get("options"), dict):
        parsed = _parse_capacity_text_ml(" ".join(str(v or "") for v in row["options"].values()))
    if parsed is None and title_fallback is not None:
        total_ml, max_single_ml, total_units = title_fallback
        return total_ml, max_single_ml, total_units, title_label or name or str(row.get("id") or "")
    if parsed is None:
        return None
    total_ml, max_single_ml, total_units = parsed
    return total_ml, max_single_ml, total_units, name or str(row.get("id") or "")


def _check_capacity_volume_consistency(
    *,
    product: dict[str, Any],
    expanded: list[SkuPackageEstimate],
) -> None:
    all_skus_by_id = {
        str(sku.get("id") or "").strip(): sku
        for sku in product.get("sku_items") or []
        if isinstance(sku, dict) and str(sku.get("id") or "").strip()
    }
    source = product.get("source") if isinstance(product.get("source"), dict) else {}
    product_title = " ".join(
        str(value or "")
        for value in (product.get("name"), product.get("title"), source.get("title"))
        if value
    )
    # 若全部原子 SKU 均未在规格名/选项写明容量（例如仅按颜色分 SKU 的“5L长方形储物桶”），才回退读取商品标题的单一容量。
    any_atomic_has_capacity = any(
        (
            _parse_capacity_text_ml(str(sku.get("name") or "")) is not None
            or (
                isinstance(sku.get("options"), dict)
                and _parse_capacity_text_ml(" ".join(str(v or "") for v in sku["options"].values())) is not None
            )
        )
        for sku in all_skus_by_id.values()
        if not sku.get("bundle_components")
    )
    title_fallback = None if any_atomic_has_capacity else _parse_capacity_text_ml(product_title)

    violations: list[dict[str, Any]] = []
    for item in expanded:
        row = all_skus_by_id.get(item.sku_id)
        if not row:
            continue
        options = row.get("options") if isinstance(row.get("options"), dict) else {}
        context_text = " ".join(
            [
                product_title,
                str(row.get("name") or ""),
                " ".join(str(v or "") for v in options.values()),
                str(item.basis or ""),
            ]
        ).lower()
        if any(keyword in context_text for keyword in _NON_RIGID_OR_ACCESSORY_KEYWORDS):
            continue
        rated = _sku_rated_capacity_ml(
            row,
            all_skus_by_id,
            title_fallback=title_fallback,
            title_label=product_title[:40],
        )
        if rated is None:
            continue
        total_ml, max_single_ml, total_units, breakdown = rated

        existing_dims = row.get("package_dimensions") if isinstance(row.get("package_dimensions"), dict) else {}
        resolved_edges: dict[str, Decimal] = {}
        for edge in PACKAGE_FIELDS[:3]:
            if edge in item.dimensions:
                resolved_edges[edge] = item.dimensions[edge].suggested
            else:
                existing_val = positive_measurement(existing_dims.get(edge))
                if existing_val is not None:
                    resolved_edges[edge] = existing_val
        if len(resolved_edges) < 3:
            continue

        is_nestable = total_units >= 2 and any(keyword in context_text for keyword in _NESTABLE_KEYWORDS)
        effective_ml = max_single_ml if is_nestable else total_ml
        min_ratio = 1.12 if max_single_ml < 10_000.0 else 1.05
        box_vol_cm3 = float(
            resolved_edges["length_cm"] * resolved_edges["width_cm"] * resolved_edges["height_cm"]
        )
        if box_vol_cm3 < effective_ml * min_ratio:
            violations.append(
                {
                    "sku_id": item.sku_id,
                    "sku_name": str(row.get("name") or item.sku_id),
                    "rated_capacity_ml": round(effective_ml, 1),
                    "rated_breakdown": breakdown,
                    "proposed_box_volume_cm3": round(box_vol_cm3, 1),
                    "volume_ratio": round(box_vol_cm3 / effective_ml, 3),
                    "min_required_ratio": min_ratio,
                    "suggested_edges_cm": {
                        edge: float(resolved_edges[edge]) for edge in PACKAGE_FIELDS[:3]
                    },
                }
            )

    if violations:
        sample = "；".join(
            (
                f"{v['sku_name']} 标称容积 {round(v['rated_capacity_ml'] / 1000.0, 2)}L"
                f"（{int(round(v['rated_capacity_ml']))} cm³），当前建议外箱仅 "
                f"{int(round(v['proposed_box_volume_cm3']))} cm³（{v['volume_ratio']:.2f}×，"
                f"低于刚性容器最小外包下限 {v['min_required_ratio']:.2f}×）"
            )
            for v in violations[:4]
        )
        raise BusinessCapabilityError(
            "PACKAGE_ESTIMATE_VOLUME_TOO_SMALL",
            (
                f"物理容积自检未通过（共 {len(violations)} 个规格）：{sample}。"
                "刚性容器包装外箱体积须计入壁厚、盖子/提手/量杯等凸起结构与装箱余量（常见带盖容器外包体积约为标称容积的 1.4–2.3 倍），"
                "不能把内部标称容积直接当成外箱长×宽×高；若该商品确属可嵌套叠放或拆装/平板发货，请在 basis 中明确说明套叠或拆装方式后重新提议。"
            ),
            retryable=True,
            details={"violation_count": len(violations), "violations": violations[:20]},
        )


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
        "服务端自动展开到逐 SKU 并校验完整覆盖、范围、版本、区间合法性、SKU/组合子件来源原图是否已查看，"
        "以及标称容积与外箱体积的物理一致性（不受 100 项限制）。"
        "估算前务必通过 product_image_read（多图用 mode='locate' 快筛后再精读）核查目标 SKU 及组合 SKU 全部子件原图（即使子 SKU 未勾选）；"
        "刚性带盖容器外箱体积须计入壁厚、提手/盖子/量杯凸起与装箱余量，不可将内部标称容积直接当作外箱体积。"
        "估算组合 SKU（bundle_components 非空）外箱尺寸时，须先核对各子 SKU 尺寸与实物图形态："
        "可叠放/嵌套品（如盘碗/衣物/开放式收纳盒）长宽取最大、厚度按叠放增量估算并在 basis 注明套叠；不可叠放刚体按并排装箱排布并留外箱余量。"
        "仅组合 SKU 支持传 allow_overwrite=true 重估已有边长（审批卡片会显示旧值对比）。"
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
        _check_unread_source_images(
            draft_id=request.draft_id,
            product=product,
            expanded=expanded,
            scope=scope,
            execution=execution,
        )
        _check_capacity_volume_consistency(
            product=product,
            expanded=expanded,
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
