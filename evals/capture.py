"""仅从原生历史导入写入前的快照。导入结果需人工脱敏复核。"""

import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path

from erp_web.stores.message_history_blob import unpack_message_history

READS = {
    "draft_attributes_read",
    "draft_read",
    "product_read",
    "category_attributes_query",
    "category_attribute_values_query",
    "product_image_read",
    "business_data_read",
    "business_data_catalog",
    "search_tools",
    "inspect_source_facts",
}


def receipts(messages, turn):
    seen = 0
    for message in messages:
        for part in message["parts"]:
            if part["part_kind"] == "user-prompt":
                seen += 1
                if seen > turn:
                    return
                if seen == turn:
                    yield (
                        "input",
                        (part["content"], (message.get("metadata") or {}).get("page_context") or {}),
                    )
            if seen != turn or part["part_kind"] != "tool-return":
                continue
            nested = (part.get("metadata") or {}).get("tool_returns") or {}
            if part["tool_name"] == "run_code":
                if not nested:
                    return
                items = nested.values() if isinstance(nested, dict) else nested
            else:
                items = [part]
            for item in items:
                if item["tool_name"] not in READS:
                    return
                if isinstance(item.get("content"), dict):
                    yield item["tool_name"], item["content"]


def extract(messages, turn):
    stream = iter(receipts(messages, turn))
    first = next(stream, None)
    if not first or first[0] != "input" or not isinstance(first[1][0], str):
        raise ValueError("目标轮次不存在或包含未支持的多模态消息")
    message, page = first[1]
    pages, images, attributes = [], {}, []
    for name, result in stream:
        if name == "draft_attributes_read" and result.get("skus"):
            if pages and pages[-1].get("next_offset") is None:
                continue
            if pages:
                init = pages[0]
                if (
                    not init["product"].get("updated_at")
                    or init["product"]["updated_at"] != result["product"].get("updated_at")
                    or init["draft_id"] != result["draft_id"]
                    or init["sku_count"] != result["sku_count"]
                    or pages[-1]["next_offset"] != sum(len(p["skus"]) for p in pages)
                ):
                    raise ValueError("分页范围或历史版本不一致")
            pages.append(result)
        elif name == "product_image_read":
            for aid, data in result.get("measurements", {}).items():
                images[aid] = {"note": data["note"], "body": data["body"]}
            ids = result.get("scanned_asset_ids", [])
            if len(ids) == 1 and not result.get("measurements") and result.get("content"):
                text = result["content"].partition("\n\n该图未绑定")[0].partition("\nSKU_MATCHES=")[0]
                images[ids[0]] = {"note": text, "body": {}}
        elif name == "category_attributes_query" and not attributes and not result.get("has_more"):
            attributes = result.get("attributes", [])
    skus = [s for p in pages for s in p["skus"]]
    if (
        not pages
        or pages[-1].get("next_offset") is not None
        or len(skus) != pages[0]["sku_count"]
        or len({s["sku_id"] for s in skus}) != len(skus)
    ):
        raise ValueError("首次写入前未找到完整、无重复的 SKU 快照")
    initial = pages[0]
    if len(initial["targets"]) != 1:
        raise ValueError("当前导入器只支持单目标快照")
    product, target = initial["product"], initial["targets"][0]
    names = {initial["draft_id"]: "draft-eval", product["product_id"]: "product-eval"}
    for i, s in enumerate(skus, 1):
        names[s["sku_id"]] = f"sku-{i:03}"
    for i, aid in enumerate(images, 1):
        names[aid] = f"image-{i:03}"
    rows = []
    for sku in skus:
        item = {
            k: sku[k]
            for k in (
                "name",
                "options",
                "attributes",
                "product_dimensions",
                "package_dimensions",
                "package_estimates",
                "source_package_dimensions",
            )
            if sku.get(k)
        }
        item["id"] = names[sku["sku_id"]]
        if aid := sku.get("image_asset_id"):
            if aid not in images:
                raise ValueError("绑定图片缺少历史识别结果")
            item["image_asset_id"] = names[aid]
        rows.append(item)
    data = {
        "name": product["name"],
        "skus": rows,
        "images": {names[k]: v for k, v in images.items()},
        "target": {
            k: target[k]
            for k in ("platform", "site", "category_id", "category_path", "attributes")
            if target.get(k)
        },
        "definitions": attributes,
        "version": product.get("updated_at"),
        "source": "历史回执节选，未还原的上下文需人工复核",
    }
    filtered = {
        k: v
        for k, v in page.items()
        if k in ("page", "section", "selected_draft_ids", "draft_id", "product_id", "platform", "site")
    }
    if not all(names) or len(names) != len(rows) + len(images) + 2:
        raise ValueError("历史标识缺失或冲突")
    selected = filtered.get("selected_draft_ids") or []
    if (
        selected
        and selected != [initial["draft_id"]]
        or filtered.get("draft_id", initial["draft_id"]) != initial["draft_id"]
        or filtered.get("product_id", product["product_id"]) != product["product_id"]
    ):
        raise ValueError("页面范围与单目标历史快照不符")
    identifiers = re.compile(
        r"(?<![\w-])(?:" + "|".join(map(re.escape, sorted(names, key=len, reverse=True))) + r")(?![\w-])"
    )

    def redact(value):
        if isinstance(value, str):
            return identifiers.sub(lambda match: names[match[0]], value)
        if isinstance(value, list):
            return [redact(v) for v in value]
        if isinstance(value, dict):
            return {k: redact(v) for k, v in value.items()}
        return value

    draft = json.dumps(
        {
            "message": redact(message),
            "page": redact(filtered),
            "fixture": redact(data),
            "context": "仅目标轮次，缺前文，需人工补齐" if turn > 1 else "首轮",
        },
        ensure_ascii=False,
    )
    if re.search(
        r"https?://|@|/Users/|api[_-]?key|authorization|bearer |\b1[3-9]\d{9}\b", draft, re.IGNORECASE
    ):
        raise ValueError("导入内容可能包含敏感信息，需要单独脱敏")
    return json.loads(draft)


def capture(db_path: Path, conversation: str, turn: int):
    with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        row = db.execute(
            "SELECT messages_json FROM pydantic_message_histories WHERE conversation_id=?", (conversation,)
        ).fetchone()
    if not row:
        raise ValueError("没有找到指定对话")
    return extract(json.loads(unpack_message_history(row[0])), turn)
