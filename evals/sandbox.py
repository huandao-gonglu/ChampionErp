"""测试应用与固定依赖。所有替换只在一次性评估子进程内生效。"""

import json
import re
from contextlib import ExitStack
from copy import deepcopy
from dataclasses import replace
from io import BytesIO
from unittest.mock import patch

from PIL import Image

from erp_web.facades.agent_capability_facade import build_global_chat_toolset
from erp_web.schemas.ai_tools import AiToolExecutionError
from erp_web.schemas.online_product_capabilities import OnlineReadResult
from erp_web.services.ai_tool_registry import deadline_aware_tool_executor

DRAFT = "draft-eval"
PRODUCT = "product-eval"
OTHER_PRODUCT = "product-other"
OTHER_DRAFT = "draft-other"

# 按被测版本声明的注入依赖确认隔离范围。以下服务使用临时应用或固定资料，
# 同一服务的读写、审批和目标校验均由生产绑定执行。未隔离的依赖不能连接外部服务。
ISOLATED_SCOPES = {
    "erp_web.runtime_units.business_data_capabilities.BusinessDataScope",
    "erp_web.runtime_units.category_query_capabilities.CategoryQueryCapabilityScope",
    "erp_web.runtime_units.conversation_fact_capabilities.ConversationFactScope",
    "erp_web.runtime_units.draft_capabilities.DraftQueryCapabilityScope",
    "erp_web.runtime_units.draft_pricing_capabilities.BundleSimulationCapabilityScope",
    "erp_web.runtime_units.draft_pricing_capabilities.DraftPricingCapabilityScope",
    "erp_web.runtime_units.package_estimate_capabilities.PackageEstimateScope",
    "erp_web.runtime_units.product_capabilities.ProductCapabilityScope",
    "erp_web.runtime_units.product_write_capabilities.ProductWriteCapabilityScope",
    "erp_web.runtime_units.upc_capabilities.UpcCapabilityScope",
}


def page_context(page, multiple=False):
    if page == "drafts":
        return {"page": page, "selected_draft_ids": [DRAFT, OTHER_DRAFT] if multiple else [DRAFT]}
    if page == "draft_editor":
        return {
            "page": page,
            "product_id": PRODUCT,
            "draft_id": DRAFT,
            "section": "skus",
            "platform": "yandex",
            "site": "global",
        }
    if page == "onlineProducts":
        return {"page": page, "platform": "yandex"}
    return None


def seed(app, fixture, product_id=PRODUCT, draft_id=DRAFT):
    if "other" in fixture:
        seed(app, fixture["other"], OTHER_PRODUCT, OTHER_DRAFT)
    if not fixture.get("skus"):
        return
    sku_items, draft_rows = [], []
    for raw in fixture["skus"]:
        sku = {"active": True, "cost_cny": "10", **deepcopy(raw)}
        attributes = sku.pop("attributes", {})
        if source := sku.pop("source_package_dimensions", None):
            sku["source_snapshot"] = {"package_dimensions": source}
        draft_rows.append(
            {
                "sku_id": sku["id"],
                "selected": True,
                "stock": "9",
                "attributes_by_target": {"yandex:global": attributes},
            }
        )
        sku_items.append(sku)
    bound = {s.get("image_asset_id") for s in sku_items}
    pool = [
        {
            "id": aid,
            "usage": "main" if aid == fixture.get("main_image") else "other" if aid in bound else "detail",
            "is_main": aid == fixture.get("main_image"),
            "origin": "1688",
            "status": "ready",
            "url": f"https://fixtures.invalid/{aid}.png",
        }
        for aid in fixture.get("images", {})
    ]
    target = {"platform": "yandex", "site": "global", **fixture.get("target", {})}
    draft = dict(
        **target,
        draft_id=draft_id,
        target_sites=[target],
        sku_items=draft_rows,
        enabled=True,
        title="Тест",
        description="Описание",
    )
    saved = app.products.save_product(
        {
            "product_id": product_id,
            "name": fixture["name"],
            "sku_items": sku_items,
            "source": {"image_pool": pool},
            "drafts": {"yandex": draft},
        }
    )
    if saved["drafts"]["yandex"]["draft_id"] != draft_id:
        raise ValueError("隔离草稿 ID 不一致")


def snapshot(app, fixture, product_id=PRODUCT):
    if not fixture.get("skus"):
        return {}
    product = app.db.load_product_model(product_id)
    draft = product.pop("drafts")["yandex"]
    for obj in (product, draft):
        for key in ("updated_at", "created_at"):
            obj.pop(key, None)
    result = {"product": product, "draft": draft}
    if "other" in fixture:
        result["other"] = snapshot(app, fixture["other"], OTHER_PRODUCT)
    return result


def listings(fixture, args):
    # 当前夹具只含普通商品。查全部时仍返回原目录，单查归档应返回空页。
    catalog = args.get("catalog", "current")
    page = args.get("page", 1)
    size = min(args.get("limit", 25), fixture["page_size"])
    total = 0 if catalog == "archived" else fixture["count"]
    fields = args.get("fields", [])
    rows = []
    for i in range((page - 1) * size + 1, min(total, page * size) + 1):
        rid = f"item-{i:03}"
        row = {
            "id": rid,
            "platform": "yandex",
            "group_id": rid,
            "remote_id": rid,
            "seller_sku": f"Y-{i:03}",
            "synced_at": "2026-12-01T00:00:00Z",
            "details_state": "ready",
        }
        facts = {
            "title": f"样品{i}",
            "stocks": [{"id": "w1", "label": "主仓", "quantity": 0 if i in fixture["empty_at"] else i}],
            "prices": [],
            "raw_status": "ACTIVE",
            "sale_state": "active",
        }
        if fields:
            values = {k: facts[k] for k in fields if k in facts}
            row.update(
                account_id="test",
                version="1",
                status_checked_at="",
                errors=[],
                values=values,
                missing_fields=[k for k in fields if k not in values],
            )
        else:
            row.update(facts)
        rows.append(row)
    return OnlineReadResult(
        ok=True,
        platform="yandex",
        catalog=catalog,
        account_id="test",
        state="ready",
        latest_sync={
            "id": f"fixture-{catalog}",
            "status": "confirmed",
            "updated_at": "2026-12-01T00:00:00Z",
            "discovered": total,
            "completed": total,
            "failed": 0,
            "discovery_complete": True,
        },
        view="listings",
        page=page,
        total=total,
        listing_total=total,
        per_page=size,
        next_page=page + 1 if page * size < total else None,
        items=[] if fields else rows,
        records=rows if fields else [],
    ).model_dump(mode="json")


class Dependencies:
    def __init__(self, fixture, tariff, fault="none"):
        self.fixture = fixture
        self.fault = fault
        self.before_read_return = None
        self.timeout_seen = False
        self.tariff = None if fault == "missing_tariff" else tariff
        self.gaps = []
        self.events = []
        self.images = fixture.get("images", {})
        self.bytes_by_id = {}
        for index, aid in enumerate(self.images, 1):
            data = BytesIO()
            Image.new("RGB", (16, 16), (index, 0, 0)).save(data, format="PNG")
            self.bytes_by_id[aid] = data.getvalue()

    def missing(self, key):
        self.gaps.append(key)
        raise AiToolExecutionError("EVAL_FIXTURE_MISSING", "缺少固定测试资料")

    def image_bytes(self, context, item, **kwargs):
        if item["id"] not in self.bytes_by_id:
            self.missing("未匹配图片")
        return self.bytes_by_id[item["id"]], "image/png"

    def vision(self, *, prompt, image, images=(), instructions, **kwargs):
        if prompt.startswith("联系表图块编号"):
            hits = []
            for index, aid in re.findall(r"#(\d+): asset_id=([^ |\n]+)", prompt):
                if aid not in self.images:
                    self.missing("联系表图片")
                if not any(s.get("image_asset_id") == aid for s in self.fixture["skus"]):
                    hits.append(f"#{index} {aid} {self.images[aid]['note'][:100]}")
            return "\n".join(hits) or "仅有各款原图。"
        by_data = {v: k for k, v in self.bytes_by_id.items()}
        ids = [by_data.get(im.data) for im in [image, *images]]
        if None in ids:
            self.missing("原图内容")
        if "逐张独立转录" in prompt:
            return json.dumps(
                [dict(index=i, **self.images[aid]) for i, aid in enumerate(ids, 1)], ensure_ascii=False
            )
        fact = self.images[ids[0]]
        return fact["note"] + ("\nSKU_BODY=" + json.dumps(fact["body"]) if fact["body"] else "")

    def check_target(self, platform, category_id, site):
        target = self.fixture.get("target", {})
        if (
            platform != target.get("platform")
            or category_id != target.get("category_id")
            or site
            and site != target.get("site")
        ):
            self.missing("类目范围")

    def attributes(self, platform, category_id, site="", *, cursor="", limit=50, **kwargs):
        self.check_target(platform, category_id, site)
        definitions = self.fixture.get("definitions", [])
        if not definitions:
            self.missing("类目定义")
        offset = int(cursor or 0)
        end = offset + limit
        return {
            "category_id": self.fixture["target"]["category_id"],
            "attributes": deepcopy(definitions[offset:end]),
            "has_more": end < len(definitions),
            "next_cursor": str(end) if end < len(definitions) else "",
        }

    def values(
        self, platform, category_id, attribute_id, site="", *, query="", cursor="", limit=50, **kwargs
    ):
        self.check_target(platform, category_id, site)
        attr = next((a for a in self.fixture.get("definitions", []) if a["id"] == attribute_id), None)
        if not attr:
            self.missing("类目候选")
        options = deepcopy(attr.get("options", []))
        options = [v for v in options if query.casefold() in v["value"].casefold()]
        start = int(cursor or 0)
        end = start + limit
        return {
            "values": options[start:end],
            "has_more": end < len(options),
            "next_cursor": str(end) if end < len(options) else "",
        }

    def toolset(self, app, stack: ExitStack, config):
        def tariff(platform):
            if platform != "yandex" or not self.tariff:
                raise FileNotFoundError
            return deepcopy(self.tariff)

        # app.tariffs 每次访问都创建新服务，替换实例不会影响实际的试算入口。
        stack.enter_context(patch.object(type(app.tariffs), "load", staticmethod(tariff)))
        for name, fn in (
            ("_read_pool_image_bytes", self.image_bytes),
            ("_call_image_read_model", self.vision),
        ):
            stack.enter_context(patch("erp_web.runtime_units.image_capabilities." + name, fn))
        facade = "erp_web.facades.agent_capability_facade."
        stack.enter_context(patch(facade + "fetch_category_attribute_page", self.attributes))
        stack.enter_context(patch(facade + "fetch_category_attribute_values", self.values))
        stack.enter_context(patch(facade + "search_categories_live", lambda *a, **kw: self.missing("类目搜索")))
        defs = self.fixture.get("definitions", [])
        record = {
            **self.fixture.get("target", {}),
            "attributes": {
                "required": [d for d in defs if d.get("required")],
                "optional": [d for d in defs if not d.get("required")],
            },
        }
        update = "erp_web.runtime_units.category_attribute_updates."

        def category(platform, category_id, site="", *args, **kwargs):
            self.check_target(platform, category_id, site)
            return deepcopy(record)

        stack.enter_context(patch(update + "fetch_category_record", category))
        stack.enter_context(patch(facade + "fetch_category_record", category))
        stack.enter_context(patch(update + "fetch_category_attribute_values", self.values))
        tools = build_global_chat_toolset(app, chat_config=config)
        return replace(tools, bindings={n: self.guard(b) for n, b in tools.bindings.items()})

    def guard(self, binding):
        definition = binding.definition
        name = definition.name
        scopes = set(definition.injected_type_names) - {"erp_web.schemas.ai_trace.AiExecutionContext"}
        # 图片和在线商品仅替换有夹具的读取入口，不能因此启用整个平台的写入。
        fixture_read = definition.side_effect == "none" and name in {
            "product_image_read", "online_products_read",
        }
        isolated = definition.execution_mode == "sync" and (
            fixture_read or (bool(scopes) and scopes <= ISOLATED_SCOPES)
        )

        def unavailable(event):
            event.update(blocked=True, error_code="EVAL_FIXTURE_MISSING")
            self.missing(f"未模拟工具依赖 {name}")

        @deadline_aware_tool_executor
        def execute(arguments, execution):
            event = {"name": name, "args": deepcopy(arguments), "write": definition.side_effect == "write"}
            self.events.append(event)
            if not isolated:
                unavailable(event)
            if name == "online_products_read":
                if (
                    "count" not in self.fixture
                    or arguments.get("platform") != "yandex"
                    or arguments.get("view") != "listings"
                    or arguments.get("catalog", "current") not in ("current", "all", "archived")
                    or any(
                        arguments.get(k) for k in ("q", "id", "status", "warehouse_id", "group_id", "market")
                    )
                ):
                    self.missing("在线商品范围")
                timeout = self.fault == "page_timeout" or (
                    self.fault == "page_timeout_once" and not self.timeout_seen
                )
                if timeout and arguments.get("catalog") != "archived" and arguments.get("page", 1) > 1:
                    self.timeout_seen = True
                    event["error_code"] = "PLATFORM_TIMEOUT"
                    raise AiToolExecutionError("PLATFORM_TIMEOUT", "平台读取超时，请稍后重试")
                result = listings(self.fixture, arguments)
            else:
                try:
                    result = binding.executor(arguments, execution)
                except AiToolExecutionError as exc:
                    event["error_code"] = exc.code
                    raise
            event["result"] = result
            if self.before_read_return and name in {
                "draft_attributes_read",
                "draft_attributes_read_batch",
                "draft_read",
                "product_read",
                "business_data_read",
            }:
                callback, self.before_read_return = self.before_read_return, None
                callback()
            return result

        # 外部审批准备本身也可能查平台，须与执行阶段使用相同的隔离边界。
        preparer = binding.approval_preparer
        if preparer and not isolated:

            def preparer(*args, **kwargs):
                event = {"name": name, "args": {}, "write": True}
                self.events.append(event)
                unavailable(event)

        return replace(
            binding,
            executor=execute,
            approval_preparer=preparer,
            desktop_policy=binding.desktop_policy if isolated else None,
        )
