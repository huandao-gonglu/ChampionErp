"""仅精简发给模型的工具结果。原生历史、业务回执与脚本内的数据保持完整。"""

from collections import Counter
import json
from typing import Any


def project_draft_sku_rows(tool_name: str, content: Any) -> Any:
    """直读的大表保留草稿、版本、范围及缺口。小页和脚本内部读取仍可取得每个字段。"""
    if tool_name not in {"draft_attributes_read", "draft_attributes_read_batch"} or not isinstance(content, dict):
        return content

    def compact(result):
        rows = result.get("skus") if isinstance(result, dict) else None
        if not isinstance(rows, list) or len(rows) <= 10 or result.get("ok") is False:
            return result
        # 历史中的大批次会随每次模型请求再次经过这里，整批直接省略，避免重复序列化。
        if len(rows) <= 30 and len(json.dumps(rows, ensure_ascii=False, separators=(",", ":"))) <= 16000:
            return result
        return {
            **{k: v for k, v in result.items() if k != "skus"},
            "sku_summary": {
                "omitted_rows": len(rows),
                "notice": (
                    "本页 SKU 明细仅在模型输入中省略，不能据此判断具体款式。"
                    "批量处理在 run_code 内按原范围调用读取工具并保留结果，沿 next_offset 读完。"
                    "局部用 draft_attributes_read(scope='sku', sku_ids=...)，直接分页可用 limit=10。"
                ),
            },
        }

    if tool_name == "draft_attributes_read":
        return compact(content)
    items = content.get("items")
    if not isinstance(items, list):
        return content
    projected = []
    for item in items:
        if isinstance(item, dict) and item.get("ok") is True:
            result = compact(item.get("result"))
            if result is not item.get("result"):
                item = {**item, "result": result}
        projected.append(item)
    return {**content, "items": projected}


def script_receipt_summary(name: str, result: Any) -> dict[str, Any]:
    """脚本末尾未返回表达式时，只透出可核实的计数、版本和后续操作所需标识。"""
    summary = {"tool": name}
    if not isinstance(result, dict):
        return summary
    for key in ("ok", "status", "total", "changed_count", "ok_count", "error_count", "sku_count",
                "group_count", "updated_at", "product_id", "draft_id", "proposal_id", "preview_id", "next_offset"):
        value = result.get(key)
        if isinstance(value, (bool, int)) or isinstance(value, str) and len(value) <= 160:
            summary[key] = value
    for key in ("sku_ids", "derived_packages", "package_warnings"):
        if isinstance(result.get(key), (list, dict)):
            summary[f"{key}_count"] = len(result[key])
    verdicts = result.get("tier_verdicts")
    if isinstance(verdicts, list):
        summary["verdict_counts"] = dict(Counter(
            v["verdict"] for v in verdicts
            if isinstance(v, dict) and isinstance(v.get("verdict"), str) and len(v["verdict"]) <= 80
        ).most_common(8))
    return summary


def share_repeated_json_values(content: Any) -> Any:
    """大结果中的相同集合只发送一次；小结果、无明显收益的结果原样返回。

    不是持久化格式：原生消息、业务返回值和 Python 脚本仍使用原始对象。
    含已有 $ref 的结果不重新编码，避免将业务字段误解释为共享引用。
    """
    if not isinstance(content, (dict, list)):
        return content
    try:
        original = json.dumps(content, ensure_ascii=False, separators=(",", ":"))
    except (TypeError, ValueError):
        # 非 JSON 值继续由原生 Provider 编码，不影响工具执行与请求。
        return content
    if len(original) < 8000 or '"$ref"' in original:
        return content

    counts: Counter[str] = Counter()
    keys: dict[int, str] = {}

    def collect(value: Any) -> None:
        if not isinstance(value, (dict, list)):
            return
        key = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        if len(key) >= 512:
            keys[id(value)] = key
            counts[key] += 1
        for child in value.values() if isinstance(value, dict) else value:
            collect(child)

    collect(content)
    shared: dict[str, Any] = {}
    references: dict[str, str] = {}

    def children(value: Any) -> Any:
        if isinstance(value, dict):
            return {key: encode(child) for key, child in value.items()}
        return [encode(child) for child in value]

    def encode(value: Any) -> Any:
        if not isinstance(value, (dict, list)):
            return value
        key = keys.get(id(value), "")
        if counts[key] > 1:
            if key not in references:
                name = str(len(references))
                references[key] = name
                shared[name] = children(value)
            return {"$ref": f"#/shared_values/{references[key]}"}
        return children(value)

    result = {
        "encoding": "shared_json_values.v1",
        "notice": "value 是完整工具结果；其中仅含 $ref 的对象引用 shared_values 对应项，可递归展开。共享项只省略重复传输，未省略任何记录或字段。",
        "value": encode(content),
        "shared_values": shared,
    }
    if not shared or len(json.dumps(result, ensure_ascii=False, separators=(",", ":"))) > len(original) * 0.8:
        return content
    return result
