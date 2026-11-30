"""属性写入前的确定性校验；商品事实判断由主对话完成。"""

from collections.abc import Sequence
import re
from typing import Any, Callable

from erp_web.runtime_units.category_store import fetch_category_record, fetch_category_attribute_values
from erp_web.schemas.category import (
    category_attribute_has_joined_collection_options,
    category_attribute_schema,
    category_attribute_text_format_error,
    category_attribute_unit_is_valid,
    category_attribute_uses_numeric_unit,
    category_attribute_uses_unit,
    category_attribute_value_is_valid,
    category_attribute_value_mode,
    category_attribute_write_format,
    normalize_category_attribute_number_unit_value,
    normalize_category_attribute_unit,
)
from erp_web.runtime_units.category_attribute_access import attribute_write_scope
from erp_web.services.capability_errors import BusinessCapabilityError
from erp_web.schemas.category_constraints import category_attribute_constraint_error

FOREIGN_MARKET_PLATFORMS = frozenset({"yandex", "ozon", "mercadolibre"})
_CJK_RE = re.compile(r"[\u3400-\u9fff]")
_MAX_REPORTED_ERRORS_IN_MESSAGE = 20
_MAX_REPORTED_ERRORS_IN_DETAILS = 50
_MAX_SAMPLE_SKU_IDS = 5


def unverified_cjk_attribute_text(value: Any) -> str:
    """返回自定义文本/无字典 ID 枚举值中的首个中文片段；带官方字典 ID 的候选交给字典核验。"""
    if value is None:
        return ""
    if isinstance(value, dict):
        values = value.get("values")
        if isinstance(values, list):
            for item in values:
                hit = unverified_cjk_attribute_text(item)
                if hit:
                    return hit
            return ""
        if value.get("dictionary_value_id"):
            return ""
        text = str(value.get("value") or "").strip()
        return text if _CJK_RE.search(text) else ""
    if isinstance(value, (list, tuple)):
        for item in value:
            hit = unverified_cjk_attribute_text(item)
            if hit:
                return hit
        return ""
    text = str(value).strip()
    return text if _CJK_RE.search(text) else ""


def _attribute_unit_names(definition: dict[str, Any]) -> list[str]:
    names: list[str] = []
    for item in definition.get("unit_options") or []:
        text = (
            str(item.get("name") or item.get("value") or "").strip()
            if isinstance(item, dict)
            else str(item or "").strip()
        )
        if text and text not in names:
            names.append(text)
    if not names:
        fallback = str(definition.get("default_unit") or definition.get("unit") or "").strip()
        if fallback:
            names.append(fallback)
    return names


def _attribute_value_invalid_message(attr_id: str, definition: dict[str, Any], value: Any) -> str:
    name = str(definition.get("name") or "").strip()
    label = f"属性 {name}（{attr_id}）" if name else f"属性 {attr_id}"
    uses_unit = category_attribute_uses_unit(definition)
    value_mode = category_attribute_value_mode(definition)
    write_format = category_attribute_write_format(definition)
    unit_names = _attribute_unit_names(definition)
    sample_unit = unit_names[0] if unit_names else "单位"
    units_hint = (
        f"（可选单位：{', '.join(unit_names[:8])}{' 等' if len(unit_names) > 8 else ''}）"
        if unit_names
        else ""
    )
    is_collection = bool(definition.get("is_collection"))
    max_count = int(definition.get("max_value_count") or 0)

    if isinstance(value, (list, tuple, set)):
        return (
            f"{label} 不接受裸列表/数组（收到 {type(value).__name__}）；"
            f"期望格式：{write_format}（多值请使用 values 对象数组）。"
        )

    if value_mode == "strict_enum":
        if not isinstance(value, dict) or not isinstance(value.get("values"), list):
            extra_unit = f' 并附带 "unit": "{sample_unit}"' if uses_unit else ""
            return (
                f'{label} 是严格枚举属性，请传 {{"values": [{{"dictionary_value_id": "...", "value": "..."}}]}}'
                f"{extra_unit}，不要直接传字符串。"
            )
        if uses_unit and normalize_category_attribute_unit(definition, value.get("unit")) is None:
            return f'{label} 缺少或使用了无效单位，请在对象中提供 "unit": "{sample_unit}"{units_hint}。'
        if not uses_unit and not category_attribute_unit_is_valid(definition, value.get("unit")):
            return f"{label} 使用了无效单位{units_hint}。"
        raw_values = value.get("values") or []
        if not raw_values or not all(isinstance(item, dict) for item in raw_values):
            return f'{label} 的 values 必须是非空对象数组，期望格式：{write_format}。'
        if not all(
            item.get("dictionary_value_id") not in (None, "")
            and str(item.get("value") or "").strip()
            for item in raw_values
        ):
            return (
                f'{label} 是严格枚举属性，values 每项必须同时提供非空 "dictionary_value_id" 和 "value"；'
                "请先用 category_attribute_values_query 查询真实候选。"
            )
        if not is_collection and len(raw_values) > 1:
            return f"{label} 为单值属性（is_collection=false），仅允许 1 个值，当前传了 {len(raw_values)} 个。"
        if max_count > 0 and len(raw_values) > max_count:
            return f"{label} 最多允许 {max_count} 个值，当前传了 {len(raw_values)} 个。"
        return f"{label} 不符合严格枚举格式要求，期望格式：{write_format}。"

    if isinstance(value, dict):
        if isinstance(value.get("values"), list):
            raw_values = value.get("values") or []
            if not raw_values or not all(isinstance(item, dict) for item in raw_values):
                return f"{label} 的 values 必须是非空对象数组，期望格式：{write_format}。"
            for item in raw_values:
                item_text = str(item.get("value") or "").strip()
                if not item_text:
                    return f"{label} 的 values 中存在空 value，期望格式：{write_format}。"
                if item_text.upper() == attr_id.upper():
                    return f"{label} 不能直接填入属性 ID 本身（{attr_id}），请填写实际商品值。"
                if category_attribute_has_joined_collection_options(definition, item_text):
                    return f"{label} 是多值属性，请勿用逗号/分号拼接多个选项，拆成独立项传入：{write_format}。"
            if not is_collection and len(raw_values) > 1:
                return f"{label} 为单值属性（is_collection=false），仅允许 1 个值，当前传了 {len(raw_values)} 个。"
            if max_count > 0 and len(raw_values) > max_count:
                return f"{label} 最多允许 {max_count} 个值，当前传了 {len(raw_values)} 个。"
            if uses_unit and normalize_category_attribute_unit(definition, value.get("unit")) is None:
                return f'{label} 缺少或使用了无效单位，请在对象中提供 "unit": "{sample_unit}"{units_hint}。'
        else:
            raw_text = value.get("value")
            text = ("" if raw_text is None else str(raw_text)).strip()
            if not text:
                return f"{label} 的 value 不能为空，期望格式：{write_format}。"
            if text.upper() == attr_id.upper():
                return f"{label} 不能直接填入属性 ID 本身（{attr_id}），请填写实际商品值。"
            if category_attribute_has_joined_collection_options(definition, text):
                return f"{label} 是多值属性，请勿用逗号/分号拼接多个选项，请改用：{write_format}。"
            if category_attribute_uses_numeric_unit(definition):
                if normalize_category_attribute_unit(definition, value.get("unit")) is None:
                    return (
                        f'{label} 是带单位的数值属性，请传对象格式 {{"value": "数值", "unit": "{sample_unit}"}}'
                        f"{units_hint}，不要传纯数字或把单位拼在字符串里。"
                    )
                if normalize_category_attribute_number_unit_value(definition, text, value.get("unit")) is None:
                    return (
                        f'{label} 是带单位的数值属性，value 必须是纯有限数值（当前收到 “{text[:40]}”），'
                        f'期望格式：{{"value": "数值", "unit": "{sample_unit}"}}{units_hint}。'
                    )
            elif uses_unit and normalize_category_attribute_unit(definition, value.get("unit")) is None:
                return f'{label} 是带单位属性，请传对象格式 {{"value": "值", "unit": "{sample_unit}"}}{units_hint}。'
            elif not uses_unit and not category_attribute_unit_is_valid(definition, value.get("unit")):
                return f"{label} 使用了无效单位{units_hint}。"
    else:
        if uses_unit:
            if category_attribute_uses_numeric_unit(definition):
                return (
                    f'{label} 是带单位的数值属性，请传对象格式 {{"value": "数值", "unit": "{sample_unit}"}}'
                    f"{units_hint}，不要传纯数字或把单位拼在字符串里。"
                )
            return f'{label} 是带单位属性，请传对象格式 {{"value": "值", "unit": "{sample_unit}"}}{units_hint}。'
        text = str(value or "").strip()
        if not text:
            return f"{label} 不能为空，期望格式：{write_format}。"
        if text.upper() == attr_id.upper():
            return f"{label} 不能直接填入属性 ID 本身（{attr_id}），请填写实际商品值。"
        if category_attribute_has_joined_collection_options(definition, text):
            return f"{label} 是多值属性，请勿用逗号/分号拼接多个选项，请改用：{write_format}。"

    return f"{label} 不符合平台值类型、数量或单位要求；期望格式：{write_format}。"


def _format_collected_validation_error(errors: list[dict[str, Any]]) -> BusinessCapabilityError:
    primary = errors[0]
    if len(errors) == 1:
        return BusinessCapabilityError(
            primary["code"],
            primary["message"],
            details={"error_count": 1, "errors": errors},
        )
    lines = [
        f"本次属性提交有 {len(errors)} 项未通过校验（整组未保存，请按下方逐项一次修正后再提交）："
    ]
    for index, item in enumerate(errors[:_MAX_REPORTED_ERRORS_IN_MESSAGE], 1):
        scope_tag = "common" if item["scope"] == "common" else "SKU"
        sku_count = int(item.get("sku_count") or 0)
        sample_skus = item.get("sku_ids") or []
        if item["scope"] == "sku" and sample_skus:
            if sku_count > len(sample_skus):
                scope_tag = f"SKU {sample_skus[0]} 等 {sku_count} 个"
            else:
                scope_tag = f"SKU {','.join(sample_skus)}"
        lines.append(f"{index}. [{scope_tag}] {item['message']}")
    remaining = len(errors) - _MAX_REPORTED_ERRORS_IN_MESSAGE
    if remaining > 0:
        lines.append(f"……另余 {remaining} 项错误，详见 details.errors。")
    return BusinessCapabilityError(
        primary["code"],
        "\n".join(lines),
        details={
            "error_count": len(errors),
            "errors": errors[:_MAX_REPORTED_ERRORS_IN_DETAILS],
        },
    )


class AttributeUpdateValidation:
    """一次提交共用平台定义与候选核验，不跨请求缓存规则。"""

    def __init__(self, platform: str, site: str, category_id: str, *,
                 timeout: Callable[[], float] = lambda: 30):
        self.platform, self.site, self.category_id, self.timeout = platform, site, category_id, timeout
        self._verified: set[tuple[str, str, str]] = set()
        try:
            record = fetch_category_record(platform, category_id, site=site, include_attributes=True, timeout_seconds=timeout())
        except Exception as exc:
            raise BusinessCapabilityError("CATEGORY_LIVE_API_FAILED", str(exc), retryable=True) from exc
        if str(record.get("category_id") or "") != category_id:
            raise BusinessCapabilityError("CATEGORY_CHANGED", "平台返回的类目与本次写入不一致，请重新查询。")
        self.all_definitions = {attr["id"]: attr for attr in category_attribute_schema(record)}

    def validate_entries(
        self,
        entries: Sequence[tuple[str, dict[str, Any], bool]],
    ) -> list[dict[str, Any]]:
        """全量收集整组（公共 + 多 SKU）属性提交的全部校验错误，一次返回、不截断首个错误。"""
        platform, site, category_id, timeout = self.platform, self.site, self.category_id, self.timeout
        all_definitions = self.all_definitions
        definitions_by_scope = {
            False: {
                key: attr
                for key, attr in all_definitions.items()
                if attribute_write_scope(platform, attr) == "common"
            },
            True: {
                key: attr
                for key, attr in all_definitions.items()
                if attribute_write_scope(platform, attr) == "sku"
            },
        }
        collected: list[dict[str, Any]] = []
        error_index_by_key: dict[tuple[str, str, str, str], int] = {}
        candidates: list[tuple[str, dict[str, Any], str, bool]] = []

        def _record_error(
            code: str,
            attr_id: str,
            message: str,
            *,
            sku_scope: bool,
            sku_id: str,
            definition: dict[str, Any] | None = None,
        ) -> None:
            scope = "sku" if sku_scope else "common"
            dedup_key = (code, attr_id, scope, message)
            existing_idx = error_index_by_key.get(dedup_key)
            if existing_idx is not None:
                entry = collected[existing_idx]
                if sku_id:
                    entry["sku_count"] = int(entry.get("sku_count") or 0) + 1
                    sku_ids = entry.setdefault("sku_ids", [])
                    if sku_id not in sku_ids and len(sku_ids) < _MAX_SAMPLE_SKU_IDS:
                        sku_ids.append(sku_id)
                return
            item: dict[str, Any] = {
                "code": code,
                "attribute_id": attr_id,
                "scope": scope,
                "message": message,
            }
            if definition is not None:
                item["write_format"] = category_attribute_write_format(definition)
            if sku_id:
                item["sku_ids"] = [sku_id]
                item["sku_count"] = 1
            error_index_by_key[dedup_key] = len(collected)
            collected.append(item)

        last_definitions: list[dict[str, Any]] = []
        for sku_id, updates, sku_scope in entries:
            definitions = definitions_by_scope[sku_scope]
            last_definitions = list(definitions.values())
            for attr_id, value in updates.items():
                if attribute_write_scope(platform, all_definitions.get(attr_id, {"id": attr_id})) == "managed":
                    _record_error(
                        "ATTRIBUTE_MANAGED_BY_DRAFT",
                        attr_id,
                        f"属性 {attr_id} 由草稿或 SKU 的包装、编码及刊登设置派生，不能作为类目属性写入；请读取对应资料，缺失时向用户说明。",
                        sku_scope=sku_scope,
                        sku_id=sku_id,
                    )
                    continue
                definition = definitions.get(attr_id)
                if definition is None:
                    actual_scope = (
                        attribute_write_scope(platform, all_definitions[attr_id])
                        if attr_id in all_definitions
                        else ""
                    )
                    scope_hint = (
                        f"（该属性实际 write_scope={actual_scope}）"
                        if actual_scope in {"common", "sku"}
                        else ""
                    )
                    _record_error(
                        "ATTRIBUTE_OUTSIDE_SCOPE",
                        attr_id,
                        f"属性 {attr_id} 不属于当前类目的可写{'SKU 差异' if sku_scope else '公共'}属性{scope_hint}。",
                        sku_scope=sku_scope,
                        sku_id=sku_id,
                    )
                    continue
                if value is None:
                    continue
                constraint_error = category_attribute_constraint_error(definition, value)
                if constraint_error:
                    _record_error(
                        "ATTRIBUTE_VALUE_INVALID",
                        attr_id,
                        f"{definition.get('name') or attr_id}（{attr_id}）：{constraint_error}",
                        sku_scope=sku_scope,
                        sku_id=sku_id,
                        definition=definition,
                    )
                    continue
                format_error = category_attribute_text_format_error(definition, value)
                if format_error:
                    _record_error(
                        "ATTRIBUTE_TEXT_FORMAT_INVALID",
                        attr_id,
                        f"属性 {attr_id}：{format_error}",
                        sku_scope=sku_scope,
                        sku_id=sku_id,
                        definition=definition,
                    )
                    continue
                if isinstance(value, dict) and isinstance(value.get("values"), list) and not all(
                    isinstance(item, dict) for item in value["values"]
                ):
                    _record_error(
                        "ATTRIBUTE_VALUE_INVALID",
                        attr_id,
                        _attribute_value_invalid_message(attr_id, definition, value),
                        sku_scope=sku_scope,
                        sku_id=sku_id,
                        definition=definition,
                    )
                    continue
                if not category_attribute_value_is_valid(definition, value):
                    _record_error(
                        "ATTRIBUTE_VALUE_INVALID",
                        attr_id,
                        _attribute_value_invalid_message(attr_id, definition, value),
                        sku_scope=sku_scope,
                        sku_id=sku_id,
                        definition=definition,
                    )
                    continue
                if str(platform or "").strip().lower() in FOREIGN_MARKET_PLATFORMS:
                    cjk_text = unverified_cjk_attribute_text(value)
                    if cjk_text:
                        snippet = cjk_text if len(cjk_text) <= 40 else cjk_text[:37] + "…"
                        _record_error(
                            "ATTRIBUTE_LANGUAGE_INVALID",
                            attr_id,
                            f"属性 {attr_id}（{definition.get('name') or attr_id}）不能在 {platform} 外语平台直接写入中文“{snippet}”；请优先拆解到对应结构化规格字段或翻译为目标市场语言后再提交。",
                            sku_scope=sku_scope,
                            sku_id=sku_id,
                            definition=definition,
                        )
                        continue
                if isinstance(value, dict) and isinstance(value.get("values"), list):
                    for item in value["values"]:
                        if category_attribute_value_mode(definition) == "strict_enum" or item.get("dictionary_value_id"):
                            candidates.append((attr_id, item, sku_id, sku_scope))

        # 先检查整批字段作用域与格式，有本地错误时直接全部返回，避免无意义的枚举网络请求。
        if collected:
            raise _format_collected_validation_error(collected)

        failed_candidates: dict[tuple[str, str, str], BusinessCapabilityError] = {}
        for attr_id, item, sku_id, sku_scope in candidates:
            key = (attr_id, str(item.get("dictionary_value_id")), str(item["value"]))
            if key in self._verified:
                continue
            cached_err = failed_candidates.get(key)
            if cached_err is not None:
                _record_error(
                    cached_err.code,
                    attr_id,
                    str(cached_err),
                    sku_scope=sku_scope,
                    sku_id=sku_id,
                    definition=all_definitions.get(attr_id),
                )
                continue
            try:
                _verify_candidate(platform, site, category_id, attr_id, item, timeout)
            except BusinessCapabilityError as exc:
                if exc.code == "CATEGORY_LIVE_API_FAILED":
                    raise
                failed_candidates[key] = exc
                _record_error(
                    exc.code,
                    attr_id,
                    str(exc),
                    sku_scope=sku_scope,
                    sku_id=sku_id,
                    definition=all_definitions.get(attr_id),
                )
                continue
            self._verified.add(key)

        if collected:
            raise _format_collected_validation_error(collected)
        return last_definitions

    def validate(self, updates: dict[str, Any], *, sku_scope: bool, sku_id: str = "") -> list[dict[str, Any]]:
        return self.validate_entries([(sku_id, updates, sku_scope)])


def validate_attribute_updates(platform: str, site: str, category_id: str,
                               updates: dict[str, Any], *, sku_scope: bool,
                               timeout: Callable[[], float] = lambda: 30) -> list[dict[str, Any]]:
    """重新取得平台规则；拒绝跨作用域字段及不真实的枚举 ID/值组合。"""
    return AttributeUpdateValidation(platform, site, category_id, timeout=timeout).validate(updates, sku_scope=sku_scope)


def _verify_candidate(platform, site, category_id, attr_id, item, timeout):
    cursor = ""
    seen = set()
    value = str(item["value"])
    # Ozon 的搜索端点不接受单字符；短值通过官方字典分页按 ID 与原文核对。
    query = "" if platform == "ozon" and len(value.strip()) < 2 else value
    # 只核对调用方给出的目标值，不做关键词推断，也不把不完整查询当作可写依据。
    for _ in range(20):
        try:
            page = fetch_category_attribute_values(platform, category_id, attr_id, site=site,
                                                   query=query, cursor=cursor, limit=100, timeout_seconds=timeout())
        except ValueError as exc:
            raise BusinessCapabilityError("ATTRIBUTE_CANDIDATE_QUERY_INVALID", str(exc), retryable=False) from exc
        except Exception as exc:
            raise BusinessCapabilityError("CATEGORY_LIVE_API_FAILED", str(exc), retryable=True) from exc
        if any(str(candidate.get("id")) == str(item.get("dictionary_value_id"))
               and str(candidate.get("value")) == str(item["value"])
               for candidate in page.get("values", [])):
            return
        cursor = str(page.get("next_cursor") or "")
        if not page.get("has_more") or not cursor or cursor in seen:
            break
        seen.add(cursor)
    raise BusinessCapabilityError("ATTRIBUTE_CANDIDATE_UNVERIFIED", f"无法确认属性 {attr_id} 的枚举 ID 与值，请重新查询平台候选；本次未写入。")


__all__ = [
    "AttributeUpdateValidation",
    "FOREIGN_MARKET_PLATFORMS",
    "unverified_cjk_attribute_text",
    "validate_attribute_updates",
]
