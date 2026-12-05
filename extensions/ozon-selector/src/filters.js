/* Ozon 选品筛选引擎与 Ozon 原生 URL 筛选同步。 */
(function initOzonFilters(globalScope) {
  const DEFAULT_FILTERS = {
    origin: "all", // all | china_global | local_ru
    priceCurrency: "RUB", // RUB | CNY
    minPrice: "",
    maxPrice: "",
    minRating: "",
    minReviews: "",
    maxReviews: "",
    maxDeliveryDays: "",
    includeKeywords: "",
    excludeKeywords: "",
    hideAds: false,
    hideImported: false,
    displayMode: "dim", // dim | hide
  };

  function toOptionalNumber(value) {
    if (value === null || value === undefined || value === "") return null;
    const num = Number(String(value).trim().replace(",", "."));
    return Number.isFinite(num) ? num : null;
  }

  function splitKeywords(raw) {
    return String(raw || "")
      .split(/[,，;\n]+/)
      .map((s) => s.trim().toLowerCase())
      .filter(Boolean);
  }

  function toRub(amount, currency, rubCnyRate) {
    if (amount === null) return null;
    if (currency === "CNY") {
      const rate = Number(rubCnyRate) > 0 ? Number(rubCnyRate) : 12.5;
      return amount * rate;
    }
    return amount;
  }

  function rubToCny(rub, rubCnyRate) {
    const val = Number(rub);
    const rate = Number(rubCnyRate);
    if (!Number.isFinite(val) || val <= 0 || !Number.isFinite(rate) || rate <= 0) return null;
    return val / rate;
  }

  function evaluateProduct(product, filters, context = {}) {
    const f = { ...DEFAULT_FILTERS, ...(filters || {}) };
    const rubCnyRate = Number(context.rubCnyRate) > 0 ? Number(context.rubCnyRate) : 12.5;
    const importedSkus = context.importedSkus instanceof Set ? context.importedSkus : new Set();
    const reasons = [];

    // 1. 发货地筛选（全部 / 中国馆·海外 / 俄区本土）
    if (f.origin === "china_global" && product.origin !== "china_global") {
      reasons.push("非中国馆/海外发货");
    } else if (f.origin === "local_ru" && product.origin !== "local_ru") {
      reasons.push("非俄区本土发货");
    }

    // 2. 价格区间（支持 RUB / CNY）
    const minRub = toRub(toOptionalNumber(f.minPrice), f.priceCurrency, rubCnyRate);
    const maxRub = toRub(toOptionalNumber(f.maxPrice), f.priceCurrency, rubCnyRate);
    if (minRub !== null || maxRub !== null) {
      if (product.priceRub === null || product.priceRub === undefined) {
        reasons.push("缺少价格");
      } else {
        if (minRub !== null && product.priceRub < minRub) {
          reasons.push(`低于最低价 (${Math.round(minRub)}₽)`);
        }
        if (maxRub !== null && product.priceRub > maxRub) {
          reasons.push(`高于最高价 (${Math.round(maxRub)}₽)`);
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

    // 5. 预计送达天数上限
    const maxDays = toOptionalNumber(f.maxDeliveryDays);
    if (maxDays !== null) {
      if (product.deliveryDays === null || product.deliveryDays === undefined || product.deliveryDays > maxDays) {
        reasons.push(`送达超过 ${maxDays} 天`);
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

    // 7. 广告位与已入采集箱过滤
    if (f.hideAds && product.isAd) {
      reasons.push("广告位");
    }
    if (f.hideImported && product.sku && importedSkus.has(String(product.sku))) {
      reasons.push("已在采集箱");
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
      Boolean(f.hideImported)
    );
  }

  function isGlobalContextUrl(urlString) {
    try {
      const parsed = new URL(urlString);
      const path = parsed.pathname.toLowerCase();
      if (path.includes("tovary-iz-kitaya") || path.includes("iz-za-rubezha") || path.includes("/global")) {
        return true;
      }
      const fromGlobal = parsed.searchParams.get("from_global");
      const fromAbroad = parsed.searchParams.get("is_from_abroad");
      return fromGlobal === "true" || fromGlobal === "1" || fromAbroad === "t" || fromAbroad === "true";
    } catch {
      return false;
    }
  }

  /**
   * 将价格区间与中国馆/海外发货条件写入 Ozon 原生 URL 查询参数，便于服务端翻页精准返回。
   */
  function buildOzonNativeFilterUrl(currentUrl, filters, rubCnyRate = 12.5) {
    const parsed = new URL(currentUrl);
    const f = { ...DEFAULT_FILTERS, ...(filters || {}) };

    // 价格区间：currency_price=min.000;max.000
    const minRub = toRub(toOptionalNumber(f.minPrice), f.priceCurrency, rubCnyRate);
    const maxRub = toRub(toOptionalNumber(f.maxPrice), f.priceCurrency, rubCnyRate);
    if (minRub !== null || maxRub !== null) {
      const low = minRub !== null ? Math.max(0, Math.floor(minRub)) : 0;
      const high = maxRub !== null ? Math.max(low, Math.ceil(maxRub)) : 9999999;
      parsed.searchParams.set("currency_price", `${low}.000;${high}.000`);
    } else {
      parsed.searchParams.delete("currency_price");
    }

    // 发货地：海外/中国馆原生参数
    if (f.origin === "china_global") {
      parsed.searchParams.set("from_global", "true");
    } else {
      parsed.searchParams.delete("from_global");
      parsed.searchParams.delete("is_from_abroad");
    }

    // 评分下限：Ozon 原生高分筛选开关（>=4.5）
    const minRating = toOptionalNumber(f.minRating);
    if (minRating !== null && minRating >= 4.5) {
      parsed.searchParams.set("is_high_rating", "t");
    } else {
      parsed.searchParams.delete("is_high_rating");
    }

    // 切换条件时回到第一页
    parsed.searchParams.delete("page");
    return parsed.toString();
  }

  function buildChinaPavilionUrl(currentUrl) {
    try {
      const parsed = new URL(currentUrl);
      const path = parsed.pathname.toLowerCase();
      if (path.startsWith("/search") || path.startsWith("/category")) {
        parsed.searchParams.set("from_global", "true");
        parsed.searchParams.delete("page");
        return parsed.toString();
      }
      return `${parsed.origin}/search/?from_global=true`;
    } catch {
      return "https://www.ozon.ru/search/?from_global=true";
    }
  }

  const api = {
    DEFAULT_FILTERS,
    toOptionalNumber,
    splitKeywords,
    toRub,
    rubToCny,
    evaluateProduct,
    hasActiveFilters,
    isGlobalContextUrl,
    buildOzonNativeFilterUrl,
    buildChinaPavilionUrl,
  };

  globalScope.ChampionOzonFilters = api;
  if (typeof module !== "undefined" && module.exports) {
    module.exports = api;
  }
})(typeof globalThis !== "undefined" ? globalThis : window);
