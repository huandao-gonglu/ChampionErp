"""Yandex 运输费计算与准入规则；返回全部候选。"""
from __future__ import annotations

from decimal import Decimal, ROUND_CEILING

from .models import Candidate, Package, PriceForShipping, QuoteResult, money, number


def extra_small_size_excess(edges, policy):
    exceeded = []
    if max(edges) > Decimal(policy["max_edge_cm"]):
        exceeded.append(f"最长边是否超过 {policy['max_edge_cm']} cm")
    if sum(edges) > Decimal(policy["max_sum_cm"]):
        exceeded.append(f"三边和是否超过 {policy['max_sum_cm']} cm")
    return exceeded


def dimension_excess(edges, *, max_edge_cm=None, max_sum_cm=None, max_dims_cm=None):
    exceeded = []
    ordered = sorted(edges, reverse=True)
    if max_edge_cm and ordered[0] > Decimal(max_edge_cm):
        exceeded.append(f"最长边超过 {max_edge_cm} cm")
    if max_sum_cm and sum(edges) > Decimal(max_sum_cm):
        exceeded.append(f"三边和超过 {max_sum_cm} cm")
    if max_dims_cm:
        limits = sorted((Decimal(item) for item in max_dims_cm), reverse=True)
        if any(edge > limit for edge, limit in zip(ordered, limits, strict=True)):
            exceeded.append(f"长宽高超过 {' × '.join(str(x) for x in max_dims_cm)} cm")
    return exceeded


def yandex_agency_fee_rub(content: dict) -> Decimal:
    fee = (content.get('policies') or {}).get('fbs_agency_fee') or {}
    amount = fee.get('amount_rub')
    return Decimal(str(amount)) if amount not in (None, '') else Decimal(0)


def yandex_billable_weight(package: Package, route: dict) -> tuple[Decimal, Decimal]:
    step = Decimal(route['step_g'])
    phys_g = (package.weight_g / step).to_integral_value(rounding=ROUND_CEILING) * step
    volume_g = Decimal(0)
    divisor = route.get('volume_divisor_g')
    if divisor:
        div = Decimal(divisor)
        volume = package.length_cm * package.width_cm * package.height_cm
        volume_g = (volume / div).to_integral_value(rounding=ROUND_CEILING)
        vol_billable = (volume / (div * step)).to_integral_value(rounding=ROUND_CEILING) * step
        return max(phys_g, vol_billable), volume_g
    return phys_g, volume_g


def yandex_shipping(package: Package, route: dict, *, agency_fee_rub: Decimal = Decimal(0)) -> tuple[Decimal, Decimal]:
    grams, _ = yandex_billable_weight(package, route)
    return money(Decimal(route['fixed']) + Decimal(route['per_g']) * grams + agency_fee_rub), grams


def _exclude(result, route, reason, **facts):
    result.reject(reason)
    result.exclusions.append({'route_id': route['id'], 'route': route['name'], 'reason': reason, **facts})


def _effective_extra_small_limits(route: dict, policy: dict) -> dict[str, str]:
    max_g = policy['max_g']
    if route.get('max_g') and Decimal(route['max_g']) < Decimal(max_g):
        max_g = str(route['max_g'])
    max_edge_cm = policy['max_edge_cm']
    if route.get('max_edge_cm') and Decimal(route['max_edge_cm']) < Decimal(max_edge_cm):
        max_edge_cm = str(route['max_edge_cm'])
    max_sum_cm = policy['max_sum_cm']
    if route.get('max_sum_cm') and Decimal(route['max_sum_cm']) < Decimal(max_sum_cm):
        max_sum_cm = str(route['max_sum_cm'])
    return {'max_g': max_g, 'max_edge_cm': max_edge_cm, 'max_sum_cm': max_sum_cm}


def _route_limits_summary(route: dict, policy: dict) -> dict:
    if route['group'] == 'Extra Small':
        limits = _effective_extra_small_limits(route, policy)
        price_max = route.get('price_max_rub') or policy['price_max_rub']
        if price_max:
            limits['price_max_rub'] = str(price_max)
        return limits
    limits = {}
    for key in ('max_g', 'max_edge_cm', 'max_sum_cm', 'price_max_rub'):
        if route.get(key):
            limits[key] = str(route[key])
    if route.get('max_dims_cm'):
        limits['max_dims_cm'] = [str(x) for x in route['max_dims_cm']]
    return limits


def yandex_package_rates(content: dict, package: Package, result: QuoteResult, route_ids: set[str] | None = None):
    """按包装和运输属性筛选，返回待核对货值的渠道、卢布运费（含合同固定代理费）与计费克重。"""
    actual_g = package.weight_g.to_integral_value(rounding=ROUND_CEILING)
    policy = content['policies']['extra_small']
    agency_fee = yandex_agency_fee_rub(content)
    for route in content['rules']:
        if route_ids is not None and route['id'] not in route_ids:
            result.reject('未配置可用合作仓与发布仓库')
            continue
        if package.liquid:
            liquid_allowed = route.get('liquid')
            if liquid_allowed is None:
                _exclude(result, route, '模板没有液体准入规则，无法确认')
                continue
            if not liquid_allowed:
                _exclude(result, route, '渠道不允许液体')
                continue
        if route['group'] == 'Extra Small':
            es_limits = _effective_extra_small_limits(route, policy)
            if (
                actual_g > Decimal(es_limits['max_g'])
                or extra_small_size_excess(package.edges, es_limits)
                or dimension_excess(package.edges, max_dims_cm=route.get('max_dims_cm'))
            ):
                _exclude(
                    result, route, '不符合轻小件重量或尺寸', actual_g=str(actual_g),
                    longest_cm=str(max(package.edges)), sum_cm=str(sum(package.edges)),
                    limits=es_limits,
                )
                continue
        else:
            over_weight = bool(route.get('max_g')) and actual_g > Decimal(route['max_g'])
            dim_errors = dimension_excess(
                package.edges,
                max_edge_cm=route.get('max_edge_cm'),
                max_sum_cm=route.get('max_sum_cm'),
                max_dims_cm=route.get('max_dims_cm'),
            )
            if over_weight or dim_errors:
                _exclude(
                    result, route, '超出渠道重量或尺寸限制', actual_g=str(actual_g),
                    longest_cm=str(max(package.edges)), sum_cm=str(sum(package.edges)),
                    limits=_route_limits_summary(route, policy),
                )
                continue
        if package.battery and not route['battery']:
            _exclude(result, route, '渠道不允许电池')
            continue
        amount, grams = yandex_shipping(package, route, agency_fee_rub=agency_fee)
        yield route, amount, grams


def quote_table(
    snapshot: dict,
    package: Package,
    price_for_shipping: PriceForShipping,
    *,
    cny_per_rub: Decimal | None = None,
    route_ids: set[str] | None = None,
) -> QuoteResult:
    content = snapshot['content']
    platform = content['platform']
    if platform != 'yandex':
        raise ValueError('此报价表仅支持 Yandex，Ozon 使用 OGL')
    cny_per_rub = number(cny_per_rub, 'RUB 换算汇率', positive=True)
    result = QuoteResult()
    policy = content['policies']['extra_small']
    agency_fee = yandex_agency_fee_rub(content)
    for route, amount, grams in yandex_package_rates(content, package, result, route_ids):
        minimum = Decimal(0)
        currency = 'RUB'
        price_max = route.get('price_max_rub') or (policy['price_max_rub'] if route['group'] == 'Extra Small' else None)
        # 仅货值准入需要售价；无货值上限的 Yandex 渠道运费只取决于包装。
        # 在此逐渠道核价会放大官方佣金请求，最终选中渠道仍由核价引擎校验。
        if price_max:
            price = price_for_shipping(amount, currency, minimum)
            if price / cny_per_rub > Decimal(price_max):
                reason = '售价超过轻小件货值上限' if route['group'] == 'Extra Small' else '售价超过渠道货值上限'
                _exclude(result, route, reason, price_rub=str(price / cny_per_rub), price_max_rub=str(price_max))
                continue
        _, volume_g = yandex_billable_weight(package, route)
        evidence = {
            'source': 'tariff_template', 'tariff_version': snapshot['version'],
            'source_cell': route['source_cell'], 'group': route['group'],
            'carrier': route['carrier'], 'service': route['service'],
            'volume_weight_g': str(volume_g),
            'rate': {key: route[key] for key in ('fixed', 'per_g', 'step_g')},
        }
        if route.get('volume_divisor_g'):
            evidence['volume_divisor_g'] = str(route['volume_divisor_g'])
        if agency_fee > 0:
            evidence['agency_fee_rub'] = str(agency_fee)
            evidence['carrier_shipping_rub'] = str(money(Decimal(route['fixed']) + Decimal(route['per_g']) * grams))
        limits = _route_limits_summary(route, policy)
        if limits:
            evidence['limits'] = limits
        if route.get('battery_note'):
            evidence['battery_note'] = route['battery_note']
        if route.get('min_monthly_orders') is not None:
            evidence['min_monthly_orders'] = route['min_monthly_orders']
        evidence['channel_basis'] = 'template_mainland_channels'
        if route['group'] == 'Other' and route.get('liquid') is None:
            evidence['limitation'] = '模板缺少普通件完整准入限制；本结果为运费试算'
        result.candidates.append(Candidate(route['id'], route['name'], amount, currency, grams, minimum, evidence))
    return result
