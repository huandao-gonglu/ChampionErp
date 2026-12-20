# -*- coding: utf-8 -*-
from __future__ import annotations

import calendar
import json
import math
import threading
import time
import urllib.request

from erp_web.services.external_request_manager import managed_urlopen
from copy import deepcopy
from typing import Any

from erp_web import app_config as app_config_runtime
from erp_web.context import get_context
from erp_web.db import ErpDatabase
from erp_web.services.mercadolibre_target_contract import (
    MERCADOLIBRE_FULLY_MANAGED_UNSUPPORTED,
    MERCADOLIBRE_SALES_TARGET_NOT_AUTHORIZED,
    mercadolibre_global_target_contract,
    mercadolibre_sales_target_selectors,
    mercadolibre_target_pricing_mode,
)
from erp_web.services import pricing_service
from erp_web.services.pricing_shipping import PricingShipping
from erp_web.services.pricing_commissions import PricingCommissions, create_yandex_commission_batch
from erp_web.services.yandex_commission_batch import CommissionBatchPending
from erp_web.services.listing_currency_service import (
    StoreCurrencyNotReadyError,
    require_store_listing_currency,
)
from erp_web.product_model import (
    mercadolibre_sales_condition_basis,
    normalize_mercadolibre_sites_to_sell,
)
from erp_web.marketplaces.publisher import PublishAdapterError
from .store_credentials import get_mercadolibre_access_token


def _pricing_exchange_rate_config(config: dict[str, Any] | None = None) -> dict[str, Any]:
    source_config = (
        config
        if isinstance(config, dict)
        else get_context().config.load_app_config()
    )
    pricing = source_config.get("pricing_defaults") if isinstance(source_config.get("pricing_defaults"), dict) else source_config
    cfg = pricing if isinstance(pricing, dict) else {}
    default_cfg = app_config_runtime.default_app_config()["pricing_defaults"]
    return {
        "api_url": str(cfg.get("exchange_rate_api_url") or default_cfg["exchange_rate_api_url"]).strip(),
        "timeout_seconds": max(1, min(120, int(pricing_service.number_value(cfg.get("exchange_rate_timeout_seconds"), 10)))),
        "cache_ttl_seconds": max(0, int(pricing_service.number_value(cfg.get("exchange_rate_cache_ttl_seconds"), 3600))),
    }


def _extract_usd_rates(payload: Any) -> dict[str, float]:
    rates: dict[str, float] = {}
    if isinstance(payload, list):
        for item in payload:
            if not isinstance(item, dict):
                continue
            quote = str(item.get("quote") or item.get("currency") or "").upper()
            rate = pricing_service.number_value(item.get("rate"))
            if quote and rate > 0:
                rates[quote] = rate
    elif isinstance(payload, dict):
        raw_rates = payload.get("rates")
        if isinstance(raw_rates, dict):
            rates.update({str(key).upper(): pricing_service.number_value(value) for key, value in raw_rates.items() if pricing_service.number_value(value) > 0})
        elif isinstance(payload.get("conversion_rates"), dict):
            raw_conversion_rates = payload.get("conversion_rates")
            rates.update({str(key).upper(): pricing_service.number_value(value) for key, value in raw_conversion_rates.items() if pricing_service.number_value(value) > 0})
        elif isinstance(payload.get("data"), list):
            rates.update(_extract_usd_rates(payload.get("data")))
        quote = str(payload.get("quote") or "").upper()
        rate = pricing_service.number_value(payload.get("rate"))
        if quote and rate > 0:
            rates[quote] = rate
    return rates


def _rates_section(rates: dict[str, float]) -> dict[str, Any] | None:
    """Build the result ``rates`` block from USD-quoted rates; None when unusable."""
    usd_cny = rates.get("CNY")
    mxn_usd = rates.get("MXN")
    rub_usd = rates.get("RUB")
    if not usd_cny or not mxn_usd:
        return None
    rub_cny = (float(rub_usd) / float(usd_cny)) if rub_usd and usd_cny else 0.0
    return {
        "usd_cny_rate": round(float(usd_cny), 6),
        "mxn_usd_rate": round(float(mxn_usd), 6),
        "rub_usd_rate": round(float(rub_usd or 0), 6),
        "rub_cny_rate": round(float(rub_cny), 6),
        "currency_usd_rates": {currency: round(float(rate), 6) for currency, rate in rates.items() if rate > 0},
    }


class ExchangeRateService:
    """Exchange rates with SQLite persistence (``exchange_rates`` table).

    Lookup order: in-memory hot cache → table snapshot within TTL → external
    API. Successful fetches are written through to the table (pair per
    currency, USD base), so每次核价用的汇率都可复盘; when the external API
    fails, the most recent table snapshot is returned flagged ``stale``.
    """

    def __init__(self, db: ErpDatabase) -> None:
        self._db = db
        self._lock = threading.Lock()
        self._fetch_lock = threading.Lock()
        self._cached_result: dict[str, Any] | None = None
        self._cached_at_ts: float = 0.0
        self._cached_url = ""

    @staticmethod
    def _pair(quote: str) -> str:
        return f"USD/{str(quote or '').upper()}"

    @staticmethod
    def _quote(pair: str) -> str:
        text = str(pair or "")
        return text.split("/", 1)[1] if "/" in text else text

    @staticmethod
    def _parse_fetched_at(value: str) -> float:
        try:
            return float(calendar.timegm(time.strptime(str(value or ""), "%Y-%m-%dT%H:%M:%SZ")))
        except (ValueError, OverflowError):
            return 0.0

    def _load_stored(self, api_url: str = "") -> tuple[dict[str, float], str]:
        stored = self._db.load_exchange_rates()
        if stored.get("source") and api_url and stored["source"] != api_url:
            return {}, ""
        rates = {self._quote(pair): rate for pair, rate in stored["rates"].items() if rate > 0}
        return rates, stored["fetched_at"]

    def _stored_result(self, *, stale: bool, error: str = "", api_url: str = "") -> dict[str, Any] | None:
        rates, fetched_at = self._load_stored(api_url)
        section = _rates_section(rates)
        if section is None:
            return None
        result: dict[str, Any] = {
            "ok": True,
            "source": "exchange_rates_table",
            "fetched_at": fetched_at,
            "cached": True,
            "rates": section,
        }
        if stale:
            result["stale"] = True
        if error:
            result["error"] = error
        return result

    @staticmethod
    def _public_source(api_url: str) -> str:
        return api_url.split("?", 1)[0].split("#", 1)[0]

    @classmethod
    def _sanitize_error(cls, api_url: str, exc: Exception) -> str:
        public_source = cls._public_source(api_url)
        text = str(exc).replace(api_url, public_source)
        if "?" in api_url:
            query = api_url.split("?", 1)[1].split("#", 1)[0]
            if query:
                text = text.replace(f"?{query}", "").replace(query, "***")
        return f"实时汇率获取失败：{text}"

    def _fetch_remote(self, api_url: str, timeout_seconds: int) -> dict[str, Any]:
        public_source = self._public_source(api_url)
        try:
            request = urllib.request.Request(
                api_url,
                headers={"Accept": "application/json", "User-Agent": "ChampionERP/1.0"},
            )
            with managed_urlopen(request, timeout=timeout_seconds, source=__name__) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except Exception as exc:
            return {"ok": False, "error": self._sanitize_error(api_url, exc), "source": public_source}
        rates = _extract_usd_rates(payload)
        section = _rates_section(rates)
        if section is None:
            return {
                "ok": False,
                "error": "实时汇率响应缺少 CNY 或 MXN 汇率。",
                "source": public_source,
                "raw": payload,
            }
        return {
            "ok": True,
            "source": public_source,
            "rates": section,
            "parsed_rates": rates,
            "raw": payload,
        }

    def probe_rates(self, api_url: str, timeout_seconds: int = 10) -> dict[str, Any]:
        """仅做实时连通性探测，不读取或改写缓存与持久化汇率表，也不回落旧表。"""
        url = str(api_url or "").strip()
        if not url:
            return {
                "ok": False,
                "channel": "exchange_rate",
                "error": "汇率 API URL 未配置，请在系统设置里填写。",
                "next_action": "请填写有效的汇率 API 地址后再试一次。",
                "source": "config",
            }
        timeout = max(1, min(120, int(pricing_service.number_value(timeout_seconds, 10))))
        fetched = self._fetch_remote(url, timeout)
        if not fetched.get("ok"):
            return {
                "ok": False,
                "channel": "exchange_rate",
                "error": str(fetched.get("error") or "汇率 API 测试失败"),
                "next_action": "请检查汇率 API URL、超时秒数，以及接口响应是否包含 CNY 和 MXN 汇率。",
                "source": fetched.get("source") or self._public_source(url),
            }
        rates = fetched["rates"]
        return {
            "ok": True,
            "channel": "exchange_rate",
            "message": f"汇率 API 测试成功：USD/CNY {rates.get('usd_cny_rate')}，MXN/USD {rates.get('mxn_usd_rate')}。",
            "next_action": "可以保存配置并在核价时使用实时汇率。",
            "source": fetched["source"],
            "rates": rates,
        }

    def get_rates(self, cfg: dict[str, Any], force_refresh: bool = False) -> dict[str, Any]:
        api_url = str(cfg.get("api_url") or "")
        public_source = self._public_source(api_url)
        ttl_seconds = float(cfg.get("cache_ttl_seconds") or 0)
        now = time.time()
        if not force_refresh and ttl_seconds > 0:
            with self._lock:
                if self._cached_result is not None and self._cached_url == api_url and now - self._cached_at_ts < ttl_seconds:
                    return {**deepcopy(self._cached_result), "cached": True}
        # 并发刷新单飞：同一 URL 仅发一次外部汇率请求，其余并发请求复用刷新结果。
        with self._fetch_lock:
            now = time.time()
            if not force_refresh and ttl_seconds > 0:
                with self._lock:
                    if self._cached_result is not None and self._cached_url == api_url and now - self._cached_at_ts < ttl_seconds:
                        return {**deepcopy(self._cached_result), "cached": True}
                # 启动 / 缓存 miss：先查表，fetched_at 在 TTL 内直接用。
                rates, fetched_at = self._load_stored(api_url)
                fetched_ts = self._parse_fetched_at(fetched_at)
                if rates and fetched_ts > 0 and now - fetched_ts < ttl_seconds:
                    stored_result = self._stored_result(stale=False, api_url=api_url)
                    if stored_result is not None:
                        with self._lock:
                            self._cached_result = deepcopy(stored_result)
                            self._cached_at_ts = fetched_ts
                            self._cached_url = api_url
                        return stored_result
            fetched = self._fetch_remote(api_url, cfg["timeout_seconds"])
            if not fetched.get("ok"):
                error = str(fetched.get("error") or "实时汇率获取失败")
                fallback = self._stored_result(stale=True, api_url=api_url, error=error)
                if fallback is not None:
                    return fallback
                failure: dict[str, Any] = {"ok": False, "error": error, "source": public_source}
                if "raw" in fetched:
                    failure["raw"] = fetched["raw"]
                return failure
            rates = fetched["parsed_rates"]
            section = fetched["rates"]
            payload = fetched["raw"]
            fetched_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now))
            result = {
                "ok": True,
                "source": public_source,
                "fetched_at": fetched_at,
                "cached": False,
                "rates": section,
                "raw": payload,
            }
            try:
                self._db.save_exchange_rates(
                    {self._pair(currency): float(rate) for currency, rate in rates.items() if rate > 0},
                    fetched_at, source=api_url,
                )
            except Exception:
                pass  # 表写失败不阻塞核价；内存缓存仍然生效。
            with self._lock:
                self._cached_result = deepcopy(result)
                self._cached_at_ts = now
                self._cached_url = api_url
            return result


def fetch_pricing_exchange_rates(force_refresh: bool = False, config: dict[str, Any] | None = None) -> dict[str, Any]:
    cfg = _pricing_exchange_rate_config(config)
    if not cfg["api_url"]:
        return {"ok": False, "error": "汇率 API URL 未配置，请在系统设置里填写。", "source": "config"}
    return get_context().exchange_rates.get_rates(cfg, bool(force_refresh))


def probe_pricing_exchange_rates(config: dict[str, Any] | None = None) -> dict[str, Any]:
    cfg = _pricing_exchange_rate_config(config)
    return get_context().exchange_rates.probe_rates(cfg["api_url"], cfg["timeout_seconds"])


class PricingSession:
    """本轮共享官方回执与渠道快照；佣金规则通过独立缓存复用后仍须核验。"""

    def __init__(self, *, receipt_cache=None) -> None:
        self.store_config = get_context().config.load_store_config()
        self.shipping = PricingShipping(get_context().paths.data_dir / "tariffs", self.store_config,
                                        snapshot_loader=get_context().tariffs.load,
                                        yandex_plans_loader=lambda: get_context().yandex_logistics.pricing_plans())
        self.yandex_commissions = create_yandex_commission_batch(self.store_config, receipt_cache=receipt_cache)
        self.commissions = PricingCommissions(self.store_config, ozon_category_loader=self.ozon_categories,
                                              yandex_quote=self.yandex_commissions.quote)
        self.shipping.commission_resolver = self.commissions
        self.exchange_rates: dict[str, Any] | None = None
        self.token_loaded = False
        self.token_error: str | None = None

    @classmethod
    def for_simulation(cls) -> "PricingSession":
        """只读批量试算会话：在短期 TTL 内复用同参数的 Yandex 官方费用回执，避免多轮试算撞外部请求上限。"""
        return cls(receipt_cache=get_context().pricing_cache.simulation_receipts)

    def ozon_categories(self) -> list[dict[str, Any]]:
        store = self.store_config.get("ozon") or {}
        return get_context().category_catalog.ozon_leaf_records(
            credentials=(str(store.get("client_id") or ""), str(store.get("api_key") or ""))
        )

    def rates(self, force_refresh: bool) -> dict[str, Any]:
        if self.exchange_rates is None:
            self.exchange_rates = fetch_pricing_exchange_rates(force_refresh)
        return self.exchange_rates

    def prepare_mercadolibre(self) -> None:
        if not self.token_loaded:
            self.token_loaded = True
            try:
                token = get_mercadolibre_access_token(self.store_config)
                self.store_config.setdefault("mercadolibre", {})["access_token"] = token
            except PublishAdapterError as exc:
                self.token_error = str(exc)
        if self.token_error is not None:
            raise ValueError(self.token_error)

    def calculate(self, input_data: dict[str, Any]) -> dict[str, Any]:
        return self.calculate_many([input_data])[0]

    def calculate_many(self, inputs: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """先收集整批缺少的费用，再按轮读取；已确认的 SKU 不重新执行。"""
        results: dict[int, dict[str, Any]] = {}
        pending = dict(enumerate(inputs))
        for round_index in range(17):
            for index, source in list(pending.items()):
                try:
                    results[index] = _calculate_price(source, self)
                    del pending[index]
                except CommissionBatchPending:
                    pass
            if not pending:
                break
            if round_index == 16:
                self.yandex_commissions.fail_pending("官方费用与售价在 16 轮批量核验内未收敛，请调整定价条件")
                for index, source in pending.items():
                    results[index] = _calculate_price(source, self)
                break
            self.yandex_commissions.flush()
        return [results[index] for index in range(len(inputs))]


def calculate_price(input_data: dict[str, Any]) -> dict[str, Any]:
    return PricingSession().calculate(input_data)


def _calculate_price(input_data: dict[str, Any], session: PricingSession) -> dict[str, Any]:
    source = deepcopy(input_data) if isinstance(input_data, dict) else {}
    raw_targets = source.get("targets")
    if not isinstance(raw_targets, list) or not raw_targets:
        return {"ok": False, "error": "核价必须指定至少一个发布目标。"}

    store_config = session.store_config
    normalized_targets: list[dict[str, Any]] = []
    for raw_target in raw_targets:
        target = dict(raw_target) if isinstance(raw_target, dict) else {}
        platform = str(target.get("platform") or "").strip().lower()
        platform_store = (
            store_config.get(platform)
            if isinstance(store_config.get(platform), dict)
            else {}
        )
        # 核价只读 ready 的店铺授权币种配置；不允许核价层产生远端副作用，
        # 也不允许注册表/国家/草稿历史值 fallback。
        try:
            state = require_store_listing_currency(platform, platform_store)
        except StoreCurrencyNotReadyError as exc:
            return {
                "ok": False,
                "error": exc.message,
                "error_code": exc.code,
                "platform": platform,
            }
        target["listing_currency"] = state["listing_currency"]
        target["currency_fingerprint"] = state["currency_fingerprint"]
        if platform == 'ozon':
            target['shipping_quote_mode'] = 'auto'
        if platform == 'yandex' and (target.get('shipping_quote_mode') or 'auto') != 'auto':
            return {'ok': False, 'error': 'Yandex 核价需要自动选择已配置的仓库物流方案，不能仅用手填运费确定发布仓库', 'results': []}
        if (
            platform == "mercadolibre"
            and str(target.get("site") or target.get("site_id") or "")
            .strip()
            .upper()
            == "CBT"
        ):
            listing_model = str(
                platform_store.get("listing_model") or ""
            ).strip()
            target["listing_model"] = listing_model
            sites_to_sell = normalize_mercadolibre_sites_to_sell(
                target.get("sites_to_sell")
                if isinstance(target.get("sites_to_sell"), list)
                else target.get("sitesToSell")
            )
            # price/net_proceeds 是本轮核价输出，不能作为新一轮核价输入或进入
            # 指纹；选择事实只由 marketplace operation 与授权 binding 决定。
            sites_to_sell = mercadolibre_sales_condition_basis(sites_to_sell)
            target["sites_to_sell"] = sites_to_sell
            _, target_issues = mercadolibre_global_target_contract(
                sites_to_sell,
                platform_store.get("marketplace_bindings"),
                listing_model=listing_model,
                require_user_products=(
                    listing_model
                    != "traditional_global_items"
                ),
                language=str(target.get("language") or "").strip(),
            )
            if target_issues:
                issue = target_issues[0]
                if issue["code"] == MERCADOLIBRE_SALES_TARGET_NOT_AUTHORIZED:
                    next_action = "前往授权页重新验证账号并读取已开通市场"
                elif issue["code"] == MERCADOLIBRE_FULLY_MANAGED_UNSUPPORTED:
                    next_action = (
                        "当前 CBT 卖家属于 Fully Managed，需接入 "
                        "global_net_proceeds 价格流程后才能核价"
                    )
                else:
                    next_action = "先在 CBT 草稿中选择已开通的销售国家与物流方式"
                return {
                    "ok": False,
                    "error": issue["message"],
                    "error_code": issue["code"],
                    "field": issue["field"],
                    "sales_target_options": (
                        mercadolibre_sales_target_selectors(
                            platform_store.get("marketplace_bindings"),
                            require_user_products=(
                                listing_model
                                != "traditional_global_items"
                            ),
                            listing_model=listing_model,
                            language=str(target.get("language") or "").strip(),
                        )
                    ),
                    "next_action": next_action,
                    "errors": [
                        {
                            **issue,
                            "next_action": next_action,
                        }
                    ],
                    "results": [],
                    "platform": platform,
                    "site": "CBT",
                }
            target["destination_pricing_modes"] = [
                {
                    "site_id": site_target["site_id"],
                    "logistic_type": site_target["logistic_type"],
                    "pricing_model": mercadolibre_target_pricing_mode(
                        site_target,
                        platform_store.get("marketplace_bindings"),
                    ),
                }
                for site_target in sites_to_sell
            ]
        normalized_targets.append(target)
    source["targets"] = normalized_targets

    if any(
        isinstance(target, dict) and target.get("platform") == "mercadolibre"
        for target in raw_targets
    ):
        try:
            session.prepare_mercadolibre()
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}

    has_manual_rates = source.get("usd_cny_rate") not in (None, "") and source.get("mxn_usd_rate") not in (None, "")
    exchange_mode = str(source.get("exchange_rate_mode") or ("manual" if has_manual_rates else "live")).strip().lower()
    overrides = source.get("exchange_rate_overrides") or {}
    rate_keys = ("usd_cny_rate", "mxn_usd_rate", "rub_cny_rate")
    if not isinstance(overrides, dict):
        return {"ok": False, "error": "手动汇率覆盖必须是对象。"}
    if any(key not in rate_keys or isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0 for key, value in overrides.items()):
        return {"ok": False, "error": "手动汇率必须是大于 0 的有效数值。"}
    exchange_rates: dict[str, Any] | None = None
    if exchange_mode != "manual" and not all(key in overrides for key in rate_keys):
        exchange_rates = session.rates(bool(source.get("force_exchange_rate_refresh")))
        if not exchange_rates.get("ok"):
            return {"ok": False, "error": exchange_rates.get("error") or "实时汇率获取失败", "exchange_rates": exchange_rates}
        rates = exchange_rates.get("rates") if isinstance(exchange_rates.get("rates"), dict) else {}
        source["usd_cny_rate"] = rates.get("usd_cny_rate")
        source["mxn_usd_rate"] = rates.get("mxn_usd_rate")
        source["rub_usd_rate"] = rates.get("rub_usd_rate")
        source["rub_cny_rate"] = rates.get("rub_cny_rate")
        source["currency_usd_rates"] = rates.get("currency_usd_rates")
        common = source.get("common") if isinstance(source.get("common"), dict) else None
        if common is not None:
            common["usd_cny_rate"] = source["usd_cny_rate"]
            common["mxn_usd_rate"] = source["mxn_usd_rate"]
            common["rub_usd_rate"] = source["rub_usd_rate"]
            common["rub_cny_rate"] = source["rub_cny_rate"]
            common["currency_usd_rates"] = source["currency_usd_rates"]
    if overrides:
        source.update(overrides)
        source["rub_usd_rate"] = float(source.get("rub_cny_rate") or 0) * float(source.get("usd_cny_rate") or 0)
        # 已有的其他币种仍沿用同一次 API 快照；三个可编辑币种按有效覆盖重建。
        source["currency_usd_rates"] = {**(source.get("currency_usd_rates") or {}),
            "CNY": source.get("usd_cny_rate"), "MXN": source.get("mxn_usd_rate"), "RUB": source["rub_usd_rate"]}
        if isinstance(source.get("common"), dict):
            source["common"].update({key: source[key] for key in (*rate_keys, "rub_usd_rate", "currency_usd_rates") if key in source})
    result = pricing_service.pricing_result(
        source,
        shipping_resolver=session.shipping,
        commission_resolver=session.commissions,
    )
    if exchange_rates:
        result["exchange_rates"] = deepcopy(exchange_rates)
        if overrides:
            result["exchange_rates"]["manual_overrides"] = overrides
        result["exchange_rate_mode"] = "live"
    else:
        result["exchange_rates"] = {
            "ok": True,
            "source": "manual",
            "rates": {
                "usd_cny_rate": source.get("usd_cny_rate"),
                "mxn_usd_rate": source.get("mxn_usd_rate"),
                "rub_usd_rate": source.get("rub_usd_rate"),
                "rub_cny_rate": source.get("rub_cny_rate"),
                "currency_usd_rates": source.get("currency_usd_rates") or {},
            },
        }
        result["exchange_rate_mode"] = "manual"
    return result


__all__ = [
    "ExchangeRateService",
    "PricingSession",
    "calculate_price",
    "fetch_pricing_exchange_rates",
    "probe_pricing_exchange_rates",
]
