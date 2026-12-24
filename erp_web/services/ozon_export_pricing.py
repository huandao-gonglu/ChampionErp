"""Yandex 在线商品导出到 Ozon 时的离线成本重算引擎。

不调用 Seller API，不写商品、草稿或在线售价。自动佣金首次使用会建立个人费率库。
- 采购成本优先按已发布身份反查，缺失时核对唯一货号，支持本次覆盖。
- Ozon 国际运费与电子服务费复用本地 OGL 费率表与 quote_ogl。
- 佣金按本次手填、有效店铺修正、中国/香港 rFBS 基础费率的顺序匹配。
- 目标销售利润率支持 0%（保本）及负利润（冲单解封），同时输出完整费用拆解与预计盈亏。
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone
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
from erp_web.services.ozon_commission_library import CommissionSnapshot, band_label
from erp_web.services.ozon_commission_tariffs import OzonCommissionTariffs
from erp_web.services.pricing_return_loss import return_loss
from erp_web.services.pricing_solver import PricingGoal, ceil_cent, fraction, money

OZON_TAXONOMY_SCOPE = "global"
OZON_TAXONOMY_LOCALE = "ru-RU"
_TWO_PLACES = Decimal("0.01")
_MANUAL_RUB_BANDS = (
    (Decimal(0), Decimal(1500)),
    (Decimal("1500.01"), Decimal(5000)),
    (Decimal("5000.01"), None),
)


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


def _publication_identity(state: Any) -> tuple[str, str]:
    current = _record(state)
    owner = ""
    remote = ""
    for _ in range(5):
        if current.get("business_id") and current.get("campaign_id"):
            owner = f"{current['business_id']}:{current['campaign_id']}"
        remote = _text(current.get("offer_id")) or remote
        if owner and remote:
            break
        current = _record(current.get("result"))
        if not current:
            break
    return owner, remote


@dataclass(frozen=True)
class LocalSkuFacts:
    cost_cny: Decimal | None = None
    ambiguous: bool = False
    battery: bool = False
    liquid: bool = False
    domestic_freight_cny: Decimal | None = None
    packaging_cost_cny: Decimal | None = None
    other_cost_cny: Decimal | None = None
    matched_by_sku: bool = False
    estimated_package: bool = False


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
    label_rub: str = ""
    official_rate: Decimal | None = None
    detail: str = ""


def _rub_band(lower: Decimal, upper: Decimal | None, rate: Decimal, rub_per_cny: Decimal) -> CommissionBand:
    # 佣金档位按四舍五入至戈比后的金额判定。将边界还原为左闭右开的人民币区间。
    return CommissionBand(
        rate=fraction(rate),
        lower_cny=fraction(max(Decimal(0), lower - Decimal(".005"))) / fraction(rub_per_cny),
        upper_cny=fraction(upper + Decimal(".005")) / fraction(rub_per_cny) if upper is not None else None,
        label_rub=band_label(lower, upper),
    )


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
    commission_bands_percent: tuple[Decimal, ...] = ()
    import_vat_percent: int = 0
    ozon_shop: str = ""


def _import_vat_percent(mode: str, today: date) -> int:
    # 上架时不知道实际订单、整票货值及清关日。自动情景按俄罗斯当日下单且当日进口估算。
    return 22 if mode == "ru_22" or (mode == "auto" and today >= date(2027, 1, 1)) else 0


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
    if commission is not None and pricing.commission_bands_percent:
        raise ValueError("统一佣金率和分档佣金率只能选用一种")
    bands = []
    for i, value in enumerate(pricing.commission_bands_percent or (), 1):
        pct = _parse_decimal(value, f"第 {i} 档佣金率", min_value=Decimal(0),
                             max_value=Decimal(100), max_exclusive=True)
        assert pct is not None
        bands.append(pct)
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
        commission_bands_percent=tuple(bands),
        ozon_shop=pricing.ozon_shop.strip(),
        import_vat_percent=_import_vat_percent(pricing.vat_mode, datetime.now(timezone(timedelta(hours=3))).date()),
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
        # 没有 Ozon 目标模板时按本次店铺核实的收单费估算。模板或本次手填均可显式设为 0。
        payment_fee_percent=first_non_neg(
            ozon_target.get("payment_fee_percent"),
            _try_positive_decimal(pricing_defaults.get("ozon_payment_fee_percent")) or Decimal(1),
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
        cost_cny = _try_positive_decimal(product_sku.get("cost_cny"))
        if cost_cny is None and len(product_skus) <= 1:
            cost_cny = _try_positive_decimal(product.get("cost")) or _try_positive_decimal(source_cost)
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

    return LocalSkuFacts(
        cost_cny=cost_cny,
        battery=battery,
        liquid=liquid,
        domestic_freight_cny=pick_cost("domestic_freight_cny"),
        packaging_cost_cny=pick_cost("packaging_cost_cny"),
        other_cost_cny=pick_cost("other_cost_cny"),
        estimated_package=bool(product_sku.get("package_estimates"))
        or _record(yandex_quote.get("package_estimate_check")).get("status") == "pending_review",
    )


def resolve_local_sku_facts(
    db: Any,
    account_id: str,
    listings: list[OnlineListing],
) -> dict[str, LocalSkuFacts]:
    """优先使用本店发布回执。无回执时只接受唯一、无冲突的草稿及主档货号。"""
    if db is None or not listings:
        return {}
    by_remote = {item.remote_id: item for item in listings if item.account_id == account_id}
    by_sku = {item.seller_sku or item.remote_id: item for item in by_remote.values()}
    published: dict[str, list[tuple[dict, dict | None]]] = {}
    by_code: dict[str, list[tuple[dict, dict]]] = {}
    for record in db.iter_draft_records(scope="all"):
        if "yandex" not in (record.get("platforms") or [record.get("platform")]):
            continue
        draft = _record(record.get("raw"))
        product_id = _text(draft.get("source_product_id") or draft.get("product_id"))
        if not product_id:
            continue
        nodes = [node for node in (draft, *(draft.get("target_sites") or []))
                 if isinstance(node, dict) and node.get("platform") in (None, "", "yandex")]
        identities = {
            _publication_identity(state)
            for node in nodes
            for state in (node, node.get("last_publish_task"))
        }
        foreign_draft = any(owner and owner != account_id for owner, _ in identities) or any(
            node.get("account_id") not in (None, "", account_id) for node in nodes
        )
        rows = [row for row in draft.get("sku_items") or [] if isinstance(row, dict)]
        matched = set()
        for row in rows:
            publications = _record(row.get("publications"))
            row_ids = {_publication_identity(pub) for pub in publications.values()}
            for owner, remote in row_ids:
                if owner == account_id and remote in by_remote:
                    published.setdefault(remote, []).append((draft, row))
                    matched.add(remote)

            listing = by_sku.get(_text(row.get("sku")))
            if not listing or row.get("selected") is False or not row.get("sku_id"):
                continue
            if listing.local_product_id and listing.local_product_id != product_id:
                continue
            if listing.local_draft_id and listing.local_draft_id != draft.get("draft_id"):
                continue
            if foreign_draft or any(owner and owner != account_id for owner, _ in row_ids):
                continue
            if any(remote and remote != listing.remote_id for _, remote in row_ids):
                continue
            by_code.setdefault(listing.remote_id, []).append((draft, row))

        for owner, remote in identities:
            if owner != account_id or remote not in by_remote or remote in matched:
                continue
            codes = {remote, by_remote[remote].seller_sku} - {""}
            exact = [row for row in rows if _text(row.get("sku")) in codes]
            for row in exact or (rows if len(rows) == 1 else [None]):
                published.setdefault(remote, []).append((draft, row))

    products: dict[str, dict | None] = {}
    resolved: dict[str, LocalSkuFacts] = {}
    for remote, listing in by_remote.items():
        is_sku_match = remote not in published
        candidates = published.get(remote) or by_code.get(remote, [])
        if not candidates:
            continue
        keys = {(_text(d.get("source_product_id") or d.get("product_id")), _text(_record(r).get("sku_id")))
                for d, r in candidates}
        if len(keys) != 1:
            resolved[listing.id] = LocalSkuFacts(ambiguous=True)
            continue
        product_id, sku_id = next(iter(keys))
        if product_id not in products:
            products[product_id] = db.load_product_model(product_id)
        product = products[product_id]
        if not isinstance(product, dict):
            continue
        if is_sku_match:
            skus = [sku for sku in product.get("sku_items") or []
                    if sku.get("active") is not False and _text(sku.get("master_sku")) == (listing.seller_sku or remote)]
            if len(skus) != 1 or skus[0].get("id") != sku_id:
                continue
        facts = {_extract_sku_cost_fields(product, draft, row) for draft, row in candidates}
        if len(facts) != 1:
            resolved[listing.id] = LocalSkuFacts(ambiguous=True)
            continue
        resolved[listing.id] = replace(facts.pop(), matched_by_sku=is_sku_match)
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
        "billable_weight_g": "",
        "volume_weight_g": "",
        "commission_band_rub": "",
        "import_vat_cny": "",
        "break_even_cny": "",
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
        "import_vat_percent": "0",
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
    import_vat_percent: int,
) -> tuple[Decimal, dict[str, Any]]:
    cny_per_rub = Decimal(1) / rub_per_cny
    rate_error: list[str] = []
    vat_rate = Fraction(import_vat_percent, 100 + import_vat_percent)
    retained_after_fees = (
        Fraction(1) - fraction(payment_fee_percent) / 100 - fraction(other_fee_percent) / 100
        - fraction(target_margin_percent) / 100 - vat_rate
    )
    base_cost = sum(map(fraction, (cost_cny, domestic_freight_cny, packaging_cost_cny, other_cost_cny)))
    ret_values = {
        "return_rate_percent": return_rate_percent,
        "return_handling_cost_cny": return_handling_cost_cny,
        "return_disposition": return_disposition,
        "freight_cny": domestic_freight_cny,
        "international_freight_cny": 0,
        "prep_fee_cny": packaging_cost_cny,
        "cost_cny": cost_cny,
    }

    def price_for_shipping(
        shipping_amount: Decimal,
        unit: str,
        minimum_cny: Decimal,
        conditions: dict[str, Any] | None = None,
    ) -> Decimal | None:
        if unit != "CNY":
            return None
        _, ret_reserve = return_loss(ret_values, shipping_amount, unit)
        fixed_cost = base_cost + fraction(shipping_amount) + ret_reserve
        retained = retained_after_fees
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
            rate_error.append("平台费用、进口增值税占比和目标利润率合计必须小于 100%")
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
    _, ret_reserve_frac = return_loss(ret_values, shipping_cny, "CNY")
    ret_loss_cny = Decimal(ret_reserve_frac.numerator) / Decimal(ret_reserve_frac.denominator)
    band = next((b for b in commission.bands if b.lower_cny <= fraction(final_price)
                 and (b.upper_cny is None or fraction(final_price) < b.upper_cny)), None)
    if band is None:
        raise ValueError("最终售价未命中 Ozon 佣金档位")
    if commission.quote_rate is not None and fraction(commission.quote_rate(final_price)) != band.rate:
        raise ValueError("最终售价的佣金与试算档位不一致，请重新核价")
    comm_rate = Decimal(band.rate.numerator) / Decimal(band.rate.denominator)
    import_vat_cny = final_price * vat_rate.numerator / vat_rate.denominator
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
    profit_cny = final_price - commission_cny - payment_fee_cny - other_fee_cny - total_cost_cny - import_vat_cny
    margin_pct = (profit_cny / final_price * Decimal(100)) if final_price > 0 else Decimal(0)
    return final_price, {
        "shipping_cny": shipping_cny,
        "import_vat_cny": import_vat_cny,
        "billable_weight_g": _plain_decimal(selected.billable_g),
        "volume_weight_g": selected.evidence["volume_weight_g"],
        "commission_band_rub": band.label_rub,
        "commission_detail": band.detail,
        "official_rate": band.official_rate,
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
        commission_snapshot_loader: Callable[[], CommissionSnapshot] | None = None,
    ) -> None:
        self.commission_snapshot_loader = commission_snapshot_loader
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
            commission_snapshot_loader=lambda: context.ozon_commissions.snapshot(initialize=True),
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
            rub_error = "无法取得 RUB/CNY 汇率，请在核价参数中手动填写 RUB/CNY 汇率"

        snapshot = None
        if self.commission_snapshot_loader and parsed.commission_percent is None and not parsed.commission_bands_percent:
            snapshot = self.commission_snapshot_loader()
        return OzonExportPricingSession(
            commission_snapshot=snapshot,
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
        commission_snapshot: CommissionSnapshot | None = None,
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
        self.commission_snapshot = commission_snapshot
        self._tariffs = commission_snapshot.index.table if commission_snapshot and commission_snapshot.index else None
        self._commission_cache: dict[tuple[str, str], ResolvedCommission] = {}
        self.matched_local_cost = 0
        self.missing_local_cost = 0
        self.loss_count = 0
        self.shop_rate_count = 0
        self._commission_statuses: list[tuple[str, str]] = []

    @property
    def active(self) -> bool:
        return self.parsed.mode == "recalculate"

    @property
    def ogl_tariff_version(self) -> str:
        return str((self.ogl_snapshot or {}).get("version") or "")

    def _commission_metadata(self) -> dict[str, Any]:
        snapshot = self.commission_snapshot
        if not snapshot:
            return {}
        active = snapshot.state["active"]
        return {
            "commission_revision": snapshot.revision,
            "commission_version": active.get("version", ""),
            "commission_origin": active.get("origin", ""),
            "commission_shops": sorted({r["shop"] for r in snapshot.state["corrections"]}),
            "commission_effective_from": active.get("effective_from", ""),
        }

    def fingerprint_state(self) -> dict[str, Any]:
        if not self.active:
            return {"mode": "yandex"}
        return {
            "mode": "recalculate",
            **self._commission_metadata(),
            "ogl_tariff_version": self.ogl_tariff_version,
            "import_vat_percent": self.parsed.import_vat_percent,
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

        if self.parsed.commission_bands_percent and self.rub_per_cny is not None:
            return ResolvedCommission(
                source="manual",
                bands=tuple(_rub_band(lo, hi, pct / 100, self.rub_per_cny)
                            for (lo, hi), pct in zip(_MANUAL_RUB_BANDS, self.parsed.commission_bands_percent, strict=True)),
                message="按本次填写的三档佣金率核算，以最终售价折算的卢布金额选档",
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

        snapshot = self.commission_snapshot
        mapped = snapshot and snapshot.mapping(self.template.category_id, type_id)
        category_record = (
            self.ozon_category_lookup(type_id, self.template.category_id)
            if not mapped and self.ozon_category_lookup is not None
            else None
        )
        if (category_record and (_text(category_record.get("type_id")) != type_id
                or _text(category_record.get("description_category_id")) != self.template.category_id)):
            category_record = None
        detail = ""
        corrections = {}
        if snapshot:
            try:
                category_record, detail = snapshot.resolve(self.template.category_id, type_id, product_type, category_record)
                corrections = snapshot.corrections(self.template.category_id, type_id, self.parsed.ozon_shop, brand)
            except ValueError as exc:
                result = ResolvedCommission(source="missing", message=str(exc))
                self._commission_cache[cache_key] = result
                return result
        if not category_record:
            result = ResolvedCommission(
                source="missing",
                message="未匹配到模板对应的 Ozon 类目与类型，请按店铺后台填写佣金率",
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
                band_rate, info = tariffs.quote(category_record, brand_attr, max(Decimal(".01"), lower_rub))
                label = band_label(lower_rub, upper_rub)
                rule = corrections.get(label)
                rate = Decimal(rule["percent"]) / 100 if rule else band_rate
                explanation = detail
                if info.get("brand_rule"):
                    explanation += f" · 品牌规则 {info['brand_rule']}"
                if rule:
                    explanation += (f" · {rule['shop']} 店铺修正（{rule['brand'] or '空品牌'}）"
                                    f" {rule['valid_from']} 至 {rule['valid_until']} · {rule['evidence']}")
                bands.append(replace(_rub_band(lower_rub, upper_rub, rate, rub_per_cny),
                                     official_rate=band_rate if rule else None, detail=explanation))

            def quote_rate(price_cny: Decimal) -> Decimal:
                rate, info = tariffs.quote(category_record, brand_attr, price_cny * rub_per_cny)
                bounds = info.get("price_band_rub")
                if bounds:
                    rule = corrections.get(band_label(bounds["min"], bounds["max"]))
                    if rule:
                        return Decimal(rule["percent"]) / 100
                return rate

            result = ResolvedCommission(
                source="official",
                bands=tuple(bands),
                message=detail,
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

        当用户手工覆盖了 ``price`` 时保留手工价格，无法核算盈亏时通过行错误阻止生成。
        """
        local = self.local_facts.get(listing.id, LocalSkuFacts())
        manual_price_override = "price" in changes
        manual_price_val = _try_positive_decimal(changes.get("price")) if manual_price_override else None

        cost_override_present = "cost_cny" in changes and _text(changes.get("cost_cny")) != ""
        cost_cny: Decimal | None = None
        cost_source: str = "missing"
        row_errors: list[str] = []
        row_warnings: list[str] = []

        if local.estimated_package and not all(key in changes for key in ("weight_g", "width_mm", "height_mm", "length_mm")):
            row_warnings.append("包装待核定：本地有估算记录，按本次导出的毛重和尺寸计费，请核对实测值")

        if cost_override_present:
            cost_cny = _try_positive_decimal(changes.get("cost_cny"))
            if cost_cny is None:
                row_errors.append("采购成本须为正数")
                cost_source = "missing"
            else:
                cost_source = "override"
        elif local.cost_cny is not None:
            cost_cny = local.cost_cny
            cost_source = "sku" if local.matched_by_sku else "local"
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
            **empty_yandex_row_pricing(source_price_cny),
            "mode": "recalculate",
            "status": "manual" if manual_price_override else "error",
            "cost_cny": _money_str(cost_cny) if cost_cny is not None else "",
            "cost_source": cost_source,  # type: ignore[typeddict-item]
            "domestic_freight_cny": _money_str(domestic_freight),
            "packaging_cost_cny": _money_str(packaging_cost),
            "other_cost_cny": _money_str(other_cost),
            "commission_percent": (
                _plain_decimal(self.parsed.commission_percent)
                if self.parsed.commission_percent is not None
                else ""
            ),
            "commission_source": commission.source,  # type: ignore[typeddict-item]
        }

        def fail(message: str) -> tuple[str | None, OzonExportRowPricing, list[str], list[str]]:
            result: OzonExportRowPricing = {**base_row_pricing, "status": "error", "error": message}
            if message and message not in row_errors:
                row_errors.append(f"手动价格无法核算 Ozon 盈亏：{message}" if manual_price_override else message)
            return None if manual_price_override else "", result, row_errors, row_warnings

        if row_errors:
            return fail(row_errors[0])

        if cost_cny is None:
            msg = (
                "本地货号或成本匹配有冲突，请在“编辑”中核对并填写采购成本 CNY"
                if local.ambiguous
                else "未找到本地采购成本，请在“编辑”中填写采购成本 CNY"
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

        if manual_price_val is not None and manual_price_val > 10**12:
            return fail("CNY 售价超出允许范围")
        if manual_price_val is not None and manual_price_val != manual_price_val.quantize(_TWO_PLACES):
            return fail("CNY 售价最多保留两位小数")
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
            common = dict(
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
                import_vat_percent=self.parsed.import_vat_percent,
                commission=commission,
            )
            final_price, breakdown = _solve_row_with_ogl(
                **common,
                target_margin_percent=self.parsed.target_margin_percent,
                manual_price_cny=manual_price_val if manual_price_override else None,
            )
        except ValueError as exc:
            return fail(str(exc))

        # 保本时物流和佣金可能跨档，不能用当前报价的固定运费直接推算。
        break_even = final_price
        if manual_price_override or self.parsed.target_margin_percent != 0:
            try:
                break_even, _ = _solve_row_with_ogl(**common, target_margin_percent=Decimal(0), manual_price_cny=None)
            except ValueError:
                break_even = None
                row_warnings.append("当前费用下没有可行的保本价")
        if self.parsed.commission_percent is not None:
            rub_prices = [(price * self.rub_per_cny).quantize(_TWO_PLACES, rounding=ROUND_HALF_UP)
                          for price in (_try_positive_decimal(source_price_cny), final_price, break_even) if price]
            if any(min(rub_prices) < lower <= max(rub_prices) for lower, _ in _MANUAL_RUB_BANDS[1:]):
                row_warnings.append("原价、导出价或保本价跨佣金档，当前按统一费率估算，请核对低价档或按卢布分档")
        profit = breakdown["profit_cny"]
        margin = breakdown["margin_percent"]
        if manual_price_override and margin < self.parsed.target_margin_percent:
            row_warnings.append("手动售价低于所选目标利润率，可恢复自动定价")
        is_loss = profit < Decimal("-0.005")
        if is_loss:
            self.loss_count += 1
            row_warnings.append(
                f"按当前 Ozon 参数预计亏损 ¥{_money_str(abs(profit))}（利润率 {_money_str(margin)}%），请确认冲单定价"
            )

        if breakdown["official_rate"] is not None:
            self.shop_rate_count += 1
        pricing_out: OzonExportRowPricing = {
            **base_row_pricing,
            "status": "manual" if manual_price_override else "calculated",
            "shipping_cny": _money_str(breakdown["shipping_cny"]),
            "ogl_group": breakdown["ogl_group"],
            "billable_weight_g": breakdown["billable_weight_g"],
            "volume_weight_g": breakdown["volume_weight_g"],
            "commission_band_rub": breakdown["commission_band_rub"],
            "commission_detail": breakdown["commission_detail"],
            "commission_source": "shop" if breakdown["official_rate"] is not None else base_row_pricing["commission_source"],
            "official_commission_percent": (_plain_decimal(breakdown["official_rate"] * 100)
                                            if breakdown["official_rate"] is not None else ""),
            "import_vat_cny": _money_str(breakdown["import_vat_cny"]),
            "break_even_cny": _money_str(break_even) if break_even is not None else "",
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

        if self.parsed.commission_bands_percent:
            commission_mode = "manual"
            commission_status = "manual"
            commission_message = "按本次填写的三档佣金率核算，以最终售价折算的卢布金额选档"
        elif self.parsed.commission_percent is not None:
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
                commission_message = "已匹配中国/香港 rFBS 基础佣金"
                if self.parsed.ozon_shop:
                    commission_message += f"，其中 {self.shop_rate_count} 款使用「{self.parsed.ozon_shop}」店铺修正"
            else:
                commission_status = "manual_required"
                commission_message = "请确认模板商品类型或手动填写当前类目 Ozon 佣金率（%）"

        return {
            "mode": "recalculate",
            "target_margin_percent": _plain_decimal(self.parsed.target_margin_percent),
            "import_vat_percent": str(self.parsed.import_vat_percent),
            "commission_mode": commission_mode,  # type: ignore[typeddict-item]
            "commission_percent": (
                _plain_decimal(self.parsed.commission_percent)
                if self.parsed.commission_percent is not None
                else ""
            ),
            "commission_status": commission_status,  # type: ignore[typeddict-item]
            "commission_message": commission_message,
            "rub_cny_rate": _plain_decimal(self.rub_per_cny) if self.rub_per_cny is not None else "",
            **self._commission_metadata(),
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
