"""核价基础组件测试：过期缓存、计算指纹与分段解析求解器。"""
from __future__ import annotations

from copy import deepcopy
from decimal import Decimal, ROUND_HALF_UP
from fractions import Fraction
import hashlib
from itertools import product
import json

import pytest

from erp_web.services.pricing_cache import ExpiringCache
from erp_web.services.pricing_service import (
    pricing_calculation_fingerprint,
    pricing_calculation_fingerprint_matches,
)
from erp_web.services.pricing_solver import PricingGoal, fraction


# -- 过期缓存 -----------------------------------------------------------------


def test_cache_is_bounded_expires_and_does_not_extend_on_reads():
    now = [0]
    cache = ExpiringCache(ttl=10, capacity=2, clock=lambda: now[0])
    source = {'rules': ['原值']}
    cache.put('a', source)
    source['rules'].append('外部修改')
    cache.put('b', {})
    cached = cache.get('a')
    cached['rules'].append('读取方修改')
    assert cache.get('a') == {'rules': ['原值']}
    cache.put('c', {})
    assert cache.get('b') is None
    now[0] = 9
    assert cache.get('a') is not None
    now[0] = 10
    assert cache.get('a') is None
    cache.discard('c')
    assert cache.get('c') is None


def test_latest_uses_creation_time_and_does_not_extend_expiry():
    now = [0]
    cache = ExpiringCache(ttl=10, capacity=3, clock=lambda: now[0])
    cache.put('old', {'draft_id': 'draft', 'prices': [1]})
    now[0] = 1
    cache.put('new', {'draft_id': 'draft', 'prices': [2]})
    cache.get('old')
    match = lambda entry: entry['draft_id'] == 'draft'
    key, value = cache.latest(match)
    assert key == 'new'
    value['prices'].append(3)
    assert cache.latest(match)[1]['prices'] == [2]
    now[0] = 10
    assert cache.latest(match)[0] == 'new'
    now[0] = 11
    assert cache.latest(match) is None


# -- 计算指纹 -----------------------------------------------------------------


def _fingerprint_basis():
    return {
        "listing_currency": "CNY", "cost_cny": "14", "battery": False,
        "commission_evidence": {
            "platform": "yandex", "endpoint": "/v2/tariffs/calculate",
            "amount": "19.82", "quoted_at": "2026-10-22T14:17:33Z",
            "request": {"parameters": {"campaignId": 123}, "offers": [{
                "categoryId": 456, "quantity": 1, "price": 82.58,
                "length": 18.0, "width": 18.0, "height": 2.0, "weight": 0.1,
            }]},
        },
    }


def _page_roundtrip(basis):
    # 浏览器 JSON.stringify 将整数值 Number 序列化为不带小数点的 JSON 数字。
    return json.loads(json.dumps(basis).replace('18.0', '18').replace('2.0', '2'))


def _legacy_fingerprint(basis):
    return hashlib.sha256(json.dumps(basis, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


@pytest.mark.parametrize("legacy", [False, True])
def test_quote_remains_verifiable_after_page_save(legacy):
    basis = _fingerprint_basis()
    before = deepcopy(basis)
    fingerprint = _legacy_fingerprint(basis) if legacy else pricing_calculation_fingerprint(basis)
    assert pricing_calculation_fingerprint_matches(basis, fingerprint)
    saved = _page_roundtrip(basis)
    assert pricing_calculation_fingerprint_matches(saved, fingerprint)
    assert basis == before
    assert type(saved["commission_evidence"]["request"]["offers"][0]["height"]) is int
    assert pricing_calculation_fingerprint(saved) == pricing_calculation_fingerprint(basis)


@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize("field,value", [("length", 18.001), ("weight", 0.101), ("price", 82.59), ("categoryId", 457)])
def test_real_changes_cannot_reuse_saved_fingerprint(legacy, field, value):
    basis = _fingerprint_basis()
    fingerprint = _legacy_fingerprint(basis) if legacy else pricing_calculation_fingerprint(basis)
    saved = _page_roundtrip(basis)
    saved["commission_evidence"]["request"]["offers"][0][field] = value
    assert not pricing_calculation_fingerprint_matches(saved, fingerprint)


def test_new_fingerprint_preserves_types_and_small_numeric_changes():
    assert pricing_calculation_fingerprint({"value": 18.0}) == pricing_calculation_fingerprint({"value": 18})
    for value in ("18", True, 18.000001):
        assert pricing_calculation_fingerprint({"value": value}) != pricing_calculation_fingerprint({"value": 18})
    assert pricing_calculation_fingerprint({"value": True}) != pricing_calculation_fingerprint({"value": 1})
    with pytest.raises(ValueError, match="非有限"):
        pricing_calculation_fingerprint({"value": float("nan")})


def test_legacy_recovery_is_limited_to_known_yandex_request():
    basis = _fingerprint_basis()
    basis["commission_evidence"]["platform"] = "ozon"
    fingerprint = _legacy_fingerprint(basis)
    assert pricing_calculation_fingerprint_matches(basis, fingerprint)
    assert not pricing_calculation_fingerprint_matches(_page_roundtrip(basis), fingerprint)
    assert not pricing_calculation_fingerprint_matches(basis, "v3:unknown")


# -- 分段解析求解器 -----------------------------------------------------------


def _solver_rule(**kwargs):
    return {"kind": "relative", "value": "27", "minimum": None, "maximum": None,
            "price_from": "0", "price_to": None, **kwargs}


def _solver_oracle(goal, tariff, stop=10000):
    for cents in range(1, stop + 1):
        price = Decimal(cents) / 100
        if price <= Decimal(tariff["price_from"]) or (tariff["price_to"] is not None and price >= Decimal(tariff["price_to"])):
            continue
        fee = price * Decimal(tariff["value"]) / 100 if tariff["kind"] == "relative" else Decimal(tariff["value"])
        if tariff["minimum"] is not None:
            fee = max(fee, Decimal(tariff["minimum"]))
        if tariff["maximum"] is not None:
            fee = min(fee, Decimal(tariff["maximum"]))
        fee = fee.quantize(Decimal(".01"), rounding=ROUND_HALF_UP)
        if Fraction(price) >= goal.floor and goal.retained * Fraction(price) - Fraction(fee) >= goal.required:
            return price
    return None


@pytest.mark.parametrize("mode,cost,floor,tariff", list(product(
    ["margin", "markup"], [".013", "1.001", "10.337"], ["0", "23.456"],
    [_solver_rule(), _solver_rule(value="0"), _solver_rule(kind="absolute", value="5.123"),
     _solver_rule(minimum="8.555"), _solver_rule(maximum="2.005"), _solver_rule(minimum="2.135", maximum="8.555"),
     _solver_rule(value="90", maximum="3.005"), _solver_rule(price_from="12.345", price_to="70")],
)))
def test_piecewise_solution_matches_cent_enumeration(mode, cost, floor, tariff):
    goal = PricingGoal(fraction(".67" if mode == "margin" else ".97"),
                       fraction(cost) * (fraction("1.3") if mode == "markup" else 1), fraction(floor))
    expected = _solver_oracle(goal, tariff)
    assert expected is not None
    assert goal.solve_rule(tariff) == expected


@pytest.mark.parametrize("retained,value,cost", [
    (".7", "70", ".001"), (".69", "70", ".001"),
    (".7", "69.9999999999", "107"),
])
def test_equal_or_nearly_equal_slopes_do_not_use_an_iteration_budget(retained, value, cost):
    goal = PricingGoal(fraction(retained), fraction(cost))
    result = goal.solve_rule(_solver_rule(value=value))
    if Decimal(cost) < 1:
        assert result == _solver_oracle(goal, _solver_rule(value=value))
    else:
        price = Fraction(result)
        fee = (result * Decimal(value) / 100).quantize(Decimal(".01"), rounding=ROUND_HALF_UP)
        assert goal.meets(price, fee)


def test_unknown_adjacent_tier_is_returned_for_official_verification():
    goal = PricingGoal(fraction(".7"), fraction("137"))
    assert goal.solve_rule(_solver_rule(value="10", price_to="200")) == Decimal("200")


def test_unattainable_goal_fails_without_an_unverified_price():
    with pytest.raises(ValueError, match="无法达到"):
        PricingGoal(fraction(".7"), fraction("107")).solve_rule(_solver_rule(value="80"))


def test_currency_conversion_does_not_round_an_exact_solution_up_one_cent():
    assert PricingGoal(fraction(".7"), Fraction(49, 7)).proportional_price(Fraction(0)) == Decimal("10")
