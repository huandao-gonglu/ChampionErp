"""套图方案组装（预设直出 / 主 AI 规划）、SKU 缺图分类检测与单页生成；不持有草稿引用或任务调度。"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
from typing import Any

from erp_web.product_model.bundle_model import (
    build_bundle_basis,
    bundle_signature,
    format_bundle_label,
    is_bundle_sku,
)
from erp_web.schemas.image_sets import (
    CustomImageSetPageSpec,
    ImageSetCommonStrategy,
    ImageSetPage,
    ImageSetPlan,
    ImageSetRole,
    MAX_IMAGE_SET_REFERENCES,
    MAX_SYNTHESIZED_SKU_REFERENCES,
    SkuVisualSpec,
)
from . import (
    ai_gateway,
    gemini_canvas_runtime,
    image_input_optimizer,
    image_preset_service,
    image_service,
    image_translate_service,
)

_VALID_ROLES: frozenset[str] = frozenset({"main", "detail", "scene", "selling_point", "material", "size", "package"})

# 纯尺码类维度：同外观不同尺码在缺图合成时合并为 1 组，避免重复绘制多张相同图片。
_PURE_SIZE_KEYS = frozenset({
    "尺码", "码数", "鞋码", "服装尺码", "号型", "尺码/规格", "size", "sizes", "shoe size", "clothing size",
    "размер", "размер одежды", "размер обуви", "talla", "talle",
})
_PAREN_NOTE_RE = re.compile(r"[（(\[【]([^）)\]】]{1,40})[）)\]】]")
_PURE_SIZE_VALUE_RE = re.compile(
    r"^(?:xxxs|xxs|xs|s|m|l|xl|xxl|xxxl|xxxxl|[2-6]xl|free\s*size|one\s*size|均码|通码|"
    r"(?:xxs|xs|s|m|l|xl|xxl|[2-6]xl)\s*[-~/－—]\s*(?:xs|s|m|l|xl|xxl|xxxl|[2-6]xl)|"
    r"(?:eu|us|uk|cn|ru)?\s*(?:[1-6]\d(?:\.5)?)(?:\s*[-~/－—]\s*(?:[1-6]\d(?:\.5)?))?\s*(?:码|号|#)?|"
    r"(?:1[0-9]{2}|[5-9]\d)(?:\s*[-~/－—]\s*(?:1[0-9]{2}|[5-9]\d))?\s*(?:cm|码|号)?)$",
    re.IGNORECASE,
)

# 明确视觉特征（颜色 / 数量件数 / 组合材质形态），满足其一即认为文本事实足以指导预设合成。
_VISUAL_COLOR_RE = re.compile(
    r"(红|橙|黄|绿|蓝|紫|黑|白|灰|粉|棕|咖|金|银|米|杏|青|透明|彩|卡其|酒红|藏青|薄荷|香槟|玫瑰|"
    r"原木|木纹|奶白|米白|墨绿|浅灰|深灰|深蓝|浅蓝|宝蓝|天蓝|湖蓝|咖啡|焦糖|古铜|枪灰|幻彩|玫红|浅粉|深棕|米黄|象牙|"
    r"\b(?:black|white|red|blue|green|yellow|pink|purple|gray|grey|brown|beige|gold|golden|silver|orange|"
    r"clear|transparent|navy|khaki|cream|wood|rose|mint|ivory|bronze|cyan|teal|violet|burgundy|champagne|multicolor)\b|"
    r"черн\w*|бел\w*|красн\w*|син\w*|голуб\w*|зелен\w*|желт\w*|розов\w*|фиолет\w*|сер\w*|коричнев\w*|беж\w*|золот\w*|серебр\w*|оранж\w*|прозрачн\w*|"
    r"\b(?:negro|blanco|rojo|azul|verde|amarillo|rosa|morado|gris|marr[oó]n|beige|dorado|plateado|naranja|transparente)\b)",
    re.IGNORECASE,
)
_VISUAL_QUANTITY_RE = re.compile(
    r"(?:\d+\s*(?:个装?|件装?|只装?|支装?|把|双|对|条|根|盒|瓶|罐|片|张|颗|粒|卷|组|套|袋|包|入|"
    r"pcs?|pieces?|pack|packs|set|sets|pair|pairs|шт|набор|комплект|pzas?|piezas?)\b|"
    r"[一二两三四五六七八九十]\s*(?:个装?|件装?|只装?|支装?|把|双|对|条|盒|瓶|套|组))",
    re.IGNORECASE,
)
_VISUAL_FEATURE_RE = re.compile(
    r"(套装|礼盒|带盖|无盖|双层|三层|单层|加厚|加绒|高帮|低帮|加长|加宽|长款|短款|圆形|方形|椭圆|透明|磨砂|条纹|格子|纯色|印花|碎花|"
    r"不锈钢|硅胶|玻璃|陶瓷|木质|实木|皮革|棉麻|帆布|尼龙|铝合金|碳纤维|折叠|便携|挂壁|立式|桌面|双面|单面|带灯|充电款|插电款|电池款|"
    r"支架|收纳盒|收纳袋|替换芯|滤芯|\+|＋)",
    re.IGNORECASE,
)
_AMBIGUOUS_ONLY_RE = re.compile(
    r"^(?:(?:款式?|款|型号|版本|套餐|组合|选项|规格|配置|颜色|分类|默认|标准|常规|基础|普通|升级|豪华|旗舰|至尊|高配|低配|随机|主图|"
    r"style|type|model|option|variant|version|kit|combo|default|standard|basic|pro|plus|max|edition|color|sku)"
    r"[\s#_-]*[a-z0-9一二三四五六七八九十甲乙丙丁]{0,4}(?:款|号|版|型)?[\s/+、，,-]*)+$",
    re.IGNORECASE,
)
_PURE_CODE_RE = re.compile(r"^[a-z0-9#._/\-\s]{1,24}$", re.IGNORECASE)


def reference_path(app_dir, source):
    return next((candidate for key in ("path", "local_path")
                 if (candidate := image_service.resolve_local_path(str(source.get(key) or ""), app_dir))
                 and candidate.is_file()), None)


def reference_content(app_dir, sources):
    """校验全部参考素材存在且符合大小上限。"""
    checked = []
    for source in sources:
        path = reference_path(app_dir, source)
        if path is None:
            raise ValueError("部分参考素材没有本地图片，请先采集下载或上传后再生成套图。")
        size = path.stat().st_size
        if size <= 0 or size > image_translate_service.MAX_PROVIDER_IMAGE_BYTES:
            raise ValueError("参考素材为空或超过 20 MB，请重新上传。")
        checked.append({"id": str(source["id"]), "path": path})
    return checked


_NON_VISUAL_ATTR_KEYS = frozenset({
    "minorderquantity", "unit", "moq", "货号", "商品编码", "条形码", "海关编码",
    "产地", "货源类别", "是否跨境出口专供货源", "主要下游平台", "主要销售地区",
    "有可授权的自有品牌", "是否进口", "是否专利货源", "加工定制", "加印logo",
    "厂家", "供应商", "发货地", "起订量", "库存", "装箱数",
})
_MULTI_SKU_VARIANT_ATTR_KEYS = frozenset({"型号", "规格", "规格型号", "品牌型号", "颜色分类", "套餐类型"})


def visual_facts(product: dict[str, Any], draft: dict[str, Any], sku_ids: list[str] | None = None) -> str:
    """精简视觉事实 JSON：只给生图模型画面必需的商品与规格事实，剔除冗长无关 ERP 字段。"""
    source = product.get("source") if isinstance(product.get("source"), dict) else {}
    all_selected_ids = {row["sku_id"] for row in draft.get("sku_items", []) if row.get("selected")}
    selected_ids = set(all_selected_ids)
    if sku_ids is not None:
        selected_ids &= set(sku_ids)
    skus = []
    for row in product.get("sku_items", []):
        if row["id"] not in selected_ids or not row.get("active", True):
            continue
        name = str(row.get("name") or "").strip()
        entry: dict[str, Any] = {"名称": name or str(row["id"])}
        if isinstance(row.get("options"), dict):
            extra_options = {
                str(k).strip(): str(v).strip()
                for k, v in row["options"].items()
                if str(k).strip() and str(v).strip() and str(v).strip() != name
            }
            if extra_options:
                entry["选项"] = extra_options
        if is_bundle_sku(row):
            basis = build_bundle_basis(product, row)
            entry["是否组合"] = True
            entry["总件数"] = basis["total_units"]
            entry["组合明细"] = [
                {
                    "名称": comp["name"] or comp["sku_id"],
                    **({"选项": comp["options"]} if comp.get("options") else {}),
                    "数量": comp["quantity"],
                }
                for comp in basis.get("components") or []
            ]
        skus.append(entry)
    raw_attrs = source.get("attributes") if isinstance(source.get("attributes"), dict) else {}
    draft_attrs = draft.get("attributes") if isinstance(draft.get("attributes"), dict) else {}
    multi_sku = len(all_selected_ids) > 1
    compact_attrs: dict[str, Any] = {}
    for key, value in {**raw_attrs, **draft_attrs}.items():
        key_text = str(key or "").strip()
        key_lower = key_text.lower()
        if not key_text or key_text.isdigit() or key_lower in _NON_VISUAL_ATTR_KEYS:
            continue
        if multi_sku and key_lower in _MULTI_SKU_VARIANT_ATTR_KEYS:
            continue
        text = str(value).strip() if not isinstance(value, (dict, list)) else json.dumps(value, ensure_ascii=False)
        if not text or len(text) > 120:
            continue
        compact_attrs[key_text] = text
        if len(compact_attrs) >= 12:
            break
    platform = str(draft.get("platform") or "").strip()
    target_language = image_preset_service.human_target_language(str(draft.get("language") or ""), platform)
    payload: dict[str, Any] = {
        "商品名称": str(draft.get("title") or product.get("name") or source.get("title") or "").strip()[:160],
        "平台": platform,
        "目标语言": target_language,
    }
    if compact_attrs:
        payload["核心属性"] = compact_attrs
    if skus:
        payload["规格范围"] = skus[:12]
    return json.dumps(payload, ensure_ascii=False)


def _source_content_sha256(
    source_item: dict[str, Any] | None,
    *,
    app_dir: Any = None,
    hash_cache: dict[Path, str] | None = None,
) -> str:
    if not isinstance(source_item, dict):
        return ""
    recorded = str(source_item.get("content_sha256") or "").strip().lower()
    if recorded:
        return recorded
    path = reference_path(app_dir, source_item) if app_dir is not None else None
    if path is None:
        for key in ("path", "local_path"):
            raw_path = str(source_item.get(key) or "").strip()
            if not raw_path:
                continue
            candidate = Path(raw_path)
            if candidate.is_absolute() and candidate.is_file():
                path = candidate
                break
    if path is None:
        return ""
    if hash_cache is not None and path in hash_cache:
        return hash_cache[path]
    try:
        digest = hashlib.sha256(path.read_bytes()).hexdigest().lower()
    except OSError:
        digest = ""
    if hash_cache is not None:
        hash_cache[path] = digest
    return digest


def sku_image_targets(
    product: dict[str, Any],
    draft: dict[str, Any],
    sku_ids: list[str],
    *,
    app_dir: Any = None,
) -> list[dict[str, Any]]:
    """可信的已绑图 SKU 范围与原图归属；共用同图（含内容 SHA-256 相同）的规格合并为一个生成目标。"""
    if len(set(sku_ids)) != len(sku_ids):
        raise ValueError("SKU 选择不能重复。")
    requested = set(sku_ids)
    products = {row["id"]: row for row in product.get("sku_items", []) if row.get("active", True)}
    pool = {item["id"]: item for item in product.get("source", {}).get("image_pool", [])}
    groups: dict[str, dict[str, Any]] = {}
    found: set[str] = set()
    hash_cache: dict[Path, str] = {}
    for row in draft.get("sku_items", []):
        sku_id = row["sku_id"]
        if sku_id not in requested or not row.get("selected") or sku_id not in products:
            continue
        sku = products[sku_id]
        override = row.get("overrides", {}).get("image_asset_id")
        source_id = sku.get("image_asset_id", "") if override is None else override
        if not source_id:
            continue
        sha = _source_content_sha256(pool.get(source_id), app_dir=app_dir, hash_cache=hash_cache)
        base_key = f"sha:{sha}" if sha else f"id:{source_id}"
        b_sig = bundle_signature(sku)
        group_key = f"{base_key}|bundle:{b_sig}" if b_sig else base_key
        group = groups.setdefault(group_key, {"source_id": source_id, "sku_ids": [], "names": []})
        group["sku_ids"].append(sku_id)
        group["names"].append(str(sku.get("name") or row.get("sku") or sku_id))
        found.add(sku_id)
    if found != requested:
        raise ValueError("部分 SKU 未启用、未勾选或缺少独立图片，请重新选择。")
    return list(groups.values())


def _is_pure_size_token(value: str) -> bool:
    norm_val = str(value or "").strip()
    if not norm_val:
        return False
    # 剥离括号内的非视觉说明（如“26（儿童款）”、“M（推荐90-110斤）”）；若括号内含颜色/材质/加绒等视觉词则保留区分。
    notes = _PAREN_NOTE_RE.findall(norm_val)
    if any(_VISUAL_COLOR_RE.search(n) or _VISUAL_QUANTITY_RE.search(n) or _VISUAL_FEATURE_RE.search(n) for n in notes):
        return False
    base = _PAREN_NOTE_RE.sub("", norm_val).strip()
    return bool(base and _PURE_SIZE_VALUE_RE.match(base))


def _is_pure_size_option(key: str, value: str) -> bool:
    norm_key = str(key or "").strip().lower()
    if norm_key in _PURE_SIZE_KEYS:
        return _is_pure_size_token(value)
    return False


def _visual_sku_parts(sku: dict[str, Any], fallback_name: str) -> tuple[str, list[str], str]:
    """提取用于视觉去重与事实判定的规格文本。返回 (visual_key, visual_tokens, options_summary)。"""
    options = sku.get("options") if isinstance(sku.get("options"), dict) else {}
    name = str(sku.get("name") or fallback_name or sku.get("id") or "").strip()
    visual_pairs: list[str] = []
    all_pairs: list[str] = []
    for raw_k, raw_v in options.items():
        k = str(raw_k or "").strip()
        v = str(raw_v or "").strip()
        if not v:
            continue
        all_pairs.append(f"{k}:{v}" if k else v)
        if _is_pure_size_option(k, v):
            continue
        visual_pairs.append(f"{k}:{v}" if k else v)

    if visual_pairs:
        dedup_key = "|".join(sorted(item.lower() for item in visual_pairs))
        summary = " / ".join(visual_pairs)
        return dedup_key, visual_pairs, summary

    # 无结构化 options 或仅含纯尺码时，从名称中拆分并剔除纯服装/鞋码尾词做去重。
    raw_tokens = [tok.strip() for tok in re.split(r"[/／|｜、,，;；]+|\s+-\s+|\s+", name) if tok.strip()]
    non_size_tokens = [tok for tok in raw_tokens if not _is_pure_size_token(tok)]
    tokens = non_size_tokens or raw_tokens or ([name] if name else [])
    dedup_key = "|".join(tok.lower() for tok in tokens) or str(sku.get("id") or "").lower()
    summary = " / ".join(tokens) if tokens else (" / ".join(all_pairs) or name)
    return dedup_key, tokens, summary


def _has_concrete_visual_facts(tokens: list[str], summary: str) -> bool:
    combined = " ".join(tokens).strip() or summary.strip()
    if not combined:
        return False
    if _VISUAL_COLOR_RE.search(combined) or _VISUAL_QUANTITY_RE.search(combined) or _VISUAL_FEATURE_RE.search(combined):
        return True
    if _AMBIGUOUS_ONLY_RE.match(combined) or _PURE_CODE_RE.match(combined):
        return False
    # 其余含清晰中文/外语描述性词组（>=2 个非占位汉字或描述词，且非纯尺码）视为具体事实。
    non_size = [tok for tok in tokens if not _is_pure_size_token(tok)]
    if not non_size:
        return False
    text = " ".join(non_size)
    if _AMBIGUOUS_ONLY_RE.match(text):
        return False
    return bool(re.search(r"[\u4e00-\u9fff]{2,}", text))


def _candidate_benchmark_references(app_dir, product: dict[str, Any], draft: dict[str, Any]) -> list[str]:
    """为缺图 SKU 挑选同商品可用的基准参考图（优先草稿共用主图，其次其他可用 SKU 原图）。"""
    pool = {item["id"]: item for item in product.get("source", {}).get("image_pool", [])}

    def usable(asset_id: str) -> bool:
        item = pool.get(asset_id)
        if not item:
            return False
        path = reference_path(app_dir, item)
        return path is not None and 0 < path.stat().st_size <= image_translate_service.MAX_PROVIDER_IMAGE_BYTES

    candidates: list[str] = []
    for ref in sorted(draft.get("images") or [], key=lambda r: (0 if r.get("role") == "main" else 1, int(r.get("order") or 0))):
        aid = str(ref.get("asset_id") or "")
        if aid and aid not in candidates and usable(aid):
            candidates.append(aid)
    defaults = {row["id"]: row.get("image_asset_id", "") for row in product.get("sku_items", []) if row.get("active", True)}
    for row in draft.get("sku_items", []):
        if not row.get("selected"):
            continue
        override = row.get("overrides", {}).get("image_asset_id")
        aid = str(defaults.get(row["sku_id"], "") if override is None else override)
        if aid and aid not in candidates and usable(aid):
            candidates.append(aid)
    if not candidates:
        for item in product.get("source", {}).get("image_pool", []):
            aid = str(item.get("id") or "")
            if aid and aid not in candidates and usable(aid):
                candidates.append(aid)
    return candidates[:MAX_IMAGE_SET_REFERENCES]


def _bundle_component_references(
    app_dir,
    product: dict[str, Any],
    draft: dict[str, Any],
    sku: dict[str, Any],
    pool: dict[str, dict[str, Any]],
) -> tuple[list[str], list[str], list[str]]:
    """按组合构成顺序收集去重保序的子 SKU 有效参考图 ID、逐项对应描述和缺图子件名称。"""
    draft_overrides = {
        str(r.get("sku_id") or ""): str((r.get("overrides") or {}).get("image_asset_id") or "").strip()
        for r in draft.get("sku_items", [])
        if isinstance(r, dict)
    }
    basis = build_bundle_basis(product, sku)
    ref_ids: list[str] = []
    ref_index: dict[str, int] = {}
    ref_lines: list[str] = []
    missing_names: list[str] = []
    for comp in basis.get("components") or []:
        cid = comp["sku_id"]
        cname = comp["name"] or cid
        qty = int(comp["quantity"] or 1)
        asset_id = str(comp.get("image_asset_id") or "").strip() or draft_overrides.get(cid, "")
        item = pool.get(asset_id) if asset_id else None
        path = reference_path(app_dir, item) if item else None
        if not asset_id or path is None or not (0 < path.stat().st_size <= image_translate_service.MAX_PROVIDER_IMAGE_BYTES):
            missing_names.append(cname)
            continue
        if asset_id not in ref_index:
            ref_ids.append(asset_id)
            ref_index[asset_id] = len(ref_ids)
        opt_text = "、".join(f"{k}:{v}" for k, v in (comp.get("options") or {}).items() if v)
        detail = f"{cname}（{opt_text}）" if opt_text and opt_text != cname else cname
        ref_lines.append(f"参考图{ref_index[asset_id]} 对应「{detail}」× {qty} 件")
    return ref_ids, ref_lines, missing_names


def inspect_draft_sku_images(app_dir, product: dict[str, Any], draft: dict[str, Any]) -> dict[str, Any]:
    """检查草稿全部已选 SKU 图片：区分已有原图、缺图/组合但事实明确、缺图且外观模糊。"""
    pool = {item["id"]: item for item in product.get("source", {}).get("image_pool", [])}
    products = {row["id"]: row for row in product.get("sku_items", []) if row.get("active", True)}
    candidates = _candidate_benchmark_references(app_dir, product, draft)

    bound_count = 0
    missing_groups: dict[str, dict[str, Any]] = {}
    all_selected_names: list[str] = []
    for row in draft.get("sku_items", []):
        sku_id = row["sku_id"]
        if not row.get("selected") or sku_id not in products:
            continue
        sku = products[sku_id]
        sku_name = str(sku.get("name") or row.get("sku") or sku_id).strip()
        all_selected_names.append(sku_name)
        override = row.get("overrides", {}).get("image_asset_id")
        source_id = str(sku.get("image_asset_id", "") if override is None else override).strip()
        item = pool.get(source_id) if source_id else None
        path = reference_path(app_dir, item) if item else None
        if source_id and path is not None and 0 < path.stat().st_size <= image_translate_service.MAX_PROVIDER_IMAGE_BYTES:
            bound_count += 1
            continue
        if is_bundle_sku(sku):
            ref_ids, ref_lines, missing_names = _bundle_component_references(app_dir, product, draft, sku, pool)
            label = format_bundle_label(product, sku)
            total_units = sum(int(c.get("quantity") or 0) for c in sku.get("bundle_components") or [])
            has_facts = bool(ref_ids) and not missing_names and len(ref_ids) <= MAX_SYNTHESIZED_SKU_REFERENCES
            b_sig = bundle_signature(sku)
            sig_token = b_sig or sku_id
            group_hash = hashlib.sha256(f"bundle:{'facts' if has_facts else 'ambiguous'}:{sig_token}".encode()).hexdigest()[:16]
            if missing_names:
                summary = f"组合套装：{label}（缺少子 SKU 原图：{'、'.join(missing_names)}）"
            elif len(ref_ids) > MAX_SYNTHESIZED_SKU_REFERENCES:
                summary = f"组合套装：{label}（不同子件参考图超过 {MAX_SYNTHESIZED_SKU_REFERENCES} 张，请手动挑选参考图）"
            else:
                summary = f"组合套装（共 {total_units} 件）：{label}"
            auto_desc = (
                f"目标组合套装：{sku_name}（共 {total_units} 件，包含：{label}）。"
                f"必须将所有子 SKU 按精确数量同时完整画入同一画面中，比例自然协调、清晰分离、不漏件、不多画："
                f"{'；'.join(ref_lines)}。"
            ) if has_facts else ""
            group = missing_groups.setdefault(group_hash, {
                "group_key": f"missing_{group_hash}",
                "sku_ids": [],
                "names": [],
                "options_summary": summary,
                "has_visual_facts": has_facts,
                "auto_description": auto_desc,
                "candidate_reference_ids": ref_ids[:MAX_SYNTHESIZED_SKU_REFERENCES] if ref_ids else candidates[:3],
                "is_bundle": True,
            })
            group["sku_ids"].append(sku_id)
            if sku_name not in group["names"]:
                group["names"].append(sku_name)
            continue
        visual_key, tokens, summary = _visual_sku_parts(sku, sku_name)
        has_facts = bool(candidates) and _has_concrete_visual_facts(tokens, summary)
        group_hash = hashlib.sha256(f"{'facts' if has_facts else 'ambiguous'}:{visual_key}".encode()).hexdigest()[:16]
        group = missing_groups.setdefault(group_hash, {
            "group_key": f"missing_{group_hash}",
            "sku_ids": [],
            "names": [],
            "options_summary": summary,
            "has_visual_facts": has_facts,
            "auto_description": "",
            "candidate_reference_ids": candidates[:3],
        })
        group["sku_ids"].append(sku_id)
        if sku_name not in group["names"]:
            group["names"].append(sku_name)

    missing_with_facts: list[dict[str, Any]] = []
    missing_needs_visual_fact: list[dict[str, Any]] = []
    for group in missing_groups.values():
        if group["has_visual_facts"]:
            if not group.get("is_bundle"):
                others = [name for name in all_selected_names if name not in group["names"]][:4]
                contrast = f"；不要画成其他款式（如 {'、'.join(others)}）" if others else ""
                group["auto_description"] = (
                    f"目标规格：{group['options_summary']}（对应 SKU：{'、'.join(group['names'][:4])}）。"
                    f"以所附基准参考图的商品主体结构与真实材质为基础，准确呈现该规格的颜色、数量或配置组合{contrast}。"
                )
            missing_with_facts.append(group)
        else:
            missing_needs_visual_fact.append(group)

    return {
        "bound_sku_count": bound_count,
        "missing_with_facts": missing_with_facts,
        "missing_needs_visual_fact": missing_needs_visual_fact,
        "candidate_reference_ids": candidates,
    }


def _sku_page_key(prefix: str, key_parts: list[Any]) -> str:
    return prefix + hashlib.sha256(json.dumps(key_parts, ensure_ascii=False).encode()).hexdigest()[:24]


def assemble_image_set(
    common_plan: ImageSetPlan | None,
    targets: list[dict[str, Any]],
    *,
    sku_prompt: str = "",
    missing_sku_pages: list[ImageSetPage] | None = None,
    preset_id: str = "",
    user_prompt: str = "",
    aspect_ratio: str = "auto",
    mode: str = "preset_direct",
    common_strategy: ImageSetCommonStrategy | None = None,
    allow_main_image_text: bool = False,
) -> ImageSetPlan:
    pages = list(common_plan.pages) if common_plan else []
    style = common_plan.style if common_plan else "统一背景、光线与留白，清晰展示各规格的真实外观。"
    effective_preset_id = (common_plan.preset_id if common_plan and common_plan.preset_id else preset_id)
    effective_user_prompt = (common_plan.user_prompt if common_plan and common_plan.user_prompt else user_prompt)
    effective_ratio = (common_plan.aspect_ratio if common_plan and common_plan.aspect_ratio != "auto" else aspect_ratio)
    effective_mode = (common_plan.mode if common_plan else mode)
    effective_common_strategy = (
        common_plan.common_strategy if common_plan and common_plan.common_strategy is not None else common_strategy
    )
    effective_allow_main_text = bool(
        common_plan.allow_main_image_text if common_plan is not None else allow_main_image_text
    )
    default_sku_prompt = sku_prompt or (
        "沿用整套图片的视觉风格与主图构图语言，为绑定 SKU 重新设计一张独立规格主图。"
        "主体颜色、数量、结构和配件严格以本页原图为准。共用该原图的规格只展示共同外观，"
        "不要把不同尺寸或选项合并成一套，也不要添加未经证实的参数。"
    )
    for target in targets:
        key = _sku_page_key("sku_", [target["source_id"], target["sku_ids"]])
        if any(page.key == key for page in pages):
            raise ValueError("SKU 页面标识与共用方案重复，请重新组装。")
        pages.append(ImageSetPage(
            key=key,
            title=("SKU 图 · " + "、".join(target["names"]))[:100],
            role="main",
            scope="sku",
            sku_ids=target["sku_ids"],
            source_image_ids=[target["source_id"]],
            sku_source_mode="original",
            prompt=default_sku_prompt,
        ))
    for page in missing_sku_pages or []:
        if any(existing.key == page.key for existing in pages):
            raise ValueError("缺图 SKU 页面标识重复，请检查规格分组。")
        pages.append(page)
    return ImageSetPlan(
        style=style,
        pages=pages,
        mode=effective_mode,
        common_strategy=effective_common_strategy,
        preset_id=effective_preset_id,
        user_prompt=effective_user_prompt,
        aspect_ratio=effective_ratio,
        allow_main_image_text=effective_allow_main_text,
    )


def _build_missing_sku_pages(
    *,
    app_dir,
    product: dict[str, Any],
    draft: dict[str, Any],
    preset,
    requested_missing_sku_ids: list[str],
    sku_visual_specs: list[SkuVisualSpec],
    inspection: dict[str, Any],
) -> list[ImageSetPage]:
    pool = {item["id"]: item for item in product.get("source", {}).get("image_pool", [])}
    selected_active = {
        row["sku_id"]
        for row in draft.get("sku_items", [])
        if row.get("selected")
    } & {row["id"] for row in product.get("sku_items", []) if row.get("active", True)}
    sku_names = {row["id"]: str(row.get("name") or row["id"]) for row in product.get("sku_items", [])}

    pages: list[ImageSetPage] = []
    covered_ids: set[str] = set()

    # 1. 先处理显式提供的外观描述（来自主 AI 读原图总结或用户手填）。
    for spec in sku_visual_specs:
        invalid_skus = [sid for sid in spec.sku_ids if sid not in selected_active]
        if invalid_skus:
            raise ValueError("外观描述中包含未启用或未勾选的 SKU，请核对后重试。")
        overlap = covered_ids & set(spec.sku_ids)
        if overlap:
            raise ValueError("同一 SKU 不能出现在多条外观描述中。")
        ref_items = [pool[rid] for rid in spec.reference_image_ids if rid in pool]
        if len(ref_items) != len(spec.reference_image_ids):
            raise ValueError("缺图 SKU 的基准参考图不存在于当前商品素材池。")
        reference_content(app_dir, ref_items)
        names = [sku_names.get(sid, sid) for sid in spec.sku_ids]
        key = _sku_page_key("sku_syn_", [sorted(spec.sku_ids), spec.reference_image_ids])
        pages.append(ImageSetPage(
            key=key,
            title=("SKU 合成图 · " + "、".join(names))[:100],
            role="main",
            scope="sku",
            sku_ids=list(spec.sku_ids),
            source_image_ids=list(spec.reference_image_ids),
            sku_source_mode="synthesized",
            visual_description=spec.visual_description,
            prompt=preset.missing_sku_page_prompt,
        ))
        covered_ids.update(spec.sku_ids)

    # 2. 对其余请求的缺图 SKU：仅允许“规格事实明确”的分组按预设自动合成；外观模糊者严格阻断。
    remaining = [sid for sid in requested_missing_sku_ids if sid not in covered_ids]
    if not remaining:
        return pages
    remaining_set = set(remaining)
    ambiguous_requested = [
        group for group in inspection["missing_needs_visual_fact"]
        if any(sid in remaining_set for sid in group["sku_ids"])
    ]
    if ambiguous_requested:
        bad_names = "、".join(name for group in ambiguous_requested for name in group["names"][:3])
        raise ValueError(f"以下缺图 SKU 规格名称不足以确认外观（{bad_names}），请先补充外观描述与参考图，不能凭空生成。")

    for group in inspection["missing_with_facts"]:
        group_ids = [sid for sid in group["sku_ids"] if sid in remaining_set]
        if not group_ids:
            continue
        ref_limit = MAX_SYNTHESIZED_SKU_REFERENCES if group.get("is_bundle") else 2
        refs = group["candidate_reference_ids"][:ref_limit]
        if not refs:
            raise ValueError("当前商品缺少可用的基准参考图，无法为缺图 SKU 合成主图。")
        reference_content(app_dir, [pool[rid] for rid in refs if rid in pool])
        names = [sku_names.get(sid, sid) for sid in group_ids]
        key = _sku_page_key("sku_syn_", [sorted(group_ids), refs])
        title_prefix = "组合 SKU 合成图 · " if group.get("is_bundle") else "SKU 合成图 · "
        pages.append(ImageSetPage(
            key=key,
            title=(title_prefix + "、".join(names))[:100],
            role="main",
            scope="sku",
            sku_ids=group_ids,
            source_image_ids=refs,
            sku_source_mode="synthesized",
            visual_description=group["auto_description"],
            prompt=preset.missing_sku_page_prompt,
        ))
        covered_ids.update(group_ids)

    return pages


def _slot_reference_ids(sources: list[dict[str, Any]], slot_index: int, role: str) -> list[str]:
    """为固定槽位挑选 1~2 张聚焦参考图，避免塞入过多冲突角度参考图导致连体畸变与变慢。"""
    ids = [str(item["id"]) for item in sources]
    if not ids:
        return []
    if slot_index == 0 or role == "main":
        return [ids[0]]
    # 若原图自带匹配用途标签，优先附带该原图 + 主图作为外观锚点（上限 2 张）。
    matched = [str(item["id"]) for item in sources if str(item.get("usage") or "").strip() == role]
    picked = list(dict.fromkeys([ids[0], *matched[:1]]))
    if len(picked) < 2 and len(ids) > 1:
        extra = ids[1 + ((slot_index - 1) % (len(ids) - 1))]
        if extra not in picked:
            picked.append(extra)
    return picked[:2]


def _product_has_dimensions(product: dict[str, Any], draft: dict[str, Any]) -> bool:
    """检查商品资料或草稿中是否确有数字尺寸，避免无尺寸数据时生成空白标尺图。"""
    source = product.get("source") if isinstance(product.get("source"), dict) else {}
    dims = source.get("dimensions") if isinstance(source.get("dimensions"), dict) else {}
    for key in ("length_cm", "width_cm", "height_cm", "length", "width", "height"):
        val = str(dims.get(key) or "").strip()
        if any(ch.isdigit() and ch != "0" for ch in val):
            return True
    for attrs in (source.get("attributes"), draft.get("attributes")):
        if not isinstance(attrs, dict):
            continue
        for k, v in attrs.items():
            key_text = str(k or "").lower()
            if any(token in key_text for token in ("尺寸", "规格", "长", "宽", "高", "size", "dimension", "length", "width", "height")):
                val_text = json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else str(v or "")
                if any(ch.isdigit() for ch in val_text) and any(unit in val_text.lower() for unit in ("cm", "mm", "m", "厘米", "毫米", "×", "x", "*")):
                    return True
    return False


def build_preset_image_set(
    *,
    app_dir,
    config: dict[str, Any] | None,
    product: dict[str, Any],
    draft: dict[str, Any],
    sources: list[dict[str, Any]],
    sku_ids: list[str] | None = None,
    sku_visual_specs: list[SkuVisualSpec] | None = None,
    preset_id: str = "",
    common_strategy: ImageSetCommonStrategy | None = None,
    count: int | None = None,
    prompt: str = "",
    include_missing_skus: bool = True,
) -> ImageSetPlan:
    """预设直出：零 LLM 规划调用，结合内置 SysPrompt、风格预设与用户补充，确定性组装套图方案。"""
    preset = image_preset_service.resolve_image_preset(config, preset_id=preset_id, platform=str(draft.get("platform") or ""))
    effective_strategy: ImageSetCommonStrategy = common_strategy or preset.default_common_strategy
    user_prompt = str(prompt or "").strip()

    common_pages: list[ImageSetPage] = []
    if sources:
        reference_content(app_dir, sources)
        if effective_strategy == "preset_slots":
            has_dimensions = _product_has_dimensions(product, draft)
            target_count = min(max(2, int(count or len(preset.slots))), len(preset.slots), 8)
            for idx, slot in enumerate(preset.slots[:target_count]):
                slot_title = slot.title
                slot_prompt = slot.prompt
                if slot.role == "size" and not has_dimensions:
                    slot_title = "核心结构与收纳"
                    slot_prompt = (
                        "以干净的正面与侧面视角展示单一完整商品的整体结构、核心接口、散热/按键布局与便携收纳形态，"
                        "配 2~3 条简短目标语言结构优势标注（各标注要点互不重复），不画空白尺寸标尺箭头。"
                    )
                common_pages.append(ImageSetPage(
                    key=slot.key,
                    title=slot_title,
                    role=slot.role,
                    prompt=slot_prompt,
                    source_image_ids=_slot_reference_ids(sources, idx, slot.role),
                    scope="common",
                    sku_ids=[],
                ))
        else:
            limit = min(len(sources), int(count) if count else 6, 8)
            for idx, src in enumerate(sources[:limit]):
                raw_usage = str(src.get("usage") or "").strip().lower()
                if idx == 0:
                    role: ImageSetRole = "main"
                    title = "商品主图"
                    page_prompt = preset.main_page_prompt
                else:
                    role = raw_usage if raw_usage in (_VALID_ROLES - {"main"}) else "detail"
                    title = f"副图 {idx + 1}"
                    page_prompt = preset.secondary_page_prompt
                common_pages.append(ImageSetPage(
                    key="main" if idx == 0 else f"page_{idx + 1}",
                    title=title,
                    role=role,
                    prompt=page_prompt,
                    source_image_ids=[str(src["id"])],
                    scope="common",
                    sku_ids=[],
                ))

    inspection = inspect_draft_sku_images(app_dir, product, draft)
    specs = list(sku_visual_specs or [])
    spec_sku_ids = {sid for spec in specs for sid in spec.sku_ids}

    products = {row["id"]: row for row in product.get("sku_items", []) if row.get("active", True)}
    pool = {item["id"]: item for item in product.get("source", {}).get("image_pool", [])}
    bound_requested: list[str] = []
    missing_requested: list[str] = []
    for sid in (sku_ids or []):
        if sid in spec_sku_ids:
            continue
        row = next((r for r in draft.get("sku_items", []) if r["sku_id"] == sid and r.get("selected")), None)
        sku = products.get(sid)
        if not row or not sku:
            raise ValueError("部分 SKU 未启用或未勾选，请重新选择。")
        override = row.get("overrides", {}).get("image_asset_id")
        source_id = str(sku.get("image_asset_id", "") if override is None else override).strip()
        item = pool.get(source_id) if source_id else None
        path = reference_path(app_dir, item) if item else None
        if source_id and path is not None and 0 < path.stat().st_size <= image_translate_service.MAX_PROVIDER_IMAGE_BYTES:
            bound_requested.append(sid)
        elif include_missing_skus:
            missing_requested.append(sid)
        else:
            raise ValueError("部分 SKU 缺少独立图片，请先补图或启用缺图 SKU 合成。")

    bound_targets = sku_image_targets(product, draft, bound_requested, app_dir=app_dir) if bound_requested else []
    if bound_targets:
        reference_content(app_dir, [pool[t["source_id"]] for t in bound_targets if t["source_id"] in pool])

    missing_pages = _build_missing_sku_pages(
        app_dir=app_dir,
        product=product,
        draft=draft,
        preset=preset,
        requested_missing_sku_ids=missing_requested,
        sku_visual_specs=specs,
        inspection=inspection,
    )

    if not common_pages and not bound_targets and not missing_pages:
        raise ValueError("请至少选择共用参考素材或要生成的 SKU 规格。")

    common_plan = ImageSetPlan(
        style=preset.style_prompt,
        pages=common_pages,
        mode="preset_direct",
        common_strategy=effective_strategy,
        preset_id=preset.id,
        user_prompt=user_prompt,
        aspect_ratio=preset.aspect_ratio,
        allow_main_image_text=bool(preset.allow_main_image_text),
    ) if common_pages else None

    sku_prompt = preset.sku_page_prompt
    plan = assemble_image_set(
        common_plan,
        bound_targets,
        sku_prompt=sku_prompt,
        missing_sku_pages=missing_pages,
        preset_id=preset.id,
        user_prompt=user_prompt,
        aspect_ratio=preset.aspect_ratio,
        mode="preset_direct",
        common_strategy=effective_strategy if common_pages else None,
        allow_main_image_text=bool(preset.allow_main_image_text),
    )
    if not common_plan:
        plan = plan.model_copy(update={"style": preset.style_prompt})
    return plan


def build_custom_image_set(
    *,
    app_dir,
    config: dict[str, Any] | None,
    product: dict[str, Any],
    draft: dict[str, Any],
    custom_pages: list[CustomImageSetPageSpec],
    sku_ids: list[str] | None = None,
    sku_visual_specs: list[SkuVisualSpec] | None = None,
    preset_id: str = "",
    style: str = "",
    prompt: str = "",
    include_missing_skus: bool = True,
) -> ImageSetPlan:
    """主 AI 规划模式：接受主对话 Agent 策划的逐页共用图方案，并合并预设风格与 SKU 页面。"""
    if not custom_pages:
        raise ValueError("AI 规划模式至少需要提供 1 页共用图方案。")
    preset = image_preset_service.resolve_image_preset(config, preset_id=preset_id, platform=str(draft.get("platform") or ""))
    pool = {item["id"]: item for item in product.get("source", {}).get("image_pool", [])}

    pages: list[ImageSetPage] = []
    used_keys: set[str] = set()
    for idx, spec in enumerate(custom_pages):
        ref_items = [pool[rid] for rid in spec.source_image_ids if rid in pool]
        if len(ref_items) != len(spec.source_image_ids):
            raise ValueError("自定义方案中的参考素材 ID 只能取自当前商品图片池。")
        reference_content(app_dir, ref_items)
        raw_key = re.sub(r"[^a-zA-Z0-9_-]+", "_", spec.key.strip()).strip("_") if spec.key else ""
        key = raw_key or ("main" if idx == 0 else f"page_{idx + 1}")
        while key in used_keys:
            key = f"{key}_{idx + 1}"
        used_keys.add(key)
        pages.append(ImageSetPage(
            key=key,
            title=spec.title,
            role=spec.role,
            prompt=spec.prompt,
            source_image_ids=list(spec.source_image_ids),
            scope="common",
            sku_ids=[],
        ))

    base = build_preset_image_set(
        app_dir=app_dir,
        config=config,
        product=product,
        draft=draft,
        sources=[],
        sku_ids=sku_ids,
        sku_visual_specs=sku_visual_specs,
        preset_id=preset.id,
        prompt=prompt,
        include_missing_skus=include_missing_skus,
    ) if (sku_ids or sku_visual_specs) else None

    sku_pages = [page for page in (base.pages if base else []) if page.scope == "sku"]
    return ImageSetPlan(
        style=str(style or "").strip() or preset.style_prompt,
        pages=[*pages, *sku_pages],
        mode="custom_plan",
        preset_id=preset.id,
        user_prompt=str(prompt or "").strip(),
        aspect_ratio=preset.aspect_ratio,
        allow_main_image_text=bool(preset.allow_main_image_text),
    )


def validate_sku_pages(
    plan: ImageSetPlan,
    product: dict[str, Any],
    draft: dict[str, Any],
    *,
    retry: bool = False,
    app_dir: Any = None,
) -> None:
    pool = {item["id"]: item for item in product.get("source", {}).get("image_pool", [])}
    selected_active = {
        row["sku_id"] for row in draft.get("sku_items", []) if row.get("selected")
    } & {row["id"] for row in product.get("sku_items", []) if row.get("active", True)}
    for page in plan.pages:
        if page.scope != "sku":
            continue
        if page.sku_source_mode == "synthesized":
            if not set(page.sku_ids).issubset(selected_active):
                raise ValueError("部分待合成 SKU 已停用或取消勾选，请重新核对规格。")
            if any(rid not in pool for rid in page.source_image_ids):
                raise ValueError("缺图 SKU 的基准参考图已不存在，请重新选择。")
            continue
        targets = sku_image_targets(product, draft, page.sku_ids, app_dir=app_dir)
        for target in targets:
            if target["source_id"] == page.source_image_ids[0]:
                continue
            lineage = pool.get(target["source_id"], {}).get("raw", {}).get("image_set", {})
            if (not retry or lineage.get("page_key") != page.key
                    or set(lineage.get("sku_ids", [])) != set(page.sku_ids)
                    or lineage.get("source_image_ids") != page.source_image_ids):
                raise ValueError("SKU 图片关联已变化，不能将旧方案用于其他规格图片，请重新组装。")


def _should_reframe_canvas_square_via_vertical(
    *,
    app_dir,
    config: dict[str, Any] | None,
    product: dict[str, Any],
    plan: ImageSetPlan,
    page: ImageSetPage,
    no_text_page: bool,
) -> bool:
    """仅对 Gemini Canvas 的单图纯实物无文字 1:1 近似方图重构启用 3:4 出图后无缝扩方，规避 1:1→1:1 像素复制锁定。"""
    if not no_text_page or page.sku_source_mode == "synthesized":
        return False
    if plan.aspect_ratio != "1:1" or len(page.source_image_ids) != 1:
        return False
    if str(plan.user_prompt or "").strip():
        return False
    try:
        cfg = ai_gateway.resolve_model_for_use_case(app_dir, config, "image.translate")
    except Exception:
        return False
    if not gemini_canvas_runtime.is_canvas_model(cfg):
        return False
    pool = {str(item.get("id") or ""): item for item in (product.get("source") or {}).get("image_pool") or []}
    source_item = pool.get(page.source_image_ids[0])
    source_path = reference_path(app_dir, source_item) if source_item else None
    src_ratio = image_input_optimizer.source_image_aspect_ratio(source_path)
    if src_ratio is None:
        return False
    return 0.88 <= src_ratio <= 1.14


def generate_page(*, app_dir, config, product, draft, plan: ImageSetPlan, page: ImageSetPage) -> dict[str, Any]:
    allow_main_text = bool(getattr(plan, "allow_main_image_text", False))
    sku_map = {str(row.get("id") or ""): row for row in product.get("sku_items", []) if isinstance(row, dict)}
    page_is_bundle = page.scope == "sku" and any(is_bundle_sku(sku_map.get(sid)) for sid in page.sku_ids)
    no_text_page = (page.scope == "sku" or page.role == "main") and not allow_main_text
    if page.scope == "sku":
        if page_is_bundle:
            if allow_main_text:
                purpose = (
                    "当前页为组合打包 SKU 独立主图（模板已开启主图文案）：必须将所附参考图对应的全部子 SKU 按精确数量同时完整合拍在同一画面中，"
                    "清晰表达包含的全部商品；在此基础上叠加简洁地道的目标语言组合标注（件数/包含项），不遮挡主体。"
                )
            else:
                purpose = (
                    "当前页为组合打包 SKU 无文字纯实物主图：必须将所附参考图对应的全部子 SKU 按精确数量同时完整合拍在同一画面中，"
                    "清晰表达包含的全部商品，严禁漏件、不多画，且不添加任何文字或标签。"
                )
            prompt_title = page.title
        elif page.sku_source_mode == "synthesized":
            purpose = (
                "当前页为缺图 SKU 的实物合成主图（模板已开启主图文案）：以参考图为结构基准还原目标规格，可添加简洁目标语言规格标注。"
                if allow_main_text
                else "当前页为缺图 SKU 的无文字实物合成主图：以参考图为结构基准，严格按下方外观描述还原目标规格。"
            )
            prompt_title = page.title
        else:
            purpose = (
                "当前页仅用于绑定 SKU 的独立主图（模板已开启主图文案）：移除原海报中文文字与杂乱框架，居中突出主体实物，可添加简洁目标语言核心标注。"
                if allow_main_text
                else "当前页仅用于绑定 SKU 的独立无文字纯实物主图：彻底移除原海报文字与表格框架，重新居中放大主件并在下方纯底平铺标配配件。"
            )
            prompt_title = "SKU 独立规格主图"
        facts_sku_ids: list[str] = list(page.sku_ids)
    elif page.role == "main":
        purpose = (
            "当前页作为共用商品主图（模板已开启主图文案）：仅展示原图中的商品本体，严禁画入仅属于部分套装 SKU 的专属配件；可在留白处添加简洁目标语言核心标注。"
            if allow_main_text
            else "当前页作为共用无文字纯商品主图：仅展示原图中的商品本体，严禁画入其他套装 SKU 专属配件。"
        )
        prompt_title = page.title
        facts_sku_ids = []
    else:
        purpose = (
            "当前页作为各 SKU 的共用图片（卖点副图）：严格以本页参考素材中实际出现的商品本体与配件为准，"
            "严禁把仅属于部分套装 SKU 的额外工具或配件画入画面或写入卖点文案，不改变任何独立规格图。"
        )
        prompt_title = page.title
        facts_sku_ids = []

    reframe_to_square = _should_reframe_canvas_square_via_vertical(
        app_dir=app_dir,
        config=config,
        product=product,
        plan=plan,
        page=page,
        no_text_page=no_text_page,
    )
    effective_aspect_ratio = "3:4" if reframe_to_square else ("" if plan.aspect_ratio == "auto" else plan.aspect_ratio)

    extra_bundle_desc = ""
    if page_is_bundle and not page.visual_description.strip():
        labels = [
            f"{sku_map[sid].get('name') or sid}（{format_bundle_label(product, sku_map[sid])}）"
            for sid in page.sku_ids
            if sid in sku_map and is_bundle_sku(sku_map[sid])
        ]
        if labels:
            extra_bundle_desc = "组合套装包含：" + "；".join(labels)

    prompt = image_preset_service.compose_generation_prompt(
        platform=str(draft.get("platform") or ""),
        target_language=str(draft.get("language") or ""),
        style=plan.style,
        page_role=page.role,
        page_title=prompt_title,
        page_prompt=page.prompt,
        purpose=purpose,
        visual_facts_json=visual_facts(product, draft, facts_sku_ids),
        user_prompt=plan.user_prompt,
        aspect_ratio=effective_aspect_ratio or plan.aspect_ratio,
        visual_description=(page.visual_description if page.sku_source_mode == "synthesized" else "") or extra_bundle_desc,
        no_text_page=no_text_page,
        allow_main_image_text=allow_main_text and (page.scope == "sku" or page.role == "main"),
        is_bundle_sku=page_is_bundle,
    )
    edit_kwargs: dict[str, Any] = {
        "prompt": prompt,
        "platform": draft["platform"],
        "image_ids": page.source_image_ids,
        "combine_references": True,
        "aspect_ratio": effective_aspect_ratio,
    }
    if reframe_to_square:
        edit_kwargs["reframe_to_square"] = True
    result = image_translate_service.edit_images(app_dir, product, config, **edit_kwargs)
    items = result.get("imagePoolItems") or []
    if not result.get("ok") or len(items) != 1:
        raise RuntimeError(result.get("error") or "套图单页必须返回一张完整图片，请检查模型配置。")
    item = items[0]
    # 套图来自多张素材或重绘流程，不伪造单张原图的一对一替换关系。
    item.pop("derived_from_id", None)
    item.pop("source_asset_id", None)
    item.update(
        usage=page.role,
        is_main=page.role == "main",
        note=page.title,
        is_sku=page.scope == "sku",
        target_language=str(draft.get("language") or ""),
    )
    item["raw"] = {
        **item.get("raw", {}),
        "image_set": {
            "page_key": page.key,
            "source_image_ids": page.source_image_ids,
            "style": plan.style,
            "scope": page.scope,
            "sku_ids": page.sku_ids,
            "sku_source_mode": page.sku_source_mode,
            "synthesized_sku": page.scope == "sku" and page.sku_source_mode == "synthesized",
            "visual_description": page.visual_description,
            "preset_id": plan.preset_id,
        },
    }
    return result


__all__ = [
    "assemble_image_set",
    "build_custom_image_set",
    "build_preset_image_set",
    "generate_page",
    "inspect_draft_sku_images",
    "reference_content",
    "reference_path",
    "sku_image_targets",
    "validate_sku_pages",
    "visual_facts",
]
