"""文案覆盖证明（copy_basis）与 SKU 事实漂移评估纯逻辑。

本模块仅包含无副作用的纯计算，供文案生成、草稿保存、进度投影、
草稿读取、SKU 勾选/组合保存回执、发布预检与审批快照共同复用。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import hashlib
import json
from typing import Any

from erp_web.marketplace_registry import default_marketplace_site

from .bundle_model import bundle_total_units, is_bundle_sku


COPY_BASIS_VERSION = 1
PER_SKU_TITLE_PLATFORMS = frozenset({"yandex", "ozon"})
_VALID_REVIEW_MODES = frozenset({"generated", "manual_confirmed"})


def _text(value: Any) -> str:
    return str(value if value is not None else "").strip()


def _digest(payload: Any) -> str:
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()[:16]


def _normalized_language(platform: str, language: Any) -> str:
    raw = _text(language)
    if raw:
        return raw
    plat = _text(platform).lower()
    if plat:
        return _text(default_marketplace_site(plat).get("language"))
    return ""


def _clean_options(raw: Any) -> dict[str, str]:
    if not isinstance(raw, Mapping):
        return {}
    cleaned: dict[str, str] = {}
    for key, val in raw.items():
        k = _text(key)
        v = _text(val)
        if k and v:
            cleaned[k] = v
    return cleaned


def shared_copy_digest(draft: Mapping[str, Any] | None) -> str:
    """对草稿公共文案内容（title/description/global_title）生成稳定摘要。"""
    if not isinstance(draft, Mapping):
        return ""
    title = _text(draft.get("title"))
    description = _text(draft.get("description"))
    global_title = _text(draft.get("global_title"))
    if not (title or description or global_title):
        return ""
    return _digest(
        {
            "title": title,
            "description": description,
            "global_title": global_title,
        }
    )


def sku_title_digest(title: Any) -> str:
    """对单条 SKU 独立标题生成稳定摘要；空标题返回空串。"""
    cleaned = _text(title)
    if not cleaned:
        return ""
    return _digest({"title": cleaned})


def selected_active_sku_pairs(
    product: Mapping[str, Any] | None,
    draft: Mapping[str, Any] | None,
) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    """返回当前草稿有效参与文案/发布的 (商品 SKU 事实, 草稿 SKU 行) 列表。

    当草稿尚未写入 sku_items 时（例如新建草稿前直接为商品生成文案），回退为商品全部启用 SKU；
    若草稿已存在 sku_items（包括全部取消勾选），严格只取草稿中 selected=True 且启用的 SKU。
    """
    product_skus = (
        [
            dict(sku)
            for sku in product.get("sku_items", [])
            if isinstance(sku, Mapping) and sku.get("active", True) is not False and _text(sku.get("id"))
        ]
        if isinstance(product, Mapping) and isinstance(product.get("sku_items"), list)
        else []
    )
    draft_skus = (
        [row for row in draft.get("sku_items", []) if isinstance(row, Mapping)]
        if isinstance(draft, Mapping) and isinstance(draft.get("sku_items"), list)
        else []
    )
    if not draft_skus:
        return [(sku, {}) for sku in product_skus]

    selected_rows: dict[str, dict[str, Any]] = {}
    selected_order: list[str] = []
    for row in draft_skus:
        if not row.get("selected"):
            continue
        sku_id = _text(row.get("sku_id"))
        if sku_id and sku_id not in selected_rows:
            selected_rows[sku_id] = dict(row)
            selected_order.append(sku_id)
    if not selected_rows:
        return []

    if product_skus:
        pairs: list[tuple[dict[str, Any], dict[str, Any]]] = []
        seen: set[str] = set()
        for sku in product_skus:
            sku_id = _text(sku.get("id"))
            if sku_id in selected_rows and sku_id not in seen:
                pairs.append((sku, selected_rows[sku_id]))
                seen.add(sku_id)
        return pairs

    return [({"id": sku_id}, selected_rows[sku_id]) for sku_id in selected_order]


def _canonical_bundle_components(
    sku: Mapping[str, Any],
    by_id: Mapping[str, Mapping[str, Any]],
) -> list[dict[str, Any]]:
    components: list[dict[str, Any]] = []
    for comp in sku.get("bundle_components") or []:
        if not isinstance(comp, Mapping):
            continue
        cid = _text(comp.get("sku_id"))
        if not cid:
            continue
        try:
            qty = int(comp.get("quantity") or 0)
        except (TypeError, ValueError):
            qty = 0
        child = by_id.get(cid)
        components.append(
            {
                "sku_id": cid,
                "quantity": qty,
                "name": _text(child.get("name")) if isinstance(child, Mapping) else "",
                "options": _clean_options(child.get("options")) if isinstance(child, Mapping) else {},
            }
        )
    components.sort(key=lambda item: (item["sku_id"], item["quantity"]))
    return components


def build_sku_copy_facts(
    product: Mapping[str, Any] | None,
    draft: Mapping[str, Any] | None,
    *,
    platform: str = "",
    language: str = "",
) -> dict[str, str]:
    """为每个已选启用 SKU 生成仅包含影响文案事实的稳定摘要。

    包含：SKU 身份、规格（name/options）、组合子件及数量/子件规格、平台与语言。
    明确不包含：库存、售价、采购成本、条码、包装尺寸、普通时间戳与无关图片顺序。
    """
    plat = _text(platform or (draft.get("platform") if isinstance(draft, Mapping) else "")).lower()
    lang = _normalized_language(
        plat,
        language or (draft.get("language") if isinstance(draft, Mapping) else ""),
    ).casefold()
    by_id: dict[str, Mapping[str, Any]] = {}
    if isinstance(product, Mapping) and isinstance(product.get("sku_items"), list):
        for item in product["sku_items"]:
            if isinstance(item, Mapping):
                sid = _text(item.get("id"))
                if sid:
                    by_id[sid] = item

    facts: dict[str, str] = {}
    for fact, _row in selected_active_sku_pairs(product, draft):
        sku_id = _text(fact.get("id"))
        if not sku_id:
            continue
        options = _clean_options(fact.get("options"))
        if is_bundle_sku(fact):
            components = _canonical_bundle_components(fact, by_id)
            payload: dict[str, Any] = {
                "sku_id": sku_id,
                "platform": plat,
                "language": lang,
                "is_bundle": True,
                "options": options,
                "total_units": sum(item["quantity"] for item in components),
                "bundle_components": components,
            }
        else:
            payload = {
                "sku_id": sku_id,
                "platform": plat,
                "language": lang,
                "is_bundle": False,
                "name": _text(fact.get("name")),
                "options": options,
            }
        facts[sku_id] = _digest(payload)
    return facts


def normalize_copy_basis(value: Any) -> dict[str, Any]:
    """归一化持久化的 copy_basis；非法或空结构返回空字典。"""
    if not isinstance(value, Mapping) or not value:
        return {}
    try:
        version = int(value.get("version") or 0)
    except (TypeError, ValueError):
        return {}
    if version != COPY_BASIS_VERSION:
        return {}
    platform = _text(value.get("platform")).lower()
    language = _normalized_language(platform, value.get("language"))
    raw_facts = value.get("sku_facts")
    sku_facts: dict[str, str] = {}
    if isinstance(raw_facts, Mapping):
        for key, digest_val in raw_facts.items():
            sid = _text(key)
            dig = _text(digest_val)
            if sid and dig:
                sku_facts[sid] = dig
    shared_digest = _text(value.get("shared_copy_digest"))
    raw_titles = value.get("sku_title_digests")
    sku_title_digests: dict[str, str] = {}
    if isinstance(raw_titles, Mapping):
        for key, digest_val in raw_titles.items():
            sid = _text(key)
            if sid:
                sku_title_digests[sid] = _text(digest_val)
    review_mode = _text(value.get("review_mode")).lower()
    if review_mode not in _VALID_REVIEW_MODES:
        review_mode = "generated"
    if not platform and not sku_facts and not shared_digest:
        return {}
    return {
        "version": COPY_BASIS_VERSION,
        "platform": platform,
        "language": language,
        "sku_facts": sku_facts,
        "shared_copy_digest": shared_digest,
        "sku_title_digests": sku_title_digests,
        "review_mode": review_mode,
    }


def build_copy_basis(
    product: Mapping[str, Any] | None,
    draft: Mapping[str, Any],
    *,
    platform: str = "",
    language: str = "",
    review_mode: str = "generated",
    sku_facts: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """构建当前草稿的文案事实覆盖证明（copy_basis）。"""
    plat = _text(platform or draft.get("platform")).lower()
    lang = _normalized_language(plat, language or draft.get("language"))
    facts = (
        {_text(k): _text(v) for k, v in sku_facts.items() if _text(k) and _text(v)}
        if sku_facts is not None
        else build_sku_copy_facts(product, draft, platform=plat, language=lang)
    )
    selected_rows_by_id: dict[str, Mapping[str, Any]] = {}
    for row in draft.get("sku_items") if isinstance(draft.get("sku_items"), list) else []:
        if isinstance(row, Mapping) and row.get("selected"):
            sid = _text(row.get("sku_id"))
            if sid:
                selected_rows_by_id[sid] = row
    title_digests = {
        sid: sku_title_digest(selected_rows_by_id.get(sid, {}).get("title"))
        for sid in facts
    }
    mode = review_mode if review_mode in _VALID_REVIEW_MODES else "generated"
    return {
        "version": COPY_BASIS_VERSION,
        "platform": plat,
        "language": lang,
        "sku_facts": facts,
        "shared_copy_digest": shared_copy_digest(draft),
        "sku_title_digests": title_digests,
        "review_mode": mode,
    }


def validate_generated_sku_titles(
    raw_sku_titles: Any,
    expected_sku_ids: Sequence[str],
    *,
    require_all: bool,
    title_limit: int | None = None,
) -> dict[str, str]:
    """严格校验模型或外部写入的逐 SKU 标题；缺漏、空值、重复、未知 ID 或超长直接报错拒绝。"""
    expected = list(dict.fromkeys(_text(sid) for sid in expected_sku_ids if _text(sid)))
    expected_set = set(expected)

    if raw_sku_titles is None:
        if require_all and expected:
            raise ValueError(
                f"多 SKU 文案结果缺少逐 SKU 独立标题（sku_titles），缺失 {len(expected)} 个 SKU："
                + "、".join(expected[:5])
            )
        return {}

    entries: list[tuple[str, str]] = []
    if isinstance(raw_sku_titles, Mapping):
        for key, value in raw_sku_titles.items():
            entries.append((_text(key), _text(value)))
    elif isinstance(raw_sku_titles, list):
        for item in raw_sku_titles:
            if not isinstance(item, Mapping):
                raise ValueError("sku_titles 列表元素必须是包含 sku_id 和 title 的对象。")
            entries.append((_text(item.get("sku_id")), _text(item.get("title"))))
    else:
        raise ValueError("sku_titles 必须是对象或列表。")

    if require_all and not entries and expected:
        raise ValueError(
            f"多 SKU 文案结果 sku_titles 为空，缺失 {len(expected)} 个 SKU 的独立标题："
            + "、".join(expected[:5])
        )

    normalized: dict[str, str] = {}
    duplicates: list[str] = []
    unknown: list[str] = []
    empty_keys = 0
    empty_titles: list[str] = []
    too_long: list[str] = []

    for sku_id, title in entries:
        if not sku_id:
            empty_keys += 1
            continue
        if sku_id in normalized:
            duplicates.append(sku_id)
            continue
        if expected_set and sku_id not in expected_set:
            unknown.append(sku_id)
            continue
        if not title:
            empty_titles.append(sku_id)
            continue
        if title_limit is not None and title_limit > 0 and len(title) > title_limit:
            too_long.append(f"{sku_id}({len(title)}>{title_limit})")
            continue
        normalized[sku_id] = title

    reasons: list[str] = []
    if empty_keys:
        reasons.append(f"包含 {empty_keys} 条空 sku_id")
    if duplicates:
        reasons.append("包含重复 sku_id：" + "、".join(dict.fromkeys(duplicates)))
    if unknown:
        reasons.append("包含不属于当前已选范围的未知 sku_id：" + "、".join(dict.fromkeys(unknown)))
    if empty_titles:
        reasons.append("以下 sku_id 的独立标题为空：" + "、".join(dict.fromkeys(empty_titles)))
    if too_long:
        reasons.append("以下 sku_id 标题超出平台长度上限：" + "、".join(too_long))
    if require_all and expected:
        missing = [sid for sid in expected if sid not in normalized]
        if missing:
            reasons.append("缺少以下已选 SKU 的独立标题：" + "、".join(missing))

    if reasons:
        raise ValueError("逐 SKU 标题校验失败，已拒绝写入：" + "；".join(reasons))
    return normalized


def _issue(
    code: str,
    field: str,
    message: str,
    next_action: str,
    *,
    severity: str = "error",
    affected_sku_ids: Sequence[str] = (),
) -> dict[str, Any]:
    item: dict[str, Any] = {
        "code": code,
        "field": field,
        "message": message,
        "severity": severity,
        "next_action": next_action,
    }
    cleaned_ids = [sid for sid in dict.fromkeys(_text(s) for s in affected_sku_ids) if sid]
    if cleaned_ids:
        item["affected_sku_ids"] = cleaned_ids
    return item


def effective_sku_title_entries(
    product: Mapping[str, Any] | None,
    draft: Mapping[str, Any] | None,
    *,
    platform: str = "",
) -> dict[str, dict[str, str]]:
    """返回每个已选 SKU 实际发布生效的标题与来源（sku_title 或 draft_title）。"""
    plat = _text(platform or (draft.get("platform") if isinstance(draft, Mapping) else "")).lower()
    draft_title = _text(draft.get("title") if isinstance(draft, Mapping) else "")
    per_sku = plat in PER_SKU_TITLE_PLATFORMS
    result: dict[str, dict[str, str]] = {}
    for fact, row in selected_active_sku_pairs(product, draft):
        sku_id = _text(fact.get("id"))
        if not sku_id:
            continue
        sku_title = _text(row.get("title")) if per_sku else ""
        if sku_title:
            result[sku_id] = {"title": sku_title, "title_source": "sku_title"}
        else:
            result[sku_id] = {"title": draft_title, "title_source": "draft_title"}
    return result


def evaluate_copy_coverage(
    product: Mapping[str, Any] | None,
    draft: Mapping[str, Any] | None,
    *,
    platform: str = "",
    language: str = "",
) -> dict[str, Any]:
    """评估当前草稿文案对已选 SKU 与商品事实的覆盖状态，返回确定性 error/warning。"""
    draft_map = draft if isinstance(draft, Mapping) else {}
    plat = _text(platform or draft_map.get("platform")).lower()
    lang = _normalized_language(plat, language or draft_map.get("language"))
    per_sku_platform = plat in PER_SKU_TITLE_PLATFORMS

    pairs = selected_active_sku_pairs(product, draft_map)
    selected_ids = [_text(fact.get("id")) for fact, _ in pairs if _text(fact.get("id"))]
    selected_set = set(selected_ids)
    has_title = bool(_text(draft_map.get("title")))
    has_description = bool(_text(draft_map.get("description")))

    basis = normalize_copy_basis(draft_map.get("copy_basis"))
    raw_legacy_ids = draft_map.get("copy_sku_ids")
    legacy_copy_sku_ids = [
        _text(sid)
        for sid in (raw_legacy_ids if isinstance(raw_legacy_ids, list) else [])
        if _text(sid)
    ]

    titled_sku_ids = [_text(fact.get("id")) for fact, row in pairs if _text(fact.get("id")) and _text(row.get("title"))]
    untitled_sku_ids = [_text(fact.get("id")) for fact, row in pairs if _text(fact.get("id")) and not _text(row.get("title"))]
    bundle_pairs = [(fact, row) for fact, row in pairs if is_bundle_sku(fact)]
    untitled_bundle_ids = [
        _text(fact.get("id"))
        for fact, row in bundle_pairs
        if _text(fact.get("id")) and not _text(row.get("title"))
    ]
    unit_counts = {bundle_total_units(fact) for fact, _ in pairs}

    current_facts = build_sku_copy_facts(product, draft_map, platform=plat, language=lang)
    current_shared_digest = shared_copy_digest(draft_map)
    current_title_digests = {
        _text(fact.get("id")): sku_title_digest(row.get("title"))
        for fact, row in pairs
        if _text(fact.get("id"))
    }

    basis_facts = basis.get("sku_facts") if isinstance(basis.get("sku_facts"), dict) else {}
    basis_title_digests = basis.get("sku_title_digests") if isinstance(basis.get("sku_title_digests"), dict) else {}
    basis_platform = _text(basis.get("platform")).lower()
    basis_lang = _normalized_language(basis_platform or plat, basis.get("language"))

    platform_changed = bool(basis and basis_platform and plat and basis_platform != plat)
    language_changed = bool(basis and basis_lang and lang and basis_lang.casefold() != lang.casefold())

    if basis:
        proof_level = "copy_basis"
        covered_sku_ids = list(basis_facts.keys())
        added_sku_ids = [sid for sid in selected_ids if sid not in basis_facts]
        removed_sku_ids = [sid for sid in basis_facts if sid not in selected_set]
        changed_fact_sku_ids = [
            sid
            for sid in selected_ids
            if sid in basis_facts and basis_facts[sid] != current_facts.get(sid)
        ]
    elif legacy_copy_sku_ids:
        proof_level = "legacy_sku_ids"
        covered_sku_ids = list(legacy_copy_sku_ids)
        legacy_set = set(legacy_copy_sku_ids)
        added_sku_ids = [sid for sid in selected_ids if sid not in legacy_set]
        removed_sku_ids = [sid for sid in legacy_copy_sku_ids if sid not in selected_set]
        changed_fact_sku_ids = []
    else:
        proof_level = "none"
        covered_sku_ids = []
        added_sku_ids = []
        removed_sku_ids = []
        changed_fact_sku_ids = []

    text_modified_since_basis = bool(
        basis
        and (
            basis.get("shared_copy_digest") != current_shared_digest
            or any(
                basis_title_digests.get(sid, "") != current_title_digests.get(sid, "")
                for sid in selected_ids
                if sid in basis_facts
            )
        )
    )
    manual_confirmed_complete = bool(
        basis
        and basis.get("review_mode") == "manual_confirmed"
        and has_title
        and has_description
        and not platform_changed
        and not language_changed
        and not added_sku_ids
        and not changed_fact_sku_ids
        and not removed_sku_ids
        and not text_modified_since_basis
    )

    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    has_any_copy_context = bool(
        has_title or has_description or titled_sku_ids or basis or legacy_copy_sku_ids
    )

    if selected_ids and has_any_copy_context and not manual_confirmed_complete:
        # 1. 多 SKU 逐 SKU 标题部分缺失（或 AI 多规格文案漏写独立标题）
        if per_sku_platform and len(selected_ids) > 1 and untitled_sku_ids:
            ai_generated_missing_all = bool(
                basis
                and basis.get("review_mode") == "generated"
                and not added_sku_ids
                and not changed_fact_sku_ids
            )
            if titled_sku_ids or ai_generated_missing_all:
                errors.append(
                    _issue(
                        "SKU_TITLE_INCOMPLETE",
                        "sku_items",
                        (
                            f"同草稿已有 {len(titled_sku_ids)} 个已选 SKU 设置了独立标题，但另有 "
                            f"{len(untitled_sku_ids)} 个已选 SKU 标题为空，发布时会回退为主标题导致规格或套装信息缺失"
                            if titled_sku_ids
                            else f"多 SKU 文案有 {len(untitled_sku_ids)} 个已选 SKU 缺少独立标题，请补齐逐 SKU 标题"
                        ),
                        "请用 copy_generate / copy_generate_batch 重新生成文案，或在草稿编辑页为缺失的 SKU 补齐独立标题并核对文案",
                        affected_sku_ids=untitled_sku_ids,
                    )
                )

        # 2. 目标平台或语言变化
        if platform_changed or language_changed:
            errors.append(
                _issue(
                    "COPY_SKU_SCOPE_STALE",
                    "title",
                    "草稿的目标平台或文案语言在文案核对后发生变化，当前文案可能与目标站点不符",
                    "请用 copy_generate / copy_generate_batch 按当前平台与语言重新生成文案，或在草稿编辑页核对并确认文案",
                    affected_sku_ids=selected_ids,
                )
            )

        # 3. 核对后新增或替换选中 SKU
        if added_sku_ids:
            errors.append(
                _issue(
                    "COPY_SKU_SCOPE_STALE",
                    "title",
                    f"文案生成或核对后新增/替换了 {len(added_sku_ids)} 个已选 SKU，当前主标题、描述或逐 SKU 标题未覆盖新增规格/组合",
                    "请用 copy_generate / copy_generate_batch 重新生成文案与逐 SKU 标题，或在草稿编辑页核对并确认文案",
                    affected_sku_ids=added_sku_ids,
                )
            )

        # 4. 原 SKU ID 影响文案的规格或组合件数发生变化
        if changed_fact_sku_ids:
            errors.append(
                _issue(
                    "COPY_SKU_FACTS_CHANGED",
                    "title",
                    f"已有 {len(changed_fact_sku_ids)} 个已选 SKU 的规格或组合构成在文案核对后发生变化，当前文案可能与实物规格/件数不符",
                    "请用 copy_generate / copy_generate_batch 重新生成文案与逐 SKU 标题，或在草稿编辑页核对并确认文案",
                    affected_sku_ids=changed_fact_sku_ids,
                )
            )

        # 5. 多种组合件数共用未经核对标题存在错货风险（不误杀单 SKU 或已手工核对完整 copy_basis）
        if (
            per_sku_platform
            and len(selected_ids) > 1
            and untitled_bundle_ids
            and (len(unit_counts) > 1 or bool(_text(draft_map.get("copy_generated_at"))) or bool(basis))
            and not any(err["code"] in {"SKU_TITLE_INCOMPLETE", "COPY_SKU_SCOPE_STALE", "COPY_SKU_FACTS_CHANGED"} for err in errors)
        ):
            errors.append(
                _issue(
                    "BUNDLE_SKU_TITLE_MISSING",
                    "title",
                    f"多 SKU 草稿包含 {len(untitled_bundle_ids)} 个未填写独立标题的组合 SKU，共用主标题存在件数/套装错货风险",
                    "请用 copy_generate / copy_generate_batch 为全部已选 SKU 重新生成文案与逐 SKU 标题，或在编辑页补齐并确认文案",
                    affected_sku_ids=untitled_bundle_ids,
                )
            )

        # 6. 非阻断 warning：仅取消勾选部分 SKU 且剩余事实未变
        if removed_sku_ids and not added_sku_ids and not changed_fact_sku_ids and not platform_changed and not language_changed:
            warnings.append(
                _issue(
                    "COPY_SKU_SCOPE_REDUCED",
                    "description",
                    f"文案生成后取消勾选了 {len(removed_sku_ids)} 个 SKU，剩余规格事实未变；建议复核共用主标题与描述是否仍准确",
                    "如共用描述仍提及已取消的规格，请更新描述或重新生成文案",
                    severity="warning",
                )
            )

        # 7. 非阻断 warning：无 copy_basis 的历史普通多 SKU 共用主标题
        if (
            per_sku_platform
            and len(selected_ids) > 1
            and not basis
            and has_title
            and has_description
            and not titled_sku_ids
            and not errors
        ):
            warnings.append(
                _issue(
                    "COPY_MULTI_SKU_SHARED_TITLE",
                    "title",
                    f"当前多 SKU 草稿（{len(selected_ids)} 个规格）尚未设置逐 SKU 独立标题，各规格将共用主标题发布",
                    "建议生成逐 SKU 独立标题或在草稿编辑页核对确认当前文案",
                    severity="warning",
                    affected_sku_ids=selected_ids,
                )
            )

    if not (has_title and has_description):
        status = "missing"
        summary = "尚未填写完整标题与描述"
    elif errors:
        status = "stale"
        summary = errors[0]["message"]
    elif warnings:
        status = "warning"
        summary = warnings[0]["message"]
    else:
        status = "valid"
        summary = (
            "文案已人工核对覆盖当前规格"
            if basis.get("review_mode") == "manual_confirmed"
            else ("目标语言文案已覆盖当前规格" if basis else "标题与描述已填写")
        )

    return {
        "status": status,
        "valid": bool(has_title and has_description and not errors),
        "blocking": bool(errors),
        "proof_level": proof_level,
        "review_mode": _text(basis.get("review_mode")),
        "has_copy_basis": bool(basis),
        "covered_sku_ids": covered_sku_ids,
        "selected_sku_ids": selected_ids,
        "added_sku_ids": added_sku_ids,
        "removed_sku_ids": removed_sku_ids,
        "changed_fact_sku_ids": changed_fact_sku_ids,
        "missing_title_sku_ids": untitled_sku_ids if per_sku_platform and len(selected_ids) > 1 else [],
        "untitled_bundle_sku_ids": untitled_bundle_ids,
        "platform_changed": platform_changed,
        "language_changed": language_changed,
        "text_modified_since_basis": text_modified_since_basis,
        "errors": errors,
        "warnings": warnings,
        "summary": summary,
    }


__all__ = [
    "COPY_BASIS_VERSION",
    "PER_SKU_TITLE_PLATFORMS",
    "build_copy_basis",
    "build_sku_copy_facts",
    "effective_sku_title_entries",
    "evaluate_copy_coverage",
    "normalize_copy_basis",
    "selected_active_sku_pairs",
    "shared_copy_digest",
    "sku_title_digest",
    "validate_generated_sku_titles",
]
