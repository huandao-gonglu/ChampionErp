"""草稿视频的选材与采用基线。只处理业务引用，不加载媒体或发起模型调用。"""
from __future__ import annotations

import re
from itertools import zip_longest
from typing import Any

from erp_shared.video_contracts import DraftVideoItem, fingerprint
from .common import SOURCE_IMAGE_ORIGINS
from .draft_image_model import normalize_draft_image_refs
from .image_preparation import image_bindings
from .video_model import VIDEO_ID, normalize_source_videos


def selection_snapshot(draft: dict) -> dict:
    """只比较视频相关字段。缺省继承、显式空列表和有序的独立选片需要分别保存。"""
    return {
        "product_id": draft.get("product_id"), "platform": draft.get("platform"), "site": draft.get("site"),
        "sites": sorted([site.get("platform") or "", site.get("site_id") or site.get("site") or "",
                         site.get("language") or ""] for site in draft.get("target_sites", [])),
        "language": draft.get("language") or "",
        "shared": list(draft.get("video_asset_ids") or []),
        "skus": {
            row["sku_id"]: row.get("overrides", {}).get("video_asset_ids")
            for row in draft.get("sku_items", []) if row.get("selected")
        },
    }


def source_reference(url: str) -> str:
    return "src_" + fingerprint(url)[:32]


def source_candidates(product: dict) -> list[dict]:
    source = product.get("source") or {}
    known = {entry["url"]: entry for entry in normalize_source_videos(source.get("source_videos"))}
    seen: set[str] = set()
    candidates = []
    for asset in source.get("video_pool", []):
        key, url = asset.get("id", ""), asset.get("source_url", "")
        # 历史视频没有类型字段，旧编辑器对加工过的文件加了固定后缀。
        if asset.get("kind") == "derived" or (not asset.get("kind") and re.search(
            r"（(?:剪辑|去字幕|打码|裁剪|字幕|静音|配乐|混音|图集)[^）]*）\.mp4$", asset.get("filename", "")
        )):
            continue
        if not VIDEO_ID.fullmatch(key) or key in seen or (url and url in seen):
            continue
        seen.update((key, url))
        candidates.append({"ref": key, "title": asset.get("filename", ""),
                           "position": known.get(url, {}).get("position", ""), "in_pool": True,
                           "duration": asset.get("duration")})
    for url, entry in known.items():
        if url not in seen:
            candidates.append({"ref": source_reference(url), "title": entry["title"],
                               "position": entry["position"], "in_pool": False})
    return candidates


def language_code(value) -> str:
    text = str(value or "").strip().lower().split("-")[0]
    return {"俄语": "ru", "俄文": "ru", "russian": "ru", "英语": "en", "英文": "en",
            "西班牙语": "es", "西语": "es", "葡萄牙语": "pt", "葡语": "pt"}.get(text, text)


def image_candidates(product: dict, draft: dict) -> list[dict]:
    selected = {row["sku_id"] for row in draft.get("sku_items", []) if row.get("selected")}
    sku_images: dict[str, set[str]] = {}
    for row in product.get("sku_items", []):
        if row.get("image_asset_id"):
            sku_images.setdefault(row["image_asset_id"], set()).add(row["id"])
    for sid, key in image_bindings(product, draft, selected_only=False)["skus"]:
        if key:
            sku_images.setdefault(key, set()).add(sid)
    refs = {row["asset_id"]: row for row in normalize_draft_image_refs(draft.get("images"))}
    language = language_code(draft.get("language") or ("ru" if draft.get("platform") == "yandex" else ""))
    result = []
    for index, item in enumerate(product.get("source", {}).get("image_pool", [])):
        key = item.get("id")
        if not key or item.get("status") in {"failed", "error", "deleted", "missing", "invalid", "empty", "pending"}:
            continue
        if item.get("platforms") and draft.get("platform") not in item["platforms"]:
            continue
        if item.get("site") and item["site"] != draft.get("site"):
            continue
        bound = set(item.get("sku_ids") or sku_images.get(key, ()))
        if item.get("is_sku") and not bound and not item.get("sku_id"):
            continue
        if item.get("sku_id"):
            bound.add(item["sku_id"])
        if bound and (not selected or not selected.issubset(bound)):
            continue
        ref = refs.get(key, {})
        role = ref.get("role") or item.get("usage", "detail")
        if role in {"ad", "promotion", "logo", "qr_code"} or re.search(
            r"促销|二维码|联系方式|加微信|赠品|买一送一|仅限|满减", str(item.get("note") or "")
        ):
            continue
        target = language_code(item.get("target_language"))
        if target and target != "original" and language and target != language:
            continue
        # 原始图片没有语言或内容事实时，请主对话按缩略图核对。已采用的目标语言套图可直接编排。
        uncertain = item.get("origin") in SOURCE_IMAGE_ORIGINS | {"local_upload", "collected"} and target in {"", "original"}
        result.append({"id": key, "sha256": item.get("content_sha256") or "", "role": role,
                       "selected": bool(ref), "order": ref.get("order", index), "needs_check": uncertain})
    return sorted(result, key=lambda row: (not row["selected"], row["order"]))


def available_images(product: dict, draft: dict) -> list[dict]:
    result = []
    seen = set()
    for row in image_candidates(product, draft):
        digest = row["sha256"] or row["id"]
        if digest not in seen:
            seen.add(digest)
            result.append(row)
    return result


def _ordered_images(product: dict, draft: dict, ids: list[str]) -> list[str]:
    allowed = {row["id"]: row for row in image_candidates(product, draft)}
    unavailable = [str(i) for i, key in enumerate(ids, 1) if key not in allowed]
    if unavailable:
        raise ValueError(
            f"第 {'、'.join(unavailable)} 张图片缺失或不适用于当前商品、站点和所选 SKU。"
            "用户指定的图片不可替换。自主选图请先不传 image_ids 登记图集，再按 task_id 核对共用候选，勿逐张猜测"
        )
    seen: set[str] = set()
    for position, key in enumerate(ids, 1):
        digest = allowed[key]["sha256"] or key
        if digest in seen:
            raise ValueError(f"第 {position} 张图片与前面图片内容重复")
        seen.add(digest)
    return list(ids)


def _auto_images(images: list[dict]) -> list[str]:
    # 按草稿选择优先级分组。场景开场，接商品全貌和细节，同一角色的多张图交替展示。
    order = ("scene", "main", "detail", "material", "selling_point", "size", "package")
    result: list[str] = []
    for selected in (True, False):
        groups: dict[str, list[str]] = {role: [] for role in order}
        for row in images:
            if row["selected"] == selected:
                groups.setdefault(row["role"], []).append(row["id"])
        for layer in zip_longest(*groups.values()):
            result.extend(key for key in layer if key)
            if len(result) >= 6:
                return result[:6]
    return result


def video_platform_block(draft: dict) -> str:
    """平台限制仅用于随草稿发布，制作商品素材不受此限制。"""
    if draft.get("platform") != "yandex" or any(
        target.get("platform") != "yandex" for target in draft.get("target_sites", [])
    ):
        return "该平台不支持随草稿发布视频，可明确选择仅制作到商品池"
    return ""


def choose_material(product: dict, draft: dict, item: DraftVideoItem) -> dict[str, Any]:
    if draft["draft_id"] != item.draft_id or product["product_id"] != draft.get("product_id"):
        raise ValueError("草稿与商品归属不一致")
    if item.adopt and (reason := video_platform_block(draft)):
        return {"status": "skipped", "reason": reason}
    if item.adopt and draft.get("sku_items") and not any(
        row.get("selected") and "video_asset_ids" not in (row.get("overrides") or {})
        for row in draft["sku_items"]
    ):
        return {"status": "skipped", "reason": "所选 SKU 均独立选片或明确不使用视频"}
    if draft.get("video_asset_ids") and item.adopt and not item.remake:
        return {"status": "skipped", "reason": "保留已选视频"}
    candidates = source_candidates(product)
    if item.source_ref:
        candidates = [entry for entry in candidates if entry["ref"] == item.source_ref]
        if not candidates:
            raise ValueError("指定源片不存在或不属于当前商品")
    if not item.image_ids and item.preset != "slideshow":
        primary = [entry for entry in candidates if entry["position"] == "main"]
        if len(primary) == 1:
            candidates = primary
        if len(candidates) > 1:
            return {"status": "awaiting_selection", "reason": "多个源片，需按缩略图选择", "candidates": candidates}
        if candidates:
            if any((item.aspect_ratio, item.seconds_per_image, item.motion, item.transition, item.fit_mode)):
                raise ValueError("当前有源片，指定图集参数时请明确选择图集")
            return {"status": "waiting_desktop", "source_ref": candidates[0]["ref"],
                    "preset": "clean" if item.preset == "auto" else item.preset,
                    "selection_reason": "指定源片" if item.source_ref else "唯一主视频" if primary else "唯一可用源片"}
        if item.preset != "auto" or item.erase_mode:
            raise ValueError("当前商品没有可用源片")
    if item.effective_audio() not in {"replace_bgm", "mute"}:
        raise ValueError("图集没有原声，请选择静音或配乐")
    if item.image_batch_id:
        return {"status": "waiting_images", "preset": "slideshow", "selection_reason": "等待本草稿指定套图批次"}
    if item.image_ids:
        ids = _ordered_images(product, draft, item.image_ids)
    else:
        images = available_images(product, draft)
        if not images:
            return {"status": "skipped", "reason": "缺少可用视频和图片"}
        # 多款共用视频优先展示商品本身，避免将单款参数和装箱清单误当成全款承诺。
        # 没有已选展示图时仍允许主对话检查其他候选。显式选图与指定套图不走此分支。
        multi_sku = sum(bool(row.get("selected")) for row in draft.get("sku_items", [])) > 1
        display = [row for row in images if row["role"] not in {"package", "size"}]
        mixed_specs = multi_sku and len(display) < len(images)
        if mixed_specs and any(row["selected"] for row in display):
            images = display
        ids = _auto_images(images)
        if mixed_specs or any(row["needs_check"] and row["id"] in ids for row in images):
            # 优先让主对话看到拟采用的画面，避免长商品池把场景、细节图挤出首批。
            by_id = {row["id"]: row for row in images}
            ranked = [by_id[key] for key in ids] + [row for row in images if row["id"] not in ids]
            return {"status": "awaiting_selection", "preset": "slideshow",
                    "candidates": [{k: row[k] for k in ("id", "role", "selected")} for row in ranked[:24]],
                    "reason": "由 AI 核对候选并选图，可局部裁剪。仅一张可用时直接做单图动效"}
    reason = "按指定图片顺序" if item.image_ids else "按共用图、商品池和图片角色选取"
    return {"status": "waiting_desktop", "preset": "slideshow", "image_ids": ids,
            "selection_reason": "单图展示" if len(ids) == 1 else reason}
