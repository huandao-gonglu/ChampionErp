"""商品 SKU、来源更新与草稿选品的纯数据契约。"""

from __future__ import annotations

from copy import deepcopy
from decimal import Decimal, InvalidOperation
import hashlib
import json
import math
import uuid
from typing import Any

from erp_web.schemas.category_grouping import listing_group_name
from erp_web.schemas.product import BODY_DETAIL_FIELDS, BODY_FIELDS
from .body_dimensions import needs_body_confirmation, specification_dimensions
from .common import package_mode
from .bundle_model import is_bundle_sku, normalize_bundle_components, validate_and_recompute_bundle_skus
from .package_facts import (
    EDGE_FIELDS,
    PACKAGE_FIELDS,
    can_allocate_product_dimensions_to_skus,
    normalize_estimate_origin,
    normalize_packaging_profile,
    supplier_declared_package_estimates,
)
from .sku_image_model import ensure_source_image_asset
from .image_pool_model import normalize_image_pool

SKU_FACT_FIELDS = (
    "name",
    "options",
    "cost_cny",
    "supplier_stock",
    "image_asset_id",
    "barcode",
    "product_dimensions",
    "product_dimension_basis",
    "packaging_profile",
    "package_mode",
    "package_dimensions",
    "battery",
    "liquid",
)


def text(value: Any) -> str:
    return str(value if value is not None else "").strip()


def record(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def sku_fingerprint(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def default_master_sku(sku_id: str) -> str:
    """商品级稳定主货号：仅与物理商品 SKU 身份绑定，不随草稿改变。"""
    return "SKU-" + sku_fingerprint([sku_id])[:16].upper()


def positive_measurement(value: Any) -> Decimal | None:
    """来源与旧数据允许空串或无效文本；只有有限正数可作包装事实。"""
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        return None
    return number if number.is_finite() and number > 0 else None


def package_measurement_warnings(package: dict[str, Any]) -> list[str]:
    """筛出量级可疑的已填包装值；只提示核对，不据此换算或判定商品事实。

    薄片、长杆等特殊商品可能触发提示，必须结合原图及实际发货包装复核。
    未触发规则也不表示已核实净毛重、单位或 SKU 对应关系。
    """
    values = {key: positive_measurement(package.get(key)) for key in PACKAGE_FIELDS}
    edges = [values[key] for key in PACKAGE_FIELDS[:3] if values[key] is not None]
    warnings = []
    if any(edge < Decimal("0.1") for edge in edges):
        warnings.append("包装边长小于 0.1 cm，请核对单位及是否误用了商品本体厚度。")
    if len(edges) == 3:
        if max(edges) / min(edges) > 100:
            warnings.append("包装最长边与最短边相差超过 100 倍，请核对小数点、单位和发货形态。")
        weight = values["weight_kg"]
        if weight is not None and weight * 1000 / (edges[0] * edges[1] * edges[2]) > 25:
            warnings.append("重量与包装体积的比值超过 25 g/cm³，请核对 g/kg、mm/cm 及净毛重。")
    return warnings


def _dimension_sources(raw: dict[str, Any], dimensions: dict[str, str]) -> dict[str, Any]:
    return {
        key: deepcopy(source)
        for key, source in record(raw.get("product_dimension_sources")).items()
        if key in BODY_FIELDS and isinstance(source, dict)
        and source.get("kind") in ("image", "ocr", "group", "reference")
        and (value := positive_measurement(dimensions.get(key))) is not None
        and positive_measurement(source.get("value")) == value
    }


def normalize_product_skus(value: Any) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in value if isinstance(value, list) else []:
        if not isinstance(raw, dict):
            raise ValueError("SKU 必须是对象")
        retired = {"spec1", "spec2", "price", "sale_price", "custom_stock", "selected"}.intersection(raw)
        if retired:
            raise ValueError("SKU 包含已退役字段：" + "、".join(sorted(retired)))
        sku_id = text(raw.get("id")) or uuid.uuid4().hex
        if sku_id in seen:
            raise ValueError("商品 SKU ID 重复：" + sku_id)
        seen.add(sku_id)
        options = {text(k): text(v) for k, v in record(raw.get("options")).items() if text(k)}
        body = record(raw.get("product_dimensions"))
        product_dimensions = {key: text(body.get(key)) for key in BODY_FIELDS
                              if key not in BODY_DETAIL_FIELDS or text(body.get(key))}
        product_dimension_basis = text(raw.get("product_dimension_basis"))
        dimension_sources = _dimension_sources(raw, product_dimensions)
        capacity = raw.get("rigid_capacity_ml")
        if capacity not in (None, ""):
            value = positive_measurement(capacity)
            if value is None or not 0 < float(value) < math.inf:
                raise ValueError("本款发货时的刚性容量必须是有限正数（mL）。")
            capacity = float(value)
        dimensions = {key: text(record(raw.get("package_dimensions")).get(key)) for key in PACKAGE_FIELDS}
        # 人工更改尺寸或毛重后，仅移除对应字段旧的估算标记；旧数据缺省 origin 视为 ai。
        estimates: dict[str, dict[str, Any]] = {}
        for key, estimate in record(raw.get("package_estimates")).items():
            if (
                key in PACKAGE_FIELDS
                and isinstance(estimate, dict)
                and (value := positive_measurement(dimensions[key])) is not None
                and positive_measurement(estimate.get("suggested")) == value
            ):
                normalized_est = deepcopy(estimate)
                normalized_est["origin"] = normalize_estimate_origin(estimate.get("origin"))
                estimates[key] = normalized_est
        bundle_components = normalize_bundle_components(raw.get("bundle_components"))
        result.append({
            "id": sku_id,
            "master_sku": text(raw.get("master_sku")) or default_master_sku(sku_id),
            "source_sku_id": text(raw.get("source_sku_id")),
            "source_offer_id": text(raw.get("source_offer_id")),
            "source_spec_id": text(raw.get("source_spec_id")),
            "name": text(raw.get("name")),
            "options": options,
            "cost_cny": text(raw.get("cost_cny")),
            "supplier_stock": text(raw.get("supplier_stock")),
            "image_asset_id": text(raw.get("image_asset_id")),
            "barcode": text(raw.get("barcode")),
            "product_dimensions": product_dimensions,
            "product_dimension_basis": product_dimension_basis,
            **({"product_dimension_sources": dimension_sources} if dimension_sources else {}),
            "packaging_profile": normalize_packaging_profile(raw.get("packaging_profile")),
            "package_mode": package_mode(raw),
            **({"rigid_capacity_ml": capacity} if capacity else {}),
            "package_dimensions": dimensions,
            **({"package_estimates": estimates} if estimates else {}),
            "battery": raw.get("battery") is True,
            "liquid": raw.get("liquid") is True,
            "active": raw.get("active") is not False,
            "source_snapshot": deepcopy(record(raw.get("source_snapshot"))),
            **({"bundle_components": bundle_components} if bundle_components else {}),
            **({"weight_override": True} if bundle_components and raw.get("weight_override") is True else {}),
        })
    return validate_and_recompute_bundle_skus(result)


def _source_product_level_dimensions(source: dict[str, Any]) -> tuple[dict[str, str], str, dict[str, str], str]:
    """提取来源产品级本体尺寸/净重与供应商申报包装尺寸/毛重，以及说明文本。"""
    matches = record(source.get("attribute_matches"))
    prod_match = record(matches.get("product_dimensions"))
    if not prod_match:
        dim_match = record(matches.get("dimensions"))
        if dim_match.get("scope") == "product":
            prod_match = dim_match
    pkg_match = record(matches.get("package_dimensions"))

    raw_prod_dims = record(source.get("dimensions"))
    prod_norm = record(prod_match.get("normalized"))
    product_edges = {
        edge: text(raw_prod_dims.get(edge) or prod_norm.get(edge))
        for edge in EDGE_FIELDS
    }
    if needs_body_confirmation(prod_match):
        product_edges = {edge: "" for edge in EDGE_FIELDS}
    product_weight = text(source.get("product_weight_kg"))
    package_weight = text(source.get("package_weight_kg"))
    if not product_weight and not package_weight:
        # 旧格式或未标注净/毛重的重量归类为产品净重，避免直接冒充发货毛重。
        product_weight = text(source.get("weight_kg"))
    product_dims = {**product_edges, "weight_kg": product_weight}

    prod_basis_parts: list[str] = []
    if any(product_edges.values()):
        if prod_match.get("source_key"):
            prod_basis_parts.append(f"来源属性「{text(prod_match.get('source_key'))}」{text(prod_match.get('raw_value'))}")
        else:
            prod_basis_parts.append("来源采集产品尺寸")
    prod_weight_match = record(matches.get("product_weight"))
    if product_weight:
        if prod_weight_match.get("source_key"):
            prod_basis_parts.append(f"来源属性「{text(prod_weight_match.get('source_key'))}」{text(prod_weight_match.get('raw_value'))}")
        elif not prod_basis_parts:
            prod_basis_parts.append("来源采集产品净重")
    product_basis = "；".join(prod_basis_parts)

    raw_pkg_dims = record(source.get("package_dimensions"))
    pkg_norm = record(pkg_match.get("normalized"))
    package_decl = {
        **{edge: text(raw_pkg_dims.get(edge) or pkg_norm.get(edge)) for edge in EDGE_FIELDS},
        "weight_kg": package_weight or text(raw_pkg_dims.get("weight_kg")),
    }
    pkg_label = (
        f"来源属性「{text(pkg_match.get('source_key'))}」"
        if pkg_match.get("source_key")
        else "来源包装属性"
    )
    return product_dims, product_basis, package_decl, pkg_label


def collected_skus(
    source: dict[str, Any], *, previous: dict[str, dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """来源格式只在采集边界转换；无变体的商品也有一个真实销售规格。"""
    # 空白或失败的采集结果尚不能证明商品没有变体，不生成空的 single 记录。
    if not source.get("skus") and not text(source.get("title")):
        return []
    rows = source.get("skus") or [{
        "id": "single", "name": source.get("title"), "price": source.get("price"),
    }]
    allocate_product_level = can_allocate_product_dimensions_to_skus(rows)
    source_prod_dims, source_prod_basis, source_pkg_decl, source_pkg_label = _source_product_level_dimensions(source)
    if allocate_product_level:
        labeled, basis = specification_dimensions({"options": record(source.get("attributes"))})
        if labeled and not any(source_prod_dims.get(k) and positive_measurement(source_prod_dims[k]) != Decimal(v)
                               for k, v in labeled.items()):
            if any(not source_prod_dims.get(k) for k in labeled):
                source_prod_basis = "；".join(filter(None, [source_prod_basis, basis]))
            source_prod_dims.update(labeled)

    result = []
    pool = normalize_image_pool(source.get("image_pool") or source.get("images") or [])
    source["image_pool"] = pool
    for raw in rows:
        supplier_id = text(raw.get("id"))
        if not supplier_id:
            raise ValueError("来源 SKU 缺少稳定编号，无法建立规格关联")
        options = deepcopy(record(raw.get("options")))

        raw_prod = record(raw.get("product_dimensions"))
        labeled, basis = specification_dimensions(raw)
        if any(text(raw_prod.get(k)) and positive_measurement(raw_prod[k]) != Decimal(v) for k, v in labeled.items()):
            labeled, basis = {}, ""
        # 本款规格优先。与共用尺寸冲突时不拼接另一款的剩余边长。
        individual = {**labeled, **{k: text(raw_prod[k]) for k in BODY_FIELDS if text(raw_prod.get(k))}}
        shared = source_prod_dims if allocate_product_level else {}
        if any(k != "weight_kg" and shared.get(k) and positive_measurement(shared[k]) != positive_measurement(v)
               for k, v in individual.items()):
            shared = {"weight_kg": shared["weight_kg"]}
        sku_prod_dims = {k: individual.get(k) or shared.get(k, "") for k in BODY_FIELDS
                         if k not in BODY_DETAIL_FIELDS or individual.get(k) or shared.get(k)}
        sku_prod_basis = "；".join(filter(None, [
            text(raw.get("product_dimension_basis")), basis,
            source_prod_basis if any(v and k not in individual for k, v in shared.items()) else "",
        ]))

        raw_pkg = record(raw.get("package_dimensions"))
        raw_pkg_origin = text(raw.get("package_dimensions_origin")).lower()
        sku_pkg_dims = {k: "" for k in PACKAGE_FIELDS}
        sku_pkg_estimates: dict[str, dict[str, Any]] = {}

        # 按稳定身份复用本款已确认的装箱方式，避免重采集先按展开尺寸丢弃真实申报。
        identity = text(source.get("source_url")).split("?")[0].rstrip("/") + "#" + supplier_id
        sku_id = uuid.uuid5(uuid.NAMESPACE_URL, identity).hex
        old = (previous or {}).get(sku_id)
        mode = package_mode(raw)
        previous_mode = record(old.get("source_snapshot")).get("package_mode", "derived") if old else None
        use_saved_mode = old and old["package_mode"] != previous_mode
        compare_body = (old["package_mode"] if use_saved_mode else mode) == "derived"
        if raw_pkg_origin == "supplier":
            source_label = text(raw.get("package_dimensions_source")) or "1688 件重尺"
            accepted_dims, accepted_est, _ = supplier_declared_package_estimates(
                raw_pkg,
                sku_prod_dims,
                source_label=source_label,
                compare_body=compare_body,
            )
            sku_pkg_dims.update(accepted_dims)
            sku_pkg_estimates.update(accepted_est)
        elif any(text(raw_pkg.get(k)) for k in PACKAGE_FIELDS):
            sku_pkg_dims = {k: text(raw_pkg.get(k)) for k in PACKAGE_FIELDS}

        if allocate_product_level and any(source_pkg_decl.values()):
            decl_dims, decl_est, _ = supplier_declared_package_estimates(
                source_pkg_decl,
                sku_prod_dims,
                source_label=source_pkg_label,
                compare_body=compare_body,
            )
            for k in PACKAGE_FIELDS:
                if not sku_pkg_dims[k] and decl_dims[k]:
                    sku_pkg_dims[k] = decl_dims[k]
                    if k in decl_est:
                        sku_pkg_estimates[k] = decl_est[k]

        facts = {
            "battery": raw.get("battery") is True,
            "liquid": raw.get("liquid") is True,
            "source_offer_id": text(raw.get("offer_id")),
            "source_spec_id": text(raw.get("spec_id")),
            "name": text(raw.get("name")), "options": options,
            "cost_cny": text(raw.get("price")) if text(source.get("currency")).upper() == "CNY" else "",
            "supplier_stock": text(raw.get("stock")),
            "image_asset_id": ensure_source_image_asset(pool, raw.get("image")),
            "barcode": text(raw.get("barcode")),
            "product_dimensions": sku_prod_dims,
            "product_dimension_basis": sku_prod_basis,
            "packaging_profile": normalize_packaging_profile(raw.get("packaging_profile")),
            "package_mode": mode,
            "package_dimensions": sku_pkg_dims,
        }
        snapshot_facts = {
            **deepcopy(facts),
            **({"package_estimates": deepcopy(sku_pkg_estimates)} if sku_pkg_estimates else {}),
        }
        # 原始申报即便未通过合理性检查，也保留供后续逐字段比对。
        if raw_pkg_origin == "supplier":
            snapshot_facts["supplier_package_dimensions"] = {k: text(raw_pkg.get(k)) for k in PACKAGE_FIELDS}
        result.append({
            "id": sku_id,
            "source_sku_id": supplier_id,
            **facts,
            **({"package_estimates": sku_pkg_estimates} if sku_pkg_estimates else {}),
            "active": True,
            "source_snapshot": snapshot_facts,
        })
    return normalize_product_skus(result)


def merge_collected_skus(existing: Any, source: dict[str, Any]) -> list[dict[str, Any]]:
    previous = {row["id"]: row for row in normalize_product_skus(existing)}
    incoming = collected_skus(source, previous=previous)
    for row in incoming:
        old = previous.pop(row["id"], None)
        if not old:
            continue
        snapshot = record(old.get("source_snapshot"))
        old_est = record(old.get("package_estimates"))
        snap_est = record(snapshot.get("package_estimates"))
        new_est = dict(record(row.get("package_estimates")))
        for field in SKU_FACT_FIELDS:
            if field == "product_dimensions":
                # 保留逐字段核实结果和人工修订。其它维度仍可从本次采集补齐。
                previous_body = record(snapshot.get(field))
                for key in BODY_FIELDS:
                    old_value = text(old[field].get(key))
                    if (old_value != text(previous_body.get(key))
                            or key in record(old.get("product_dimension_sources"))):
                        if old_value or key not in BODY_DETAIL_FIELDS:
                            row[field][key] = old_value
                        else:
                            row[field].pop(key, None)
                continue
            if field == "package_dimensions":
                old_pkg = record(old.get("package_dimensions"))
                snap_pkg = record(snapshot.get("package_dimensions"))
                new_pkg = dict(record(row.get("package_dimensions")))
                merged_pkg = dict(new_pkg)
                merged_est = dict(new_est)
                for pfield in PACKAGE_FIELDS:
                    old_val = text(old_pkg.get(pfield))
                    snap_val = text(snap_pkg.get(pfield))
                    new_val = text(new_pkg.get(pfield))
                    old_field_est = old_est.get(pfield)
                    old_is_derived = isinstance(old_field_est, dict) and old_field_est.get("origin") == "derived"
                    user_edited_value = pfield in snap_pkg and old_val != snap_val and not old_is_derived
                    user_confirmed_measured = (
                        pfield in snap_est
                        and pfield not in old_est
                        and old_val != ""
                        and old_val == new_val
                    )
                    if user_edited_value:
                        merged_pkg[pfield] = old_val
                        if isinstance(old_field_est, dict):
                            merged_est[pfield] = deepcopy(old_field_est)
                        else:
                            merged_est.pop(pfield, None)
                    elif user_confirmed_measured:
                        merged_pkg[pfield] = old_val
                        merged_est.pop(pfield, None)
                    elif isinstance(old_field_est, dict) and old_field_est.get("origin") == "ai" and old_val:
                        merged_pkg[pfield] = old_val
                        merged_est[pfield] = deepcopy(old_field_est)
                    elif not new_val and old_val and not old_is_derived:
                        merged_pkg[pfield] = old_val
                        if isinstance(old_field_est, dict):
                            merged_est[pfield] = deepcopy(old_field_est)
                row["package_dimensions"] = merged_pkg
                if merged_est:
                    row["package_estimates"] = merged_est
                else:
                    row.pop("package_estimates", None)
                continue
            # 用户编辑过的事实保留；新来源事实仍完整写入 source_snapshot 供核对。
            if (field in snapshot and old.get(field) != snapshot.get(field)) or (field in {"battery", "liquid"} and field not in snapshot):
                row[field] = deepcopy(old[field])
        # 老快照没有独立的计算方式。重采集时保留用户设置及旧形态迁移出的方式。
        if "package_mode" not in snapshot and old["package_mode"] != "derived":
            row["package_mode"] = old["package_mode"]
        if "rigid_capacity_ml" in old:
            row["rigid_capacity_ml"] = old["rigid_capacity_ml"]
        if old.get("master_sku"):
            row["master_sku"] = text(old.get("master_sku")) or row["master_sku"]
        if sources := _dimension_sources(old, row["product_dimensions"]):
            row["product_dimension_sources"] = sources
        row["active"] = old["active"]
    # 来源消失的 SKU 保留身份并停用，已发布关联仍可追溯；组合 SKU 随子件同步重算派生事实。
    incoming.extend({**row, "active": False if row["source_sku_id"] else row["active"]} for row in previous.values())
    return validate_and_recompute_bundle_skus(incoming)


def new_draft_sku_rows(product_skus: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """新草稿加入启用规格；普通规格默认勾选，组合 SKU 默认不勾选（避免跨草稿误带入）。"""
    return [
        {"sku_id": row["id"], "selected": not is_bundle_sku(row)}
        for row in product_skus
        if row.get("active") is not False
    ]


def normalize_draft_skus(
    value: Any,
    product_skus: Any,
    draft_id: str,
    *,
    copy_inputs: bool = True,
) -> list[dict[str, Any]]:
    facts = {text(row.get("id")): row for row in product_skus if isinstance(row, dict)} if isinstance(product_skus, list) else {}
    result = []
    seen = set()
    copy_fn = deepcopy if copy_inputs else (lambda item: item)
    for raw in value if isinstance(value, list) else []:
        sku_id = text(raw.get("sku_id"))
        if not sku_id or sku_id in seen:
            raise ValueError("草稿 SKU 引用为空或重复")
        if facts and sku_id not in facts:
            raise ValueError("草稿引用的 SKU 不属于当前商品：" + sku_id)
        seen.add(sku_id)
        fact = facts.get(sku_id, {})
        default_sku = text(fact.get("master_sku")) or (default_master_sku(sku_id) if fact else "SKU-" + sku_fingerprint([draft_id, sku_id])[:20].upper())
        result.append({
            "sku_id": sku_id, "selected": raw.get("selected") is True,
            "sku": text(raw.get("sku")) or default_sku,
            "title": text(raw.get("title")),
            "stock": text(raw.get("stock")) or text(fact.get("supplier_stock")),
            "overrides": {key: copy_fn(item_val) for key, item_val in record(raw.get("overrides")).items() if key in {"image_asset_id", "video_asset_ids"}},
            "attributes_by_target": copy_fn(record(raw.get("attributes_by_target"))),
            "source_option_translations": copy_fn(record(raw.get("source_option_translations"))),
            "custom_attributes_by_target": copy_fn(record(raw.get("custom_attributes_by_target"))),
            "pricing": copy_fn(record(raw.get("pricing"))),
            "pricing_overrides": copy_fn(record(raw.get("pricing_overrides"))),
            "publications": copy_fn(record(raw.get("publications"))),
        })
    return result


def effective_sku(product_sku: dict[str, Any], draft_sku: dict[str, Any]) -> dict[str, Any]:
    result = deepcopy(product_sku)
    # 草稿只选择销售图片；采购、包装、条码和运输属性均从商品读取。
    overrides = record(draft_sku.get("overrides"))
    if any(key.startswith("source_") for key in overrides):
        raise ValueError("不支持覆盖来源身份，请重新采集商品。")
    if "image_asset_id" in overrides:
        result["image_asset_id"] = overrides["image_asset_id"]
    return result


def selected_skus(product: dict[str, Any], draft: dict[str, Any]) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    facts = {row["id"]: row for row in product.get("sku_items", [])}
    result = []
    for row in draft.get("sku_items", []):
        if not row.get("selected"):
            continue
        fact = facts.get(row["sku_id"])
        if not fact or not fact.get("active", True):
            raise ValueError("已选择的 SKU 已停用或不存在：" + row["sku_id"])
        result.append((effective_sku(fact, row), row))
    return result


def single_sku_publish_draft(product: dict[str, Any], draft: dict[str, Any]) -> dict[str, Any]:
    """平台单规格适配器的临时视图；销售字段只从 SKU 派生，禁止持久化此视图。"""
    selected = selected_skus(product, draft)
    if len(selected) > 1:
        raise ValueError("平台单规格适配器只能处理一个所选 SKU")
    fact, row = selected[0] if selected else ({}, {})
    key = f"{draft.get('platform', '')}:{draft.get('site', '')}".lower()
    platform = str(draft.get("platform") or "").strip().lower()
    pricing = deepcopy(record(row.get("pricing")))
    quote = record(record(pricing.get("targets")).get(key))
    state = record(record(row.get("publications")).get(key))
    result = record(state.get("result"))
    applied = record(quote.get("applied_price"))
    from .video_model import video_ids
    projected = deepcopy(draft)
    projected["video_asset_ids"] = list(video_ids(draft, row))
    sku_title = text(row.get("title")) if platform in {"yandex", "ozon"} else ""
    if sku_title:
        grouping = record(projected.get("grouping"))
        group_name = listing_group_name(projected)
        if grouping.get("mode", "combined") == "combined" and group_name:
            projected["grouping"] = {**grouping, "name": group_name}
        projected["title"] = sku_title
    return {
        **projected,
        "brand": text(product.get("brand") or record(product.get("source")).get("brand")),
        "model": text(product.get("model") or record(product.get("source")).get("model")),
        "sku": text(row.get("sku")),
        "stock": text(row.get("stock")),
        "upc": text(fact.get("barcode")),
        "package_dimensions": deepcopy(record(fact.get("package_dimensions"))),
        "pricing": pricing,
        "selected_pricing": deepcopy(quote),
        "price": text(applied.get("amount")),
        "publication": deepcopy(record(result.get("publication"))),
        "last_publish_task": deepcopy(state),
    }


def editable_selected_skus(product: dict[str, Any], draft: dict[str, Any]) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    """批量编辑只处理已选且启用的事实，发布仍使用 selected_skus 的严格校验。"""
    facts = {row["id"]: row for row in product.get("sku_items", [])}
    rows = [row for row in draft.get("sku_items", [])
            if row.get("selected") and row["sku_id"] in facts and facts[row["sku_id"]].get("active", True)]
    return [(effective_sku(facts[row["sku_id"]], row), row) for row in rows]

def retain_sku_publications(previous: dict[str, Any], incoming: dict[str, Any]) -> dict[str, Any]:
    """普通内容保存不允许覆盖远端事实或重绑已使用的卖家编码。"""
    result = deepcopy(incoming)
    old = {row["sku_id"]: row for row in previous.get("sku_items", [])}
    rows = {row["sku_id"]: row for row in result.get("sku_items", [])}
    for sku_id, row in old.items():
        if row.get("publications") and (sku_id not in rows or rows[sku_id].get("sku") != row.get("sku")):
            raise ValueError("已发布或待确认的 SKU 不能删除或修改卖家编码，请取消勾选或创建新草稿")
    for sku_id, row in rows.items():
        row["publications"] = deepcopy(record(old.get(sku_id, {}).get("publications")))
    return result


_BASE_PRICING_CURRENCIES = frozenset({"USD", "CNY", "MXN", "RUB"})


def compact_persisted_exchange_rates(
    exchange_rates: Any,
    targets: Any = None,
) -> dict[str, Any]:
    """裁剪落库汇率快照：去除完整原始响应与未涉币种，保留核价来源、时间、覆盖与相关币种汇率。"""
    if not isinstance(exchange_rates, dict):
        return {}
    currencies: set[str] = set(_BASE_PRICING_CURRENCIES)
    if isinstance(targets, dict):
        for quote in targets.values():
            if not isinstance(quote, dict):
                continue
            for field in ("listing_currency", "currency", "settlement_currency", "target_currency"):
                code = text(quote.get(field)).upper()
                if code:
                    currencies.add(code)
            for sub in ("applied_price", "suggested_price", "minimum_price", "shipping_cost"):
                money = quote.get(sub)
                if isinstance(money, dict):
                    code = text(money.get("currency")).upper()
                    if code:
                        currencies.add(code)
            converted = quote.get("converted_prices")
            if isinstance(converted, dict):
                for cur in converted:
                    code = text(cur).upper()
                    if code:
                        currencies.add(code)
            for dest in quote.get("sites_to_sell") or ():
                if isinstance(dest, dict):
                    for field in ("currency", "currency_id", "listing_currency", "local_currency"):
                        code = text(dest.get(field)).upper()
                        if code:
                            currencies.add(code)
    compacted: dict[str, Any] = {}
    for key, val in exchange_rates.items():
        if key == "raw":
            continue
        if key == "rates" and isinstance(val, dict):
            next_rates: dict[str, Any] = {}
            for rkey, rval in val.items():
                if rkey == "currency_usd_rates" and isinstance(rval, dict):
                    next_rates[rkey] = {
                        cur: rate
                        for cur, rate in rval.items()
                        if text(cur).upper() in currencies
                    }
                else:
                    next_rates[rkey] = deepcopy(rval)
            compacted[key] = next_rates
        else:
            compacted[key] = deepcopy(val)
    return compacted


__all__ = ["compact_persisted_exchange_rates", "default_master_sku", "single_sku_publish_draft", "retain_sku_publications", "PACKAGE_FIELDS", "positive_measurement", "package_measurement_warnings", "SKU_FACT_FIELDS", "collected_skus", "effective_sku", "editable_selected_skus", "merge_collected_skus", "new_draft_sku_rows", "normalize_draft_skus", "normalize_product_skus", "selected_skus", "sku_fingerprint"]
