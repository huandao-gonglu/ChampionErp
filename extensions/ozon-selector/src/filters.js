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
    origin: "all", // all | china_global | local_ru
    minPrice: "",
    maxPrice: "",
    minRating: "",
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

  const CHINA_CATEGORY_PRESETS = [
    { label: "中国商品馆", url: CHINA_PAVILION_URL },
    { label: "Ozon Global", url: OZON_GLOBAL_URL },
    { label: "电子数码·海外", url: "https://www.ozon.ru/category/elektronika-15500/?from_global=true" },
    { label: "家居日用·海外", url: "https://www.ozon.ru/category/dom-i-sad-14500/?from_global=true" },
  ];

  function toOptionalNumber(value) {
    if (value === null || value === undefined || value === "") return null;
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

  function evaluateProduct(product, filters, context = {}) {
    const f = { ...DEFAULT_FILTERS, ...(filters || {}) };
    const favoriteSkus = context.favoriteSkus instanceof Set ? context.favoriteSkus : new Set();
    const reasons = [];

    // 1. 发货地筛选（全部 / 中国馆·海外 / 俄区本土）
    if (f.origin === "china_global" && product.origin !== "china_global") {
      reasons.push("非中国馆/海外发货");
    } else if (f.origin === "local_ru" && product.origin !== "local_ru") {
      reasons.push("非俄区本土发货");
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
      const count = product.reviewsCount ?? 0;
      if (minReviews !== null && count < minReviews) {
        reasons.push(`评论少于 ${minReviews}`);
      }
      if (maxReviews !== null && count > maxReviews) {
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
      String(f.minPrice || "").trim() !== "" ||
      String(f.maxPrice || "").trim() !== "" ||
      String(f.minRating || "").trim() !== "" ||
      String(f.minReviews || "").trim() !== "" ||
      String(f.maxReviews || "").trim() !== "" ||
      String(f.maxDeliveryDays || "").trim() !== "" ||
      String(f.includeKeywords || "").trim() !== "" ||
      String(f.excludeKeywords || "").trim() !== "" ||
      Boolean(f.hideAds) ||
      Boolean(f.hideFavorited)
    );
  }

  function isChinaPavilionUrl(urlString) {
    try {
      const parsed = new URL(urlString);
      return parsed.pathname.toLowerCase().includes("tovary-iz-kitaya");
    } catch {
      return false;
    }
  }

  function isGlobalContextUrl(urlString) {
    try {
      const parsed = new URL(urlString);
      const path = parsed.pathname.toLowerCase();
      if (
        path.includes("tovary-iz-kitaya") ||
        path.includes("ozon-global") ||
        path.includes("iz-za-rubezha") ||
        path.includes("/global")
      ) {
        return true;
      }
      const fromGlobal = parsed.searchParams.get("from_global");
      const fromAbroad = parsed.searchParams.get("is_from_abroad");
      return fromGlobal === "true" || fromGlobal === "1" || fromAbroad === "t" || fromAbroad === "true";
    } catch {
      return false;
    }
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

  /**
   * 将价格区间、排序、高评级、中国原产国、配送时效与海外发货写入 Ozon 原生 URL，
   * 由 Ozon 服务端直接返回精准商品，大幅减少翻页与风控风险；同时保留用户在 Ozon 左侧栏勾选的品牌/类目等参数。
   */
  function buildOzonNativeFilterUrl(currentUrl, filters, nativeOverrides = null) {
    const parsed = new URL(currentUrl);
    const f = { ...DEFAULT_FILTERS, ...(filters || {}) };
    const n = {
      ...DEFAULT_NATIVE_FILTERS,
      minPrice: f.minPrice,
      maxPrice: f.maxPrice,
      ...(nativeOverrides || {}),
    };

    // 1. 价格区间：currency_price=min.000;max.000（实测按页面当前币种计价）
    const minVal = toOptionalNumber(n.minPrice);
    const maxVal = toOptionalNumber(n.maxPrice);
    if (minVal !== null || maxVal !== null) {
      const low = minVal !== null ? Math.max(0, minVal) : 0;
      const high = maxVal !== null ? Math.max(low, maxVal) : 9999999;
      parsed.searchParams.set("currency_price", `${low.toFixed(3)};${high.toFixed(3)}`);
    } else {
      parsed.searchParams.delete("currency_price");
    }

    // 2. 排序：sorting=new | price | price_desc | rating | discount
    if (n.sorting && n.sorting !== "score") {
      parsed.searchParams.set("sorting", n.sorting);
    } else {
      parsed.searchParams.delete("sorting");
    }

    // 3. 高评级：is_high_rating=t（原生勾选，或评分下限 >= 4.5）
    const minRating = toOptionalNumber(f.minRating);
    if (n.highRating || (minRating !== null && minRating >= 4.5)) {
      parsed.searchParams.set("is_high_rating", "t");
    } else {
      parsed.searchParams.delete("is_high_rating");
    }

    // 4. 原产国：中国 (country=20)，保留已勾选的其他国家
    const existingCountries = parsed.searchParams
      .getAll("country")
      .flatMap((v) => String(v).split(","))
      .map((v) => v.trim())
      .filter(Boolean);
    const nextCountries = existingCountries.filter((c) => c !== "20");
    if (n.chinaCountry) {
      nextCountries.unshift("20");
    }
    parsed.searchParams.delete("country");
    if (nextCountries.length > 0) {
      parsed.searchParams.set("country", nextCountries.join(","));
    }

    // 5. 配送时效：delivery=1|2|4|8（仅搜索/类目页原生支持）
    if (n.delivery && OZON_DELIVERY_OPTIONS.some((o) => o.value === n.delivery)) {
      parsed.searchParams.set("delivery", n.delivery);
    } else {
      parsed.searchParams.delete("delivery");
    }

    // 6. 海外参数：非中国馆页勾选仅中国馆时补 from_global=true
    if (f.origin === "china_global" && !isChinaPavilionUrl(currentUrl)) {
      parsed.searchParams.set("from_global", "true");
    } else if (f.origin !== "china_global") {
      parsed.searchParams.delete("from_global");
      parsed.searchParams.delete("is_from_abroad");
    }

    // 切换原生筛选时回到第一页，清理虚拟分页游标
    parsed.searchParams.delete("page");
    parsed.searchParams.delete("layout_page_index");
    parsed.searchParams.delete("paginator_token");
    return parsed.toString();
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

  function buildChinaSearchUrl(keyword, origin = "https://www.ozon.ru") {
    const clean = String(keyword || "").trim();
    const parsed = new URL("/highlight/tovary-iz-kitaya-935133/", origin);
    if (clean) {
      parsed.searchParams.set("text", clean);
    }
    return parsed.toString();
  }

  function buildChinaPavilionUrl(currentUrl) {
    try {
      const parsed = new URL(currentUrl);
      const text = (parsed.searchParams.get("text") || "").trim();
      const target = new URL("/highlight/tovary-iz-kitaya-935133/", parsed.origin);
      if (text) {
        target.searchParams.set("text", text);
      }
      return target.toString();
    } catch {
      return CHINA_PAVILION_URL;
    }
  }

  const api = {
    CHINA_PAVILION_URL,
    OZON_GLOBAL_URL,
    OZON_SORT_OPTIONS,
    OZON_DELIVERY_OPTIONS,
    DEFAULT_NATIVE_FILTERS,
    DEFAULT_FILTERS,
    CHINA_CATEGORY_PRESETS,
    toOptionalNumber,
    normalizeDisplayMode,
    normalizeDeliveryDaysOp,
    splitKeywords,
    evaluateProduct,
    hasActiveFilters,
    isChinaPavilionUrl,
    isGlobalContextUrl,
    isOzonHomePage,
    supportsNativeFilterUrl,
    parseOzonNativeFiltersFromUrl,
    buildOzonNativeFilterUrl,
    buildChinaSearchUrl,
    buildChinaPavilionUrl,
  };

  globalScope.ChampionOzonFilters = api;
  if (typeof module !== "undefined" && module.exports) {
    module.exports = api;
  }
})(typeof globalThis !== "undefined" ? globalThis : window);
