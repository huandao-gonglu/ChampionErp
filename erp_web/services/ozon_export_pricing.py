"""Yandex 在线商品导出到 Ozon 时的离线成本重算引擎。

全程不调用 Ozon Seller API、不写业务数据：
- 采购成本与包装/运输属性优先按已发布身份反查本地商品主档与草稿，查不到时允许单次导出覆盖；
- Ozon 国际运费与 2% 电子服务费（15–200 RUB）复用本地有效 OGL 费率表与 ``quote_ogl``；
- Ozon 销售佣金优先按模板类目/类型从本地已缓存的类目语料 + 官方公开佣金表匹配，
  本地无缓存或网络不可用时明确提示手填类目佣金率；
- 目标销售利润率支持 0%（保本）及负利润（冲单解封），同时输出完整费用拆解与预计盈亏。
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from fractions import Fraction
from typing import Any

from erp_web.app_config import default_app_config
from erp_web.international_shipping.models import Package
from erp_web.international_shipping.ogl import electronic_fee, quote_ogl
from erp_web.schemas.online_products import OnlineListing
from erp_web.schemas.ozon_template_export import (
    OzonExportPricing,
    OzonExportPricingSummary,
    OzonExportRowPricing,
)
from erp_web.services.ozon_category_template import OzonCategoryTemplate
from erp_web.services.ozon_commission_tariffs import OzonCommissionTariffs
from erp_web.services.pricing_return_loss import return_loss
from erp_web.services.pricing_solver import PricingGoal, ceil_cent, fraction, money

OZON_TAXONOMY_SCOPE = "global"
OZON_TAXONOMY_LOCALE = "ru-RU"
_TWO_PLACES = Decimal("0.01")


def _record(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _text(value: Any) -> str:
    return str(value or "").strip()


def _money_str(value: Decimal) -> str:
    return format(value.quantize(_TWO_PLACES, rounding=ROUND_HALF_UP), "f")


def _plain_decimal(value: Decimal) -> str:
    text = format(value.normalize(), "f") if value != 0 else "0"
    return text.rstrip("0").rstrip(".") if "." in text else text


def _parse_decimal(
    raw: object,
    label: str,
    *,
    allow_empty: bool = False,
    min_value: Decimal | None = None,
    min_exclusive: bool = False,
    max_value: Decimal | None = None,
    max_exclusive: bool = False,
) -> Decimal | None:
    text = str(raw if raw is not None else "").strip().replace(",", ".")
    if not text:
        if allow_empty:
            return None
        raise ValueError(f"{label}不能为空")
    try:
        value = Decimal(text)
    except InvalidOperation as exc:
        raise ValueError(f"{label}必须是有效数字") from exc
    if not value.is_finite():
        raise ValueError(f"{label}必须是有限数字")
    if min_value is not None and (value <= min_value if min_exclusive else value < min_value):
        comparator = "大于" if min_exclusive else "不小于"
        raise ValueError(f"{label}必须{comparator} {_plain_decimal(min_value)}")
    if max_value is not None and (value >= max_value if max_exclusive else value > max_value):
        comparator = "小于" if max_exclusive else "不大于"
        raise ValueError(f"{label}必须{comparator} {_plain_decimal(max_value)}")
    return value


def _try_non_negative_decimal(value: object) -> Decimal | None:
    text = str(value if value is not None else "").strip().replace(",", ".")
    if not text:
        return None
    try:
        parsed = Decimal(text)
    except InvalidOperation:
        return None
    return parsed if parsed.is_finite() and parsed >= 0 else None


def _try_positive_decimal(value: object) -> Decimal | None:
    parsed = _try_non_negative_decimal(value)
    return parsed if parsed is not None and parsed > 0 else None


def _matches_yandex_publication(account_id: str, remote_id: str, state: Any) -> bool:
    current = _record(state)
    for _ in range(5):
        account = f"{current.get('business_id') or ''}:{current.get('campaign_id') or ''}"
        if account == account_id and _text(current.get("offer_id")) == remote_id:
            return True
        current = _record(current.get("result"))
        if not current:
            break
    return False


@dataclass(frozen=True)
class LocalSkuFacts:
    cost_cny: Decimal | None = None
    ambiguous: bool = False
    battery: bool = False
    liquid: bool = False
    domestic_freight_cny: Decimal | None = None
    packaging_cost_cny: Decimal | None = None
    other_cost_cny: Decimal | None = None
    rub_cny_rate_hint: Decimal | None = None


@dataclass(frozen=True)
class PricingDefaults:
    domestic_freight_cny: Decimal = Decimal(0)
    packaging_cost_cny: Decimal = Decimal(0)
    other_cost_cny: Decimal = Decimal(0)
    payment_fee_percent: Decimal = Decimal(0)
    other_fee_percent: Decimal = Decimal(0)
    return_rate_percent: Decimal = Decimal(0)
    return_handling_cost_cny: Decimal = Decimal(0)
    return_disposition: str = "discard"


@dataclass(frozen=True)
class CommissionBand:
    rate: Fraction
    lower_cny: Fraction
    upper_cny: Fraction | None


@dataclass(frozen=True)
class ResolvedCommission:
    source: str  # "official" | "manual" | "missing"
    bands: tuple[CommissionBand, ...] = ()
    message: str = ""
    quote_rate: Callable[[Decimal], Decimal] | None = None


@dataclass(frozen=True)
class ParsedPricingConfig:
    mode: str
    target_margin_percent: Decimal
    commission_percent: Decimal | None
    domestic_freight_cny: Decimal | None
    packaging_cost_cny: Decimal | None
    other_cost_cny: Decimal | None
    payment_fee_percent: Decimal | None
    other_fee_percent: Decimal | None
    return_rate_percent: Decimal | None
    rub_cny_rate: Decimal | None


def parse_pricing_config(pricing: OzonExportPricing) -> ParsedPricingConfig:
    if pricing.mode != "recalculate":
        return ParsedPricingConfig(
            mode="yandex",
            target_margin_percent=Decimal(0),
            commission_percent=None,
            domestic_freight_cny=None,
            packaging_cost_cny=None,
            other_cost_cny=None,
            payment_fee_percent=None,
            other_fee_percent=None,
            return_rate_percent=None,
            rub_cny_rate=None,
        )
    target_margin = _parse_decimal(
        pricing.target_margin_percent,
        "目标销售利润率",
        min_value=Decimal("-99"),
        min_exclusive=True,
        max_value=Decimal("100"),
        max_exclusive=True,
    )
    assert target_margin is not None
    commission = _parse_decimal(
        pricing.commission_percent,
        "Ozon 佣金率",
        allow_empty=True,
        min_value=Decimal("0"),
        max_value=Decimal("100"),
        max_exclusive=True,
    )
    domestic_freight = _parse_decimal(
        pricing.domestic_freight_cny,
        "国内运费",
        allow_empty=True,
        min_value=Decimal("0"),
    )
    packaging_cost = _parse_decimal(
        pricing.packaging_cost_cny,
        "包材费",
        allow_empty=True,
        min_value=Decimal("0"),
    )
    other_cost = _parse_decimal(
        pricing.other_cost_cny,
        "其他固定成本",
        allow_empty=True,
        min_value=Decimal("0"),
    )
    payment_fee = _parse_decimal(
        pricing.payment_fee_percent,
        "支付手续费率",
        allow_empty=True,
        min_value=Decimal("0"),
        max_value=Decimal("100"),
        max_exclusive=True,
    )
    other_fee = _parse_decimal(
        pricing.other_fee_percent,
        "其他平台费率",
        allow_empty=True,
        min_value=Decimal("0"),
        max_value=Decimal("100"),
        max_exclusive=True,
    )
    return_rate = _parse_decimal(
        pricing.return_rate_percent,
        "预计退货率",
        allow_empty=True,
        min_value=Decimal("0"),
        max_value=Decimal("100"),
        max_exclusive=True,
    )
    rub_cny_rate = _parse_decimal(
        pricing.rub_cny_rate,
        "RUB/CNY 汇率",
        allow_empty=True,
        min_value=Decimal("0"),
        min_exclusive=True,
    )
    return ParsedPricingConfig(
        mode="recalculate",
        target_margin_percent=target_margin,
        commission_percent=commission,
        domestic_freight_cny=domestic_freight,
        packaging_cost_cny=packaging_cost,
        other_cost_cny=other_cost,
        payment_fee_percent=payment_fee,
        other_fee_percent=other_fee,
        return_rate_percent=return_rate,
        rub_cny_rate=rub_cny_rate,
    )


def _extract_pricing_defaults(app_config: dict[str, Any]) -> PricingDefaults:
    pricing_defaults = _record(app_config.get("pricing_defaults"))
    templates = _record(app_config.get("pricing_templates"))
    default_id = _text(templates.get("default_template_id"))
    selected_template: dict[str, Any] = {}
    if default_id and isinstance(templates.get("items"), list):
        for item in templates["items"]:
            if isinstance(item, dict) and _text(item.get("id")) == default_id:
                selected_template = item
                break
    params = _record(selected_template.get("parameters"))
    common = _record(params.get("common"))
    targets = _record(params.get("targets"))
    ozon_target = _record(targets.get("ozon:global"))

    def first_non_neg(*candidates: object) -> Decimal:
        for candidate in candidates:
            parsed = _try_non_negative_decimal(candidate)
            if parsed is not None:
                return parsed
        return Decimal(0)

    disposition = _text(ozon_target.get("return_disposition")).lower()
    if disposition not in {"discard", "resell"}:
        disposition = "discard"
    return PricingDefaults(
        domestic_freight_cny=first_non_neg(
            common.get("domestic_freight_cny"),
            pricing_defaults.get("default_domestic_freight"),
            pricing_defaults.get("domestic_freight"),
        ),
        packaging_cost_cny=first_non_neg(
            common.get("packaging_cost_cny"),
            pricing_defaults.get("default_packaging_cost"),
            pricing_defaults.get("packaging_cost"),
        ),
        other_cost_cny=first_non_neg(common.get("other_cost_cny")),
        payment_fee_percent=first_non_neg(
            ozon_target.get("payment_fee_percent"),
            pricing_defaults.get("ozon_payment_fee_percent"),
            pricing_defaults.get("payment_fee_percent"),
        ),
        other_fee_percent=first_non_neg(ozon_target.get("other_fee_percent")),
        return_rate_percent=first_non_neg(ozon_target.get("return_rate_percent")),
        return_handling_cost_cny=first_non_neg(ozon_target.get("return_handling_cost_cny")),
        return_disposition=disposition,
    )


def _extract_sku_cost_fields(
    product: dict[str, Any],
    draft: dict[str, Any],
    sku_row: dict[str, Any] | None,
) -> LocalSkuFacts:
    sku_id = _text(sku_row.get("sku_id")) if isinstance(sku_row, dict) else ""
    product_skus = product.get("sku_items") if isinstance(product.get("sku_items"), list) else []
    product_sku: dict[str, Any] = {}
    if sku_id:
        product_sku = next(
            (item for item in product_skus if isinstance(item, dict) and _text(item.get("id")) == sku_id),
            {},
        )
    elif len(product_skus) == 1 and isinstance(product_skus[0], dict):
        product_sku = product_skus[0]

    from erp_web.product_model.bundle_model import build_bundle_basis, is_bundle_sku

    if is_bundle_sku(product_sku):
        by_id = {
            _text(item.get("id")): item
            for item in product_skus
            if isinstance(item, dict) and _text(item.get("id"))
        }
        basis = build_bundle_basis(product, product_sku, compact=False)
        cost_cny = (
            None
            if basis.get("missing_component_ids")
            else _try_positive_decimal(basis.get("derived_cost_cny"))
        )
        comp_rows = [by_id[comp["sku_id"]] for comp in basis.get("components") or [] if comp["sku_id"] in by_id]
        battery = any(row.get("battery") is True for row in comp_rows)
        liquid = any(row.get("liquid") is True for row in comp_rows)
    else:
        source = _record(product.get("source"))
        source_cost = (
            source.get("price")
            if _text(source.get("currency")).upper() in {"", "CNY"}
            else None
        )
        cost_cny = (
            _try_positive_decimal(product_sku.get("cost_cny"))
            or _try_positive_decimal(product.get("cost"))
            or _try_positive_decimal(source_cost)
        )
        battery = product_sku.get("battery") is True
        liquid = product_sku.get("liquid") is True

    draft_common = _record(_record(draft.get("pricing")).get("common"))
    sku_override_common = _record(_record(sku_row.get("pricing_overrides") if sku_row else {}).get("common"))
    sku_pricing = _record(sku_row.get("pricing") if sku_row else {})
    sku_targets = _record(sku_pricing.get("targets"))
    yandex_quote = _record(sku_targets.get("yandex:global"))
    yandex_basis = _record(yandex_quote.get("calculation_basis"))
    sku_common = _record(sku_pricing.get("common"))

    def pick_cost(field: str) -> Decimal | None:
        for bucket in (sku_override_common, sku_common, yandex_basis, draft_common):
            parsed = _try_non_negative_decimal(bucket.get(field))
            if parsed is not None:
                return parsed
        return None

    rub_hint = _try_positive_decimal(yandex_basis.get("rub_cny_rate"))
    return LocalSkuFacts(
        cost_cny=cost_cny,
        battery=battery,
        liquid=liquid,
        domestic_freight_cny=pick_cost("domestic_freight_cny"),
        packaging_cost_cny=pick_cost("packaging_cost_cny"),
        other_cost_cny=pick_cost("other_cost_cny"),
        rub_cny_rate_hint=rub_hint,
    )


def resolve_local_sku_facts(
    db: Any,
    account_id: str,
    listings: list[OnlineListing],
) -> dict[str, LocalSkuFacts]:
    """按 Yandex 已发布身份一次性反查本地商品采购成本与运输属性。"""
    if db is None or not listings:
        return {}
    by_remote_id = {listing.remote_id: listing for listing in listings}
    remote_ids = set(by_remote_id)
    matches: dict[str, list[tuple[dict[str, Any], dict[str, Any] | None]]] = {rid: [] for rid in remote_ids}

    for record in db.iter_draft_records(scope="all"):
        platforms = record.get("platforms") if isinstance(record.get("platforms"), list) else [record.get("platform")]
        if "yandex" not in [str(p or "").lower() for p in platforms]:
            continue
        draft = _record(record.get("raw"))
        if not draft:
            continue
        matched_in_draft: set[str] = set()
        sku_items = draft.get("sku_items") if isinstance(draft.get("sku_items"), list) else []
        for sku_row in sku_items:
            if not isinstance(sku_row, dict):
                continue
            publications = _record(sku_row.get("publications"))
            for pub in publications.values():
                for rid in remote_ids:
                    if rid not in matched_in_draft and _matches_yandex_publication(account_id, rid, pub):
                        matches[rid].append((draft, sku_row))
                        matched_in_draft.add(rid)
        remaining = remote_ids - matched_in_draft
        if not remaining:
            continue
        nodes = [draft, *(draft.get("target_sites") if isinstance(draft.get("target_sites"), list) else [])]
        for node in nodes:
            if not isinstance(node, dict):
                continue
            if node.get("platform") and str(node.get("platform")).lower() != "yandex":
                continue
            for rid in list(remaining):
                if _matches_yandex_publication(account_id, rid, node) or _matches_yandex_publication(
                    account_id, rid, node.get("last_publish_task")
                ):
                    listing = by_remote_id[rid]
                    sku_match = next(
                        (
                            row for row in sku_items
                            if isinstance(row, dict)
                            and _text(row.get("sku")) in {rid, listing.seller_sku}
                        ),
                        sku_items[0] if len(sku_items) == 1 and isinstance(sku_items[0], dict) else None,
                    )
                    matches[rid].append((draft, sku_match))
                    remaining.discard(rid)

    products_cache: dict[str, dict[str, Any] | None] = {}
    resolved: dict[str, LocalSkuFacts] = {}
    for listing in listings:
        candidates = matches.get(listing.remote_id, [])
        if not candidates:
            continue
        extracted: list[LocalSkuFacts] = []
        for draft, sku_row in candidates:
            product_id = _text(draft.get("source_product_id") or draft.get("product_id"))
            if not product_id:
                continue
            if product_id not in products_cache:
                products_cache[product_id] = db.load_product_model(product_id)
            product = products_cache[product_id]
            if not isinstance(product, dict):
                continue
            extracted.append(_extract_sku_cost_fields(product, draft, sku_row))
        if not extracted:
            continue
        costs = {item.cost_cny for item in extracted if item.cost_cny is not None}
        if len(costs) > 1:
            resolved[listing.id] = LocalSkuFacts(ambiguous=True)
        else:
            chosen = next((item for item in extracted if item.cost_cny is not None), extracted[0])
            resolved[listing.id] = chosen
    return resolved


def empty_yandex_row_pricing(source_price_cny: str = "") -> OzonExportRowPricing:
    return {
        "mode": "yandex",
        "status": "yandex",
        "source_price_cny": source_price_cny,
        "cost_cny": "",
        "cost_source": "",
        "domestic_freight_cny": "",
        "packaging_cost_cny": "",
        "other_cost_cny": "",
        "shipping_cny": "",
        "ogl_group": "",
        "electronic_fee_cny": "",
        "return_loss_cny": "",
        "commission_percent": "",
        "commission_cny": "",
        "commission_source": "",
        "payment_fee_cny": "",
        "other_fee_cny": "",
        "total_cost_cny": "",
        "profit_cny": "",
        "margin_percent": "",
        "is_loss": False,
        "error": "",
    }


def yandex_pricing_summary() -> OzonExportPricingSummary:
    return {
        "mode": "yandex",
        "target_margin_percent": "0",
        "commission_mode": "auto",
        "commission_percent": "",
        "commission_status": "unused",
        "commission_message": "",
        "rub_cny_rate": "",
        "ogl_tariff_version": "",
        "default_payment_fee_percent": "0",
        "default_other_fee_percent": "0",
        "default_return_rate_percent": "0",
        "matched_local_cost": 0,
        "missing_local_cost": 0,
        "loss_count": 0,
    }


def _solve_row_with_ogl(
    *,
    ogl_snapshot: dict[str, Any],
    package: Package,
    rub_per_cny: Decimal,
    cost_cny: Decimal,
    domestic_freight_cny: Decimal,
    packaging_cost_cny: Decimal,
    other_cost_cny: Decimal,
    payment_fee_percent: Decimal,
    other_fee_percent: Decimal,
    return_rate_percent: Decimal,
    return_handling_cost_cny: Decimal,
    return_disposition: str,
    target_margin_percent: Decimal,
    commission: ResolvedCommission,
    manual_price_cny: Decimal | None,
) -> tuple[Decimal, dict[str, Any]]:
    cny_per_rub = Decimal(1) / rub_per_cny
    rate_error: list[str] = []

    def price_for_shipping(
        shipping_amount: Decimal,
        unit: str,
        minimum_cny: Decimal,
        conditions: dict[str, Any] | None = None,
    ) -> Decimal | None:
        if unit != "CNY":
            return None
        ret_values = {
            "return_rate_percent": str(return_rate_percent),
            "return_handling_cost_cny": str(return_handling_cost_cny),
            "return_disposition": return_disposition,
            "freight_cny": str(domestic_freight_cny),
            "international_freight_cny": "0",
            "prep_fee_cny": str(packaging_cost_cny),
            "cost_cny": str(cost_cny),
        }
        _, ret_reserve = return_loss(ret_values, shipping_amount, "CNY")
        fixed_cost = (
            fraction(cost_cny)
            + fraction(domestic_freight_cny)
            + fraction(packaging_cost_cny)
            + fraction(other_cost_cny)
            + fraction(shipping_amount)
            + ret_reserve
        )
        retained = (
            Fraction(1)
            - fraction(payment_fee_percent) / 100
            - fraction(other_fee_percent) / 100
            - fraction(target_margin_percent) / 100
        )
        floor = fraction(minimum_cny)
        if conditions and conditions.get("minimum_price_exclusive"):
            floor = Fraction(floor * 100 // 1 + 1, 100)
        upper = fraction(conditions["maximum_price_cny"]) if conditions and conditions.get("maximum_price_cny") else None
        if conditions and conditions.get("electronic_service"):
            service = conditions["electronic_service"]
            retained -= fraction(service["rate"])
            fixed_cost += fraction(service["fixed_cny"])

        if manual_price_cny is not None:
            manual_frac = fraction(manual_price_cny)
            if manual_frac < floor or (upper is not None and manual_frac > upper):
                return None
            return manual_price_cny

        goal = PricingGoal(retained, fixed_cost, floor)
        candidates: list[Fraction] = []
        denominator_blocked = True
        for band in commission.bands:
            if retained - band.rate <= 0:
                continue
            denominator_blocked = False
            try:
                candidate = max(fraction(goal.proportional_price(band.rate)), ceil_cent(band.lower_cny))
            except ValueError:
                continue
            if (band.upper_cny is None or candidate < band.upper_cny) and (upper is None or candidate <= upper):
                if commission.quote_rate is not None:
                    actual_rate = fraction(commission.quote_rate(money(candidate)))
                    if actual_rate != band.rate:
                        continue
                candidates.append(candidate)
        if denominator_blocked and not rate_error:
            rate_error.append("平台费用合计（含佣金、手续费、电子服务费）+ 目标利润率必须小于 100%")
        if not candidates:
            return None
        return money(min(candidates))

    quote = quote_ogl(ogl_snapshot, package, price_for_shipping, cny_per_rub=cny_per_rub)
    if not quote.candidates:
        if rate_error:
            raise ValueError(rate_error[0])
        reasons = "；".join(f"{reason}（{count}）" for reason, count in quote.rejected.items())
        raise ValueError("没有可用的 Ozon OGL 运费方案" + (f"：{reasons}" if reasons else ""))

    selected = sorted(
        quote.candidates,
        key=lambda item: (Decimal(item.evidence["shipment_value_cny"]), Decimal(item.amount), item.route_id),
    )[0]
    final_price = Decimal(selected.evidence["shipment_value_cny"])
    shipping_cny = Decimal(selected.amount)
    elec_cny = electronic_fee(final_price, rub_per_cny)
    ret_values = {
        "return_rate_percent": str(return_rate_percent),
        "return_handling_cost_cny": str(return_handling_cost_cny),
        "return_disposition": return_disposition,
        "freight_cny": str(domestic_freight_cny),
        "international_freight_cny": "0",
        "prep_fee_cny": str(packaging_cost_cny),
        "cost_cny": str(cost_cny),
    }
    _, ret_reserve_frac = return_loss(ret_values, shipping_cny, "CNY")
    ret_loss_cny = Decimal(ret_reserve_frac.numerator) / Decimal(ret_reserve_frac.denominator)

    if commission.quote_rate is not None:
        comm_rate = commission.quote_rate(final_price)
    else:
        comm_rate = Decimal(commission.bands[0].rate.numerator) / Decimal(commission.bands[0].rate.denominator)

    commission_cny = final_price * comm_rate
    payment_fee_cny = final_price * (payment_fee_percent / Decimal(100))
    other_fee_cny = final_price * (other_fee_percent / Decimal(100))
    total_cost_cny = (
        cost_cny
        + domestic_freight_cny
        + packaging_cost_cny
        + other_cost_cny
        + shipping_cny
        + elec_cny
        + ret_loss_cny
    )
    profit_cny = final_price - commission_cny - payment_fee_cny - other_fee_cny - total_cost_cny
    margin_pct = (profit_cny / final_price * Decimal(100)) if final_price > 0 else Decimal(0)
    return final_price, {
        "shipping_cny": shipping_cny,
        "ogl_group": str(selected.evidence.get("group") or ""),
        "electronic_fee_cny": elec_cny,
        "return_loss_cny": ret_loss_cny,
        "commission_percent": comm_rate * Decimal(100),
        "commission_cny": commission_cny,
        "payment_fee_cny": payment_fee_cny,
        "other_fee_cny": other_fee_cny,
        "total_cost_cny": total_cost_cny,
        "profit_cny": profit_cny,
        "margin_percent": margin_pct,
    }


class OzonExportPricingEngine:
    """为 Ozon 模板导出提供离线重算能力；依赖显式注入，不反向依赖 runtime_units。"""

    def __init__(
        self,
        *,
        db: Any = None,
        app_config_loader: Callable[[], dict[str, Any]] | None = None,
        ogl_snapshot_loader: Callable[[], dict[str, Any]] | None = None,
        rub_cny_rate_loader: Callable[[dict[str, Any]], Decimal | None] | None = None,
        ozon_category_lookup: Callable[[str, str], dict[str, Any] | None] | None = None,
        commission_tariffs_factory: Callable[[], OzonCommissionTariffs] = OzonCommissionTariffs,
    ) -> None:
        self.db = db
        self.app_config_loader = app_config_loader or default_app_config
        self.ogl_snapshot_loader = ogl_snapshot_loader
        self.rub_cny_rate_loader = rub_cny_rate_loader
        self.ozon_category_lookup = ozon_category_lookup
        self.commission_tariffs_factory = commission_tariffs_factory

    @classmethod
    def from_context(cls, context: Any) -> "OzonExportPricingEngine":
        def load_app_config() -> dict[str, Any]:
            return context.config.load_app_config()

        def load_ogl_snapshot() -> dict[str, Any]:
            return context.tariffs.load("ozon")

        def load_rub_cny_rate(app_config: dict[str, Any]) -> Decimal | None:
            pricing_cfg = _record(app_config.get("pricing_defaults"))
            default_cfg = default_app_config()["pricing_defaults"]
            api_url = _text(pricing_cfg.get("exchange_rate_api_url") or default_cfg["exchange_rate_api_url"])
            if not api_url:
                return None
            try:
                timeout = max(1, min(120, int(float(pricing_cfg.get("exchange_rate_timeout_seconds") or 10))))
            except (TypeError, ValueError):
                timeout = 10
            try:
                ttl = max(0, int(float(pricing_cfg.get("exchange_rate_cache_ttl_seconds") or 3600)))
            except (TypeError, ValueError):
                ttl = 3600
            result = context.exchange_rates.get_rates(
                {"api_url": api_url, "timeout_seconds": timeout, "cache_ttl_seconds": ttl},
                False,
            )
            if not isinstance(result, dict) or not result.get("ok"):
                return None
            rates = _record(result.get("rates"))
            return _try_positive_decimal(rates.get("rub_cny_rate"))

        def lookup_ozon_category(type_id: str, description_category_id: str) -> dict[str, Any] | None:
            if not type_id:
                return None
            return context.category_catalog_store.find_leaf_by_category_id(
                "ozon",
                OZON_TAXONOMY_SCOPE,
                OZON_TAXONOMY_LOCALE,
                type_id,
                description_category_id=description_category_id,
            )

        return cls(
            db=context.db,
            app_config_loader=load_app_config,
            ogl_snapshot_loader=load_ogl_snapshot,
            rub_cny_rate_loader=load_rub_cny_rate,
            ozon_category_lookup=lookup_ozon_category,
        )

    def create_session(
        self,
        pricing: OzonExportPricing,
        account_id: str,
        listings: list[OnlineListing],
        template: OzonCategoryTemplate,
    ) -> "OzonExportPricingSession":
        parsed = parse_pricing_config(pricing)
        if parsed.mode != "recalculate":
            return OzonExportPricingSession(
                parsed=parsed,
                defaults=PricingDefaults(),
                local_facts={},
                ogl_snapshot=None,
                ogl_error="",
                rub_per_cny=None,
                rub_error="",
                template=template,
                ozon_category_lookup=self.ozon_category_lookup,
                commission_tariffs_factory=self.commission_tariffs_factory,
            )

        app_config = self.app_config_loader() if self.app_config_loader else default_app_config()
        defaults = _extract_pricing_defaults(app_config)
        local_facts = resolve_local_sku_facts(self.db, account_id, listings)

        ogl_snapshot: dict[str, Any] | None = None
        ogl_error = ""
        if self.ogl_snapshot_loader is None:
            ogl_error = "未配置 Ozon OGL 运费表，请先在系统设置 → 国际物流运费表导入 Ozon 费率表"
        else:
            try:
                ogl_snapshot = self.ogl_snapshot_loader()
            except (ValueError, FileNotFoundError, OSError) as exc:
                ogl_error = str(exc) or "无法读取 Ozon OGL 运费表"

        rub_per_cny = parsed.rub_cny_rate
        rub_error = ""
        if rub_per_cny is None and self.rub_cny_rate_loader is not None:
            try:
                rub_per_cny = self.rub_cny_rate_loader(app_config)
            except Exception:
                rub_per_cny = None
        if rub_per_cny is None:
            rub_per_cny = next(
                (item.rub_cny_rate_hint for item in local_facts.values() if item.rub_cny_rate_hint is not None),
                None,
            )
        if rub_per_cny is None:
            rub_error = "无法取得 RUB/CNY 汇率，请在核价参数中手动填写 RUB/CNY 汇率"

        return OzonExportPricingSession(
            parsed=parsed,
            defaults=defaults,
            local_facts=local_facts,
            ogl_snapshot=ogl_snapshot,
            ogl_error=ogl_error,
            rub_per_cny=rub_per_cny,
            rub_error=rub_error,
            template=template,
            ozon_category_lookup=self.ozon_category_lookup,
            commission_tariffs_factory=self.commission_tariffs_factory,
        )


class OzonExportPricingSession:
    """单次预览或下载共享的本地成本、OGL 快照、汇率和公开佣金缓存。"""

    def __init__(
        self,
        *,
        parsed: ParsedPricingConfig,
        defaults: PricingDefaults,
        local_facts: dict[str, LocalSkuFacts],
        ogl_snapshot: dict[str, Any] | None,
        ogl_error: str,
        rub_per_cny: Decimal | None,
        rub_error: str,
        template: OzonCategoryTemplate,
        ozon_category_lookup: Callable[[str, str], dict[str, Any] | None] | None,
        commission_tariffs_factory: Callable[[], OzonCommissionTariffs],
    ) -> None:
        self.parsed = parsed
        self.defaults = defaults
        self.local_facts = local_facts
        self.ogl_snapshot = ogl_snapshot
        self.ogl_error = ogl_error
        self.rub_per_cny = rub_per_cny
        self.rub_error = rub_error
        self.template = template
        self.ozon_category_lookup = ozon_category_lookup
        self.commission_tariffs_factory = commission_tariffs_factory
        self._tariffs: OzonCommissionTariffs | None = None
        self._commission_cache: dict[tuple[str, str], ResolvedCommission] = {}
        self.matched_local_cost = 0
        self.missing_local_cost = 0
        self.loss_count = 0
        self._commission_statuses: list[tuple[str, str]] = []

    @property
    def active(self) -> bool:
        return self.parsed.mode == "recalculate"

    @property
    def ogl_tariff_version(self) -> str:
        return str((self.ogl_snapshot or {}).get("version") or "")

    def fingerprint_state(self) -> dict[str, Any]:
        if not self.active:
            return {"mode": "yandex"}
        return {
            "mode": "recalculate",
            "ogl_tariff_version": self.ogl_tariff_version,
            "rub_cny_rate": _plain_decimal(self.rub_per_cny) if self.rub_per_cny is not None else "",
        }

    def _resolve_commission(self, product_type: str, brand: str) -> ResolvedCommission:
        if self.parsed.commission_percent is not None:
            pct = self.parsed.commission_percent
            rate_frac = fraction(pct) / 100
            return ResolvedCommission(
                source="manual",
                bands=(CommissionBand(rate=rate_frac, lower_cny=Fraction(0), upper_cny=None),),
                message=f"使用手动填写的 Ozon 佣金率 {_plain_decimal(pct)}%",
            )

        cache_key = (product_type, brand)
        if cache_key in self._commission_cache:
            return self._commission_cache[cache_key]

        if self.rub_per_cny is None:
            result = ResolvedCommission(source="missing", message=self.rub_error)
            self._commission_cache[cache_key] = result
            return result

        type_id = self.template.type_ids.get(product_type, "")
        if not type_id:
            result = ResolvedCommission(
                source="missing",
                message="当前模板未确定商品类型，无法自动匹配 Ozon 佣金表；请先选择商品类型或手动填写佣金率（%）",
            )
            self._commission_cache[cache_key] = result
            return result

        category_record = (
            self.ozon_category_lookup(type_id, self.template.category_id)
            if self.ozon_category_lookup is not None
            else None
        )
        if not category_record:
            result = ResolvedCommission(
                source="missing",
                message="本地未缓存该模板类目的 Ozon 俄文类目资料（API 不可用时无法自动拉取）；请在上方手动填写当前类目 Ozon 佣金率（%）",
            )
            self._commission_cache[cache_key] = result
            return result

        if self._tariffs is None:
            self._tariffs = self.commission_tariffs_factory()
        tariffs = self._tariffs
        brand_attr = (
            {"values": [{"value": brand, "dictionary_value_id": "1"}]}
            if brand
            else None
        )
        rub_per_cny = self.rub_per_cny
        try:
            tariffs._load()
            bands: list[CommissionBand] = []
            for _, lower_rub, upper_rub in tariffs.bands:
                band_rate, _ = tariffs.quote(category_record, brand_attr, max(Decimal(".01"), lower_rub))
                lower_cny = fraction(max(Decimal(0), lower_rub - Decimal(".005"))) / fraction(rub_per_cny)
                upper_cny = (
                    fraction(upper_rub + Decimal(".005")) / fraction(rub_per_cny)
                    if upper_rub is not None
                    else None
                )
                bands.append(CommissionBand(rate=fraction(band_rate), lower_cny=lower_cny, upper_cny=upper_cny))

            def quote_rate(price_cny: Decimal, *, _cat=category_record, _brand=brand_attr) -> Decimal:
                rub_price = price_cny * rub_per_cny
                rate, _ = tariffs.quote(_cat, _brand, rub_price)
                return rate

            result = ResolvedCommission(
                source="official",
                bands=tuple(bands),
                message="已按本地类目缓存匹配 Ozon 官方公开佣金表（中国/香港 rFBS）",
                quote_rate=quote_rate,
            )
        except Exception as exc:
            result = ResolvedCommission(
                source="missing",
                message=f"Ozon 官方公开佣金表暂不可自动匹配（{exc}）；请在上方手动填写当前类目 Ozon 佣金率（%）",
            )
        self._commission_cache[cache_key] = result
        return result

    def calculate_row(
        self,
        *,
        listing: OnlineListing,
        source_price_cny: str,
        fields: dict[str, str],
        changes: dict[str, str],
    ) -> tuple[str | None, OzonExportRowPricing, list[str], list[str]]:
        """返回 (recalculated_price_or_None, row_pricing, errors, warnings)。

        当用户手工覆盖了 ``price`` 时返回 ``None``（保留手工价格），但尽可能计算对应盈亏明细。
        """
        local = self.local_facts.get(listing.id, LocalSkuFacts())
        manual_price_override = "price" in changes
        manual_price_val = _try_positive_decimal(changes.get("price")) if manual_price_override else None

        cost_override_present = "cost_cny" in changes and _text(changes.get("cost_cny")) != ""
        cost_cny: Decimal | None = None
        cost_source: str = "missing"
        row_errors: list[str] = []
        row_warnings: list[str] = []

        if cost_override_present:
            cost_cny = _try_positive_decimal(changes.get("cost_cny"))
            if cost_cny is None:
                row_errors.append("采购成本须为正数")
                cost_source = "missing"
            else:
                cost_source = "override"
        elif local.cost_cny is not None:
            cost_cny = local.cost_cny
            cost_source = "local"
            self.matched_local_cost += 1
        else:
            self.missing_local_cost += 1

        domestic_freight = (
            self.parsed.domestic_freight_cny
            if self.parsed.domestic_freight_cny is not None
            else (
                local.domestic_freight_cny
                if local.domestic_freight_cny is not None
                else self.defaults.domestic_freight_cny
            )
        )
        packaging_cost = (
            self.parsed.packaging_cost_cny
            if self.parsed.packaging_cost_cny is not None
            else (
                local.packaging_cost_cny
                if local.packaging_cost_cny is not None
                else self.defaults.packaging_cost_cny
            )
        )
        other_cost = (
            self.parsed.other_cost_cny
            if self.parsed.other_cost_cny is not None
            else (
                local.other_cost_cny
                if local.other_cost_cny is not None
                else self.defaults.other_cost_cny
            )
        )
        payment_fee = (
            self.parsed.payment_fee_percent
            if self.parsed.payment_fee_percent is not None
            else self.defaults.payment_fee_percent
        )
        other_fee = (
            self.parsed.other_fee_percent
            if self.parsed.other_fee_percent is not None
            else self.defaults.other_fee_percent
        )
        return_rate = (
            self.parsed.return_rate_percent
            if self.parsed.return_rate_percent is not None
            else self.defaults.return_rate_percent
        )

        commission = self._resolve_commission(fields.get("type", ""), fields.get("brand", ""))
        self._commission_statuses.append((commission.source, commission.message))

        base_row_pricing: OzonExportRowPricing = {
            "mode": "recalculate",
            "status": "manual" if manual_price_override else "error",
            "source_price_cny": source_price_cny,
            "cost_cny": _money_str(cost_cny) if cost_cny is not None else "",
            "cost_source": cost_source,  # type: ignore[typeddict-item]
            "domestic_freight_cny": _money_str(domestic_freight),
            "packaging_cost_cny": _money_str(packaging_cost),
            "other_cost_cny": _money_str(other_cost),
            "shipping_cny": "",
            "ogl_group": "",
            "electronic_fee_cny": "",
            "return_loss_cny": "",
            "commission_percent": (
                _plain_decimal(self.parsed.commission_percent)
                if self.parsed.commission_percent is not None
                else ""
            ),
            "commission_cny": "",
            "commission_source": commission.source,  # type: ignore[typeddict-item]
            "payment_fee_cny": "",
            "other_fee_cny": "",
            "total_cost_cny": "",
            "profit_cny": "",
            "margin_percent": "",
            "is_loss": False,
            "error": "",
        }

        def fail(message: str) -> tuple[str | None, OzonExportRowPricing, list[str], list[str]]:
            result = dict(base_row_pricing)
            result["error"] = message
            if manual_price_override:
                result["status"] = "manual"
                if message:
                    row_warnings.append(f"已使用手动价格，但无法完整核算 Ozon 盈亏：{message}")
                return None, result, row_errors, row_warnings  # type: ignore[return-value]
            result["status"] = "error"
            if message and message not in row_errors:
                row_errors.append(message)
            return "", result, row_errors, row_warnings  # type: ignore[return-value]

        if row_errors:
            return fail(row_errors[0])

        if cost_cny is None:
            msg = (
                "该商品关联了多个采购成本不一致的本地草稿，请在“编辑”中手动填写采购成本 CNY（或直接填写价格）"
                if local.ambiguous
                else "未找到本地采购成本，请在“编辑”中填写采购成本 CNY（或直接填写价格）"
            )
            return fail(msg)

        if self.ogl_error or self.ogl_snapshot is None:
            return fail(self.ogl_error or "无法读取 Ozon OGL 运费表")

        if self.rub_error or self.rub_per_cny is None:
            return fail(self.rub_error or "缺少 RUB/CNY 汇率")

        if commission.source == "missing":
            return fail(commission.message or "缺少 Ozon 佣金率，请在上方核价参数中手动填写")

        weight_g = _try_positive_decimal(fields.get("weight_g"))
        length_mm = _try_positive_decimal(fields.get("length_mm"))
        width_mm = _try_positive_decimal(fields.get("width_mm"))
        height_mm = _try_positive_decimal(fields.get("height_mm"))
        if not (weight_g and length_mm and width_mm and height_mm):
            return fail("缺少完整的毛重或包装长宽高，无法计算 Ozon OGL 运费")

        if manual_price_override and manual_price_val is None:
            # 具体的非法价格错误由主校验逻辑统一报告。
            return None, {**base_row_pricing, "status": "manual", "error": "手动价格无效"}, row_errors, row_warnings

        try:
            package = Package(
                weight_g=weight_g,
                length_cm=length_mm / Decimal(10),
                width_cm=width_mm / Decimal(10),
                height_cm=height_mm / Decimal(10),
                battery=local.battery,
                liquid=local.liquid,
            )
            final_price, breakdown = _solve_row_with_ogl(
                ogl_snapshot=self.ogl_snapshot,
                package=package,
                rub_per_cny=self.rub_per_cny,
                cost_cny=cost_cny,
                domestic_freight_cny=domestic_freight,
                packaging_cost_cny=packaging_cost,
                other_cost_cny=other_cost,
                payment_fee_percent=payment_fee,
                other_fee_percent=other_fee,
                return_rate_percent=return_rate,
                return_handling_cost_cny=self.defaults.return_handling_cost_cny,
                return_disposition=self.defaults.return_disposition,
                target_margin_percent=self.parsed.target_margin_percent,
                commission=commission,
                manual_price_cny=manual_price_val if manual_price_override else None,
            )
        except ValueError as exc:
            return fail(str(exc))

        profit = breakdown["profit_cny"]
        margin = breakdown["margin_percent"]
        is_loss = profit < Decimal("-0.005")
        if is_loss:
            self.loss_count += 1
            row_warnings.append(
                f"按当前 Ozon 参数预计亏损 ¥{_money_str(abs(profit))}（利润率 {_money_str(margin)}%），请确认冲单定价"
            )

        pricing_out: OzonExportRowPricing = {
            **base_row_pricing,
            "status": "manual" if manual_price_override else "calculated",
            "shipping_cny": _money_str(breakdown["shipping_cny"]),
            "ogl_group": breakdown["ogl_group"],
            "electronic_fee_cny": _money_str(breakdown["electronic_fee_cny"]),
            "return_loss_cny": _money_str(breakdown["return_loss_cny"]),
            "commission_percent": _money_str(breakdown["commission_percent"]),
            "commission_cny": _money_str(breakdown["commission_cny"]),
            "payment_fee_cny": _money_str(breakdown["payment_fee_cny"]),
            "other_fee_cny": _money_str(breakdown["other_fee_cny"]),
            "total_cost_cny": _money_str(breakdown["total_cost_cny"]),
            "profit_cny": _money_str(profit),
            "margin_percent": _money_str(margin),
            "is_loss": is_loss,
            "error": "",
        }
        return (None if manual_price_override else _plain_decimal(final_price)), pricing_out, row_errors, row_warnings

    def describe_summary(self) -> OzonExportPricingSummary:
        if not self.active:
            return yandex_pricing_summary()

        if self.parsed.commission_percent is not None:
            commission_mode = "manual"
            commission_status = "manual"
            commission_message = f"使用手动填写的 Ozon 佣金率 {_plain_decimal(self.parsed.commission_percent)}%"
        else:
            commission_mode = "auto"
            missing_msg = next((msg for src, msg in self._commission_statuses if src == "missing" and msg), "")
            if missing_msg:
                commission_status = "manual_required"
                commission_message = missing_msg
            elif any(src == "official" for src, _ in self._commission_statuses):
                commission_status = "official"
                commission_message = "已按本地类目缓存匹配 Ozon 官方公开佣金表（中国/香港 rFBS）"
            else:
                commission_status = "manual_required"
                commission_message = "请确认模板商品类型或手动填写当前类目 Ozon 佣金率（%）"

        return {
            "mode": "recalculate",
            "target_margin_percent": _plain_decimal(self.parsed.target_margin_percent),
            "commission_mode": commission_mode,  # type: ignore[typeddict-item]
            "commission_percent": (
                _plain_decimal(self.parsed.commission_percent)
                if self.parsed.commission_percent is not None
                else ""
            ),
            "commission_status": commission_status,  # type: ignore[typeddict-item]
            "commission_message": commission_message,
            "rub_cny_rate": _plain_decimal(self.rub_per_cny) if self.rub_per_cny is not None else "",
            "ogl_tariff_version": self.ogl_tariff_version,
            "default_payment_fee_percent": _plain_decimal(self.defaults.payment_fee_percent),
            "default_other_fee_percent": _plain_decimal(self.defaults.other_fee_percent),
            "default_return_rate_percent": _plain_decimal(self.defaults.return_rate_percent),
            "matched_local_cost": self.matched_local_cost,
            "missing_local_cost": self.missing_local_cost,
            "loss_count": self.loss_count,
        }


__all__ = [
    "LocalSkuFacts",
    "OzonExportPricingEngine",
    "OzonExportPricingSession",
    "empty_yandex_row_pricing",
    "parse_pricing_config",
    "resolve_local_sku_facts",
    "yandex_pricing_summary",
]
