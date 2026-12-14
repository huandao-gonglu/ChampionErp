"""页面内容的纯解析函数。"""
from __future__ import annotations
import re
from html import unescape
from typing import Any
from urllib.parse import urljoin, urlparse

def normalize_space(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()

def html_to_text(html: str) -> str:
    cleaned = re.sub(r"(?is)<script.*?</script>|<style.*?</style>", " ", html)
    cleaned = re.sub(r"(?is)<br\s*/?>|</p>|</li>|</h[1-6]>", "\n", cleaned)
    text = re.sub(r"(?is)<[^>]+>", " ", cleaned)
    text = unescape(text)
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    text = re.sub(r"\n\s+", "\n", text)
    return text.strip()[:30000]

def clean_price_number(value: str) -> str:
    value = normalize_space(value)
    value = re.sub(r"[^0-9.,]", "", value)
    if "," in value and "." in value:
        value = value.replace(",", "")
    elif "," in value:
        parts = value.split(",")
        if len(parts[-1]) == 3:
            value = "".join(parts)
        else:
            value = ".".join(parts)
    return value.strip(".")

def normalize_image_url(value: str, page_url: str) -> str:
    value = value.replace("\\/", "/").strip()
    value = unescape(value)
    if not value or value.startswith("data:"):
        return ""
    return urljoin(page_url, value)

def extract_product_image_urls(html: str, page_url: str, limit: int = 7) -> list[str]:
    candidates: list[str] = []
    patterns = [
        r'"hiRes"\s*:\s*"([^"]+)"',
        r'"large"\s*:\s*"([^"]+)"',
        r'"mainUrl"\s*:\s*"([^"]+)"',
        r'"landingImage"\s*:\s*"([^"]+)"',
        r'"imageUrl"\s*:\s*"([^"]+)"',
        r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)["\']',
        r'<meta[^>]+name=["\']twitter:image["\'][^>]+content=["\']([^"\']+)["\']',
        r'<img[^>]+(?:data-old-hires|data-a-dynamic-image|data-large-image|data-src|src)=["\']([^"\']+)["\']',
        r'data-a-dynamic-image=["\']([^"\']+)["\']',
    ]
    for pattern in patterns:
        for match in re.findall(pattern, html, flags=re.I):
            if match.startswith("{"):
                candidates.extend(re.findall(r'"(https?://[^"]+)"', match))
            else:
                candidates.append(match)
    for block_pattern in [
        r'(?is)"colorImages"\s*:\s*\{.*?\]\s*\}',
        r'(?is)"imageBlockData"\s*:\s*\{.*?\}\s*,\s*"',
    ]:
        for block in re.findall(block_pattern, html):
            candidates.extend(
                re.findall(r'https?:\\?/\\?/[^"\'\s<>]+?\.(?:jpg|jpeg|png|webp)[^"\'\s<>]*', block, flags=re.I)
            )

    clean: list[str] = []
    seen: set[str] = set()
    for item in candidates:
        for raw_url in re.findall(r"https?:\\?/\\?/[^\"'{}\s<>]+|//[^\"'{}\s<>]+|^[^\"'{}\s]+$", item):
            url = normalize_image_url(raw_url, page_url)
            url = upscale_amazon_image_url(url)
            lowered = url.lower()
            if not url or url in seen:
                continue
            if not any(ext in lowered for ext in [".jpg", ".jpeg", ".png", ".webp"]):
                continue
            if any(skip in lowered for skip in ["sprite", "logo", "avatar", "icon"]):
                continue
            seen.add(url)
            clean.append(url)
            if len(clean) >= limit:
                return clean
    return clean[:limit]

def upscale_amazon_image_url(url: str) -> str:
    if "media-amazon." not in url.lower() and "ssl-images-amazon." not in url.lower():
        return url
    return re.sub(r"\._[^./]*(?=\.(?:jpg|jpeg|png|webp)(?:$|\?))", "", url, flags=re.I)

def extract_page_title(html: str) -> str:
    for pattern in [
        r'(?is)<span[^>]+id=["\']productTitle["\'][^>]*>(.*?)</span>',
        r'(?is)<h1[^>]*>(.*?)</h1>',
        r'(?is)<title[^>]*>(.*?)</title>',
    ]:
        match = re.search(pattern, html)
        if match:
            return normalize_space(html_to_text(match.group(1)))
    return ""

def infer_product_from_title(title: str) -> dict[str, Any]:
    lowered = title.lower()
    inferred: dict[str, Any] = {}
    words = title.split()
    if words:
        inferred["brand"] = words[0]
    if any(term in lowered for term in ["fishing", "bobber", "float", "crappie", "bass", "trout"]):
        inferred["category"] = "钓鱼浮漂/渔具配件"
        inferred["target_customer"] = "钓鱼爱好者、户外垂钓用户"
    count = re.search(r"\b(\d+)\s*(?:pcs|pieces|pack|count)\b", lowered)
    if count:
        inferred["package_includes"] = [f"{count.group(1)} 件产品"]
    size = re.search(r"\b(\d+(?:\.\d+)?)\s*(?:-|,|/|to)?\s*(\d+(?:\.\d+)?)?\s*(?:inch|inches|in)\b", lowered)
    if size:
        if size.group(2):
            inferred["dimensions"] = f"{size.group(1)}-{size.group(2)} inch"
        else:
            inferred["dimensions"] = f"{size.group(1)} inch"
    if "foam" in lowered:
        inferred["materials"] = ["泡沫"]
    return inferred

def extract_price_currency(html: str) -> tuple[str, str]:
    for pattern in [
        r'"displayPrice"\s*:\s*"\$([0-9][0-9,.]*)"',
        r'<meta[^>]+property=["\']product:price:amount["\'][^>]+content=["\']([0-9][0-9,.]*)["\']',
        r'<span[^>]+id=["\']priceblock_(?:ourprice|dealprice|saleprice)["\'][^>]*>\s*\$([0-9][0-9,.]*)',
        r'<input[^>]+id=["\']twister-plus-price-data-price["\'][^>]+value=["\']([0-9][0-9,.]*)["\']',
    ]:
        match = re.search(pattern, html, flags=re.I)
        if match:
            price = clean_price_number(match.group(1))
            if price:
                return price, "USD"

    is_amazon = "amazon.com" in html.lower() or "Amazon.com" in html
    amazon_regions = []
    for region_id in [
        "corePrice_feature_div",
        "corePriceDisplay_desktop_feature_div",
        "apex_desktop",
        "desktop_buybox",
        "buybox",
    ]:
        match = re.search(
            rf'(?is)id=["\']{region_id}["\'][^>]*>(.*?)(?:id=["\'][^"\']+["\']|</body>)',
            html,
        )
        if match:
            amazon_regions.append(match.group(1))
    for region in amazon_regions:
        offscreen = re.search(
            r'(?is)<span[^>]+class=["\'][^"\']*a-offscreen[^"\']*["\'][^>]*>\s*(?:US\$|\$)\s*([0-9][0-9,.]*)',
            region,
        )
        if offscreen:
            price = clean_price_number(offscreen.group(1))
            if price:
                return price, "USD"
        amazon = re.search(
            r'(?is)class=["\'][^"\']*a-price-whole[^"\']*["\'][^>]*>(.*?)<.*?class=["\'][^"\']*a-price-fraction[^"\']*["\'][^>]*>(.*?)<',
            region,
        )
        if amazon:
            whole = clean_price_number(html_to_text(amazon.group(1)))
            fraction = clean_price_number(html_to_text(amazon.group(2)))
            if whole:
                return f"{whole}.{fraction or '00'}", "USD"

    amazon_price = re.search(
        r'(?is)<span[^>]+class=["\'][^"\']*a-price-whole[^"\']*["\'][^>]*>\s*([0-9][0-9,]*)\s*<.*?'
        r'<span[^>]+class=["\'][^"\']*a-price-fraction[^"\']*["\'][^>]*>\s*([0-9]{2})\s*<',
        html,
    )
    if amazon_price:
        whole = clean_price_number(amazon_price.group(1))
        fraction = clean_price_number(amazon_price.group(2))
        try:
            value = float(f"{whole}.{fraction or '00'}")
            if 0 < value < 10000:
                return f"{whole}.{fraction or '00'}", "USD"
        except ValueError:
            pass

    if is_amazon:
        return "", ""

    text = html_to_text(html)
    patterns = [
        (r"(MXN|Mex\$)\s*([0-9][0-9,.]*)", "MXN"),
        (r"(RUB|₽)\s*([0-9][0-9,.]*)", "RUB"),
        (r"(￥|¥|CNY|RMB)\s*([0-9][0-9,.]*)", "CNY"),
        (r"(US\$|USD|\$)\s*([0-9][0-9,.]*)", "USD"),
    ]
    for pattern, currency in patterns:
        for match in re.finditer(pattern, text, flags=re.I):
            price = clean_price_number(match.group(2))
            try:
                if price and 0 < float(price) < 100000:
                    return price, currency
            except ValueError:
                continue
    return "", ""

def inch_to_cm(value: float) -> float:
    return value * 2.54

def ounce_to_kg(value: float) -> float:
    return value * 0.0283495231

def pound_to_kg(value: float) -> float:
    return value * 0.45359237

def format_cm(value: float) -> str:
    text = f"{value:.1f}"
    return text.rstrip("0").rstrip(".")

def extract_measurements(html: str) -> tuple[str, str]:
    text = html_to_text(html)
    text = normalize_space(text)
    raw = unescape(html)
    search_text = normalize_space(f"{text} {raw}")
    dimensions = ""
    weight_kg = ""

    dim_patterns = [
        r"(?:Product Dimensions|Item Dimensions|Package Dimensions|Product size|Package size|Assembled Dimensions|商品尺寸|包装尺寸|产品尺寸)[^0-9]{0,80}([0-9.,]+)\s*(?:x|×|\*)\s*([0-9.,]+)\s*(?:x|×|\*)\s*([0-9.,]+)\s*(inches|inch|in|cm|centimeters|厘米)",
        r"(?:尺寸|规格)[^0-9]{0,30}([0-9.,]+)\s*(?:x|×|\*)\s*([0-9.,]+)\s*(?:x|×|\*)\s*([0-9.,]+)\s*(inches|inch|in|cm|centimeters|厘米)",
        r'"(?:item_dimensions|product_dimensions|package_dimensions)"[^{}]{0,300}?"length"[^0-9]{0,40}([0-9.]+)[^{}]{0,120}?"width"[^0-9]{0,40}([0-9.]+)[^{}]{0,120}?"height"[^0-9]{0,40}([0-9.]+)[^{}]{0,120}?"unit"[^A-Za-z]{0,20}"?(inches|inch|in|cm|centimeters)',
        r"([0-9.,]+)\s*(?:x|×|\*)\s*([0-9.,]+)\s*(?:x|×|\*)\s*([0-9.,]+)\s*(inches|inch|in|cm|centimeters|厘米)",
    ]
    for pattern in dim_patterns:
        match = re.search(pattern, search_text, flags=re.I)
        if match:
            values = [float(match.group(i).replace(",", ".")) for i in range(1, 4)]
            unit = match.group(4).lower()
            if unit in {"inches", "inch", "in"}:
                values = [inch_to_cm(value) for value in values]
            dimensions = " x ".join(format_cm(value) for value in values) + " cm"
            break

    weight_patterns = [
        r"(?:Item Weight|Product Weight|Package Weight|Shipping Weight|商品重量|产品重量|包装重量|净重|毛重)[^0-9]{0,80}([0-9.,]+)\s*(kilograms|kilogram|kg|grams|gram|g|ounces|ounce|oz|pounds|pound|lbs|lb|千克|克|磅)",
        r'"(?:item_weight|product_weight|package_weight)"[^{}]{0,200}?"value"[^0-9]{0,40}([0-9.]+)[^{}]{0,120}?"unit"[^A-Za-z]{0,20}"?(kilograms|kilogram|kg|grams|gram|g|ounces|ounce|oz|pounds|pound|lbs|lb)',
        r"([0-9.,]+)\s*(kilograms|kilogram|kg|grams|gram|g|ounces|ounce|oz|pounds|pound|lbs|lb|千克|克|磅)\s*(?:Item Weight|Product Weight|Package Weight|Shipping Weight|商品重量|产品重量|包装重量)",
    ]
    for pattern in weight_patterns:
        match = re.search(pattern, search_text, flags=re.I)
        if match:
            value = float(match.group(1).replace(",", "."))
            unit = match.group(2).lower()
            if unit in {"grams", "gram", "g", "克"}:
                value = value / 1000
            elif unit in {"ounces", "ounce", "oz"}:
                value = ounce_to_kg(value)
            elif unit in {"pounds", "pound", "lbs", "lb", "磅"}:
                value = pound_to_kg(value)
            weight_kg = f"{value:.3f}".rstrip("0").rstrip(".")
            break

    return dimensions, weight_kg

def extract_semantic_measurements(html: str) -> dict[str, str]:
    """区分提取页面中的产品本体尺寸/净重与包装尺寸/毛重。"""
    text = normalize_space(html_to_text(html))
    raw = unescape(html)
    search_text = normalize_space(f"{text} {raw}")

    def _match_dim(patterns: list[str]) -> str:
        for pattern in patterns:
            match = re.search(pattern, search_text, flags=re.I)
            if match:
                values = [float(match.group(i).replace(",", ".")) for i in range(1, 4)]
                unit = match.group(4).lower()
                if unit in {"inches", "inch", "in"}:
                    values = [inch_to_cm(value) for value in values]
                return " x ".join(format_cm(value) for value in values) + " cm"
        return ""

    def _match_weight(patterns: list[str]) -> str:
        for pattern in patterns:
            match = re.search(pattern, search_text, flags=re.I)
            if match:
                value = float(match.group(1).replace(",", "."))
                unit = match.group(2).lower()
                if unit in {"grams", "gram", "g", "克"}:
                    value = value / 1000
                elif unit in {"ounces", "ounce", "oz"}:
                    value = ounce_to_kg(value)
                elif unit in {"pounds", "pound", "lbs", "lb", "磅"}:
                    value = pound_to_kg(value)
                return f"{value:.3f}".rstrip("0").rstrip(".")
        return ""

    product_dims = _match_dim([
        r"(?:Product Dimensions|Item Dimensions|Product size|Assembled Dimensions|商品尺寸|产品尺寸|外观尺寸|机身尺寸)[^0-9]{0,80}([0-9.,]+)\s*(?:x|×|\*)\s*([0-9.,]+)\s*(?:x|×|\*)\s*([0-9.,]+)\s*(inches|inch|in|cm|centimeters|厘米)",
        r'"(?:item_dimensions|product_dimensions)"[^{}]{0,300}?"length"[^0-9]{0,40}([0-9.]+)[^{}]{0,120}?"width"[^0-9]{0,40}([0-9.]+)[^{}]{0,120}?"height"[^0-9]{0,40}([0-9.]+)[^{}]{0,120}?"unit"[^A-Za-z]{0,20}"?(inches|inch|in|cm|centimeters)',
        r"(?:尺寸|规格)[^0-9]{0,30}([0-9.,]+)\s*(?:x|×|\*)\s*([0-9.,]+)\s*(?:x|×|\*)\s*([0-9.,]+)\s*(inches|inch|in|cm|centimeters|厘米)",
    ])
    package_dims = _match_dim([
        r"(?:Package Dimensions|Package size|Shipping Dimensions|包装尺寸|包裹尺寸|物流尺寸)[^0-9]{0,80}([0-9.,]+)\s*(?:x|×|\*)\s*([0-9.,]+)\s*(?:x|×|\*)\s*([0-9.,]+)\s*(inches|inch|in|cm|centimeters|厘米)",
        r'"package_dimensions"[^{}]{0,300}?"length"[^0-9]{0,40}([0-9.]+)[^{}]{0,120}?"width"[^0-9]{0,40}([0-9.]+)[^{}]{0,120}?"height"[^0-9]{0,40}([0-9.]+)[^{}]{0,120}?"unit"[^A-Za-z]{0,20}"?(inches|inch|in|cm|centimeters)',
    ])
    if not product_dims and not package_dims:
        product_dims = _match_dim([
            r"([0-9.,]+)\s*(?:x|×|\*)\s*([0-9.,]+)\s*(?:x|×|\*)\s*([0-9.,]+)\s*(inches|inch|in|cm|centimeters|厘米)",
        ])

    product_weight = _match_weight([
        r"(?:Item Weight|Product Weight|商品重量|产品重量|净重)[^0-9]{0,80}([0-9.,]+)\s*(kilograms|kilogram|kg|grams|gram|g|ounces|ounce|oz|pounds|pound|lbs|lb|千克|克|磅)",
        r'"(?:item_weight|product_weight)"[^{}]{0,200}?"value"[^0-9]{0,40}([0-9.]+)[^{}]{0,120}?"unit"[^A-Za-z]{0,20}"?(kilograms|kilogram|kg|grams|gram|g|ounces|ounce|oz|pounds|pound|lbs|lb)',
        r"([0-9.,]+)\s*(kilograms|kilogram|kg|grams|gram|g|ounces|ounce|oz|pounds|pound|lbs|lb|千克|克|磅)\s*(?:Item Weight|Product Weight|商品重量|产品重量)",
    ])
    package_weight = _match_weight([
        r"(?:Package Weight|Shipping Weight|包装重量|毛重)[^0-9]{0,80}([0-9.,]+)\s*(kilograms|kilogram|kg|grams|gram|g|ounces|ounce|oz|pounds|pound|lbs|lb|千克|克|磅)",
        r'"package_weight"[^{}]{0,200}?"value"[^0-9]{0,40}([0-9.]+)[^{}]{0,120}?"unit"[^A-Za-z]{0,20}"?(kilograms|kilogram|kg|grams|gram|g|ounces|ounce|oz|pounds|pound|lbs|lb)',
        r"([0-9.,]+)\s*(kilograms|kilogram|kg|grams|gram|g|ounces|ounce|oz|pounds|pound|lbs|lb|千克|克|磅)\s*(?:Package Weight|Shipping Weight|包装重量)",
    ])
    return {
        "product_dimensions": product_dims,
        "package_dimensions": package_dims,
        "product_weight_kg": product_weight,
        "package_weight_kg": package_weight,
    }


__all__ = ['normalize_space', 'html_to_text', 'clean_price_number', 'normalize_image_url', 'extract_product_image_urls', 'upscale_amazon_image_url', 'extract_page_title', 'infer_product_from_title', 'extract_price_currency', 'inch_to_cm', 'ounce_to_kg', 'pound_to_kg', 'format_cm', 'extract_measurements', 'extract_semantic_measurements']
