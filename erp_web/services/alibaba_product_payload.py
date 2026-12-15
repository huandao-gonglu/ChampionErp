"""将 1688 商详转换为 ERP 采集资料。"""
from __future__ import annotations

import re
from copy import deepcopy
from typing import Any

from erp_shared.source_parser import _weight_text_to_kg
from erp_web.product_model import parse_dimensions_text


def first_text(*values: Any) -> str:
    for value in values:
        if value is None:
            continue
        if isinstance(value, (int, float)):
            return str(value)
        text = str(value).strip()
        if text:
            return text
    return ""


def nested_values(value: Any) -> list[Any]:
    if isinstance(value, dict):
        values: list[Any] = [value]
        for item in value.values():
            values.extend(nested_values(item))
        return values
    if isinstance(value, list):
        values = []
        for item in value:
            values.extend(nested_values(item))
        return values
    return []


def find_first_key(raw: Any, keys: set[str]) -> Any:
    lowered = {key.lower() for key in keys}
    for node in nested_values(raw):
        if not isinstance(node, dict):
            continue
        for key, value in node.items():
            if str(key).lower() in lowered and value not in (None, "", [], {}):
                return value
    return None


def collect_image_urls(raw: Any) -> list[str]:
    images: list[str] = []
    image_keys = {"image", "images", "imageurl", "imageurls", "picurl", "picurls", "mainimage", "mainimageurl", "detailimages"}
    for node in nested_values(raw):
        if not isinstance(node, dict):
            continue
        for key, value in node.items():
            if str(key).lower() not in image_keys:
                continue
            candidates = value if isinstance(value, list) else [value]
            for candidate in candidates:
                if isinstance(candidate, dict):
                    candidate = first_text(candidate.get("url"), candidate.get("imageUrl"), candidate.get("picUrl"), candidate.get("path"))
                url = str(candidate or "").strip()
                if url.startswith("//"):
                    url = f"https:{url}"
                if url.startswith(("http://", "https://")) and url not in images:
                    images.append(url)
    return images[:30]


def collect_video_items(raw: Any) -> list[dict[str, str]]:
    videos: list[dict[str, str]] = []
    seen: set[str] = set()
    video_keys = {
        "mainvideo", "detailvideo", "video", "videos", "videourl",
        "videourls", "offervideo", "productvideo", "mainvideourl", "detailvideourl",
    }

    def add(raw_url: Any, *, cover_url: Any = "", title: Any = "", position: str = "") -> None:
        url = str(raw_url or "").strip()
        if url.startswith("//"):
            url = f"https:{url}"
        if not url.startswith(("http://", "https://")) or url in seen:
            return
        cover = str(cover_url or "").strip()
        if cover.startswith("//"):
            cover = f"https:{cover}"
        if not cover.startswith(("http://", "https://")):
            cover = ""
        seen.add(url)
        videos.append({
            "url": url,
            "cover_url": cover,
            "title": str(title or "").strip()[:240],
            "position": position,
        })

    for node in nested_values(raw):
        if not isinstance(node, dict):
            continue
        for key, value in node.items():
            lowered = str(key).lower()
            if lowered not in video_keys:
                continue
            position = "main" if "main" in lowered else ("detail" if "detail" in lowered else "")
            candidates = value if isinstance(value, list) else [value]
            for candidate in candidates:
                if isinstance(candidate, dict):
                    add(
                        first_text(candidate.get("videoUrl"), candidate.get("url"), candidate.get("playUrl"), candidate.get("src")),
                        cover_url=first_text(candidate.get("coverUrl"), candidate.get("poster"), candidate.get("picUrl"), candidate.get("cover")),
                        title=first_text(candidate.get("title"), candidate.get("name")),
                        position=position,
                    )
                elif isinstance(candidate, str):
                    add(candidate, position=position)
    return videos[:20]


def collect_attributes(raw: Any) -> dict[str, str]:
    attrs: dict[str, str] = {}
    attr_payload = find_first_key(raw, {"attributes", "productAttribute", "productAttributes", "saleInfo", "productFeatureList"})
    candidates = attr_payload if isinstance(attr_payload, list) else [attr_payload]
    for item in candidates:
        if not isinstance(item, dict):
            continue
        name = first_text(item.get("name"), item.get("key"), item.get("attributeName"), item.get("fidName"))
        value = first_text(item.get("value"), item.get("attributeValue"), item.get("val"), item.get("featureValue"))
        if name and value:
            attrs[name[:80]] = value[:300]
    for key in ("brand", "brandName", "model", "categoryName", "unit", "minOrderQuantity"):
        value = find_first_key(raw, {key})
        text = first_text(value)
        if text:
            attrs.setdefault(key, text[:300])
    return attrs


def collect_skus(raw: Any) -> list[dict[str, str]]:
    sku_payload = find_first_key(raw, {"skuInfos", "skuInfo", "skuList", "productSkuInfos"})
    rows = sku_payload if isinstance(sku_payload, list) else []
    skus: list[dict[str, str]] = []
    for index, item in enumerate(rows):
        if not isinstance(item, dict):
            continue
        attrs = dict(item["attributes"]) if isinstance(item.get("attributes"), dict) else {}
        sku_image = ""
        for attribute in item.get("skuAttributes") or []:
            if isinstance(attribute, dict):
                if attribute.get("attributeName") and attribute.get("value"):
                    attrs[attribute["attributeName"]] = attribute["value"]
                sku_image = sku_image or attribute.get("skuImageUrl") or ""
        price = find_first_key(item, {"price", "discountPrice", "retailPrice", "consignPrice"})
        stock = find_first_key(item, {"stock", "amountOnSale", "canBookCount", "inventory"})
        name = first_text(item.get("skuName"), item.get("name"), " / ".join(str(v) for v in attrs.values()), item.get("specId"), f"SKU {index + 1}")
        skus.append(
            {
                "id": first_text(item.get("skuId"), item.get("id")),
                "spec_id": first_text(item.get("specId")),
                "name": name,
                "options": {str(key): str(value) for key, value in attrs.items() if value is not None},
                "price": first_text(price),
                "stock": str(stock) if stock is not None else "",
                "image": first_text(item.get("imageUrl"), item.get("picUrl"), item.get("image"), sku_image),
            }
        )
    return skus


def _parse_structured_weight(raw: Any, keys: set[str], unit_keys: set[str]) -> str:
    structured = first_text(find_first_key(raw, keys))
    if not structured:
        return ""
    converted = _weight_text_to_kg(structured)
    if converted:
        return converted
    unit_hint = first_text(find_first_key(raw, unit_keys)).lower()
    cleaned = structured.replace(",", ".").strip()
    if re.fullmatch(r"\d+(?:\.\d+)?", cleaned):
        number = float(cleaned)
        if number > 0:
            if unit_hint in {"g", "gram", "grams", "克"}:
                return f"{number / 1000:g}"
            return f"{number:g}"
    return ""


def _parse_1688_api_weights_kg(raw: Any, attrs: dict[str, str]) -> tuple[str, str]:
    """区分 1688 API 净重/产品重量与毛重/包装重量，统一归一化为千克。"""
    package_weight = _parse_structured_weight(raw, {"grossWeight"}, {"grossWeightUnit", "weightUnit"})
    if not package_weight:
        for key in ("毛重", "包装重量"):
            converted = _weight_text_to_kg(attrs.get(key))
            if converted:
                package_weight = converted
                break
    product_weight = _parse_structured_weight(raw, {"netWeight", "weight"}, {"netWeightUnit", "weightUnit"})
    if not product_weight:
        for key in ("净重", "产品重量", "商品重量", "单品重量", "重量"):
            converted = _weight_text_to_kg(attrs.get(key))
            if converted:
                product_weight = converted
                break
    return product_weight, package_weight


def _parse_1688_api_weight_kg(raw: Any, attrs: dict[str, str]) -> str:
    """兼容旧调用方：优先返回毛重，否则返回产品重量。"""
    product_weight, package_weight = _parse_1688_api_weights_kg(raw, attrs)
    return package_weight or product_weight


def parse_1688_api_product(raw: dict[str, Any], source_url: str, offer_id: str) -> dict[str, Any]:
    title = first_text(
        find_first_key(raw, {"subject", "title", "name", "productName", "offerTitle"}),
        f"1688 商品 {offer_id}",
    )
    price = first_text(find_first_key(raw, {"price", "priceRange", "salePrice", "consignPrice", "promotionPrice"}))
    attrs = collect_attributes(raw)
    images = collect_image_urls(raw)
    source_videos = collect_video_items(raw)
    skus = collect_skus(raw)
    collected_offer = first_text(find_first_key(raw, {"productID", "productId", "offerId"}), offer_id)
    for sku in skus:
        sku["offer_id"] = collected_offer
    dimensions = parse_dimensions_text(
        first_text(
            find_first_key(raw, {"dimensions", "size", "specification", "规格"}),
            attrs.get("产品尺寸"),
            attrs.get("商品尺寸"),
            attrs.get("外观尺寸"),
            attrs.get("尺寸"),
            attrs.get("规格"),
        ),
        default_unit="mm",
    )
    package_dimensions = parse_dimensions_text(
        first_text(
            find_first_key(raw, {"packageDimensions", "packageSize"}),
            attrs.get("包装尺寸"),
            attrs.get("包裹尺寸"),
        ),
        default_unit="cm",
    )
    product_weight_kg, package_weight_kg = _parse_1688_api_weights_kg(raw, attrs)
    weight_kg = package_weight_kg or product_weight_kg
    material = first_text(find_first_key(raw, {"material", "材质"}), attrs.get("材质"))
    brand = first_text(find_first_key(raw, {"brand", "brandName"}), attrs.get("brand"), attrs.get("brandName"), attrs.get("品牌"))
    model = first_text(find_first_key(raw, {"model", "货号"}), attrs.get("model"), attrs.get("型号"), attrs.get("货号"))
    return {
        "source_url": source_url,
        "source_platform": "1688",
        "title": title,
        "price": price,
        "currency": "CNY" if price else "",
        "images": images,
        "source_videos": source_videos,
        "dimensions": dimensions,
        "package_dimensions": package_dimensions,
        "product_weight_kg": product_weight_kg,
        "package_weight_kg": package_weight_kg,
        "weight_kg": weight_kg,
        "material": material,
        "skus": skus,
        "attributes": attrs,
        "brand": brand,
        "model": model,
        "collect_status": "success",
        "api_offer_id": offer_id,
        "api_raw": deepcopy(raw),
    }
