"""商品 SKU、来源更新与草稿选品的纯数据契约。"""

from __future__ import annotations

from copy import deepcopy
from decimal import Decimal, InvalidOperation
import hashlib
import json
import uuid
from typing import Any

from erp_web.schemas.category_grouping import listing_group_name
from .bundle_model import normalize_bundle_components, validate_and_recompute_bundle_skus
from .sku_image_model import ensure_source_image_asset
from .image_pool_model import normalize_image_pool

PACKAGE_FIELDS = ("length_cm", "width_cm", "height_cm", "weight_kg")
SKU_FACT_FIELDS = ("name", "options", "cost_cny", "supplier_stock", "image_asset_id", "barcode", "package_dimensions", "battery", "liquid")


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
        dimensions = {key: text(record(raw.get("package_dimensions")).get(key)) for key in PACKAGE_FIELDS}
        # 人工更改某条边后，仅移除该边旧的估算标记。
        estimates = {key: deepcopy(estimate) for key, estimate in record(raw.get("package_estimates")).items()
                     if key in PACKAGE_FIELDS[:3] and isinstance(estimate, dict)
                     and (value := positive_measurement(dimensions[key])) is not None
                     and positive_measurement(estimate.get("suggested")) == value}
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


def collected_skus(source: dict[str, Any]) -> list[dict[str, Any]]:
    """来源格式只在采集边界转换；无变体的商品也有一个真实销售规格。"""
    # 空白或失败的采集结果尚不能证明商品没有变体，不生成空的 single 记录。
    if not source.get("skus") and not text(source.get("title")):
        return []
    rows = source.get("skus") or [{
        "id": "single", "name": source.get("title"), "price": source.get("price"),
        "package_dimensions": {**record(source.get("dimensions")), "weight_kg": source.get("weight_kg")},
    }]
    result = []
    pool = normalize_image_pool(source.get("image_pool") or source.get("images") or [])
    source["image_pool"] = pool
    for raw in rows:
        supplier_id = text(raw.get("id"))
        if not supplier_id:
            raise ValueError("来源 SKU 缺少稳定编号，无法建立规格关联")
        options = deepcopy(record(raw.get("options")))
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
            "package_dimensions": {k: text(record(raw.get("package_dimensions")).get(k)) for k in PACKAGE_FIELDS},
        }
        # URL 的查询参数不参与身份，刷新跟踪参数不会生成第二套 SKU。
        identity = text(source.get("source_url")).split("?")[0].rstrip("/") + "#" + supplier_id
        result.append({"id": uuid.uuid5(uuid.NAMESPACE_URL, identity).hex,
                       "source_sku_id": supplier_id, **facts, "active": True, "source_snapshot": facts})
    return normalize_product_skus(result)


def merge_collected_skus(existing: Any, source: dict[str, Any]) -> list[dict[str, Any]]:
    previous = {row["id"]: row for row in normalize_product_skus(existing)}
    incoming = collected_skus(source)
    for row in incoming:
        old = previous.pop(row["id"], None)
        if not old:
            continue
        snapshot = record(old.get("source_snapshot"))
        for field in SKU_FACT_FIELDS:
            # 用户编辑过的事实保留；新来源事实仍完整写入 source_snapshot 供核对。
            if (field in snapshot and old.get(field) != snapshot.get(field)) or (field in {"battery", "liquid"} and field not in snapshot):
                row[field] = deepcopy(old[field])
        if old.get("master_sku"):
            row["master_sku"] = text(old.get("master_sku")) or row["master_sku"]
        if old.get("package_estimates"):
            row["package_estimates"] = deepcopy(old["package_estimates"])
        row["active"] = old["active"]
    # 来源消失的 SKU 保留身份并停用，已发布关联仍可追溯；组合 SKU 随子件同步重算派生事实。
    incoming.extend({**row, "active": False if row["source_sku_id"] else row["active"]} for row in previous.values())
    return validate_and_recompute_bundle_skus(incoming)


def new_draft_sku_rows(product_skus: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """新草稿只加入启用规格并默认选中；卖家编码在取得草稿身份后生成。"""
    return [{"sku_id": row["id"], "selected": True} for row in product_skus if row.get("active") is not False]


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


__all__ = ["compact_persisted_exchange_rates", "default_master_sku", "single_sku_publish_draft", "retain_sku_publications", "PACKAGE_FIELDS", "positive_measurement", "SKU_FACT_FIELDS", "collected_skus", "effective_sku", "editable_selected_skus", "merge_collected_skus", "new_draft_sku_rows", "normalize_draft_skus", "normalize_product_skus", "selected_skus", "sku_fingerprint"]
