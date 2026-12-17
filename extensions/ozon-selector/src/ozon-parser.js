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
    "зарубежн",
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
    "доставка из беларуси",
    "доставка из казахстана",
    "доставка из армении",
    "доставка из кореи",
    "доставка из японии",
    "доставка из оаэ",
    "from china",
    "shipped from china",
    "中国商品",
    "从中国",
    "中国发货",
    "来自中国",
    "海外发货",
    "海外直邮",
    "海外仓",
    "国外发货",
    "从国外",
    "境外",
    "国际配送",
    "跨境配送",
    "跨境",
    "关税",
    "清关",
    "海关",
    "护照信息",
    "中国香港",
    "吉林省",
    "黑龙江省",
    "辽宁省",
    "广东省",
    "浙江省",
    "福建省",
    "江苏省",
    "山东省",
    "河北省",
    "河南省",
    "湖北省",
    "湖南省",
    "四川省",
    "安徽省",
    "江西省",
    "云南省",
    "广西",
    "贵州省",
    "山西省",
    "陕西省",
    "海南省",
    "上海市",
    "北京市",
    "天津市",
    "重庆市",
    "义乌",
    "深圳",
    "广州市",
    "东莞市",
    "杭州市",
    "宁波市",
    "厦门市",
    "泉州市",
    "苏州市",
    "青岛市",
    "绥芬河",
    "满洲里",
    "珲春",
  ];

  const LOCAL_MARKERS = [
    "сегодня",
    "завтра",
    "послезавтра",
    "за час",
    "ozon express",
    "экспресс-доставка",
    "экспресс доставка",
    "ozon fresh",
    "со склада ozon",
    "склад ozon",
    "今天",
    "今日",
    "明天",
    "明日",
    "后天",
    "次日达",
    "极速达",
    "小时达",
    "ozon 仓库",
    "ozon仓库",
  ];

  const SKU_PATH_RE = /\/product\/(?:[^/?#]*-)?(\d{4,})(?:\/|$)/i;
  // JS 正则 \b 不支持西里尔字母，统一使用显式前后字母排除避免 г/кг/мм/м/реклама 等静默失效
  const PRICE_UNIT_SKIP_RE = /^\s*(?:(?:v|w|kw|a|ma|mah|hz|ghz|mhz|cm|mm|m|km|kg|g|mg|ml|l|gb|tb|mb)(?![a-z])|(?:см|мм|м|кг|г|мг|мл|л|вт|ч|шт)(?![а-яё])|伏|瓦|厘米|毫米|米|千克|公斤|克|毫升|升|英寸|寸|件|个|只|片|支|颗|节|袋|包|盒|瓶|卷|%|¥|￥|₽|\$|€)/i;
  const UNIT_PRICE_TAIL_RE = /^\s*(?:\/\s*(?:\d+(?:[.,]\d+)?\s*)?(?:(?:g|kg|mg|ml|l|m|cm|mm|pc|pcs|ea)(?![a-z])|(?:г|кг|мг|мл|л|м|см|мм|шт|уп|пак|пар|рул|лист|капс|табл|мес)(?![а-яё])|克|千克|公斤|毫克|毫升|升|米|厘米|毫米|个|件|只|片|支|颗|袋|包|盒|瓶|卷|双|对|张|粒|抽|月)|(?:за|per)\s+\d*(?:[.,]\d+)?\s*(?:(?:g|kg|ml|l|pc|pcs)(?![a-z])|(?:г|кг|мл|л|шт|уп|мес)(?![а-яё]))|每\s*\d*(?:[.,]\d+)?\s*(?:克|千克|公斤|毫升|升|个|件|袋|包|盒|瓶|月))/i;
  const UNIT_PRICE_HEAD_RE = /(?:每\s*\d*(?:[.,]\d+)?\s*(?:克|千克|公斤|毫升|升|个|件|袋|包|盒|瓶|月)\s*)$/;
  const AD_TEXT_RE = /(?:^|[^а-яёa-z0-9])(?:реклама|продвижение)(?=$|[^а-яёa-z0-9])/i;
  const KG_UNIT_RE = /(?:^|[^a-zа-яё])(?:kg(?![a-z])|кг(?![а-яё]))|千克|公斤/i;
  const G_UNIT_RE = /(?:^|[^a-zа-яё])(?:g(?![a-z])|г(?![а-яё]))|克/i;
  const MM_UNIT_RE = /(?:^|[^a-zа-яё])(?:mm(?![a-z])|мм(?![а-яё]))|毫米/i;
  const M_UNIT_RE = /(?:^|[^a-zа-яё])(?:m(?![a-z])|м(?![а-яё]))/i;
  const NO_REVIEWS_RE = /(?:нет\s+отзыв(?:ов|а)?|без\s+отзыв(?:ов)?|ещ[её]\s+нет\s+отзыв(?:ов)?|没有评论|暂无评论|没有评价|暂无评价|no\s+reviews|(?:^|[^\d])0\s*(?:条)?\s*(?:отзыв(?:ов)?|оцен(?:ок|ки)|reviews?|评价|评论))/i;
  const SELLER_LABEL_STOP_RE = /^(?:магазин|продавец|о\s+магазине|перейти(?:\s+в\s+магазин)?|подписаться|подписчик[а-яё]*|заказ[а-яё]*|чат|написать|商店|店铺|卖家|商家|关于商店|转到|去商店|进入店铺|关注|订阅|订阅者|订单|聊.*|联系.*|\d+(?:[.,]\d+)?\s*[kк万]?|\d+(?:[.,]\d+)?\s*(?:订阅者|подписчик[а-яё]*|заказ[а-яё]*|订单))$/i;
  const OTHER_SELLERS_CONTEXT_RE = /(?:来自其他卖家|其他卖家|更便宜还是更快|更便宜|других\s+продавц|есть\s+дешевле|дешевле\s+или\s+быстрее|другие\s+продавц|предложен|other\s+sellers?|cheaper\s+or\s+faster|from\s+other\s+sellers?)/i;
  const OTHER_SELLERS_CHEAPER_RE = /(?:更便宜|есть\s+дешевле|дешевле\s+или\s+быстрее|\bcheaper\b(?![A-Z]))/i;
  const OTHER_SELLERS_EXPLICIT_COUNT_RE = /(\d+)\s*(?:продав(?:ц|е|о)[а-яё]*|предложен[а-яё]*|маг(?:аз[а-яё]*)?|个其他卖家|个卖家|家商店|家店铺|位卖家|家跟卖|sellers?|offers?)/i;
  const TECHNICAL_JSON_KEYS = new Set([
    "image",
    "images",
    "link",
    "url",
    "src",
    "deeplink",
    "trackingInfo",
    "cellTrackingInfo",
    "analytics",
    "metrika",
    "testInfo",
    "icon",
    "icons",
    "theme",
    "color",
    "backgroundColor",
    "textColor",
    "style",
    "textStyle",
    "align",
    "behavior",
    "id",
    "key",
    "type",
    "token",
    "action",
  ]);
  const TECHNICAL_TOKEN_RE = /^(?:ic|img|icon|badge|bg|ctrl|ds|o3)_[a-z0-9_]+$/i;
  const RELATIVE_TODAY_RE = /(?:(?:^|[^а-яё])сегодня(?![а-яё])|за\s*(?:1\s*)?час(?![а-яё])|今天|今日)/i;
  const RELATIVE_DAY_AFTER_RE = /(?:(?:^|[^а-яё])послезавтра(?![а-яё])|后天)/i;
  const RELATIVE_TOMORROW_RE = /(?:(?:^|[^а-яё])завтра(?![а-яё])|明天|明日|次日达)/i;
  const DELIVERY_TEXT_FILTER_RE = /(доставк|рубеж|кита|завтра|сегодня|послезавтра|пошлин|тамож|янв|фев|мар|апр|ма[йя]|июн|июл|авг|сен|окт|ноя|дек|\d+\s*дн|今天|明天|后天|月\d{1,2}日|发货|送达|跨境|国外|海外|清关|海关|中国)/i;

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

  function extractDetailRouteFromApiUrl(rawUrl, meta = {}) {
    const candidates = [];
    const raw = String(rawUrl || "").trim();
    if (raw) {
      try {
        const parsed = new URL(raw, "https://www.ozon.ru");
        const inner = parsed.searchParams.get("url");
        if (inner) {
          candidates.push(inner);
        } else if (
          !parsed.pathname.includes("entrypoint-api.bx") &&
          !parsed.pathname.includes("composer-api.bx")
        ) {
          candidates.push(parsed.pathname + parsed.search);
        }
      } catch {
        const qMatch = raw.match(/[?&]url=([^&#]+)/i);
        if (qMatch) {
          try {
            candidates.push(decodeURIComponent(qMatch[1]));
          } catch {
            candidates.push(qMatch[1]);
          }
        } else {
          candidates.push(raw);
        }
      }
    }

    const pageInfoUrl = meta?.pageInfo?.url || meta?.pageInfo?.canonicalUrl || "";
    const seoUrl = meta?.seo?.link || meta?.seo?.canonical || "";
    if (pageInfoUrl) candidates.push(String(pageInfoUrl));
    if (seoUrl) candidates.push(String(seoUrl));

    for (const candidate of candidates) {
      let pathname = "";
      try {
        pathname = new URL(candidate, "https://www.ozon.ru").pathname;
      } catch {
        pathname = String(candidate || "").split("?")[0].split("#")[0];
      }
      if (/^\/product\//i.test(pathname)) {
        const sku = extractSkuFromUrl(pathname);
        if (sku) return { isDetail: true, sku, innerPath: pathname };
      } else if (pathname && raw) {
        return { isDetail: false, sku: "", innerPath: pathname };
      }
    }
    return { isDetail: false, sku: "", innerPath: "" };
  }

  function parseNumber(raw) {
    if (typeof raw === "number" && Number.isFinite(raw)) return raw;
    const text = cleanSpaces(raw);
    if (!text) return null;
    // 只取首个合法数字片段，避免把 "13,27 ¥ за 1 шт" 拼成 13271
    const tokenMatch = text.match(/\d{1,3}(?:[\s.,]\d{3})+(?:[.,]\d+)?|\d+(?:[.,]\d+)?/);
    if (!tokenMatch) return null;
    const compact = tokenMatch[0].replace(/\s+/g, "");
    if (!compact) return null;
    let normalized = compact;
    if (compact.includes(",") && compact.includes(".")) {
      const lastComma = compact.lastIndexOf(",");
      const lastDot = compact.lastIndexOf(".");
      if (lastComma > lastDot) {
        // 欧式千位点 + 逗号小数，如 "1.608,17"
        normalized = compact.replace(/\./g, "").replace(",", ".");
      } else {
        // 英式千位逗号 + 点小数，如 "1,608.17"
        normalized = compact.replace(/,/g, "");
      }
    } else if (compact.includes(",")) {
      const parts = compact.split(",");
      if (parts.length === 2) {
        if (parts[1].length <= 2 || parts[0] === "0") {
          normalized = `${parts[0]}.${parts[1]}`;
        } else if (parts[1].length === 3 && parts[0].length <= 3) {
          normalized = `${parts[0]}${parts[1]}`;
        } else {
          normalized = `${parts[0]}.${parts[1]}`;
        }
      } else if (parts.slice(1).every((p) => p.length === 3)) {
        normalized = parts.join("");
      } else {
        const dec = parts.pop();
        normalized = `${parts.join("")}.${dec}`;
      }
    } else if (compact.includes(".")) {
      const parts = compact.split(".");
      if (parts.length > 2 && parts.slice(1).every((p) => p.length === 3)) {
        normalized = parts.join("");
      }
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
      // 俄文/中文分期如 "4 × 320 ₽"、"2 × 12,50 ¥"
      .replace(/\d+\s*[×xх]\s*\d[\d\s]*(?:[.,]\d{1,2})?\s*(?:¥|￥|₽|\$|€|CNY|RUB)/gi, " ")
      // 积分/活动标签如 "可抵扣最高 1000₽"、"购买1 ₽"、"Товары за 1₽"
      .replace(/可抵扣最高\s*\d[\d\s.,]*\s*(?:¥|￥|₽|CNY|RUB)?/gi, " ")
      .replace(/购买\s*1\s*(?:¥|￥|₽)/gi, " ")
      .replace(/товары\s+за\s+1\s*₽/gi, " ")
      .replace(/(?:^|[^а-яё])от\s+\d[\d\s.,]*\s*(?:₽|¥|руб\.?)\s*(?:в\s*месяц|\/мес)/gi, " ")
      // 负号立减金额如 "−200 ₽"、"-15,00 ¥"
      .replace(/(?:^|\s)[−–-]\s*\d[\d\s]*(?:[.,]\d{1,2})?\s*(?:¥|￥|₽|руб\.?|\$|€|CNY|RUB|USD|EUR|KZT|BYN|₸)/gi, " ")
      // 满减/优惠券/返现/运费/关税等非售价金额
      .replace(/满\s*\d[\d\s.,]*\s*(?:¥|￥|₽|CNY|RUB)?\s*减\s*\d[\d\s.,]*\s*(?:¥|￥|₽|CNY|RUB)?/gi, " ")
      .replace(/(?:优惠券|立减|再减|返现|抵扣|关税|运费|配送费)\s*\d[\d\s]*(?:[.,]\d{1,2})?\s*(?:¥|￥|₽|CNY|RUB|\$|€)/gi, " ")
      .replace(/(?:скидк[аи]|выгод[аы]|кешбэк|кэшбэк|купон|промокод|пошлин[а-яё]*|балл[а-яё]*\s+за\s+отзыв)\s*(?:до\s+|от\s+|на\s+)?\d[\d\s]*(?:[.,]\d{1,2})?\s*(?:¥|￥|₽|руб\.?|\$|€|CNY|RUB)/gi, " ");
  }

  function parsePricesFromText(text) {
    const clean = stripPriceNoise(text);
    const matches = [];
    const regex = /(?:(¥|￥|\$|€)\s*(\d{1,3}(?:[\s,]\d{3})+|\d+)(?:[.,](\d{1,2}))?)|(?:(\d{1,3}(?:\s\d{3})+|\d{1,3}(?:,\d{3})+|\d+)(?:[.,](\d{1,2}))?\s*(¥|￥|₽|руб\.?|CNY|RUB|USD|EUR|KZT|BYN|\$|€|₸))/gi;
    let match;
    while ((match = regex.exec(clean)) !== null) {
      const head = clean.slice(Math.max(0, match.index - 20), match.index);
      const tail = clean.slice(regex.lastIndex);
      // 跳过每 100 克/每件/每月等单价（如 "18,90 ¥/100 克"、"120 ₽/шт"）
      if (UNIT_PRICE_TAIL_RE.test(tail) || UNIT_PRICE_HEAD_RE.test(head)) {
        continue;
      }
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

  function parseSinglePrice(raw) {
    const text = extractRichText(raw);
    if (!text) return { value: null, currency: "" };
    const parsed = parsePricesFromText(text);
    if (parsed.price !== null) {
      return { value: parsed.price, currency: parsed.currency };
    }
    if (detectCurrencyFromText(text) || /\/\s*(?:\d+\s*)?(?:г|кг|мл|л|шт|g|kg|ml|l|克|千克|公斤|毫升|升|个|件)/i.test(text)) {
      return { value: null, currency: detectCurrencyFromText(text) };
    }
    const num = parseNumber(text);
    return { value: num !== null && num > 0 ? num : null, currency: "" };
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

  function stripDeliveryNoise(text) {
    return cleanSpaces(text)
      // 排除免息分期文案如 "0%至140天"
      .replace(/\d+%\s*至\s*\d+\s*天/gi, " ")
      // 排除退换货/质保/保质期天数（避免把 "7-14 天退货" 当成 11 天送达）
      .replace(/(?:退货|换货|退换|保修|质保|保质期|有效期|无理由|售后)\s*(?:期限|期)?\s*(?:为|支持|可达|最多|约)?\s*\d+(?:\s*[-–—~至]\s*\d+)?\s*(?:天|日|个月|年)/gi, " ")
      .replace(/\d+(?:\s*[-–—~至]\s*\d+)?\s*(?:天|日)\s*(?:内)?\s*(?:可|无理由|免费)?\s*(?:退货|换货|退换|保修|质保|保质期|售后)/gi, " ")
      .replace(/(?:возврат|обмен|гаранти[яи]|срок\s+годности|хранения)\s*(?:до\s+|в\s+течение\s+)?\d+(?:\s*[-–—~]\s*\d+)?\s*(?:дн(?:я|ей)?|день|сут(?:ок)?|мес|год|лет)/gi, " ")
      .replace(/\d+(?:\s*[-–—~]\s*\d+)?\s*(?:дн(?:я|ей)?|день)\s*(?:на\s+)?(?:возврат|обмен)/gi, " ")
      // 排除促销/调价类相对日期文案（避免把 "明日恢复原价" 当成 1 天送达）
      .replace(/(?:今日|今天|明天|明日|后天)\s*(?:特价|优惠|秒杀|折扣|恢复|涨价|结束|截止|限定|下单|付款|发券|新款|上新)/gi, " ")
      .replace(/(?:скидк[аи]|акци[яи]|распродаж[аи])\s+(?:сегодня|завтра|послезавтра)/gi, " ")
      .replace(/(?:сегодня|завтра|послезавтра)\s+(?:скидк[аи]|акци[яи]|дороже|закончится)/gi, " ");
  }

  function matchCalendarDateDiff(segment, nowDate) {
    // 中文汉字月份日期：十二月12日 / 十二月25日
    const cnMonthMatch = segment.match(/(十二|十一|十|一|二|三|四|五|六|七|八|九)\s*月\s*(\d{1,2})\s*日/);
    if (cnMonthMatch) {
      const monthIndex = CN_MONTH_MAP[cnMonthMatch[1]];
      const diff = computeDiffDaysFromMonthDay(monthIndex, Number(cnMonthMatch[2]), nowDate);
      if (diff !== null) return diff;
    }

    // 中文数字月份日期：12月12日 / 12月30日
    const numMonthMatch = segment.match(/(?:^|[^\d])(\d{1,2})\s*月\s*(\d{1,2})\s*日/);
    if (numMonthMatch) {
      const monthNum = Number(numMonthMatch[1]);
      if (monthNum >= 1 && monthNum <= 12) {
        const diff = computeDiffDaysFromMonthDay(monthNum - 1, Number(numMonthMatch[2]), nowDate);
        if (diff !== null) return diff;
      }
    }

    // 俄文月份日期：18 декабря / 10 января（循环跳过 "15 шт" / "250 руб" 等非月份词）
    const dateRe = /(?:^|[^\d])(\d{1,2})\s+([а-яё]{3,9})/gi;
    let dateMatch;
    while ((dateMatch = dateRe.exec(segment)) !== null) {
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

  function parseDeliveryDays(text, nowDate = new Date()) {
    const lower = stripDeliveryNoise(text).toLowerCase();
    if (!lower) return null;

    // 1. 最高优先级：带明确发货/送达锚点的具体日期（如 "从12月30日起发货"、"从12月30日开始"、"最早十二月12日"、"доставка 20 декабря"）
    const anchoredPatterns = [
      /(?:从|最早|预计|将于|自|доставк[аи]\s*(?:с\s*)?|доставим\s*(?:с\s*)?|получени[ея]\s*(?:с\s*)?|(?:^|[^а-яё])с)\s*(?:(?:十二|十一|十|一|二|三|四|五|六|七|八|九|\d{1,2})\s*月\s*\d{1,2}\s*日|\d{1,2}\s+[а-яё]{3,9})/gi,
      /(?:(?:十二|十一|十|一|二|三|四|五|六|七|八|九|\d{1,2})\s*月\s*\d{1,2}\s*日)\s*(?:起|开始|前|后)?\s*(?:发货|送达|配送|取货|自提|可取|开始)/gi,
    ];
    for (const pattern of anchoredPatterns) {
      let hit;
      while ((hit = pattern.exec(lower)) !== null) {
        const diff = matchCalendarDateDiff(hit[0], nowDate);
        if (diff !== null) return diff;
      }
    }

    // 2. 相对日期词（使用西里尔安全边界，避免子串误判）
    if (RELATIVE_TODAY_RE.test(lower)) return 0;
    if (RELATIVE_DAY_AFTER_RE.test(lower)) return 2;
    if (RELATIVE_TOMORROW_RE.test(lower)) return 1;

    // 3. 未带前缀锚点的明确日历日期
    const plainDateDiff = matchCalendarDateDiff(lower, nowDate);
    if (plainDateDiff !== null) return plainDateDiff;

    // 4. 明确天数区间/时长
    const rangeMatch = lower.match(/(\d{1,2})\s*[-–—~至]\s*(\d{1,2})\s*(?:дн(?:я|ей)?(?![а-яё])|день(?![а-яё])|天)/i);
    if (rangeMatch) {
      return Math.round((Number(rangeMatch[1]) + Number(rangeMatch[2])) / 2);
    }

    const explicitRu = lower.match(/(?:^|[^а-яё])(?:через|за|до|от)\s*(\d{1,2})\s*(?:дн(?:я|ей)?(?![а-яё])|день(?![а-яё]))/i);
    if (explicitRu) {
      return Number(explicitRu[1]);
    }
    const explicitCn = lower.match(/(?:约|预计|最快|需)\s*(\d{1,2})\s*天/);
    if (explicitCn) {
      return Number(explicitCn[1]);
    }

    return null;
  }

  function hasLocalDeliveryMarker(lowerText) {
    const cleaned = stripDeliveryNoise(lowerText).toLowerCase();
    for (const marker of LOCAL_MARKERS) {
      if (marker === "сегодня") {
        if (/(?:^|[^а-яё])сегодня(?![а-яё])/i.test(cleaned)) return true;
      } else if (marker === "завтра") {
        if (/(?:^|[^а-яё])завтра(?![а-яё])/i.test(cleaned)) return true;
      } else if (marker === "послезавтра") {
        if (/(?:^|[^а-яё])послезавтра(?![а-яё])/i.test(cleaned)) return true;
      } else if (cleaned.includes(marker)) {
        return true;
      }
    }
    return false;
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
          marker.includes("china") ||
          marker.includes("中国") ||
          marker.includes("省") ||
          marker.includes("市") ||
          marker === "广西" ||
          marker === "义乌" ||
          marker === "深圳" ||
          marker === "绥芬河" ||
          marker === "满洲里" ||
          marker === "珲春";
        return {
          origin: "china_global",
          originLabel: "中国馆/海外",
          originReason: isChina ? "中国发货" : "海外发货",
          deliveryDays,
        };
      }
    }

    const hasLocalMarker = hasLocalDeliveryMarker(lower);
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
      if (cleaned && !TECHNICAL_TOKEN_RE.test(cleaned) && !/^https?:\/\//i.test(cleaned)) {
        bucket.push(cleaned);
      }
      return bucket;
    }
    if (Array.isArray(node)) {
      for (const item of node) collectStrings(item, bucket, depth + 1);
      return bucket;
    }
    if (typeof node === "object") {
      for (const [k, v] of Object.entries(node)) {
        if (TECHNICAL_JSON_KEYS.has(k)) continue;
        collectStrings(v, bucket, depth + 1);
      }
    }
    return bucket;
  }

  function isLikelySellerName(raw) {
    const text = cleanSpaces(raw);
    if (!text || text.length < 2 || text.length > 80) return false;
    if (SELLER_LABEL_STOP_RE.test(text)) return false;
    if (/^(?:https?:\/\/|\/)/i.test(text)) return false;
    if (/^\d+(?:[.,]\d+)?\s*[★⭐]?$/.test(text)) return false;
    return true;
  }

  function parsePositiveIntCount(raw) {
    if (typeof raw === "number" && Number.isInteger(raw) && raw > 0 && raw < 100000) {
      return raw;
    }
    const text = cleanSpaces(String(raw ?? ""));
    if (!/^\d{1,5}$/.test(text)) return null;
    const num = Number(text);
    return Number.isInteger(num) && num > 0 ? num : null;
  }

  function extractOtherSellersFromText(rawText, options = {}) {
    const empty = { count: null, minPrice: null, minPriceCurrency: "", hasCheaperOrFaster: false };
    const text = String(rawText || "");
    const flat = cleanSpaces(text);
    if (!flat) return empty;
    const hasContext = OTHER_SELLERS_CONTEXT_RE.test(flat);
    if (options.requireMarker && !hasContext) {
      return empty;
    }

    let count = null;
    const explicitMatch = flat.match(OTHER_SELLERS_EXPLICIT_COUNT_RE);
    if (explicitMatch) {
      count = parsePositiveIntCount(explicitMatch[1]);
    }
    if (count === null) {
      const lines = text
        .split(/\r?\n+/)
        .map((line) => cleanSpaces(line))
        .filter(Boolean);
      for (let i = lines.length - 1; i >= 0; i -= 1) {
        const lineNum = parsePositiveIntCount(lines[i]);
        if (lineNum !== null) {
          count = lineNum;
          break;
        }
      }
    }
    if (count === null) {
      const tailAfterCurrency = flat.match(/(?:[¥￥₽$€]|руб\.?|rub|cny)\s+(\d{1,5})\s*$/i);
      if (tailAfterCurrency) {
        count = parsePositiveIntCount(tailAfterCurrency[1]);
      }
    }

    const priceParsed = parsePricesFromText(flat);
    const firstPrice = priceParsed.matches.length ? priceParsed.matches[0] : null;
    return {
      count,
      minPrice: firstPrice ? firstPrice.value : null,
      minPriceCurrency: firstPrice ? firstPrice.currency : "",
      hasCheaperOrFaster: OTHER_SELLERS_CHEAPER_RE.test(flat),
    };
  }

  function extractOtherSellersFromState(state, options = {}) {
    const empty = { count: null, minPrice: null, minPriceCurrency: "", hasCheaperOrFaster: false };
    if (!state || typeof state !== "object") return empty;
    const linkHint = [
      state.modalLink,
      state.link,
      state.url,
      state.action?.link,
      state.params?.mode,
    ]
      .filter(Boolean)
      .join(" ");
    const hasOfferLinkHint = /(?:otherOffers|otherSellers|cheaperOrFaster)/i.test(linkHint);
    const hasOfferArray = Array.isArray(state.sellers) || Array.isArray(state.offers);

    const displayParts = [];
    if (Array.isArray(state.textRs)) {
      for (const item of state.textRs) {
        if (!item || typeof item !== "object") continue;
        if (item.type === "newLine") continue;
        const part = extractRichText(item);
        if (part) displayParts.push(part);
      }
    }
    for (const field of [state.title, state.subtitle, state.text, state.label]) {
      const part = extractRichText(field);
      if (part) displayParts.push(part);
    }
    const fallbackStrings = displayParts.length ? displayParts : collectStrings(state);
    const joinedLines = fallbackStrings.join("\n");
    const joinedFlat = cleanSpaces(joinedLines);
    const hasContext = hasOfferLinkHint || hasOfferArray || OTHER_SELLERS_CONTEXT_RE.test(joinedFlat);
    if (options.requireMarker && !hasContext) {
      return empty;
    }

    let count = null;
    for (const raw of [state.count, state.sellersCount, state.offersCount, state.otherSellersCount, state.totalCount]) {
      const parsed = parsePositiveIntCount(raw);
      if (parsed !== null) {
        count = parsed;
        break;
      }
    }
    if (count === null && Array.isArray(state.sellers) && state.sellers.length > 0) {
      count = state.sellers.length;
    }
    if (count === null && Array.isArray(state.offers) && state.offers.length > 0) {
      count = state.offers.length;
    }

    const textInfo = extractOtherSellersFromText(joinedLines, { requireMarker: false });
    if (count === null) {
      count = textInfo.count;
    }

    return {
      count,
      minPrice: textInfo.minPrice,
      minPriceCurrency: textInfo.minPriceCurrency,
      hasCheaperOrFaster: textInfo.hasCheaperOrFaster,
    };
  }

  function extractSellerNameFromState(state) {
    if (!state || typeof state !== "object") return "";
    const directCandidates = [
      state.sellerCell?.centerBlock?.title,
      state.sellerCell?.title,
      state.sellerCell?.name,
      state.cell?.centerBlock?.title,
      state.name,
      state.sellerName,
      state.sellerTitle,
      state.seller?.name,
      state.seller?.title,
      state.sellerInfo?.name,
      state.sellerInfo?.title,
      state.data?.name,
      state.data?.title,
      state.header?.title,
      state.header?.name,
      state.link?.title,
      state.link?.text,
      state.title,
    ];
    for (const candidate of directCandidates) {
      const text = extractRichText(candidate);
      if (isLikelySellerName(text)) return text;
    }
    const queue = [state];
    const visited = new Set();
    let steps = 0;
    while (queue.length > 0 && steps < 80) {
      const cur = queue.shift();
      steps += 1;
      if (!cur || typeof cur !== "object" || visited.has(cur)) continue;
      visited.add(cur);
      if (Array.isArray(cur)) {
        for (const item of cur) queue.push(item);
        continue;
      }
      const linkStr = String(cur.link || cur.href || cur.url || cur.action?.link || cur.common?.action?.link || "");
      if (/\/seller\//i.test(linkStr)) {
        for (const f of [cur.centerBlock?.title, cur.name, cur.title, cur.text, cur.textRs, cur.label]) {
          const text = extractRichText(f);
          if (isLikelySellerName(text)) return text;
        }
      }
      for (const [k, v] of Object.entries(cur)) {
        if (k === "trackingInfo" || k === "image" || k === "icon") continue;
        if (v && typeof v === "object") queue.push(v);
      }
    }
    return "";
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

    const deliveryAtoms = mainState.filter(
      (atom) => atom && typeof atom === "object" && atom.id !== "name" && atom.type !== "textAtom" && atom.type !== "textDS"
    );
    const originTexts = collectStrings({
      rightState: rawItem.rightState,
      bottomButtons: rawItem.bottomButtons,
      multiButton: rawItem.multiButton,
      topRightButtons: rawItem.topRightButtons,
      labels: rawItem.labels,
      delivery: rawItem.delivery,
      badges: rawItem.badges,
      deliveryAtoms,
    });
    const originText = originTexts.join(" | ");
    const allTexts = [...originTexts, ...collectStrings(mainState)];
    const combinedText = allTexts.join(" | ");

    const trackingProduct = rawItem?.cellTrackingInfo?.product || rawItem?.trackingInfo?.product;
    if (trackingProduct && typeof trackingProduct === "object") {
      if (!title && trackingProduct.title) title = cleanSpaces(trackingProduct.title);
      if (price === null && trackingProduct.finalPrice) {
        price = parseNumber(trackingProduct.finalPrice);
        if (!currency) currency = detectCurrencyFromText(combinedText) || options.pageCurrency || "RUB";
      }
      if (originalPrice === null && trackingProduct.price) {
        const trackingOrig = parseNumber(trackingProduct.price);
        if (trackingOrig !== null && price !== null && trackingOrig > price) {
          originalPrice = trackingOrig;
        }
      }
      if (rating === null && trackingProduct.rating) rating = parseNumber(trackingProduct.rating);
      if (reviewsCount === null && trackingProduct.reviewsCount !== undefined) {
        reviewsCount = parseNumber(trackingProduct.reviewsCount);
      }
    }

    if (!isAd && AD_TEXT_RE.test(combinedText)) {
      isAd = true;
    }

    const deliveryCandidates = originTexts.filter((t) => DELIVERY_TEXT_FILTER_RE.test(t));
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
      currency = detectCurrencyFromText(combinedText) || options.pageCurrency || "RUB";
    }
    if (rating === null) rating = parseRating(combinedText);
    if (reviewsCount === null) reviewsCount = parseReviewsCount(combinedText);

    const images = extractImagesFromObject(rawItem.tileImage || rawItem.images || rawItem.image || []);
    const originInfo = classifyOrigin(originText, {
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
    if (KG_UNIT_RE.test(lowerName) || KG_UNIT_RE.test(text)) {
      return String(Number(num.toFixed(4)));
    }
    if (G_UNIT_RE.test(lowerName) || G_UNIT_RE.test(text) || num > 30) {
      return String(Number((num / 1000).toFixed(4)));
    }
    return String(Number(num.toFixed(4)));
  }

  function parseDimensionToCm(name, rawVal) {
    const lowerName = String(name || "").toLowerCase();
    const text = cleanSpaces(rawVal).toLowerCase();
    const num = parseNumber(text);
    if (num === null || num <= 0) return "";
    if (MM_UNIT_RE.test(lowerName) || MM_UNIT_RE.test(text)) {
      return String(Number((num / 10).toFixed(2)));
    }
    if (
      M_UNIT_RE.test(lowerName) ||
      M_UNIT_RE.test(text) ||
      (lowerName.includes("米") && !lowerName.includes("厘米") && !lowerName.includes("毫米")) ||
      (text.includes("米") && !text.includes("厘米") && !text.includes("毫米"))
    ) {
      return String(Number((num * 100).toFixed(2)));
    }
    return String(Number(num.toFixed(2)));
  }

  function parseDimensionTriplet(rawVal, name = "") {
    const text = cleanSpaces(rawVal).toLowerCase();
    const match = text.match(/(\d+(?:[.,]\d+)?)\s*[xх×*]\s*(\d+(?:[.,]\d+)?)\s*[xх×*]\s*(\d+(?:[.,]\d+)?)/i);
    if (!match) return null;
    const lowerName = String(name).toLowerCase();
    const isMm = MM_UNIT_RE.test(lowerName) || MM_UNIT_RE.test(text);
    const scale = isMm ? 0.1 : 1;
    const vals = [match[1], match[2], match[3]].map((v) => parseNumber(v));
    if (vals.some((v) => v === null || v <= 0)) return null;
    return {
      length_cm: String(Number((vals[0] * scale).toFixed(2))),
      width_cm: String(Number((vals[1] * scale).toFixed(2))),
      height_cm: String(Number((vals[2] * scale).toFixed(2))),
    };
  }

  function applyAttributeToDetail(detail, name, val, { recordAttribute = true, allowOverwrite = false } = {}) {
    if (!name || !val) return;
    if (recordAttribute) {
      detail.attributes[name] = val;
    }
    const lowerName = name.toLowerCase();
    if ((!detail.brand || allowOverwrite) && (lowerName === "бренд" || lowerName === "brand" || lowerName === "品牌")) {
      detail.brand = val;
    }
    if ((!detail.model || allowOverwrite) && (lowerName === "модель" || lowerName.includes("артикул") || lowerName === "model" || lowerName === "型号")) {
      detail.model = val;
    }
    if ((!detail.material || allowOverwrite) && (lowerName.includes("материал") || lowerName.includes("材质") || lowerName.includes("材料"))) {
      detail.material = val;
    }
    if ((!detail.weight_kg || allowOverwrite) && (lowerName.includes("вес") || lowerName.includes("weight") || lowerName.includes("重量") || lowerName.includes("毛重") || lowerName.includes("净重"))) {
      const parsedKg = parseWeightToKg(name, val);
      if (parsedKg) detail.weight_kg = parsedKg;
    }
    if (lowerName.includes("длина") || lowerName.includes("长度")) {
      const cm = parseDimensionToCm(name, val);
      if (cm && (!detail.dimensions.length_cm || allowOverwrite)) detail.dimensions.length_cm = cm;
    } else if (lowerName.includes("ширина") || lowerName.includes("宽度")) {
      const cm = parseDimensionToCm(name, val);
      if (cm && (!detail.dimensions.width_cm || allowOverwrite)) detail.dimensions.width_cm = cm;
    } else if (lowerName.includes("высота") || lowerName.includes("толщина") || lowerName.includes("高度") || lowerName.includes("厚度")) {
      const cm = parseDimensionToCm(name, val);
      if (cm && (!detail.dimensions.height_cm || allowOverwrite)) detail.dimensions.height_cm = cm;
    } else if (lowerName.includes("размер") || lowerName.includes("габарит") || lowerName.includes("尺寸")) {
      const triplet = parseDimensionTriplet(val, name);
      if (triplet && (!detail.dimensions.length_cm || allowOverwrite)) {
        detail.dimensions = { ...triplet, ...detail.dimensions };
      }
    }
  }

  function parseDetailWidgetStates(widgetStates, options = {}) {
    if (!widgetStates || typeof widgetStates !== "object") return null;
    const detail = {
      sku: String(options.sku || ""),
      url: options.url ? canonicalProductUrl(options.url, options.origin || "https://www.ozon.ru") : "",
      title: "",
      price: null,
      regularPrice: null,
      cardPrice: null,
      originalPrice: null,
      priceRub: null,
      originalPriceRub: null,
      currency: "",
      rating: null,
      reviewsCount: null,
      noReviews: false,
      brand: "",
      model: "",
      material: "",
      weight_kg: "",
      dimensions: {},
      images: [],
      attributes: {},
      sellerName: "",
      otherSellersCount: null,
      otherSellersMinPrice: null,
      otherSellersCurrency: "",
      otherSellersHasCheaper: false,
      deliveryText: "",
      origin: "unknown",
      originLabel: "未明确",
      originReason: "",
      deliveryDays: null,
      source: "detail_api",
    };

    const originTextParts = [];
    let isGlobal = false;
    let hasPrimaryPrice = false;
    let primaryPriceAvailable = false;
    const aspectCandidates = [];

    for (const [key, rawValue] of Object.entries(widgetStates)) {
      const lowerKey = key.toLowerCase();
      const state = safeJsonParse(rawValue);
      if (!state || typeof state !== "object") continue;

      if (/^(?:web)?productheading(?:-|$)/i.test(lowerKey)) {
        const heading = cleanSpaces(extractRichText(state.title || state.text || ""));
        if (heading) detail.title = heading;
      }

      if (
        /^web(?:product)?gallery(?:-|$)/i.test(lowerKey) &&
        !lowerKey.includes("review") &&
        !lowerKey.includes("ugc") &&
        !lowerKey.includes("comment") &&
        !lowerKey.includes("seller")
      ) {
        const rawImgs = Array.isArray(state.images)
          ? state.images.filter((item) => !item || typeof item !== "object" || !item.isVideo)
          : state.covers || state.items || state;
        const imgs = extractImagesFromObject(rawImgs);
        for (const img of imgs) {
          if (!detail.images.includes(img)) detail.images.push(img);
        }
      }

      // 严格匹配主 webPrice 组件，排除 webPricePerUnit / webPricePerStars / webPriceHistory 等辅助 widget
      if (/^webprice(?:-|$)/i.test(lowerKey)) {
        const cardParsed = parseSinglePrice(state.cardPrice || state.ozonCardPrice || "");
        const regParsed = parseSinglePrice(state.price || "");
        const origParsed = parseSinglePrice(state.originalPrice || "");
        const detected =
          regParsed.currency ||
          cardParsed.currency ||
          origParsed.currency ||
          detectCurrencyFromText(state.disclaimerPriceHeader || "") ||
          normalizeCurrencyCode(state.currency || "");
        const cardPrice = cardParsed.value;
        const regularPrice = regParsed.value;
        const origPrice = origParsed.value;
        const available = state.isAvailable !== false;
        const chosen = regularPrice ?? cardPrice ?? null;
        if (chosen !== null && (!hasPrimaryPrice || (available && !primaryPriceAvailable))) {
          hasPrimaryPrice = true;
          primaryPriceAvailable = available;
          detail.regularPrice = regularPrice;
          detail.cardPrice = cardPrice;
          detail.price = chosen;
          if (detected) detail.currency = detected;
          detail.originalPrice = origPrice !== null && origPrice > chosen ? origPrice : null;
        }
      }

      if (/^web(?:short)?characteristics(?:-|$)/i.test(lowerKey)) {
        const isFullCharacteristics = /^webcharacteristics(?:-|$)/i.test(lowerKey);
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
          applyAttributeToDetail(detail, name, val, {
            recordAttribute: true,
            allowOverwrite: isFullCharacteristics,
          });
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

      // 规格选择器（如 "商品重量，克: 150"），仅在参数表未提供重量/尺寸时作补充
      if (/^webaspects(?:-|$)/i.test(lowerKey) && Array.isArray(state.aspects)) {
        for (const aspect of state.aspects) {
          if (!aspect || typeof aspect !== "object") continue;
          const aspectName = extractRichText(aspect.description || aspect.title || aspect.name || "");
          const variants = Array.isArray(aspect.variants) ? aspect.variants : [];
          const activeVariant = variants.find((v) => v && typeof v === "object" && (v.active || v.isActive || v.selected));
          if (!aspectName || !activeVariant) continue;
          const activeVal = extractRichText(
            activeVariant.data?.searchableText ||
            activeVariant.data?.title ||
            activeVariant.data?.text ||
            activeVariant.title ||
            activeVariant.text ||
            ""
          );
          if (activeVal) aspectCandidates.push([aspectName, activeVal]);
        }
      }

      if (/^webcurrentseller(?:-|$)/i.test(lowerKey)) {
        const name = extractSellerNameFromState(state);
        if (name && !detail.sellerName) detail.sellerName = name;
      }

      if (/^web(?:bestseller|otheroffers|othersellers|cheapestoffer)(?:-|$)/i.test(lowerKey)) {
        const isBestSellerWidget = /^webbestseller(?:-|$)/i.test(lowerKey);
        const parsedOther = extractOtherSellersFromState(state, { requireMarker: isBestSellerWidget });
        if (parsedOther.count !== null) {
          detail.otherSellersCount = parsedOther.count;
        }
        if (parsedOther.minPrice !== null) {
          detail.otherSellersMinPrice = parsedOther.minPrice;
          if (parsedOther.minPriceCurrency) {
            detail.otherSellersCurrency = parsedOther.minPriceCurrency;
          }
        }
        if (parsedOther.hasCheaperOrFaster) {
          detail.otherSellersHasCheaper = true;
        }
      }

      // 仅匹配当前商品评分 widget，排除店铺评分/单条评论/推荐商品/晒图
      if (
        /^web(?:singleproductscore|reviewproductscore|productscore|reviewstotalscore|reviewscore)(?:-|$)/i.test(lowerKey) &&
        !lowerKey.includes("seller") &&
        !lowerKey.includes("question")
      ) {
        const scoreText = collectStrings(state).join(" ");
        const rawCount = state.reviewsCount ?? state.totalCount ?? state.count;
        const parsedCount = rawCount !== undefined && rawCount !== null ? parseNumber(rawCount) : parseReviewsCount(scoreText);
        if (NO_REVIEWS_RE.test(scoreText) || parsedCount === 0) {
          detail.noReviews = true;
          detail.reviewsCount = 0;
          detail.rating = null;
        } else {
          const rawScore = state.totalScore ?? state.score ?? state.rating;
          const parsedScore = rawScore !== undefined && rawScore !== null ? parseNumber(rawScore) : parseRating(scoreText);
          if (parsedScore && parsedScore >= 1 && parsedScore <= 5 && detail.rating === null) {
            detail.rating = parsedScore;
          }
          if (parsedCount !== null && detail.reviewsCount === null) {
            detail.reviewsCount = Math.round(parsedCount);
          }
          if (detail.reviewsCount > 0 || detail.rating !== null) {
            detail.noReviews = false;
          }
        }
      }

      // 仅从配送/加购/清关/跨境 widget 提取发货地与时效，排除 marketing 与其他卖家货架
      if (
        /^webdelivery(?:-|$)/i.test(lowerKey) ||
        /^webaddtocart(?:-|$)/i.test(lowerKey) ||
        /^webcustoms(?:-|$)/i.test(lowerKey) ||
        /^webcrossborder(?:-|$)/i.test(lowerKey) ||
        /^delivery(?:-|$)/i.test(lowerKey)
      ) {
        if (
          state.isGlobal ||
          state.isCrossborder ||
          /global|crossborder/i.test(String(state.deliverySchema || ""))
        ) {
          isGlobal = true;
        }
        originTextParts.push(...collectStrings(state));
      }
    }

    for (const [aspectName, aspectVal] of aspectCandidates) {
      applyAttributeToDetail(detail, aspectName, aspectVal, {
        recordAttribute: false,
        allowOverwrite: false,
      });
    }

    if (detail.price !== null && !detail.currency) {
      detail.currency = options.pageCurrency || "RUB";
    }
    detail.priceRub = detail.currency === "RUB" ? detail.price : null;
    detail.originalPriceRub = detail.currency === "RUB" ? detail.originalPrice : null;

    const joinedOrigin = originTextParts.join(" | ");
    if (isGlobal || joinedOrigin) {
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
        .filter((t) => DELIVERY_TEXT_FILTER_RE.test(t))
        .slice(0, 3)
        .join(" · ");
    }

    const hasMeaningfulData =
      Boolean(detail.title) ||
      detail.images.length > 0 ||
      detail.price !== null ||
      detail.regularPrice !== null ||
      detail.cardPrice !== null ||
      Object.keys(detail.attributes).length > 0 ||
      Boolean(detail.weight_kg) ||
      Object.keys(detail.dimensions).length > 0 ||
      Boolean(detail.sellerName) ||
      detail.otherSellersCount !== null ||
      detail.origin !== "unknown" ||
      detail.deliveryDays !== null ||
      Boolean(detail.deliveryText) ||
      detail.rating !== null ||
      detail.reviewsCount !== null ||
      detail.noReviews;

    if (!hasMeaningfulData) {
      return null;
    }
    return detail;
  }

  function isExplicitOverseasReason(reason) {
    const text = String(reason || "");
    return text === "Ozon 跨境标记" || text === "中国发货" || text === "海外发货";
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

    const incomingIsApi = incoming.source === "detail_api" || incoming.source === "api";
    const baseIsApi = base.source === "detail_api" || base.source === "api";
    const incomingHasOrigin = Boolean(incoming.origin && incoming.origin !== "unknown");
    const baseHasOrigin = Boolean(base.origin && base.origin !== "unknown");
    const incomingExplicitGlobal = incoming.origin === "china_global" && isExplicitOverseasReason(incoming.originReason);
    const baseExplicitGlobal = base.origin === "china_global" && isExplicitOverseasReason(base.originReason);

    const useIncomingOrigin =
      incomingHasOrigin &&
      (
        !baseHasOrigin ||
        (incomingExplicitGlobal && !baseExplicitGlobal) ||
        ((incomingIsApi || incoming.source === base.source) && !(baseExplicitGlobal && !incomingExplicitGlobal))
      );

    const chosenOrigin = useIncomingOrigin ? incoming.origin : (base.origin || incoming.origin || "unknown");
    const chosenOriginLabel = useIncomingOrigin ? incoming.originLabel : (base.originLabel || incoming.originLabel || "未明确");
    const chosenOriginReason = useIncomingOrigin ? incoming.originReason : (base.originReason || incoming.originReason || "");
    const sameOriginBucket = incoming.origin === base.origin || !baseHasOrigin || !incomingHasOrigin;
    const chosenDeliveryDays = useIncomingOrigin
      ? (incoming.deliveryDays ?? (sameOriginBucket ? base.deliveryDays : null) ?? null)
      : (base.deliveryDays ?? (sameOriginBucket ? incoming.deliveryDays : null) ?? null);
    const chosenDeliveryText = useIncomingOrigin
      ? (incoming.deliveryText || (sameOriginBucket ? base.deliveryText : "") || "")
      : (base.deliveryText || (sameOriginBucket ? incoming.deliveryText : "") || "");

    const hasIncomingPrice = incoming.price !== null && incoming.price !== undefined;
    const hasBasePrice = base.price !== null && base.price !== undefined;
    const sameCurrency = !base.currency || !incoming.currency || base.currency === incoming.currency;
    const price = hasIncomingPrice ? incoming.price : (base.price ?? base.priceRub ?? null);
    const currency = hasIncomingPrice
      ? (incoming.currency || base.currency || "RUB")
      : (base.currency || incoming.currency || "RUB");
    const regularPrice = hasIncomingPrice
      ? (incoming.regularPrice ?? (sameCurrency && incoming.price === base.price ? base.regularPrice : null) ?? null)
      : (base.regularPrice ?? null);
    const cardPrice = hasIncomingPrice
      ? (incoming.cardPrice ?? (sameCurrency && incoming.price === base.price ? base.cardPrice : null) ?? null)
      : (base.cardPrice ?? null);
    const rawOriginalPrice = hasIncomingPrice
      ? (incoming.originalPrice ?? (sameCurrency && hasBasePrice && incoming.price === base.price ? base.originalPrice : null) ?? null)
      : (base.originalPrice ?? base.originalPriceRub ?? null);
    const originalPrice =
      rawOriginalPrice !== null && rawOriginalPrice !== undefined && price !== null && rawOriginalPrice > price
        ? rawOriginalPrice
        : null;

    let rating = incoming.rating ?? base.rating ?? null;
    let reviewsCount = incoming.reviewsCount ?? base.reviewsCount ?? null;
    let noReviews = false;
    const incomingSaysNoReviews = Boolean(incoming.noReviews) && incoming.rating === null && (incoming.reviewsCount === 0 || incoming.reviewsCount === null);
    const baseSaysNoReviews = Boolean(base.noReviews) && base.rating === null && (base.reviewsCount === 0 || base.reviewsCount === null);
    if (incomingSaysNoReviews && !(baseIsApi && !incomingIsApi && (base.reviewsCount || 0) > 0)) {
      rating = null;
      reviewsCount = 0;
      noReviews = true;
    } else if (baseSaysNoReviews && incoming.rating === null && incoming.reviewsCount === null) {
      rating = null;
      reviewsCount = 0;
      noReviews = true;
    } else if (baseSaysNoReviews && baseIsApi && !incomingIsApi) {
      rating = null;
      reviewsCount = 0;
      noReviews = true;
    }

    const mergedSource =
      incoming.source === "detail_api" || base.source === "detail_api"
        ? "detail_api"
        : incoming.source === "api" || base.source === "api"
          ? "api"
          : (incoming.source || base.source || "");

    return {
      ...base,
      ...incoming,
      source: mergedSource,
      sku: incoming.sku || base.sku || "",
      url: incoming.url || base.url || "",
      title:
        incoming.title && !incoming.title.startsWith("Ozon 商品 ")
          ? incoming.title
          : base.title || incoming.title || "",
      price,
      regularPrice,
      cardPrice,
      originalPrice,
      priceRub: currency === "RUB" ? price : null,
      originalPriceRub: currency === "RUB" ? originalPrice : null,
      currency,
      rating,
      reviewsCount,
      noReviews,
      origin: chosenOrigin,
      originLabel: chosenOriginLabel,
      originReason: chosenOriginReason,
      deliveryDays: chosenDeliveryDays,
      deliveryText: chosenDeliveryText,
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
      otherSellersMinPrice: incoming.otherSellersMinPrice ?? base.otherSellersMinPrice ?? null,
      otherSellersCurrency: incoming.otherSellersCurrency || base.otherSellersCurrency || "",
      otherSellersHasCheaper: Boolean(incoming.otherSellersHasCheaper || base.otherSellersHasCheaper),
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
    // 剥离标题后再判定发货地，避免标题中的 "Чай из Китая" 等误判本土仓商品
    const originText = title ? cleanSpaces(fullText.replace(title, " ")) : fullText;
    const originInfo = classifyOrigin(originText, {
      pageIsGlobal: options.pageIsGlobal,
      nowDate: options.nowDate,
    });
    const isAd =
      /[?&](?:advert|adv_|from_ad)=/i.test(primaryHref) ||
      AD_TEXT_RE.test(fullText) ||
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
      const rawKey = el.getAttribute("data-widget") || el.getAttribute("id") || el.id || "";
      const widgetName = String(rawKey).replace(/^state-/, "");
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
    const effectiveRegular = product?.regularPrice ?? existing?.regularPrice ?? null;
    const effectiveCard = product?.cardPrice ?? existing?.cardPrice ?? null;
    const effectiveOrig = product?.originalPrice ?? product?.originalPriceRub ?? existing?.originalPrice ?? null;
    const matchedOffers = Array.isArray(existing?.matchedOffers) ? existing.matchedOffers : [];
    const now = Date.now();

    return {
      sku,
      url: canonicalProductUrl(product?.url || existing?.url || (sku ? `https://www.ozon.ru/product/${sku}/` : "")),
      title: cleanSpaces(product?.title || existing?.title || (sku ? `Ozon 商品 ${sku}` : "Ozon 商品")),
      price: effectivePrice,
      regularPrice: effectiveRegular,
      cardPrice: effectiveCard,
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
      otherSellersMinPrice: product?.otherSellersMinPrice ?? existing?.otherSellersMinPrice ?? null,
      otherSellersCurrency: String(product?.otherSellersCurrency || existing?.otherSellersCurrency || ""),
      otherSellersHasCheaper: Boolean(product?.otherSellersHasCheaper ?? existing?.otherSellersHasCheaper),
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

  function parseWebPriceBlock(text, strikethroughPrices = []) {
    const clean = cleanSpaces(text);
    if (!clean) {
      return { price: null, regularPrice: null, cardPrice: null, originalPrice: null, currency: "" };
    }
    const strikeSet = new Set(
      (Array.isArray(strikethroughPrices) ? strikethroughPrices : [])
        .map((n) => Number(n))
        .filter((n) => Number.isFinite(n) && n > 0)
        .map((n) => n.toFixed(2))
    );
    const parsed = parsePricesFromText(clean);
    if (!parsed.matches.length) {
      return { price: null, regularPrice: null, cardPrice: null, originalPrice: null, currency: "" };
    }
    const currency = parsed.currency;
    const sameCurr = parsed.matches.filter((m) => m.currency === currency).map((m) => m.value);
    const active = [];
    const struck = [];
    for (const val of sameCurr) {
      if (strikeSet.has(val.toFixed(2))) {
        struck.push(val);
      } else if (!active.some((a) => Math.abs(a - val) < 0.005)) {
        active.push(val);
      }
    }
    const mentionsOzonCard = /(?:ozon\s*(?:картой|карты|карта|bank|банк|卡)|с\s+картой|без\s+карты)/i.test(clean);
    let regularPrice = null;
    let cardPrice = null;
    if (mentionsOzonCard && active.length >= 2) {
      const pair = active.slice(0, 2);
      cardPrice = Math.min(pair[0], pair[1]);
      regularPrice = Math.max(pair[0], pair[1]);
    } else if (mentionsOzonCard && active.length === 1 && /(?:с\s+ozon\s+картой|с\s+картой|使用\s*ozon\s*卡)/i.test(clean) && !/(?:без\s+ozon\s+карты|无\s*ozon\s*卡)/i.test(clean)) {
      cardPrice = active[0];
    } else if (active.length >= 1) {
      regularPrice = active[0];
    } else if (sameCurr.length >= 1) {
      regularPrice = sameCurr[0];
    }
    const price = regularPrice ?? cardPrice ?? null;
    const origCandidates = [
      ...struck,
      ...active.slice(mentionsOzonCard ? 2 : 1),
    ].filter((v) => price !== null && v > price);
    const originalPrice = origCandidates.length ? Math.max(...origCandidates) : null;
    return { price, regularPrice, cardPrice, originalPrice, currency };
  }

  function hasNoReviewsText(text) {
    return NO_REVIEWS_RE.test(cleanSpaces(text));
  }

  const api = {
    cleanSpaces,
    extractSkuFromUrl,
    extractDetailRouteFromApiUrl,
    canonicalProductUrl,
    upgradeImageUrl,
    isValidProductImage,
    parseNumber,
    normalizeCurrencyCode,
    detectCurrencyFromText,
    currencySymbol,
    formatPrice,
    parsePricesFromText,
    parseSinglePrice,
    parseWebPriceBlock,
    parseRubPricesFromText,
    parseReviewsCount,
    parseRating,
    hasNoReviewsText,
    isLikelySellerName,
    extractSellerNameFromState,
    extractOtherSellersFromText,
    extractOtherSellersFromState,
    parseWeightToKg,
    parseDimensionToCm,
    parseDimensionTriplet,
    applyAttributeToDetail,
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
