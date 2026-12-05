/* Ozon 列表页与详情页解析器：支持 API JSON 拦截 + SSR state + 语义 DOM 双重解析，兼容中文/俄文与 CNY/RUB 等多币种。 */
(function initOzonParser(globalScope) {
  const MONTH_MAP = {
    "январ": 0, "янв": 0,
    "феврал": 1, "фев": 1,
    "март": 2, "мар": 2,
    "апрел": 3, "апр": 3,
    "май": 4, "мая": 4, "мае": 4,
    "июн": 5,
    "июл": 6,
    "август": 7, "авг": 7,
    "сентябр": 8, "сен": 8, "сент": 8,
    "октябр": 9, "окт": 9,
    "ноябр": 10, "ноя": 10,
    "декабр": 11, "дек": 11,
  };

  const CN_MONTH_MAP = {
    "一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5,
    "七": 6, "八": 7, "九": 8, "十": 9, "十一": 10, "十二": 11,
  };

  const OVERSEAS_MARKERS = [
    "из-за рубежа",
    "из\u2011за рубежа",
    "из\u2013за рубежа",
    "доставка из-за рубежа",
    "доставка из\u2011за рубежа",
    "из китая",
    "доставка из китая",
    "товары из китая",
    "ozon global",
    "crossborder",
    "таможен",
    "пошлин",
    "паспортные данные",
    "доставка из гонконга",
    "доставка из турции",
    "china",
    "中国商品",
    "从中国",
    "中国发货",
    "来自中国",
    "海外发货",
    "跨境配送",
    "跨境",
    "关税",
    "中国香港",
    "吉林省",
    "广东省",
    "浙江省",
    "福建省",
    "江苏省",
    "山东省",
    "义乌",
    "深圳",
  ];

  const LOCAL_MARKERS = [
    "сегодня",
    "завтра",
    "послезавтра",
    "за час",
    "express",
    "экспресс",
    "ozon fresh",
    "со склада ozon",
    "склад ozon",
    "今天",
    "今日",
    "明天",
    "明日",
    "后天",
    "次日达",
    "ozon 仓库",
    "ozon仓库",
  ];

  const SKU_PATH_RE = /\/product\/(?:[^/?#]*-)?(\d{4,})(?:\/|$)/i;
  const PRICE_UNIT_SKIP_RE = /^\s*(?:v\b|伏|w\b|瓦|kw\b|a\b|ma\b|mah\b|hz\b|ghz\b|mhz\b|cm\b|mm\b|m\b|km\b|kg\b|g\b|mg\b|ml\b|l\b|gb\b|tb\b|mb\b|см|мм|м\b|кг|г\b|мл|л\b|вт|ч\b|厘米|毫米|米|千克|公斤|克|毫升|升|英寸|寸|件|个|只|片|支|颗|节|%|¥|￥|₽|\$|€)/i;

  function cleanSpaces(text) {
    return String(text || "").replace(/[\u00a0\u2007\u2008\u2009\u200a\u202f\s]+/g, " ").trim();
  }

  function extractSkuFromUrl(url) {
    const raw = String(url || "").trim();
    if (!raw) return "";
    const withoutQuery = raw.split("?")[0].split("#")[0];
    const match = withoutQuery.match(SKU_PATH_RE);
    return match ? match[1] : "";
  }

  function canonicalProductUrl(url, origin = "https://www.ozon.ru") {
    const raw = String(url || "").trim();
    if (!raw) return "";
    try {
      const parsed = new URL(raw, origin);
      const cleanPath = parsed.pathname.replace(/\/+$/, "") + "/";
      return `${parsed.protocol}//${parsed.host}${cleanPath}`;
    } catch {
      return raw.split("?")[0].split("#")[0];
    }
  }

  function upgradeImageUrl(url) {
    const raw = String(url || "").trim();
    if (!raw) return "";
    let full = raw;
    if (full.startsWith("//")) full = `https:${full}`;
    if (!full.startsWith("http://") && !full.startsWith("https://")) return "";
    if (/\/(wc|c)(50|100|150|200|250|300|350|400|500|600|700)\//i.test(full)) {
      return full.replace(/\/(wc|c)(50|100|150|200|250|300|350|400|500|600|700)\//i, "/wc1000/");
    }
    return full;
  }

  function isValidProductImage(url) {
    const clean = String(url || "").trim().toLowerCase();
    if (!clean.startsWith("http://") && !clean.startsWith("https://")) return false;
    if (clean.includes("badge") || clean.includes("icon") || clean.includes("sprite") || clean.endsWith(".svg")) {
      return false;
    }
    return clean.includes("ozone.ru") || clean.includes("ozon.ru") || /\.(jpg|jpeg|png|webp)(\?|$)/i.test(clean);
  }

  function parseNumber(raw) {
    if (typeof raw === "number" && Number.isFinite(raw)) return raw;
    const text = cleanSpaces(raw);
    if (!text) return null;
    const compact = text.replace(/[^\d.,]/g, "");
    if (!compact) return null;
    let normalized = compact;
    if (compact.includes(",") && !compact.includes(".")) {
      const parts = compact.split(",");
      if (parts.length === 2 && parts[1].length <= 2) {
        normalized = `${parts[0]}.${parts[1]}`;
      } else {
        normalized = compact.replace(/,/g, "");
      }
    } else if (compact.includes(",") && compact.includes(".")) {
      normalized = compact.replace(/,/g, "");
    }
    const num = Number(normalized);
    return Number.isFinite(num) ? num : null;
  }

  function normalizeCurrencyCode(symbolOrCode) {
    const raw = cleanSpaces(symbolOrCode).toUpperCase();
    if (!raw) return "";
    if (raw === "¥" || raw === "￥" || raw === "CNY" || raw.includes("CNY") || raw.includes("人民币")) return "CNY";
    if (raw === "₽" || raw === "RUB" || raw.startsWith("РУБ") || raw.includes("RUB") || raw.includes("卢布")) return "RUB";
    if (raw === "$" || raw === "USD" || raw.includes("USD")) return "USD";
    if (raw === "€" || raw === "EUR" || raw.includes("EUR")) return "EUR";
    if (raw === "₸" || raw === "KZT" || raw.includes("KZT")) return "KZT";
    if (raw === "BR" || raw === "BYN" || raw.includes("BYN")) return "BYN";
    return "";
  }

  function detectCurrencyFromText(text) {
    const clean = cleanSpaces(text);
    if (!clean) return "";
    if (/[¥￥]|\bCNY\b|人民币/i.test(clean)) return "CNY";
    if (/₽|руб\.?|\bRUB\b|卢布/i.test(clean)) return "RUB";
    if (/\$|\bUSD\b/i.test(clean)) return "USD";
    if (/€|\bEUR\b/i.test(clean)) return "EUR";
    if (/₸|\bKZT\b/i.test(clean)) return "KZT";
    if (/\bBYN\b/i.test(clean)) return "BYN";
    return "";
  }

  function currencySymbol(code) {
    switch (String(code || "").toUpperCase()) {
      case "CNY": return "¥";
      case "RUB": return "₽";
      case "USD": return "$";
      case "EUR": return "€";
      case "KZT": return "₸";
      case "BYN": return "Br";
      default: return code || "";
    }
  }

  function formatPrice(amount, currency = "RUB") {
    const num = Number(amount);
    if (!Number.isFinite(num) || num <= 0) return "";
    const formatted = Number.isInteger(num)
      ? String(num)
      : num.toFixed(2).replace(/\.?0+$/, "");
    const code = String(currency || "RUB").toUpperCase();
    if (code === "CNY") return `¥${formatted}`;
    if (code === "USD") return `$${formatted}`;
    if (code === "EUR") return `€${formatted}`;
    if (code === "RUB") return `${formatted} ₽`;
    return `${formatted} ${currencySymbol(code)}`.trim();
  }

  function stripPriceNoise(text) {
    return cleanSpaces(text)
      // 中文分期如 "2 和 0,08 ¥"、"3 和 0,08 ¥"
      .replace(/\d+\s*和\s*\d[\d\s]*(?:[.,]\d{1,2})?\s*(?:¥|￥|₽|\$|€|CNY|RUB)/gi, " ")
      // 俄文分期如 "4 × 320 ₽"
      .replace(/\d+\s*[×xх]\s*\d[\d\s]*(?:[.,]\d{1,2})?\s*(?:¥|￥|₽|\$|€|CNY|RUB)/gi, " ")
      // 积分/活动标签如 "可抵扣最高 1000₽"、"购买1 ₽"、"Товары за 1₽"
      .replace(/可抵扣最高\s*\d[\d\s.,]*\s*(?:¥|￥|₽|CNY|RUB)?/gi, " ")
      .replace(/购买\s*1\s*(?:¥|￥|₽)/gi, " ")
      .replace(/товары\s+за\s+1\s*₽/gi, " ")
      .replace(/от\s+\d[\d\s.,]*\s*(?:₽|¥|руб\.?)\s*(?:в\s*месяц|\/мес)/gi, " ");
  }

  function parsePricesFromText(text) {
    const clean = stripPriceNoise(text);
    const matches = [];
    const regex = /(?:(¥|￥|\$|€)\s*(\d{1,3}(?:[\s,]\d{3})+|\d+)(?:[.,](\d{1,2}))?)|(?:(\d{1,3}(?:\s\d{3})+|\d{1,3}(?:,\d{3})+|\d+)(?:[.,](\d{1,2}))?\s*(¥|￥|₽|руб\.?|CNY|RUB|USD|EUR|KZT|BYN|\$|€|₸))/gi;
    let match;
    while ((match = regex.exec(clean)) !== null) {
      const symbol = match[1] || match[6] || "";
      const rawInt = (match[2] || match[4] || "").replace(/[\s,]+/g, "");
      const rawDec = match[3] || match[5] || "";
      const val = Number(rawDec ? `${rawInt}.${rawDec}` : rawInt);
      const currency = normalizeCurrencyCode(symbol);
      if (Number.isFinite(val) && val > 0 && currency) {
        matches.push({ value: val, currency });
      }
    }
    if (!matches.length) {
      return { price: null, originalPrice: null, currency: "", matches: [] };
    }
    const primaryCurrency = matches[0].currency;
    const sameCurrency = matches.filter((m) => m.currency === primaryCurrency).map((m) => m.value);
    const price = sameCurrency[0] ?? null;
    const higher = sameCurrency.slice(1).filter((v) => price !== null && v > price);
    const originalPrice = higher.length ? Math.max(...higher) : null;
    return {
      price,
      originalPrice,
      currency: primaryCurrency,
      matches,
    };
  }

  function parseRubPricesFromText(text) {
    return parsePricesFromText(text).matches.map((m) => m.value);
  }

  function parseReviewsCount(text) {
    const clean = cleanSpaces(text).toLowerCase();
    if (!clean) return null;

    const wanMatch = clean.match(/(\d+(?:[.,]\d+)?)\s*万\s*(?:条)?\s*(?:评价|评论)/i);
    if (wanMatch) {
      const val = parseNumber(wanMatch[1]);
      return val !== null ? Math.round(val * 10000) : null;
    }

    const kMatch = clean.match(/(\d+(?:[.,]\d+)?)\s*[kк]\s*(?:条)?\s*(?:отзыв|оценк|review|评价|评论)/i);
    if (kMatch) {
      const val = parseNumber(kMatch[1]);
      return val !== null ? Math.round(val * 1000) : null;
    }

    const fullMatch = clean.match(/(\d{1,3}(?:[,\s]\d{3})+|\d+)\s*(?:条)?\s*(?:отзыв|оценк|review|评价|评论)/i);
    if (fullMatch) {
      const digits = fullMatch[1].replace(/[\s,]+/g, "");
      const val = Number(digits);
      return Number.isFinite(val) ? val : null;
    }
    return null;
  }

  function parseRating(text) {
    const clean = cleanSpaces(text);
    if (!clean) return null;

    // 1. 最高优先级：紧邻评论数的评分（如 "4.8 2,646 评价"、"4.8 • 2 646 评论"、"4,8 ★ 1 245 отзывов"）
    // 要求评分后不能紧接数字，且评分与评论数之间至少有空白或星标/圆点，防止把 "3,219 评价" 误拆成 "3.2" + "19 评价"
    const nearReview = clean.match(
      /(?:^|[^\d.,])([1-5][.,]\d)(?![\d.,])(?:\s+[★⭐•·]?\s*|\s*[★⭐•·]\s*)(?:\d{1,3}(?:[,\s]\d{3})+|\d+(?:[.,]\d+)?\s*[kк万]?)\s*(?:条)?\s*(?:отзыв|оценк|review|评价|评论)/i
    );
    if (nearReview) {
      const val = Number(nearReview[1].replace(",", "."));
      if (Number.isFinite(val) && val >= 1 && val <= 5) return val;
    }

    // 2. 次优先级：紧邻星标的评分
    const nearStar = clean.match(/(?:[★⭐]\s*([1-5][.,]\d)|(?:^|[^\d.,])([1-5][.,]\d)\s*[★⭐])/);
    if (nearStar) {
      const val = Number((nearStar[1] || nearStar[2]).replace(",", "."));
      if (Number.isFinite(val) && val >= 1 && val <= 5) return val;
    }

    // 3. 兜底匹配：跳过带物理单位或货币的数值（如 "4.2 V"、"25.5 厘米"、"3.2 厘米"）
    const re = /(?:^|[^\d.,])([1-5][.,]\d)(?![\d.,])/g;
    let m;
    while ((m = re.exec(clean)) !== null) {
      const prefix = clean.slice(Math.max(0, m.index - 2), m.index + 1);
      if (/[×xх*]/i.test(prefix)) continue;
      const tail = clean.slice(m.index + m[0].length);
      if (PRICE_UNIT_SKIP_RE.test(tail)) continue;
      const val = Number(m[1].replace(",", "."));
      if (Number.isFinite(val) && val >= 1 && val <= 5) return val;
    }
    return null;
  }

  function computeDiffDaysFromMonthDay(monthIndex, day, nowDate = new Date()) {
    if (monthIndex === null || monthIndex === undefined || monthIndex < 0 || monthIndex > 11) return null;
    if (!Number.isInteger(day) || day < 1 || day > 31) return null;
    const base = new Date(nowDate.getFullYear(), nowDate.getMonth(), nowDate.getDate());
    let target = new Date(nowDate.getFullYear(), monthIndex, day);
    let diffDays = Math.round((target.getTime() - base.getTime()) / (24 * 60 * 60 * 1000));
    if (diffDays < -30) {
      target = new Date(nowDate.getFullYear() + 1, monthIndex, day);
      diffDays = Math.round((target.getTime() - base.getTime()) / (24 * 60 * 60 * 1000));
    }
    if (diffDays >= 0 && diffDays <= 120) {
      return diffDays;
    }
    return null;
  }

  function parseDeliveryDays(text, nowDate = new Date()) {
    // 排除免息分期文案如 "0%至140天"
    const lower = cleanSpaces(text)
      .replace(/\d+%\s*至\s*\d+\s*天/gi, " ")
      .toLowerCase();
    if (!lower) return null;

    if (
      lower.includes("сегодня") ||
      lower.includes("за час") ||
      lower.includes("за 1 час") ||
      lower.includes("今天") ||
      lower.includes("今日")
    ) {
      return 0;
    }
    if (lower.includes("послезавтра") || lower.includes("后天")) return 2;
    if (lower.includes("завтра") || lower.includes("明天") || lower.includes("明日")) return 1;

    const rangeMatch = lower.match(/(\d{1,2})\s*[-–—~至]\s*(\d{1,2})\s*(?:дн|дня|дней|день|天)/i);
    if (rangeMatch) {
      return Math.round((Number(rangeMatch[1]) + Number(rangeMatch[2])) / 2);
    }

    const explicitRu = lower.match(/(?:через|за|до|от)\s*(\d{1,2})\s*(?:дн|дня|дней|день)/i);
    if (explicitRu) {
      return Number(explicitRu[1]);
    }
    const explicitCn = lower.match(/(?:约|预计|最快|需)\s*(\d{1,2})\s*天/);
    if (explicitCn) {
      return Number(explicitCn[1]);
    }

    // 中文汉字月份日期：最早十二月12日 / 十二月25日
    const cnMonthMatch = lower.match(/(十二|十一|十|一|二|三|四|五|六|七|八|九)\s*月\s*(\d{1,2})\s*日/);
    if (cnMonthMatch) {
      const monthIndex = CN_MONTH_MAP[cnMonthMatch[1]];
      const diff = computeDiffDaysFromMonthDay(monthIndex, Number(cnMonthMatch[2]), nowDate);
      if (diff !== null) return diff;
    }

    // 中文数字月份日期：12月12日开始发货 / 从12月12日开始
    const numMonthMatch = lower.match(/(?:^|[^\d])(\d{1,2})\s*月\s*(\d{1,2})\s*日/);
    if (numMonthMatch) {
      const monthNum = Number(numMonthMatch[1]);
      if (monthNum >= 1 && monthNum <= 12) {
        const diff = computeDiffDaysFromMonthDay(monthNum - 1, Number(numMonthMatch[2]), nowDate);
        if (diff !== null) return diff;
      }
    }

    // 俄文月份日期：18 декабря / 10 января
    const dateMatch = lower.match(/(\d{1,2})\s+([а-яё]{3,9})/i);
    if (dateMatch) {
      const day = Number(dateMatch[1]);
      const monthToken = dateMatch[2];
      let monthIndex = null;
      for (const [prefix, idx] of Object.entries(MONTH_MAP)) {
        if (monthToken.startsWith(prefix)) {
          monthIndex = idx;
          break;
        }
      }
      if (monthIndex !== null) {
        const diff = computeDiffDaysFromMonthDay(monthIndex, day, nowDate);
        if (diff !== null) return diff;
      }
    }
    return null;
  }

  function classifyOrigin(rawText, options = {}) {
    const lower = cleanSpaces(rawText).toLowerCase();
    const deliveryDays = options.deliveryDays ?? parseDeliveryDays(rawText, options.nowDate);
    const explicitGlobal = Boolean(options.isGlobal || options.isCrossborder);
    const pageIsGlobal = Boolean(options.pageIsGlobal);

    if (explicitGlobal) {
      return {
        origin: "china_global",
        originLabel: "中国馆/海外",
        originReason: "Ozon 跨境标记",
        deliveryDays,
      };
    }

    for (const marker of OVERSEAS_MARKERS) {
      if (lower.includes(marker)) {
        const isChina =
          marker.includes("кита") ||
          marker === "china" ||
          marker.includes("中国") ||
          marker.includes("省") ||
          marker === "义乌" ||
          marker === "深圳";
        return {
          origin: "china_global",
          originLabel: "中国馆/海外",
          originReason: isChina ? "中国发货" : "海外发货",
          deliveryDays,
        };
      }
    }

    const hasLocalMarker = LOCAL_MARKERS.some((marker) => lower.includes(marker));
    if (hasLocalMarker && (deliveryDays === null || deliveryDays <= 6)) {
      return {
        origin: "local_ru",
        originLabel: "俄区本土",
        originReason: "本土快速配送",
        deliveryDays,
      };
    }

    if (pageIsGlobal && (deliveryDays === null || deliveryDays >= 6)) {
      return {
        origin: "china_global",
        originLabel: "中国馆/海外",
        originReason: "当前中国馆/海外页",
        deliveryDays,
      };
    }

    if (deliveryDays !== null) {
      if (deliveryDays >= 10) {
        return {
          origin: "china_global",
          originLabel: "中国馆/海外",
          originReason: `预计 ${deliveryDays} 天(疑似跨境)`,
          deliveryDays,
        };
      }
      if (deliveryDays <= 6) {
        return {
          origin: "local_ru",
          originLabel: "俄区本土",
          originReason: `预计 ${deliveryDays} 天(本土)`,
          deliveryDays,
        };
      }
    }

    return {
      origin: "unknown",
      originLabel: "未明确",
      originReason: deliveryDays !== null ? `预计 ${deliveryDays} 天` : "未识别发货地",
      deliveryDays,
    };
  }

  function safeJsonParse(value) {
    if (value && typeof value === "object") return value;
    if (typeof value !== "string") return null;
    try {
      return JSON.parse(value);
    } catch {
      return null;
    }
  }

  function extractRichText(node) {
    if (node == null) return "";
    if (typeof node === "string" || typeof node === "number") return cleanSpaces(node);
    if (Array.isArray(node)) {
      return cleanSpaces(node.map(extractRichText).filter(Boolean).join(" "));
    }
    if (typeof node === "object") {
      if (Array.isArray(node.textRs)) return extractRichText(node.textRs);
      if (typeof node.content === "string") return cleanSpaces(node.content);
      if (typeof node.text === "string") return cleanSpaces(node.text);
      if (typeof node.title === "string") return cleanSpaces(node.title);
      if (typeof node.value === "string") return cleanSpaces(node.value);
      if (node.title && typeof node.title === "object") return extractRichText(node.title);
    }
    return "";
  }

  function collectStrings(node, bucket = [], depth = 0) {
    if (depth > 8 || node == null) return bucket;
    if (typeof node === "string") {
      const cleaned = cleanSpaces(node);
      if (cleaned) bucket.push(cleaned);
      return bucket;
    }
    if (Array.isArray(node)) {
      for (const item of node) collectStrings(item, bucket, depth + 1);
      return bucket;
    }
    if (typeof node === "object") {
      for (const [k, v] of Object.entries(node)) {
        if (k === "image" || k === "link" || k === "url" || k === "src" || k === "trackingInfo") continue;
        collectStrings(v, bucket, depth + 1);
      }
    }
    return bucket;
  }

  function extractImagesFromObject(node, bucket = [], depth = 0) {
    if (depth > 7 || node == null) return bucket;
    if (typeof node === "string") {
      const upgraded = upgradeImageUrl(node);
      if (upgraded && isValidProductImage(upgraded) && !bucket.includes(upgraded)) {
        bucket.push(upgraded);
      }
      return bucket;
    }
    if (Array.isArray(node)) {
      for (const item of node) extractImagesFromObject(item, bucket, depth + 1);
      return bucket;
    }
    if (typeof node === "object") {
      for (const [key, val] of Object.entries(node)) {
        if (["image", "images", "src", "link", "url", "coverImage", "tileImage", "items"].includes(key)) {
          extractImagesFromObject(val, bucket, depth + 1);
        }
      }
    }
    return bucket;
  }

  function parseTileItem(rawItem, options = {}) {
    if (!rawItem || typeof rawItem !== "object") return null;
    const rawLink =
      rawItem?.action?.link ||
      rawItem?.link ||
      rawItem?.cellTrackingInfo?.product?.link ||
      "";
    const sku = String(
      rawItem?.sku ||
      rawItem?.skuId ||
      rawItem?.id ||
      rawItem?.cellTrackingInfo?.product?.id ||
      extractSkuFromUrl(rawLink) ||
      ""
    ).replace(/\D/g, "");
    if (!sku) return null;

    const url = rawLink
      ? canonicalProductUrl(rawLink, options.origin || "https://www.ozon.ru")
      : `${options.origin || "https://www.ozon.ru"}/product/${sku}/`;

    let title = "";
    let price = null;
    let originalPrice = null;
    let currency = "";
    let rating = null;
    let reviewsCount = null;
    let deliveryText = "";
    let isAd = Boolean(
      rawItem?.isAd ||
      rawItem?.isSponsored ||
      /[?&](?:advert|adv_|from_ad)=/i.test(String(rawLink))
    );
    let isGlobal = Boolean(
      rawItem?.isGlobal ||
      rawItem?.isCrossborder ||
      String(rawItem?.deliverySchema || "").toLowerCase().includes("global") ||
      String(rawItem?.cellTrackingInfo?.product?.deliverySchema || "").toLowerCase().includes("global")
    );

    const mainState = Array.isArray(rawItem.mainState) ? rawItem.mainState : [];
    for (const atom of mainState) {
      if (!atom || typeof atom !== "object") continue;
      if (atom.type === "priceV2" && atom.priceV2 && Array.isArray(atom.priceV2.price)) {
        const priceTexts = atom.priceV2.price.map((p) => cleanSpaces(p?.text || "")).filter(Boolean);
        const parsedPrices = parsePricesFromText(priceTexts.join(" "));
        if (parsedPrices.price !== null) {
          price = parsedPrices.price;
          originalPrice = parsedPrices.originalPrice;
          currency = parsedPrices.currency || currency;
        } else {
          const prices = priceTexts.map(parseNumber).filter((n) => n !== null && n > 0);
          if (prices.length >= 1) price = prices[0];
          if (prices.length >= 2) originalPrice = Math.max(...prices);
        }
      }
      if ((atom.type === "textAtom" && atom.textAtom?.text) || (atom.type === "textDS" && atom.textDS?.text)) {
        const text = cleanSpaces(atom.textAtom?.text || atom.textDS?.text || "");
        if (atom.id === "name" || (!title && text.length >= 4 && !/^\d[\d\s,.]*[₽¥$€]/.test(text) && !/仅剩/.test(text))) {
          title = text;
        }
      }
      if (atom.type === "labelList" && atom.labelList && Array.isArray(atom.labelList.items)) {
        for (const label of atom.labelList.items) {
          const text = extractRichText(label?.title || label?.text || "");
          if (!text) continue;
          const maybeReviews = parseReviewsCount(text);
          if (maybeReviews !== null) {
            reviewsCount = maybeReviews;
          } else if (rating === null) {
            const maybeRating = parseRating(text);
            if (maybeRating !== null) rating = maybeRating;
          }
        }
      }
      if (atom.type === "labelListV2" && atom.labelListV2 && Array.isArray(atom.labelListV2.items)) {
        for (const label of atom.labelListV2.items) {
          if (label?.type !== "text") continue;
          const text = extractRichText(label?.text || label?.title || "");
          if (!text) continue;
          const maybeReviews = parseReviewsCount(text);
          if (maybeReviews !== null) {
            reviewsCount = maybeReviews;
          } else if (rating === null) {
            const maybeRating = parseRating(text);
            if (maybeRating !== null) rating = maybeRating;
          }
        }
      }
    }

    const trackingProduct = rawItem?.cellTrackingInfo?.product || rawItem?.trackingInfo?.product;
    if (trackingProduct && typeof trackingProduct === "object") {
      if (!title && trackingProduct.title) title = cleanSpaces(trackingProduct.title);
      if (price === null && trackingProduct.finalPrice) {
        price = parseNumber(trackingProduct.finalPrice);
        if (!currency) currency = "RUB";
      }
      if (originalPrice === null && trackingProduct.price && currency === "RUB") {
        originalPrice = parseNumber(trackingProduct.price);
      }
      if (rating === null && trackingProduct.rating) rating = parseNumber(trackingProduct.rating);
      if (reviewsCount === null && trackingProduct.reviewsCount !== undefined) {
        reviewsCount = parseNumber(trackingProduct.reviewsCount);
      }
    }

    const allTexts = collectStrings({
      rightState: rawItem.rightState,
      bottomButtons: rawItem.bottomButtons,
      multiButton: rawItem.multiButton,
      topRightButtons: rawItem.topRightButtons,
      labels: rawItem.labels,
      delivery: rawItem.delivery,
      badges: rawItem.badges,
      mainState: rawItem.mainState,
    });
    const combinedText = allTexts.join(" | ");

    if (!isAd && /\bреклама\b|\bпродвижение\b/i.test(combinedText)) {
      isAd = true;
    }

    const deliveryCandidates = allTexts.filter((t) =>
      /(доставк|рубеж|кита|завтра|сегодня|послезавтра|пошлин|тамож|янв|фев|мар|апр|ма[йя]|июн|июл|авг|сен|окт|ноя|дек|\d+\s*дн|今天|明天|后天|月\d{1,2}日|发货|跨境|中国)/i.test(t)
    );
    deliveryText = deliveryCandidates.slice(0, 3).join(" · ");

    if (price === null) {
      const parsedPrices = parsePricesFromText(combinedText);
      if (parsedPrices.price !== null) {
        price = parsedPrices.price;
        originalPrice = parsedPrices.originalPrice;
        currency = parsedPrices.currency || currency;
      }
    }
    if (!currency) {
      currency = detectCurrencyFromText(combinedText) || "RUB";
    }
    if (rating === null) rating = parseRating(combinedText);
    if (reviewsCount === null) reviewsCount = parseReviewsCount(combinedText);

    const images = extractImagesFromObject(rawItem.tileImage || rawItem.images || rawItem.image || []);
    const originInfo = classifyOrigin(combinedText, {
      isGlobal,
      pageIsGlobal: options.pageIsGlobal,
      nowDate: options.nowDate,
    });

    const cleanOrig = originalPrice && price && originalPrice > price ? originalPrice : null;

    return {
      sku,
      url,
      rawLink: String(rawLink || url),
      title: title || `Ozon 商品 ${sku}`,
      price,
      originalPrice: cleanOrig,
      priceRub: currency === "RUB" ? price : null,
      originalPriceRub: currency === "RUB" ? cleanOrig : null,
      currency,
      rating,
      reviewsCount,
      origin: originInfo.origin,
      originLabel: originInfo.originLabel,
      originReason: originInfo.originReason,
      deliveryDays: originInfo.deliveryDays,
      deliveryText,
      isAd,
      images,
      mainImage: images[0] || "",
      source: "api",
    };
  }

  function parseCatalogWidgetStates(widgetStates, options = {}) {
    const itemsBySku = new Map();
    if (!widgetStates || typeof widgetStates !== "object") return itemsBySku;

    for (const [key, rawValue] of Object.entries(widgetStates)) {
      const lowerKey = key.toLowerCase();
      if (
        !lowerKey.includes("searchresults") &&
        !lowerKey.includes("tilegrid") &&
        !lowerKey.includes("skugrid") &&
        !lowerKey.includes("skuline") &&
        !lowerKey.includes("catalog") &&
        !lowerKey.includes("shelf") &&
        !lowerKey.includes("productgrid")
      ) {
        continue;
      }
      const state = safeJsonParse(rawValue);
      if (!state || typeof state !== "object") continue;
      const list = Array.isArray(state.items)
        ? state.items
        : Array.isArray(state.products)
          ? state.products
          : [];
      for (const rawItem of list) {
        const parsed = parseTileItem(rawItem, options);
        if (parsed && parsed.sku) {
          const prev = itemsBySku.get(parsed.sku);
          itemsBySku.set(parsed.sku, prev ? mergeProductData(prev, parsed) : parsed);
        }
      }
    }
    return itemsBySku;
  }

  function parseWeightToKg(name, rawVal) {
    const lowerName = String(name || "").toLowerCase();
    const text = cleanSpaces(rawVal).toLowerCase();
    const num = parseNumber(text);
    if (num === null || num <= 0) return "";
    if (
      lowerName.includes("кг") ||
      lowerName.includes("千克") ||
      lowerName.includes("公斤") ||
      /\bкг\b|\bkg\b|千克|公斤/i.test(text)
    ) {
      return String(Number(num.toFixed(4)));
    }
    if (
      lowerName.includes(", г") ||
      lowerName.includes(" в г") ||
      lowerName.includes("克") ||
      /\bг\b|\bg\b|克/i.test(text) ||
      num > 30
    ) {
      return String(Number((num / 1000).toFixed(4)));
    }
    return String(Number(num.toFixed(4)));
  }

  function parseDimensionToCm(name, rawVal) {
    const lowerName = String(name || "").toLowerCase();
    const text = cleanSpaces(rawVal).toLowerCase();
    const num = parseNumber(text);
    if (num === null || num <= 0) return "";
    if (lowerName.includes("мм") || lowerName.includes("毫米") || /\bмм\b|\bmm\b|毫米/i.test(text)) {
      return String(Number((num / 10).toFixed(2)));
    }
    if (lowerName.includes(", м") || lowerName.includes("，米") || (lowerName.includes("米") && !lowerName.includes("厘米") && !lowerName.includes("毫米")) || /\bм\b(?!м)/i.test(text)) {
      return String(Number((num * 100).toFixed(2)));
    }
    return String(Number(num.toFixed(2)));
  }

  function parseDimensionTriplet(rawVal, name = "") {
    const text = cleanSpaces(rawVal).toLowerCase();
    const match = text.match(/(\d+(?:[.,]\d+)?)\s*[xх×*]\s*(\d+(?:[.,]\d+)?)\s*[xх×*]\s*(\d+(?:[.,]\d+)?)/i);
    if (!match) return null;
    const lowerName = String(name).toLowerCase();
    const isMm = lowerName.includes("мм") || lowerName.includes("毫米") || /\bмм\b|\bmm\b|毫米/i.test(text);
    const scale = isMm ? 0.1 : 1;
    const vals = [match[1], match[2], match[3]].map((v) => parseNumber(v));
    if (vals.some((v) => v === null || v <= 0)) return null;
    return {
      length_cm: String(Number((vals[0] * scale).toFixed(2))),
      width_cm: String(Number((vals[1] * scale).toFixed(2))),
      height_cm: String(Number((vals[2] * scale).toFixed(2))),
    };
  }

  function parseDetailWidgetStates(widgetStates, options = {}) {
    if (!widgetStates || typeof widgetStates !== "object") return null;
    const detail = {
      sku: String(options.sku || ""),
      url: options.url ? canonicalProductUrl(options.url, options.origin || "https://www.ozon.ru") : "",
      title: "",
      price: null,
      originalPrice: null,
      priceRub: null,
      originalPriceRub: null,
      currency: "",
      rating: null,
      reviewsCount: null,
      brand: "",
      model: "",
      material: "",
      weight_kg: "",
      dimensions: {},
      images: [],
      attributes: {},
      sellerName: "",
      otherSellersCount: null,
      deliveryText: "",
      origin: "unknown",
      originLabel: "未明确",
      originReason: "",
      deliveryDays: null,
      source: "detail_api",
    };

    const originTextParts = [];
    let isGlobal = false;

    for (const [key, rawValue] of Object.entries(widgetStates)) {
      const lowerKey = key.toLowerCase();
      const state = safeJsonParse(rawValue);
      if (!state || typeof state !== "object") continue;

      if (lowerKey.includes("webproductheading") || lowerKey.includes("productheading")) {
        const heading = cleanSpaces(state.title || state.text || "");
        if (heading) detail.title = heading;
      }

      if (lowerKey.includes("webgallery") || lowerKey.includes("gallery")) {
        const imgs = extractImagesFromObject(state.images || state.covers || state.items || state);
        for (const img of imgs) {
          if (!detail.images.includes(img)) detail.images.push(img);
        }
      }

      if (lowerKey.includes("webprice") && !lowerKey.includes("perstars") && !lowerKey.includes("decreased")) {
        const cardRaw = state.cardPrice || "";
        const regRaw = state.price || "";
        const origRaw = state.originalPrice || "";
        const detected =
          detectCurrencyFromText(cardRaw) ||
          detectCurrencyFromText(regRaw) ||
          detectCurrencyFromText(origRaw) ||
          detectCurrencyFromText(state.disclaimerPriceHeader || "");
        if (detected) detail.currency = detected;
        const cardPrice = parseNumber(cardRaw);
        const regularPrice = parseNumber(regRaw);
        const origPrice = parseNumber(origRaw);
        const chosen = cardPrice || regularPrice;
        if (chosen && detail.price === null) detail.price = chosen;
        const maxOrig = Math.max(regularPrice || 0, origPrice || 0);
        if (maxOrig > (detail.price || 0)) detail.originalPrice = maxOrig;
      }

      if (lowerKey.includes("webcharacteristics") || lowerKey.includes("characteristics")) {
        const blocks = Array.isArray(state.characteristics)
          ? state.characteristics
          : Array.isArray(state.groups)
            ? state.groups
            : [state];

        const processRow = (row) => {
          if (!row || typeof row !== "object") return;
          const name = extractRichText(row.name || row.title || row.key || "");
          let val = "";
          if (Array.isArray(row.values)) {
            val = row.values
              .map((v) => extractRichText(v))
              .filter(Boolean)
              .join(", ");
          } else {
            val = extractRichText(row.value || row.text || "");
          }
          if (!name || !val) return;
          detail.attributes[name] = val;

          const lowerName = name.toLowerCase();
          if (!detail.brand && (lowerName === "бренд" || lowerName === "brand" || lowerName === "品牌")) {
            detail.brand = val;
          }
          if (!detail.model && (lowerName === "модель" || lowerName.includes("артикул") || lowerName === "model" || lowerName === "型号")) {
            detail.model = val;
          }
          if (!detail.material && (lowerName.includes("материал") || lowerName.includes("材质") || lowerName.includes("材料"))) {
            detail.material = val;
          }
          if (!detail.weight_kg && (lowerName.includes("вес") || lowerName.includes("weight") || lowerName.includes("重量") || lowerName.includes("毛重") || lowerName.includes("净重"))) {
            detail.weight_kg = parseWeightToKg(name, val);
          }
          if (lowerName.includes("длина") || lowerName.includes("长度")) {
            const cm = parseDimensionToCm(name, val);
            if (cm) detail.dimensions.length_cm = cm;
          } else if (lowerName.includes("ширина") || lowerName.includes("宽度")) {
            const cm = parseDimensionToCm(name, val);
            if (cm) detail.dimensions.width_cm = cm;
          } else if (lowerName.includes("высота") || lowerName.includes("толщина") || lowerName.includes("高度") || lowerName.includes("厚度")) {
            const cm = parseDimensionToCm(name, val);
            if (cm && !detail.dimensions.height_cm) detail.dimensions.height_cm = cm;
          } else if (lowerName.includes("размер") || lowerName.includes("габарит") || lowerName.includes("尺寸")) {
            const triplet = parseDimensionTriplet(val, name);
            if (triplet && !detail.dimensions.length_cm) {
              detail.dimensions = { ...triplet, ...detail.dimensions };
            }
          }
        };

        for (const block of blocks) {
          if (block && (block.values || block.value) && (block.name || block.title)) {
            processRow(block);
            continue;
          }
          const rows = Array.isArray(block?.short)
            ? block.short
            : Array.isArray(block?.characteristics)
              ? block.characteristics
              : Array.isArray(block?.items)
                ? block.items
                : [];
          for (const row of rows) processRow(row);
        }
      }

      if (lowerKey.includes("webcurrentseller") || lowerKey.includes("seller")) {
        const name = cleanSpaces(
          state.name ||
          state.seller?.name ||
          (typeof state.title === "string" ? state.title : "")
        );
        if (name && !detail.sellerName) detail.sellerName = name;
        originTextParts.push(...collectStrings(state));
      }

      if (lowerKey.includes("webotheroffers") || lowerKey.includes("bestseller") || lowerKey.includes("othersellers")) {
        const text = collectStrings(state).join(" ");
        const sellerCountMatch = text.match(/(\d+)\s*(?:продав|предложен|маг|个其他卖家|个卖家|家商店)/i);
        if (sellerCountMatch) {
          detail.otherSellersCount = Number(sellerCountMatch[1]);
        } else if (Array.isArray(state.sellers)) {
          detail.otherSellersCount = state.sellers.length;
        }
      }

      if (lowerKey.includes("review") || lowerKey.includes("score")) {
        const score = parseNumber(state.totalScore || state.score || state.rating);
        if (score && score >= 1 && score <= 5 && detail.rating === null) detail.rating = score;
        const count = parseNumber(state.reviewsCount || state.totalCount || state.count);
        if (count !== null && detail.reviewsCount === null) detail.reviewsCount = Math.round(count);
      }

      if (
        lowerKey.includes("delivery") ||
        lowerKey.includes("webaddtocart") ||
        lowerKey.includes("websticky") ||
        lowerKey.includes("marketing") ||
        lowerKey.includes("customs")
      ) {
        if (state.isGlobal || state.isCrossborder) isGlobal = true;
        originTextParts.push(...collectStrings(state));
      }
    }

    if (!detail.currency) detail.currency = "RUB";
    detail.priceRub = detail.currency === "RUB" ? detail.price : null;
    detail.originalPriceRub = detail.currency === "RUB" ? detail.originalPrice : null;

    const joinedOrigin = originTextParts.join(" | ");
    const originInfo = classifyOrigin(joinedOrigin, {
      isGlobal,
      pageIsGlobal: options.pageIsGlobal,
      nowDate: options.nowDate,
    });
    detail.origin = originInfo.origin;
    detail.originLabel = originInfo.originLabel;
    detail.originReason = originInfo.originReason;
    detail.deliveryDays = originInfo.deliveryDays;
    detail.deliveryText = originTextParts
      .filter((t) => /(доставк|рубеж|кита|завтра|сегодня|послезавтра|пошлин|тамож|янв|фев|мар|апр|ма[йя]|июн|июл|авг|сен|окт|ноя|дек|\d+\s*дн|今天|明天|后天|月\d{1,2}日|发货|跨境|中国)/i.test(t))
      .slice(0, 3)
      .join(" · ");

    if (!detail.title && detail.images.length === 0 && detail.price === null) {
      return null;
    }
    return detail;
  }

  function mergeProductData(base, incoming) {
    if (!base) return { ...incoming };
    if (!incoming) return { ...base };
    const incomingImgs = Array.isArray(incoming.images) ? incoming.images : [];
    const baseImgs = Array.isArray(base.images) ? base.images : [];
    const rawImages = incoming.source === "detail_api" && incomingImgs.length > 0
      ? incomingImgs
      : [...incomingImgs, ...baseImgs];
    const mergedImages = [];
    for (const img of rawImages) {
      const upgraded = upgradeImageUrl(img);
      if (upgraded && !mergedImages.includes(upgraded)) mergedImages.push(upgraded);
    }
    const useIncomingOrigin =
      incoming.origin &&
      incoming.origin !== "unknown" &&
      (base.origin === "unknown" || incoming.source === "detail_api" || incoming.source === "api");

    const hasIncomingPrice = incoming.price !== null && incoming.price !== undefined;
    const price = hasIncomingPrice ? incoming.price : (base.price ?? base.priceRub ?? null);
    const originalPrice = hasIncomingPrice
      ? (incoming.originalPrice ?? base.originalPrice ?? null)
      : (base.originalPrice ?? base.originalPriceRub ?? null);
    const currency = hasIncomingPrice
      ? (incoming.currency || base.currency || "RUB")
      : (base.currency || incoming.currency || "RUB");

    return {
      ...base,
      ...incoming,
      sku: incoming.sku || base.sku || "",
      url: incoming.url || base.url || "",
      title:
        incoming.title && !incoming.title.startsWith("Ozon 商品 ")
          ? incoming.title
          : base.title || incoming.title || "",
      price,
      originalPrice,
      priceRub: currency === "RUB" ? price : null,
      originalPriceRub: currency === "RUB" ? originalPrice : null,
      currency,
      rating: incoming.rating ?? base.rating ?? null,
      reviewsCount: incoming.reviewsCount ?? base.reviewsCount ?? null,
      origin: useIncomingOrigin ? incoming.origin : (base.origin || incoming.origin || "unknown"),
      originLabel: useIncomingOrigin ? incoming.originLabel : (base.originLabel || incoming.originLabel || "未明确"),
      originReason: useIncomingOrigin ? incoming.originReason : (base.originReason || incoming.originReason || ""),
      deliveryDays: incoming.deliveryDays ?? base.deliveryDays ?? null,
      deliveryText: incoming.deliveryText || base.deliveryText || "",
      isAd: Boolean(base.isAd || incoming.isAd),
      images: mergedImages,
      mainImage: mergedImages[0] || incoming.mainImage || base.mainImage || "",
      brand: incoming.brand || base.brand || "",
      model: incoming.model || base.model || "",
      material: incoming.material || base.material || "",
      weight_kg: incoming.weight_kg || base.weight_kg || "",
      dimensions: { ...(base.dimensions || {}), ...(incoming.dimensions || {}) },
      attributes: { ...(base.attributes || {}), ...(incoming.attributes || {}) },
      sellerName: incoming.sellerName || base.sellerName || "",
      otherSellersCount: incoming.otherSellersCount ?? base.otherSellersCount ?? null,
    };
  }

  function getCardTextExcludingBadge(cardElement) {
    if (!cardElement) return "";
    // 跳过扩展自己注入的角标节点，避免重扫时被角标文字污染
    if (typeof NodeFilter !== "undefined" && typeof document !== "undefined" && document.createTreeWalker) {
      const parts = [];
      const walker = document.createTreeWalker(cardElement, NodeFilter.SHOW_TEXT, {
        acceptNode(node) {
          const parent = node.parentElement;
          if (!parent) return NodeFilter.FILTER_REJECT;
          if (parent.closest("[data-champion-ozon-badge], script, style")) {
            return NodeFilter.FILTER_REJECT;
          }
          return NodeFilter.FILTER_ACCEPT;
        },
      });
      let current;
      while ((current = walker.nextNode())) {
        const val = cleanSpaces(current.nodeValue || "");
        if (val) parts.push(val);
      }
      return cleanSpaces(parts.join(" "));
    }
    return cleanSpaces(cardElement.innerText || cardElement.textContent || "");
  }

  function parseCardFromDom(cardElement, options = {}) {
    if (!cardElement) return null;
    const links = Array.from(cardElement.querySelectorAll('a[href*="/product/"]'));
    if (!links.length) return null;

    const primaryHref = links[0].getAttribute("href") || "";
    const sku = extractSkuFromUrl(primaryHref);
    if (!sku) return null;

    const url = canonicalProductUrl(primaryHref, options.origin || "https://www.ozon.ru");
    const fullText = getCardTextExcludingBadge(cardElement);

    let title = "";
    for (const anchor of links) {
      if (anchor.closest("[data-champion-ozon-badge]")) continue;
      const text = cleanSpaces(anchor.textContent || "");
      if (
        text.length >= 2 &&
        !/^\d[\d\s,.]*[₽¥$€]/.test(text) &&
        !/^(?:в корзину|添加到购物车|可抵扣最高)/i.test(text)
      ) {
        if (text.length > title.length) title = text;
      }
    }
    const imgs = Array.from(cardElement.querySelectorAll("img"));
    const images = [];
    for (const img of imgs) {
      if (img.closest("[data-champion-ozon-badge]")) continue;
      const src = img.getAttribute("src") || img.getAttribute("data-src") || "";
      const upgraded = upgradeImageUrl(src);
      if (upgraded && isValidProductImage(upgraded) && !images.includes(upgraded)) {
        images.push(upgraded);
      }
      if (!title) {
        const alt = cleanSpaces(img.getAttribute("alt") || "");
        if (alt.length >= 2) title = alt;
      }
    }

    const parsedPrices = parsePricesFromText(fullText);
    const price = parsedPrices.price;
    const originalPrice = parsedPrices.originalPrice;
    const currency = parsedPrices.currency || options.pageCurrency || "RUB";
    const rating = parseRating(fullText);
    const reviewsCount = parseReviewsCount(fullText);
    const originInfo = classifyOrigin(fullText, {
      pageIsGlobal: options.pageIsGlobal,
      nowDate: options.nowDate,
    });
    const isAd =
      /[?&](?:advert|adv_|from_ad)=/i.test(primaryHref) ||
      /\bреклама\b|\bпродвижение\b/i.test(fullText) ||
      /^广告(?:\s|$)/.test(fullText);

    return {
      sku,
      url,
      rawLink: primaryHref,
      title: title || `Ozon 商品 ${sku}`,
      price,
      originalPrice,
      priceRub: currency === "RUB" ? price : null,
      originalPriceRub: currency === "RUB" ? originalPrice : null,
      currency,
      rating,
      reviewsCount,
      origin: originInfo.origin,
      originLabel: originInfo.originLabel,
      originReason: originInfo.originReason,
      deliveryDays: originInfo.deliveryDays,
      deliveryText: originInfo.originReason,
      isAd,
      images,
      mainImage: images[0] || "",
      source: "dom",
    };
  }

  function extractSsrWidgetStates(doc) {
    const widgetStates = {};
    if (!doc || typeof doc.querySelectorAll !== "function") return widgetStates;
    const scripts = doc.querySelectorAll('script[id^="state-"]');
    for (const script of scripts) {
      const id = script.getAttribute("id") || "";
      const key = id.replace(/^state-/, "");
      if (key && script.textContent) {
        widgetStates[key] = script.textContent;
      }
    }
    const dataStateEls = doc.querySelectorAll("[data-state]");
    for (const el of dataStateEls) {
      const widgetName = el.getAttribute("data-widget") || el.id || "";
      const raw = el.getAttribute("data-state") || "";
      if (widgetName && raw) {
        widgetStates[widgetName] = raw;
      }
    }
    return widgetStates;
  }

  function isMostlyCyrillic(text) {
    const raw = String(text || "");
    const cyrillic = (raw.match(/[\u0400-\u04ff]/g) || []).length;
    const cjk = (raw.match(/[\u4e00-\u9fff]/g) || []).length;
    return cyrillic >= 3 && cjk < 2;
  }

  function build1688TitleQuery(title, maxCjkLength = 36, maxLatinLength = 64) {
    const original = cleanSpaces(title);
    if (!original) return "";

    let cleaned = original
      .replace(/[【\[][^【\[\]】]{1,18}[】\]]/g, " ")
      .replace(/[（(][^()（）]{0,16}(?:特价|促销|热卖|包邮|新款|爆款|正品|直邮|现货|акция|хит|скидка)[^()（）]{0,16}[）)]/gi, " ")
      .replace(/[,，、;；|/\\!！?？·•~〜—–]+/g, " ")
      .replace(/\s+/g, " ")
      .trim();

    if (!cleaned) cleaned = original;

    const cjkCount = (cleaned.match(/[\u4e00-\u9fff]/g) || []).length;
    if (cjkCount >= 2 && cleaned.length > maxCjkLength) {
      // 中文标题较长时移除常见尾部数量/电压/尺寸噪声，提升 1688 召回率
      const trimmedUnits = cleaned
        .replace(/(?:^|\s)\d+(?:[.,]\d+)?\s*(?:个|件|只|片|支|把|套|张|颗|卷|袋|盒|瓶|ml|l|毫升|升|g|kg|克|千克|公斤|cm|mm|厘米|毫米|米|v|w|mah)(?=\s|$)/gi, " ")
        .replace(/\s+/g, " ")
        .trim();
      if (trimmedUnits.length >= 4) {
        cleaned = trimmedUnits;
      }
    }

    const limit = cjkCount >= 2 ? maxCjkLength : maxLatinLength;
    if (cleaned.length <= limit) return cleaned;

    const sliced = cleaned.slice(0, limit);
    if (cjkCount < 2) {
      const lastSpace = sliced.lastIndexOf(" ");
      if (lastSpace >= Math.floor(limit * 0.55)) {
        return sliced.slice(0, lastSpace).trim();
      }
    } else if (/[A-Za-z0-9]$/.test(sliced) && /^[A-Za-z0-9]/.test(cleaned.slice(limit))) {
      const safe = sliced.replace(/[A-Za-z0-9]+$/, "").trim();
      if (safe.length >= 4) return safe;
    }
    return sliced.trim();
  }

  function buildFavoriteRecord(product, existing = null) {
    const sku = String(product?.sku || existing?.sku || extractSkuFromUrl(product?.url || existing?.url || "") || "").trim();
    const images = [];
    for (const rawImg of [
      product?.mainImage,
      ...(Array.isArray(product?.images) ? product.images : []),
      existing?.mainImage,
      ...(Array.isArray(existing?.images) ? existing.images : []),
    ]) {
      const upgraded = upgradeImageUrl(rawImg);
      if (upgraded && !images.includes(upgraded)) images.push(upgraded);
      if (images.length >= 8) break;
    }

    const effectivePrice = product?.price ?? product?.priceRub ?? existing?.price ?? null;
    const effectiveOrig = product?.originalPrice ?? product?.originalPriceRub ?? existing?.originalPrice ?? null;
    const matchedOffers = Array.isArray(existing?.matchedOffers) ? existing.matchedOffers : [];
    const now = Date.now();

    return {
      sku,
      url: canonicalProductUrl(product?.url || existing?.url || (sku ? `https://www.ozon.ru/product/${sku}/` : "")),
      title: cleanSpaces(product?.title || existing?.title || (sku ? `Ozon 商品 ${sku}` : "Ozon 商品")),
      price: effectivePrice,
      originalPrice: effectiveOrig && effectivePrice && effectiveOrig > effectivePrice ? effectiveOrig : null,
      currency: String(product?.currency || existing?.currency || "RUB").toUpperCase(),
      rating: product?.rating ?? existing?.rating ?? null,
      reviewsCount: product?.reviewsCount ?? existing?.reviewsCount ?? null,
      origin: product?.origin || existing?.origin || "unknown",
      originLabel: product?.originLabel || existing?.originLabel || "未明确",
      originReason: product?.originReason || existing?.originReason || "",
      deliveryDays: product?.deliveryDays ?? existing?.deliveryDays ?? null,
      mainImage: images[0] || "",
      images,
      sellerName: String(product?.sellerName || existing?.sellerName || ""),
      otherSellersCount: product?.otherSellersCount ?? existing?.otherSellersCount ?? null,
      weight_kg: String(product?.weight_kg || existing?.weight_kg || ""),
      dimensions:
        product?.dimensions && Object.keys(product.dimensions).length
          ? { ...product.dimensions }
          : existing?.dimensions && Object.keys(existing.dimensions).length
            ? { ...existing.dimensions }
            : {},
      note: String(existing?.note || ""),
      savedAt: Number(existing?.savedAt || now),
      updatedAt: now,
      matchedOffers,
    };
  }

  const api = {
    cleanSpaces,
    extractSkuFromUrl,
    canonicalProductUrl,
    upgradeImageUrl,
    isValidProductImage,
    parseNumber,
    normalizeCurrencyCode,
    detectCurrencyFromText,
    currencySymbol,
    formatPrice,
    parsePricesFromText,
    parseRubPricesFromText,
    parseReviewsCount,
    parseRating,
    parseDeliveryDays,
    classifyOrigin,
    parseTileItem,
    parseCatalogWidgetStates,
    parseDetailWidgetStates,
    parseCardFromDom,
    extractSsrWidgetStates,
    mergeProductData,
    isMostlyCyrillic,
    build1688TitleQuery,
    buildFavoriteRecord,
  };

  globalScope.ChampionOzonParser = api;
  if (typeof module !== "undefined" && module.exports) {
    module.exports = api;
  }
})(typeof globalThis !== "undefined" ? globalThis : window);
