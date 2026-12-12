/* 1688 页面解析与快照诊断工具（对齐后端 erp_shared/source_parser.py 与 source_sites.py）。 */
(function initAlibaba1688Parser(globalScope) {
  const DETAIL_HTML_ALLOWED_HOSTS = new Set(["itemcdn.tmall.com", "desc.alicdn.com"]);
  const LOGIN_HOSTS = new Set(["login.1688.com", "login.taobao.com", "passport.alibaba.com"]);
  const SKIP_PANEL_HOST_RE = /^(?:login|passport|slide|captcha|sec)\./i;
  const VERIFY_MARKERS = [
    "安全验证",
    "slide.1688.com",
    "请验证身份",
    "验证码",
    "captcha",
    "verify",
    "security verification",
    "滑块",
    "/_____tmd_____/punish",
  ];
  const LOGIN_TEXT_MARKERS = ["帐号密码登录", "账号密码登录", "短信登录", "请登录后继续"];
  const FRAME_ALLOWED_DOMAIN_RE = /(^|\.)(1688|taobao|alibaba|tmall|alicdn|alipay)\.com$/i;

  function cleanSpaces(text) {
    return String(text || "").replace(/[\u00a0\u2007\u2008\u2009\u200a\u202f\s]+/g, " ").trim();
  }

  function is1688Host(hostname) {
    const host = String(hostname || "").trim().toLowerCase().replace(/\.+$/, "");
    return host === "1688.com" || host.endsWith(".1688.com");
  }

  function is1688Url(url) {
    try {
      const parsed = new URL(String(url || "").trim());
      if (parsed.protocol !== "http:" && parsed.protocol !== "https:") return false;
      return is1688Host(parsed.hostname);
    } catch {
      return false;
    }
  }

  function shouldSkip1688Panel(url) {
    try {
      const parsed = new URL(String(url || "").trim());
      if (!is1688Host(parsed.hostname)) return true;
      if (LOGIN_HOSTS.has(parsed.hostname.toLowerCase())) return true;
      if (SKIP_PANEL_HOST_RE.test(parsed.hostname)) return true;
      if (/\/_____tmd_____\/punish/i.test(parsed.pathname)) return true;
      return false;
    } catch {
      return true;
    }
  }

  function extract1688OfferId(rawValue) {
    const text = String(rawValue || "").trim();
    if (!text) return "";
    if (/^\d{6,}$/.test(text)) return text;

    const pathMatch = text.match(/\/offer\/(\d{6,})\.html(?:[/?#]|$)/i);
    if (pathMatch) return pathMatch[1];

    const queryMatch = text.match(
      /[?&](?:offerId|offer_id|productId|product_id|itemId|item_id|object_id)=(\d{6,})(?:[&#]|$)/i
    );
    if (queryMatch) return queryMatch[1];

    const attrMatch = text.match(/(?:^|[;,&\s"'])(?:offerId|offer_id)[:=](\d{6,})(?:$|[;,&\s"'])/i);
    if (attrMatch) return attrMatch[1];

    return "";
  }

  function canonical1688OfferUrl(rawValue) {
    const offerId = extract1688OfferId(rawValue);
    return offerId ? `https://detail.1688.com/offer/${offerId}.html` : "";
  }

  function is1688DetailPage(url) {
    try {
      const parsed = new URL(String(url || "").trim());
      if (!is1688Host(parsed.hostname)) return false;
      return /^\/offer\/\d{6,}\.html$/i.test(parsed.pathname);
    } catch {
      return false;
    }
  }

  function normalizeImageUrl(rawUrl, pageUrl = "https://detail.1688.com/") {
    const text = String(rawUrl || "").replace(/\\\//g, "/").trim();
    if (!text) return "";
    try {
      const resolved = text.startsWith("//")
        ? `https:${text}`
        : new URL(text, pageUrl).toString();
      const parsed = new URL(resolved);
      if (parsed.protocol !== "http:" && parsed.protocol !== "https:") return "";
      return resolved;
    } catch {
      return "";
    }
  }

  function validated1688DetailUrl(rawUrl) {
    const raw = String(rawUrl || "").replace(/\\\//g, "/").trim();
    if (!raw) return "";
    try {
      const candidate = raw.startsWith("//") ? `https:${raw}` : raw;
      const parsed = new URL(candidate);
      if (parsed.protocol !== "http:" && parsed.protocol !== "https:") return "";
      if (!DETAIL_HTML_ALLOWED_HOSTS.has(parsed.hostname.toLowerCase())) return "";
      if (parsed.username || parsed.password) return "";
      if (parsed.port && parsed.port !== "80" && parsed.port !== "443") return "";
      parsed.protocol = "https:";
      return parsed.toString();
    } catch {
      return "";
    }
  }

  function extractBalancedJsonAfter(text, marker) {
    const source = String(text || "");
    const markerIndex = source.indexOf(marker);
    if (markerIndex < 0) return "";
    const start = source.indexOf("{", markerIndex + marker.length);
    if (start < 0) return "";
    let depth = 0;
    let inString = false;
    let quote = "";
    let escaped = false;
    for (let i = start; i < source.length; i += 1) {
      const ch = source[i];
      if (inString) {
        if (escaped) {
          escaped = false;
        } else if (ch === "\\") {
          escaped = true;
        } else if (ch === quote) {
          inString = false;
        }
        continue;
      }
      if (ch === '"' || ch === "'") {
        inString = true;
        quote = ch;
        continue;
      }
      if (ch === "{") {
        depth += 1;
      } else if (ch === "}") {
        depth -= 1;
        if (depth === 0) {
          return source.slice(start, i + 1);
        }
      }
    }
    return "";
  }

  function jsonObjectAfter(text, marker) {
    const raw = extractBalancedJsonAfter(text, marker);
    if (!raw) return {};
    try {
      const parsed = JSON.parse(raw);
      return parsed && typeof parsed === "object" && !Array.isArray(parsed) ? parsed : {};
    } catch {
      return {};
    }
  }

  function has1688SignedInBuyer(html) {
    const source = String(html || "");
    const match = source.match(/"buyerModel"\s*:\s*\{/);
    if (!match || match.index === undefined) return false;
    const raw = extractBalancedJsonAfter(source.slice(match.index), '"buyerModel"');
    if (!raw) return false;
    try {
      const buyer = JSON.parse(raw);
      if (!buyer || typeof buyer !== "object") return false;
      return /^[1-9][0-9]*$/.test(String(buyer.userId || ""));
    } catch {
      return false;
    }
  }

  function stripHtmlTags(html) {
    return cleanSpaces(
      String(html || "")
        .replace(/<script[\s\S]*?<\/script>/gi, " ")
        .replace(/<style[\s\S]*?<\/style>/gi, " ")
        .replace(/<[^>]+>/g, " ")
    );
  }

  function containsAny(markers, ...parts) {
    const combined = parts.map((p) => String(p || "")).join("\n").toLowerCase();
    return markers.some((marker) => combined.includes(marker.toLowerCase()));
  }

  function detect1688PageIssue({
    url = "",
    expectedUrl = "",
    html = "",
    text = "",
    title = "",
    frameReason = "",
  } = {}) {
    const cleanFrame = String(frameReason || "").trim().toUpperCase();
    if (["LOGIN", "CAPTCHA", "SLIDER", "SECURITY", "ROBOT"].includes(cleanFrame)) {
      return cleanFrame;
    }
    let hostname = "";
    try {
      hostname = new URL(url).hostname.toLowerCase();
    } catch {}
    const bodyText = text || stripHtmlTags(html);
    const isLogin =
      LOGIN_HOSTS.has(hostname) ||
      containsAny(["登录"], title) ||
      containsAny(LOGIN_TEXT_MARKERS, bodyText);
    if (isLogin) return "LOGIN";
    if (containsAny(["滑块", "slider"], text)) return "SLIDER";
    if (containsAny(VERIFY_MARKERS, url, title, bodyText)) return "CAPTCHA";
    const expectedOffer = extract1688OfferId(expectedUrl);
    const actualOffer = extract1688OfferId(url);
    if (expectedOffer && actualOffer && expectedOffer !== actualOffer) {
      return "REDIRECTED";
    }
    if (expectedOffer && !actualOffer && url) {
      return "REDIRECTED";
    }
    if (actualOffer && !has1688SignedInBuyer(html)) {
      return "LOGIN";
    }
    return "";
  }

  function hasValid1688DetailPayload(payload) {
    const content = String(payload || "").trim();
    if (!content) return false;
    if (content.startsWith("<")) return true;
    const start = content.indexOf("{");
    if (start < 0) return false;
    const raw = extractBalancedJsonAfter(` ${content.slice(start)}`, " ");
    const candidate = raw || content.slice(start);
    try {
      const parsed = JSON.parse(candidate);
      return Boolean(parsed && typeof parsed === "object" && typeof parsed.content === "string");
    } catch {
      return false;
    }
  }

  function formatCompactNumber(num) {
    if (!Number.isFinite(num)) return "";
    return String(Number(num.toFixed(4)));
  }

  function extract1688ContextPreview(html, fallbackUrl = "", fallbackTitle = "") {
    const source = String(html || "");
    const dataJson = jsonObjectAfter(source, '"dataJson":');
    const cpv = jsonObjectAfter(source, '"CpvEnhance":');
    const pieceWeightScale = jsonObjectAfter(source, '"pieceWeightScale":');
    const gallery = jsonObjectAfter(source, '"gallery":');
    const description = jsonObjectAfter(source, '"description":');

    const tempModel = dataJson.tempModel && typeof dataJson.tempModel === "object" ? dataJson.tempModel : {};
    const offerBase = dataJson.offerBaseInfo && typeof dataJson.offerBaseInfo === "object" ? dataJson.offerBaseInfo : {};
    const galleryFields = gallery.fields && typeof gallery.fields === "object" ? gallery.fields : {};
    const descriptionFields = description.fields && typeof description.fields === "object" ? description.fields : {};

    const offerId = String(
      offerBase.offerId || tempModel.offerId || extract1688OfferId(fallbackUrl) || ""
    ).replace(/\D/g, "");
    const canonicalUrl = offerId ? `https://detail.1688.com/offer/${offerId}.html` : fallbackUrl;

    const rawTitle = cleanSpaces(
      galleryFields.subject ||
        tempModel.offerTitle ||
        String(fallbackTitle || "").replace(/\s*-\s*阿里巴巴\s*$/, "")
    );

    const skuModel = dataJson.skuModel && typeof dataJson.skuModel === "object" ? dataJson.skuModel : {};
    const skuProps = Array.isArray(skuModel.skuProps) ? skuModel.skuProps : [];
    const skuPropNames = skuProps
      .map((item) => cleanSpaces(item?.prop || ""))
      .filter(Boolean);

    const skuInfoMap =
      skuModel.skuInfoMap && typeof skuModel.skuInfoMap === "object" && Object.keys(skuModel.skuInfoMap).length
        ? skuModel.skuInfoMap
        : skuModel.skuInfoMapOriginal && typeof skuModel.skuInfoMapOriginal === "object"
          ? skuModel.skuInfoMapOriginal
          : {};
    const skuEntries = Object.values(skuInfoMap).filter((item) => item && typeof item === "object");

    const prices = [];
    for (const item of skuEntries) {
      for (const key of ["discountPrice", "price"]) {
        const num = Number(String(item[key] ?? "").replace(/,/g, "").trim());
        if (Number.isFinite(num) && num > 0) prices.push(num);
      }
    }
    const price = prices.length ? formatCompactNumber(Math.min(...prices)) : "";

    let attributeCount = 0;
    const seenAttrKeys = new Set();
    for (const listKey of ["decisionCpv", "normalCpv", "featureAttributes", "attributes"]) {
      const list = cpv[listKey];
      if (!Array.isArray(list)) continue;
      for (const item of list) {
        if (!item || typeof item !== "object") continue;
        const key = cleanSpaces(item.name || item.key || "");
        const val = item.value ?? item.values ?? item.decisionValues;
        if (key && val !== undefined && val !== null && String(val).trim() !== "" && !seenAttrKeys.has(key)) {
          seenAttrKeys.add(key);
          attributeCount += 1;
        }
      }
    }

    const packRows = Array.isArray(pieceWeightScale.pieceWeightScaleInfo)
      ? pieceWeightScale.pieceWeightScaleInfo
      : [];
    let weightKg = "";
    let dimensionsText = "";
    for (const row of packRows) {
      if (!row || typeof row !== "object") continue;
      const w = Number(row.weight || 0);
      if (Number.isFinite(w) && w > 0 && !weightKg) {
        weightKg = formatCompactNumber(w / 1000);
      }
      const dims = ["length", "width", "height"]
        .map((k) => Number(row[k] || 0))
        .filter((n) => Number.isFinite(n) && n > 0)
        .map(formatCompactNumber);
      if (dims.length === 3 && !dimensionsText) {
        dimensionsText = `${dims.join("×")} cm`;
      }
      if (weightKg && dimensionsText) break;
    }

    const rawImages = Array.isArray(galleryFields.mainImage)
      ? galleryFields.mainImage
      : Array.isArray(galleryFields.offerImgList)
        ? galleryFields.offerImgList
        : [];
    const mainImages = [];
    for (const item of rawImages) {
      const normalized = normalizeImageUrl(item, canonicalUrl || "https://detail.1688.com/");
      if (normalized && !mainImages.includes(normalized)) {
        mainImages.push(normalized);
      }
    }

    const detailUrl = validated1688DetailUrl(descriptionFields.detailUrl || "");
    const signedInBuyer = has1688SignedInBuyer(source);

    return {
      offerId,
      canonicalUrl,
      title: rawTitle || (offerId ? `1688 商品 ${offerId}` : "1688 商品"),
      price,
      currency: "CNY",
      skuCount: skuEntries.length,
      skuPropNames,
      mainImages,
      mainImage: mainImages[0] || "",
      attributeCount,
      weightKg,
      dimensionsText,
      detailUrl,
      signedInBuyer,
    };
  }

  function detectVerificationFrameInDom(doc = globalScope.document) {
    if (!doc || typeof doc.querySelectorAll !== "function") return "";
    const view = doc.defaultView || globalScope;
    const winW = Number(view?.innerWidth || 0);
    const winH = Number(view?.innerHeight || 0);
    for (const frame of doc.querySelectorAll("iframe[src]")) {
      const rect = frame.getBoundingClientRect();
      if (rect.width < 80 || rect.height < 40) continue;
      if (rect.right <= 0 || rect.bottom <= 0) continue;
      if (winW > 0 && rect.left >= winW) continue;
      if (winH > 0 && rect.top >= winH) continue;
      if (typeof frame.checkVisibility === "function") {
        try {
          if (!frame.checkVisibility({ opacityProperty: true, visibilityProperty: true })) continue;
        } catch {}
      }
      let parsed;
      try {
        parsed = new URL(frame.src);
      } catch {
        continue;
      }
      if (!FRAME_ALLOWED_DOMAIN_RE.test(parsed.hostname)) continue;
      if (/^(?:login|passport)\./i.test(parsed.hostname)) return "LOGIN";
      if (
        /^(?:slide|captcha)\./i.test(parsed.hostname) ||
        /captcha|_____tmd_____|\/(?:punish|verify)(?:[/.]|$)/i.test(parsed.pathname)
      ) {
        return "CAPTCHA";
      }
    }
    return "";
  }

  function extractOfferIdFromElement(el) {
    if (!el || typeof el.getAttribute !== "function") return "";
    const attrNames = ["href", "data-offer-id", "data-offerid", "offer-id", "data-renderkey", "data-aplus-report", "data-spm-anchor-id"];
    for (const name of attrNames) {
      const val = el.getAttribute(name);
      if (!val) continue;
      if (name === "data-offer-id" || name === "data-offerid" || name === "offer-id") {
        const digits = String(val).replace(/\D/g, "");
        if (digits.length >= 6) return digits;
      } else if (name === "data-renderkey") {
        // 新版 air.1688.com 图搜卡片格式：1_0_normal_b2b-222082814279275a2c_1043791954056
        const rkMatch = String(val).match(/_(\d{6,})$/);
        if (rkMatch) return rkMatch[1];
      } else {
        const id = extract1688OfferId(val);
        if (id) return id;
      }
    }
    return "";
  }

  function build1688TitleSearchUrl(keyword) {
    const clean = cleanSpaces(keyword);
    if (!clean) return "https://www.1688.com/";
    return `https://s.1688.com/selloffer/offer_search.htm?keywords=${encodeURIComponent(clean)}&charset=utf8`;
  }

  function build1688ImageSearchUrl() {
    // 直接打开 1688 新版 PC 图搜落地页（减少 s.1688.com/youyuan 的 302 跳转）；
    // 由 1688-content.js 优先经页面原生 mtop 上传 Base64 换取 imageId 后直跳结果页，失败时兜底注入上传控件并自动点击确认搜索按钮。
    return "https://air.1688.com/kapp/1688-search/pc-image-search/?tab=imageSearch";
  }

  function build1688ImageSearchResultUrl(imageId, currentUrl = "") {
    const cleanId = String(imageId || "").trim();
    if (!/^[A-Za-z0-9._-]{4,128}$/.test(cleanId)) return "";
    let host = "air.1688.com";
    try {
      const parsed = new URL(String(currentUrl || "").trim());
      if (parsed.hostname.toLowerCase() === "pre-air.1688.com") {
        host = "pre-air.1688.com";
      }
    } catch {}
    const encoded = encodeURIComponent(cleanId);
    return `https://${host}/kapp/1688-search/pc-image-search/?tab=imageSearch&imageId=${encoded}&imageIdList=${encoded}`;
  }

  function is1688ImageSearchPage(url) {
    try {
      const parsed = new URL(String(url || "").trim());
      if (!is1688Host(parsed.hostname)) return false;
      if (/\/kapp\/1688-search\/pc-image-search(?:\/|$)/i.test(parsed.pathname)) return true;
      if (/\/youyuan\/index\.html?$/i.test(parsed.pathname)) return true;
      if (/\/selloffer\/similar_search\.html?$/i.test(parsed.pathname)) return true;
      return parsed.searchParams.get("tab") === "imageSearch";
    } catch {
      return false;
    }
  }

  function has1688ImageSearchResultId(url) {
    try {
      const parsed = new URL(String(url || "").trim());
      return Boolean(
        String(parsed.searchParams.get("imageId") || "").trim() ||
        String(parsed.searchParams.get("imageIdList") || "").trim()
      );
    } catch {
      return false;
    }
  }

  function scoreImageSearchFileInput(meta) {
    if (!meta || meta.disabled) return -1000;
    let score = 0;
    const accept = String(meta.accept || "").toLowerCase();
    const context = String(meta.contextText || "").toLowerCase();
    const attrs = String(meta.attrText || "").toLowerCase();

    if (accept) {
      if (/(?:image\/|\.(?:jpg|jpeg|png|webp|bmp))/i.test(accept)) score += 12;
      else if (/(?:video\/|audio\/|\.pdf|\.csv|\.xlsx?|\.zip)/i.test(accept)) score -= 80;
    } else {
      score += 4;
    }
    if (/(?:img-search-upload|image-file-reader-wrapper)/.test(attrs)) score += 25;
    if (/(?:上传图片|多选|拖拽图片|拖到此处)/.test(context)) score += 35;
    if (/(?:以图搜款|以图搜货|搜同款|图搜)/.test(context)) score += 22;
    if (/(?:image|img|pic|photo|search|upload|youyuan)/.test(attrs)) score += 8;
    if (/(?:头像|avatar|反馈|feedback|举报|资质|发票)/.test(context)) score -= 120;
    if (meta.multiple) score += 6;
    if (meta.visibleContainer) score += 5;
    return score;
  }

  function rankImageSearchFileInputs(candidates) {
    if (!Array.isArray(candidates)) return [];
    return candidates
      .map((item, index) => ({
        item,
        index,
        score: scoreImageSearchFileInput(item),
      }))
      .filter((entry) => entry.score >= 0)
      .sort((a, b) => (b.score !== a.score ? b.score - a.score : a.index - b.index))
      .map((entry) => entry.item);
  }

  const api = {
    DETAIL_HTML_ALLOWED_HOSTS,
    cleanSpaces,
    is1688Host,
    is1688Url,
    shouldSkip1688Panel,
    extract1688OfferId,
    canonical1688OfferUrl,
    is1688DetailPage,
    normalizeImageUrl,
    validated1688DetailUrl,
    extractBalancedJsonAfter,
    jsonObjectAfter,
    has1688SignedInBuyer,
    detect1688PageIssue,
    hasValid1688DetailPayload,
    extract1688ContextPreview,
    detectVerificationFrameInDom,
    extractOfferIdFromElement,
    build1688TitleSearchUrl,
    build1688ImageSearchUrl,
    build1688ImageSearchResultUrl,
    is1688ImageSearchPage,
    has1688ImageSearchResultId,
    scoreImageSearchFileInput,
    rankImageSearchFileInputs,
  };

  globalScope.Champion1688Parser = api;
  if (typeof module !== "undefined" && module.exports) {
    module.exports = api;
  }
})(typeof globalThis !== "undefined" ? globalThis : window);
