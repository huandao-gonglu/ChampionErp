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


def yandex_shipping(package: Package, route: dict) -> tuple[Decimal, Decimal]:
    step = Decimal(route['step_g'])
    grams = (package.weight_g / step).to_integral_value(rounding=ROUND_CEILING) * step
    return money(Decimal(route['fixed']) + Decimal(route['per_g']) * grams), grams


def _exclude(result, route, reason, **facts):
    result.reject(reason)
    result.exclusions.append({'route_id': route['id'], 'route': route['name'], 'reason': reason, **facts})


def yandex_package_rates(content: dict, package: Package, result: QuoteResult, route_ids: set[str] | None = None):
    """按包装和运输属性筛选，返回待核对货值的渠道、卢布运费与计费克重。"""
    actual_g = package.weight_g.to_integral_value(rounding=ROUND_CEILING)
    policy = content['policies']['extra_small']
    for route in content['rules']:
        if route_ids is not None and route['id'] not in route_ids:
            result.reject('未配置可用合作仓与发布仓库')
            continue
        if package.liquid:
            _exclude(result, route, '模板没有液体准入规则，无法确认')
            continue
        if route['group'] == 'Extra Small' and (
            actual_g > Decimal(policy['max_g'])
            or extra_small_size_excess(package.edges, policy)
        ):
            _exclude(
                result, route, '不符合轻小件重量或尺寸', actual_g=str(actual_g),
                longest_cm=str(max(package.edges)), sum_cm=str(sum(package.edges)),
                limits={key: policy[key] for key in ('max_g', 'max_edge_cm', 'max_sum_cm')},
            )
            continue
        if package.battery and not route['battery']:
            _exclude(result, route, '渠道不允许电池')
            continue
        amount, grams = yandex_shipping(package, route)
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
    for route, amount, grams in yandex_package_rates(content, package, result, route_ids):
        minimum = Decimal(0)
        currency = 'RUB'
        # 仅货值准入需要售价；普通 Yandex 渠道的运费只取决于包装。
        # 在此逐渠道核价会放大官方佣金请求，最终选中渠道仍由核价引擎校验。
        if route['group'] == 'Extra Small':
            price = price_for_shipping(amount, currency, minimum)
            if price / cny_per_rub > Decimal(policy['price_max_rub']):
                _exclude(result, route, '售价超过轻小件货值上限', price_rub=str(price / cny_per_rub),
                         price_max_rub=policy['price_max_rub'])
                continue
        evidence = {
            'source': 'tariff_template', 'tariff_version': snapshot['version'],
            'source_cell': route['source_cell'], 'group': route['group'],
            'carrier': route['carrier'], 'service': route['service'],
            'volume_weight_g': '0',
            'rate': {key: route[key] for key in ('fixed', 'per_g', 'step_g')},
        }
        if route['group'] == 'Extra Small':
            evidence['limits'] = {key: policy[key] for key in ('max_g', 'max_edge_cm', 'max_sum_cm', 'price_max_rub')}
        evidence['channel_basis'] = 'template_mainland_channels'
        if route['group'] == 'Other':
            evidence['limitation'] = '模板缺少普通件完整准入限制；本结果为运费试算'
        result.candidates.append(Candidate(route['id'], route['name'], amount, currency, grams, minimum, evidence))
    return result
