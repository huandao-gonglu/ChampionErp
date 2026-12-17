"""按 SKU 和字段校验本体依据与包装，不修改读入的业务数据。"""
from collections import defaultdict
from decimal import Decimal
from typing import Any

from erp_web.schemas.product import ProductDimensionSource
from erp_web.schemas.sku_ocr import OCR_VERSION, SkuOcrRow
from erp_web.schemas.product_facts import ProductSkuFactsChange
from .common import SOURCE_IMAGE_ORIGINS
from .package_facts import (
    EDGE_FIELDS, NESTABLE_KEYWORDS, PACKAGE_FIELDS, can_allocate_product_dimensions_to_skus,
    dimension_group_key, resolve_packaging_profile,
)
from .sku_model import package_measurement_warnings, positive_measurement, record

FIELD_NAMES = dict(zip(PACKAGE_FIELDS, ("长", "宽", "高", "毛重")))
ImageReadings = dict[str, dict[str, set[Decimal]]]


def product_spec_assets(product: dict[str, Any]) -> set[str]:
    """未绑定的详情原图仅适用于整件商品可共用规格的场景，不能按草稿勾选缩小判断范围。"""
    rows = product["sku_items"]
    if not rows or any(row.get("bundle_components") for row in rows) or not can_allocate_product_dimensions_to_skus(rows):
        return set()
    bound = {row.get("image_asset_id") for row in rows}
    return {
        item["id"] for item in product.get("source", {}).get("image_pool", [])
        if item.get("id") and item["id"] not in bound and item.get("usage") in {"detail", "size"}
        and item.get("origin") in SOURCE_IMAGE_ORIGINS | {"local_upload"} and not item.get("derived_from_id")
        and item.get("status") not in {"empty", "failed", "error", "pending"}
    }


def dimension_source_updates(
    rows: dict[str, dict[str, Any]], changes: list[ProductSkuFactsChange],
    readings: ImageReadings | None = None,
    ocr_rows: dict[str, SkuOcrRow] | None = None,
    *, spec_assets: set[str] | None = None,
) -> dict[str, dict[str, ProductDimensionSource]]:
    """先收集直接证据再检查推断，提交顺序不影响结果。已知冲突只限制对应字段。"""
    updates: dict[str, dict[str, ProductDimensionSource]] = {}
    direct: dict[tuple[str, str], ProductDimensionSource] = {}
    groups = defaultdict(lambda: defaultdict(set))
    if not any(change.product_dimensions for change in changes):
        return updates
    readings_by_asset = readings or {}
    ocr_by_id = ocr_rows or {}
    changing_variants = any(c.name is not None or c.options is not None for c in changes)
    for change in changes:
        if not change.product_dimensions:
            continue
        sid = change.sku_id
        row = rows[sid]
        meta = dict(row.get("product_dimension_sources") or {})
        updates[sid] = meta
        source = change.dimension_source
        own_asset = row.get("image_asset_id")
        ocr = ocr_by_id.get(sid)
        if ocr and (ocr["status"] != "ready" or ocr["asset_id"] != own_asset):
            ocr = None
        if source and source.kind == "ocr":
            if not ocr or source.asset_id != own_asset or ocr["sha256"] != source.sha256:
                raise ValueError(f"{sid} 的 OCR 依据与本款当前原图不符，请重新读取 product.sku_ocr。")
        spec_image = bool(source and source.kind == "image" and source.asset_id != own_asset)
        if source and source.kind == "image":
            if spec_image and source.asset_id not in (spec_assets or set()):
                raise ValueError(f"{sid} 的原图与 SKU 关联不符，请核对 image_asset_id。多规格商品的未绑定详情图不能通用，保留已核实值并按型号确认适用范围。")
            if spec_image and changing_variants:
                raise ValueError("变更规格后请先重读商品，再核对详情图的适用范围。")
            if source.asset_id not in readings_by_asset:
                raise ValueError(f"{sid} 尚未取得当前原图与规格的有效精读结果，请仅对该图调用 product_image_read。")
        for field, value in change.product_dimensions.model_dump(exclude_unset=True).items():
            if not source:
                if positive_measurement(row["product_dimensions"].get(field)) != Decimal(str(value)):
                    meta.pop(field, None)
                continue
            if source.kind == "group":
                continue
            candidate = ocr["candidates"].get(field) if ocr else None
            if source.kind == "ocr" and candidate != value:
                raise ValueError(f"{sid} 的 {field} 与本款 OCR 候选不符或需精读原图核实。")
            observed = readings_by_asset.get(own_asset, {}).get(field)
            if source.kind == "image":
                marked = readings_by_asset[source.asset_id].get(field)
                if not marked:
                    raise ValueError(f"{sid} 原图未返回明确的 {field} 标注，请保留该字段待核实。")
                if marked != {Decimal(str(value))}:
                    raise ValueError(f"{sid} 的 {field} 与所引用的原图标注冲突，请核实后再写入。")
            if observed and observed != {Decimal(str(value))}:
                raise ValueError(f"{sid} 的 {field} 与本款已读原图标注冲突，请核实后再写入。")
            if spec_image:
                existing = positive_measurement(row["product_dimensions"].get(field))
                if existing is not None and existing != Decimal(str(value)):
                    raise ValueError(
                        f"{sid} 的 {field} 与已保存的本款值 {existing} 冲突，详情图不能直接覆盖。"
                        "请先保存其他已确认字段，再按本款资料核实。"
                    )
            # 精读可纠正 OCR。后续任务不能再用同一张图的旧候选或独立资料覆盖已核实的字段。
            previous = meta.get(field)
            if ((source.kind != "image" or spec_image) and previous and previous["kind"] == "image"
                    and previous["asset_id"] == own_asset):
                if previous["value"] != value:
                    raise ValueError(f"{sid} 的 {field} 与本款已保存的原图标注冲突，请精读原图核实。")
                continue
            if (source.kind == "reference" or spec_image) and candidate is not None and candidate != value:
                raise ValueError(
                    f"{sid} 的 {field} 独立资料值 {value} 与本款 OCR 候选 {candidate} 冲突，"
                    "请精读本款原图，用 image 提交核实值，无法确认时保留该字段待核实。"
                )
            meta[field] = {
                **({"sha256": source.sha256, "ocr_version": OCR_VERSION} if source.kind == "ocr" else {}),
                # 详情图按独立规格资料保存真实图号，不能充当本款绑定原图或同组推断的代表。
                "kind": "reference" if spec_image else source.kind,
                "source_sku_id": sid, "asset_id": source.asset_id or "",
                "value": value, "basis": (change.product_dimension_basis or "").strip(),
            }

    if not any(c.dimension_source and c.dimension_source.kind == "group" for c in changes):
        return updates
    keys = {sid: dimension_group_key(row) for sid, row in rows.items()}
    for change in changes:
        if change.name is not None or change.options is not None:
            row = rows[change.sku_id]
            new_key = dimension_group_key({**row, **change.model_dump(include={"name", "options"}, exclude_unset=True)})
            if new_key != keys[change.sku_id]:
                raise ValueError("调整规格分组后请重新读取商品，再按新规格推断本体字段。")
    for sid, row in rows.items():
        if row.get("active") is False or keys[sid] is None:
            continue
        evidence = updates.get(sid, row.get("product_dimension_sources") or {})
        own_asset = row.get("image_asset_id")
        for field in PACKAGE_FIELDS:
            known = groups[keys[sid]][field]
            known.update(readings_by_asset.get(own_asset, {}).get(field, set()))
            candidate = ocr_by_id.get(sid, {}).get("candidates", {}).get(field)
            if candidate is not None:
                known.add(Decimal(str(candidate)))
            fact = evidence.get(field)
            if fact and fact["kind"] != "group":
                known.add(Decimal(str(fact["value"])))
                if fact["kind"] == "image" and fact["asset_id"] == own_asset:
                    direct[sid, field] = fact
            elif not fact:
                existing = positive_measurement(row["product_dimensions"].get(field))
                if existing is not None:
                    known.add(existing)

    for change in changes:
        source = change.dimension_source
        if not source or source.kind != "group":
            continue
        sid, ref = change.sku_id, source.source_sku_id
        if not keys[sid] or sid == ref or keys[sid] != keys.get(ref) or rows[sid].get("active") is False:
            raise ValueError(f"{sid} 与 {ref} 不能按同一规格推断，请核对器型、尺寸、件数及花色。")
        for field, value in change.product_dimensions.model_dump(exclude_unset=True).items():
            fact = direct.get((ref, field))
            if not fact or fact["value"] != value:
                raise ValueError(f"{sid} 的 {field} 必须与代表 SKU {ref} 直接识别的数值一致，不能转引推断值。")
            known = groups[keys[sid]][field]
            if len(known) > 1:
                values = "、".join(map(str, sorted(known)))
                raise ValueError(f"{sid} 同组 {field} 已知值冲突（{values}），请单独核实该字段。")
            old = updates[sid].get(field)
            if old and old["kind"] != "group":
                raise ValueError(f"{sid} 的 {field} 已有独立依据，请保留原值，不要改为同组推断。")
            if field in ocr_by_id.get(sid, {}).get("candidates", {}):
                raise ValueError(f"{sid} 的 {field} 已有本款 OCR 标注，请先核实本款原图。")
            if readings_by_asset.get(rows[sid].get("image_asset_id"), {}).get(field):
                raise ValueError(f"{sid} 的 {field} 已有本款原图标注，请使用 image 写入。")
            updates[sid][field] = {
                **fact, "kind": "group", "basis": (change.product_dimension_basis or "").strip(),
            }
    return updates


def gross_weight_error(row: dict[str, Any], gross: Any, *, estimated: bool = False) -> str:
    net = positive_measurement(record(row.get("product_dimensions")).get("weight_kg"))
    weight = positive_measurement(gross)
    if net is not None and weight is not None and weight < net:
        return f"包装毛重 {weight} kg 小于商品净重 {net} kg，请核实净毛重和单位。"
    if estimated and net is not None and weight == net:
        return f"估算毛重下限等于商品净重 {net} kg，请计入包材重量。"
    return ""


def package_warnings(product: dict[str, Any], row: dict[str, Any], *, flat_pack_asset: str = "") -> list[str]:
    """对当前值或提议副本进行同一套复核。旧数据只提示，不在读取时更改。"""
    pkg = record(row.get("package_dimensions"))
    body = record(row.get("product_dimensions"))
    estimates = record(row.get("package_estimates"))
    warnings = package_measurement_warnings(pkg)
    lows = {k: record(estimates.get(k)).get("low", pkg.get(k)) for k in PACKAGE_FIELDS}
    estimated = record(estimates.get("weight_kg")).get("origin") in ("ai", "derived")
    if error := gross_weight_error(row, lows["weight_kg"], estimated=estimated):
        warnings.append(error)

    # 允许旋转。对不完整的数据，只在已知各边无论如何配对都放不下时提示。
    inner = sorted(positive_measurement(body.get(k)) or Decimal(0) for k in EDGE_FIELDS)
    outer = sorted((positive_measurement(lows.get(k)) or Decimal("Infinity"), k) for k in EDGE_FIELDS)
    smaller = [(k, v, size) for (v, k), size in zip(outer, inner) if v < size]
    profile, _ = resolve_packaging_profile(product, row)
    if profile == "flat_pack":
        if any(not positive_measurement(pkg.get(edge)) for edge in EDGE_FIELDS):
            warnings.append("拆装或折叠发货不按组装尺寸推算外箱。请依据装箱图、部件叠放厚度及防护余量估算缺失边长。")
    elif (flat_pack_asset and row.get("packaging_profile") == "auto"
          and any(record(estimates.get(k)).get("origin") == "derived" for k in EDGE_FIELDS)):
        # 识图线索只用于复核，不隐式覆盖包装形态或阻断本体保存。
        warnings.append(
            f"原图 {flat_pack_asset} 识别到拆装或折叠入盒。请在核价前复核，若适用请改为 flat_pack，"
            "按装箱状态另估外箱，不沿用组装尺寸派生的边长。"
        )
    if profile != "flat_pack" and smaller:
        hints = " ".join([str(row.get("name") or ""), str(row.get("product_dimension_basis") or ""),
                          *(str(record(estimates.get(k)).get("basis") or "") for k in EDGE_FIELDS)])
        flexible = profile == "soft_bag" or any(
            token in hints.lower() for token in (*NESTABLE_KEYWORDS, "折叠", "拆装", "拆卸", "压缩", "卷起")
        )
        note = "请核对拆装、折叠、套叠或压缩后的实际外尺寸" if flexible else "请核对装箱方式或尺寸"
        for field, value, size in smaller:
            label = "下限" if value != positive_measurement(pkg.get(field)) else ""
            warnings.append(f"若按本体原形整装发货，包装{FIELD_NAMES[field]}{label} {value} cm 小于本体对应边 {size} cm，{note}。")

    snapshot = record(row.get("source_snapshot"))
    for field, label in FIELD_NAMES.items():
        edge = record(estimates.get(field))
        if edge.get("origin") != "ai":
            continue
        declared = positive_measurement(record(snapshot.get("supplier_package_dimensions")).get(field))
        supplier = record(record(snapshot.get("package_estimates")).get(field))
        if declared is None and supplier.get("origin") == "supplier":
            declared = positive_measurement(record(snapshot.get("package_dimensions")).get(field))
        low, high = positive_measurement(edge.get("low")), positive_measurement(edge.get("high"))
        if declared and low and high and not low <= declared <= high:
            unit = "kg" if field == "weight_kg" else "cm"
            warnings.append(f"供应商申报{label} {declared} {unit} 超出 AI 估算区间 {low}–{high} {unit}，请复核。")
    return warnings
