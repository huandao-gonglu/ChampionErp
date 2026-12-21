"""同一草稿的所选 SKU 共用最低合计运费的可用发布仓库。"""
from copy import deepcopy
from decimal import Decimal
from erp_web.services.pricing_service import pricing_calculation_fingerprint


def common_warehouse(quotes):
    options = []
    for quote in quotes:
        costs = {}
        for candidate in quote.get('shipping_candidates', []):
            plan = candidate.get('fulfillment_plan') or {}
            warehouse = plan.get('publish_warehouse_id')
            if warehouse is None:
                continue
            amount = Decimal(candidate['amount_cny'])
            costs[warehouse] = min(costs.get(warehouse, amount), amount)
        options.append(costs)
    common = set.intersection(*(set(costs) for costs in options)) if options else set()
    return min(common, key=lambda warehouse: (sum(costs[warehouse] for costs in options), warehouse)) if common else None


def _apply_yandex_recalculation(
    results: list[dict],
    changed: list[tuple[int, list[dict]]],
    recalculated: list[dict],
) -> None:
    for (index, _), replacement in zip(changed, recalculated, strict=True):
        result = results[index]
        quotes = replacement.get('results') or []
        if len(quotes) != sum(q.get('platform') == 'yandex' for q in result.get('results', [])):
            # 重算缺失时不能沿用原仓报价，也不能令该草稿中断其他草稿的重算。
            results[index] = {
                **replacement, 'ok': False, 'results': [], 'targets': [],
                'error_code': replacement.get('error_code') or 'PRICING_RESULT_INVALID',
                'error': replacement.get('error') or '统一仓库重算未返回完整报价',
            }
            continue
        replacements = iter(quotes)
        result['results'] = [next(replacements) if quote.get('platform') == 'yandex' else quote
                             for quote in result.get('results', [])]
        result['targets'] = result['results']
        if result['results'] and result['results'][0].get('platform') == 'yandex':
            result.update({key: value for key, value in replacement.items()
                           if key not in ('ok', 'results', 'targets', 'input', 'errors', 'precheck_errors', 'exchange_rates')})
        result['ok'] = replacement.get('ok', False) and all(quote.get('ok') for quote in result['results'])
        result['errors'] = [error for quote in result['results'] for error in quote.get('errors', [])]
        result['precheck_errors'] = result['errors']
        if not replacement.get('ok'):
            result['error'] = replacement.get('error') or '统一仓库核价未完成'


def _finalize_yandex_group_metadata(entries, results, originals, warehouse_selection) -> None:
    for index, _, _ in entries:
        for quote in results[index].get('results', []):
            if quote.get('platform') != 'yandex':
                continue
            original = originals[(index, quote.get('target_key') or quote.get('site', ''))]
            evidence = quote.get('calculation_basis', {}).get('shipping_evidence', {})
            decision = evidence.setdefault('decision', {})
            original_decision = original.get('calculation_basis', {}).get('shipping_evidence', {}).get('decision', {})
            decision.update(deepcopy(original_decision), warehouse_selection=warehouse_selection)
            quote['shipping_candidates'] = original.get('shipping_candidates', [])
            quote['calculation_fingerprint'] = pricing_calculation_fingerprint(quote['calculation_basis'])
            for destination in quote.get('destination_results', []):
                destination['calculation_fingerprint'] = quote['calculation_fingerprint']
        if not results[index].get('results'):
            continue
        first = results[index]['results'][0]
        if first.get('platform') == 'yandex':
            results[index].update({key: first[key] for key in ('calculation_basis', 'calculation_fingerprint', 'shipping_candidates')})


def unify_yandex_warehouses_batch(session, groups):
    """跨多组（多草稿/多端点/多同卡组）共享目标仓合批重算 Yandex 统一仓库核价。"""
    prepared_groups = []
    by_warehouse: dict[object, list[tuple[int, int, dict]]] = {}

    for group_idx, (items, results) in enumerate(groups):
        entries = []
        for index, item in enumerate(items):
            targets = [target for target in item['input']['targets'] if target.get('platform') == 'yandex']
            if targets:
                quotes = [quote for quote in results[index].get('results', []) if quote.get('platform') == 'yandex']
                entries.append((index, targets, quotes))
        if not entries or any(not quotes or any(not quote.get('ok') for quote in quotes) for _, _, quotes in entries):
            prepared_groups.append(None)
            continue

        costs_by_entry = []
        for index, _, quotes in entries:
            sku_id = str(items[index].get('sku_id') or '')
            for quote in quotes:
                costs = {}
                for candidate in quote.get('shipping_candidates', []):
                    key = candidate.get('fulfillment_plan', {}).get('publish_warehouse_id')
                    if key is not None:
                        amount = Decimal(candidate['amount_cny'])
                        costs[key] = min(costs.get(key, amount), amount)
                costs_by_entry.append((sku_id, costs))
        costs_by_quote = [costs for _, costs in costs_by_entry]
        all_warehouses = sorted({key for costs in costs_by_quote for key in costs})
        warehouse = common_warehouse([quote for _, _, quotes in entries for quote in quotes])
        if warehouse is None:
            has_bundle = any(bool(items[index]['input'].get('bundle_basis')) for index, _, _ in entries)
            message = (
                '所选 SKU 没有共同可用的发布仓库，不能拆仓核价；若组合 SKU 与轻小件单品混放，建议拆草稿单独发布'
                if has_bundle
                else '所选 SKU 没有共同可用的发布仓库，不能拆仓核价'
            )
            failed_selection = {
                'basis': 'all_selected_skus_one_each',
                'warehouse_id': None,
                'quote_count': len(costs_by_quote),
                'warehouses': [
                    {
                        'warehouse_id': key,
                        'eligible_quote_count': sum(key in costs for costs in costs_by_quote),
                        'excluded_sku_ids': sorted({sku_id for sku_id, costs in costs_by_entry if key not in costs and sku_id}),
                        'total_cny': None,
                    }
                    for key in all_warehouses
                ],
            }
            for index, _, quotes in entries:
                for quote in quotes:
                    evidence = quote.get('calculation_basis', {}).get('shipping_evidence')
                    if isinstance(evidence, dict):
                        decision = evidence.setdefault('decision', {})
                        if isinstance(decision, dict):
                            decision['warehouse_selection'] = deepcopy(failed_selection)
                    quote.update(ok=False, errors=[*quote.get('errors', []), {'field': 'shipping', 'message': message}])
                results[index].update(ok=False, error=message, error_code='YANDEX_NO_COMMON_WAREHOUSE')
            prepared_groups.append(None)
            continue

        originals = {(index, quote.get('target_key') or quote.get('site', '')): deepcopy(quote)
                     for index, _, quotes in entries for quote in quotes}
        displaced_skus = []
        for sku_id, costs in costs_by_entry:
            if not costs or warehouse not in costs:
                continue
            preferred = min(costs, key=lambda key: (costs[key], key))
            if preferred != warehouse and costs[warehouse] > costs[preferred]:
                displaced_skus.append({
                    'sku_id': sku_id,
                    'preferred_warehouse_id': preferred,
                    'preferred_amount_cny': str(costs[preferred]),
                    'selected_amount_cny': str(costs[warehouse]),
                    'delta_cny': str(costs[warehouse] - costs[preferred]),
                })
        warehouse_selection = {
            'basis': 'all_selected_skus_one_each', 'warehouse_id': warehouse, 'quote_count': len(costs_by_quote),
            'warehouses': [{'warehouse_id': key, 'eligible_quote_count': sum(key in costs for costs in costs_by_quote),
                            'total_cny': str(sum(costs[key] for costs in costs_by_quote)) if all(key in costs for costs in costs_by_quote) else None}
                           for key in all_warehouses],
        }
        if displaced_skus:
            warehouse_selection['displaced_skus'] = displaced_skus

        changed = [(index, targets) for index, targets, quotes in entries
                   if any(quote.get('calculation_basis', {}).get('shipping_evidence', {}).get('fulfillment_plan', {}).get('publish_warehouse_id') != warehouse for quote in quotes)]
        prepared_groups.append({
            'entries': entries,
            'results': results,
            'originals': originals,
            'warehouse_selection': warehouse_selection,
            'changed': changed,
            'recalculated': [None] * len(changed),
        })
        if changed:
            bucket = by_warehouse.setdefault(warehouse, [])
            for pos, (index, targets) in enumerate(changed):
                bucket.append((group_idx, pos, {**items[index]['input'], 'targets': targets}))

    if by_warehouse:
        original_plans = session.shipping.yandex_plans
        try:
            for warehouse, tasks in by_warehouse.items():
                session.shipping.yandex_plans = [plan for plan in original_plans if plan['publish_warehouse_id'] == warehouse]
                recalculated = session.calculate_many([payload for _, _, payload in tasks])
                for (group_idx, pos, _), replacement in zip(tasks, recalculated, strict=True):
                    prepared_groups[group_idx]['recalculated'][pos] = replacement
        finally:
            session.shipping.yandex_plans = original_plans

    for meta in prepared_groups:
        if meta is None:
            continue
        if meta['changed']:
            _apply_yandex_recalculation(meta['results'], meta['changed'], meta['recalculated'])
        _finalize_yandex_group_metadata(meta['entries'], meta['results'], meta['originals'], meta['warehouse_selection'])

    return [results for _, results in groups]


def unify_yandex_warehouse(session, items, results):
    return unify_yandex_warehouses_batch(session, [(items, results)])[0]
