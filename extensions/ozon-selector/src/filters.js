/* Ozon 选品筛选引擎与 Ozon 原生 URL 服务端筛选同步（原生粗筛优先 + 插件轻量补筛 + 防风控无塌缩隐藏）。 */
(function initOzonFilters(globalScope) {
  const CHINA_PAVILION_URL = "https://www.ozon.ru/highlight/tovary-iz-kitaya-935133/";
  const OZON_GLOBAL_URL = "https://www.ozon.ru/highlight/ozon-global-155600/";

  const OZON_SORT_OPTIONS = [
    { value: "", label: "默认排序（流行）" },
    { value: "new", label: "新品优先" },
    { value: "price", label: "价格从低到高" },
    { value: "price_desc", label: "价格从高到低" },
    { value: "rating", label: "高评分优先" },
    { value: "discount", label: "大幅折扣" },
  ];

  const OZON_DELIVERY_OPTIONS = [
    { value: "", label: "配送不限" },
    { value: "1", label: "今天达" },
    { value: "2", label: "明天达" },
    { value: "4", label: "最多 3 天" },
    { value: "8", label: "最多 7 天" },
  ];

  const DEFAULT_NATIVE_FILTERS = {
    minPrice: "",
    maxPrice: "",
    sorting: "", // "" | new | price | price_desc | rating | discount
    highRating: false, // is_high_rating=t
    chinaCountry: false, // country=20（原产国：中国）
    delivery: "", // "" | "1" | "2" | "4" | "8"
  };

  const DEFAULT_FILTERS = {
    origin: "all", // all | china | china_global（跨境，含中国）| local_ru
    minPrice: "",
    maxPrice: "",
    minRating: "",
    minDiscount: "",
    minReviews: "",
    maxReviews: "",
    maxDeliveryDays: "",
    deliveryDaysOp: "lte", // lte (≦) | gte (≧)
    includeKeywords: "",
    excludeKeywords: "",
    hideAds: false,
    hideFavorited: false,
    // dim（置灰弱化）| placeholder（visibility:hidden 占位隐藏，严禁 display:none 导致虚拟列表塌缩触发风控）
    displayMode: "dim",
  };

  const SCOPES = [
    { value: "china", label: "中国商品馆", path: new URL(CHINA_PAVILION_URL).pathname },
    { value: "global", label: "Ozon Global", path: new URL(OZON_GLOBAL_URL).pathname },
    { value: "all", label: "全站", path: "/" },
  ];

  function toOptionalNumber(value) {
    if (value == null || !String(value).trim()) return null;
    const num = Number(String(value).trim().replace(",", "."));
    return Number.isFinite(num) ? num : null;
  }

  function normalizeDisplayMode(mode) {
    if (mode === "placeholder" || mode === "hide") return "placeholder";
    return "dim";
  }

  function normalizeDeliveryDaysOp(op) {
    const clean = String(op || "").trim().toLowerCase();
    if (clean === "gte" || clean === ">=" || clean === "≥" || clean === "≧") {
      return "gte";
    }
    return "lte";
  }

  function splitKeywords(raw) {
    return String(raw || "")
      .split(/[,，;\n]+/)
      .map((s) => s.trim().toLowerCase())
      .filter(Boolean);
  }

  function discountPercent(product) {
    const price = toOptionalNumber(product.price);
    const original = toOptionalNumber(product.originalPrice);
    if (!(price > 0 && original > price)) return null;
    return (original - price) * 100 / original;
  }

  function evaluateProduct(product, filters, context = {}) {
    const f = { ...DEFAULT_FILTERS, ...(filters || {}) };
    const favoriteSkus = context.favoriteSkus instanceof Set ? context.favoriteSkus : new Set();
    const reasons = [];

    // 商品范围、原产国和发货地各自独立。
    if (f.origin === "china" && product.origin !== "china") {
      reasons.push("未确认中国发货");
    } else if (f.origin === "china_global" && !["china", "china_global"].includes(product.origin)) {
      reasons.push("未确认跨境发货");
    } else if (f.origin === "local_ru" && product.origin !== "local_ru") {
      reasons.push("未确认俄罗斯发货");
    }

    const minDiscount = toOptionalNumber(f.minDiscount);
    if (minDiscount !== null && minDiscount > 0) {
      const discount = discountPercent(product);
      if (discount === null) reasons.push("缺少可比原价");
      else if (discount + 1e-9 < minDiscount) reasons.push(`降价不足 ${minDiscount}%`);
    }

    // 2. 价格区间（按 Ozon 当前页面展示币种直接比对）
    const minPrice = toOptionalNumber(f.minPrice);
    const maxPrice = toOptionalNumber(f.maxPrice);
    const productPrice = product.price ?? product.priceRub ?? null;
    if (minPrice !== null || maxPrice !== null) {
      if (productPrice === null || productPrice === undefined) {
        reasons.push("缺少价格");
      } else {
        if (minPrice !== null && productPrice < minPrice) {
          reasons.push(`低于最低价 (${minPrice})`);
        }
        if (maxPrice !== null && productPrice > maxPrice) {
          reasons.push(`高于最高价 (${maxPrice})`);
        }
      }
    }

    // 3. 评分下限
    const minRating = toOptionalNumber(f.minRating);
    if (minRating !== null) {
      if (product.rating === null || product.rating === undefined || product.rating < minRating) {
        reasons.push(`评分低于 ${minRating}`);
      }
    }

    // 4. 评论数区间
    const minReviews = toOptionalNumber(f.minReviews);
    const maxReviews = toOptionalNumber(f.maxReviews);
    if (minReviews !== null || maxReviews !== null) {
      const count = toOptionalNumber(product.reviewsCount);
      if (count === null) {
        reasons.push("评论数未知");
      } else if (minReviews !== null && count < minReviews) {
        reasons.push(`评论少于 ${minReviews}`);
      } else if (maxReviews !== null && count > maxReviews) {
        reasons.push(`评论多于 ${maxReviews}`);
      }
    }

    // 5. 预计送达天数（支持 ≦ / ≧ 运算符）
    const targetDays = toOptionalNumber(f.maxDeliveryDays);
    const daysOp = normalizeDeliveryDaysOp(f.deliveryDaysOp);
    if (targetDays !== null) {
      if (product.deliveryDays === null || product.deliveryDays === undefined) {
        reasons.push("缺少送达天数");
      } else if (daysOp === "gte" && product.deliveryDays < targetDays) {
        reasons.push(`送达少于 ${targetDays} 天`);
      } else if (daysOp === "lte" && product.deliveryDays > targetDays) {
        reasons.push(`送达超过 ${targetDays} 天`);
      }
    }

    // 6. 标题关键词包含 / 排除
    const titleLower = String(product.title || "").toLowerCase();
    const includes = splitKeywords(f.includeKeywords);
    if (includes.length > 0 && !includes.some((kw) => titleLower.includes(kw))) {
      reasons.push("未命中包含词");
    }
    const excludes = splitKeywords(f.excludeKeywords);
    for (const kw of excludes) {
      if (titleLower.includes(kw)) {
        reasons.push(`命中排除词: ${kw}`);
        break;
      }
    }

    // 7. 广告位与已收藏过滤
    if (f.hideAds && product.isAd) {
      reasons.push("广告位");
    }
    if (f.hideFavorited && product.sku && favoriteSkus.has(String(product.sku))) {
      reasons.push("已收藏");
    }

    return {
      matched: reasons.length === 0,
      reasons,
    };
  }

  function hasActiveFilters(filters) {
    const f = { ...DEFAULT_FILTERS, ...(filters || {}) };
    return (
      f.origin !== "all" ||
      toOptionalNumber(f.minDiscount) > 0 ||
      String(f.minPrice || "").trim() !== "" ||
      String(f.maxPrice || "").trim() !== "" ||
      String(f.minRating || "").trim() !== "" ||
      toOptionalNumber(f.minReviews) !== null ||
      toOptionalNumber(f.maxReviews) !== null ||
      String(f.maxDeliveryDays || "").trim() !== "" ||
      String(f.includeKeywords || "").trim() !== "" ||
      String(f.excludeKeywords || "").trim() !== "" ||
      Boolean(f.hideAds) ||
      Boolean(f.hideFavorited)
    );
  }

  function catalogScope(url) {
    const path = new URL(url).pathname;
    return SCOPES.find((scope) => path === scope.path)?.value || "all";
  }

  function scopeUrl(currentUrl, scope, keyword) {
    const current = new URL(currentUrl);
    const text = (keyword ?? current.searchParams.get("text") ?? "").trim();
    const path = SCOPES.find((entry) => entry.value === scope).path;
    const target = new URL(scope === "all" && text ? "/search/" : path, current.origin);
    if (text) target.searchParams.set("text", text);
    return target.href;
  }

  function firstPage(url) {
    for (const key of ["page", "layout_page_index", "paginator_token"]) url.searchParams.delete(key);
    return url.href;
  }

  function formatCleanNumberString(val) {
    if (val === null || val === undefined || !Number.isFinite(val)) return "";
    return Number.isInteger(val) ? String(val) : String(Number(val.toFixed(2)));
  }

  /**
   * 从 Ozon 当前页面 URL 回读原生服务端筛选与排序参数，避免与 Ozon 左侧筛选栏冲突。
   */
  function parseOzonNativeFiltersFromUrl(urlString) {
    const out = { ...DEFAULT_NATIVE_FILTERS };
    try {
      const parsed = new URL(urlString);
      const rawPrice = parsed.searchParams.get("currency_price") || "";
      if (rawPrice.includes(";")) {
        const [rawLow, rawHigh] = rawPrice.split(";");
        const low = toOptionalNumber(rawLow);
        const high = toOptionalNumber(rawHigh);
        if (low !== null && low > 0) out.minPrice = formatCleanNumberString(low);
        if (high !== null && high > 0 && high < 9000000) out.maxPrice = formatCleanNumberString(high);
      }

      const sorting = String(parsed.searchParams.get("sorting") || "").trim();
      if (sorting && sorting !== "score" && OZON_SORT_OPTIONS.some((o) => o.value === sorting)) {
        out.sorting = sorting;
      }

      const highRating = parsed.searchParams.get("is_high_rating");
      out.highRating = highRating === "t" || highRating === "true" || highRating === "1";

      const countryVals = parsed.searchParams
        .getAll("country")
        .flatMap((v) => String(v).split(","))
        .map((v) => v.trim());
      out.chinaCountry = countryVals.includes("20");

      const delivery = String(parsed.searchParams.get("delivery") || "").trim();
      if (OZON_DELIVERY_OPTIONS.some((o) => o.value && o.value === delivery)) {
        out.delivery = delivery;
      }
    } catch {}
    return out;
  }

  // 只写实际编辑过的原生条件。精筛不会隐式覆盖高评级、配送或海外范围。
  function buildOzonNativeFilterUrl(currentUrl, changes) {
    const url = new URL(currentUrl);
    const params = url.searchParams;
    const before = parseOzonNativeFiltersFromUrl(currentUrl);
    const next = { ...before, ...changes };
    if (next.minPrice !== before.minPrice || next.maxPrice !== before.maxPrice) {
      const min = toOptionalNumber(next.minPrice);
      const max = toOptionalNumber(next.maxPrice);
      if (min === null && max === null) params.delete("currency_price");
      else {
        const low = Math.max(0, min ?? 0);
        const high = Math.max(low, max ?? 9999999);
        params.set("currency_price", `${low.toFixed(3)};${high.toFixed(3)}`);
      }
    }
    for (const key of ["sorting", "delivery"]) {
      if (next[key] === before[key]) continue;
      if (next[key]) params.set(key, next[key]);
      else params.delete(key);
    }
    if (next.highRating !== before.highRating) {
      if (next.highRating) params.set("is_high_rating", "t");
      else params.delete("is_high_rating");
    }
    if (next.chinaCountry !== before.chinaCountry) {
      const countries = params.getAll("country").flatMap((value) => value.split(","))
        .map((value) => value.trim()).filter((value) => value && value !== "20");
      if (next.chinaCountry) countries.unshift("20");
      if (countries.length) params.set("country", countries.join(","));
      else params.delete("country");
    }
    return url.href === currentUrl ? currentUrl : firstPage(url);
  }

  function isOzonHomePage(currentUrl) {
    try {
      const parsed = new URL(currentUrl);
      const path = parsed.pathname.replace(/\/+$/, "");
      return path === "" || path === "/my";
    } catch {
      return false;
    }
  }

  function supportsNativeFilterUrl(currentUrl) {
    try {
      const parsed = new URL(currentUrl);
      const path = parsed.pathname.toLowerCase();
      if (path.startsWith("/category/") || path.startsWith("/highlight/")) {
        return true;
      }
      if (path.startsWith("/search")) {
        return Boolean((parsed.searchParams.get("text") || "").trim());
      }
      return false;
    } catch {
      return false;
    }
  }

  const api = {
    CHINA_PAVILION_URL,
    OZON_GLOBAL_URL,
    OZON_SORT_OPTIONS,
    OZON_DELIVERY_OPTIONS,
    DEFAULT_NATIVE_FILTERS,
    DEFAULT_FILTERS,
    SCOPES,
    catalogScope,
    scopeUrl,
    firstPage,
    discountPercent,
    toOptionalNumber,
    normalizeDisplayMode,
    normalizeDeliveryDaysOp,
    splitKeywords,
    evaluateProduct,
    hasActiveFilters,
    isOzonHomePage,
    supportsNativeFilterUrl,
    parseOzonNativeFiltersFromUrl,
    buildOzonNativeFilterUrl,
  };

  globalScope.ChampionOzonFilters = api;
  if (typeof module !== "undefined" && module.exports) {
    module.exports = api;
  }
})(typeof globalThis !== "undefined" ? globalThis : window);
