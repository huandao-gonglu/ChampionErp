"""1688 商品上架 AI 经营策略、二元清洗、批量模拟核价与写入安全综合验收。"""

from __future__ import annotations

import asyncio
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace

import pytest
from pydantic_ai.messages import ToolReturnPart, UserPromptPart
from pydantic_ai.models.function import FunctionModel

from erp_web.app_config import normalize_app_config
from erp_web.business_query_composition import build_business_data_catalog
from erp_web.context import AppContext, AppPaths, bind_context
from erp_web.db import ErpDatabase
from erp_web.facades.agent_capability_facade import build_global_chat_toolset
from erp_web.facades.ai_approval_facade import save_approval_mode_payload
from erp_web.facades.ai_sku_strategy_facade import save_sku_strategy_default_payload
from erp_web.product_model.sku_model import new_draft_sku_rows
from erp_web.runtime_units import bundle_pricing_simulation, draft_pricing
from erp_web.runtime_units.draft_pricing_capabilities import (
    BundleSimulationCapabilityScope,
    draft_bundle_pricing_simulate,
)
from erp_web.runtime_units.product_write_capabilities import (
    ProductWriteCapabilityScope,
    _bundle_sku_delete_approval_snapshot,
    draft_bundle_sku_delete,
    draft_bundle_sku_save_batch,
)
from erp_web.schemas.ai_sku_strategy import (
    AI_SKU_STRATEGY_MODES,
    AI_SKU_STRATEGY_TEMPLATE_VERSION,
    AiSkuStrategySelection,
    normalize_ai_sku_strategy_default,
    sku_strategy_instructions,
)
from erp_web.schemas.ai_tools import AiToolExecutionError
from erp_web.schemas.ai_trace import AiExecutionContext
from erp_web.schemas.bundle_simulation import (
    BundleSimulationCandidateResult,
    BundleSimulationQuoteResult,
    DraftBundlePricingSimulateRequest,
)
from erp_web.schemas.business_data import BundleSimulationDataParameters
from erp_web.schemas.draft_pricing import DraftPricingRequest
from erp_web.schemas.product_facts import DraftBundleSkuBatchSaveRequest, DraftBundleSkuDeleteRequest
from erp_web.services.bundle_simulation_data import draft_bundle_simulation_data
from erp_web.services.tool_approval import approval_binding_digest
from erp_web.stores.config_store import ConfigStore
from tests.ai_code_mode_helpers import business_returns, discovering_tools, python_call
from tests.test_native_agent_integration import CONVERSATION, body, service


def _make_context(root):
    paths = AppPaths.from_app_dir(root)
    return AppContext(paths=paths, db=ErpDatabase(paths.db_path))


def _seed_sponge_product(app: AppContext, *, with_second_draft: bool = True, platform: str = "yandex"):
    site = "global" if platform == "yandex" else ("ru" if platform == "ozon" else "cbt")
    lang = "ru-RU" if platform in {"yandex", "ozon"} else "es"
    product = {
        "product_id": "prod-sponge-1",
        "name": "清洁海绵",
        "source": {
            "title": "清洁海绵多件装",
            "source_platform": "1688",
            "source_url": "https://detail.1688.com/offer/999000111.html",
            "currency": "CNY",
            "skus": [
                {"id": "101", "name": "单块海绵"},
                {"id": "102", "name": "十片装擦布"},
            ],
            "image_pool": [],
        },
        "sku_items": [
            {
                "id": "sku-1",
                "name": "单块海绵",
                "options": {"规格": "单块"},
                "cost_cny": "2.0",
                "supplier_stock": "500",
                "package_dimensions": {"length_cm": "10", "width_cm": "6", "height_cm": "4", "weight_kg": "0.05"},
                "battery": False,
                "liquid": False,
                "active": True,
            },
            {
                "id": "sku-pack10",
                "name": "每包10张海绵擦",
                "options": {"规格": "10张/包"},
                "cost_cny": "8.0",
                "supplier_stock": "200",
                "package_dimensions": {"length_cm": "15", "width_cm": "10", "height_cm": "4", "weight_kg": "0.12"},
                "battery": False,
                "liquid": False,
                "active": True,
            },
            {
                "id": "sku-handle",
                "name": "清洁手柄",
                "options": {"规格": "手柄"},
                "cost_cny": "6.0",
                "supplier_stock": "200",
                "package_dimensions": {"length_cm": "25", "width_cm": "5", "height_cm": "4", "weight_kg": "0.18"},
                "battery": False,
                "liquid": False,
                "active": True,
            },
            {
                "id": "sku-head",
                "name": "替换刷头",
                "options": {"规格": "刷头"},
                "cost_cny": "3.0",
                "supplier_stock": "200",
                "package_dimensions": {"length_cm": "10", "width_cm": "6", "height_cm": "5", "weight_kg": "0.06"},
                "battery": False,
                "liquid": False,
                "active": True,
            },
            {
                "id": "sku-lowstock",
                "name": "限量款海绵",
                "options": {"规格": "限量"},
                "cost_cny": "2.0",
                "supplier_stock": "1",
                "package_dimensions": {"length_cm": "10", "width_cm": "6", "height_cm": "4", "weight_kg": "0.05"},
                "battery": False,
                "liquid": False,
                "active": True,
            },
        ],
        "drafts": {
            platform: {
                "draft_id": f"draft-{platform}-1",
                "platform": platform,
                "site": site,
                "language": lang,
                "title": "Губка для уборки",
                "category_id": "12345",
                "grouping": {"mode": "combined", "name": "Губка для уборки"},
                "target_sites": [{"platform": platform, "site": site, "language": lang, "category_id": "12345"}],
                "sku_items": [
                    {"sku_id": "sku-1", "selected": True, "sku": "S-1", "stock": "500"},
                    {"sku_id": "sku-pack10", "selected": True, "sku": "S-P10", "stock": "200"},
                    {"sku_id": "sku-handle", "selected": True, "sku": "S-H", "stock": "200"},
                    {"sku_id": "sku-head", "selected": True, "sku": "S-HD", "stock": "200"},
                    {"sku_id": "sku-lowstock", "selected": True, "sku": "S-LS", "stock": "1"},
                ],
            }
        },
    }
    if with_second_draft:
        product["drafts"]["ozon"] = {
            "draft_id": "draft-ozon-2",
            "platform": "ozon",
            "site": "ru",
            "language": "ru-RU",
            "title": "Губка Ozon",
            "category_id": "555",
            "grouping": {"mode": "combined", "name": "Губка Ozon"},
            "target_sites": [{"platform": "ozon", "site": "ru", "language": "ru-RU", "category_id": "555"}],
            "sku_items": [
                {"sku_id": "sku-1", "selected": True, "sku": "O-1", "stock": "500"},
            ],
        }
    saved = app.products.save_product(product)
    return saved, saved["drafts"][platform]


class _FakePricingSession:
    """确定性核价计算器：按 4.3 节清洁海绵件数呈现 7 件运费跳档特征，记录调用次数。"""

    def __init__(self, *, freight_by_units=None, freight_offset=0.0):
        self.freight_by_units = freight_by_units or {
            1: 18.0, 2: 19.0, 3: 20.0, 4: 21.0, 5: 22.0, 6: 23.0, 7: 35.0, 8: 37.0,
        }
        self.freight_offset = freight_offset
        self.calls: list[list[dict]] = []
        self.shipping = SimpleNamespace(yandex_plans=[{"publish_warehouse_id": "wh-1"}])

    def calculate_many(self, inputs: list[dict]) -> list[dict]:
        self.calls.append(deepcopy(inputs))
        outputs = []
        for item in inputs:
            units = int((item.get("bundle_basis") or {}).get("total_units") or 1)
            cost = float(item.get("cost_cny") or 0.0)
            weight = float(item.get("weight_kg") or 0.0)
            length = float(item.get("length_cm") or 0.0)
            width = float(item.get("width_cm") or 0.0)
            height = float(item.get("height_cm") or 0.0)
            # 模拟体积重跳档：> 3000 cm³ 时额外加收运费。
            vol_surcharge = 14.0 if (length * width * height) > 3000 else 0.0
            freight = self.freight_by_units.get(units, 18.0 + units) + self.freight_offset + vol_surcharge
            # 模拟 4.3 示例的典型价格表（有固定成本加成）；同时保证成本越高售价越高。
            total_cost = cost + freight
            targets_out = []
            for target in item.get("targets") or []:
                t_key = target["target_key"]
                platform = target["platform"]
                site = target["site"]
                currency = "CNY" if platform != "mercadolibre" else "USD"
                # 固定售价公式（按总成本加成 + 稳定费用），确保与 draft_pricing_preview 同输入逐项一致。
                if units in self.freight_by_units and cost == 2.0 * units and vol_surcharge == 0.0 and self.freight_offset == 0.0:
                    demo_prices = {1: 30.0, 2: 34.0, 3: 39.0, 4: 44.0, 5: 49.0, 6: 54.0, 7: 72.0, 8: 79.0}
                    price = demo_prices[units]
                    profit = round(price - total_cost, 2)
                else:
                    price = round(total_cost * 1.45, 2)
                    profit = round(price - total_cost - round(weight * 2.0, 2), 2)
                margin = round((profit / price) * 100, 2) if price > 0 else 0.0
                wh_id = "wh-heavy" if weight > 0.35 else "wh-1"
                basis = {
                    "shipping_evidence": {
                        "route": "standard" if vol_surcharge == 0.0 else "oversize",
                        "fulfillment_plan": {"publish_warehouse_id": wh_id},
                        "decision": {"source": "fake"},
                    }
                }
                targets_out.append({
                    "ok": True,
                    "platform": platform,
                    "site": site,
                    "target_key": t_key,
                    "listing_currency": currency,
                    "currency_fingerprint": "cur-fp",
                    "calculation_fingerprint": f"calc-{units}-{price}-{freight}",
                    "calculation_basis": basis,
                    "applied_price": {"amount": f"{price:.2f}", "currency": currency},
                    "shipping_cost_cny": round(freight, 2),
                    "commission_cny": 0.0,
                    "payment_fee_cny": 0.0,
                    "other_fee_cny": 0.0,
                    "profit_cny": profit,
                    "margin_percent": margin,
                    "is_loss": profit < 0,
                    "errors": [],
                    "shipping_candidates": [
                        {
                            "fulfillment_plan": {"publish_warehouse_id": wh_id},
                            "amount_cny": str(round(freight, 2)),
                        }
                    ],
                })
            outputs.append({
                "ok": True,
                "results": targets_out,
                "targets": targets_out,
                "errors": [],
                "exchange_rates": {},
            })
        return outputs


def test_strategy_and_approval_independence_and_account_isolation(tmp_path):
    """验收项 1 & 3：三档授权 × 四种策略完全独立；双账号默认策略重启后各自生效且不写 userAgents.md。"""
    app_a = _make_context(tmp_path / "account-a")
    app_b = _make_context(tmp_path / "account-b")
    try:
        # 新账号即使切到完全授权，默认经营策略仍为原样上架。
        with bind_context(app_a):
            token_a = app_a.approval_session.token
            save_approval_mode_payload({"mode": "full"}, approval_token=token_a)
            assert app_a.config.ai_tool_approval_mode() == "full"
            assert app_a.config.ai_sku_strategy_default() == {"mode": "as_is", "custom_note": ""}

            # 覆盖 3×4 全部组合互不干扰。
            for approval in ("ask", "auto", "full"):
                res_a, status_a = save_approval_mode_payload({"mode": approval}, approval_token=token_a)
                assert status_a == 200 and res_a["mode"] == approval
                for strategy in AI_SKU_STRATEGY_MODES:
                    note = "仅做 2～4 件装" if strategy == "custom" else ""
                    res_s, status_s = save_sku_strategy_default_payload({"mode": strategy, "custom_note": note})
                    assert status_s == 200 and res_s["mode"] == strategy
                    assert app_a.config.ai_tool_approval_mode() == approval

            save_sku_strategy_default_payload({"mode": "value_first"})
            # 普通设置保存不得覆盖默认策略偏好。
            cfg = app_a.config.load_app_config()
            cfg["ai_sku_strategy_default"] = {"mode": "profit_first", "custom_note": ""}
            app_a.config.save_app_config(cfg)
            assert app_a.config.ai_sku_strategy_default()["mode"] == "value_first"

        with bind_context(app_b):
            res_b, status_b = save_sku_strategy_default_payload({"mode": "custom", "custom_note": "优先原厂包装"})
            assert status_b == 200 and res_b["custom_note"] == "优先原厂包装"
            assert app_b.config.ai_tool_approval_mode() == "ask"
            assert not (app_b.paths.config_dir / "userAgents.md").exists()

        # 模拟重启：重新构造 ConfigStore 读取磁盘持久化值，双方隔离保留。
        reloaded_a = _make_context(tmp_path / "account-a")
        reloaded_b = _make_context(tmp_path / "account-b")
        try:
            assert reloaded_a.config.ai_sku_strategy_default() == {"mode": "value_first", "custom_note": ""}
            assert reloaded_b.config.ai_sku_strategy_default() == {"mode": "custom", "custom_note": "优先原厂包装"}
        finally:
            reloaded_a.close()
            reloaded_b.close()

        # 规范化保留既有默认策略，不因版本字段缺失而丢失。
        normalized = normalize_app_config({"ai_sku_strategy_default": {"mode": "profit_first"}})
        assert normalized["ai_sku_strategy_default"] == {"mode": "profit_first", "custom_note": ""}
    finally:
        app_a.close()
        app_b.close()


def test_strategy_persisted_on_message_and_preserved_across_deferred_and_fork(tmp_path):
    """验收项 2：策略随用户消息持久化，等待回答/切换默认策略后恢复仍沿用发起消息策略，分支与回看保留。"""
    app = _make_context(tmp_path)
    try:
        with bind_context(app):
            seen_instructions: list[str] = []
            seen_user_texts: list[str] = []
            step = {"count": 0}

            async def model(messages, info):
                seen_instructions.append(str(info.instructions or ""))
                for m in messages:
                    for p in m.parts:
                        if isinstance(p, UserPromptPart) and isinstance(p.content, str):
                            seen_user_texts.append(p.content)
                step["count"] += 1
                if step["count"] == 1:
                    from pydantic_ai.models.function import DeltaToolCall
                    yield {
                        0: DeltaToolCall(
                            name="request_user_input",
                            json_args=json.dumps({
                                "title": "确认购买范围",
                                "question": "海绵最大组合件数选多少？",
                                "options": ["最多 8 件"],
                            }),
                            tool_call_id="q-range",
                        )
                    }
                else:
                    yield "已按性价比优先完成整理。"

            ui = service(tmp_path, FunctionModel(stream_function=model))
            # 发起消息使用 value_first。
            raw = json.dumps({
                "id": CONVERSATION,
                "trigger": "submit-message",
                "messages": [{"id": "u-1", "role": "user", "parts": [{"type": "text", "text": "帮我整理海绵草稿"}]}],
                "sku_strategy": {"mode": "value_first", "template_version": "client-old"},
            }).encode("utf-8")
            asyncio.run(ui.prepare_run(raw).stream(lambda _: None))
            assert "性价比优先（value_first）" in seen_instructions[0]
            assert f"模板版本 {AI_SKU_STRATEGY_TEMPLATE_VERSION}" in seen_instructions[0]
            assert "帮我整理海绵草稿" in seen_user_texts

            # 等待用户回答期间修改账号默认策略为 profit_first。
            save_sku_strategy_default_payload({"mode": "profit_first"})

            # 提交问题卡片答复（answer_to），不应覆盖原任务的 value_first。
            answer_raw = json.dumps({
                "id": CONVERSATION,
                "answer_to": "q-range",
                "trigger": "submit-message",
                "messages": [{"id": "u-2", "role": "user", "parts": [{"type": "text", "text": "最多 8 件"}]}],
            }).encode("utf-8")
            asyncio.run(ui.prepare_run(answer_raw).stream(lambda _: None))
            assert "性价比优先（value_first）" in seen_instructions[-1]
            assert "利润优先（profit_first）" not in seen_instructions[-1]
            for text in (seen_instructions[0], seen_instructions[-1]):
                assert "起订倍数" in text and "补充装" in text
                assert "comparison_group" in text and "unsubmitted_sku_count" in text
                assert "未改、未试算和受阻" in text and "draft.pricing" in text

            # 历史回看与分支保留发起消息的策略 metadata。
            ui_dump = ui.dump_ui_messages(CONVERSATION)
            user_msgs = [m for m in ui_dump["messages"] if m["role"] == "user"]
            assert user_msgs[0]["metadata"]["sku_strategy"] == {
                "mode": "value_first",
                "template_version": AI_SKU_STRATEGY_TEMPLATE_VERSION,
                "custom_note": "",
            }
            assert "sku_strategy" not in user_msgs[1].get("metadata", {})
            assistant_id = [m for m in ui_dump["messages"] if m["role"] == "assistant"][-1]["id"]
            forked = ui.fork_conversation(CONVERSATION, assistant_id)
            forked_user = [m for m in forked["messages"] if m["role"] == "user"][0]
            assert forked_user["metadata"]["sku_strategy"]["mode"] == "value_first"
    finally:
        app.close()


def test_value_first_keeps_old_tasks_and_other_modes_separate():
    assert AI_SKU_STRATEGY_TEMPLATE_VERSION == "v3"
    current = sku_strategy_instructions({"mode": "value_first"})
    assert all(word in current for word in ("pack_multipliers", "quantity_steps", "review_smaller", "shipping_above_cost_ids"))
    v2 = sku_strategy_instructions({"mode": "value_first", "template_version": "v2"})
    assert "comparison_group" in v2 and "pack_multipliers" not in v2
    v1 = sku_strategy_instructions({"mode": "value_first", "template_version": "v1"})
    assert "模板版本 v1" in v1 and "保留平均单件售价最低" in v1
    assert "comparison_group" not in v1
    for mode in ("as_is", "profit_first", "custom"):
        assert "comparison_group" not in sku_strategy_instructions({"mode": mode})


def test_value_groups_separate_width_and_currency_and_ignore_unavailable_sizes():
    """相同计量单位的不同宽度独立比较，缺货低价档不作为基准。"""
    def candidate(cid, group, metres, amount, currency="CNY", available=True):
        return BundleSimulationCandidateResult(
            candidate_id=cid, name=cid, comparison_group=group,
            comparable_units=metres, comparable_unit_label="米", feasible=available,
            quotes=[BundleSimulationQuoteResult(
                target_key="yandex:global", currency=currency, feasible=available,
                total_price=amount, unit_price=amount / metres,
            )],
        )

    summaries = bundle_pricing_simulation._build_market_summaries(["yandex:global"], [
        candidate("short", "25mm", 5, 63.96),
        candidate("normal", "25mm", 10, 69.72),
        candidate("double", "25mm", 20, 98.33),
        candidate("missing", "25mm", 1, 1, available=False),
        candidate("wide", "35mm", 10, 73.23),
        candidate("other", "25mm", 20, 10, currency="USD"),
    ], {})
    by_group = {(s.comparison_group, s.currency): s for s in summaries}
    regular = by_group["25mm", "CNY"]
    assert regular.quantity_count == 3 and regular.excluded_count == 1
    assert regular.baseline_candidate_id == "short"
    assert regular.lowest_unit_price_candidate_id == "double"
    first, second = regular.quantity_steps
    assert (first.smaller_id, first.larger_id) == ("short", "normal")
    assert first.extra_price == 5.76 and first.extra_units == 5
    assert first.price_increase_percent == 9.01 and first.unit_saving_percent == 45.5
    assert first.review_smaller and not second.review_smaller
    assert not by_group["35mm", "CNY"].quantity_steps
    assert regular.extra_price == 34.37 and regular.extra_units == 15
    assert regular.unit_saving_percent == pytest.approx(61.57, abs=.01)
    assert by_group["35mm", "CNY"].unit_saving_percent is None
    assert by_group["25mm", "USD"].lowest_unit_price_candidate_id == "other"


def test_bundle_simulation_matches_official_pricing_handles_tier_jump_units_stock_and_staleness(tmp_path, monkeypatch):
    """验收项 6, 7, 9：4.3 海绵 1～8 件跳档、利润优先同分取少、多单位/互补套、缺货排除、临时跨档、与正式核价一致、零写入与过期判定。"""
    app = _make_context(tmp_path)
    try:
        with bind_context(app):
            product, draft = _seed_sponge_product(app, with_second_draft=False, platform="yandex")
            before_product = deepcopy(app.db.load_product_model(product["product_id"]))
            before_draft = deepcopy(app.db.load_draft_model(draft["draft_id"]))

            fake_session = _FakePricingSession()
            monkeypatch.setattr(bundle_pricing_simulation, "PricingSession", lambda: fake_session)
            monkeypatch.setattr(
                draft_pricing,
                "calculate_sku_prices",
                lambda payload: {
                    "ok": True,
                    "items": [
                        {"sku_id": item["sku_id"], "result": res}
                        for item, res in zip(
                            payload["items"],
                            fake_session.calculate_many([i["input"] for i in payload["items"]]),
                            strict=True,
                        )
                    ],
                },
            )
            # 为 Yandex 选仓提供确定性计划。
            monkeypatch.setattr(app.yandex_logistics, "plans", lambda: [{"publish_warehouse_id": "wh-1"}, {"publish_warehouse_id": "wh-heavy"}])
            monkeypatch.setattr(app.yandex_logistics, "configuration_fingerprint", lambda: "fp-wh-1")

            candidates = [
                {"candidate_id": f"sp-{n}", "name": f"海绵 {n} 件装", "sku_id": "sku-1"}
                if n == 1
                else {
                    "candidate_id": f"sp-{n}",
                    "name": f"海绵 {n} 件装",
                    "bundle_components": [{"sku_id": "sku-1", "quantity": n}],
                    "temp_package": {
                        "length_cm": {"low": 10.0, "suggested": 10.0, "high": 10.0},
                        "width_cm": {"low": 6.0, "suggested": 6.0, "high": 6.0},
                        "height_cm": {"low": float(4 * n), "suggested": float(4 * n), "high": float(4 * n)},
                        "basis": f"{n} 块海绵叠放",
                    },
                }
                for n in range(1, 9)
            ]
            # 补充：3包×10张按30张比较、互补手柄+刷头整套比较、缺货排除、临时跨档敏感候选。
            candidates.extend([
                {
                    "candidate_id": "wipes-3x10",
                    "name": "海绵擦3包(共30张)",
                    "bundle_components": [{"sku_id": "sku-pack10", "quantity": 3}],
                    "comparable_units": 30,
                    "comparable_unit_label": "张",
                },
                {
                    "candidate_id": "combo-tool",
                    "name": "手柄+刷头完整套装",
                    "bundle_components": [{"sku_id": "sku-handle", "quantity": 1}, {"sku_id": "sku-head", "quantity": 1}],
                    "comparable_units": 1,
                    "comparable_unit_label": "套",
                },
                {
                    "candidate_id": "oos-2",
                    "name": "限量2件套(缺货)",
                    "bundle_components": [{"sku_id": "sku-lowstock", "quantity": 2}],
                },
                {
                    "candidate_id": "sensitive-6",
                    "name": "海绵6件(尺寸跨档估算)",
                    "bundle_components": [{"sku_id": "sku-1", "quantity": 6}],
                    "temp_package": {
                        "length_cm": {"low": 10.0, "suggested": 20.0, "high": 25.0},
                        "width_cm": {"low": 10.0, "suggested": 15.0, "high": 20.0},
                        "height_cm": {"low": 10.0, "suggested": 10.0, "high": 12.0},
                        "basis": "宽区间测试体积重跨档",
                    },
                },
            ])

            sim_req = DraftBundlePricingSimulateRequest.model_validate({
                "draft_id": draft["draft_id"],
                "candidates": candidates,
            })
            sim_result = draft_bundle_pricing_simulate(
                sim_req,
                BundleSimulationCapabilityScope(products=app.products, simulations=app.bundle_simulations),
            )
            # 1) 零业务写入校验。
            assert app.db.load_product_model(product["product_id"]) == before_product
            assert app.db.load_draft_model(draft["draft_id"]) == before_draft

            by_cid = {c.candidate_id: c for c in sim_result.candidates}
            # 2) 缺货前置排除，且未发送远端请求。
            assert by_cid["oos-2"].feasible is False
            assert "库存不足" in by_cid["oos-2"].excluded_reason
            assert not any("oos-2" in str(item) for batch in fake_session.calls for item in batch)

            # 3) 4.3 示例：6 件装均价最低（9.00）；同类海绵中 1 件装单件利润最高（10.00 > 19/6）；互补套按 1 套独立计价。
            summaries = {row.comparable_unit_label: row for row in sim_result.market_summaries}
            assert set(summaries) == {"件", "张", "套"}
            summary = summaries["件"]
            assert by_cid["sp-6"].quotes[0].unit_price == 9.0
            assert by_cid["sp-7"].quotes[0].unit_price == pytest.approx(72.0 / 7, abs=0.001)
            assert by_cid["sp-8"].quotes[0].unit_price == pytest.approx(79.0 / 8, abs=0.001)
            assert by_cid["sp-1"].quotes[0].unit_profit_cny == 10.0
            assert by_cid["sp-6"].quotes[0].unit_profit_cny == pytest.approx(19.0 / 6, abs=0.001)
            assert summary.highest_unit_profit_candidate_id == "sp-1"
            assert summary.lowest_unit_price_candidate_id == "sp-6"
            assert summary.baseline_candidate_id == "sp-1"
            assert summary.quantity_count == 8
            assert (summary.extra_price, summary.extra_units, summary.unit_saving_percent) == (24, 5, 70)
            assert summaries["套"].highest_unit_profit_candidate_id == "combo-tool"
            assert summaries["套"].unit_saving_percent is None
            assert summaries["张"].lowest_unit_price_candidate_id == "wipes-3x10"
            assert sim_result.selected_sku_count == 5
            assert set(sim_result.unsubmitted_sku_ids) == {"sku-pack10", "sku-handle", "sku-head", "sku-lowstock"}
            sponge_only_req = DraftBundlePricingSimulateRequest.model_validate({
                "draft_id": draft["draft_id"],
                "candidates": candidates[:8],
            })
            sponge_only = draft_bundle_pricing_simulate(
                sponge_only_req,
                BundleSimulationCapabilityScope(products=app.products, simulations=app.bundle_simulations),
            )
            assert sponge_only.market_summaries[0].lowest_unit_price_candidate_id == "sp-6"
            assert sponge_only.market_summaries[0].highest_unit_profit_candidate_id == "sp-1"

            # 4) 3包×10张按 30 张算；互补套按 1 套算。
            assert by_cid["wipes-3x10"].comparable_units == 30.0
            assert by_cid["wipes-3x10"].comparable_unit_label == "张"
            assert by_cid["combo-tool"].comparable_units == 1.0
            assert by_cid["combo-tool"].comparable_unit_label == "套"

            # 5) 临时尺寸区间跨档判定（low <= 3000cm³ 走 standard，high > 3000cm³ 走 oversize）。
            assert by_cid["sensitive-6"].quotes[0].crosses_tier is True
            sensitive_only = draft_bundle_pricing_simulate(
                DraftBundlePricingSimulateRequest.model_validate({
                    "draft_id": draft["draft_id"],
                    "candidates": [candidates[0], candidates[5], candidates[-1]],
                }),
                BundleSimulationCapabilityScope(products=app.products, simulations=app.bundle_simulations),
            )
            assert "sensitive-6" in sensitive_only.market_summaries[0].ranking_sensitive_candidate_ids

            # 6) 共用 BusinessQuery 读取未过期记录，修改商品后自动标过期。
            from erp_web.schemas.business_data import DataReadRequest
            catalog = build_business_data_catalog(app)
            read_ok = catalog.read(DataReadRequest(resource="draft.bundle_simulations", params={"draft_id": draft["draft_id"]}))
            assert read_ok.data and len(read_ok.data) == 3
            read_first = catalog.read(DataReadRequest(resource="draft.bundle_simulations", params={"draft_id": draft["draft_id"], "simulation_id": sim_result.simulation_id}))
            assert read_first.data and len(read_first.data) == 10
            read_root = catalog.read(DataReadRequest(
                resource="draft.bundle_simulations",
                params={"draft_id": draft["draft_id"], "simulation_id": sim_result.simulation_id},
                path="$",
                fields=["has_simulation", "stale", "stale_reasons", "market_summaries", "selected_sku_count", "unsubmitted_sku_ids"],
            ))
            assert read_root.data["has_simulation"] is True
            assert read_root.data["stale"] is False
            assert read_root.data["market_summaries"] == [s.model_dump() for s in sim_result.market_summaries]
            assert read_root.data["selected_sku_count"] == 5
            assert read_root.data["unsubmitted_sku_ids"] == sim_result.unsubmitted_sku_ids

            # 7) 同输入逐字对齐正式 draft_pricing_preview（单品 sku-1）。
            app.products.update_draft_sku_selection(draft["draft_id"], ["sku-1"])
            official = draft_pricing.price_draft(
                DraftPricingRequest(draft_id=draft["draft_id"]),
                product_store=app.products,
                calculator=lambda payload: {
                    "ok": True,
                    "items": [
                        {"sku_id": item["sku_id"], "result": res}
                        for item, res in zip(
                            payload["items"],
                            fake_session.calculate_many([i["input"] for i in payload["items"]]),
                            strict=True,
                        )
                    ],
                },
            )
            official_q = official["items"][0]["result"]["results"][0]
            sim_q = by_cid["sp-1"].quotes[0]
            assert sim_q.total_price == float(official_q["applied_price"]["amount"])
            assert sim_q.shipping_cost_cny == official_q["shipping_cost_cny"]
            assert sim_q.order_profit_cny == official_q["profit_cny"]
            assert sim_q.margin_percent == official_q["margin_percent"]

            # 修改草稿后，历史试算记录自动标为过期。
            stale_view = draft_bundle_simulation_data(
                app, BundleSimulationDataParameters(draft_id=draft["draft_id"])
            )
            assert stale_view["stale"] is True
            assert "草稿已更新" in stale_view["stale_reasons"]
    finally:
        app.close()


def test_bundle_reuse_cross_draft_isolation_intermediate_state_and_restore(tmp_path):
    """验收项 10 & 11：无序等价复用、并发冲突中间状态拦阻、跨草稿不自动勾选、删除保护与恢复原样。"""
    app = _make_context(tmp_path)
    try:
        with bind_context(app):
            product, draft = _seed_sponge_product(app, with_second_draft=True, platform="yandex")
            initial_selection = [r["sku_id"] for r in draft["sku_items"] if r["selected"]]
            write_scope = ProductWriteCapabilityScope(products=app.products)
            exec_ctx = AiExecutionContext(
                task_run_id="r1",
                attempt_id="a1",
                deadline_at=datetime.now(timezone.utc) + timedelta(minutes=2),
                budget_profile="default",
            )

            # 1) 首次批量创建 1 个组合 SKU。
            first = draft_bundle_sku_save_batch(
                DraftBundleSkuBatchSaveRequest.model_validate({
                    "draft_id": draft["draft_id"],
                    "expected_product_updated_at": product["updated_at"],
                    "expected_draft_updated_at": draft["updated_at"],
                    "items": [
                        {
                            "name": "手柄+刷头套装",
                            "options": {"套装": "手柄+刷头"},
                            "bundle_components": [
                                {"sku_id": "sku-handle", "quantity": 1},
                                {"sku_id": "sku-head", "quantity": 1},
                            ],
                        }
                    ],
                }),
                write_scope,
                exec_ctx,
            )
            assert first.created_count == 1 and first.items[0].reused is False
            bundle_id = first.items[0].sku_id

            # 2) 重跑且子件顺序颠倒 -> 自动复用同一 sku_id，不新增重复行。
            second = draft_bundle_sku_save_batch(
                DraftBundleSkuBatchSaveRequest.model_validate({
                    "draft_id": draft["draft_id"],
                    "expected_product_updated_at": first.product_updated_at,
                    "expected_draft_updated_at": first.draft_updated_at,
                    "items": [
                        {
                            "name": "刷头+手柄(重跑)",
                            "options": {"套装": "手柄+刷头"},
                            "bundle_components": [
                                {"sku_id": "sku-head", "quantity": 1},
                                {"sku_id": "sku-handle", "quantity": 1},
                            ],
                        }
                    ],
                }),
                write_scope,
                exec_ctx,
            )
            assert second.created_count == 0
            assert second.items[0].reused is True
            assert second.items[0].sku_id == bundle_id

            # 3) 跨草稿隔离：新建草稿行时，组合 SKU 默认不勾选，普通启用 SKU 默认勾选。
            reloaded_product = app.db.load_product_model(product["product_id"], include_drafts=False)
            new_rows = new_draft_sku_rows(reloaded_product["sku_items"])
            row_map = {r["sku_id"]: r["selected"] for r in new_rows}
            assert row_map["sku-1"] is True
            assert row_map[bundle_id] is False

            # 4) 同批重复构成（顺序不同）整批拒绝。
            _, dup_err, dup_status = app.products.save_draft_bundle_skus({
                "draft_id": draft["draft_id"],
                "expected_product_updated_at": second.product_updated_at,
                "expected_draft_updated_at": second.draft_updated_at,
                "items": [
                    {"name": "A", "bundle_components": [{"sku_id": "sku-1", "quantity": 2}]},
                    {"name": "B", "bundle_components": [{"sku_id": "sku-1", "quantity": 2}]},
                ],
            })
            assert dup_status == 400 and dup_err["error_code"] == "BUNDLE_SKU_INVALID"

            # 5) 模拟保存组合成功、随后勾选更新因并发版本冲突失败 -> 409 DRAFT_CHANGED 不覆盖。
            _, conflict_err, conflict_status = app.products.update_draft_sku_selection(
                draft["draft_id"], [bundle_id], expected_draft_updated_at="stale-ts",
            )
            assert conflict_status == 409 and conflict_err["error_code"] == "DRAFT_CHANGED"
            # 当前草稿停留在原单件 + 新套装并存的中间状态，新套装无报价 -> 报价校验阻断。
            from erp_web.runtime_units.sku_publish_projection import sku_quote_errors
            cur_prod = app.db.load_product_model(product["product_id"], include_drafts=False)
            cur_draft = app.db.load_draft_model(draft["draft_id"])
            bundle_fact = next(r for r in cur_prod["sku_items"] if r["id"] == bundle_id)
            bundle_row = next(r for r in cur_draft["sku_items"] if r["sku_id"] == bundle_id)
            assert bundle_row["selected"] is True
            assert sku_quote_errors(bundle_fact, bundle_row, cur_draft, "yandex:global", product=cur_prod)

            # 6) 禁止删除原子 SKU。
            _, atom_err, atom_status = app.products.delete_draft_bundle_skus({
                "draft_id": draft["draft_id"],
                "expected_product_updated_at": second.product_updated_at,
                "expected_draft_updated_at": second.draft_updated_at,
                "sku_ids": ["sku-1"],
            })
            assert atom_status == 400 and atom_err["error_code"] == "BUNDLE_SKU_DELETE_FORBIDDEN"

            # 7) 若其他草稿已勾选该组合 SKU，拒绝从主档删除。
            app.products.update_draft_sku_selection("draft-ozon-2", ["sku-1", bundle_id])
            _, ref_err, ref_status = app.products.delete_draft_bundle_skus({
                "draft_id": draft["draft_id"],
                "expected_product_updated_at": second.product_updated_at,
                "expected_draft_updated_at": second.draft_updated_at,
                "sku_ids": [bundle_id],
            })
            assert ref_status == 409 and ref_err["error_code"] == "BUNDLE_SKU_REFERENCED_BY_OTHER_DRAFT"

            # 取消另一草稿的勾选后，测试审批拦截（auto 模式不得自动代批 high_impact 删除）与人工批准删除。
            app.products.update_draft_sku_selection("draft-ozon-2", ["sku-1"])
            del_req = DraftBundleSkuDeleteRequest(
                draft_id=draft["draft_id"],
                expected_product_updated_at=second.product_updated_at,
                expected_draft_updated_at=second.draft_updated_at,
                sku_ids=(bundle_id,),
            )
            snapshot = _bundle_sku_delete_approval_snapshot(del_req, write_scope)
            assert snapshot.approval_tier == "high_impact"
            auto_digest = approval_binding_digest(
                snapshot=snapshot,
                capability_name="draft_bundle_sku_delete",
                capability_version="1",
                operation_key="op-del",
                tool_call_id="tc-del",
                approval_revision=1,
            )
            with pytest.raises(AiToolExecutionError) as exc_info:
                draft_bundle_sku_delete(
                    del_req,
                    write_scope,
                    AiExecutionContext(
                        task_run_id="r1",
                        attempt_id="a1",
                        deadline_at=datetime.now(timezone.utc) + timedelta(minutes=2),
                        budget_profile="default",
                        approval_digest=auto_digest,
                        approval_revision=1,
                        idempotency_context={"operation_key": "op-del"},
                        business_scope={"tool_call_id": "tc-del", "approver": "local-user:auto-approval"},
                    ),
                )
            assert exc_info.value.code == "AUTO_APPROVAL_NOT_ALLOWED"

            # 人工批准后删除组合 SKU 并恢复原勾选快照。
            deleted = draft_bundle_sku_delete(
                del_req,
                write_scope,
                AiExecutionContext(
                    task_run_id="r1",
                    attempt_id="a1",
                    deadline_at=datetime.now(timezone.utc) + timedelta(minutes=2),
                    budget_profile="default",
                    approval_digest=auto_digest,
                    approval_revision=1,
                    idempotency_context={"operation_key": "op-del"},
                    business_scope={"tool_call_id": "tc-del", "approver": "local-user:manual"},
                ),
            )
            assert deleted.deleted_count == 1 and deleted.deleted_sku_ids == (bundle_id,)
            restored, rest_err, rest_status = app.products.update_draft_sku_selection(
                draft["draft_id"], initial_selection, expected_draft_updated_at=deleted.draft_updated_at,
            )
            assert rest_status == 200 and rest_err is None
            after_sel = [r["sku_id"] for r in app.db.load_draft_model(draft["draft_id"])["sku_items"] if r["selected"]]
            assert set(after_sel) == set(initial_selection)
    finally:
        app.close()


def test_controlled_e2e_cleaning_and_approval_counts(tmp_path):
    """验收项 4, 5, 12, 13：受控主对话二元清洗、待核实取消勾选、重复精简及 ask 模式审批次数。"""
    app = _make_context(tmp_path)
    try:
        with bind_context(app):
            product = app.products.save_product({
                "product_id": "prod-clean-e2e",
                "name": "清洗验收商品",
                "source": {"title": "清洗验收商品", "source_platform": "1688", "currency": "CNY", "image_pool": []},
                "sku_items": [
                    {"id": "s-custom", "name": "来图定制联系客服报价", "cost_cny": "10", "supplier_stock": "99", "active": True},
                    {"id": "s-gift", "name": "赠品勿拍", "cost_cny": "1", "supplier_stock": "99", "active": True},
                    {"id": "s-stock-custom", "name": "标准现货白色(另支持定制)", "cost_cny": "12", "supplier_stock": "50", "active": True,
                     "package_dimensions": {"length_cm": "10", "width_cm": "8", "height_cm": "5", "weight_kg": "0.2"}},
                    {"id": "s-dup-1", "name": "标准现货白色A", "cost_cny": "12", "supplier_stock": "50", "active": True,
                     "package_dimensions": {"length_cm": "10", "width_cm": "8", "height_cm": "5", "weight_kg": "0.2"}},
                    {"id": "s-color-blue", "name": "标准现货蓝色", "cost_cny": "12", "supplier_stock": "50", "active": True,
                     "package_dimensions": {"length_cm": "10", "width_cm": "8", "height_cm": "5", "weight_kg": "0.2"}},
                    {"id": "s-part", "name": "可直拍替换配件", "cost_cny": "5", "supplier_stock": "30", "active": True,
                     "package_dimensions": {"length_cm": "8", "width_cm": "6", "height_cm": "3", "weight_kg": "0.1"}},
                    {"id": "s-unclear", "name": "特殊款(拍前看详情)", "cost_cny": "10", "supplier_stock": "10", "active": True},
                ],
                "drafts": {
                    "yandex": {
                        "draft_id": "draft-clean-e2e",
                        "platform": "yandex",
                        "site": "global",
                        "language": "ru-RU",
                        "title": "Товар",
                        "category_id": "100",
                        "grouping": {"mode": "combined", "name": "Товар"},
                        "target_sites": [{"platform": "yandex", "site": "global", "language": "ru-RU", "category_id": "100"}],
                        "sku_items": [
                            {"sku_id": sid, "selected": True, "sku": f"C-{i}", "stock": "10"}
                            for i, sid in enumerate(("s-custom", "s-gift", "s-stock-custom", "s-dup-1", "s-color-blue", "s-part", "s-unclear"))
                        ],
                    }
                },
            })
            draft = product["drafts"]["yandex"]
            toolset = build_global_chat_toolset(app)

            # 在 ask 模式下，draft_sku_selection_update 和 draft_bundle_sku_save_batch 不弹审批。
            assert toolset.bindings["draft_sku_selection_update"].definition.approval_required is False
            assert toolset.bindings["draft_bundle_sku_save_batch"].definition.approval_required is False
            assert toolset.bindings["draft_package_estimates_confirm"].definition.approval_required is True
            assert toolset.bindings["draft_bundle_sku_delete"].definition.approval_required is True

            @discovering_tools("draft_sku_selection_update", "draft_bundle_sku_save_batch")
            async def model(messages, info):
                returns = business_returns(messages)
                if not any(p.tool_name == "draft_bundle_sku_save_batch" for p in returns):
                    yield {
                        0: python_call(
                            name="draft_bundle_sku_save_batch",
                            json_args=json.dumps({
                                "draft_id": draft["draft_id"],
                                "expected_product_updated_at": product["updated_at"],
                                "expected_draft_updated_at": draft["updated_at"],
                                "items": [{
                                    "name": "白+蓝 2件套",
                                    "options": {"套装": "白+蓝"},
                                    "bundle_components": [
                                        {"sku_id": "s-stock-custom", "quantity": 1},
                                        {"sku_id": "s-color-blue", "quantity": 1},
                                    ],
                                }],
                            }),
                            tool_call_id="b-save",
                        )
                    }
                elif not any(p.tool_name == "draft_sku_selection_update" for p in returns):
                    b_res = next(p.content for p in returns if p.tool_name == "draft_bundle_sku_save_batch")
                    yield {
                        0: python_call(
                            name="draft_sku_selection_update",
                            json_args=json.dumps({
                                "draft_id": draft["draft_id"],
                                "expected_draft_updated_at": b_res["draft_updated_at"],
                                "selected_sku_ids": ["s-stock-custom", "s-color-blue", "s-part", b_res["items"][0]["sku_id"]],
                            }),
                            tool_call_id="sel-save",
                        )
                    }
                else:
                    yield "已完成清洗（排除定制、赠品，待核实款已取消勾选，重复白色已精简）并保留蓝/白/配件及组合套装。"

            ui = service(tmp_path, FunctionModel(stream_function=model), toolset)
            app._agent_calls = ui.call_store
            asyncio.run(
                ui.prepare_run(
                    json.dumps({
                        "id": CONVERSATION,
                        "trigger": "submit-message",
                        "target_draft_ids": [draft["draft_id"]],
                        "sku_strategy": {"mode": "value_first"},
                        "messages": [{"id": "clean-1", "role": "user", "parts": [{"type": "text", "text": "清洗并整理草稿"}]}],
                    }).encode("utf-8")
                ).stream(lambda _: None)
            )
            # 无待审批挂起，原始商品 SKU 全部完整保留。
            assert ui.dump_ui_messages(CONVERSATION)["pending_tool_calls"] == []
            reloaded_product = app.db.load_product_model(product["product_id"], include_drafts=False)
            assert {r["id"] for r in reloaded_product["sku_items"]} >= {
                "s-custom", "s-gift", "s-stock-custom", "s-dup-1", "s-color-blue", "s-part", "s-unclear"
            }
            reloaded_draft = app.db.load_draft_model(draft["draft_id"])
            selected_ids = {r["sku_id"] for r in reloaded_draft["sku_items"] if r["selected"]}
            assert {"s-custom", "s-gift", "s-dup-1", "s-unclear"}.isdisjoint(selected_ids)
            assert {"s-stock-custom", "s-color-blue", "s-part"} <= selected_ids
    finally:
        app.close()


def test_profit_first_tie_break_and_prompt_comparison_basis_symmetry(tmp_path, monkeypatch):
    """profit_first 具备与 value_first 对称的 4.2 比较口径，且单件利润同分时取件数少者。"""
    for mode in AI_SKU_STRATEGY_MODES:
        base_text = sku_strategy_instructions({"mode": mode, "template_version": "v1"})
        assert "包装毛重小于原图净重" in base_text
        assert "不得在清洗阶段因此取消勾选" in base_text

    for mode in ("value_first", "profit_first"):
        text = sku_strategy_instructions({"mode": mode, "template_version": "v1"})
        assert "3包×10张按30张算" in text
        assert "每100ml/100g" in text
        assert "完整套比" in text
        assert "排除亏损、缺货、不可达" in text
        assert "co_publish_groups" in text
        assert "取消单件装须有可验证依据" in text
        assert "target_category_ids" in text
        assert "category_match" in text
        assert "product_sku_facts_update" in text
        assert "互补功能套装" in text
        assert "estimate_needs_review" in text
        assert "AI_EXTERNAL_REQUEST_BUDGET" in text
        assert "孤儿组合" in text
        assert "一次性汇总本任务修改过的全部草稿结果" in text

    app = _make_context(tmp_path)
    try:
        with bind_context(app):
            _product, draft = _seed_sponge_product(app, with_second_draft=False, platform="yandex")

            class _TieSession:
                shipping = SimpleNamespace(yandex_plans=[{"publish_warehouse_id": "wh-1"}])

                def calculate_many(self, inputs: list[dict]) -> list[dict]:
                    outputs = []
                    for item in inputs:
                        units = int((item.get("bundle_basis") or {}).get("total_units") or 1)
                        # 2 件装与 1 件装的单件利润严格相等（10.00 CNY/件）。
                        profit = 10.0 * units
                        price = 30.0 * units
                        t = item["targets"][0]
                        q = {
                            "ok": True,
                            "platform": t["platform"],
                            "site": t["site"],
                            "target_key": t["target_key"],
                            "listing_currency": "CNY",
                            "currency_fingerprint": "cur-fp",
                            "calculation_fingerprint": f"tie-{units}",
                            "calculation_basis": {
                                "shipping_evidence": {
                                    "route": "standard",
                                    "fulfillment_plan": {"publish_warehouse_id": "wh-1"},
                                    "decision": {"source": "fake"},
                                }
                            },
                            "applied_price": {"amount": f"{price:.2f}", "currency": "CNY"},
                            "shipping_cost_cny": 10.0,
                            "commission_cny": 0.0,
                            "payment_fee_cny": 0.0,
                            "other_fee_cny": 0.0,
                            "profit_cny": profit,
                            "margin_percent": round(profit / price * 100, 2),
                            "is_loss": False,
                            "errors": [],
                            "shipping_candidates": [
                                {"fulfillment_plan": {"publish_warehouse_id": "wh-1"}, "amount_cny": "10.0"}
                            ],
                        }
                        outputs.append({"ok": True, "results": [q], "targets": [q], "errors": [], "exchange_rates": {}})
                    return outputs

            monkeypatch.setattr(bundle_pricing_simulation, "PricingSession", lambda: _TieSession())
            monkeypatch.setattr(app.yandex_logistics, "plans", lambda: [{"publish_warehouse_id": "wh-1"}])
            # 故意将 2 件装排在 1 件装之前，验证不是靠输入顺序凑巧选出。
            result = draft_bundle_pricing_simulate(
                DraftBundlePricingSimulateRequest.model_validate({
                    "draft_id": draft["draft_id"],
                    "candidates": [
                        {
                            "candidate_id": "sp-2",
                            "name": "海绵2件装",
                            "bundle_components": [{"sku_id": "sku-1", "quantity": 2}],
                            "temp_package": {
                                "length_cm": {"low": 10.0, "suggested": 10.0, "high": 10.0},
                                "width_cm": {"low": 6.0, "suggested": 6.0, "high": 6.0},
                                "height_cm": {"low": 8.0, "suggested": 8.0, "high": 8.0},
                                "basis": "2块叠放",
                            },
                        },
                        {"candidate_id": "sp-1", "name": "海绵1件装", "sku_id": "sku-1"},
                    ],
                }),
                BundleSimulationCapabilityScope(products=app.products, simulations=app.bundle_simulations),
            )
            by_id = {c.candidate_id: c for c in result.candidates}
            assert by_id["sp-2"].quotes[0].unit_profit_cny == 10.0
            assert by_id["sp-1"].quotes[0].unit_profit_cny == 10.0
            assert result.market_summaries[0].highest_unit_profit_candidate_id == "sp-1"
    finally:
        app.close()


def test_virtual_bundle_and_yandex_co_publish_parity(tmp_path, monkeypatch):
    """虚拟组合与 Yandex 多规格同卡 co_publish_groups 试算与正式 draft_pricing 逐项一致。"""
    app = _make_context(tmp_path)
    try:
        with bind_context(app):
            product, draft = _seed_sponge_product(app, with_second_draft=False, platform="yandex")

            class _WarehouseSession:
                def __init__(self, *, disjoint: bool = False):
                    self.disjoint = disjoint
                    self.shipping = SimpleNamespace(
                        module=SimpleNamespace(ozon_discovery_ms=0.0),
                        yandex_plans=[
                            {"publish_warehouse_id": "wh-light"},
                            {"publish_warehouse_id": "wh-common"},
                            {"publish_warehouse_id": "wh-other"},
                        ]
                    )

                def _options_for(self, units: int) -> list[tuple[str, float]]:
                    if self.disjoint:
                        return [("wh-light", 15.0)] if units == 1 else [("wh-other", 30.0)]
                    if units == 1:
                        return [("wh-light", 15.0), ("wh-common", 22.0)]
                    return [("wh-common", 30.0)]

                def calculate_many(self, inputs: list[dict]) -> list[dict]:
                    allowed = {p["publish_warehouse_id"] for p in self.shipping.yandex_plans}
                    outputs = []
                    for item in inputs:
                        units = int((item.get("bundle_basis") or {}).get("total_units") or 1)
                        cost = float(item.get("cost_cny") or 0.0)
                        opts = self._options_for(units)
                        eligible = [(wh, amt) for wh, amt in opts if wh in allowed]
                        t = item["targets"][0]
                        if not eligible:
                            q = {
                                "ok": False,
                                "platform": t["platform"],
                                "site": t["site"],
                                "target_key": t["target_key"],
                                "errors": [{"field": "shipping", "message": "无可用仓"}],
                                "shipping_candidates": [],
                            }
                            outputs.append({"ok": False, "results": [q], "targets": [q], "errors": q["errors"], "exchange_rates": {}})
                            continue
                        wh_id, freight = min(eligible, key=lambda pair: (pair[1], pair[0]))
                        total_cost = cost + freight
                        price = round(total_cost * 1.4, 2)
                        profit = round(price - total_cost, 2)
                        margin = round(profit / price * 100, 2)
                        q = {
                            "ok": True,
                            "platform": t["platform"],
                            "site": t["site"],
                            "target_key": t["target_key"],
                            "listing_currency": "CNY",
                            "currency_fingerprint": "cur-fp",
                            "calculation_fingerprint": f"wh-{units}-{wh_id}-{price}",
                            "calculation_basis": {
                                "shipping_evidence": {
                                    "route": f"route-{wh_id}",
                                    "fulfillment_plan": {"publish_warehouse_id": wh_id},
                                    "decision": {"source": "fake"},
                                }
                            },
                            "applied_price": {"amount": f"{price:.2f}", "currency": "CNY"},
                            "shipping_cost_cny": freight,
                            "commission_cny": 0.0,
                            "payment_fee_cny": 0.0,
                            "other_fee_cny": 0.0,
                            "profit_cny": profit,
                            "margin_percent": margin,
                            "is_loss": False,
                            "errors": [],
                            "shipping_candidates": [
                                {"fulfillment_plan": {"publish_warehouse_id": wh}, "amount_cny": str(amt)}
                                for wh, amt in opts
                            ],
                        }
                        outputs.append({"ok": True, "results": [q], "targets": [q], "errors": [], "exchange_rates": {}})
                    return outputs

            wh_session = _WarehouseSession(disjoint=False)
            monkeypatch.setattr(bundle_pricing_simulation, "PricingSession", lambda: wh_session)
            monkeypatch.setattr(draft_pricing, "PricingSession", lambda: wh_session)
            monkeypatch.setattr(
                app.yandex_logistics,
                "plans",
                lambda: [
                    {"publish_warehouse_id": "wh-light"},
                    {"publish_warehouse_id": "wh-common"},
                    {"publish_warehouse_id": "wh-other"},
                ],
            )
            monkeypatch.setattr(app.yandex_logistics, "configuration_fingerprint", lambda: "fp-wh-multi")

            sim_res = draft_bundle_pricing_simulate(
                DraftBundlePricingSimulateRequest.model_validate({
                    "draft_id": draft["draft_id"],
                    "candidates": [
                        {"candidate_id": "single", "name": "单件", "sku_id": "sku-1"},
                        {
                            "candidate_id": "bundle-4",
                            "name": "4件装",
                            "bundle_components": [{"sku_id": "sku-1", "quantity": 4}],
                            "temp_package": {
                                "length_cm": {"low": 10.0, "suggested": 10.0, "high": 10.0},
                                "width_cm": {"low": 6.0, "suggested": 6.0, "high": 6.0},
                                "height_cm": {"low": 16.0, "suggested": 16.0, "high": 16.0},
                                "basis": "4块叠放",
                            },
                        },
                    ],
                    "co_publish_groups": [
                        {"group_id": "card-1", "name": "1+4同卡", "candidate_ids": ["single", "bundle-4"]}
                    ],
                }),
                BundleSimulationCapabilityScope(products=app.products, simulations=app.bundle_simulations),
            )
            # 单候选独立选仓：single 走便宜仓 wh-light（15元）。
            standalone = {c.candidate_id: c for c in sim_res.candidates}
            assert standalone["single"].quotes[0].warehouse_id == "wh-light"
            assert standalone["single"].quotes[0].shipping_cost_cny == 15.0

            # 同卡统一选仓：迫使 single 改走 wh-common（22元），记录 displaced_skus 差额 +7.0。
            assert len(sim_res.co_publish_groups) == 1
            grp = sim_res.co_publish_groups[0]
            assert grp.feasible is True
            assert grp.yandex_warehouse_id == "wh-common"
            assert len(grp.displaced_skus) == 1
            assert grp.displaced_skus[0].candidate_id == "single"
            assert grp.displaced_skus[0].preferred_warehouse_id == "wh-light"
            assert grp.displaced_skus[0].delta_cny == pytest.approx(7.0)
            grp_by_cid = {c.candidate_id: c for c in grp.candidates}
            assert grp_by_cid["single"].quotes[0].shipping_cost_cny == 22.0
            assert grp_by_cid["single"].quotes[0].warehouse_id == "wh-common"

            # 落地创建同构成组合 SKU（带相同包装尺寸），分别对单选虚拟组合、双选同卡执行正式核价并逐项对齐。
            saved_bundle = draft_bundle_sku_save_batch(
                DraftBundleSkuBatchSaveRequest.model_validate({
                    "draft_id": draft["draft_id"],
                    "expected_product_updated_at": product["updated_at"],
                    "expected_draft_updated_at": draft["updated_at"],
                    "items": [{
                        "name": "4件装",
                        "options": {"规格": "4件"},
                        "bundle_components": [{"sku_id": "sku-1", "quantity": 4}],
                    }],
                }),
                ProductWriteCapabilityScope(products=app.products),
                AiExecutionContext(
                    task_run_id="r-par",
                    attempt_id="a-par",
                    deadline_at=datetime.now(timezone.utc) + timedelta(minutes=2),
                    budget_profile="default",
                ),
            )
            bundle_id = saved_bundle.items[0].sku_id
            prod_model = app.db.load_product_model(product["product_id"])
            for sku in prod_model["sku_items"]:
                if sku["id"] == bundle_id:
                    sku["package_dimensions"] = {
                        "length_cm": "10",
                        "width_cm": "6",
                        "height_cm": "16",
                        "weight_kg": "0.2",
                    }
            app.products.save_product(prod_model)

            # 1) 虚拟组合单选正式核价对齐（走 price_drafts_batch + 真实 unify_yandex_warehouse）。
            from erp_web.schemas.draft_pricing import DraftPricingBatchPreviewRequest
            app.products.update_draft_sku_selection(draft["draft_id"], [bundle_id])
            official_bundle = draft_pricing.price_drafts_batch(
                DraftPricingBatchPreviewRequest(draft_ids=[draft["draft_id"]]),
                product_store=app.products,
                session_factory=lambda: wh_session,
            )
            ob_q = official_bundle["items"][0]["items"][0]["result"]["results"][0]
            sb_q = standalone["bundle-4"].quotes[0]
            assert sb_q.total_price == float(ob_q["applied_price"]["amount"])
            assert sb_q.shipping_cost_cny == ob_q["shipping_cost_cny"]
            assert sb_q.order_profit_cny == ob_q["profit_cny"]
            assert sb_q.margin_percent == ob_q["margin_percent"]
            assert sb_q.warehouse_id == ob_q["calculation_basis"]["shipping_evidence"]["fulfillment_plan"]["publish_warehouse_id"]

            # 2) 多规格同卡双选正式核价对齐。
            app.products.update_draft_sku_selection(draft["draft_id"], ["sku-1", bundle_id])
            official_pair = draft_pricing.price_drafts_batch(
                DraftPricingBatchPreviewRequest(draft_ids=[draft["draft_id"]]),
                product_store=app.products,
                session_factory=lambda: wh_session,
            )
            official_by_sku = {
                row["sku_id"]: row["result"]["results"][0]
                for row in official_pair["items"][0]["items"]
            }
            for cid, sid in (("single", "sku-1"), ("bundle-4", bundle_id)):
                gq = grp_by_cid[cid].quotes[0]
                oq = official_by_sku[sid]
                assert gq.total_price == float(oq["applied_price"]["amount"])
                assert gq.shipping_cost_cny == oq["shipping_cost_cny"]
                assert gq.order_profit_cny == oq["profit_cny"]
                assert gq.margin_percent == oq["margin_percent"]
                assert gq.warehouse_id == oq["calculation_basis"]["shipping_evidence"]["fulfillment_plan"]["publish_warehouse_id"]

            # 3) 无共同仓场景：co_publish_groups 返回 feasible=False 与明确错误。
            disjoint_session = _WarehouseSession(disjoint=True)
            monkeypatch.setattr(bundle_pricing_simulation, "PricingSession", lambda: disjoint_session)
            disjoint_res = draft_bundle_pricing_simulate(
                DraftBundlePricingSimulateRequest.model_validate({
                    "draft_id": draft["draft_id"],
                    "candidates": [
                        {"candidate_id": "single", "name": "单件", "sku_id": "sku-1"},
                        {
                            "candidate_id": "bundle-4",
                            "name": "4件装",
                            "bundle_components": [{"sku_id": "sku-1", "quantity": 4}],
                            "temp_package": {
                                "length_cm": {"low": 10.0, "suggested": 10.0, "high": 10.0},
                                "width_cm": {"low": 6.0, "suggested": 6.0, "high": 6.0},
                                "height_cm": {"low": 16.0, "suggested": 16.0, "high": 16.0},
                                "basis": "4块叠放",
                            },
                        },
                    ],
                    "co_publish_groups": [
                        {"group_id": "card-disjoint", "candidate_ids": ["single", "bundle-4"]}
                    ],
                }),
                BundleSimulationCapabilityScope(products=app.products, simulations=app.bundle_simulations),
            )
            assert disjoint_res.co_publish_groups[0].feasible is False
            assert "没有共同可用的发布仓库" in disjoint_res.co_publish_groups[0].excluded_reason
    finally:
        app.close()


def test_simulation_pricing_basis_staleness_ignores_request_overrides(tmp_path, monkeypatch):
    """请求级 common 覆盖不会导致新记录误标过期；修改持久化 draft.pricing 会正确触发过期。"""
    app = _make_context(tmp_path)
    try:
        with bind_context(app):
            _product, draft = _seed_sponge_product(app, with_second_draft=False, platform="yandex")
            monkeypatch.setattr(bundle_pricing_simulation, "PricingSession", lambda: _FakePricingSession())
            monkeypatch.setattr(app.yandex_logistics, "plans", lambda: [{"publish_warehouse_id": "wh-1"}])

            sim_res = draft_bundle_pricing_simulate(
                DraftBundlePricingSimulateRequest.model_validate({
                    "draft_id": draft["draft_id"],
                    "common": {"domestic_freight_cny": "6"},
                    "candidates": [{"candidate_id": "sp-1", "name": "单件", "sku_id": "sku-1"}],
                }),
                BundleSimulationCapabilityScope(products=app.products, simulations=app.bundle_simulations),
            )
            fresh = draft_bundle_simulation_data(
                app, BundleSimulationDataParameters(draft_id=draft["draft_id"], simulation_id=sim_res.simulation_id)
            )
            assert fresh["stale"] is False

            # 直接修改草稿 pricing 但保持 updated_at 不变，验证 pricing_basis_fingerprint 真实生效。
            stored_draft = app.db.load_draft_model(draft["draft_id"])
            stored_draft["pricing"] = {
                **(stored_draft.get("pricing") or {}),
                "common": {"domestic_freight_cny": "12"},
            }
            with app.db._connect() as conn:
                conn.execute(
                    "UPDATE platform_drafts SET draft_json = ? WHERE draft_id = ?",
                    (json.dumps(stored_draft, ensure_ascii=False), draft["draft_id"]),
                )
                conn.commit()
            stale = draft_bundle_simulation_data(
                app, BundleSimulationDataParameters(draft_id=draft["draft_id"], simulation_id=sim_res.simulation_id)
            )
            assert stale["stale"] is True
            assert "草稿核价条件已变化" in stale["stale_reasons"]
            assert "草稿已更新" not in stale["stale_reasons"]
    finally:
        app.close()


def test_mid_run_message_does_not_switch_active_strategy_and_omitted_uses_default(tmp_path):
    """客户端省略 sku_strategy 时由服务端补账号默认；运行中追加普通消息不切换当前 run 策略。"""
    app = _make_context(tmp_path)
    try:
        with bind_context(app):
            save_sku_strategy_default_payload({"mode": "profit_first"})
            seen_instructions: list[str] = []
            step = {"count": 0}
            ui_ref: dict[str, object] = {}

            from tests.test_native_agent_integration import binding, tools
            toolset = tools(binding("ping_state", lambda args, ctx: {"ok": True, "draft_id": args["draft_id"]}))

            async def model(messages, info):
                seen_instructions.append(str(info.instructions or ""))
                step["count"] += 1
                if step["count"] == 1:
                    from pydantic_ai.models.function import DeltaToolCall
                    from pydantic_ai.messages import ModelRequest
                    ui_inst = ui_ref["ui"]
                    # 在同一 run 的下一边界前写入一条带 value_first 的普通追加消息。
                    ui_inst.accept_input(
                        CONVERSATION,
                        "u-mid",
                        [ModelRequest(
                            parts=[UserPromptPart("补充：注意包装")],
                            metadata={
                                "web_input": True,
                                "sku_strategy": {"mode": "value_first", "template_version": "v1", "custom_note": ""},
                            },
                        )],
                        queued=False,
                    )
                    yield {
                        0: DeltaToolCall(
                            name="ping_state",
                            json_args=json.dumps({"draft_id": "d-1"}),
                            tool_call_id="tc-ping",
                        )
                    }
                else:
                    yield "已按原策略完成。"

            ui = service(tmp_path, FunctionModel(stream_function=model), toolset=toolset)
            ui.chat_service.app_config = app.config.load_app_config()
            ui_ref["ui"] = ui
            # 首条消息省略 sku_strategy -> 服务端自动应用 profit_first。
            raw_first = json.dumps({
                "id": CONVERSATION,
                "trigger": "submit-message",
                "messages": [{"id": "u-first", "role": "user", "parts": [{"type": "text", "text": "整理草稿"}]}],
            }).encode("utf-8")
            asyncio.run(ui.prepare_run(raw_first).stream(lambda _: None))
            assert len(seen_instructions) >= 2
            assert all("利润优先（profit_first）" in ins for ins in seen_instructions)
            assert all("性价比优先（value_first）" not in ins for ins in seen_instructions)
            dump = ui.dump_ui_messages(CONVERSATION)
            user_msgs = [m for m in dump["messages"] if m["role"] == "user"]
            assert len(user_msgs) == 2
            assert user_msgs[0]["metadata"]["sku_strategy"]["mode"] == "profit_first"
            # 被吸收进同一 run 的补充消息不写入冲突策略，避免续跑时篡改原任务策略。
            assert "sku_strategy" not in user_msgs[1].get("metadata", {})
    finally:
        app.close()


def test_simulation_temporary_category_override_and_unverified_net_weight_tolerance(tmp_path, monkeypatch):
    """无类目草稿支持 target_category_ids 只读试算；未核实采集净重不误杀试算，已核实净重仍严格拦截。"""
    from erp_web.services.capability_errors import BusinessCapabilityError

    app = _make_context(tmp_path)
    try:
        with bind_context(app):
            product, draft = _seed_sponge_product(app, with_second_draft=False, platform="yandex")
            # 1) 清空草稿类目，同时为 sku-1 写入未核实的采集假净重 0.8kg，为 sku-handle 写入已核实净重 0.82kg。
            stored_prod = app.db.load_product_model(product["product_id"])
            for sku in stored_prod["sku_items"]:
                if sku["id"] == "sku-1":
                    sku["product_dimensions"] = {"length_cm": "", "width_cm": "", "height_cm": "", "weight_kg": "0.8"}
                    sku["product_dimension_sources"] = {}
                elif sku["id"] == "sku-handle":
                    sku["product_dimensions"] = {"length_cm": "25", "width_cm": "5", "height_cm": "4", "weight_kg": "0.82"}
                    sku["product_dimension_sources"] = {
                        "weight_kg": {
                            "kind": "image",
                            "source_sku_id": "sku-handle",
                            "asset_id": "src-handle",
                            "value": 0.82,
                            "basis": "原图核实 820g",
                        }
                    }
            app.products.save_product(stored_prod)
            stored_draft = app.db.load_draft_model(draft["draft_id"])
            stored_draft["category_id"] = ""
            stored_draft["target_sites"][0]["category_id"] = ""
            app.db.upsert_draft_model(product["product_id"], "yandex", stored_draft)
            draft_before = deepcopy(app.db.load_draft_model(draft["draft_id"]))

            class _CategoryRequiringSession:
                shipping = SimpleNamespace(yandex_plans=[{"publish_warehouse_id": "wh-1"}])

                def __init__(self):
                    self.seen_categories: list[str] = []

                def calculate_many(self, inputs: list[dict]) -> list[dict]:
                    outputs = []
                    for item in inputs:
                        t = item["targets"][0]
                        cat = str(t.get("category_id") or "")
                        self.seen_categories.append(cat)
                        if not cat:
                            q = {
                                "ok": False,
                                "platform": t["platform"],
                                "site": t["site"],
                                "target_key": t["target_key"],
                                "errors": [{"field": "category_id", "message": "请先选择末级类目，再获取官方佣金"}],
                                "shipping_candidates": [],
                            }
                            outputs.append({"ok": False, "results": [q], "targets": [q], "errors": q["errors"], "exchange_rates": {}})
                            continue
                        q = {
                            "ok": True,
                            "platform": t["platform"],
                            "site": t["site"],
                            "target_key": t["target_key"],
                            "listing_currency": "CNY",
                            "currency_fingerprint": "cur-fp",
                            "calculation_fingerprint": f"cat-{cat}",
                            "calculation_basis": {
                                "shipping_evidence": {
                                    "route": "standard",
                                    "fulfillment_plan": {"publish_warehouse_id": "wh-1"},
                                    "decision": {"source": "fake"},
                                }
                            },
                            "applied_price": {"amount": "45.00", "currency": "CNY"},
                            "shipping_cost_cny": 18.0,
                            "commission_cny": 4.5,
                            "payment_fee_cny": 0.0,
                            "other_fee_cny": 0.0,
                            "profit_cny": 18.5,
                            "margin_percent": 41.11,
                            "is_loss": False,
                            "errors": [],
                            "shipping_candidates": [
                                {"fulfillment_plan": {"publish_warehouse_id": "wh-1"}, "amount_cny": "18.0"}
                            ],
                        }
                        outputs.append({"ok": True, "results": [q], "targets": [q], "errors": [], "exchange_rates": {}})
                    return outputs

            cat_session = _CategoryRequiringSession()
            monkeypatch.setattr(bundle_pricing_simulation, "PricingSession", lambda: cat_session)
            monkeypatch.setattr(app.yandex_logistics, "plans", lambda: [{"publish_warehouse_id": "wh-1"}])

            scope = BundleSimulationCapabilityScope(products=app.products, simulations=app.bundle_simulations)
            # 未传 target_category_ids 时报缺类目。
            missing_cat_res = draft_bundle_pricing_simulate(
                DraftBundlePricingSimulateRequest.model_validate({
                    "draft_id": draft["draft_id"],
                    "candidates": [{"candidate_id": "single-1", "name": "单件", "sku_id": "sku-1"}],
                }),
                scope,
            )
            assert missing_cat_res.feasible_count == 0
            assert "请先选择末级类目" in missing_cat_res.candidates[0].excluded_reason

            # 传入 target_category_ids + 测试未核实采集净重放行与已核实净重拦截。
            ok_res = draft_bundle_pricing_simulate(
                DraftBundlePricingSimulateRequest.model_validate({
                    "draft_id": draft["draft_id"],
                    "target_category_ids": {"yandex:global": "78752828"},
                    "candidates": [
                        {
                            "candidate_id": "unverified-2pack",
                            "name": "未核实净重2件装",
                            "bundle_components": [{"sku_id": "sku-1", "quantity": 2}],
                            "temp_package": {
                                "length_cm": {"low": 12.0, "suggested": 13.0, "high": 15.0},
                                "width_cm": {"low": 12.0, "suggested": 13.0, "high": 15.0},
                                "height_cm": {"low": 6.0, "suggested": 7.0, "high": 9.0},
                                "weight_kg": {"low": 0.415, "suggested": 0.45, "high": 0.55},
                                "basis": "原图味碟单件 115g，2件加包材约 0.45kg",
                            },
                        },
                        {
                            "candidate_id": "verified-2pack-bad",
                            "name": "已核实净重2件装(毛重过低)",
                            "bundle_components": [{"sku_id": "sku-handle", "quantity": 2}],
                            "temp_package": {
                                "length_cm": {"low": 26.0, "suggested": 27.0, "high": 29.0},
                                "width_cm": {"low": 11.0, "suggested": 12.0, "high": 14.0},
                                "height_cm": {"low": 5.0, "suggested": 6.0, "high": 8.0},
                                "weight_kg": {"low": 0.5, "suggested": 0.6, "high": 0.7},
                                "basis": "故意低于已核实净重 1.64kg",
                            },
                        },
                    ],
                }),
                scope,
            )
            assert ok_res.target_category_ids == {"yandex:global": "78752828"}
            assert "78752828" in cat_session.seen_categories
            by_cid = {c.candidate_id: c for c in ok_res.candidates}
            # 未核实采集净重不误杀，但明确附注提醒。
            assert by_cid["unverified-2pack"].feasible is True
            assert "未核实的采集净重" in by_cid["unverified-2pack"].package_basis
            # 已核实净重仍然严格拦截。
            assert by_cid["verified-2pack-bad"].feasible is False
            assert "临时包装毛重下限不合理" in by_cid["verified-2pack-bad"].excluded_reason
            # 草稿未被修改，且持久化试算记录立即可读、不误标过期。
            assert app.db.load_draft_model(draft["draft_id"]) == draft_before
            read_back = draft_bundle_simulation_data(
                app, BundleSimulationDataParameters(draft_id=draft["draft_id"], simulation_id=ok_res.simulation_id)
            )
            assert read_back["stale"] is False
            assert read_back["target_category_ids"] == {"yandex:global": "78752828"}

            # 超出本次目标范围的临时类目覆盖被拒绝。
            with pytest.raises(BusinessCapabilityError) as exc_info:
                draft_bundle_pricing_simulate(
                    DraftBundlePricingSimulateRequest.model_validate({
                        "draft_id": draft["draft_id"],
                        "target_category_ids": {"ozon:ru": "999"},
                        "candidates": [{"candidate_id": "single-1", "name": "单件", "sku_id": "sku-1"}],
                    }),
                    scope,
                )
            assert exc_info.value.code == "PRICING_TARGET_SCOPE_INVALID"
    finally:
        app.close()


def test_crosses_tier_distinguishes_same_route_spread_and_simulation_batches_requests(tmp_path, monkeypatch):
    """同渠道估算价差 >1% 时 crosses_tier=False、estimate_needs_review=True；高低端点合批、汇率单飞、试算佣金回执复用。"""
    import threading
    import time
    from erp_web.services.pricing_cache import ExpiringCache
    from erp_web.services.yandex_commission_batch import YandexCommissionBatch

    app = _make_context(tmp_path)
    try:
        with bind_context(app):
            _product, draft = _seed_sponge_product(app, with_second_draft=False, platform="yandex")

            class _SameRouteWeightSpreadSession:
                shipping = SimpleNamespace(yandex_plans=[{"publish_warehouse_id": "wh-1"}])

                def __init__(self):
                    self.calls: list[list[dict]] = []

                def calculate_many(self, inputs: list[dict]) -> list[dict]:
                    self.calls.append(deepcopy(inputs))
                    outputs = []
                    for item in inputs:
                        weight = float(item.get("weight_kg") or 0.0)
                        t = item["targets"][0]
                        # 同渠道、同仓库，仅按克计费导致 0.98kg 与 1.11kg 两端售价差约 4.7%（>1%）。
                        shipping_cny = round(18.0 + weight * 27.5, 2)
                        total_price = round(80.0 + shipping_cny * 1.2, 2)
                        profit = round(total_price - float(item.get("cost_cny") or 0.0) - shipping_cny, 2)
                        q = {
                            "ok": True,
                            "platform": t["platform"],
                            "site": t["site"],
                            "target_key": t["target_key"],
                            "listing_currency": "CNY",
                            "currency_fingerprint": "cur-fp",
                            "calculation_fingerprint": f"spread-{weight}",
                            "calculation_basis": {
                                "shipping_evidence": {
                                    "route": "China Land (Super Economy Other) GUOO (GTA)",
                                    "fulfillment_plan": {"publish_warehouse_id": "wh-1"},
                                    "decision": {"source": "fake"},
                                }
                            },
                            "applied_price": {"amount": f"{total_price:.2f}", "currency": "CNY"},
                            "shipping_cost_cny": shipping_cny,
                            "commission_cny": 0.0,
                            "payment_fee_cny": 0.0,
                            "other_fee_cny": 0.0,
                            "profit_cny": profit,
                            "margin_percent": round(profit / total_price * 100, 2),
                            "is_loss": False,
                            "errors": [],
                            "shipping_candidates": [
                                {"fulfillment_plan": {"publish_warehouse_id": "wh-1"}, "amount_cny": str(shipping_cny)}
                            ],
                        }
                        outputs.append({"ok": True, "results": [q], "targets": [q], "errors": [], "exchange_rates": {}})
                    return outputs

            spread_session = _SameRouteWeightSpreadSession()
            monkeypatch.setattr(bundle_pricing_simulation, "PricingSession", lambda: spread_session)
            monkeypatch.setattr(app.yandex_logistics, "plans", lambda: [{"publish_warehouse_id": "wh-1"}])

            res = draft_bundle_pricing_simulate(
                DraftBundlePricingSimulateRequest.model_validate({
                    "draft_id": draft["draft_id"],
                    "candidates": [
                        {
                            "candidate_id": "gloves-200",
                            "name": "200只装",
                            "bundle_components": [{"sku_id": "sku-1", "quantity": 2}],
                            "comparable_units": 200,
                            "comparable_unit_label": "只",
                            "temp_package": {
                                "length_cm": {"low": 26.0, "suggested": 27.0, "high": 29.0},
                                "width_cm": {"low": 14.0, "suggested": 15.0, "high": 17.0},
                                "height_cm": {"low": 18.0, "suggested": 19.0, "high": 21.0},
                                "weight_kg": {"low": 0.98, "suggested": 1.04, "high": 1.11},
                                "basis": "200只装估算区间",
                            },
                        },
                    ],
                }),
                BundleSimulationCapabilityScope(products=app.products, simulations=app.bundle_simulations),
            )
            # 1) 高低端点合并为单次 calculate_many 批查。
            assert len(spread_session.calls) == 1
            assert len(spread_session.calls[0]) == 2
            q = res.candidates[0].quotes[0]
            # 2) 同渠道同仓仅价差超 1%：不误报 crosses_tier，但标 estimate_needs_review=True。
            assert q.shipping_route == q.low_endpoint_route == "China Land (Super Economy Other) GUOO (GTA)"
            assert q.warehouse_id == q.low_endpoint_warehouse_id == "wh-1"
            assert q.crosses_tier is False
            assert q.estimate_needs_review is True
            assert q.estimate_check_status == "pending_review"
            assert "两端售价差" in q.estimate_check_reason

            # 3) 并发冷启动拉取汇率单飞：6 个线程同时 miss 只发 1 次远端请求。
            fetch_calls = {"count": 0}

            def fake_fetch(api_url: str, timeout_seconds: int):
                fetch_calls["count"] += 1
                time.sleep(0.05)
                return {
                    "ok": True,
                    "source": "open.er-api.com",
                    "rates": {"usd_cny_rate": 7.2, "mxn_usd_rate": 0.05},
                    "parsed_rates": {"CNY": 7.2, "MXN": 20.0, "RUB": 90.0},
                    "raw": {"rates": {"CNY": 7.2, "MXN": 20.0, "RUB": 90.0}},
                }

            monkeypatch.setattr(app.exchange_rates, "_fetch_remote", fake_fetch)
            cfg = {"api_url": "https://open.er-api.com/v6/latest/USD", "timeout_seconds": 5, "cache_ttl_seconds": 3600}
            barrier = threading.Barrier(6)
            results: list[dict] = []

            def worker():
                barrier.wait()
                results.append(app.exchange_rates.get_rates(cfg, force_refresh=False))

            threads = [threading.Thread(target=worker) for _ in range(6)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            assert len(results) == 6 and all(r.get("ok") for r in results)
            assert fetch_calls["count"] == 1

            # 4) 只读试算 receipt_cache 跨 session 复用同参数官方回执；普通核价（receipt_cache=None）不受影响。
            remote_reqs = {"count": 0}

            def fake_yandex_request(method, endpoint, token, payload):
                remote_reqs["count"] += 1
                return {
                    "result": {
                        "offers": [
                            {
                                "offer": offer,
                                "tariffs": [{"type": "FEE", "amount": 12.5, "currency": "CNY", "parameters": []}],
                            }
                            for offer in payload["offers"]
                        ]
                    }
                }

            store = {"api_token": "tok", "campaign_id": "123"}
            offer = {"categoryId": 100, "price": 100.0, "length": 10, "width": 10, "height": 10, "weight": 0.5}
            sim_cache = ExpiringCache(ttl=600, capacity=64)
            b1 = YandexCommissionBatch(store, fake_yandex_request, receipt_cache=sim_cache)
            assert b1.quote_one(offer, "CNY")["amount"] == 12.5
            assert remote_reqs["count"] == 1

            b2 = YandexCommissionBatch(store, fake_yandex_request, receipt_cache=sim_cache)
            assert b2.quote_one(offer, "CNY")["amount"] == 12.5
            assert remote_reqs["count"] == 1  # 命中试算回执缓存，0 次新增远端请求。

            b_official = YandexCommissionBatch(store, fake_yandex_request, receipt_cache=None)
            assert b_official.quote_one(offer, "CNY")["amount"] == 12.5
            assert remote_reqs["count"] == 2  # 正式核价未传入 receipt_cache，照常请求远端。
    finally:
        app.close()


def test_draft_bundle_pricing_simulate_batch_shares_single_session_and_unifies_co_publish_groups(tmp_path, monkeypatch):
    """跨草稿 draft_bundle_pricing_simulate_batch 共享单个 PricingSession 合批算价与统一选仓，并隔离单项失败。"""
    from erp_web.runtime_units import bundle_pricing_simulation
    from erp_web.runtime_units.draft_pricing_capabilities import (
        BundleSimulationCapabilityScope,
        draft_bundle_pricing_simulate_batch,
    )
    from erp_web.schemas.bundle_simulation import DraftBundlePricingSimulateBatchRequest

    app = _make_context(tmp_path)
    try:
        with bind_context(app):
            p1, d1 = _seed_sponge_product(app, with_second_draft=False, platform="yandex")
            # 复制出第二份独立商品和 Yandex 草稿用于跨草稿批量试算验证。
            p2 = deepcopy(p1)
            p2["product_id"] = "prod-sponge-batch-2"
            p2["drafts"]["yandex"]["draft_id"] = "draft-yandex-batch-2"
            p2["drafts"]["yandex"]["product_id"] = "prod-sponge-batch-2"
            p2["drafts"]["yandex"]["source_product_id"] = "prod-sponge-batch-2"
            app.products.save_product(p2)
            d2 = app.products.draft_record("draft-yandex-batch-2")

            class _BatchTrackingSession:
                created = 0

                def __init__(self):
                    type(self).created += 1
                    self.calls: list[list[dict]] = []
                    self.shipping = SimpleNamespace(
                        yandex_plans=[
                            {"publish_warehouse_id": "wh-a"},
                            {"publish_warehouse_id": "wh-b"},
                        ],
                        module=SimpleNamespace(ozon_discovery_ms=0.0),
                    )

                def calculate_many(self, inputs: list[dict]) -> list[dict]:
                    self.calls.append(list(inputs))
                    allowed = {p["publish_warehouse_id"] for p in self.shipping.yandex_plans}
                    outputs = []
                    for item in inputs:
                        weight = float(item.get("weight_kg") or 0.2)
                        # 轻件（<=0.25）最优在 wh-a；重件（>0.25）只能走 wh-b，触发 co_publish_groups 统一仓重算。
                        if weight <= 0.25:
                            cands = [
                                {"fulfillment_plan": {"publish_warehouse_id": "wh-a"}, "amount_cny": "10.0"},
                                {"fulfillment_plan": {"publish_warehouse_id": "wh-b"}, "amount_cny": "18.0"},
                            ]
                        else:
                            cands = [
                                {"fulfillment_plan": {"publish_warehouse_id": "wh-b"}, "amount_cny": "24.0"},
                            ]
                        elig = [c for c in cands if c["fulfillment_plan"]["publish_warehouse_id"] in allowed]
                        picked = min(elig, key=lambda c: float(c["amount_cny"]))
                        wh = picked["fulfillment_plan"]["publish_warehouse_id"]
                        ship = float(picked["amount_cny"])
                        cost = float(item.get("cost_cny") or 10.0)
                        total_price = round((cost + ship) / 0.7, 2)
                        profit = round(total_price * 0.2, 2)
                        q = {
                            "platform": "yandex",
                            "site": "global",
                            "target_key": "yandex:global",
                            "ok": True,
                            "listing_currency": "CNY",
                            "calculation_fingerprint": f"b-{wh}-{weight}",
                            "calculation_basis": {
                                "shipping_evidence": {
                                    "route": f"Route-{wh}",
                                    "fulfillment_plan": {"publish_warehouse_id": wh},
                                    "decision": {"source": "fake"},
                                }
                            },
                            "applied_price": {"amount": f"{total_price:.2f}", "currency": "CNY"},
                            "shipping_cost_cny": ship,
                            "commission_cny": 0.0,
                            "payment_fee_cny": 0.0,
                            "other_fee_cny": 0.0,
                            "profit_cny": profit,
                            "margin_percent": round(profit / total_price * 100, 2),
                            "is_loss": False,
                            "errors": [],
                            "shipping_candidates": cands,
                        }
                        outputs.append({"ok": True, "results": [q], "targets": [q], "errors": [], "exchange_rates": {}})
                    return outputs

            shared_sessions: list[_BatchTrackingSession] = []

            def _make_session():
                s = _BatchTrackingSession()
                shared_sessions.append(s)
                return s

            monkeypatch.setattr(bundle_pricing_simulation, "PricingSession", _make_session)
            monkeypatch.setattr(
                app.yandex_logistics,
                "plans",
                lambda: [{"publish_warehouse_id": "wh-a"}, {"publish_warehouse_id": "wh-b"}],
            )

            batch_res = draft_bundle_pricing_simulate_batch(
                DraftBundlePricingSimulateBatchRequest.model_validate({
                    "items": [
                        {
                            "draft_id": d1["draft_id"],
                            "candidates": [
                                {"candidate_id": "s1", "comparison_group": "海绵", "name": "单件", "sku_id": "sku-1", "comparable_units": 1},
                                {
                                    "candidate_id": "b2",
                                    "comparison_group": "海绵",
                                    "name": "两件装",
                                    "bundle_components": [{"sku_id": "sku-1", "quantity": 2}],
                                    "comparable_units": 2,
                                    "temp_package": {
                                        "length_cm": {"low": 10.0, "suggested": 10.0, "high": 10.0},
                                        "width_cm": {"low": 8.0, "suggested": 8.0, "high": 8.0},
                                        "height_cm": {"low": 6.0, "suggested": 6.0, "high": 6.0},
                                        "weight_kg": {"low": 0.4, "suggested": 0.4, "high": 0.4},
                                        "basis": "批量试算两件装",
                                    },
                                },
                            ],
                            "co_publish_groups": [{"group_id": "mix", "candidate_ids": ["s1", "b2"]}],
                        },
                        {
                            "draft_id": "d-not-found",
                            "candidates": [{"candidate_id": "x1", "name": "缺失草稿", "sku_id": "sku-1"}],
                        },
                        {
                            "draft_id": d2["draft_id"],
                            "candidates": [
                                {"candidate_id": "s1", "comparison_group": "海绵", "name": "单件", "sku_id": "sku-1", "comparable_units": 1},
                                {
                                    "candidate_id": "b2",
                                    "comparison_group": "海绵",
                                    "name": "两件装",
                                    "bundle_components": [{"sku_id": "sku-1", "quantity": 2}],
                                    "comparable_units": 2,
                                    "temp_package": {
                                        "length_cm": {"low": 10.0, "suggested": 10.0, "high": 10.0},
                                        "width_cm": {"low": 8.0, "suggested": 8.0, "high": 8.0},
                                        "height_cm": {"low": 6.0, "suggested": 6.0, "high": 6.0},
                                        "weight_kg": {"low": 0.4, "suggested": 0.4, "high": 0.4},
                                        "basis": "批量试算两件装",
                                    },
                                },
                            ],
                            "co_publish_groups": [{"group_id": "mix", "candidate_ids": ["s1", "b2"]}],
                        },
                    ],
                }),
                BundleSimulationCapabilityScope(products=app.products, simulations=app.bundle_simulations),
            )
            assert batch_res.total == 3
            assert batch_res.succeeded_count == 2
            assert batch_res.failed_count == 1
            assert batch_res.items[0].ok is True and batch_res.items[0].result is not None
            assert batch_res.items[1].ok is False and batch_res.items[1].error_code == "DRAFT_NOT_FOUND"
            assert batch_res.items[2].ok is True and batch_res.items[2].result is not None

            # 两份草稿共用 1 个 PricingSession，且总共只发 2 次 calculate_many：
            # 1 次跨草稿合并高低端点初算（2 草稿 × [s1, b2_high, b2_low] = 6 项）
            # + 1 次跨草稿合批 wh-b 统一仓重算（2 草稿高/低端轻件单品合并为 1 次批查，不会逐草稿发 1 项碎片请求）。
            assert len(shared_sessions) == 1
            assert len(shared_sessions[0].calls) == 2
            assert len(shared_sessions[0].calls[0]) == 6
            assert len(shared_sessions[0].calls[1]) == 4

            for idx in (0, 2):
                sim = batch_res.items[idx].result
                assert sim is not None
                assert sim.candidates_omitted is False
                assert sim.selected_sku_count == 5 and sim.unsubmitted_sku_count == 4
                assert {c.comparison_group for c in sim.candidates} == {"海绵"}
                # 单独试算时轻件走低价仓，同卡强制换仓后双件装才有均价优势。
                assert sim.market_summaries[0].lowest_unit_price_candidate_id == "s1"
                joint = sim.co_publish_groups[0].market_summaries[0]
                assert joint.comparison_group == "海绵"
                assert joint.lowest_unit_price_candidate_id == "b2"
                assert joint.extra_price == 11.43 and joint.extra_units == 1
                assert joint.quantity_steps[0].extra_price == 11.43
                assert sim.co_publish_groups[0].feasible is True
                assert sim.co_publish_groups[0].yandex_warehouse_id == "wh-b"
                assert len(sim.co_publish_groups[0].displaced_skus) == 1
                # 完整未裁剪记录（含 components、high_package、co_publish_groups[].candidates）仍持久化在 store。
                stored_records = app.bundle_simulations.list_for_draft(sim.draft_id)
                assert len(stored_records) >= 1
                stored_full = app.bundle_simulations.get(sim.draft_id, sim.simulation_id)
                assert stored_full is not None
                stored_payload = stored_full["payload"]
                assert len(stored_payload["unsubmitted_sku_ids"]) == sim.unsubmitted_sku_count
                assert stored_payload["co_publish_groups"][0]["market_summaries"][0] == joint.model_dump()
                assert len(stored_payload["candidates"][0]["components"]) >= 1
                assert stored_payload["candidates"][0]["high_package"]
                assert len(stored_payload["co_publish_groups"][0]["candidates"]) == 2

            # 在只够放下摘要和一部分候选的预算内，保留同卡组和市场结论。
            monkeypatch.setattr(bundle_pricing_simulation, "_BATCH_SIMULATION_SAFE_OUTPUT_BYTES", 3200)
            trimmed_res = draft_bundle_pricing_simulate_batch(
                DraftBundlePricingSimulateBatchRequest.model_validate({
                    "items": [
                        {
                            "draft_id": d1["draft_id"],
                            "candidates": [
                                {"candidate_id": "s1", "name": "单件", "sku_id": "sku-1", "comparable_units": 1},
                                {
                                    "candidate_id": "b2",
                                    "name": "两件装",
                                    "bundle_components": [{"sku_id": "sku-1", "quantity": 2}],
                                    "comparable_units": 2,
                                    "temp_package": {
                                        "length_cm": {"low": 10.0, "suggested": 10.0, "high": 10.0},
                                        "width_cm": {"low": 8.0, "suggested": 8.0, "high": 8.0},
                                        "height_cm": {"low": 6.0, "suggested": 6.0, "high": 6.0},
                                        "weight_kg": {"low": 0.4, "suggested": 0.4, "high": 0.4},
                                        "basis": "预算裁剪测试",
                                    },
                                },
                            ],
                            "co_publish_groups": [{"group_id": "mix", "candidate_ids": ["s1", "b2"]}],
                        },
                        {
                            "draft_id": d2["draft_id"],
                            "candidates": [
                                {"candidate_id": "s1", "name": "单件", "sku_id": "sku-1", "comparable_units": 1},
                            ],
                        },
                    ],
                }),
                BundleSimulationCapabilityScope(products=app.products, simulations=app.bundle_simulations),
            )
            assert trimmed_res.succeeded_count == 2
            assert len(trimmed_res.model_dump_json().encode()) <= 3200
            assert trimmed_res.detail_hint and "draft.bundle_simulations" in trimmed_res.detail_hint
            # 候选更多的 d1 优先省略 inline candidates，但摘要与同卡选仓结论完整保留。
            assert trimmed_res.items[0].result is not None
            assert trimmed_res.items[0].result.candidates_omitted is True
            assert trimmed_res.items[0].result.candidates == []
            assert trimmed_res.items[0].result.unsubmitted_sku_count == 4
            assert len(trimmed_res.items[0].result.market_summaries) == 1
            assert trimmed_res.items[0].result.co_publish_groups[0].yandex_warehouse_id == "wh-b"
            assert trimmed_res.items[0].result.quantity_steps_omitted
            assert not trimmed_res.items[0].result.market_summaries[0].quantity_steps
            # 进一步压低预算会省略市场汇总，但不能将 d2 原本就空的同卡组标为省略。
            smaller, hint = bundle_pricing_simulation._fit_batch_simulation_items_to_budget(
                trimmed_res.items, budget_bytes=1500,
            )
            assert smaller[0].result.co_publish_groups_omitted
            assert not smaller[1].result.co_publish_groups_omitted
            assert any(item.result.summary_omitted for item in smaller)
            assert bundle_pricing_simulation._batch_simulation_serialized_bytes(smaller, detail_hint=hint) <= 1500
            # store 中仍保有刚刚保存的完整未裁剪记录。
            latest_d1 = app.bundle_simulations.get(d1["draft_id"], trimmed_res.items[0].result.simulation_id)
            assert latest_d1 is not None
            assert len(latest_d1["payload"]["candidates"]) == 2
            assert latest_d1["payload"]["co_publish_groups"][0]["market_summaries"][0]["quantity_steps"]
    finally:
        app.close()


@pytest.fixture
def simulation_drafts(tmp_path, monkeypatch):
    """同一个测试商品派生多份独立草稿，不访问真实店铺。"""
    from contextlib import nullcontext

    app = _make_context(tmp_path)
    try:
        with bind_context(app):
            product, draft = _seed_sponge_product(app, with_second_draft=False)

            def load(draft_id):
                product_id = "product-" + draft_id
                return {
                    "product": {**product, "product_id": product_id},
                    "draft": {**draft, "draft_id": draft_id, "product_id": product_id, "source_product_id": product_id},
                }, None, 200

            monkeypatch.setattr(app.products, "load_draft_content", load)
            monkeypatch.setattr(app.products, "mutation_scope", lambda _: nullcontext())
            yield app, product
    finally:
        app.close()


def _simulation_batch(count):
    from erp_web.schemas.bundle_simulation import DraftBundlePricingSimulateBatchRequest

    return DraftBundlePricingSimulateBatchRequest.model_validate({"items": [
        {"draft_id": f"d{i}", "candidates": [{"candidate_id": "s1", "name": "单件", "sku_id": "sku-1"}]}
        for i in range(count)
    ]})


def test_pack_multipliers_compared_in_one_batch_with_stock_and_shipping(simulation_drafts):
    app, product = simulation_drafts
    before = deepcopy(product)
    session = _FakePricingSession()
    request = DraftBundlePricingSimulateRequest.model_validate({
        "draft_id": "d1",
        "candidates": [
            {"candidate_id": "p", "name": "原厂10张", "sku_id": "sku-pack10", "comparison_group": "海绵擦",
             "comparable_units": 10, "comparable_unit_label": "张", "pack_multipliers": [2, 4]},
            {"candidate_id": "a", "name": "海绵", "sku_id": "sku-1", "comparison_group": "单块"},
            {"candidate_id": "b", "name": "库存不足", "sku_id": "sku-lowstock", "comparison_group": "库存",
             "pack_multipliers": [2]},
        ],
        "co_publish_groups": [{"group_id": "pair", "candidate_ids": ["p", "p_x2"]}],
    })
    result = bundle_pricing_simulation.simulate_bundle_pricing(
        request, product_store=app.products, simulation_store=app.bundle_simulations, session_factory=lambda: session,
    )
    assert product == before and result.candidate_count == 6
    assert len(session.calls) == 1
    rows = {c.candidate_id: c for c in result.candidates}
    assert rows["p_x2"].comparable_units == 20 and rows["p_x4"].comparable_units == 40
    assert rows["p_x4"].cost_cny == 32 and rows["p_x4"].available_stock == 50
    assert rows["p_x4"].components[0].sku_id == "sku-pack10"
    assert rows["p_x4"].components[0].quantity == 4 and not rows["b_x2"].feasible
    assert result.co_publish_groups[0].candidate_ids == ["p", "p_x2"]
    groups = {g.comparison_group: g for g in result.market_summaries}
    assert groups["海绵擦"].quantity_count == 3
    assert groups["海绵擦"].quantity_steps[0].extra_units == 10
    assert not groups["海绵擦"].shipping_above_cost_ids
    assert groups["单块"].shipping_above_cost_ids == ["a"]
    assert groups["库存"].quantity_count == 1 and not groups["库存"].quantity_steps
    stored = app.bundle_simulations.get("d1", result.simulation_id)["payload"]
    assert stored["market_summaries"][0]["quantity_steps"] == [s.model_dump() for s in groups["海绵擦"].quantity_steps]


@pytest.mark.parametrize("multipliers", [[1], [2, 2], [2.5], [1001], list(range(2, 51))])
def test_pack_expansion_rejects_invalid_or_excess_candidates(multipliers):
    with pytest.raises(ValueError):
        DraftBundlePricingSimulateRequest.model_validate({
            "draft_id": "d1", "candidates": [
                {"candidate_id": "a", "name": "原包", "sku_id": "x", "comparison_group": "A",
                 "pack_multipliers": multipliers},
                {"candidate_id": "b", "name": "原包B", "sku_id": "y"},
            ],
        })


def test_pricing_failure_is_not_a_commercial_exclusion(simulation_drafts):
    from erp_web.services.capability_errors import BusinessCapabilityError

    app, _ = simulation_drafts

    class MixedSession(_FakePricingSession):
        def calculate_many(self, inputs):
            results = super().calculate_many(inputs)
            results[0] = {"ok": False, "error_code": "STORE_CURRENCY_UNRESOLVED", "error": "店铺币种未解析"}
            if len(inputs) > 1:
                results[1].update(ok=False)
                results[1]["results"][0].update(ok=False, errors=[{"message": "超重"}])
                results[2] = {"ok": False, "error": "实时汇率获取失败", "results": []}
            return results

    scope = dict(product_store=app.products, simulation_store=app.bundle_simulations, session_factory=MixedSession)
    request = _simulation_batch(4)
    result = bundle_pricing_simulation.simulate_bundle_pricing_batch(request, **scope)
    assert (result.succeeded_count, result.failed_count) == (2, 2)
    assert [i.ok for i in result.items] == [False, True, False, True]
    assert result.items[0].error_code == "STORE_CURRENCY_UNRESOLVED"
    assert result.items[0].error == "店铺币种未解析"
    assert result.items[1].result.excluded_count == 1
    assert result.items[2].error == "实时汇率获取失败"
    with pytest.raises(BusinessCapabilityError) as caught:
        bundle_pricing_simulation.simulate_bundle_pricing(request.items[0], **scope)
    assert caught.value.code == "STORE_CURRENCY_UNRESOLVED"
    assert [bool(app.bundle_simulations.get(f"d{i}")) for i in range(4)] == [False, True, False, True]


def test_batch_save_isolated_but_cancellation_stops_remaining_writes(simulation_drafts, monkeypatch):
    from pydantic_ai import CancellationToken, RunCancelled
    from erp_web.services.ai_run_cancellation import bind_cancellation_token

    app, _ = simulation_drafts
    token = CancellationToken()
    saved = []

    def save(**values):
        if values["draft_id"] == "d1":
            raise OSError("模拟写入失败")
        saved.append(values["draft_id"])
        if len(saved) == 1:
            token.cancel()

    monkeypatch.setattr(app.bundle_simulations, "save", save)
    scope = dict(product_store=app.products, simulation_store=app.bundle_simulations, session_factory=_FakePricingSession)
    result = bundle_pricing_simulation.simulate_bundle_pricing_batch(_simulation_batch(3), **scope)
    assert [i.ok for i in result.items] == [True, False, True]
    assert result.failed_count == 1
    assert saved == ["d0", "d2"]
    token = CancellationToken()
    saved.clear()
    with bind_cancellation_token(token), pytest.raises(RunCancelled):
        bundle_pricing_simulation.simulate_bundle_pricing_batch(_simulation_batch(3), **scope)
    assert saved == ["d0"]


def test_large_batches_fit_runtime_budget_and_are_readable_by_id(simulation_drafts, monkeypatch):
    from itertools import combinations
    from erp_web.schemas.ai_tools import AiToolCommand
    from erp_web.services.ai_tool_runtime import AiToolRuntime
    from erp_web.services.global_agent_chat_service import GLOBAL_CHAT_PROFILE
    from erp_web.services.batch_output import json_bytes

    app, product = simulation_drafts
    monkeypatch.setattr(bundle_pricing_simulation, "PricingSession", _FakePricingSession)
    toolset = build_global_chat_toolset(app)
    runtime = AiToolRuntime(
        toolset=toolset, max_output_bytes=GLOBAL_CHAT_PROFILE.max_tool_output_bytes,
        execution_context=AiExecutionContext(
            task_run_id="test-batch", attempt_id="1", deadline_at=None, budget_profile="default",
            permissions=GLOBAL_CHAT_PROFILE.permissions,
        ),
    )

    def call(name, call_id, **args):
        result = runtime.execute(AiToolCommand(
            call_id=call_id, tool_name=name, tool_version=toolset.bindings[name].definition.version,
            arguments=args, round=1,
        ))
        assert result.ok, result.error
        output = result.to_dict()["output"]
        assert json_bytes(output) <= 210_000
        return output

    candidates = [
        {"candidate_id": str(i), "name": f"商品{i}", "sku_id": sku["id"]}
        for i, sku in enumerate(product["sku_items"])
    ]
    groups = [
        {"group_id": f"combo-{i}", "name": f"同卡方案{i}", "candidate_ids": list(pair)}
        for i, pair in enumerate(combinations((c["candidate_id"] for c in candidates), 2))
    ]
    batch = call("draft_bundle_pricing_simulate_batch", "simulate", items=[
        {"draft_id": f"d{i}", "candidates": candidates, "co_publish_groups": groups} for i in range(50)
    ])
    assert batch["succeeded_count"] == 50
    assert all(item["result"]["simulation_id"] for item in batch["items"])
    selected = next(item for item in batch["items"] if item["result"]["co_publish_groups_omitted"])
    detail = call(
        "business_data_read", "groups", resource="draft.bundle_simulations", path="co_publish_groups", limit=1,
        params={"draft_id": selected["draft_id"], "simulation_id": selected["result"]["simulation_id"]},
    )
    assert detail["total"] == len(groups) and detail["next_offset"] == 1
    assert detail["data"][0]["name"] == groups[0]["name"]

    product["source"]["attributes"] = {"采集属性": "长" * 750}
    for scope in ("common", "sku"):
        batch = call(
            "draft_attributes_read_batch", "attributes-" + scope, draft_ids=[f"d{i}" for i in range(100)],
            platform="yandex", site="global", scope=scope,
        )
        assert batch["ok_count"] == 100 and "draft_attributes_read" in batch["detail_hint"]
        summary = next(item for item in batch["items"] if item["summary"])
        assert summary["result"] is None
        detail = call("draft_attributes_read", "common-" + scope, draft_id=summary["draft_id"], scope="common")
        assert detail["product"]["source_attributes"] == product["source"]["attributes"]
        assert detail["product"]["product_id"] == summary["summary"]["product_id"]
        assert detail["missing_stock_sku_count"] == summary["summary"]["missing_stock_sku_count"]
