/* gongluErp · Ozon 选品助手页面主控与悬浮 UI（Shadow DOM 隔离样式） */
(() => {
  if (window.__CHAMPION_OZON_CONTENT_LOADED__) return;
  window.__CHAMPION_OZON_CONTENT_LOADED__ = true;

  const Parser = window.ChampionOzonParser;
  const Filters = window.ChampionOzonFilters;
  const FILTER_STORAGE_KEY = "championOzonPanelFilters";
  const COLLAPSED_STORAGE_KEY = "championOzonPanelCollapsed";
  const MESSAGE_TYPE = "CHAMPION_OZON_API_DATA";
  const LOGO_URL = chrome.runtime.getURL("icons/icon48.png");

  const state = {
    connectionMode: "desktop",
    erpConnected: false,
    erpPaired: false,
    erpAuthenticated: false,
    desktopAppName: "gongluErp",
    desktopPort: 0,
    erpBaseUrl: "http://127.0.0.1:5050",
    erpUser: null,
    rubCnyRate: 12.5,
    rateSource: "fallback",
    fetchDetailOnImport: true,
    importedSkus: new Set(),
    importedUrls: new Set(),
    filters: { ...Filters.DEFAULT_FILTERS },
    collapsed: false,
    apiProductsBySku: new Map(),
    cardRecords: new Map(), // sku -> { el, product, matched, reasons }
    selectedSkus: new Set(), // 仅用户手动勾选
    importingSkus: new Set(),
    batchRunning: false,
    batchProgress: "",
    detailProduct: null,
    currentUrl: window.location.href,
    scanTimer: null,
    toastTimer: null,
  };

  let hostEl = null;
  let shadowRoot = null;

  function isProductDetailPage(url = window.location.href) {
    try {
      const parsed = new URL(url);
      return /^\/product\/.+/i.test(parsed.pathname);
    } catch {
      return false;
    }
  }

  function sendBackground(message) {
    return new Promise((resolve) => {
      try {
        chrome.runtime.sendMessage(message, (response) => {
          if (chrome.runtime.lastError) {
            resolve({ ok: false, error: chrome.runtime.lastError.message });
            return;
          }
          resolve(response || { ok: false, error: "无响应" });
        });
      } catch (err) {
        resolve({ ok: false, error: err?.message || "扩展通信失败" });
      }
    });
  }

  function showToast(text, kind = "info") {
    if (!shadowRoot) return;
    const toast = shadowRoot.getElementById("ce-toast");
    if (!toast) return;
    toast.textContent = text;
    toast.className = `ce-toast show ${kind}`;
    if (state.toastTimer) clearTimeout(state.toastTimer);
    state.toastTimer = setTimeout(() => {
      toast.className = "ce-toast";
    }, 3600);
  }

  async function loadPersistedUiState() {
    try {
      const stored = await chrome.storage.local.get([FILTER_STORAGE_KEY, COLLAPSED_STORAGE_KEY]);
      if (stored[FILTER_STORAGE_KEY] && typeof stored[FILTER_STORAGE_KEY] === "object") {
        state.filters = { ...Filters.DEFAULT_FILTERS, ...stored[FILTER_STORAGE_KEY] };
      }
      if (typeof stored[COLLAPSED_STORAGE_KEY] === "boolean") {
        state.collapsed = stored[COLLAPSED_STORAGE_KEY];
      }
    } catch {}
  }

  async function persistFilters() {
    try {
      await chrome.storage.local.set({ [FILTER_STORAGE_KEY]: state.filters });
    } catch {}
  }

  async function persistCollapsed() {
    try {
      await chrome.storage.local.set({ [COLLAPSED_STORAGE_KEY]: state.collapsed });
    } catch {}
  }

  async function syncErpContext(forceRefresh = false) {
    const res = await sendBackground({ action: "GET_CONTEXT", forceRefresh });
    if (!res || !res.ok) return;
    state.connectionMode = res.mode || res.settings?.connectionMode || "desktop";
    state.erpBaseUrl = res.settings?.erpBaseUrl || state.erpBaseUrl;
    state.fetchDetailOnImport = res.settings?.fetchDetailOnImport !== false;
    state.erpConnected = Boolean(res.session?.reachable);
    state.erpPaired = res.session?.paired !== false;
    state.erpAuthenticated = Boolean(res.session?.authenticated);
    state.desktopAppName = res.desktop?.appName || "gongluErp";
    state.desktopPort = Number(res.desktop?.port || 0);
    state.erpUser = res.session?.user || null;
    if (Number(res.rate?.rubCnyRate) > 0) {
      state.rubCnyRate = Number(res.rate.rubCnyRate);
      state.rateSource = res.rate.source || "fallback";
    }
    if (res.imported?.ok) {
      state.importedSkus = new Set((res.imported.skus || []).map(String));
      state.importedUrls = new Set((res.imported.urls || []).map(String));
    }
    renderPanelHeaderAndStats();
    refreshAllCardBadges();
    if (isProductDetailPage()) renderDetailSection();
  }

  function ingestWidgetStates(widgetStates, sourceUrl = "") {
    if (!widgetStates || typeof widgetStates !== "object") return;
    const pageIsGlobal = Filters.isGlobalContextUrl(window.location.href);
    const catalogItems = Parser.parseCatalogWidgetStates(widgetStates, {
      origin: window.location.origin,
      pageIsGlobal,
    });
    for (const [sku, item] of catalogItems.entries()) {
      const prev = state.apiProductsBySku.get(sku);
      state.apiProductsBySku.set(sku, prev ? Parser.mergeProductData(prev, item) : item);
    }

    if (isProductDetailPage()) {
      const sku = Parser.extractSkuFromUrl(window.location.href);
      const detail = Parser.parseDetailWidgetStates(widgetStates, {
        sku,
        url: window.location.href,
        origin: window.location.origin,
        pageIsGlobal,
      });
      if (detail) {
        const existing = state.detailProduct && state.detailProduct.sku === sku ? state.detailProduct : null;
        state.detailProduct = Parser.mergeProductData(existing, detail);
        renderDetailSection();
      }
    }
    if (catalogItems.size > 0 || sourceUrl) {
      scheduleScan();
    }
  }

  window.addEventListener("message", (event) => {
    if (event.source !== window || event.origin !== window.location.origin) return;
    const msg = event.data;
    if (!msg || msg.type !== MESSAGE_TYPE || !msg.payload) return;
    ingestWidgetStates(msg.payload.widgetStates, msg.url);
  });

  function ingestInitialSsrStates() {
    const ssrStates = Parser.extractSsrWidgetStates(document);
    if (Object.keys(ssrStates).length > 0) {
      ingestWidgetStates(ssrStates, window.location.href);
    }
  }

  function findProductCardContainer(link) {
    let node = link.parentElement;
    let best = null;
    for (let depth = 0; depth < 9 && node && node !== document.body; depth += 1) {
      const tag = node.tagName;
      if (tag === "HEADER" || tag === "FOOTER" || tag === "NAV" || tag === "MAIN") break;
      const productLinks = node.querySelectorAll('a[href*="/product/"]');
      const skus = new Set();
      for (const a of productLinks) {
        const sku = Parser.extractSkuFromUrl(a.getAttribute("href") || "");
        if (sku) skus.add(sku);
        if (skus.size > 1) break;
      }
      if (skus.size > 1) break;
      const hasImg = Boolean(node.querySelector("img"));
      if (skus.size === 1 && hasImg) {
        const rect = node.getBoundingClientRect();
        if (rect.width >= 130 && rect.height >= 160 && rect.width <= 1100) {
          best = node;
        }
      }
      node = node.parentElement;
    }
    return best;
  }

  function discoverCatalogCards() {
    const anchors = document.querySelectorAll('a[href*="/product/"]');
    const seenEl = new Set();
    const bySku = new Map();
    for (const anchor of anchors) {
      if (anchor.closest("header, footer, nav, [data-champion-ozon-host]")) continue;
      const sku = Parser.extractSkuFromUrl(anchor.getAttribute("href") || "");
      if (!sku) continue;
      const container = findProductCardContainer(anchor);
      if (!container || seenEl.has(container)) continue;
      seenEl.add(container);
      if (!bySku.has(sku)) {
        bySku.set(sku, container);
      }
    }
    return bySku;
  }

  function isProductImported(product) {
    if (!product) return false;
    if (product.sku && state.importedSkus.has(String(product.sku))) return true;
    const identity = Parser.canonicalProductUrl(product.url || "").replace(/\/+$/, "");
    return Boolean(identity && state.importedUrls.has(identity));
  }

  function buildDetailProductFromDomFallback() {
    const sku = Parser.extractSkuFromUrl(window.location.href);
    const h1 = document.querySelector("h1");
    const title = Parser.cleanSpaces(h1 ? h1.textContent : document.title.replace(/\s*[—|-]\s*купить.*$/i, ""));
    const mainEl = document.querySelector("main") || document.body;
    const text = Parser.cleanSpaces(mainEl ? mainEl.innerText.slice(0, 6000) : "");
    const prices = Parser.parseRubPricesFromText(text);
    const imgs = [];
    for (const img of document.querySelectorAll('img[src*="ozone.ru"], img[src*="ozon.ru"]')) {
      const rect = img.getBoundingClientRect();
      if (rect.width < 120 || rect.height < 120) continue;
      const upgraded = Parser.upgradeImageUrl(img.getAttribute("src") || "");
      if (upgraded && Parser.isValidProductImage(upgraded) && !imgs.includes(upgraded)) {
        imgs.push(upgraded);
      }
      if (imgs.length >= 12) break;
    }
    const originInfo = Parser.classifyOrigin(text, {
      pageIsGlobal: Filters.isGlobalContextUrl(window.location.href),
    });
    const otherSellersMatch = text.match(/(\d+)\s*(?:продав|предложен)/i);
    return {
      sku,
      url: Parser.canonicalProductUrl(window.location.href),
      title: title || `Ozon 商品 ${sku}`,
      priceRub: prices[0] || null,
      originalPriceRub: prices[1] && prices[1] > prices[0] ? prices[1] : null,
      currency: "RUB",
      rating: Parser.parseRating(text),
      reviewsCount: Parser.parseReviewsCount(text),
      origin: originInfo.origin,
      originLabel: originInfo.originLabel,
      originReason: originInfo.originReason,
      deliveryDays: originInfo.deliveryDays,
      deliveryText: originInfo.originReason,
      images: imgs,
      mainImage: imgs[0] || "",
      otherSellersCount: otherSellersMatch ? Number(otherSellersMatch[1]) : null,
      source: "dom_detail",
    };
  }

  async function fetchProductDetailInBrowser(product) {
    if (!product?.url) return product;
    try {
      const parsed = new URL(product.url, window.location.origin);
      const apiUrl = `${window.location.origin}/api/entrypoint-api.bx/page/json/v2?url=${encodeURIComponent(parsed.pathname)}`;
      const response = await fetch(apiUrl, { credentials: "include" });
      if (!response.ok) return product;
      const json = await response.json();
      if (!json || !json.widgetStates) return product;
      const detail = Parser.parseDetailWidgetStates(json.widgetStates, {
        sku: product.sku,
        url: product.url,
        origin: window.location.origin,
        pageIsGlobal: product.origin === "china_global",
      });
      return detail ? Parser.mergeProductData(product, detail) : product;
    } catch {
      return product;
    }
  }

  async function handleImageSearch1688(product) {
    const imgUrl = product?.mainImage || (product?.images && product.images[0]) || "";
    if (!imgUrl) {
      showToast("未找到商品主图，无法图搜", "warn");
      return;
    }
    showToast("正在打开 1688 图搜并尝试复制主图...", "info");
    try {
      const fetched = await sendBackground({ action: "FETCH_IMAGE_BASE64", imageUrl: imgUrl });
      if (fetched?.ok && fetched.base64 && navigator.clipboard && window.ClipboardItem) {
        const binary = atob(fetched.base64);
        const bytes = new Uint8Array(binary.length);
        for (let i = 0; i < binary.length; i += 1) bytes[i] = binary.charCodeAt(i);
        const blob = new Blob([bytes], { type: fetched.contentType || "image/jpeg" });
        // 转为 PNG 提高剪贴板兼容性，方便在 1688 相机框直接粘贴
        const bitmap = await createImageBitmap(blob);
        const canvas = document.createElement("canvas");
        canvas.width = bitmap.width;
        canvas.height = bitmap.height;
        const ctx = canvas.getContext("2d");
        ctx.drawImage(bitmap, 0, 0);
        const pngBlob = await new Promise((resolve) => canvas.toBlob(resolve, "image/png"));
        if (pngBlob) {
          await navigator.clipboard.write([new ClipboardItem({ "image/png": pngBlob })]);
        }
      }
    } catch {
      // 剪贴板复制失败不影响直接跳转 1688 图搜页
    }
    await sendBackground({ action: "OPEN_1688_SEARCH", imageUrl: imgUrl, keyword: product.title || "" });
    showToast("已打开 1688 图搜（主图已复制，如需可直接粘贴搜索）", "success");
  }

  async function importProductManually(product, options = {}) {
    if (!product || !product.sku) return { ok: false, error: "商品信息不完整" };
    const sku = String(product.sku);
    if (state.importingSkus.has(sku)) return { ok: false, error: "正在导入中" };
    state.importingSkus.add(sku);
    updateCardBadge(sku);
    if (isProductDetailPage()) renderDetailSection();

    try {
      let enriched = product;
      if (options.enrichDetail !== false && state.fetchDetailOnImport && !isProductDetailPage()) {
        enriched = await fetchProductDetailInBrowser(product);
      }
      const snapshot = Parser.buildErpSnapshot(enriched, state.rubCnyRate);
      const res = await sendBackground({ action: "PUSH_TO_ERP", snapshot });
      if (res?.ok) {
        state.importedSkus.add(sku);
        const identity = Parser.canonicalProductUrl(snapshot.source_url).replace(/\/+$/, "");
        if (identity) state.importedUrls.add(identity);
        state.selectedSkus.delete(sku);
        if (!options.silent) {
          const verb = res.already_existed ? "已更新采集箱" : "已加入采集箱";
          const imgTip = res.downloaded_image_count
            ? `（已入池 ${res.downloaded_image_count}/${res.image_count} 张图）`
            : "";
          showToast(`${verb}：${enriched.title.slice(0, 26)}${imgTip}`, "success");
        }
        return res;
      }
      if (!options.silent) {
        showToast(res?.error || "加入采集箱失败", "error");
      }
      return res || { ok: false, error: "加入采集箱失败" };
    } finally {
      state.importingSkus.delete(sku);
      updateCardBadge(sku);
      renderPanelHeaderAndStats();
      if (isProductDetailPage()) renderDetailSection();
    }
  }

  async function importSelectedBatch() {
    if (state.batchRunning) return;
    const skus = Array.from(state.selectedSkus).filter((sku) => state.cardRecords.has(sku));
    if (!skus.length) {
      showToast("请先手动勾选要加入采集箱的商品", "warn");
      return;
    }
    state.batchRunning = true;
    let success = 0;
    let failed = 0;
    let lastError = "";
    try {
      for (let idx = 0; idx < skus.length; idx += 1) {
        const sku = skus[idx];
        const record = state.cardRecords.get(sku);
        if (!record) continue;
        state.batchProgress = `正在加入 ${idx + 1}/${skus.length}...`;
        renderPanelHeaderAndStats();
        const res = await importProductManually(record.product, { silent: true });
        if (res?.ok) {
          success += 1;
        } else {
          failed += 1;
          lastError = res?.error || "未知错误";
          if (
            res?.code === "UNAUTHENTICATED" ||
            res?.code === "ERP_UNREACHABLE" ||
            res?.code === "DESKTOP_NOT_RUNNING" ||
            res?.code === "BRIDGE_PAIRING_REQUIRED" ||
            res?.code === "DESKTOP_UNAUTHENTICATED"
          ) {
            break;
          }
        }
        if (idx < skus.length - 1) {
          await new Promise((r) => setTimeout(r, 380));
        }
      }
      if (failed === 0) {
        showToast(`批量完成：成功加入 ${success} 件商品到 ERP 采集箱`, "success");
      } else {
        showToast(`批量完成：成功 ${success} 件，失败 ${failed} 件（${lastError}）`, "warn");
      }
    } finally {
      state.batchRunning = false;
      state.batchProgress = "";
      renderPanelHeaderAndStats();
      refreshAllCardBadges();
    }
  }

  function applyVisualFilterToCard(record) {
    const el = record.el;
    if (!el || !el.isConnected) return;
    const active = Filters.hasActiveFilters(state.filters);
    if (!active || record.matched) {
      el.style.opacity = "";
      el.style.filter = "";
      el.style.display = "";
      el.style.outline = active && record.matched ? "2px solid rgba(37, 99, 235, 0.35)" : "";
      el.style.borderRadius = active && record.matched ? "12px" : "";
      return;
    }
    el.style.outline = "";
    if (state.filters.displayMode === "hide") {
      el.style.display = "none";
      el.style.opacity = "";
      el.style.filter = "";
    } else {
      el.style.display = "";
      el.style.opacity = "0.24";
      el.style.filter = "grayscale(0.75)";
    }
  }

  function updateCardBadge(sku) {
    const record = state.cardRecords.get(sku);
    if (!record || !record.el || !record.el.isConnected) return;
    const { el, product } = record;
    let strip = el.querySelector(":scope > [data-champion-ozon-badge]");
    if (!strip) {
      strip = document.createElement("div");
      strip.setAttribute("data-champion-ozon-badge", sku);
      strip.style.cssText = [
        "margin: 6px 2px 2px;",
        "padding: 6px 8px;",
        "border-radius: 8px;",
        "background: #f8fafc;",
        "border: 1px solid #e2e8f0;",
        "font-family: -apple-system, BlinkMacSystemFont, 'PingFang SC', 'Segoe UI', sans-serif;",
        "font-size: 11px;",
        "line-height: 1.4;",
        "color: #0f172a;",
        "display: flex;",
        "flex-direction: column;",
        "gap: 5px;",
        "position: relative;",
        "z-index: 4;",
      ].join("");
      strip.addEventListener("click", (e) => e.stopPropagation());
      el.appendChild(strip);
    }

    const imported = isProductImported(product);
    const importing = state.importingSkus.has(sku);
    const checked = state.selectedSkus.has(sku);
    const cny = Filters.rubToCny(product.priceRub, state.rubCnyRate);
    const renderKey = [
      imported ? 1 : 0,
      importing ? 1 : 0,
      checked ? 1 : 0,
      product.origin || "",
      product.originReason || "",
      product.deliveryDays ?? "",
      product.isAd ? 1 : 0,
      product.priceRub ?? "",
      state.rubCnyRate,
      product.rating ?? "",
      product.reviewsCount ?? "",
    ].join("|");
    if (strip.dataset.ceRenderKey === renderKey) {
      return;
    }
    strip.dataset.ceRenderKey = renderKey;

    const originColors = {
      china_global: { bg: "#fff7ed", fg: "#c2410c", border: "#fdba74" },
      local_ru: { bg: "#eff6ff", fg: "#1d4ed8", border: "#93c5fd" },
      unknown: { bg: "#f1f5f9", fg: "#475569", border: "#cbd5e1" },
    };
    const palette = originColors[product.origin] || originColors.unknown;
    const deliveryBadge =
      product.deliveryDays !== null && product.deliveryDays !== undefined
        ? `<span style="padding:1px 5px;border-radius:4px;background:#f1f5f9;color:#334155;">${product.deliveryDays === 0 ? "今日达" : product.deliveryDays === 1 ? "明日达" : `约${product.deliveryDays}天`}</span>`
        : "";
    const cnyBadge = cny
      ? `<span style="font-weight:700;color:#0f766e;">≈¥${cny.toFixed(1)}</span>`
      : "";
    const adBadge = product.isAd
      ? `<span style="padding:1px 4px;border-radius:4px;background:#fef2f2;color:#b91c1c;">广告</span>`
      : "";
    const ratingBits = [];
    if (product.rating !== null && product.rating !== undefined) ratingBits.push(`★${product.rating}`);
    if (product.reviewsCount !== null && product.reviewsCount !== undefined) ratingBits.push(`${product.reviewsCount}评`);

    strip.innerHTML = `
      <div style="display:flex;align-items:center;justify-content:space-between;gap:4px;flex-wrap:wrap;">
        <div style="display:flex;align-items:center;gap:4px;flex-wrap:wrap;">
          <input type="checkbox" data-ce-check="1" ${checked ? "checked" : ""} ${importing ? "disabled" : ""} style="margin:0;width:13px;height:13px;cursor:pointer;accent-color:#2563eb;" title="手动勾选用于批量加入采集箱" />
          <span style="padding:1px 6px;border-radius:999px;font-weight:600;background:${palette.bg};color:${palette.fg};border:1px solid ${palette.border};" title="${escapeHtml(product.originReason || "")}">${escapeHtml(product.originLabel || "未明确")}</span>
          ${deliveryBadge}
          ${adBadge}
        </div>
        ${cnyBadge}
      </div>
      <div style="display:flex;align-items:center;justify-content:space-between;gap:4px;color:#64748b;font-size:10.5px;">
        <span>SKU ${escapeHtml(sku)}${ratingBits.length ? " · " + escapeHtml(ratingBits.join(" ")) : ""}</span>
      </div>
      <div style="display:flex;gap:5px;">
        <button type="button" data-ce-search="1" style="flex:0 0 auto;padding:4px 7px;border-radius:6px;border:1px solid #cbd5e1;background:#fff;color:#334155;font-size:11px;font-weight:600;cursor:pointer;">1688图搜</button>
        <button type="button" data-ce-import="1" ${importing ? "disabled" : ""} style="flex:1;padding:4px 8px;border-radius:6px;border:none;font-size:11px;font-weight:600;cursor:${importing ? "wait" : "pointer"};background:${imported ? "#15803d" : "#2563eb"};color:#fff;">
          ${importing ? "导入中..." : imported ? "已在采集箱 ✓" : "加入采集箱"}
        </button>
      </div>
    `;

    const checkEl = strip.querySelector("[data-ce-check]");
    if (checkEl) {
      checkEl.addEventListener("change", (e) => {
        e.stopPropagation();
        if (checkEl.checked) state.selectedSkus.add(sku);
        else state.selectedSkus.delete(sku);
        renderPanelHeaderAndStats();
      });
    }
    const searchBtn = strip.querySelector("[data-ce-search]");
    if (searchBtn) {
      searchBtn.addEventListener("click", (e) => {
        e.preventDefault();
        e.stopPropagation();
        handleImageSearch1688(product);
      });
    }
    const importBtn = strip.querySelector("[data-ce-import]");
    if (importBtn) {
      importBtn.addEventListener("click", (e) => {
        e.preventDefault();
        e.stopPropagation();
        importProductManually(product);
      });
    }
  }

  function refreshAllCardBadges() {
    const context = {
      rubCnyRate: state.rubCnyRate,
      importedSkus: state.importedSkus,
    };
    for (const [sku, record] of state.cardRecords.entries()) {
      if (!record.el || !record.el.isConnected) {
        state.cardRecords.delete(sku);
        continue;
      }
      const evaluation = Filters.evaluateProduct(record.product, state.filters, context);
      record.matched = evaluation.matched;
      record.reasons = evaluation.reasons;
      applyVisualFilterToCard(record);
      updateCardBadge(sku);
    }
    renderPanelHeaderAndStats();
  }

  function scanPage() {
    if (isProductDetailPage()) {
      const domDetail = buildDetailProductFromDomFallback();
      if (state.detailProduct && state.detailProduct.sku === domDetail.sku) {
        state.detailProduct = Parser.mergeProductData(domDetail, state.detailProduct);
      } else {
        state.detailProduct = domDetail;
      }
      renderPanelMode();
      renderDetailSection();
      return;
    }

    renderPanelMode();
    const pageIsGlobal = Filters.isGlobalContextUrl(window.location.href);
    const cards = discoverCatalogCards();
    const evalContext = {
      rubCnyRate: state.rubCnyRate,
      importedSkus: state.importedSkus,
    };

    for (const [sku, el] of cards.entries()) {
      const domData = Parser.parseCardFromDom(el, {
        origin: window.location.origin,
        pageIsGlobal,
      });
      if (!domData) continue;
      const apiData = state.apiProductsBySku.get(sku);
      const product = apiData ? Parser.mergeProductData(domData, apiData) : domData;
      const evaluation = Filters.evaluateProduct(product, state.filters, evalContext);
      const record = {
        el,
        product,
        matched: evaluation.matched,
        reasons: evaluation.reasons,
      };
      state.cardRecords.set(sku, record);
      applyVisualFilterToCard(record);
      updateCardBadge(sku);
    }

    for (const [sku, record] of state.cardRecords.entries()) {
      if (!record.el || !record.el.isConnected) {
        state.cardRecords.delete(sku);
      }
    }
    renderPanelHeaderAndStats();
  }

  function scheduleScan() {
    if (state.scanTimer) clearTimeout(state.scanTimer);
    state.scanTimer = setTimeout(scanPage, 260);
  }

  function escapeHtml(raw) {
    return String(raw || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function mountPanel() {
    if (hostEl && hostEl.isConnected) return;
    hostEl = document.createElement("div");
    hostEl.setAttribute("data-champion-ozon-host", "1");
    hostEl.style.cssText = "position:fixed;top:14px;right:14px;z-index:2147483640;";
    shadowRoot = hostEl.attachShadow({ mode: "open" });

    shadowRoot.innerHTML = `
      <style>
        * { box-sizing: border-box; font-family: -apple-system, BlinkMacSystemFont, 'PingFang SC', 'Segoe UI', sans-serif; }
        .ce-fab {
          display: none;
          align-items: center;
          gap: 6px;
          padding: 9px 14px;
          border-radius: 999px;
          border: none;
          background: linear-gradient(135deg, #1d4ed8, #2563eb);
          color: #fff;
          font-size: 12.5px;
          font-weight: 700;
          cursor: pointer;
          box-shadow: 0 10px 26px rgba(15, 23, 42, 0.25);
        }
        .ce-panel {
          width: 340px;
          max-height: calc(100vh - 28px);
          overflow-y: auto;
          background: #ffffff;
          color: #0f172a;
          border: 1px solid #cbd5e1;
          border-radius: 14px;
          box-shadow: 0 18px 42px rgba(15, 23, 42, 0.22);
          font-size: 12px;
        }
        .ce-panel.collapsed { display: none; }
        .ce-fab.visible { display: inline-flex; }
        .ce-head {
          display: flex;
          align-items: center;
          justify-content: space-between;
          padding: 10px 12px;
          background: linear-gradient(135deg, #0f172a, #1e3a8a);
          color: #fff;
          border-radius: 13px 13px 0 0;
        }
        .ce-title { font-size: 13px; font-weight: 700; display: flex; align-items: center; gap: 6px; }
        .ce-dot { width: 8px; height: 8px; border-radius: 999px; background: #94a3b8; display: inline-block; }
        .ce-dot.ok { background: #4ade80; }
        .ce-dot.warn { background: #fbbf24; }
        .ce-head-actions { display: flex; gap: 6px; }
        .ce-icon-btn {
          border: 1px solid rgba(255,255,255,0.28);
          background: rgba(255,255,255,0.12);
          color: #fff;
          border-radius: 6px;
          padding: 3px 7px;
          font-size: 11px;
          cursor: pointer;
        }
        .ce-body { padding: 10px 12px 12px; display: flex; flex-direction: column; gap: 10px; }
        .ce-status-bar {
          display: flex;
          justify-content: space-between;
          align-items: center;
          padding: 6px 8px;
          background: #f8fafc;
          border: 1px solid #e2e8f0;
          border-radius: 8px;
          font-size: 11px;
          color: #334155;
        }
        .ce-stats {
          display: grid;
          grid-template-columns: repeat(4, 1fr);
          gap: 5px;
        }
        .ce-stat {
          background: #f8fafc;
          border: 1px solid #e2e8f0;
          border-radius: 8px;
          padding: 5px 4px;
          text-align: center;
        }
        .ce-stat b { display: block; font-size: 14px; color: #0f172a; }
        .ce-stat span { font-size: 10px; color: #64748b; }
        .ce-group { display: flex; flex-direction: column; gap: 5px; }
        .ce-label { font-size: 11px; font-weight: 700; color: #334155; display: flex; justify-content: space-between; align-items: center; }
        .ce-seg { display: grid; grid-template-columns: repeat(3, 1fr); gap: 4px; }
        .ce-seg button {
          padding: 6px 4px;
          border: 1px solid #cbd5e1;
          border-radius: 7px;
          background: #fff;
          color: #334155;
          font-size: 11px;
          font-weight: 600;
          cursor: pointer;
        }
        .ce-seg button.active { background: #2563eb; border-color: #2563eb; color: #fff; }
        .ce-seg button.china.active { background: #ea580c; border-color: #ea580c; color: #fff; }
        .ce-row { display: flex; gap: 6px; align-items: center; }
        .ce-input, .ce-select {
          width: 100%;
          padding: 5px 7px;
          border: 1px solid #cbd5e1;
          border-radius: 7px;
          font-size: 11.5px;
          background: #fff;
          color: #0f172a;
        }
        .ce-select { width: auto; flex: 0 0 auto; }
        .ce-checks { display: flex; flex-wrap: wrap; gap: 8px; font-size: 11px; color: #334155; }
        .ce-checks label { display: inline-flex; align-items: center; gap: 4px; cursor: pointer; }
        .ce-btn {
          padding: 7px 10px;
          border-radius: 8px;
          border: 1px solid #cbd5e1;
          background: #fff;
          color: #0f172a;
          font-size: 11.5px;
          font-weight: 600;
          cursor: pointer;
        }
        .ce-btn.primary { background: #2563eb; border-color: #2563eb; color: #fff; }
        .ce-btn.orange { background: #ea580c; border-color: #ea580c; color: #fff; }
        .ce-btn.green { background: #15803d; border-color: #15803d; color: #fff; }
        .ce-btn:disabled { opacity: 0.6; cursor: not-allowed; }
        .ce-batch {
          padding: 8px;
          border-radius: 9px;
          background: #eff6ff;
          border: 1px solid #bfdbfe;
          display: flex;
          flex-direction: column;
          gap: 6px;
        }
        .ce-detail-card {
          display: none;
          flex-direction: column;
          gap: 8px;
          padding: 8px;
          background: #f8fafc;
          border: 1px solid #e2e8f0;
          border-radius: 10px;
        }
        .ce-detail-meta { display: grid; grid-template-columns: repeat(2, 1fr); gap: 6px; font-size: 11px; }
        .ce-detail-kv { background: #fff; border: 1px solid #e2e8f0; border-radius: 7px; padding: 5px 7px; }
        .ce-detail-kv span { display: block; font-size: 10px; color: #64748b; }
        .ce-detail-kv b { font-size: 12px; color: #0f172a; }
        .ce-toast {
          position: fixed;
          right: 16px;
          bottom: 16px;
          max-width: 360px;
          padding: 10px 14px;
          border-radius: 10px;
          color: #fff;
          font-size: 12px;
          font-weight: 600;
          box-shadow: 0 12px 30px rgba(15, 23, 42, 0.28);
          opacity: 0;
          pointer-events: none;
          transform: translateY(8px);
          transition: all 0.2s ease;
        }
        .ce-toast.show { opacity: 1; transform: translateY(0); }
        .ce-toast.info { background: #1e293b; }
        .ce-toast.success { background: #15803d; }
        .ce-toast.warn { background: #b45309; }
        .ce-toast.error { background: #b91c1c; }
      </style>

      <button type="button" id="ce-fab" class="ce-fab"><img src="${LOGO_URL}" alt="" style="width:16px;height:16px;border-radius:4px;" />gongluErp 选品</button>

      <div id="ce-panel" class="ce-panel">
        <div class="ce-head">
          <div class="ce-title">
            <img src="${LOGO_URL}" alt="" style="width:18px;height:18px;border-radius:5px;" />
            <span id="ce-dot" class="ce-dot"></span>
            <span>gongluErp · Ozon 选品</span>
          </div>
          <div class="ce-head-actions">
            <button type="button" id="ce-open-erp" class="ce-icon-btn" title="打开 gongluErp 采集箱">采集箱</button>
            <button type="button" id="ce-collapse" class="ce-icon-btn">收起</button>
          </div>
        </div>

        <div class="ce-body">
          <div class="ce-status-bar">
            <div style="display:flex;align-items:center;gap:6px;min-width:0;">
              <span id="ce-erp-status" style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">连接 gongluErp 中...</span>
              <button type="button" id="ce-quick-pair" style="display:none;flex:0 0 auto;padding:2px 6px;border:none;border-radius:5px;background:#ea580c;color:#fff;font-size:10.5px;font-weight:700;cursor:pointer;">一键配对</button>
            </div>
            <span id="ce-rate-label" style="flex:0 0 auto;">1¥ ≈ 12.5₽</span>
          </div>

          <div id="ce-detail-section" class="ce-detail-card"></div>

          <div id="ce-list-section" style="display:flex;flex-direction:column;gap:10px;">
            <div class="ce-stats">
              <div class="ce-stat"><b id="ce-stat-total">0</b><span>已扫描</span></div>
              <div class="ce-stat"><b id="ce-stat-match">0</b><span>符合条件</span></div>
              <div class="ce-stat"><b id="ce-stat-china">0</b><span>中国馆/海外</span></div>
              <div class="ce-stat"><b id="ce-stat-local">0</b><span>俄区本土</span></div>
            </div>

            <div class="ce-group">
              <div class="ce-label">
                <span>发货地筛选</span>
                <button type="button" id="ce-jump-china" style="border:none;background:none;color:#ea580c;font-size:11px;font-weight:700;cursor:pointer;padding:0;">直达中国馆/海外 →</button>
              </div>
              <div class="ce-seg" id="ce-origin-seg">
                <button type="button" data-origin="all">全部</button>
                <button type="button" data-origin="china_global" class="china">仅中国馆</button>
                <button type="button" data-origin="local_ru">仅本土</button>
              </div>
            </div>

            <div class="ce-group">
              <div class="ce-label"><span>价格区间</span></div>
              <div class="ce-row">
                <select id="ce-price-currency" class="ce-select">
                  <option value="RUB">卢布 ₽</option>
                  <option value="CNY">人民币 ¥</option>
                </select>
                <input id="ce-min-price" class="ce-input" type="number" min="0" step="any" placeholder="最低价" />
                <span>-</span>
                <input id="ce-max-price" class="ce-input" type="number" min="0" step="any" placeholder="最高价" />
              </div>
            </div>

            <div class="ce-group">
              <div class="ce-label"><span>评分 / 评论数 / 送达天数</span></div>
              <div class="ce-row">
                <input id="ce-min-rating" class="ce-input" type="number" min="1" max="5" step="0.1" placeholder="评分 ≥ 如4.5" />
                <input id="ce-max-days" class="ce-input" type="number" min="0" step="1" placeholder="送达 ≤ 天" />
              </div>
              <div class="ce-row">
                <input id="ce-min-reviews" class="ce-input" type="number" min="0" step="1" placeholder="评论 ≥" />
                <span>-</span>
                <input id="ce-max-reviews" class="ce-input" type="number" min="0" step="1" placeholder="评论 ≤" />
              </div>
            </div>

            <div class="ce-group">
              <div class="ce-label"><span>标题关键词（逗号分隔）</span></div>
              <div class="ce-row">
                <input id="ce-inc-kw" class="ce-input" type="text" placeholder="必须包含..." />
                <input id="ce-exc-kw" class="ce-input" type="text" placeholder="排除词/品牌..." />
              </div>
            </div>

            <div class="ce-checks">
              <label><input type="checkbox" id="ce-hide-ads" /> 隐藏广告</label>
              <label><input type="checkbox" id="ce-hide-imported" /> 隐藏已入采集箱</label>
              <label>
                不匹配项:
                <select id="ce-display-mode" class="ce-select" style="padding:2px 4px;font-size:11px;">
                  <option value="dim">置灰</option>
                  <option value="hide">隐藏</option>
                </select>
              </label>
            </div>

            <div class="ce-row">
              <button type="button" id="ce-apply-native" class="ce-btn orange" style="flex:1;" title="把价格区间和中国馆参数同步到 Ozon 服务端筛选并刷新">应用 Ozon 原生筛选</button>
              <button type="button" id="ce-reset-filters" class="ce-btn">重置</button>
            </div>

            <div class="ce-batch">
              <div class="ce-row" style="justify-content:space-between;">
                <span id="ce-selected-label" style="font-weight:700;color:#1e3a8a;">手动已选 0 件</span>
                <div class="ce-row" style="gap:4px;">
                  <button type="button" id="ce-select-matched" class="ce-btn" style="padding:3px 7px;font-size:11px;">勾选筛出项</button>
                  <button type="button" id="ce-clear-selected" class="ce-btn" style="padding:3px 7px;font-size:11px;">清空</button>
                </div>
              </div>
              <button type="button" id="ce-batch-import" class="ce-btn primary" disabled>手动批量加入 ERP 采集箱</button>
            </div>
          </div>
        </div>
      </div>

      <div id="ce-toast" class="ce-toast"></div>
    `;

    document.documentElement.appendChild(hostEl);
    bindPanelEvents();
    syncInputsFromState();
    applyCollapsedState();
    renderPanelMode();
  }

  function applyCollapsedState() {
    if (!shadowRoot) return;
    const panel = shadowRoot.getElementById("ce-panel");
    const fab = shadowRoot.getElementById("ce-fab");
    if (panel) panel.classList.toggle("collapsed", state.collapsed);
    if (fab) fab.classList.toggle("visible", state.collapsed);
  }

  function renderPanelMode() {
    if (!shadowRoot) return;
    const detailMode = isProductDetailPage();
    const detailSec = shadowRoot.getElementById("ce-detail-section");
    const listSec = shadowRoot.getElementById("ce-list-section");
    if (detailSec) detailSec.style.display = detailMode ? "flex" : "none";
    if (listSec) listSec.style.display = detailMode ? "none" : "flex";
  }

  function renderDetailSection() {
    if (!shadowRoot || !isProductDetailPage()) return;
    const sec = shadowRoot.getElementById("ce-detail-section");
    if (!sec) return;
    const p = state.detailProduct;
    if (!p) {
      sec.innerHTML = `<div style="color:#64748b;">正在解析当前 Ozon 商品详情...</div>`;
      return;
    }
    const cny = Filters.rubToCny(p.priceRub, state.rubCnyRate);
    const imported = isProductImported(p);
    const importing = state.importingSkus.has(String(p.sku));
    const dimParts = [p.dimensions?.length_cm, p.dimensions?.width_cm, p.dimensions?.height_cm].filter(Boolean);
    const dimText = dimParts.length === 3 ? `${dimParts.join("×")} cm` : "未识别";
    const weightText = p.weight_kg ? `${p.weight_kg} kg` : "未识别";
    const sellerText =
      p.otherSellersCount !== null && p.otherSellersCount !== undefined
        ? `${p.otherSellersCount} 个其他卖家`
        : p.sellerName || "未识别";

    sec.innerHTML = `
      <div style="font-weight:700;font-size:12px;line-height:1.4;color:#0f172a;">${escapeHtml(p.title)}</div>
      <div class="ce-detail-meta">
        <div class="ce-detail-kv"><span>售价 / 折合人民币</span><b>${p.priceRub ? `${p.priceRub} ₽` : "未知"}${cny ? ` (≈¥${cny.toFixed(1)})` : ""}</b></div>
        <div class="ce-detail-kv"><span>发货地 / 时效</span><b>${escapeHtml(p.originLabel)}${p.deliveryDays !== null && p.deliveryDays !== undefined ? ` · 约${p.deliveryDays}天` : ""}</b></div>
        <div class="ce-detail-kv"><span>评分 / 评论</span><b>${p.rating ?? "-"} ★ · ${p.reviewsCount ?? "-"} 评</b></div>
        <div class="ce-detail-kv"><span>卖家 / 跟卖</span><b>${escapeHtml(sellerText)}</b></div>
        <div class="ce-detail-kv"><span>预估重量 / 尺寸</span><b>${escapeHtml(weightText)} · ${escapeHtml(dimText)}</b></div>
        <div class="ce-detail-kv"><span>已识别图片 / 参数</span><b>${(p.images || []).length} 张 · ${Object.keys(p.attributes || {}).length} 项</b></div>
      </div>
      <div class="ce-row">
        <button type="button" id="ce-detail-1688" class="ce-btn" style="flex:0 0 auto;">1688 图搜</button>
        <button type="button" id="ce-detail-import" class="ce-btn ${imported ? "green" : "primary"}" style="flex:1;" ${importing ? "disabled" : ""}>
          ${importing ? "正在加入采集箱..." : imported ? "已在 ERP 采集箱 ✓（点击更新）" : "手动加入 ERP 采集箱"}
        </button>
      </div>
    `;

    const btn1688 = sec.querySelector("#ce-detail-1688");
    if (btn1688) btn1688.addEventListener("click", () => handleImageSearch1688(p));
    const btnImport = sec.querySelector("#ce-detail-import");
    if (btnImport) btnImport.addEventListener("click", () => importProductManually(p, { enrichDetail: false }));
  }

  function renderPanelHeaderAndStats() {
    if (!shadowRoot) return;
    const dot = shadowRoot.getElementById("ce-dot");
    const statusEl = shadowRoot.getElementById("ce-erp-status");
    const pairBtn = shadowRoot.getElementById("ce-quick-pair");
    const rateEl = shadowRoot.getElementById("ce-rate-label");

    if (dot && statusEl) {
      if (pairBtn) pairBtn.style.display = "none";
      if (state.connectionMode === "desktop") {
        if (!state.erpConnected) {
          dot.className = "ce-dot";
          statusEl.textContent = "未检测到桌面端（点图标可切直连）";
        } else if (!state.erpPaired) {
          dot.className = "ce-dot warn";
          statusEl.textContent = `发现 ${state.desktopAppName}`;
          if (pairBtn) pairBtn.style.display = "inline-block";
        } else if (!state.erpAuthenticated) {
          dot.className = "ce-dot warn";
          statusEl.textContent = `请在 ${state.desktopAppName} 桌面登录`;
        } else {
          dot.className = "ce-dot ok";
          const name = state.erpUser?.display_name || state.erpUser?.email || "已就绪";
          statusEl.textContent = `桌面免登录 · ${name}`;
        }
      } else if (!state.erpConnected) {
        dot.className = "ce-dot";
        statusEl.textContent = "直连未连通（点图标检查）";
      } else if (!state.erpAuthenticated) {
        dot.className = "ce-dot warn";
        statusEl.textContent = "直连已通，待登录";
      } else {
        dot.className = "ce-dot ok";
        const name = state.erpUser?.display_name || state.erpUser?.email || "已登录";
        statusEl.textContent = `直连就绪 · ${name}`;
      }
    }
    if (rateEl) {
      rateEl.textContent = `1¥ ≈ ${state.rubCnyRate.toFixed(2)}₽${state.rateSource === "erp" ? "(ERP)" : "(备用)"}`;
    }

    let total = 0;
    let matched = 0;
    let china = 0;
    let local = 0;
    for (const record of state.cardRecords.values()) {
      total += 1;
      if (record.matched) matched += 1;
      if (record.product.origin === "china_global") china += 1;
      if (record.product.origin === "local_ru") local += 1;
    }
    const setText = (id, val) => {
      const node = shadowRoot.getElementById(id);
      if (node) node.textContent = String(val);
    };
    setText("ce-stat-total", total);
    setText("ce-stat-match", matched);
    setText("ce-stat-china", china);
    setText("ce-stat-local", local);

    const selectedCount = Array.from(state.selectedSkus).filter((sku) => state.cardRecords.has(sku)).length;
    setText("ce-selected-label", state.batchProgress || `手动已选 ${selectedCount} 件`);
    const batchBtn = shadowRoot.getElementById("ce-batch-import");
    if (batchBtn) {
      batchBtn.disabled = state.batchRunning || selectedCount === 0;
      batchBtn.textContent = state.batchRunning
        ? state.batchProgress || "批量导入中..."
        : `手动批量加入 ERP 采集箱 (${selectedCount})`;
    }
  }

  function syncInputsFromState() {
    if (!shadowRoot) return;
    const f = state.filters;
    for (const btn of shadowRoot.querySelectorAll("#ce-origin-seg button")) {
      btn.classList.toggle("active", btn.getAttribute("data-origin") === f.origin);
    }
    const bindVal = (id, val) => {
      const el = shadowRoot.getElementById(id);
      if (el) el.value = val ?? "";
    };
    bindVal("ce-price-currency", f.priceCurrency);
    bindVal("ce-min-price", f.minPrice);
    bindVal("ce-max-price", f.maxPrice);
    bindVal("ce-min-rating", f.minRating);
    bindVal("ce-max-days", f.maxDeliveryDays);
    bindVal("ce-min-reviews", f.minReviews);
    bindVal("ce-max-reviews", f.maxReviews);
    bindVal("ce-inc-kw", f.includeKeywords);
    bindVal("ce-exc-kw", f.excludeKeywords);
    bindVal("ce-display-mode", f.displayMode);

    const ads = shadowRoot.getElementById("ce-hide-ads");
    if (ads) ads.checked = Boolean(f.hideAds);
    const imp = shadowRoot.getElementById("ce-hide-imported");
    if (imp) imp.checked = Boolean(f.hideImported);
  }

  function updateFilter(patch) {
    state.filters = { ...state.filters, ...patch };
    persistFilters();
    syncInputsFromState();
    refreshAllCardBadges();
  }

  function bindPanelEvents() {
    shadowRoot.getElementById("ce-collapse").addEventListener("click", () => {
      state.collapsed = true;
      persistCollapsed();
      applyCollapsedState();
    });
    shadowRoot.getElementById("ce-fab").addEventListener("click", () => {
      state.collapsed = false;
      persistCollapsed();
      applyCollapsedState();
    });
    shadowRoot.getElementById("ce-open-erp").addEventListener("click", () => {
      sendBackground({ action: "OPEN_ERP_LIBRARY" });
    });
    const quickPair = shadowRoot.getElementById("ce-quick-pair");
    if (quickPair) {
      quickPair.addEventListener("click", async () => {
        quickPair.disabled = true;
        showToast(`请在 ${state.desktopAppName} 桌面弹窗中点击「允许连接」...`, "info");
        try {
          const res = await sendBackground({ action: "PAIR_DESKTOP", port: state.desktopPort });
          if (res?.ok) {
            await syncErpContext(true);
            showToast("配对成功！后续无需在插件中登录。", "success");
          } else {
            showToast(res?.error || "配对失败或已取消", "warn");
          }
        } finally {
          quickPair.disabled = false;
        }
      });
    }

    for (const btn of shadowRoot.querySelectorAll("#ce-origin-seg button")) {
      btn.addEventListener("click", () => {
        updateFilter({ origin: btn.getAttribute("data-origin") || "all" });
      });
    }

    const inputMap = [
      ["ce-price-currency", "priceCurrency", "change"],
      ["ce-min-price", "minPrice", "input"],
      ["ce-max-price", "maxPrice", "input"],
      ["ce-min-rating", "minRating", "input"],
      ["ce-max-days", "maxDeliveryDays", "input"],
      ["ce-min-reviews", "minReviews", "input"],
      ["ce-max-reviews", "maxReviews", "input"],
      ["ce-inc-kw", "includeKeywords", "input"],
      ["ce-exc-kw", "excludeKeywords", "input"],
      ["ce-display-mode", "displayMode", "change"],
    ];
    for (const [id, key, evt] of inputMap) {
      const el = shadowRoot.getElementById(id);
      if (el) {
        el.addEventListener(evt, () => updateFilter({ [key]: el.value }));
      }
    }

    shadowRoot.getElementById("ce-hide-ads").addEventListener("change", (e) => {
      updateFilter({ hideAds: e.target.checked });
    });
    shadowRoot.getElementById("ce-hide-imported").addEventListener("change", (e) => {
      updateFilter({ hideImported: e.target.checked });
    });

    shadowRoot.getElementById("ce-reset-filters").addEventListener("click", () => {
      updateFilter({ ...Filters.DEFAULT_FILTERS });
      showToast("已重置筛选条件", "info");
    });

    shadowRoot.getElementById("ce-jump-china").addEventListener("click", () => {
      updateFilter({ origin: "china_global" });
      const targetUrl = Filters.buildChinaPavilionUrl(window.location.href);
      window.location.href = targetUrl;
    });

    shadowRoot.getElementById("ce-apply-native").addEventListener("click", () => {
      const nextUrl = Filters.buildOzonNativeFilterUrl(
        window.location.href,
        state.filters,
        state.rubCnyRate
      );
      if (nextUrl === window.location.href) {
        showToast("当前页面已应用该原生筛选参数", "info");
        return;
      }
      window.location.href = nextUrl;
    });

    shadowRoot.getElementById("ce-select-matched").addEventListener("click", () => {
      let added = 0;
      for (const [sku, record] of state.cardRecords.entries()) {
        if (record.matched && !isProductImported(record.product)) {
          state.selectedSkus.add(sku);
          added += 1;
        }
      }
      refreshAllCardBadges();
      showToast(`已勾选当前页 ${added} 件未入库且符合条件的商品（点击下方按钮才会入库）`, "info");
    });

    shadowRoot.getElementById("ce-clear-selected").addEventListener("click", () => {
      state.selectedSkus.clear();
      refreshAllCardBadges();
    });

    shadowRoot.getElementById("ce-batch-import").addEventListener("click", () => {
      importSelectedBatch();
    });
  }

  function isOwnMutation(mutation) {
    const target = mutation.target;
    if (target && target.nodeType === 1) {
      if (target.closest("[data-champion-ozon-badge], [data-champion-ozon-host]")) {
        return true;
      }
    }
    const nodes = [...(mutation.addedNodes || []), ...(mutation.removedNodes || [])];
    if (nodes.length > 0 && nodes.every((n) => n.nodeType === 1 && n.matches?.("[data-champion-ozon-badge], [data-champion-ozon-host]"))) {
      return true;
    }
    return false;
  }

  function startWatchers() {
    const observer = new MutationObserver((mutations) => {
      if (mutations.every(isOwnMutation)) return;
      scheduleScan();
    });
    observer.observe(document.body, { childList: true, subtree: true });

    // Ozon 为 SPA，切页时重扫并重建详情态
    setInterval(() => {
      if (window.location.href !== state.currentUrl) {
        state.currentUrl = window.location.href;
        state.detailProduct = null;
        state.selectedSkus.clear();
        state.cardRecords.clear();
        ingestInitialSsrStates();
        scheduleScan();
      }
    }, 700);

    chrome.storage.onChanged.addListener((changes, area) => {
      if (area === "local" && (changes.championOzonSettings || changes.gongluOzonBridgeTokens)) {
        syncErpContext(true);
      }
    });
  }

  async function init() {
    await loadPersistedUiState();
    mountPanel();
    ingestInitialSsrStates();
    await syncErpContext(false);
    scanPage();
    startWatchers();
  }

  init();
})();
