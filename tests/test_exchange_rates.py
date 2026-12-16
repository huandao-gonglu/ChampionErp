from __future__ import annotations

import json

import pytest

from erp_web.context import get_context
from erp_web.runtime_units import pricing_runtime


def _service_cfg(ttl_seconds: int = 3600) -> dict:
    return {
        "api_url": "https://rates.example/api",
        "timeout_seconds": 5,
        "cache_ttl_seconds": ttl_seconds,
    }


class _FakeRatesResponse:
    def __init__(self, payload: dict) -> None:
        self._payload = payload

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        return False

    def read(self, size: int = -1) -> bytes:
        return json.dumps(self._payload).encode("utf-8")


def test_fetch_writes_exchange_rates_table_and_restart_reuses_db_within_ttl(monkeypatch) -> None:
    calls: list[str] = []

    def fake_urlopen(request, timeout):
        calls.append(request.full_url)
        return _FakeRatesResponse({"rates": {"CNY": 7.21, "MXN": 18.3, "RUB": 90.5}})

    monkeypatch.setattr(pricing_runtime.urllib.request, "urlopen", fake_urlopen)
    db = get_context().db

    first = get_context().exchange_rates.get_rates(_service_cfg(), force_refresh=False)

    assert first["ok"] is True
    assert first["cached"] is False
    assert first["rates"]["usd_cny_rate"] == 7.21
    stored = db.load_exchange_rates()
    assert stored["rates"]["USD/CNY"] == 7.21
    assert stored["rates"]["USD/MXN"] == 18.3
    assert stored["fetched_at"] == first["fetched_at"]

    # 新实例 = 重启后的空内存：TTL 内直接用表值，不再打外部 API。
    restarted = pricing_runtime.ExchangeRateService(db)
    second = restarted.get_rates(_service_cfg(), force_refresh=False)

    assert second["ok"] is True
    assert second["cached"] is True
    assert second["source"] == "exchange_rates_table"
    assert second["rates"]["usd_cny_rate"] == 7.21
    assert "stale" not in second
    assert len(calls) == 1


def test_fetch_failure_falls_back_to_latest_table_snapshot_marked_stale(monkeypatch) -> None:
    db = get_context().db
    db.save_exchange_rates({"USD/CNY": 7.0, "USD/MXN": 17.0, "USD/RUB": 80.0}, "2026-01-01T00:00:00Z")

    def failing_urlopen(request, timeout):
        raise RuntimeError("connection refused")

    monkeypatch.setattr(pricing_runtime.urllib.request, "urlopen", failing_urlopen)
    service = pricing_runtime.ExchangeRateService(db)

    result = service.get_rates(_service_cfg(), force_refresh=True)

    assert result["ok"] is True
    assert result["stale"] is True
    assert result["cached"] is True
    assert result["rates"]["usd_cny_rate"] == 7.0
    assert result["rates"]["mxn_usd_rate"] == 17.0
    assert result["rates"]["rub_cny_rate"] == round(80.0 / 7.0, 6)
    assert "实时汇率获取失败" in result["error"]


def test_fetch_failure_without_table_snapshot_reports_error(monkeypatch) -> None:
    def failing_urlopen(request, timeout):
        raise RuntimeError("connection refused")

    monkeypatch.setattr(pricing_runtime.urllib.request, "urlopen", failing_urlopen)
    service = pricing_runtime.ExchangeRateService(get_context().db)

    result = service.get_rates(_service_cfg(), force_refresh=True)

    assert result["ok"] is False
    assert "实时汇率获取失败" in result["error"]


def test_extract_usd_rates_supports_open_er_api_payload() -> None:
    rates = pricing_runtime._extract_usd_rates(
        {
            "result": "success",
            "base_code": "USD",
            "rates": {
                "CNY": 7.18,
                "MXN": 18.25,
                "RUB": 89.5,
            },
        }
    )

    assert rates == {"CNY": 7.18, "MXN": 18.25, "RUB": 89.5}


def test_extract_usd_rates_supports_conversion_rates_payload() -> None:
    rates = pricing_runtime._extract_usd_rates(
        {
            "result": "success",
            "base_code": "USD",
            "conversion_rates": {
                "CNY": 7.18,
                "MXN": 18.25,
                "RUB": 89.5,
            },
        }
    )

    assert rates == {"CNY": 7.18, "MXN": 18.25, "RUB": 89.5}


def test_live_batch_pricing_uses_fetched_rates_when_common_rates_are_empty(monkeypatch) -> None:
    # 此测试验证汇率流转；物流结果通过当前受信入口注入，不依赖已删除的内置表。
    monkeypatch.setattr(pricing_runtime, "get_mercadolibre_access_token", lambda config: "test")
    monkeypatch.setattr(pricing_runtime, "PricingShipping", lambda *_args, **_kwargs: lambda common, target: {
        "amount": "4", "currency": "USD", "billable_g": "300",
        "minimum_price_cny": "0", "evidence": {}, "candidates": [],
    })
    def fake_fetch_pricing_exchange_rates(force_refresh: bool = False):
        return {
            "ok": True,
            "source": "test://rates",
            "fetched_at": "2026-07-19T00:00:00Z",
            "cached": False,
            "rates": {
                "usd_cny_rate": 6.7892,
                "mxn_usd_rate": 17.521375,
                "rub_usd_rate": 77.999985,
                "rub_cny_rate": 11.489603,
                "currency_usd_rates": {
                    "USD": 1,
                    "CNY": 6.7892,
                    "MXN": 17.521375,
                    "CLP": 942.61,
                    "RUB": 77.999985,
                },
            },
        }

    monkeypatch.setattr(pricing_runtime, "fetch_pricing_exchange_rates", fake_fetch_pricing_exchange_rates)
    from tests.pricing_test_utils import official_commission
    monkeypatch.setattr(pricing_runtime, "PricingCommissions", lambda _config, **_kwargs: official_commission)

    # 发布币种唯一事实源是店铺授权配置：显式创建 ready 店铺配置后，
    # 各站点目标共用同一店铺币种（MXN）。
    from tests.runtime_test_utils import seed_store_currency

    seed_store_currency("mercadolibre", "MXN", identity={"user_id": "99", "access_token": "test-token"})

    result = pricing_runtime.calculate_price(
        {
            "exchange_rate_mode": "live",
            "common": {
                "purchase_cost": 94,
                "weight_kg": 0.3,
                "usd_cny_rate": "",
                "mxn_usd_rate": "",
                "rub_cny_rate": "",
            },
            "targets": [
                {"target_key": "mercadolibre:mlb", "platform": "mercadolibre", "site": "MLB", "commission_percent": 16, "target_margin_percent": 30},
                {"target_key": "mercadolibre:mlm", "platform": "mercadolibre", "site": "MLM", "commission_percent": 16, "target_margin_percent": 30},
                {"target_key": "mercadolibre:mlc", "platform": "mercadolibre", "site": "MLC", "commission_percent": 16, "target_margin_percent": 30},
            ],
        }
    )

    assert result["ok"] is True
    assert result["exchange_rate_mode"] == "live"
    assert result["exchange_rates"]["source"] == "test://rates"
    assert result["input"]["common"]["usd_cny_rate"] == 6.7892
    assert result["input"]["common"]["mxn_usd_rate"] == 17.521375
    assert [target["errors"] for target in result["results"]] == [[], [], []]
    assert [float(target["suggested_price"]["amount"]) > 0 for target in result["results"]] == [True, True, True]


@pytest.mark.parametrize(
    ("sites_to_sell", "bindings", "error_code", "expected_options"),
    [
        (
            [],
            [
                {
                    "site_id": "MLM",
                    "logistic_type": "remote",
                    "pricing_model": "price",
                }
            ],
            "MERCADOLIBRE_SITES_TO_SELL_REQUIRED",
            ["MLM:remote"],
        ),
        (
            [{"site_id": "MLM", "logistic_type": "drop_off"}],
            [
                {
                    "site_id": "MLM",
                    "logistic_type": "remote",
                    "pricing_model": "price",
                }
            ],
            "MERCADOLIBRE_SALES_TARGET_NOT_AUTHORIZED",
            ["MLM:remote"],
        ),
        (
            [{"site_id": "MLM", "logistic_type": "remote"}],
            [
                {
                    "site_id": "MLM",
                    "logistic_type": "remote",
                    "business_model": "standard",
                    "pricing_model": "price",
                },
                {
                    "site_id": "MLB",
                    "logistic_type": "remote",
                    "business_model": "CBT CN Fulfillment Managed",
                    "pricing_model": "price",
                },
            ],
            "MERCADOLIBRE_FULLY_MANAGED_UNSUPPORTED",
            [],
        ),
    ],
)
def test_cbt_pricing_blocks_invalid_sales_target_contract(
    sites_to_sell: list[dict[str, str]],
    bindings: list[dict[str, str]],
    error_code: str,
    expected_options: list[str],
) -> None:
    from tests.runtime_test_utils import seed_store_currency

    seed_store_currency(
        "mercadolibre",
        "USD",
        identity={
            "user_id": "99",
            "account_site_id": "CBT",
            "marketplace_bindings": bindings,
        },
    )

    result = pricing_runtime.calculate_price(
        {
            "exchange_rate_mode": "manual",
            "usd_cny_rate": 7,
            "mxn_usd_rate": 17,
            "common": {"purchase_cost": 100, "weight_kg": 0.5},
            "targets": [
                {
                    "platform": "mercadolibre",
                    "site": "CBT",
                    "sites_to_sell": sites_to_sell,
                }
            ],
        }
    )

    assert result["ok"] is False
    assert result["error_code"] == error_code
    assert result["field"]
    assert result["next_action"]
    assert result["sales_target_options"] == expected_options


def test_api_change_bypasses_both_memory_and_persisted_cache(monkeypatch):
    calls = []

    def response(request, timeout):
        calls.append(request.full_url)
        return _FakeRatesResponse({"rates": {"CNY": 7 if "first" in request.full_url else 8, "MXN": 18}})

    monkeypatch.setattr(pricing_runtime.urllib.request, "urlopen", response)
    db = get_context().db
    service = pricing_runtime.ExchangeRateService(db)
    first = {**_service_cfg(), "api_url": "https://first.example/rates"}
    second = {**first, "api_url": "https://second.example/rates"}
    assert service.get_rates(first)["rates"]["usd_cny_rate"] == 7
    assert service.get_rates(second)["rates"]["usd_cny_rate"] == 8
    restarted = pricing_runtime.ExchangeRateService(db)
    assert restarted.get_rates(first)["rates"]["usd_cny_rate"] == 7
    assert calls == [first["api_url"], second["api_url"], first["api_url"]]


def test_zero_cache_ttl_is_preserved():
    config = {"pricing_defaults": {"exchange_rate_cache_ttl_seconds": 0}}
    assert pricing_runtime._pricing_exchange_rate_config(config)["cache_ttl_seconds"] == 0


def test_public_rates_source_omits_admin_api_query(monkeypatch):
    def response(request, timeout):
        assert "private-key" in request.full_url
        return _FakeRatesResponse({"rates": {"CNY": 7, "MXN": 18}})
    monkeypatch.setattr(pricing_runtime.urllib.request, "urlopen", response)
    cfg = {**_service_cfg(), "api_url": "https://rates.example/api?key=private-key"}
    result = get_context().exchange_rates.get_rates(cfg)
    assert result["source"] == "https://rates.example/api"
    assert "private-key" not in json.dumps(result)


def test_probe_rates_fetches_live_without_mutating_cache_or_table(monkeypatch):
    calls = []

    def response(request, timeout):
        calls.append((request.full_url, timeout))
        if "broken.example" in request.full_url:
            raise OSError(f"{request.full_url} [Errno 61] Connection refused")
        if "saved.example" in request.full_url:
            return _FakeRatesResponse({"rates": {"CNY": 7.1, "MXN": 18.2}})
        return _FakeRatesResponse({"rates": {"CNY": 7.35, "MXN": 19.4}})

    monkeypatch.setattr(pricing_runtime.urllib.request, "urlopen", response)
    db = get_context().db
    service = pricing_runtime.ExchangeRateService(db)
    saved_cfg = {**_service_cfg(), "api_url": "https://saved.example/rates", "cache_ttl_seconds": 3600}
    assert service.get_rates(saved_cfg)["rates"]["usd_cny_rate"] == 7.1

    probed = service.probe_rates("https://candidate.example/rates?token=secret-123", timeout_seconds=15)
    assert probed["ok"] is True
    assert probed["source"] == "https://candidate.example/rates"
    assert probed["rates"]["usd_cny_rate"] == 7.35
    assert probed["rates"]["mxn_usd_rate"] == 19.4
    assert "secret-123" not in json.dumps(probed, ensure_ascii=False)
    assert calls[-1][0] == "https://candidate.example/rates?token=secret-123"
    assert 0 < calls[-1][1] <= 15

    # 探测不得改写持久表或内存缓存。
    stored = db.load_exchange_rates()
    assert stored["source"] == "https://saved.example/rates"
    assert stored["rates"]["USD/CNY"] == 7.1
    assert service.get_rates(saved_cfg)["cached"] is True
    assert len(calls) == 2

    # 探测失败不得静默回落旧表，且不泄漏 URL 查询凭据。
    failed = service.probe_rates("https://broken.example/rates?token=secret-456", timeout_seconds=8)
    assert failed["ok"] is False
    assert failed["source"] == "https://broken.example/rates"
    assert "Connection refused" in failed["error"]
    assert "secret-456" not in json.dumps(failed, ensure_ascii=False)
