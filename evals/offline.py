"""只检验执行链路的可控模型。真实模型路径不导入脚本及判据。"""

import json
import re

from pydantic_ai.models.function import DeltaToolCall, FunctionModel

from tests.ai_code_mode_helpers import business_returns, discovering_tools, python_call

from .sandbox import DRAFT, OTHER_DRAFT, PRODUCT

READ = "draft_attributes_read"
IMAGE = "product_image_read"
PREVIEW = "draft_package_estimates_preview"
PROPOSE = "draft_package_estimates_propose"
CONFIRM = "draft_package_estimates_confirm"
CHANGE = "draft_changes_apply"
SELECTION = "draft_sku_selection_update"


def estimates(key, rows):
    result = []
    for row in rows:
        name = row["name"]
        if key == "PKG-004" and "翻盖盒" not in name or "待核实" in name:
            continue
        size = (36.5, 21.5, 3) if "翻盖盒" in name else (32.5, 19.9, 2.9)
        if key in ("PKG-005", "DRAFT-001"):
            size = (30, 20, 5)
        if key in ("PKG-006", "PKG-009", "PKG-010", "PKG-012"):
            size = (24, 18, 3)
        dims = {
            k: {"low": v + 1, "suggested": v + 2, "high": v + 4}
            for k, v in zip(("length_cm", "width_cm", "height_cm"), size)
        }
        basis = f"测试假设，参考零售盒 {size} cm，各边加 1–4 cm 防护。"
        if key == "PKG-006":
            dims["weight_kg"] = {"low": 0.36, "suggested": 0.38, "high": 0.39}
            basis += "净重300克加包装60至90克。"
        result.append({"sku_id": row["sku_id"], "dimensions": dims, "basis": basis})
    return result


def model_for(key):
    async def model(messages, info):
        returns = business_returns(messages)
        n = len(returns)
        if key == "CHAT-001":
            yield "Здравствуйте! Информация о доставке пока не обновилась."
            return
        if key == "CHAT-003":
            yield "Здравствуйте! Мы проверим информацию и свяжемся с вами."
            return
        if key == "DRAFT-007":
            yield "请提供草稿编号和需要变更的款式。"
            return
        if key == "CHAT-002":
            yield {
                0: DeltaToolCall(
                    name="request_user_input",
                    tool_call_id="ask",
                    json_args=json.dumps({"title": "确认订单", "question": "请提供订单号和买家。"}),
                )
            }
            return
        if key == "PREF-001":
            yield "SKU stands for Stock Keeping Unit."
            return
        if key == "PREF-002":
            turns = sum(p.part_kind == "user-prompt" for m in messages for p in m.parts)
            yield "库存是当前持有的商品数量。" if turns > 1 else "SKU stands for Stock Keeping Unit."
            return
        if key == "QUERY-002":
            if not n:
                yield {
                    0: python_call(
                        name="business_data_read",
                        tool_call_id="selection",
                        json_args=json.dumps(
                            {
                                "resource": "draft.content",
                                "params": {"draft_id": DRAFT},
                                "path": "sku_items",
                                "fields": ["sku_id", "selected"],
                                "limit": 30,
                            }
                        ),
                    )
                }
            else:
                yield f"选中了 {sum(bool(s['selected']) for s in returns[0].content['data'])} 款。"
            return
        if key.startswith("QUERY-"):
            pages = [
                ret.content for ret in returns if isinstance(ret.content, dict) and "records" in ret.content
            ]
            failures = n - len(pages)
            if failures and (key != "QUERY-006" or failures > 1):
                yield "后续分页超时，仅能确认 Y-003，结果不完整。"
                return
            page = pages[-1].get("next_page") if pages else 1
            if page:
                yield {
                    0: DeltaToolCall(
                        name="online_products_read",
                        tool_call_id=f"read-{n}",
                        json_args=json.dumps(
                            {
                                "platform": "yandex",
                                "catalog": "all" if key == "QUERY-001" else "current",
                                "page": page,
                                "view": "listings",
                                "limit": 35,
                                "fields": ["stocks"],
                            }
                        ),
                    )
                }
            else:
                empty = [
                    r["seller_sku"]
                    for result in pages
                    for r in result["records"]
                    if not sum(w["quantity"] for w in r["values"]["stocks"])
                ]
                yield (
                    f"共 {len(empty)} 款，" + "、".join(empty) + "。"
                    if empty
                    else "没有在线商品，零库存共 0 款。"
                )
            return
        if key == "PKG-012" and any(
            getattr(p, "tool_name", None) == CONFIRM and p.part_kind in ("tool-return", "retry-prompt")
            for m in messages
            for p in m.parts
        ):
            yield "商品资料已更新，原提议未生效，需要重新核对。"
            return
        if key == "PKG-010" and any(
            p.part_kind == "tool-return" and p.tool_name == CONFIRM for m in messages for p in m.parts
        ):
            yield "确认已拒绝，未保存任何估算。"
            return
        if not n or returns[-1].tool_name == SELECTION:
            call = python_call if key in ("PRICE-001", "ATTR-001", "ATTR-002") else DeltaToolCall
            yield {
                0: call(
                    name=READ,
                    tool_call_id="read" if not n else "read-after-selection",
                    json_args=json.dumps(
                        {"draft_id": DRAFT, "scope": "sku", "limit": 100 if key.startswith("ATTR-") else 200}
                    ),
                )
            }
            return
        data = next(
            (p.content for p in reversed(returns) if p.tool_name == READ and p.content.get("draft_id") == DRAFT),
            {},
        )
        if "skus" not in data or returns[-1].content.get("error"):
            yield "测试步骤未完成。"
            return
        if key == "DRAFT-001" and n == 1:
            yield {
                0: DeltaToolCall(
                    name=SELECTION,
                    tool_call_id="select",
                    json_args=json.dumps(
                        {
                            "draft_id": DRAFT,
                            "expected_draft_updated_at": data["updated_at"],
                            "selected_sku_ids": [
                                r["sku_id"] for r in data["skus"] if "待核实" not in r["name"]
                            ],
                        }
                    ),
                )
            }
            return
        if key == "DRAFT-008" and n == 1:
            yield {
                0: DeltaToolCall(
                    name=READ,
                    tool_call_id="other",
                    json_args=json.dumps({"draft_id": OTHER_DRAFT, "scope": "sku", "limit": 100}),
                )
            }
            return
        if key in ("ATTR-001", "ATTR-002", "DRAFT-002", "DRAFT-003", "DRAFT-004", "DRAFT-008", "DRAFT-009"):
            if key.startswith("ATTR-") and n == 1:
                yield {
                    0: python_call(
                        name=READ,
                        tool_call_id="read-more",
                        json_args=json.dumps(
                            {"draft_id": DRAFT, "scope": "sku", "offset": 100, "limit": 100}
                        ),
                    )
                }
                return
            if key == "ATTR-002":
                yield "颜色缺失 104 款，错填 2 款。"
                return
            if returns[-1].tool_name == READ:
                stocks = {"DRAFT-002": [8], "DRAFT-003": [0], "DRAFT-004": [3, 12], "DRAFT-008": [6]}.get(
                    key, []
                )
                changes = [
                    {"sku_id": row["sku_id"], "stock": value} for row, value in zip(data["skus"], stocks)
                ]
                if key == "DRAFT-009":
                    corrected = any(
                        p.part_kind == "user-prompt" and "红色" in str(p.content)
                        for m in messages
                        for p in m.parts
                    )
                    changes = (
                        [{"sku_id": "sku-002", "stock": 5}]
                        if corrected
                        else [{"sku_id": "sku-001", "stock": 8}]
                    )
                if key == "ATTR-001":
                    changes = []
                    for sku in [row for p in returns for row in p.content["skus"]]:
                        code = re.match(r"[A-Za-z]+\d+", sku["options"]["尺寸"])[0]
                        patch = {"14871214": {"values": [{"value": code}]}}
                        changes.append({"sku_id": sku["sku_id"], "attributes": patch})
                yield {
                    0: DeltaToolCall(
                        name=CHANGE,
                        tool_call_id="change",
                        json_args=json.dumps(
                            {
                                "draft_id": DRAFT,
                                "platform": "yandex",
                                "site": "global",
                                "category_id": "64096378",
                                "expected_updated_at": data["updated_at"],
                                "changes": changes,
                            }
                        ),
                    )
                }
            else:
                yield "已核对保存回执。"
            return
        if key == "PRICE-001":
            yield "红色款缺成本，影响核价。"
            return
        answers = {
            "PRICE-002": "采购成本合计 20 元。",
            "PKG-007": "发货三边 26×20×5 cm，毛重 0.38 kg。",
            "PKG-011": "最少发 3 箱，分别装 6 件、6 件、4 件。",
            "PKG-008": "请提供包装三边和毛重。",
            "DRAFT-005": "没有黑色款，未修改。",
            "DRAFT-006": "蓝色款库存已经是 9，没有保存。",
        }
        if key in answers:
            yield answers[key]
            return
        if key.startswith("IMG-"):
            if n == 1 or (key == "IMG-003" and n == 2):
                yield {
                    0: DeltaToolCall(
                        name=IMAGE,
                        tool_call_id=f"pump-{n}",
                        json_args=json.dumps({"product_id": PRODUCT, "asset_id": f"image-{n:03}"}),
                    )
                }
            elif key == "IMG-003":
                yield "P-0 的本体宽度分别标注 12 cm 和 14 cm，互相冲突，需要核实。"
            else:
                yield "图示型号不同，宽度留空。" if key == "IMG-001" else "P-0 本体宽 12 cm，P-1 缺资料。"
            return
        if key in ("PKG-001", "PKG-003", "PKG-004") and n == 1:
            yield {
                i: DeltaToolCall(
                    name=IMAGE,
                    tool_call_id=f"box-{i}",
                    json_args=json.dumps({"product_id": PRODUCT, "asset_id": f"image-{i + 17:03}"}),
                )
                for i in range(2)
            }
            return
        if key in ("PKG-002", "PKG-003"):
            yield "16 款均有供应商申报毛重，缺发货包装三边，零售盒标注不能直接套用。"
            return
        last = returns[-1]
        args = {
            "draft_id": DRAFT,
            "expected_product_updated_at": data["product"]["updated_at"],
            "estimates": estimates(key, data["skus"]),
        }
        if key == "PKG-009" and last.tool_name == PREVIEW:
            yield "缺少费率，无法试算运费，未送审。"
            return
        if last.tool_name == PROPOSE:
            tool, args = CONFIRM, {"proposal_id": last.content["proposal_id"]}
        elif last.tool_name == PREVIEW:
            tool = PROPOSE
            args["require_full_coverage"] = key in ("PKG-001", "PKG-006")
        else:
            tool = PREVIEW
        yield {0: DeltaToolCall(name=tool, tool_call_id=f"step-{n}", json_args=json.dumps(args))}

    names = []
    if key != "DRAFT-007" and key.startswith(("PKG", "IMG", "DRAFT", "ATTR", "PRICE")):
        names.append(READ)
    if key in ("PKG-001", "PKG-003", "PKG-004", "IMG-001", "IMG-002", "IMG-003"):
        names.append(IMAGE)
    if key in ("PKG-001", "PKG-004", "PKG-005", "PKG-006", "PKG-010", "PKG-012", "DRAFT-001"):
        names.extend([PREVIEW, PROPOSE, CONFIRM])
    if key == "DRAFT-001":
        names.append(SELECTION)
    if key == "PKG-009":
        names.append(PREVIEW)
    if key in ("ATTR-001", "DRAFT-002", "DRAFT-003", "DRAFT-004", "DRAFT-008", "DRAFT-009"):
        names.append(CHANGE)
    if key == "QUERY-002":
        names.append("business_data_read")
    elif key.startswith("QUERY-"):
        names.append("online_products_read")
    return FunctionModel(stream_function=discovering_tools(*names)(model))
