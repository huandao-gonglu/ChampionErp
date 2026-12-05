/* Ozon 列表页与详情页解析器：支持 API JSON 拦截 + SSR state + 语义 DOM 双重解析。 */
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
    "доставка из гонконга",
    "доставка из турции",
    "china",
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
  ];

  const SKU_PATH_RE = /\/product\/(?:[^/?#]*-)?(\d{4,})(?:\/|$)/i;

  function cleanSpaces(text) {
    return String(text || "").replace(/[\u00a0\u202f\s]+/g, " ").trim();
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
    // 处理俄语小数逗号（如 4,8）与千分位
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

  function parseRubPricesFromText(text) {
    const clean = cleanSpaces(text);
    const matches = [];
    const regex = /(\d[\d\s]*)(?:[.,](\d{1,2}))?\s*(?:₽|руб\.?|RUB)/gi;
    let match;
    while ((match = regex.exec(clean)) !== null) {
      const integerPart = match[1].replace(/\s+/g, "");
      const decimalPart = match[2] ? `.${match[2]}` : "";
      const val = Number(`${integerPart}${decimalPart}`);
      if (Number.isFinite(val) && val > 0) {
        matches.push(val);
      }
    }
    return matches;
  }

  function parseReviewsCount(text) {
    const clean = cleanSpaces(text).toLowerCase();
    if (!clean) return null;
    const kMatch = clean.match(/(\d+(?:[.,]\d+)?)\s*[kк]\s*(?:отзыв|оценк|review)/i);
    if (kMatch) {
      const val = parseNumber(kMatch[1]);
      return val !== null ? Math.round(val * 1000) : null;
    }
    const fullMatch = clean.match(/(\d[\d\s]*)\s*(?:отзыв|оценк|review)/i);
    if (fullMatch) {
      const digits = fullMatch[1].replace(/\s+/g, "");
      const val = Number(digits);
      return Number.isFinite(val) ? val : null;
    }
    return null;
  }

  function parseRating(text) {
    const clean = cleanSpaces(text);
    if (!clean) return null;
    const match = clean.match(/(?:^|[^\d])([1-5][.,]\d)(?:[^\d]|$)/);
    if (!match) return null;
    const val = Number(match[1].replace(",", "."));
    return Number.isFinite(val) && val >= 1 && val <= 5 ? val : null;
  }

  function parseDeliveryDays(text, nowDate = new Date()) {
    const lower = cleanSpaces(text).toLowerCase();
    if (!lower) return null;
    if (lower.includes("сегодня") || lower.includes("за час") || lower.includes("за 1 час")) return 0;
    if (lower.includes("послезавтра")) return 2;
    if (lower.includes("завтра")) return 1;

    const rangeMatch = lower.match(/(\d{1,2})\s*[-–—]\s*(\d{1,2})\s*(?:дн|дня|дней|день)/i);
    if (rangeMatch) {
      return Math.round((Number(rangeMatch[1]) + Number(rangeMatch[2])) / 2);
    }

    const explicitDays = lower.match(/(?:через|за|до|от)\s*(\d{1,2})\s*(?:дн|дня|дней|день)/i);
    if (explicitDays) {
      return Number(explicitDays[1]);
    }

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
      if (monthIndex !== null && day >= 1 && day <= 31) {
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
        return {
          origin: "china_global",
          originLabel: "中国馆/海外",
          originReason: marker.includes("кита") || marker === "china" ? "中国发货" : "海外发货",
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
    let priceRub = null;
    let originalPriceRub = null;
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
        const prices = atom.priceV2.price
          .map((p) => parseNumber(p?.text))
          .filter((n) => n !== null && n > 0);
        if (prices.length >= 1) priceRub = prices[0];
        if (prices.length >= 2) originalPriceRub = Math.max(...prices);
      }
      if (atom.type === "textAtom" && atom.textAtom?.text) {
        const text = cleanSpaces(atom.textAtom.text);
        if (atom.id === "name" || (!title && text.length >= 8 && !/^\d[\d\s]*₽/.test(text))) {
          title = text;
        }
      }
      if (atom.type === "labelList" && atom.labelList && Array.isArray(atom.labelList.items)) {
        for (const label of atom.labelList.items) {
          const text = cleanSpaces(label?.title || label?.text || "");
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
      if (priceRub === null && trackingProduct.finalPrice) priceRub = parseNumber(trackingProduct.finalPrice);
      if (originalPriceRub === null && trackingProduct.price) originalPriceRub = parseNumber(trackingProduct.price);
      if (rating === null && trackingProduct.rating) rating = parseNumber(trackingProduct.rating);
      if (reviewsCount === null && trackingProduct.countItems !== undefined && trackingProduct.reviewsCount !== undefined) {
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
      /(доставк|рубеж|кита|завтра|сегодня|послезавтра|пошлин|тамож|янв|фев|мар|апр|ма[йя]|июн|июл|авг|сен|окт|ноя|дек|\d+\s*дн)/i.test(t)
    );
    deliveryText = deliveryCandidates.slice(0, 3).join(" · ");

    if (priceRub === null) {
      const prices = parseRubPricesFromText(combinedText);
      if (prices.length > 0) priceRub = prices[0];
      if (prices.length > 1) originalPriceRub = Math.max(...prices);
    }
    if (rating === null) rating = parseRating(combinedText);
    if (reviewsCount === null) reviewsCount = parseReviewsCount(combinedText);

    const images = extractImagesFromObject(rawItem.tileImage || rawItem.images || rawItem.image || []);
    const originInfo = classifyOrigin(combinedText, {
      isGlobal,
      pageIsGlobal: options.pageIsGlobal,
      nowDate: options.nowDate,
    });

    return {
      sku,
      url,
      rawLink: String(rawLink || url),
      title: title || `Ozon 商品 ${sku}`,
      priceRub,
      originalPriceRub: originalPriceRub && priceRub && originalPriceRub > priceRub ? originalPriceRub : null,
      currency: "RUB",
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
    if (lowerName.includes("кг") || /\bкг\b|\bkg\b/i.test(text)) {
      return String(Number(num.toFixed(4)));
    }
    // 默认按克 (г / g) 转千克
    if (lowerName.includes(", г") || lowerName.includes(" в г") || /\bг\b|\bg\b/i.test(text) || num > 30) {
      return String(Number((num / 1000).toFixed(4)));
    }
    return String(Number(num.toFixed(4)));
  }

  function parseDimensionToCm(name, rawVal) {
    const lowerName = String(name || "").toLowerCase();
    const text = cleanSpaces(rawVal).toLowerCase();
    const num = parseNumber(text);
    if (num === null || num <= 0) return "";
    if (lowerName.includes("мм") || /\bмм\b|\bmm\b/i.test(text)) {
      return String(Number((num / 10).toFixed(2)));
    }
    if (lowerName.includes(", м") || /\bм\b(?!м)/i.test(text)) {
      return String(Number((num * 100).toFixed(2)));
    }
    return String(Number(num.toFixed(2)));
  }

  function parseDimensionTriplet(rawVal, name = "") {
    const text = cleanSpaces(rawVal).toLowerCase();
    const match = text.match(/(\d+(?:[.,]\d+)?)\s*[xх×*]\s*(\d+(?:[.,]\d+)?)\s*[xх×*]\s*(\d+(?:[.,]\d+)?)/i);
    if (!match) return null;
    const isMm = String(name).toLowerCase().includes("мм") || /\bмм\b|\bmm\b/i.test(text);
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
      priceRub: null,
      originalPriceRub: null,
      currency: "RUB",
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

      if (lowerKey.includes("webprice") || lowerKey.includes("price")) {
        const cardPrice = parseNumber(state.cardPrice);
        const regularPrice = parseNumber(state.price);
        const origPrice = parseNumber(state.originalPrice);
        const chosen = cardPrice || regularPrice;
        if (chosen && detail.priceRub === null) detail.priceRub = chosen;
        const maxOrig = Math.max(regularPrice || 0, origPrice || 0);
        if (maxOrig > (detail.priceRub || 0)) detail.originalPriceRub = maxOrig;
      }

      if (lowerKey.includes("webcharacteristics") || lowerKey.includes("characteristics")) {
        const blocks = Array.isArray(state.characteristics)
          ? state.characteristics
          : Array.isArray(state.groups)
            ? state.groups
            : [state];
        for (const block of blocks) {
          const rows = Array.isArray(block?.short)
            ? block.short
            : Array.isArray(block?.characteristics)
              ? block.characteristics
              : Array.isArray(block?.items)
                ? block.items
                : [];
          for (const row of rows) {
            const name = cleanSpaces(row?.name || row?.title || row?.key || "");
            let val = "";
            if (Array.isArray(row?.values)) {
              val = row.values
                .map((v) => cleanSpaces(v?.text || v?.value || v?.title || v))
                .filter(Boolean)
                .join(", ");
            } else {
              val = cleanSpaces(row?.value || row?.text || "");
            }
            if (!name || !val) continue;
            detail.attributes[name] = val;

            const lowerName = name.toLowerCase();
            if (!detail.brand && (lowerName === "бренд" || lowerName === "brand")) {
              detail.brand = val;
            }
            if (!detail.model && (lowerName === "модель" || lowerName.includes("артикул") || lowerName === "model")) {
              detail.model = val;
            }
            if (!detail.material && lowerName.includes("материал")) {
              detail.material = val;
            }
            if (!detail.weight_kg && (lowerName.includes("вес") || lowerName.includes("weight"))) {
              detail.weight_kg = parseWeightToKg(name, val);
            }
            if (lowerName.includes("длина")) {
              const cm = parseDimensionToCm(name, val);
              if (cm) detail.dimensions.length_cm = cm;
            } else if (lowerName.includes("ширина")) {
              const cm = parseDimensionToCm(name, val);
              if (cm) detail.dimensions.width_cm = cm;
            } else if (lowerName.includes("высота") || lowerName.includes("толщина")) {
              const cm = parseDimensionToCm(name, val);
              if (cm && !detail.dimensions.height_cm) detail.dimensions.height_cm = cm;
            } else if (lowerName.includes("размер") || lowerName.includes("габарит")) {
              const triplet = parseDimensionTriplet(val, name);
              if (triplet && !detail.dimensions.length_cm) {
                detail.dimensions = { ...triplet, ...detail.dimensions };
              }
            }
            if (lowerName.includes("страна-изготовитель") || lowerName.includes("страна производства")) {
              detail.attributes[name] = val;
            }
          }
        }
      }

      if (lowerKey.includes("webcurrentseller") || lowerKey.includes("seller")) {
        const name = cleanSpaces(state.name || state.seller?.name || state.title || "");
        if (name && !detail.sellerName) detail.sellerName = name;
        const sellerStrings = collectStrings(state);
        originTextParts.push(...sellerStrings);
      }

      if (lowerKey.includes("webotheroffers") || lowerKey.includes("bestseller") || lowerKey.includes("othersellers")) {
        const text = collectStrings(state).join(" ");
        const sellerCountMatch = text.match(/(\d+)\s*(?:продав|предложен|маг)/i);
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
      .filter((t) => /(доставк|рубеж|кита|завтра|сегодня|послезавтра|пошлин|тамож|янв|фев|мар|апр|ма[йя]|июн|июл|авг|сен|окт|ноя|дек|\d+\s*дн)/i.test(t))
      .slice(0, 3)
      .join(" · ");

    if (!detail.title && detail.images.length === 0 && detail.priceRub === null) {
      return null;
    }
    return detail;
  }

  function mergeProductData(base, incoming) {
    if (!base) return { ...incoming };
    if (!incoming) return { ...base };
    const incomingImgs = Array.isArray(incoming.images) ? incoming.images : [];
    const baseImgs = Array.isArray(base.images) ? base.images : [];
    // 详情页图集完整时优先作为权威图集，避免把列表页裁剪缩略图重复拼入图片池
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

    return {
      ...base,
      ...incoming,
      sku: incoming.sku || base.sku || "",
      url: incoming.url || base.url || "",
      title:
        incoming.title && !incoming.title.startsWith("Ozon 商品 ")
          ? incoming.title
          : base.title || incoming.title || "",
      priceRub: incoming.priceRub ?? base.priceRub ?? null,
      originalPriceRub: incoming.originalPriceRub ?? base.originalPriceRub ?? null,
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

  function parseCardFromDom(cardElement, options = {}) {
    if (!cardElement) return null;
    const links = Array.from(cardElement.querySelectorAll('a[href*="/product/"]'));
    if (!links.length) return null;

    const primaryHref = links[0].getAttribute("href") || "";
    const sku = extractSkuFromUrl(primaryHref);
    if (!sku) return null;

    const url = canonicalProductUrl(primaryHref, options.origin || "https://www.ozon.ru");
    const fullText = cleanSpaces(cardElement.innerText || cardElement.textContent || "");

    // 标题优先取长度合理、非纯价格的链接文案或图片 alt
    let title = "";
    for (const anchor of links) {
      const text = cleanSpaces(anchor.textContent || "");
      if (text.length >= 6 && !/^\d[\d\s]*₽/.test(text) && !/^в корзину$/i.test(text)) {
        if (text.length > title.length) title = text;
      }
    }
    const imgs = Array.from(cardElement.querySelectorAll("img"));
    const images = [];
    for (const img of imgs) {
      const src = img.getAttribute("src") || img.getAttribute("data-src") || "";
      const upgraded = upgradeImageUrl(src);
      if (upgraded && isValidProductImage(upgraded) && !images.includes(upgraded)) {
        images.push(upgraded);
      }
      if (!title) {
        const alt = cleanSpaces(img.getAttribute("alt") || "");
        if (alt.length >= 6) title = alt;
      }
    }

    const prices = parseRubPricesFromText(fullText);
    const priceRub = prices.length ? prices[0] : null;
    const originalPriceRub = prices.length > 1 && prices[1] > prices[0] ? prices[1] : null;
    const rating = parseRating(fullText);
    const reviewsCount = parseReviewsCount(fullText);
    const originInfo = classifyOrigin(fullText, {
      pageIsGlobal: options.pageIsGlobal,
      nowDate: options.nowDate,
    });
    const isAd =
      /[?&](?:advert|adv_|from_ad)=/i.test(primaryHref) ||
      /\bреклама\b|\bпродвижение\b/i.test(fullText);

    return {
      sku,
      url,
      rawLink: primaryHref,
      title: title || `Ozon 商品 ${sku}`,
      priceRub,
      originalPriceRub,
      currency: "RUB",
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

  function buildErpSnapshot(product, rubCnyRate = 0) {
    const attributes = { ...(product.attributes || {}) };
    if (product.sku) attributes["Ozon SKU"] = String(product.sku);
    if (product.originLabel && product.originLabel !== "未明确") {
      attributes["发货地"] = product.originReason
        ? `${product.originLabel} (${product.originReason})`
        : product.originLabel;
    }
    if (product.deliveryDays !== null && product.deliveryDays !== undefined) {
      attributes["预计送达天数"] = String(product.deliveryDays);
    }
    if (product.rating !== null && product.rating !== undefined) {
      attributes["Ozon 评分"] = String(product.rating);
    }
    if (product.reviewsCount !== null && product.reviewsCount !== undefined) {
      attributes["Ozon 评论数"] = String(product.reviewsCount);
    }
    if (product.sellerName) {
      attributes["Ozon 卖家"] = product.sellerName;
    }
    if (product.otherSellersCount !== null && product.otherSellersCount !== undefined) {
      attributes["跟卖/其他卖家数"] = String(product.otherSellersCount);
    }
    if (product.priceRub && rubCnyRate > 0) {
      attributes["折合人民币参考价"] = `¥${(product.priceRub / rubCnyRate).toFixed(2)}`;
    }

    const images = [];
    for (const rawImg of [product.mainImage, ...(product.images || [])]) {
      const upgraded = upgradeImageUrl(rawImg);
      if (upgraded && !images.includes(upgraded)) images.push(upgraded);
    }

    return {
      source_url: canonicalProductUrl(product.url),
      platform: "ozon",
      title: cleanSpaces(product.title || `Ozon 商品 ${product.sku || ""}`),
      price: product.priceRub !== null && product.priceRub !== undefined ? String(product.priceRub) : "",
      original_price: product.originalPriceRub ? String(product.originalPriceRub) : "",
      currency: product.currency || "RUB",
      sku: String(product.sku || extractSkuFromUrl(product.url) || ""),
      brand: String(product.brand || ""),
      model: String(product.model || ""),
      material: String(product.material || ""),
      weight_kg: String(product.weight_kg || ""),
      dimensions: product.dimensions || {},
      images,
      attributes,
      claim_platforms: [],
    };
  }

  const api = {
    cleanSpaces,
    extractSkuFromUrl,
    canonicalProductUrl,
    upgradeImageUrl,
    isValidProductImage,
    parseNumber,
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
    buildErpSnapshot,
  };

  globalScope.ChampionOzonParser = api;
  if (typeof module !== "undefined" && module.exports) {
    module.exports = api;
  }
})(typeof globalThis !== "undefined" ? globalThis : window);
