"""仅按本地费率表比较包装区间，不选择发布仓或核定售价。"""
from decimal import Decimal

from erp_web.international_shipping.models import Package, QuoteResult
from erp_web.international_shipping.ogl import ogl_package_rates
from erp_web.international_shipping.tables import yandex_package_rates
from erp_web.product_model.sku_model import positive_measurement
from erp_web.schemas.package_estimates import (
    FreightSample,
    FreightScenario,
    PackageFreightPreview,
    PackageTierVerdict,
)


def _package(row: dict) -> Package:
    dims = row["package_dimensions"]
    labels = {"weight_kg": "包装重量", "length_cm": "包装长", "width_cm": "包装宽", "height_cm": "包装高"}
    missing = [label for field, label in labels.items() if positive_measurement(dims.get(field)) is None]
    if missing:
        raise ValueError(f"缺少有效的{'、'.join(missing)}")
    return Package(
        Decimal(str(dims["weight_kg"])) * 1000,
        dims["length_cm"], dims["width_cm"], dims["height_cm"],
        row.get("battery", False), row.get("liquid", False),
    )


def _base_rates(content: dict, package: Package, market: str, sku_id: str) -> dict[str, FreightSample]:
    result = QuoteResult()
    samples = {}
    if content["platform"] == "yandex":
        rates = yandex_package_rates(content, package, result)
        best = min(rates, key=lambda entry: (entry[1], entry[0]["id"]), default=None)
        if best:
            route, amount, _ = best
            samples[""] = FreightSample(
                sku_id=sku_id, market=market, warehouse="", currency="RUB",
                route=route["name"], group=route["group"], amount=float(amount),
            )
    elif content["platform"] == "ozon":
        # OGL 的不同货值区间互斥。未知售价时不能用低货值的实重费率掩盖其他分组的体积重。
        for route, amount, _, _ in ogl_package_rates(content, package, result):
            band = f"{route['price_min_cny']}–{route['price_max_cny']} CNY"
            samples[band] = FreightSample(
                sku_id=sku_id, market=market, warehouse="", currency="CNY", price_band=band,
                route=route["name"], group=route["group"], amount=float(amount),
            )
    if not samples:
        raise ValueError("、".join(result.rejected) or "无符合包装条件的本地运费规则")
    return samples


def _verdict(sku_id: str, market: str, low: FreightSample | None, high: FreightSample | None,
             errors: list[str]) -> PackageTierVerdict:
    if low is None or high is None:
        verdict = "unavailable"
        reason = "、".join(dict.fromkeys(errors)) or "此货值区间仅一端有可用参考费率"
    elif low.group != high.group:
        verdict, reason = "crosses", "本地运费分组变化"
    elif low.route != high.route:
        verdict, reason = "route_changed", "同组最低基础运费对应的渠道变化"
    elif low.amount != high.amount:
        verdict, reason = "amount_changed", "同一渠道或分组内计费金额变化"
    else:
        verdict, reason = "locked", "两端的本地参考渠道和基础运费一致"
    sample = low or high
    return PackageTierVerdict(
        sku_id=sku_id, market=market, verdict=verdict, reason=reason,
        low_route=low.route if low else "", high_route=high.route if high else "",
        low_amount=low.amount if low else None, high_amount=high.amount if high else None,
        currency=sample.currency if sample else "", price_band=sample.price_band if sample else "",
    )


def local_freight_preview(
    *, markets: list[str], sku_ids: list[str], low_rows: dict[str, dict], high_rows: dict[str, dict],
    snapshots: dict[str, dict], tariff_errors: dict[str, str], checks: dict[str, str],
) -> PackageFreightPreview:
    """两个端点按 SKU 和市场直接配对，先逐项判定，再限制展示的报价和错误样本。"""
    quotes = {"low": [], "high": []}
    errors = {"low": [], "high": []}
    verdicts = []
    for sku_id in sku_ids:
        for market in markets:
            platform = market.split(":", 1)[0]
            samples = {"low": {}, "high": {}}
            issues = []
            for endpoint, rows in (("low", low_rows), ("high", high_rows)):
                try:
                    package = _package(rows[sku_id])
                    if platform in tariff_errors:
                        raise ValueError(tariff_errors[platform])
                    sample = _base_rates(snapshots[platform]["content"], package, market, sku_id)
                except ValueError as exc:
                    issues.append(str(exc))
                    errors[endpoint].append(f"{sku_id} {market}：{exc}"[:240])
                    continue
                quotes[endpoint].extend(sample.values())
                samples[endpoint] = sample
            low, high = samples["low"], samples["high"]
            bands = list(dict.fromkeys([*low, *high]))
            # 两端均无报价也保留该 SKU 和市场的缺失原因。
            for band in bands or [""]:
                verdicts.append(_verdict(sku_id, market, low.get(band), high.get(band), issues))

    return PackageFreightPreview(
        tariff_versions={key: snapshot["version"] for key, snapshot in snapshots.items()},
        yandex_extra_small_checks=checks,
        tier_verdicts=verdicts,
        scenarios=[
            FreightScenario(
                endpoint=key, quote_count=len(quotes[key]), quotes=quotes[key][:40],
                error_count=len(errors[key]), errors=errors[key][:20],
            )
            for key in ("low", "high")
        ],
    )
