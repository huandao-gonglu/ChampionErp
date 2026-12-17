/* gongluErp · Ozon 选品助手页面主控与悬浮 UI（Shadow DOM 隔离样式，原生粗筛优先 + 防风控不塌缩高度） */
(() => {
  if (window.__CHAMPION_OZON_CONTENT_LOADED__) return;
  window.__CHAMPION_OZON_CONTENT_LOADED__ = true;

  const Parser = window.ChampionOzonParser;
  const Filters = window.ChampionOzonFilters;
  const FILTER_STORAGE_KEY = "championOzonPanelFilters";
  const COLLAPSED_STORAGE_KEY = "championOzonPanelCollapsed";
  const DISPLAY_PREFS_KEY = "championOzonDisplayPrefs";
  const DISPLAY_GUARD_KEY = "championOzonDisplayAutoApplied";
  const FAVORITES_STORAGE_KEY = "gongluOzonFavorites";
  const MESSAGE_TYPE = "CHAMPION_OZON_API_DATA";
  const URL_CHANGE_TYPE = "CHAMPION_OZON_URL_CHANGE";
  const HOOK_READY_TYPE = "CHAMPION_OZON_HOOK_READY";
  const MAX_DETAIL_CACHE = 24;
  const LOGO_URL = chrome.runtime.getURL("icons/icon48.png");
  const EXTENSION_VERSION = String(chrome.runtime.getManifest?.()?.version || "").trim();
  const VERSION_LABEL = EXTENSION_VERSION ? `v${EXTENSION_VERSION}` : "";

  const state = {
    connectionMode: "desktop",
    erpConnected: false,
    erpPaired: false,
    erpAuthenticated: false,
    desktopAppName: "gongluErp",
    desktopPort: 0,
    erpBaseUrl: "http://127.0.0.1:5050",
    erpUser: null,
    favorites: [],
    favoriteBySku: new Map(),
    favoriteSearch: "",
    clearFavConfirmTimer: null,
    clearFavArmed: false,
    nativeFilters: { ...Filters.DEFAULT_NATIVE_FILTERS },
    filters: { ...Filters.DEFAULT_FILTERS },
    activeTab: "filters", // filters | matched | favorites
    detailShowFavorites: false,
    detailSearchSku: "",
    detailSearchDraft: "",
    collapsed: false,
    displayPrefs: { autoZh: null, autoCny: null },
    ozonLanguage: String(document.documentElement.lang || ""),
    ozonCurrency: "",
    displaySwitching: false,
    apiProductsBySku: new Map(),
    detailProductsBySku: new Map(),
    seenApiSeqs: new Set(),
    cardRecords: new Map(), // sku -> { el, product, matched, reasons }
    selectedSkus: new Set(), // 仅用户手动勾选（用于批量收藏）
    detailProduct: null,
    initialDocumentSku: Parser.extractSkuFromUrl(window.location.href),
    initialSsrIngested: false,
    currentDetailSku: /^\/product\/.+/i.test(window.location.pathname) ? Parser.extractSkuFromUrl(window.location.href) : "",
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

  function isLiveZh() {
    return String(state.ozonLanguage || document.documentElement.lang || "").toLowerCase().startsWith("zh");
  }

  function detectDomCurrency() {
    const scope =
      document.querySelector('[data-widget="webPrice"]') ||
      document.querySelector('[data-widget="tileGridDesktop"]') ||
      document.querySelector('[data-widget="skuShelfGoods"]') ||
      document.querySelector("main");
    const sample = Parser.cleanSpaces((scope?.innerText || "").slice(0, 6000));
    const parsed = Parser.parsePricesFromText(sample);
    return parsed.currency || "";
  }

  function getActiveCurrency() {
    if (state.ozonCurrency) return state.ozonCurrency;
    return detectDomCurrency() || "RUB";
  }

  function isLiveCny() {
    return getActiveCurrency().toUpperCase() === "CNY";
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

  function syncNativeFiltersFromCurrentUrl() {
    const fromUrl = Filters.parseOzonNativeFiltersFromUrl(window.location.href);
    state.nativeFilters = { ...Filters.DEFAULT_NATIVE_FILTERS, ...fromUrl };
    // 价格区间归口到 Ozon 原生服务端筛选，避免翻页/清空后被旧本地缓存残留价格误伤
    state.filters.minPrice = state.nativeFilters.minPrice;
    state.filters.maxPrice = state.nativeFilters.maxPrice;
  }

  function getEffectiveEvalFilters() {
    return {
      ...state.filters,
      minPrice: state.nativeFilters.minPrice,
      maxPrice: state.nativeFilters.maxPrice,
    };
  }

  function hasUnsyncedNativeChanges() {
    if (!Filters.supportsNativeFilterUrl(window.location.href)) return false;
    const targetUrl = Filters.buildOzonNativeFilterUrl(
      window.location.href,
      state.filters,
      state.nativeFilters
    );
    return targetUrl !== window.location.href;
  }

  function setFavoritesList(rawList) {
    const items = Array.isArray(rawList) ? rawList : [];
    const bySku = new Map();
    for (const raw of items) {
      if (!raw || typeof raw !== "object") continue;
      const sku = String(raw.sku || Parser.extractSkuFromUrl(raw.url || "") || "").trim();
      if (!sku) continue;
      if (!bySku.has(sku)) {
        bySku.set(sku, {
          ...raw,
          sku,
          matchedOffers: Array.isArray(raw.matchedOffers) ? raw.matchedOffers : [],
        });
      }
    }
    const sorted = Array.from(bySku.values()).sort(
      (a, b) => Number(b.savedAt || 0) - Number(a.savedAt || 0)
    );
    state.favorites = sorted;
    state.favoriteBySku = bySku;
  }

  async function saveFavoritesList(nextList) {
    setFavoritesList(nextList);
    try {
      await chrome.storage.local.set({ [FAVORITES_STORAGE_KEY]: state.favorites });
    } catch {}
  }

  async function loadPersistedUiState() {
    try {
      const stored = await chrome.storage.local.get([
        FILTER_STORAGE_KEY,
        COLLAPSED_STORAGE_KEY,
        DISPLAY_PREFS_KEY,
        FAVORITES_STORAGE_KEY,
      ]);
      if (stored[FILTER_STORAGE_KEY] && typeof stored[FILTER_STORAGE_KEY] === "object") {
        const cleanSaved = { ...stored[FILTER_STORAGE_KEY] };
        delete cleanSaved.priceCurrency;
        delete cleanSaved.minPrice;
        delete cleanSaved.maxPrice;
        delete cleanSaved.hideImported;
        cleanSaved.displayMode = Filters.normalizeDisplayMode(cleanSaved.displayMode);
        cleanSaved.deliveryDaysOp = Filters.normalizeDeliveryDaysOp(cleanSaved.deliveryDaysOp);
        state.filters = { ...Filters.DEFAULT_FILTERS, ...cleanSaved };
      }
      if (typeof stored[COLLAPSED_STORAGE_KEY] === "boolean") {
        state.collapsed = stored[COLLAPSED_STORAGE_KEY];
      }
      if (stored[DISPLAY_PREFS_KEY] && typeof stored[DISPLAY_PREFS_KEY] === "object") {
        const prefs = stored[DISPLAY_PREFS_KEY];
        state.displayPrefs = {
          autoZh: typeof prefs.autoZh === "boolean" ? prefs.autoZh : null,
          autoCny: typeof prefs.autoCny === "boolean" ? prefs.autoCny : null,
        };
      }
      setFavoritesList(stored[FAVORITES_STORAGE_KEY]);
    } catch {}
    syncNativeFiltersFromCurrentUrl();
  }

  async function persistFilters() {
    try {
      const toSave = { ...state.filters };
      delete toSave.minPrice;
      delete toSave.maxPrice;
      toSave.displayMode = Filters.normalizeDisplayMode(toSave.displayMode);
      toSave.deliveryDaysOp = Filters.normalizeDeliveryDaysOp(toSave.deliveryDaysOp);
      await chrome.storage.local.set({ [FILTER_STORAGE_KEY]: toSave });
    } catch {}
  }

  async function persistCollapsed() {
    try {
      await chrome.storage.local.set({ [COLLAPSED_STORAGE_KEY]: state.collapsed });
    } catch {}
  }

  async function persistDisplayPrefs(patch) {
    state.displayPrefs = { ...state.displayPrefs, ...patch };
    try {
      await chrome.storage.local.set({ [DISPLAY_PREFS_KEY]: state.displayPrefs });
    } catch {}
  }

  // ---------------------------------------------------------------------------
  // Ozon 原生语言（中文）与货币（CNY）查询及切换
  // ---------------------------------------------------------------------------

  async function fetchOzonDisplayState() {
    try {
      const url = `${window.location.origin}/api/entrypoint-api.bx/page/json/v2?url=${encodeURIComponent("/modal/selectLanguageCurrency/?page_changed=true")}`;
      const res = await fetch(url, { credentials: "include" });
      if (res.ok) {
        const json = await res.json();
        const ws = json?.widgetStates || {};
        const key = Object.keys(ws).find((k) => k.startsWith("currencyLanguageSelector"));
        if (key) {
          const parsed = typeof ws[key] === "string" ? JSON.parse(ws[key]) : ws[key];
          if (parsed?.currentLanguageValue) state.ozonLanguage = String(parsed.currentLanguageValue);
          if (parsed?.currentCurrencyValue) state.ozonCurrency = String(parsed.currentCurrencyValue).toUpperCase();
        }
      }
    } catch {}

    if (!state.ozonLanguage) {
      state.ozonLanguage = String(document.documentElement.lang || "");
    }
    syncDisplaySwitchesUi();
    return { language: state.ozonLanguage, currency: getActiveCurrency() };
  }

  async function postOzonComposerAction(actionName, body) {
    const res = await fetch(`${window.location.origin}/api/composer-api.bx/_action/${actionName}`, {
      method: "POST",
      credentials: "include",
      headers: {
        accept: "application/json",
        "content-type": "application/json",
        "x-o3-app-name": "dweb_client",
      },
      body: JSON.stringify(body),
    });
    if (!res.ok) {
      throw new Error(`Ozon 接口返回 HTTP ${res.status}`);
    }
    return true;
  }

  function clearOzonServiceWorkerCache() {
    try {
      if (navigator.serviceWorker && navigator.serviceWorker.controller) {
        navigator.serviceWorker.controller.postMessage({ action: "CLEAR_SW_CACHE", clearAll: true });
      }
    } catch {}
  }

  async function applyOzonNativeDisplay({ targetLocale = "", targetCurrency = "", reload = true } = {}) {
    if (!targetLocale && !targetCurrency) return { ok: true, changed: false };
    state.displaySwitching = true;
    syncDisplaySwitchesUi();
    try {
      const tasks = [];
      if (targetLocale) {
        tasks.push(postOzonComposerAction("saveLocale", { locale: targetLocale }));
      }
      if (targetCurrency) {
        tasks.push(postOzonComposerAction("changeCurrency", { currency_code: targetCurrency }));
      }
      await Promise.all(tasks);
      if (targetLocale) state.ozonLanguage = targetLocale;
      if (targetCurrency) state.ozonCurrency = targetCurrency;
      clearOzonServiceWorkerCache();
      if (reload) {
        setTimeout(() => window.location.reload(), 160);
      }
      return { ok: true, changed: true };
    } catch (err) {
      return { ok: false, error: err?.message || "切换 Ozon 页面设置失败" };
    } finally {
      state.displaySwitching = false;
      syncDisplaySwitchesUi();
    }
  }

  async function ensurePreferredDisplayOnLoad() {
    await fetchOzonDisplayState();
    const wantZh = state.displayPrefs.autoZh === true;
    const wantCny = state.displayPrefs.autoCny === true;
    const needLocale = wantZh && !isLiveZh() ? "zh-Hans" : "";
    const needCurrency = wantCny && !isLiveCny() ? "CNY" : "";
    if (!needLocale && !needCurrency) return;

    const targetSig = `${needLocale}|${needCurrency}`;
    try {
      const prevRaw = sessionStorage.getItem(DISPLAY_GUARD_KEY) || "";
      const [prevSig, prevTs] = prevRaw.split("@");
      if (prevSig === targetSig && Date.now() - Number(prevTs || 0) < 20000) {
        return;
      }
      sessionStorage.setItem(DISPLAY_GUARD_KEY, `${targetSig}@${Date.now()}`);
    } catch {}

    const labelParts = [];
    if (needLocale) labelParts.push("中文");
    if (needCurrency) labelParts.push("CNY");
    showToast(`正在按已开启开关自动将 Ozon 设为 ${labelParts.join(" + ")}...`, "info");
    const res = await applyOzonNativeDisplay({
      targetLocale: needLocale,
      targetCurrency: needCurrency,
      reload: true,
    });
    if (!res.ok) {
      showToast(`自动切换 Ozon 设置失败：${res.error}`, "warn");
    }
  }

  async function handleUserDisplayToggle(kind, enabled) {
    if (state.displaySwitching) return;
    if (kind === "zh") {
      await persistDisplayPrefs({ autoZh: Boolean(enabled) });
      const targetLocale = enabled ? "zh-Hans" : "ru";
      showToast(enabled ? "正在将 Ozon 页面设为简体中文并刷新..." : "正在将 Ozon 页面切回俄文并刷新...", "info");
      const res = await applyOzonNativeDisplay({ targetLocale, reload: true });
      if (!res.ok) {
        await persistDisplayPrefs({ autoZh: !enabled });
        syncDisplaySwitchesUi();
        showToast(`切换语言失败：${res.error}`, "error");
      }
      return;
    }

    await persistDisplayPrefs({ autoCny: Boolean(enabled) });
    const targetCurrency = enabled ? "CNY" : "RUB";
    showToast(enabled ? "正在将 Ozon 货币设为 CNY 并刷新..." : "正在将 Ozon 货币切回 RUB 并刷新...", "info");
    const res = await applyOzonNativeDisplay({ targetCurrency, reload: true });
    if (!res.ok) {
      await persistDisplayPrefs({ autoCny: !enabled });
      syncDisplaySwitchesUi();
      showToast(`切换货币失败：${res.error}`, "error");
    }
  }

  function syncDisplaySwitchesUi() {
    if (!shadowRoot) return;
    const zhEl = shadowRoot.getElementById("ce-toggle-zh");
    const cnyEl = shadowRoot.getElementById("ce-toggle-cny");
    const currTag = shadowRoot.getElementById("ce-currency-tag");
    const activeCurr = getActiveCurrency();

    if (zhEl) {
      zhEl.checked = isLiveZh();
      zhEl.disabled = state.displaySwitching;
    }
    if (cnyEl) {
      cnyEl.checked = isLiveCny();
      cnyEl.disabled = state.displaySwitching;
    }
    if (currTag) {
      currTag.textContent = `当前币种: ${activeCurr} ${Parser.currencySymbol(activeCurr)}`;
    }
  }

  async function syncErpContext(forceRefresh = false) {
    const res = await sendBackground({ action: "GET_CONTEXT", forceRefresh });
    if (!res || !res.ok) return;
    state.connectionMode = res.mode || res.settings?.connectionMode || "desktop";
    state.erpBaseUrl = res.settings?.erpBaseUrl || state.erpBaseUrl;
    state.erpConnected = Boolean(res.session?.reachable);
    state.erpPaired = res.session?.paired !== false;
    state.erpAuthenticated = Boolean(res.session?.authenticated);
    state.desktopAppName = res.desktop?.appName || "gongluErp";
    state.desktopPort = Number(res.desktop?.port || 0);
    state.erpUser = res.session?.user || null;
    renderPanelHeaderAndStats();
  }

  function setCachedDetailProduct(sku, detail) {
    const key = String(sku || "").trim();
    if (!key || !detail) return;
    if (state.detailProductsBySku.has(key)) {
      state.detailProductsBySku.delete(key);
    }
    state.detailProductsBySku.set(key, detail);
    while (state.detailProductsBySku.size > MAX_DETAIL_CACHE) {
      const oldestKey = state.detailProductsBySku.keys().next().value;
      state.detailProductsBySku.delete(oldestKey);
    }
  }

  function ingestWidgetStates(widgetStates, sourceUrl = "", meta = {}) {
    if (!widgetStates || typeof widgetStates !== "object") return;
    const pageIsGlobal = Filters.isGlobalContextUrl(window.location.href);
    const pageCurrency = state.ozonCurrency || detectDomCurrency() || "RUB";
    const catalogItems = Parser.parseCatalogWidgetStates(widgetStates, {
      origin: window.location.origin,
      pageIsGlobal,
      pageCurrency,
    });
    for (const [sku, item] of catalogItems.entries()) {
      const prev = state.apiProductsBySku.get(sku);
      state.apiProductsBySku.set(sku, prev ? Parser.mergeProductData(prev, item) : item);
    }

    // 严格校验 API 响应对应的商品 SKU，防止弹窗/推荐/旧规格延迟响应串入当前详情
    const route = Parser.extractDetailRouteFromApiUrl(sourceUrl, meta);
    if (route.isDetail && route.sku) {
      const targetSku = route.sku;
      const targetUrl = route.innerPath
        ? `${window.location.origin}${route.innerPath}`
        : `${window.location.origin}/product/${targetSku}/`;
      const detail = Parser.parseDetailWidgetStates(widgetStates, {
        sku: targetSku,
        url: targetUrl,
        origin: window.location.origin,
        pageIsGlobal: Filters.isGlobalContextUrl(meta?.pageUrl || window.location.href),
        pageCurrency,
      });
      if (detail) {
        const existing = state.detailProductsBySku.get(targetSku) || null;
        const merged = Parser.mergeProductData(existing, detail);
        setCachedDetailProduct(targetSku, merged);
        if (isProductDetailPage() && Parser.extractSkuFromUrl(window.location.href) === targetSku) {
          const currentBase = state.detailProduct && state.detailProduct.sku === targetSku ? state.detailProduct : null;
          state.detailProduct = currentBase && currentBase.source === "dom_detail"
            ? Parser.mergeProductData(currentBase, merged)
            : merged;
          renderDetailSection();
        }
      }
    }
    syncDisplaySwitchesUi();
    if (catalogItems.size > 0 || (route.isDetail && route.sku)) {
      scheduleScan();
    }
  }

  function handleUrlChange() {
    const nextUrl = window.location.href;
    if (nextUrl === state.currentUrl) return;
    const prevWasDetail = isProductDetailPage(state.currentUrl);
    const nextIsDetail = isProductDetailPage(nextUrl);
    const prevSku = state.currentDetailSku;
    const nextSku = nextIsDetail ? Parser.extractSkuFromUrl(nextUrl) : "";
    state.currentUrl = nextUrl;
    state.currentDetailSku = nextSku;

    if (prevWasDetail && nextIsDetail && prevSku && prevSku === nextSku) {
      // 同 SKU 仅 query/hash 变化（如滚动锚点、参数微调），保留已解析详情不误清
      return;
    }

    if (nextIsDetail) {
      // SPA 切规格/切详情禁止重读初始 SSR <script id="state-...">（该标签保留首次打开页面的旧 SKU 数据）
      state.detailProduct = nextSku ? (state.detailProductsBySku.get(nextSku) || null) : null;
      state.detailSearchSku = "";
      state.detailSearchDraft = "";
      state.detailShowFavorites = false;
      state.selectedSkus.clear();
      state.cardRecords.clear();
      renderPanelMode();
      renderDetailSection();
      scheduleScan();
      return;
    }

    state.detailProduct = null;
    state.detailSearchSku = "";
    state.detailSearchDraft = "";
    state.detailShowFavorites = false;
    state.selectedSkus.clear();
    state.cardRecords.clear();
    syncNativeFiltersFromCurrentUrl();
    syncInputsFromState();
    scheduleScan();
  }

  window.addEventListener("message", (event) => {
    if (event.source !== window || event.origin !== window.location.origin) return;
    const msg = event.data;
    if (!msg) return;
    if (msg.type === URL_CHANGE_TYPE) {
      handleUrlChange();
      return;
    }
    if (msg.type !== MESSAGE_TYPE || !msg.payload) return;
    if (typeof msg.seq === "number") {
      if (state.seenApiSeqs.has(msg.seq)) return;
      state.seenApiSeqs.add(msg.seq);
      if (state.seenApiSeqs.size > 200) {
        const first = state.seenApiSeqs.values().next().value;
        state.seenApiSeqs.delete(first);
      }
    }
    ingestWidgetStates(msg.payload.widgetStates, msg.url, {
      seo: msg.payload.seo,
      pageInfo: msg.payload.pageInfo,
      pageUrl: msg.pageUrl || "",
    });
  });

  try {
    window.postMessage({ type: HOOK_READY_TYPE }, window.location.origin);
  } catch {}

  function ingestInitialSsrStates() {
    if (state.initialSsrIngested) return;
    state.initialSsrIngested = true;
    const ssrStates = Parser.extractSsrWidgetStates(document);
    if (Object.keys(ssrStates).length > 0) {
      const initialUrl = state.initialDocumentSku
        ? `${window.location.origin}/product/${state.initialDocumentSku}/`
        : window.location.href;
      ingestWidgetStates(ssrStates, initialUrl, { pageUrl: window.location.href });
    }
  }

  function countDistinctSkus(container) {
    const productLinks = container.querySelectorAll('a[href*="/product/"]');
    const skus = new Set();
    for (const a of productLinks) {
      if (a.closest("[data-champion-ozon-badge]")) continue;
      const sku = Parser.extractSkuFromUrl(a.getAttribute("href") || "");
      if (sku) skus.add(sku);
      if (skus.size > 1) break;
    }
    return skus.size;
  }

  function findProductCardContainer(link) {
    const tileRoot = link.closest(".tile-root");
    if (tileRoot && !tileRoot.closest("header, footer, nav, [data-champion-ozon-host]")) {
      if (countDistinctSkus(tileRoot) === 1 && tileRoot.querySelector("img")) {
        const rect = tileRoot.getBoundingClientRect();
        if (rect.width >= 120 && rect.height >= 150 && rect.width <= 1100) {
          return tileRoot;
        }
      }
    }

    let node = link.parentElement;
    for (let depth = 0; depth < 8 && node && node !== document.body; depth += 1) {
      const tag = node.tagName;
      if (tag === "HEADER" || tag === "FOOTER" || tag === "NAV" || tag === "MAIN") break;
      const skuCount = countDistinctSkus(node);
      if (skuCount > 1) break;
      if (skuCount === 1 && node.querySelector("img")) {
        const rect = node.getBoundingClientRect();
        const cs = window.getComputedStyle(node);
        const isRowFlex = cs.display.includes("flex") && cs.flexDirection === "row";
        if (!isRowFlex && rect.width >= 130 && rect.height >= 160 && rect.width <= 1100) {
          return node;
        }
      }
      node = node.parentElement;
    }
    return null;
  }

  function discoverCatalogCards() {
    const anchors = document.querySelectorAll('a[href*="/product/"]');
    const seenEl = new Set();
    const bySku = new Map();
    for (const anchor of anchors) {
      if (anchor.closest("header, footer, nav, [data-champion-ozon-host], [data-champion-ozon-badge]")) continue;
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

  function getFavoriteRecord(productOrSku) {
    const sku =
      typeof productOrSku === "string"
        ? productOrSku
        : String(productOrSku?.sku || Parser.extractSkuFromUrl(productOrSku?.url || "") || "");
    return sku ? state.favoriteBySku.get(sku) || null : null;
  }

  function isProductFavorited(productOrSku) {
    return Boolean(getFavoriteRecord(productOrSku));
  }

  function extractStrikethroughPricesFromElement(root) {
    const out = [];
    if (!root) return out;
    const nodes = root.querySelectorAll("s, del, span, div");
    for (const el of nodes) {
      if (el.children.length > 0 && el.tagName !== "S" && el.tagName !== "DEL") continue;
      const text = Parser.cleanSpaces(el.textContent || "");
      if (!text || text.length > 36) continue;
      let struck = el.tagName === "S" || el.tagName === "DEL";
      if (!struck) {
        try {
          const style = window.getComputedStyle(el);
          const dec = style.textDecorationLine || style.textDecoration || "";
          struck = dec.includes("line-through");
        } catch {}
      }
      if (!struck) continue;
      const parsed = Parser.parsePricesFromText(text);
      for (const m of parsed.matches) out.push(m.value);
    }
    return out;
  }

  function extractSellerNameFromAnchor(a) {
    if (!a) return "";
    const titleAttr = Parser.cleanSpaces(a.getAttribute("title") || "");
    if (Parser.isLikelySellerName(titleAttr)) return titleAttr;
    const rawLines = String(a.innerText || a.textContent || "")
      .split(/\r?\n+/)
      .map((s) => Parser.cleanSpaces(s).replace(/(?:去商店|转到|进入店铺|перейти\s+в\s+магазин)$/i, "").trim())
      .filter(Boolean);
    for (const line of rawLines) {
      if (Parser.isLikelySellerName(line)) return line;
    }
    return "";
  }

  function extractSellerNameFromDom() {
    const sellerEl = document.querySelector('[data-widget="webCurrentSeller"]');
    if (sellerEl) {
      const links = sellerEl.querySelectorAll('a[href*="/seller/"]');
      for (const a of links) {
        const candidate = extractSellerNameFromAnchor(a);
        if (candidate) return candidate;
      }
      const lines = String(sellerEl.innerText || "")
        .split(/\r?\n+/)
        .map((s) => Parser.cleanSpaces(s))
        .filter(Boolean);
      for (const line of lines) {
        if (Parser.isLikelySellerName(line)) return line;
      }
    }
    const fallbackLinks = document.querySelectorAll(
      '[data-widget="webStickyColumn"] a[href*="/seller/"], [data-widget="webPdpGrid"] a[href*="/seller/"]'
    );
    for (const a of fallbackLinks) {
      if (a.closest('header, footer, nav, [data-widget="paginator"], [data-champion-ozon-host]')) continue;
      const candidate = extractSellerNameFromAnchor(a);
      if (candidate) return candidate;
    }
    return "";
  }

  function extractCharacteristicsFromDom(detail) {
    const containers = [
      { el: document.querySelector('[data-widget="webShortCharacteristics"]'), allowOverwrite: false },
      { el: document.querySelector('[data-widget="webCharacteristics"]'), allowOverwrite: true },
    ];
    for (const { el, allowOverwrite } of containers) {
      if (!el) continue;
      for (const dl of el.querySelectorAll("dl")) {
        const dt = dl.querySelector("dt");
        const dd = dl.querySelector("dd");
        if (!dt || !dd) continue;
        const name = Parser.cleanSpaces(dt.textContent || "");
        const val = Parser.cleanSpaces(dd.textContent || "");
        if (name && val) {
          Parser.applyAttributeToDetail(detail, name, val, {
            recordAttribute: true,
            allowOverwrite,
          });
        }
      }
    }
    // 规格选择器（如 "商品重量，克: 150"）仅在参数表未提供重量/尺寸时作补充
    if (!detail.weight_kg || !detail.dimensions.length_cm) {
      const aspectsEl = document.querySelector('[data-widget="webAspects"]');
      if (aspectsEl) {
        for (const group of aspectsEl.querySelectorAll(":scope > div > div, :scope > div")) {
          const labelMatch = Parser.cleanSpaces(group.textContent || "").match(/^([^:：\n]{2,32})[:：]/);
          if (!labelMatch) continue;
          const label = labelMatch[1];
          if (!/(?:вес|weight|重量|净重|毛重|размер|габарит|尺寸|длина|长度|ширина|宽度|высота|高度)/i.test(label)) {
            continue;
          }
          const activeEl = group.querySelector('[aria-pressed="true"], [aria-selected="true"], [aria-checked="true"], [aria-current="true"], [data-active="true"], [data-selected="true"]');
          if (!activeEl) continue;
          const valLines = String(activeEl.innerText || "")
            .split(/\n+/)
            .map((s) => Parser.cleanSpaces(s))
            .filter((s) => s && !/[¥￥₽$€]/.test(s) && !/优势|скидк|выгод/i.test(s));
          if (valLines.length > 0) {
            Parser.applyAttributeToDetail(detail, label, valLines[0], {
              recordAttribute: false,
              allowOverwrite: false,
            });
          }
        }
      }
    }
  }

  function buildDetailProductFromDomFallback() {
    const sku = Parser.extractSkuFromUrl(window.location.href);
    const h1 = document.querySelector('[data-widget="webProductHeading"] h1, h1');
    const title = Parser.cleanSpaces(
      h1 ? h1.textContent : document.title.replace(/\s*(?:——|—|-)\s*(?:купить|在OZON).*$/i, "")
    );
    // 价格严格限定在 webPrice 容器，禁止扫整页 main（防止误抓 15,76 ¥/100 克 单价、优惠券或推荐商品）
    const priceEl = document.querySelector('[data-widget="webPrice"]');
    const priceParsed = priceEl
      ? Parser.parseWebPriceBlock(priceEl.innerText || "", extractStrikethroughPricesFromElement(priceEl))
      : { price: null, regularPrice: null, cardPrice: null, originalPrice: null, currency: "" };
    const currency = priceParsed.currency || (priceParsed.price !== null ? getActiveCurrency() : "");

    // 图片严格限定在主图画廊容器，避免混入推荐商品和店铺头像
    const imgs = [];
    const galleryEl = document.querySelector('[data-widget="webGallery"], [data-widget="webProductGallery"]');
    if (galleryEl) {
      for (const img of galleryEl.querySelectorAll('img[src*="ozone.ru"], img[src*="ozon.ru"], img[data-src*="ozone.ru"], img[data-src*="ozon.ru"]')) {
        const src = img.getAttribute("src") || img.getAttribute("data-src") || "";
        const upgraded = Parser.upgradeImageUrl(src);
        if (upgraded && Parser.isValidProductImage(upgraded) && !imgs.includes(upgraded)) {
          imgs.push(upgraded);
        }
        if (imgs.length >= 20) break;
      }
    }

    // 发货地/时效严格限定在配送、加购与清关容器，避免被营销横幅或推荐商品 "明天达" 污染
    const deliverySelectors = [
      '[data-widget="webDelivery"]',
      '[data-widget="webAddToCart"]',
      '[data-widget="webCustoms"]',
      '[data-widget="webCrossborder"]',
    ];
    const deliveryParts = [];
    for (const sel of deliverySelectors) {
      for (const node of document.querySelectorAll(sel)) {
        const t = Parser.cleanSpaces(node.innerText || "");
        if (t) deliveryParts.push(t);
      }
    }
    const deliveryScopeText = deliveryParts.join(" | ");
    const originInfo = deliveryScopeText
      ? Parser.classifyOrigin(deliveryScopeText, {
          pageIsGlobal: Filters.isGlobalContextUrl(window.location.href),
        })
      : { origin: "unknown", originLabel: "未明确", originReason: "", deliveryDays: null };

    // 评分/评论严格限定在当前商品评分 widget，识别 "没有评论 / Нет отзывов" 防止误抓推荐商品评分
    const scoreEl = document.querySelector(
      '[data-widget="webSingleProductScore"], [data-widget="webReviewProductScore"], [data-widget="webProductScore"]'
    );
    let rating = null;
    let reviewsCount = null;
    let noReviews = false;
    if (scoreEl) {
      const scoreText = Parser.cleanSpaces(scoreEl.innerText || "");
      if (Parser.hasNoReviewsText(scoreText)) {
        noReviews = true;
        reviewsCount = 0;
        rating = null;
      } else {
        rating = Parser.parseRating(scoreText);
        reviewsCount = Parser.parseReviewsCount(scoreText);
      }
    }

    const sellerName = extractSellerNameFromDom();
    const otherOffersEls = document.querySelectorAll(
      '[data-widget="webBestSeller"], [data-widget="webOtherOffers"], [data-widget="webOtherSellers"], [data-widget="webCheapestOffer"]'
    );
    let otherSellersInfo = { count: null, minPrice: null, minPriceCurrency: "", hasCheaperOrFaster: false };
    for (const el of otherOffersEls) {
      const parsed = Parser.extractOtherSellersFromText(el.innerText || "", {
        requireMarker: el.getAttribute("data-widget") === "webBestSeller",
      });
      if (parsed.count !== null || parsed.minPrice !== null) {
        otherSellersInfo = parsed;
        if (parsed.count !== null) break;
      }
    }

    const detail = {
      sku,
      url: Parser.canonicalProductUrl(window.location.href),
      title: title || `Ozon 商品 ${sku}`,
      price: priceParsed.price,
      regularPrice: priceParsed.regularPrice,
      cardPrice: priceParsed.cardPrice,
      originalPrice: priceParsed.originalPrice,
      priceRub: currency === "RUB" ? priceParsed.price : null,
      originalPriceRub: currency === "RUB" ? priceParsed.originalPrice : null,
      currency,
      rating,
      reviewsCount,
      noReviews,
      brand: "",
      model: "",
      material: "",
      weight_kg: "",
      dimensions: {},
      attributes: {},
      sellerName,
      origin: originInfo.origin,
      originLabel: originInfo.originLabel,
      originReason: originInfo.originReason,
      deliveryDays: originInfo.deliveryDays,
      deliveryText: originInfo.originReason,
      images: imgs,
      mainImage: imgs[0] || "",
      otherSellersCount: otherSellersInfo.count,
      otherSellersMinPrice: otherSellersInfo.minPrice,
      otherSellersCurrency: otherSellersInfo.minPriceCurrency || currency,
      otherSellersHasCheaper: Boolean(otherSellersInfo.hasCheaperOrFaster),
      source: "dom_detail",
    };
    extractCharacteristicsFromDom(detail);
    return detail;
  }

  function buildOzonSearchRef(product, searchType, searchQuery = "") {
    if (!product) return null;
    const sku = String(product.sku || Parser.extractSkuFromUrl(product.url || "") || "").trim();
    const price = product.regularPrice ?? product.price ?? product.cardPrice ?? product.priceRub ?? null;
    const currency = String(product.currency || getActiveCurrency() || "RUB").toUpperCase();
    return {
      sku,
      url: Parser.canonicalProductUrl(product.url || (sku ? `https://www.ozon.ru/product/${sku}/` : "")),
      title: Parser.cleanSpaces(product.title || (sku ? `Ozon 商品 ${sku}` : "")),
      price,
      regularPrice: product.regularPrice ?? null,
      cardPrice: product.cardPrice ?? null,
      currency,
      priceLabel: Parser.formatPrice(price, currency),
      mainImage: Parser.upgradeImageUrl(product.mainImage || (product.images && product.images[0]) || ""),
      originLabel: String(product.originLabel || ""),
      rating: product.rating ?? null,
      reviewsCount: product.reviewsCount ?? null,
      searchType,
      searchQuery: String(searchQuery || "").trim(),
      openedAt: Date.now(),
    };
  }

  async function prepareOzonImageFor1688(imageUrl) {
    const fetched = await sendBackground({ action: "FETCH_IMAGE_BASE64", imageUrl });
    if (!fetched?.ok || !fetched.base64) {
      return { preparedImageDataUrl: "", copied: false };
    }
    const binary = atob(fetched.base64);
    const bytes = new Uint8Array(binary.length);
    for (let i = 0; i < binary.length; i += 1) bytes[i] = binary.charCodeAt(i);
    const blob = new Blob([bytes], { type: fetched.contentType || "image/jpeg" });
    const bitmap = await createImageBitmap(blob);
    try {
      const maxSide = 1000;
      const scale = Math.min(1, maxSide / Math.max(bitmap.width || 1, bitmap.height || 1));
      const w = Math.max(1, Math.round(bitmap.width * scale));
      const h = Math.max(1, Math.round(bitmap.height * scale));
      const canvas = document.createElement("canvas");
      canvas.width = w;
      canvas.height = h;
      const ctx = canvas.getContext("2d");
      ctx.fillStyle = "#ffffff";
      ctx.fillRect(0, 0, w, h);
      ctx.drawImage(bitmap, 0, 0, w, h);

      let preparedImageDataUrl = "";
      try {
        preparedImageDataUrl = canvas.toDataURL("image/jpeg", 0.9);
      } catch {}

      let copied = false;
      try {
        if (navigator.clipboard && window.ClipboardItem) {
          const pngBlob = await new Promise((resolve) => canvas.toBlob(resolve, "image/png"));
          if (pngBlob) {
            await navigator.clipboard.write([new ClipboardItem({ "image/png": pngBlob })]);
            copied = true;
          }
        }
      } catch {}
      return { preparedImageDataUrl, copied };
    } finally {
      bitmap.close?.();
    }
  }

  async function handleImageSearch1688(product) {
    const imgUrl = product?.mainImage || (product?.images && product.images[0]) || "";
    if (!imgUrl) {
      showToast("未找到商品主图，无法图搜", "warn");
      return;
    }
    showToast("正在读取主图并打开 1688 自动搜图...", "info");
    let preparedImageDataUrl = "";
    let copied = false;
    try {
      const prepared = await prepareOzonImageFor1688(imgUrl);
      preparedImageDataUrl = prepared.preparedImageDataUrl;
      copied = prepared.copied;
    } catch {}
    const keyword = Parser.build1688TitleQuery(product.title || "");
    await sendBackground({
      action: "OPEN_1688_IMAGE_SEARCH",
      imageUrl: imgUrl,
      preparedImageDataUrl,
      keyword,
      ozonRef: buildOzonSearchRef(product, "image", keyword),
    });
    showToast(
      copied
        ? "已打开 1688 图搜，将自动上传主图（主图已同时复制备用）"
        : "已打开 1688 图搜，将自动上传主图搜索同款",
      "success"
    );
  }

  async function handleTitleSearch1688(product, customQuery = "") {
    const rawInput = Parser.cleanSpaces(customQuery);
    const query = rawInput || Parser.build1688TitleQuery(product?.title || "");
    if (!query) {
      showToast("未识别到商品标题，无法在 1688 搜索", "warn");
      return;
    }
    await sendBackground({
      action: "OPEN_1688_TITLE_SEARCH",
      keyword: query,
      ozonRef: buildOzonSearchRef(product, "title", query),
    });
    if (Parser.isMostlyCyrillic(query)) {
      showToast("已打开 1688 标题搜索（当前为俄文标题，建议开启顶部「中文」开关后再搜）", "warn");
    } else {
      showToast(`已在 1688 搜索：${query.slice(0, 26)}`, "success");
    }
  }

  async function toggleFavoriteProduct(product) {
    if (!product) return { ok: false };
    const sku = String(product.sku || Parser.extractSkuFromUrl(product.url || "") || "").trim();
    if (!sku) {
      showToast("未识别到商品 SKU，无法收藏", "warn");
      return { ok: false };
    }
    const existing = state.favoriteBySku.get(sku);
    if (existing) {
      await saveFavoritesList(state.favorites.filter((item) => item.sku !== sku));
      showToast(`已取消收藏：${(existing.title || sku).slice(0, 24)}`, "info");
    } else {
      const record = Parser.buildFavoriteRecord(
        { ...product, sku, currency: product.currency || getActiveCurrency() },
        null
      );
      await saveFavoritesList([record, ...state.favorites]);
      state.selectedSkus.delete(sku);
      showToast(`已收藏：${record.title.slice(0, 26)}`, "success");
    }
    refreshAllCardBadges();
    renderFavoritesView();
    if (isProductDetailPage()) renderDetailSection();
    return { ok: true, favorited: !existing };
  }

  async function removeFavoriteBySku(sku) {
    const cleanSku = String(sku || "").trim();
    if (!cleanSku) return;
    const existing = state.favoriteBySku.get(cleanSku);
    if (!existing) return;
    await saveFavoritesList(state.favorites.filter((item) => item.sku !== cleanSku));
    showToast(`已移除收藏：${(existing.title || cleanSku).slice(0, 24)}`, "info");
    refreshAllCardBadges();
    renderFavoritesView();
    if (isProductDetailPage()) renderDetailSection();
  }

  async function favoriteSelectedBatch() {
    const skus = Array.from(state.selectedSkus).filter((sku) => state.cardRecords.has(sku));
    if (!skus.length) {
      showToast("请先手动勾选要收藏的商品", "warn");
      return;
    }
    const nextBySku = new Map(state.favoriteBySku);
    let added = 0;
    let updated = 0;
    const nowBase = Date.now();
    skus.forEach((sku, idx) => {
      const record = state.cardRecords.get(sku);
      if (!record) return;
      const existing = nextBySku.get(sku) || null;
      const built = Parser.buildFavoriteRecord(
        { ...record.product, sku, currency: record.product.currency || getActiveCurrency() },
        existing
      );
      if (!existing) {
        built.savedAt = nowBase + (skus.length - idx);
        added += 1;
      } else {
        updated += 1;
      }
      nextBySku.set(sku, built);
      state.selectedSkus.delete(sku);
    });
    await saveFavoritesList(Array.from(nextBySku.values()));
    refreshAllCardBadges();
    renderFavoritesView();
    const tip = updated > 0
      ? `批量收藏完成：新增 ${added} 件，刷新 ${updated} 件`
      : `批量收藏完成：已收藏 ${added} 件 Ozon 商品`;
    showToast(tip, "success");
  }

  function exportFavoritesJson() {
    if (!state.favorites.length) {
      showToast("当前没有可导出的收藏商品", "warn");
      return;
    }
    const blob = new Blob([JSON.stringify(state.favorites, null, 2)], {
      type: "application/json;charset=utf-8",
    });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    const stamp = new Date().toISOString().slice(0, 10);
    a.href = url;
    a.download = `ozon-favorites-${stamp}.json`;
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    showToast(`已导出 ${state.favorites.length} 条收藏记录`, "success");
  }

  async function handleClearAllFavorites() {
    if (!state.favorites.length) {
      showToast("收藏夹已是空的", "info");
      return;
    }
    if (!state.clearFavArmed) {
      state.clearFavArmed = true;
      renderFavoritesView();
      if (state.clearFavConfirmTimer) clearTimeout(state.clearFavConfirmTimer);
      state.clearFavConfirmTimer = setTimeout(() => {
        state.clearFavArmed = false;
        renderFavoritesView();
      }, 3500);
      showToast("再次点击「确认清空」将清空全部本地收藏", "warn");
      return;
    }
    state.clearFavArmed = false;
    if (state.clearFavConfirmTimer) clearTimeout(state.clearFavConfirmTimer);
    await saveFavoritesList([]);
    refreshAllCardBadges();
    renderFavoritesView();
    if (isProductDetailPage()) renderDetailSection();
    showToast("已清空全部 Ozon 收藏", "info");
  }

  /**
   * 防风控核心：绝不对商品卡使用 display:none！
   * Ozon 使用 infiniteVirtualPaginator（virtualScroll），一旦卡片高度塌缩会把分页哨兵拉进视口导致连刷 page=2,3,4...。
   * 无论选择「置灰弱化」还是「占位隐藏（visibility:hidden）」，均严格保持原卡片在文档流中的占位高度不变。
   */
  function applyVisualFilterToCard(record) {
    const el = record.el;
    if (!el || !el.isConnected) return;
    const onHomePage = Filters.isOzonHomePage(window.location.href);
    const effectiveFilters = getEffectiveEvalFilters();
    const active = !onHomePage && Filters.hasActiveFilters(effectiveFilters);

    // 永远保持原有 display，绝不塌缩虚拟列表高度
    el.style.display = "";

    if (!active || record.matched) {
      el.style.visibility = "";
      el.style.pointerEvents = "";
      el.style.opacity = "";
      el.style.filter = "";
      el.style.outline = active && record.matched ? "2px solid rgba(22, 163, 74, 0.45)" : "";
      el.style.borderRadius = active && record.matched ? "8px" : "";
      return;
    }

    el.style.outline = "";
    const mode = Filters.normalizeDisplayMode(state.filters.displayMode);
    if (mode === "placeholder") {
      el.style.visibility = "hidden";
      el.style.pointerEvents = "none";
      el.style.opacity = "";
      el.style.filter = "";
    } else {
      el.style.visibility = "";
      el.style.pointerEvents = "";
      el.style.opacity = "0.22";
      el.style.filter = "grayscale(0.78)";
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
        "width: 100%;",
        "box-sizing: border-box;",
        "flex-shrink: 0;",
        "margin: auto 0 0;",
        "margin-top: 6px;",
        "padding: 6px;",
        "border-radius: 7px;",
        "background: #fafafa;",
        "border: 1px solid #e4e4e7;",
        "font-family: Inter, system-ui, -apple-system, BlinkMacSystemFont, 'Segoe UI', 'PingFang SC', 'Microsoft YaHei', sans-serif;",
        "font-size: 11px;",
        "line-height: 1.35;",
        "color: #09090b;",
        "display: flex;",
        "flex-direction: column;",
        "gap: 4px;",
        "position: relative;",
        "z-index: 4;",
      ].join("");
      strip.addEventListener("click", (e) => e.stopPropagation());
      el.appendChild(strip);
    }

    const favRecord = getFavoriteRecord(sku);
    const favorited = Boolean(favRecord);
    const matched1688Count = Array.isArray(favRecord?.matchedOffers) ? favRecord.matchedOffers.length : 0;
    const checked = state.selectedSkus.has(sku);
    const priceLabel = Parser.formatPrice(product.price ?? product.priceRub, product.currency || getActiveCurrency());
    const renderKey = [
      favorited ? 1 : 0,
      matched1688Count,
      checked ? 1 : 0,
      product.origin || "",
      product.originReason || "",
      product.deliveryDays ?? "",
      product.isAd ? 1 : 0,
      priceLabel,
      product.rating ?? "",
      product.reviewsCount ?? "",
    ].join("|");
    if (strip.dataset.ceRenderKey === renderKey) {
      return;
    }
    strip.dataset.ceRenderKey = renderKey;

    const originColors = {
      china_global: { bg: "#fffbeb", fg: "#b45309", border: "#fde68a" },
      local_ru: { bg: "#eff6ff", fg: "#1d4ed8", border: "#bfdbfe" },
      unknown: { bg: "#f4f4f5", fg: "#52525b", border: "#e4e4e7" },
    };
    const palette = originColors[product.origin] || originColors.unknown;
    const deliveryBadge =
      product.deliveryDays !== null && product.deliveryDays !== undefined
        ? `<span style="padding:1px 4px;border-radius:3px;background:#f4f4f5;color:#3f3f46;border:1px solid #e4e4e7;white-space:nowrap;">${product.deliveryDays === 0 ? "今日达" : product.deliveryDays === 1 ? "明日达" : `约${product.deliveryDays}天`}</span>`
        : "";
    const priceBadge = priceLabel
      ? `<span style="font-weight:700;color:#15803d;white-space:nowrap;">${escapeHtml(priceLabel)}</span>`
      : "";
    const adBadge = product.isAd
      ? `<span style="padding:1px 4px;border-radius:3px;background:#fff1f2;color:#be123c;border:1px solid #fecdd3;white-space:nowrap;">广告</span>`
      : "";
    const matched1688Badge = matched1688Count > 0
      ? `<span style="padding:1px 4px;border-radius:3px;background:#f0fdf4;color:#15803d;border:1px solid #bbf7d0;white-space:nowrap;" title="已关联 ${matched1688Count} 个 1688 已采集货源">已采1688</span>`
      : "";
    const ratingBits = [];
    if (product.rating !== null && product.rating !== undefined) ratingBits.push(`★${product.rating}`);
    if (product.reviewsCount !== null && product.reviewsCount !== undefined) ratingBits.push(`${product.reviewsCount}评`);
    const favBtnStyle = favorited
      ? "background:#fffbeb;color:#b45309;border:1px solid #fcd34d;"
      : "background:#11763e;color:#ffffff;border:1px solid #11763e;";

    strip.innerHTML = `
      <div style="display:flex;align-items:center;justify-content:space-between;gap:4px;flex-wrap:wrap;">
        <div style="display:flex;align-items:center;gap:3px;flex-wrap:wrap;min-width:0;">
          <input type="checkbox" data-ce-check="1" ${checked ? "checked" : ""} style="margin:0;width:13px;height:13px;cursor:pointer;accent-color:#16a34a;flex:0 0 auto;" title="手动勾选用于批量收藏" />
          <span style="padding:1px 5px;border-radius:3px;font-weight:600;white-space:nowrap;background:${palette.bg};color:${palette.fg};border:1px solid ${palette.border};" title="${escapeHtml(product.originReason || "")}">${escapeHtml(product.originLabel || "未明确")}</span>
          ${deliveryBadge}
          ${adBadge}
          ${matched1688Badge}
        </div>
        ${priceBadge}
      </div>
      <div style="display:flex;align-items:center;justify-content:space-between;gap:4px;color:#60616a;font-size:11px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">
        <span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">SKU ${escapeHtml(sku)}${ratingBits.length ? " · " + escapeHtml(ratingBits.join(" ")) : ""}</span>
      </div>
      <div style="display:grid;grid-template-columns:1fr 1fr 1fr;gap:3px;">
        <button type="button" data-ce-img-search="1" title="复制主图并打开 1688 图搜" style="padding:4px 3px;border-radius:6px;border:1px solid #d4d4d8;background:#ffffff;color:#3f3f46;font-size:10.5px;font-weight:600;cursor:pointer;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">图搜</button>
        <button type="button" data-ce-title-search="1" title="用商品标题在 1688 搜索同款" style="padding:4px 3px;border-radius:6px;border:1px solid #d4d4d8;background:#ffffff;color:#3f3f46;font-size:10.5px;font-weight:600;cursor:pointer;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">标题搜</button>
        <button type="button" data-ce-fav="1" title="${favorited ? "点击取消收藏" : "收藏到插件本地选品夹"}" style="padding:4px 3px;border-radius:6px;font-size:10.5px;font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;cursor:pointer;${favBtnStyle}">
          ${favorited ? "★已收藏" : "☆收藏"}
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
        if (state.activeTab === "matched") renderMatchedListView();
      });
    }
    const imgSearchBtn = strip.querySelector("[data-ce-img-search]");
    if (imgSearchBtn) {
      imgSearchBtn.addEventListener("click", (e) => {
        e.preventDefault();
        e.stopPropagation();
        handleImageSearch1688(product);
      });
    }
    const titleSearchBtn = strip.querySelector("[data-ce-title-search]");
    if (titleSearchBtn) {
      titleSearchBtn.addEventListener("click", (e) => {
        e.preventDefault();
        e.stopPropagation();
        handleTitleSearch1688(product);
      });
    }
    const favBtn = strip.querySelector("[data-ce-fav]");
    if (favBtn) {
      favBtn.addEventListener("click", (e) => {
        e.preventDefault();
        e.stopPropagation();
        toggleFavoriteProduct(product);
      });
    }
  }

  function refreshAllCardBadges() {
    const context = {
      favoriteSkus: new Set(state.favoriteBySku.keys()),
    };
    const evalFilters = getEffectiveEvalFilters();
    for (const [sku, record] of state.cardRecords.entries()) {
      if (!record.el || !record.el.isConnected) {
        state.cardRecords.delete(sku);
        continue;
      }
      const evaluation = Filters.evaluateProduct(record.product, evalFilters, context);
      record.matched = evaluation.matched;
      record.reasons = evaluation.reasons;
      applyVisualFilterToCard(record);
      updateCardBadge(sku);
    }
    renderPanelHeaderAndStats();
    if (state.activeTab === "matched") renderMatchedListView();
  }

  function scanPage() {
    if (isProductDetailPage()) {
      const domDetail = buildDetailProductFromDomFallback();
      const apiCached = domDetail.sku ? (state.detailProductsBySku.get(domDetail.sku) || null) : null;
      if (apiCached) {
        // API 数据为主，DOM 负责补齐懒加载后渲染出的卖家/跨境配送/参数/重量等缺失项
        state.detailProduct = Parser.mergeProductData(domDetail, apiCached);
      } else if (state.detailProduct && state.detailProduct.sku === domDetail.sku) {
        // 同为 DOM 兜底时，用最新 DOM 刷新旧 DOM，防止早期半渲染结果锁死
        state.detailProduct = state.detailProduct.source === "detail_api"
          ? Parser.mergeProductData(domDetail, state.detailProduct)
          : Parser.mergeProductData(state.detailProduct, domDetail);
      } else {
        state.detailProduct = domDetail;
      }
      renderPanelMode();
      renderDetailSection();
      return;
    }

    renderPanelMode();
    const pageIsGlobal = Filters.isGlobalContextUrl(window.location.href);
    const pageCurrency = getActiveCurrency();
    const cards = discoverCatalogCards();
    const evalContext = {
      favoriteSkus: new Set(state.favoriteBySku.keys()),
    };
    const evalFilters = getEffectiveEvalFilters();

    for (const [sku, el] of cards.entries()) {
      const domData = Parser.parseCardFromDom(el, {
        origin: window.location.origin,
        pageIsGlobal,
        pageCurrency,
      });
      if (!domData) continue;
      const apiData = state.apiProductsBySku.get(sku);
      const product = apiData ? Parser.mergeProductData(domData, apiData) : domData;
      const evaluation = Filters.evaluateProduct(product, evalFilters, evalContext);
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
    syncDisplaySwitchesUi();
    renderPanelHeaderAndStats();
    if (state.activeTab === "matched") renderMatchedListView();
  }

  function scheduleScan() {
    if (state.scanTimer) clearTimeout(state.scanTimer);
    state.scanTimer = setTimeout(scanPage, 260);
  }

  function navigateToChinaPavilion() {
    const targetUrl = Filters.buildChinaPavilionUrl(window.location.href);
    updateFilter({ origin: "china_global" });
    if (Filters.isChinaPavilionUrl(window.location.href) && targetUrl === window.location.href) {
      showToast("当前已在 Ozon 中国商品馆页面", "info");
      return;
    }
    window.location.href = targetUrl;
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
    hostEl.style.cssText = "position:fixed;top:124px;right:14px;z-index:2147483640;";
    shadowRoot = hostEl.attachShadow({ mode: "open" });

    shadowRoot.innerHTML = `
      <style>
        :host {
          --ce-primary-50: #f0fdf4;
          --ce-primary-100: #dcfce7;
          --ce-primary-200: #bbf7d0;
          --ce-primary-500: #22c55e;
          --ce-primary-600: #11763e;
          --ce-primary-700: #0f6334;
          --ce-primary-800: #166534;
          --ce-surface-page: #f4f4f5;
          --ce-surface-card: #ffffff;
          --ce-surface-subtle: #fafafa;
          --ce-text-primary: #09090b;
          --ce-text-secondary: #3f3f46;
          --ce-text-muted: #60616a;
          --ce-border: #e4e4e7;
          --ce-border-strong: #d4d4d8;
          --ce-warn-bg: #fffbeb;
          --ce-warn-text: #b45309;
          --ce-warn-border: #fde68a;
          --ce-danger-bg: #fff1f2;
          --ce-danger-text: #be123c;
          --ce-radius-badge: 3px;
          --ce-radius-input: 5px;
          --ce-radius-control: 6px;
          --ce-radius-panel: 7px;
          --ce-radius-card: 8px;
          --ce-radius-dialog: 10px;
        }
        * {
          box-sizing: border-box;
          font-family: system-ui, -apple-system, BlinkMacSystemFont, 'Segoe UI', 'PingFang SC', 'Microsoft YaHei', sans-serif;
        }
        .ce-fab {
          display: none;
          align-items: center;
          gap: 7px;
          padding: 8px 12px;
          border-radius: var(--ce-radius-card);
          border: 1px solid #27272a;
          background: #18181b;
          color: #ffffff;
          font-size: 12px;
          font-weight: 600;
          cursor: pointer;
          box-shadow: 0 1px 2px rgba(15, 23, 42, 0.08), 0 12px 28px rgba(15, 23, 42, 0.22);
          transition: background 0.15s ease;
        }
        .ce-fab:hover { background: #27272a; }
        .ce-fab-dot {
          width: 7px;
          height: 7px;
          border-radius: 999px;
          background: var(--ce-primary-500);
          display: inline-block;
        }
        .ce-panel {
          width: min(344px, 100vw - 28px);
          max-height: calc(100vh - 140px);
          display: flex;
          flex-direction: column;
          overflow: hidden;
          background: var(--ce-surface-card);
          color: var(--ce-text-primary);
          border: 1px solid var(--ce-border);
          border-radius: var(--ce-radius-dialog);
          box-shadow: 0 1px 2px rgba(15, 23, 42, 0.05), 0 14px 35px rgba(15, 23, 42, 0.14);
          font-size: 12px;
          -webkit-font-smoothing: antialiased;
        }
        .ce-panel.collapsed { display: none; }
        .ce-fab.visible { display: inline-flex; }

        /* 顶部标题栏：固定不滚出 */
        .ce-head {
          flex: 0 0 auto;
          display: flex;
          align-items: center;
          justify-content: space-between;
          gap: 8px;
          padding: 9px 12px;
          background: var(--ce-surface-card);
          border-bottom: 1px solid var(--ce-border);
        }
        .ce-title {
          font-size: 13px;
          font-weight: 700;
          color: var(--ce-text-primary);
          display: flex;
          align-items: center;
          gap: 6px;
          min-width: 0;
        }
        .ce-logo-box {
          width: 22px;
          height: 22px;
          border-radius: var(--ce-radius-control);
          border: 1px solid var(--ce-border);
          background: #ffffff;
          padding: 2px;
          display: inline-flex;
          align-items: center;
          justify-content: center;
          flex: 0 0 auto;
        }
        .ce-logo-box img { width: 100%; height: 100%; border-radius: 3px; display: block; }
        .ce-dot { width: 7px; height: 7px; border-radius: 999px; background: #a1a1aa; display: inline-block; flex: 0 0 auto; }
        .ce-dot.ok { background: var(--ce-primary-500); }
        .ce-dot.warn { background: #f59e0b; }
        .ce-head-actions { display: flex; gap: 5px; flex: 0 0 auto; }
        .ce-icon-btn {
          border: 1px solid var(--ce-border-strong);
          background: var(--ce-surface-card);
          color: var(--ce-text-secondary);
          border-radius: var(--ce-radius-control);
          padding: 3px 8px;
          font-size: 11px;
          font-weight: 600;
          cursor: pointer;
          transition: background 0.15s, border-color 0.15s, color 0.15s;
        }
        .ce-icon-btn:hover { background: var(--ce-surface-subtle); color: var(--ce-text-primary); }

        /* 顶部固定摘要区（状态 + 开关 + 统计 + 页签，不随内容滚出） */
        .ce-top-fixed {
          flex: 0 0 auto;
          padding: 8px 12px;
          background: var(--ce-surface-card);
          border-bottom: 1px solid var(--ce-border);
          display: flex;
          flex-direction: column;
          gap: 6px;
        }
        .ce-status-bar {
          display: flex;
          justify-content: space-between;
          align-items: center;
          gap: 6px;
          padding: 5px 8px;
          background: var(--ce-surface-subtle);
          border: 1px solid var(--ce-border);
          border-radius: var(--ce-radius-control);
          font-size: 11px;
          color: var(--ce-text-secondary);
        }
        .ce-status-right {
          display: inline-flex;
          align-items: center;
          gap: 5px;
          flex: 0 0 auto;
        }
        .ce-ver-badge {
          font-size: 11px;
          font-weight: 600;
          line-height: 1.4;
          padding: 0 5px;
          border-radius: var(--ce-radius-badge);
          background: var(--ce-surface-page);
          border: 1px solid var(--ce-border);
          color: var(--ce-text-muted);
          font-variant-numeric: tabular-nums;
          white-space: nowrap;
        }
        .ce-ozon-bar {
          display: flex;
          align-items: center;
          justify-content: space-between;
          gap: 8px;
          padding: 5px 8px;
          background: var(--ce-primary-50);
          border: 1px solid var(--ce-primary-200);
          border-radius: var(--ce-radius-control);
        }
        .ce-ozon-bar-title { font-size: 11px; font-weight: 600; color: var(--ce-primary-800); white-space: nowrap; }
        .ce-switches { display: flex; align-items: center; gap: 10px; }
        .ce-switch {
          display: inline-flex;
          align-items: center;
          gap: 5px;
          cursor: pointer;
          user-select: none;
          font-size: 11px;
          font-weight: 600;
          color: var(--ce-text-primary);
        }
        .ce-switch input { display: none; }
        .ce-switch-track {
          width: 28px;
          height: 16px;
          border-radius: 999px;
          background: var(--ce-border-strong);
          position: relative;
          transition: background 0.16s;
          display: inline-block;
        }
        .ce-switch-track::after {
          content: "";
          position: absolute;
          top: 2px;
          left: 2px;
          width: 12px;
          height: 12px;
          border-radius: 50%;
          background: #ffffff;
          transition: transform 0.16s;
          box-shadow: 0 1px 2px rgba(0, 0, 0, 0.2);
        }
        .ce-switch input:checked + .ce-switch-track { background: var(--ce-primary-600); }
        .ce-switch input:checked + .ce-switch-track::after { transform: translateX(12px); }
        .ce-switch input:disabled + .ce-switch-track { opacity: 0.5; }

        .ce-stats {
          display: grid;
          grid-template-columns: repeat(4, 1fr);
          gap: 5px;
        }
        .ce-stat {
          background: var(--ce-surface-subtle);
          border: 1px solid var(--ce-border);
          border-radius: var(--ce-radius-control);
          padding: 4px 2px;
          text-align: center;
        }
        .ce-stat b { display: block; font-size: 13px; line-height: 1.25; color: var(--ce-text-primary); font-variant-numeric: tabular-nums; }
        .ce-stat span { font-size: 11px; color: var(--ce-text-muted); }

        .ce-tabs {
          display: grid;
          grid-template-columns: repeat(3, 1fr);
          gap: 3px;
          background: var(--ce-surface-page);
          border: 1px solid var(--ce-border);
          padding: 2px;
          border-radius: var(--ce-radius-control);
        }
        .ce-tabs.two {
          grid-template-columns: 1fr 1fr;
        }
        .ce-btn.fav-active {
          background: var(--ce-warn-bg);
          border-color: #fcd34d;
          color: var(--ce-warn-text);
        }
        .ce-btn.fav-active:hover:not(:disabled) {
          background: #fef3c7;
          color: #92400e;
        }
        .ce-btn.danger-soft {
          background: var(--ce-danger-bg);
          border-color: #fecdd3;
          color: var(--ce-danger-text);
        }
        .ce-fav-links {
          display: flex;
          flex-wrap: wrap;
          gap: 4px;
          margin-top: 2px;
        }
        .ce-fav-offer-link {
          display: inline-flex;
          align-items: center;
          gap: 3px;
          padding: 1px 6px;
          border-radius: var(--ce-radius-badge);
          background: var(--ce-primary-50);
          border: 1px solid var(--ce-primary-200);
          color: var(--ce-primary-700);
          font-size: 11px;
          font-weight: 600;
          text-decoration: none;
        }
        .ce-fav-offer-link:hover { background: var(--ce-primary-100); }
        .ce-tabs button {
          border: none;
          background: transparent;
          color: var(--ce-text-muted);
          font-size: 11.5px;
          font-weight: 600;
          padding: 5px 6px;
          border-radius: 4px;
          cursor: pointer;
          transition: background 0.15s, color 0.15s;
        }
        .ce-tabs button:hover { color: var(--ce-text-primary); }
        .ce-tabs button.active {
          background: var(--ce-surface-card);
          color: var(--ce-primary-700);
          box-shadow: 0 1px 2px rgba(15, 23, 42, 0.08);
        }

        /* 唯一滚动区：解决内外双滚动条与标题栏滚出问题 */
        .ce-scroll-body {
          flex: 1 1 auto;
          min-height: 0;
          overflow-y: auto;
          overscroll-behavior: contain;
          padding: 8px 12px;
          background: var(--ce-surface-page);
          display: flex;
          flex-direction: column;
          gap: 8px;
        }
        .ce-scroll-body::-webkit-scrollbar { width: 6px; }
        .ce-scroll-body::-webkit-scrollbar-track { background: transparent; }
        .ce-scroll-body::-webkit-scrollbar-thumb { background: #d4d4d8; border-radius: 999px; }
        .ce-scroll-body::-webkit-scrollbar-thumb:hover { background: #a1a1aa; }

        /* 底部固定批量区 */
        .ce-footer {
          flex: 0 0 auto;
          padding: 8px 12px 10px;
          background: var(--ce-surface-card);
          border-top: 1px solid var(--ce-border);
          display: flex;
          flex-direction: column;
          gap: 6px;
        }

        .ce-card {
          display: flex;
          flex-direction: column;
          gap: 7px;
          padding: 9px;
          border-radius: var(--ce-radius-card);
          border: 1px solid var(--ce-border);
          background: var(--ce-surface-card);
        }
        .ce-card.native {
          border-color: var(--ce-primary-200);
        }
        .ce-card-head {
          display: flex;
          justify-content: space-between;
          align-items: center;
          gap: 6px;
        }
        .ce-card-title { font-size: 11.5px; font-weight: 700; color: var(--ce-text-primary); }
        .ce-card.native .ce-card-title { color: var(--ce-primary-800); }
        .ce-subnote { font-size: 11px; color: var(--ce-text-muted); line-height: 1.4; }
        .ce-group { display: flex; flex-direction: column; gap: 4px; }
        .ce-label { font-size: 11px; font-weight: 600; color: var(--ce-text-secondary); display: flex; justify-content: space-between; align-items: center; }
        .ce-currency-tag {
          font-size: 11px;
          font-weight: 600;
          color: var(--ce-primary-700);
          background: var(--ce-primary-50);
          border: 1px solid var(--ce-primary-200);
          padding: 1px 6px;
          border-radius: var(--ce-radius-badge);
        }
        .ce-seg { display: grid; grid-template-columns: repeat(3, 1fr); gap: 4px; }
        .ce-seg button {
          padding: 5px 4px;
          border: 1px solid var(--ce-border-strong);
          border-radius: var(--ce-radius-control);
          background: var(--ce-surface-card);
          color: var(--ce-text-secondary);
          font-size: 11px;
          font-weight: 600;
          cursor: pointer;
          transition: background 0.15s, border-color 0.15s, color 0.15s;
        }
        .ce-seg button:hover { background: var(--ce-surface-subtle); }
        .ce-seg button.active {
          background: var(--ce-primary-600);
          border-color: var(--ce-primary-600);
          color: #ffffff;
        }
        .ce-row { display: flex; gap: 6px; align-items: center; }
        .ce-input, .ce-select {
          width: 100%;
          padding: 5px 8px;
          border: 1px solid var(--ce-border-strong);
          border-radius: var(--ce-radius-input);
          font-size: 11.5px;
          background: var(--ce-surface-card);
          color: var(--ce-text-primary);
        }
        .ce-input:focus, .ce-select:focus {
          outline: 2px solid var(--ce-primary-600);
          outline-offset: -1px;
        }
        .ce-select.compact { width: auto; flex: 0 0 auto; }
        .ce-checks { display: flex; flex-wrap: wrap; gap: 8px; font-size: 11px; color: var(--ce-text-secondary); align-items: center; }
        .ce-checks label { display: inline-flex; align-items: center; gap: 4px; cursor: pointer; }
        .ce-checks input[type="checkbox"] { accent-color: var(--ce-primary-600); cursor: pointer; }

        /* 统一扁平按钮（对齐 gongluErp .btn-* 原语） */
        .ce-btn {
          padding: 6px 10px;
          border-radius: var(--ce-radius-control);
          border: 1px solid var(--ce-border-strong);
          background: var(--ce-surface-card);
          color: var(--ce-text-secondary);
          font-size: 11.5px;
          font-weight: 600;
          cursor: pointer;
          transition: background 0.15s, border-color 0.15s, color 0.15s;
        }
        .ce-btn:hover:not(:disabled) { background: var(--ce-surface-subtle); color: var(--ce-text-primary); }
        .ce-btn.primary {
          background: var(--ce-primary-600);
          border-color: var(--ce-primary-600);
          color: #ffffff;
        }
        .ce-btn.primary:hover:not(:disabled) {
          background: var(--ce-primary-700);
          border-color: var(--ce-primary-700);
          color: #ffffff;
        }
        .ce-btn.soft {
          background: var(--ce-primary-50);
          border-color: var(--ce-primary-200);
          color: var(--ce-primary-700);
        }
        .ce-btn.soft:hover:not(:disabled) {
          background: var(--ce-primary-100);
          color: var(--ce-primary-800);
        }
        .ce-btn.dark {
          background: #09090b;
          border-color: #09090b;
          color: #ffffff;
        }
        .ce-btn.dark:hover:not(:disabled) { background: #27272a; border-color: #27272a; color: #ffffff; }
        .ce-btn:disabled { opacity: 0.48; cursor: not-allowed; }

        /* 筛出清单：不设内部 max-height/overflow，复用外层唯一滚动区 */
        .ce-matched-list {
          display: none;
          flex-direction: column;
          gap: 6px;
        }
        .ce-matched-item {
          display: flex;
          gap: 8px;
          padding: 7px 8px;
          border: 1px solid var(--ce-border);
          border-radius: var(--ce-radius-panel);
          background: var(--ce-surface-card);
          align-items: flex-start;
        }
        .ce-matched-thumb {
          width: 44px;
          height: 44px;
          border-radius: var(--ce-radius-input);
          border: 1px solid var(--ce-border);
          object-fit: cover;
          background: var(--ce-surface-subtle);
          flex: 0 0 auto;
          cursor: pointer;
        }
        .ce-matched-info { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 4px; }
        .ce-matched-title {
          font-size: 11.5px;
          font-weight: 600;
          color: var(--ce-text-primary);
          line-height: 1.35;
          display: -webkit-box;
          -webkit-line-clamp: 2;
          -webkit-box-orient: vertical;
          overflow: hidden;
          cursor: pointer;
        }
        .ce-matched-title:hover { color: var(--ce-primary-700); text-decoration: underline; }
        .ce-matched-meta {
          display: flex;
          align-items: center;
          gap: 5px;
          flex-wrap: wrap;
          font-size: 11px;
          color: var(--ce-text-muted);
        }

        .ce-detail-card {
          display: none;
          flex-direction: column;
          gap: 8px;
          padding: 9px;
          background: var(--ce-surface-card);
          border: 1px solid var(--ce-border);
          border-radius: var(--ce-radius-card);
        }
        .ce-detail-meta { display: grid; grid-template-columns: repeat(2, 1fr); gap: 6px; font-size: 11px; }
        .ce-detail-kv { background: var(--ce-surface-subtle); border: 1px solid var(--ce-border); border-radius: var(--ce-radius-control); padding: 5px 7px; }
        .ce-detail-kv span { display: block; font-size: 11px; color: var(--ce-text-muted); }
        .ce-detail-kv b { font-size: 12px; color: var(--ce-text-primary); }

        .ce-toast {
          position: fixed;
          right: 16px;
          bottom: 16px;
          max-width: 360px;
          padding: 9px 13px;
          border-radius: var(--ce-radius-card);
          color: #ffffff;
          font-size: 12px;
          font-weight: 600;
          box-shadow: 0 12px 28px rgba(15, 23, 42, 0.24);
          opacity: 0;
          pointer-events: none;
          transform: translateY(8px);
          transition: all 0.18s ease;
        }
        .ce-toast.show { opacity: 1; transform: translateY(0); }
        .ce-toast.info { background: #18181b; }
        .ce-toast.success { background: var(--ce-primary-700); }
        .ce-toast.warn { background: #b45309; }
        .ce-toast.error { background: #be123c; }
        :is(input[type="checkbox"], button, a):focus-visible {
          outline: 2px solid var(--ce-primary-600);
          outline-offset: 2px;
        }
        @media (prefers-reduced-motion: reduce) {
          *, *::before, *::after { transition: none !important; animation: none !important; }
        }
      </style>

      <button type="button" id="ce-fab" class="ce-fab" title="${escapeHtml(VERSION_LABEL ? `gongluErp 选品 ${VERSION_LABEL}` : "gongluErp 选品")}">
        <img src="${LOGO_URL}" alt="" style="width:16px;height:16px;border-radius:4px;" />
        <span class="ce-fab-dot"></span>
        <span>gongluErp 选品</span>
      </button>

      <div id="ce-panel" class="ce-panel">
        <!-- 吸顶标题栏 -->
        <div class="ce-head">
          <div class="ce-title" title="${escapeHtml(VERSION_LABEL ? `gongluErp · Ozon 选品 ${VERSION_LABEL}` : "gongluErp · Ozon 选品")}">
            <span class="ce-logo-box"><img src="${LOGO_URL}" alt="" /></span>
            <span id="ce-dot" class="ce-dot"></span>
            <span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">gongluErp · Ozon 选品</span>
          </div>
          <div class="ce-head-actions">
            <button type="button" id="ce-open-erp" class="ce-icon-btn" title="打开 gongluErp 采集箱">采集箱</button>
            <button type="button" id="ce-collapse" class="ce-icon-btn">收起</button>
          </div>
        </div>

        <!-- 固定顶部摘要区 -->
        <div class="ce-top-fixed">
          <div class="ce-status-bar">
            <span id="ce-erp-status" style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;min-width:0;">连接 gongluErp 中...</span>
            <span class="ce-status-right">
              <button type="button" id="ce-quick-pair" class="ce-btn primary" style="display:none;flex:0 0 auto;padding:2px 8px;font-size:10.5px;">一键配对</button>
              ${VERSION_LABEL ? `<span id="ce-ext-version" class="ce-ver-badge" title="当前插件版本">${escapeHtml(VERSION_LABEL)}</span>` : ""}
            </span>
          </div>

          <div class="ce-ozon-bar">
            <span class="ce-ozon-bar-title">Ozon 页面设置</span>
            <div class="ce-switches">
              <label class="ce-switch" title="直接调用 Ozon 原生语言切换为简体中文">
                <input type="checkbox" id="ce-toggle-zh" />
                <span class="ce-switch-track"></span>
                <span>中文</span>
              </label>
              <label class="ce-switch" title="直接调用 Ozon 原生货币切换为人民币 CNY">
                <input type="checkbox" id="ce-toggle-cny" />
                <span class="ce-switch-track"></span>
                <span>CNY</span>
              </label>
            </div>
          </div>

          <div id="ce-list-top" style="display:flex;flex-direction:column;gap:6px;">
            <div class="ce-stats">
              <div class="ce-stat"><b id="ce-stat-total">0</b><span>已扫描</span></div>
              <div class="ce-stat"><b id="ce-stat-match" style="color:var(--ce-primary-700);">0</b><span>符合条件</span></div>
              <div class="ce-stat"><b id="ce-stat-china">0</b><span>中国馆/海外</span></div>
              <div class="ce-stat"><b id="ce-stat-local">0</b><span>俄区本土</span></div>
            </div>

            <div class="ce-tabs">
              <button type="button" id="ce-tab-filters" class="active">筛选</button>
              <button type="button" id="ce-tab-matched">筛出 (<span id="ce-tab-matched-count">0</span>)</button>
              <button type="button" id="ce-tab-favorites">收藏 (<span id="ce-tab-fav-count">0</span>)</button>
            </div>
          </div>

          <div id="ce-detail-top" style="display:none;">
            <div class="ce-tabs two">
              <button type="button" id="ce-dtab-product" class="active">当前商品</button>
              <button type="button" id="ce-dtab-favorites">我的收藏 (<span id="ce-dtab-fav-count">0</span>)</button>
            </div>
          </div>
        </div>

        <!-- 唯一滚动主体区 -->
        <div id="ce-scroll-body" class="ce-scroll-body">
          <div id="ce-detail-section" class="ce-detail-card"></div>

          <div id="ce-list-section" style="display:flex;flex-direction:column;gap:8px;">
            <div id="ce-home-guide" class="ce-card native" style="display:none;">
              <div class="ce-card-title">快速进入 Ozon 中国商品馆 / 海外选品</div>
              <div class="ce-row">
                <input id="ce-china-search-input" class="ce-input" type="text" placeholder="在中国商品馆搜索（中文/俄文/英文）..." />
                <button type="button" id="ce-china-search-btn" class="ce-btn primary" style="flex:0 0 auto;padding:5px 8px;">搜中国馆</button>
              </div>
              <div style="display:grid;grid-template-columns:repeat(2,1fr);gap:5px;">
                ${Filters.CHINA_CATEGORY_PRESETS.map(
                  (p, i) => `<button type="button" data-ce-china-preset="${i}" class="ce-btn soft" style="padding:5px 6px;font-size:11px;">${escapeHtml(p.label)} →</button>`
                ).join("")}
              </div>
            </div>

            <!-- 视图 A：双层筛选 -->
            <div id="ce-filters-view" style="display:flex;flex-direction:column;gap:8px;">
              <div class="ce-card native">
                <div class="ce-card-head">
                  <span class="ce-card-title">1. Ozon 原生筛选（服务端直出·防风控）</span>
                  <button type="button" id="ce-jump-china" class="ce-btn soft" style="padding:2px 6px;font-size:10.5px;">中国馆 →</button>
                </div>

                <div class="ce-group">
                  <div class="ce-label">
                    <span>价格区间</span>
                    <span id="ce-currency-tag" class="ce-currency-tag">当前币种: RUB ₽</span>
                  </div>
                  <div class="ce-row">
                    <input id="ce-min-price" class="ce-input" type="number" min="0" step="any" placeholder="最低价" />
                    <span style="color:var(--ce-text-muted);">-</span>
                    <input id="ce-max-price" class="ce-input" type="number" min="0" step="any" placeholder="最高价" />
                  </div>
                </div>

                <div class="ce-row">
                  <select id="ce-native-sorting" class="ce-select" style="flex:1;" title="Ozon 原生排序">
                    ${Filters.OZON_SORT_OPTIONS.map((o) => `<option value="${escapeHtml(o.value)}">${escapeHtml(o.label)}</option>`).join("")}
                  </select>
                  <select id="ce-native-delivery" class="ce-select" style="flex:1;" title="Ozon 原生配送时效（搜索/类目页支持）">
                    ${Filters.OZON_DELIVERY_OPTIONS.map((o) => `<option value="${escapeHtml(o.value)}">${escapeHtml(o.label)}</option>`).join("")}
                  </select>
                </div>

                <div class="ce-checks">
                  <label title="Ozon 原生高评级筛选 (is_high_rating=t)"><input type="checkbox" id="ce-native-high-rating" /> 高评级</label>
                  <label title="Ozon 原生原产国=中国 (country=20)"><input type="checkbox" id="ce-native-china-country" /> 中国原产</label>
                </div>

                <button type="button" id="ce-apply-native" class="ce-btn primary" title="直接把价格/排序/高评级/中国原产同步到 Ozon 服务端，大幅减少翻页次数">同步到 Ozon 服务端筛选</button>
                <div class="ce-subnote">品牌/类目/材质可直接用 Ozon 左侧栏，与此处自动同步。</div>
              </div>

              <div class="ce-card">
                <div class="ce-card-head">
                  <span class="ce-card-title">2. 插件二次补筛（Ozon 原生无此项）</span>
                  <button type="button" id="ce-reset-filters" class="ce-btn" style="padding:2px 6px;font-size:10.5px;">重置补筛</button>
                </div>

                <div class="ce-seg" id="ce-origin-seg">
                  <button type="button" data-origin="all">全部发货地</button>
                  <button type="button" data-origin="china_global">仅中国馆</button>
                  <button type="button" data-origin="local_ru">仅俄区本土</button>
                </div>
                <div id="ce-filter-conflict" style="display:none;padding:5px 7px;border-radius:5px;background:var(--ce-warn-bg);border:1px solid var(--ce-warn-border);color:var(--ce-warn-text);font-size:10.5px;line-height:1.4;"></div>

                <div class="ce-row">
                  <input id="ce-min-reviews" class="ce-input" type="number" min="0" step="1" placeholder="评论 ≥" />
                  <span style="color:var(--ce-text-muted);">-</span>
                  <input id="ce-max-reviews" class="ce-input" type="number" min="0" step="1" placeholder="评论 ≤ (蓝海)" />
                </div>

                <div class="ce-row">
                  <input id="ce-min-rating" class="ce-input" style="flex:0.88;min-width:0;" type="number" min="1" max="5" step="0.1" placeholder="评分 ≥ 如4.8" />
                  <div style="flex:1.12;display:flex;gap:3px;align-items:center;min-width:0;">
                    <select id="ce-days-op" class="ce-select compact" style="padding:5px 4px;font-size:11.5px;font-weight:600;text-align:center;" title="送达天数运算符：≦ 不超过 / ≧ 不少于">
                      <option value="lte">≦</option>
                      <option value="gte">≧</option>
                    </select>
                    <input id="ce-max-days" class="ce-input" style="flex:1;min-width:0;" type="number" min="0" step="1" placeholder="送达 ≦ 天" />
                  </div>
                </div>

                <div class="ce-row">
                  <input id="ce-inc-kw" class="ce-input" type="text" placeholder="标题必含词..." />
                  <input id="ce-exc-kw" class="ce-input" type="text" placeholder="排除词/品牌..." />
                </div>

                <div class="ce-checks">
                  <label><input type="checkbox" id="ce-hide-ads" /> 过滤广告</label>
                  <label><input type="checkbox" id="ce-hide-favorited" /> 过滤已收藏</label>
                  <label>
                    不匹配:
                    <select id="ce-display-mode" class="ce-select compact" style="padding:2px 5px;font-size:11px;">
                      <option value="dim">置灰弱化</option>
                      <option value="placeholder">占位隐藏(防连刷)</option>
                    </select>
                  </label>
                </div>
                <div class="ce-subnote">防风控：保留卡片高度不塌缩；Ozon 页仅收藏与 1688 找货，进入 1688 页面后再直接采集入 ERP 采集箱。</div>
              </div>
            </div>

            <!-- 视图 B：紧凑筛出清单（与外层共用唯一滚动条） -->
            <div id="ce-matched-view" class="ce-matched-list"></div>
          </div>

          <!-- 视图 C：本地收藏夹（列表页与详情页共用） -->
          <div id="ce-favorites-view" class="ce-matched-list"></div>
        </div>

        <!-- 吸底固定批量操作栏 -->
        <div id="ce-list-footer" class="ce-footer">
          <div class="ce-row" style="justify-content:space-between;">
            <span id="ce-selected-label" style="font-weight:600;color:var(--ce-text-primary);font-size:11.5px;">手动已选 0 件</span>
            <div class="ce-row" style="gap:4px;">
              <button type="button" id="ce-select-matched" class="ce-btn" style="padding:3px 7px;font-size:11px;">勾选筛出项</button>
              <button type="button" id="ce-clear-selected" class="ce-btn" style="padding:3px 7px;font-size:11px;">清空</button>
            </div>
          </div>
          <button type="button" id="ce-batch-fav" class="ce-btn primary" disabled>批量收藏到插件 (0)</button>
        </div>
      </div>

      <div id="ce-toast" class="ce-toast"></div>
    `;

    document.documentElement.appendChild(hostEl);
    bindPanelEvents();
    syncInputsFromState();
    syncDisplaySwitchesUi();
    applyCollapsedState();
    renderPanelMode();
    applyActiveTab({ resetScroll: false, rerender: false });
  }

  function applyCollapsedState() {
    if (!shadowRoot) return;
    const panel = shadowRoot.getElementById("ce-panel");
    const fab = shadowRoot.getElementById("ce-fab");
    if (panel) panel.classList.toggle("collapsed", state.collapsed);
    if (fab) fab.classList.toggle("visible", state.collapsed);
  }

  function applyActiveTab(options = {}) {
    const resetScroll = options.resetScroll !== false;
    const rerenderList = options.rerender !== false;
    if (!shadowRoot) return;
    const detailMode = isProductDetailPage();
    const isMatched = !detailMode && state.activeTab === "matched";
    const isFavorites = detailMode ? state.detailShowFavorites : state.activeTab === "favorites";
    const tabFilters = shadowRoot.getElementById("ce-tab-filters");
    const tabMatched = shadowRoot.getElementById("ce-tab-matched");
    const tabFav = shadowRoot.getElementById("ce-tab-favorites");
    const dtabProduct = shadowRoot.getElementById("ce-dtab-product");
    const dtabFav = shadowRoot.getElementById("ce-dtab-favorites");
    const viewFilters = shadowRoot.getElementById("ce-filters-view");
    const viewMatched = shadowRoot.getElementById("ce-matched-view");
    const viewFav = shadowRoot.getElementById("ce-favorites-view");
    const detailSec = shadowRoot.getElementById("ce-detail-section");
    const listSec = shadowRoot.getElementById("ce-list-section");
    const listFooter = shadowRoot.getElementById("ce-list-footer");
    const scrollBody = shadowRoot.getElementById("ce-scroll-body");

    if (tabFilters) tabFilters.classList.toggle("active", state.activeTab === "filters");
    if (tabMatched) tabMatched.classList.toggle("active", state.activeTab === "matched");
    if (tabFav) tabFav.classList.toggle("active", state.activeTab === "favorites");
    if (dtabProduct) dtabProduct.classList.toggle("active", !state.detailShowFavorites);
    if (dtabFav) dtabFav.classList.toggle("active", state.detailShowFavorites);

    if (detailMode) {
      if (detailSec) detailSec.style.display = isFavorites ? "none" : "flex";
      if (listSec) listSec.style.display = "none";
      if (listFooter) listFooter.style.display = "none";
    } else {
      if (detailSec) detailSec.style.display = "none";
      if (listSec) listSec.style.display = isFavorites ? "none" : "flex";
      if (viewFilters) viewFilters.style.display = !isMatched && !isFavorites ? "flex" : "none";
      if (viewMatched) viewMatched.style.display = isMatched ? "flex" : "none";
      if (listFooter) listFooter.style.display = isFavorites ? "none" : "flex";
    }
    if (viewFav) viewFav.style.display = isFavorites ? "flex" : "none";
    if (resetScroll && scrollBody) scrollBody.scrollTop = 0;
    if (rerenderList && isMatched) renderMatchedListView();
    if (rerenderList && isFavorites) renderFavoritesView();
  }

  function renderFavoritesView() {
    if (!shadowRoot) return;
    const container = shadowRoot.getElementById("ce-favorites-view");
    if (!container) return;

    const term = Parser.cleanSpaces(state.favoriteSearch).toLowerCase();
    const filtered = state.favorites.filter((item) => {
      if (!term) return true;
      return (
        String(item.title || "").toLowerCase().includes(term) ||
        String(item.sku || "").toLowerCase().includes(term)
      );
    });

    const toolbar = `
      <div class="ce-card" style="padding:7px 8px;gap:6px;">
        <div class="ce-row">
          <input id="ce-fav-search" class="ce-input" type="text" placeholder="搜索收藏标题 / SKU..." value="${escapeHtml(state.favoriteSearch)}" />
        </div>
        <div class="ce-row" style="justify-content:space-between;">
          <span class="ce-subnote">本地保存共 ${state.favorites.length} 件</span>
          <div class="ce-row" style="gap:4px;">
            <button type="button" id="ce-fav-export" class="ce-btn" style="padding:2px 7px;font-size:10.5px;" ${state.favorites.length ? "" : "disabled"}>导出 JSON</button>
            <button type="button" id="ce-fav-clear" class="ce-btn ${state.clearFavArmed ? "danger-soft" : ""}" style="padding:2px 7px;font-size:10.5px;" ${state.favorites.length ? "" : "disabled"}>${state.clearFavArmed ? "确认清空" : "清空"}</button>
          </div>
        </div>
      </div>
    `;

    let bodyHtml = "";
    if (!state.favorites.length) {
      bodyHtml = `<div style="padding:18px 10px;text-align:center;color:var(--ce-text-muted);background:var(--ce-surface-card);border:1px dashed var(--ce-border-strong);border-radius:var(--ce-radius-panel);line-height:1.5;">暂无收藏商品。<br/>在 Ozon 卡片或详情页点击「☆收藏」即可暂存，再去 1688 找同款采入 ERP 采集箱。</div>`;
    } else if (!filtered.length) {
      bodyHtml = `<div style="padding:16px 10px;text-align:center;color:var(--ce-text-muted);background:var(--ce-surface-card);border:1px dashed var(--ce-border-strong);border-radius:var(--ce-radius-panel);">没有匹配「${escapeHtml(state.favoriteSearch)}」的收藏商品。</div>`;
    } else {
      bodyHtml = filtered
        .map((p) => {
          const sku = String(p.sku);
          const priceLabel = Parser.formatPrice(p.price, p.currency || "RUB") || "-";
          const daysText =
            p.deliveryDays !== null && p.deliveryDays !== undefined
              ? (p.deliveryDays === 0 ? "今日达" : p.deliveryDays === 1 ? "明日达" : `约${p.deliveryDays}天`)
              : "";
          const ratingText = p.rating !== null && p.rating !== undefined ? `★${p.rating}` : "";
          const reviewsText = p.reviewsCount !== null && p.reviewsCount !== undefined ? `${p.reviewsCount}评` : "";
          const offers = Array.isArray(p.matchedOffers) ? p.matchedOffers : [];
          const offersHtml = offers.length
            ? `<div class="ce-fav-links">${offers
                .slice(0, 3)
                .map(
                  (o) => `<a class="ce-fav-offer-link" href="${escapeHtml(o.url || `https://detail.1688.com/offer/${o.offerId}.html`)}" target="_blank" rel="noopener noreferrer" title="${escapeHtml(o.title || "")}">已采 1688 #${escapeHtml(o.offerId)}${o.price ? ` ¥${escapeHtml(o.price)}` : ""} →</a>`
                )
                .join("")}</div>`
            : "";
          return `
            <div class="ce-matched-item" data-fav-sku="${escapeHtml(sku)}">
              <img class="ce-matched-thumb" data-fav-open="${escapeHtml(sku)}" src="${escapeHtml(p.mainImage || "")}" alt="" title="点击打开 Ozon 商品页" />
              <div class="ce-matched-info">
                <div class="ce-matched-title" data-fav-open="${escapeHtml(sku)}" title="点击打开 Ozon 商品页">${escapeHtml(p.title)}</div>
                <div class="ce-matched-meta">
                  <b style="color:var(--ce-primary-700);">${escapeHtml(priceLabel)}</b>
                  <span>${escapeHtml(p.originLabel || "")}</span>
                  ${daysText ? `<span>${escapeHtml(daysText)}</span>` : ""}
                  ${ratingText ? `<span>${escapeHtml(ratingText)} ${escapeHtml(reviewsText)}</span>` : ""}
                </div>
                ${offersHtml}
                <div class="ce-row" style="margin-top:2px;gap:4px;">
                  <button type="button" data-fav-img="${escapeHtml(sku)}" class="ce-btn" style="flex:1;padding:3px 5px;font-size:10.5px;">1688图搜</button>
                  <button type="button" data-fav-title="${escapeHtml(sku)}" class="ce-btn" style="flex:1;padding:3px 5px;font-size:10.5px;">标题搜</button>
                  <button type="button" data-fav-del="${escapeHtml(sku)}" class="ce-btn fav-active" style="flex:0 0 auto;padding:3px 6px;font-size:10.5px;">移除</button>
                </div>
              </div>
            </div>
          `;
        })
        .join("");
    }

    container.innerHTML = toolbar + bodyHtml;

    const searchEl = container.querySelector("#ce-fav-search");
    if (searchEl) {
      searchEl.addEventListener("input", () => {
        const pos = searchEl.selectionStart || 0;
        state.favoriteSearch = searchEl.value;
        renderFavoritesView();
        const nextInput = container.querySelector("#ce-fav-search");
        if (nextInput) {
          nextInput.focus();
          nextInput.setSelectionRange(pos, pos);
        }
      });
    }
    const exportBtn = container.querySelector("#ce-fav-export");
    if (exportBtn) exportBtn.addEventListener("click", exportFavoritesJson);
    const clearBtn = container.querySelector("#ce-fav-clear");
    if (clearBtn) clearBtn.addEventListener("click", handleClearAllFavorites);

    for (const el of container.querySelectorAll("[data-fav-open]")) {
      el.addEventListener("click", () => {
        const sku = el.getAttribute("data-fav-open");
        const fav = state.favoriteBySku.get(sku);
        const rec = state.cardRecords.get(sku);
        if (rec?.el?.isConnected) {
          rec.el.scrollIntoView({ behavior: "smooth", block: "center" });
          rec.el.style.outline = "2px solid #16a34a";
          setTimeout(() => applyVisualFilterToCard(rec), 1500);
        } else if (fav?.url) {
          window.open(fav.url, "_blank", "noopener,noreferrer");
        }
      });
    }
    for (const btn of container.querySelectorAll("[data-fav-img]")) {
      btn.addEventListener("click", () => {
        const fav = state.favoriteBySku.get(btn.getAttribute("data-fav-img"));
        if (fav) handleImageSearch1688(fav);
      });
    }
    for (const btn of container.querySelectorAll("[data-fav-title]")) {
      btn.addEventListener("click", () => {
        const fav = state.favoriteBySku.get(btn.getAttribute("data-fav-title"));
        if (fav) handleTitleSearch1688(fav);
      });
    }
    for (const btn of container.querySelectorAll("[data-fav-del]")) {
      btn.addEventListener("click", () => {
        removeFavoriteBySku(btn.getAttribute("data-fav-del"));
      });
    }
  }

  function renderMatchedListView() {
    if (!shadowRoot) return;
    const container = shadowRoot.getElementById("ce-matched-view");
    if (!container) return;

    const matchedRecords = [];
    for (const record of state.cardRecords.values()) {
      if (record.matched && record.el && record.el.isConnected) {
        matchedRecords.push(record);
      }
    }

    if (!matchedRecords.length) {
      container.innerHTML = `<div style="padding:18px 10px;text-align:center;color:var(--ce-text-muted);background:var(--ce-surface-card);border:1px dashed var(--ce-border-strong);border-radius:var(--ce-radius-panel);line-height:1.5;">当前已加载商品中暂无匹配项。<br/>建议先使用「Ozon 原生筛选」缩小范围，再慢速向下滚动加载更多。</div>`;
      return;
    }

    container.innerHTML = matchedRecords
      .map((rec) => {
        const p = rec.product;
        const sku = String(p.sku);
        const favorited = isProductFavorited(sku);
        const checked = state.selectedSkus.has(sku);
        const priceLabel = Parser.formatPrice(p.price ?? p.priceRub, p.currency || getActiveCurrency()) || "-";
        const daysText =
          p.deliveryDays !== null && p.deliveryDays !== undefined
            ? (p.deliveryDays === 0 ? "今日达" : p.deliveryDays === 1 ? "明日达" : `约${p.deliveryDays}天`)
            : "";
        const ratingText = p.rating !== null && p.rating !== undefined ? `★${p.rating}` : "";
        const reviewsText = p.reviewsCount !== null && p.reviewsCount !== undefined ? `${p.reviewsCount}评` : "";
        return `
          <div class="ce-matched-item" data-list-sku="${escapeHtml(sku)}">
            <input type="checkbox" data-list-check="${escapeHtml(sku)}" ${checked ? "checked" : ""} style="margin-top:3px;width:13px;height:13px;cursor:pointer;accent-color:#16a34a;flex:0 0 auto;" />
            <img class="ce-matched-thumb" data-list-locate="${escapeHtml(sku)}" src="${escapeHtml(p.mainImage || "")}" alt="" />
            <div class="ce-matched-info">
              <div class="ce-matched-title" data-list-locate="${escapeHtml(sku)}" title="点击定位到页面卡片">${escapeHtml(p.title)}</div>
              <div class="ce-matched-meta">
                <b style="color:var(--ce-primary-700);">${escapeHtml(priceLabel)}</b>
                <span>${escapeHtml(p.originLabel || "")}</span>
                ${daysText ? `<span>${escapeHtml(daysText)}</span>` : ""}
                ${ratingText ? `<span>${escapeHtml(ratingText)} ${escapeHtml(reviewsText)}</span>` : ""}
              </div>
              <div class="ce-row" style="margin-top:2px;gap:4px;">
                <button type="button" data-list-img="${escapeHtml(sku)}" class="ce-btn" style="flex:1;padding:3px 5px;font-size:10.5px;">1688图搜</button>
                <button type="button" data-list-title="${escapeHtml(sku)}" class="ce-btn" style="flex:1;padding:3px 5px;font-size:10.5px;">标题搜</button>
                <button type="button" data-list-fav="${escapeHtml(sku)}" class="ce-btn ${favorited ? "fav-active" : "primary"}" style="flex:0 0 auto;padding:3px 7px;font-size:10.5px;">
                  ${favorited ? "★已收藏" : "☆收藏"}
                </button>
              </div>
            </div>
          </div>
        `;
      })
      .join("");

    for (const el of container.querySelectorAll("[data-list-locate]")) {
      el.addEventListener("click", () => {
        const sku = el.getAttribute("data-list-locate");
        const rec = state.cardRecords.get(sku);
        if (rec?.el?.isConnected) {
          rec.el.scrollIntoView({ behavior: "smooth", block: "center" });
          rec.el.style.outline = "2px solid #16a34a";
          setTimeout(() => applyVisualFilterToCard(rec), 1500);
        }
      });
    }
    for (const cb of container.querySelectorAll("[data-list-check]")) {
      cb.addEventListener("change", () => {
        const sku = cb.getAttribute("data-list-check");
        if (cb.checked) state.selectedSkus.add(sku);
        else state.selectedSkus.delete(sku);
        updateCardBadge(sku);
        renderPanelHeaderAndStats();
      });
    }
    for (const btn of container.querySelectorAll("[data-list-img]")) {
      btn.addEventListener("click", () => {
        const rec = state.cardRecords.get(btn.getAttribute("data-list-img"));
        if (rec) handleImageSearch1688(rec.product);
      });
    }
    for (const btn of container.querySelectorAll("[data-list-title]")) {
      btn.addEventListener("click", () => {
        const rec = state.cardRecords.get(btn.getAttribute("data-list-title"));
        if (rec) handleTitleSearch1688(rec.product);
      });
    }
    for (const btn of container.querySelectorAll("[data-list-fav]")) {
      btn.addEventListener("click", () => {
        const rec = state.cardRecords.get(btn.getAttribute("data-list-fav"));
        if (rec) toggleFavoriteProduct(rec.product);
      });
    }
  }

  function renderPanelMode() {
    if (!shadowRoot) return;
    const detailMode = isProductDetailPage();
    const listTop = shadowRoot.getElementById("ce-list-top");
    const detailTop = shadowRoot.getElementById("ce-detail-top");
    const homeGuide = shadowRoot.getElementById("ce-home-guide");
    if (listTop) listTop.style.display = detailMode ? "none" : "flex";
    if (detailTop) detailTop.style.display = detailMode ? "block" : "none";
    if (homeGuide) {
      homeGuide.style.display = !detailMode && !Filters.supportsNativeFilterUrl(window.location.href) ? "flex" : "none";
    }
    applyActiveTab({ resetScroll: false, rerender: false });
  }

  function renderDetailSection() {
    if (!shadowRoot || !isProductDetailPage()) return;
    if (shadowRoot.activeElement && shadowRoot.activeElement.id === "ce-detail-query") return;
    const sec = shadowRoot.getElementById("ce-detail-section");
    if (!sec) return;
    const p = state.detailProduct;
    if (!p) {
      sec.innerHTML = `<div style="color:var(--ce-text-muted);">正在解析当前 Ozon 商品详情...</div>`;
      return;
    }
    const sku = String(p.sku || "");
    if (state.detailSearchSku !== sku) {
      state.detailSearchSku = sku;
      state.detailSearchDraft = Parser.build1688TitleQuery(p.title || "");
    } else if (!state.detailSearchDraft && p.title) {
      state.detailSearchDraft = Parser.build1688TitleQuery(p.title);
    }

    const activeCurrency = p.currency || getActiveCurrency();
    const regularNum = p.regularPrice !== null && p.regularPrice !== undefined ? Number(p.regularPrice) : null;
    const cardNum = p.cardPrice !== null && p.cardPrice !== undefined ? Number(p.cardPrice) : null;
    const primaryNum = regularNum ?? p.price ?? cardNum ?? p.priceRub ?? null;
    const priceDisplay = Parser.formatPrice(primaryNum, activeCurrency) || "未知";
    const hasDistinctCardAndRegular =
      regularNum !== null &&
      cardNum !== null &&
      Number.isFinite(regularNum) &&
      Number.isFinite(cardNum) &&
      Math.abs(regularNum - cardNum) >= 0.005;
    let priceLabelSuffix = "";
    let priceSubHtml = "";
    if (hasDistinctCardAndRegular) {
      priceLabelSuffix = " · 普通价";
      priceSubHtml = `<div style="font-size:10px;color:var(--ce-text-muted);margin-top:1px;font-weight:500;">Ozon卡价 ${escapeHtml(Parser.formatPrice(cardNum, activeCurrency))}</div>`;
    } else if (regularNum === null && cardNum !== null && Number.isFinite(cardNum)) {
      priceLabelSuffix = " · Ozon卡";
      priceSubHtml = `<div style="font-size:10px;color:var(--ce-text-muted);margin-top:1px;font-weight:500;">仅识别到 Ozon 卡价</div>`;
    } else if (p.originalPrice && primaryNum && p.originalPrice > primaryNum) {
      priceSubHtml = `<div style="font-size:10px;color:var(--ce-text-muted);margin-top:1px;font-weight:500;">原价 <s>${escapeHtml(Parser.formatPrice(p.originalPrice, activeCurrency))}</s></div>`;
    }
    const deliveryDaysLabel =
      p.deliveryDays !== null && p.deliveryDays !== undefined
        ? (p.deliveryDays === 0 ? "今日达" : p.deliveryDays === 1 ? "明日达" : `约${p.deliveryDays}天`)
        : "";
    const ratingDisplay =
      p.noReviews || p.reviewsCount === 0
        ? "暂无评价"
        : `${p.rating ?? "-"} ★ · ${p.reviewsCount ?? "-"} 评`;
    const favRecord = getFavoriteRecord(sku);
    const favorited = Boolean(favRecord);
    const dimParts = [p.dimensions?.length_cm, p.dimensions?.width_cm, p.dimensions?.height_cm].filter(Boolean);
    const dimText = dimParts.length === 3 ? `${dimParts.join("×")} cm` : "未识别";
    const weightText = p.weight_kg ? `${p.weight_kg} kg` : "未识别";
    const sellerText =
      p.sellerName && p.otherSellersCount !== null && p.otherSellersCount !== undefined
        ? `${p.sellerName} (+${p.otherSellersCount} 跟卖)`
        : p.sellerName ||
          (p.otherSellersCount !== null && p.otherSellersCount !== undefined
            ? `${p.otherSellersCount} 个其他卖家`
            : "未识别");
    const otherMinPriceNum = p.otherSellersMinPrice !== null && p.otherSellersMinPrice !== undefined
      ? Number(p.otherSellersMinPrice)
      : null;
    const sellerSubHtml =
      otherMinPriceNum !== null && Number.isFinite(otherMinPriceNum) && otherMinPriceNum > 0
        ? `<div style="font-size:10px;color:var(--ce-text-muted);margin-top:1px;font-weight:500;">${p.otherSellersHasCheaper ? "有更低/更快" : "其他卖家最低"} ${escapeHtml(Parser.formatPrice(otherMinPriceNum, p.otherSellersCurrency || activeCurrency))}</div>`
        : "";
    const offers = Array.isArray(favRecord?.matchedOffers) ? favRecord.matchedOffers : [];
    const offersHtml = offers.length
      ? `<div class="ce-group">
          <div class="ce-label"><span>已采入 ERP 的关联 1688 货源</span></div>
          <div class="ce-fav-links">${offers
            .map(
              (o) => `<a class="ce-fav-offer-link" href="${escapeHtml(o.url || `https://detail.1688.com/offer/${o.offerId}.html`)}" target="_blank" rel="noopener noreferrer" title="${escapeHtml(o.title || "")}">1688 #${escapeHtml(o.offerId)}${o.price ? ` ¥${escapeHtml(o.price)}` : ""} →</a>`
            )
            .join("")}</div>
        </div>`
      : "";

    sec.innerHTML = `
      <div style="font-weight:700;font-size:12px;line-height:1.4;color:var(--ce-text-primary);">${escapeHtml(p.title)}</div>
      <div class="ce-detail-meta">
        <div class="ce-detail-kv"><span>当前售价 (${escapeHtml(activeCurrency)})${priceLabelSuffix}</span><b style="color:var(--ce-primary-700);">${escapeHtml(priceDisplay)}</b>${priceSubHtml}</div>
        <div class="ce-detail-kv" title="${escapeHtml(p.originReason || p.deliveryText || "")}"><span>发货地 / 时效</span><b>${escapeHtml(p.originLabel)}${deliveryDaysLabel ? ` · ${deliveryDaysLabel}` : ""}</b></div>
        <div class="ce-detail-kv"><span>评分 / 评论</span><b>${escapeHtml(ratingDisplay)}</b></div>
        <div class="ce-detail-kv"><span>卖家 / 跟卖</span><b>${escapeHtml(sellerText)}</b>${sellerSubHtml}</div>
        <div class="ce-detail-kv"><span>预估重量 / 尺寸</span><b>${escapeHtml(weightText)} · ${escapeHtml(dimText)}</b></div>
        <div class="ce-detail-kv"><span>已识别图片 / 参数</span><b>${(p.images || []).length} 张 · ${Object.keys(p.attributes || {}).length} 项</b></div>
      </div>
      <div class="ce-group">
        <div class="ce-label">
          <span>1688 标题搜索词（可微调）</span>
          ${Parser.isMostlyCyrillic(state.detailSearchDraft) ? `<span style="color:var(--ce-warn-text);font-size:10px;">建议先开「中文」</span>` : ""}
        </div>
        <div class="ce-row">
          <input id="ce-detail-query" class="ce-input" type="text" value="${escapeHtml(state.detailSearchDraft)}" placeholder="输入 1688 搜索关键词..." />
          <button type="button" id="ce-detail-title-1688" class="ce-btn" style="flex:0 0 auto;padding:5px 8px;">标题搜</button>
        </div>
      </div>
      <div class="ce-row">
        <button type="button" id="ce-detail-img-1688" class="ce-btn" style="flex:1;">1688 图搜</button>
        <button type="button" id="ce-detail-fav" class="ce-btn ${favorited ? "fav-active" : "primary"}" style="flex:1;">
          ${favorited ? "★ 已收藏（取消）" : "☆ 收藏此 Ozon 商品"}
        </button>
      </div>
      ${offersHtml}
      <div class="ce-subnote">Ozon 商品不直接入采集箱；请在打开的 1688 页面点击「采集入 ERP 采集箱」。</div>
    `;

    const queryInput = sec.querySelector("#ce-detail-query");
    if (queryInput) {
      queryInput.addEventListener("input", () => {
        state.detailSearchDraft = queryInput.value;
      });
      queryInput.addEventListener("keydown", (e) => {
        if (e.key === "Enter") {
          e.preventDefault();
          handleTitleSearch1688(p, queryInput.value);
        }
      });
    }
    const btnTitle1688 = sec.querySelector("#ce-detail-title-1688");
    if (btnTitle1688) {
      btnTitle1688.addEventListener("click", () => {
        handleTitleSearch1688(p, queryInput ? queryInput.value : state.detailSearchDraft);
      });
    }
    const btnImg1688 = sec.querySelector("#ce-detail-img-1688");
    if (btnImg1688) btnImg1688.addEventListener("click", () => handleImageSearch1688(p));
    const btnFav = sec.querySelector("#ce-detail-fav");
    if (btnFav) btnFav.addEventListener("click", () => toggleFavoriteProduct(p));
  }

  function renderNativeSyncButton() {
    if (!shadowRoot) return;
    const btn = shadowRoot.getElementById("ce-apply-native");
    if (!btn) return;
    const supported = Filters.supportsNativeFilterUrl(window.location.href);
    if (!supported) {
      btn.className = "ce-btn";
      btn.textContent = "请先进入中国馆 / 类目 / 搜索页再同步";
      return;
    }
    const dirty = hasUnsyncedNativeChanges();
    btn.className = dirty ? "ce-btn primary" : "ce-btn soft";
    btn.textContent = dirty ? "同步到 Ozon 服务端筛选（有变更）" : "已与 Ozon 服务端筛选同步 ✓";
  }

  function renderPanelHeaderAndStats() {
    if (!shadowRoot) return;
    const dot = shadowRoot.getElementById("ce-dot");
    const statusEl = shadowRoot.getElementById("ce-erp-status");
    const pairBtn = shadowRoot.getElementById("ce-quick-pair");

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
    setText("ce-tab-matched-count", matched);
    setText("ce-tab-fav-count", state.favorites.length);
    setText("ce-dtab-fav-count", state.favorites.length);

    const conflictEl = shadowRoot.getElementById("ce-filter-conflict");
    if (conflictEl) {
      const targetDays = Filters.toOptionalNumber(state.filters.maxDeliveryDays);
      const daysOp = Filters.normalizeDeliveryDaysOp(state.filters.deliveryDaysOp);
      if (state.filters.origin === "china_global" && daysOp === "lte" && targetDays !== null && targetDays <= 11) {
        conflictEl.style.display = "block";
        conflictEl.textContent = `提示：中国馆/海外发货通常需 12–25 天，当前「送达 ≦ ${targetDays} 天」可能会过滤掉全部跨境商品，建议切为 ≧ 或放宽。`;
      } else if (state.filters.origin === "local_ru" && daysOp === "gte" && targetDays !== null && targetDays >= 7) {
        conflictEl.style.display = "block";
        conflictEl.textContent = `提示：俄区本土发货通常为 0–6 天，当前「送达 ≧ ${targetDays} 天」可能会过滤掉全部本土商品，建议切为 ≦ 或清空。`;
      } else {
        conflictEl.style.display = "none";
      }
    }

    renderNativeSyncButton();

    const selectedCount = Array.from(state.selectedSkus).filter((sku) => state.cardRecords.has(sku)).length;
    setText("ce-selected-label", `手动已选 ${selectedCount} 件`);
    const batchBtn = shadowRoot.getElementById("ce-batch-fav");
    if (batchBtn) {
      batchBtn.disabled = selectedCount === 0;
      batchBtn.textContent = `批量收藏到插件 (${selectedCount})`;
    }
  }

  function syncInputsFromState() {
    if (!shadowRoot) return;
    const f = state.filters;
    const n = state.nativeFilters;
    for (const btn of shadowRoot.querySelectorAll("#ce-origin-seg button")) {
      btn.classList.toggle("active", btn.getAttribute("data-origin") === f.origin);
    }
    const bindVal = (id, val) => {
      const el = shadowRoot.getElementById(id);
      if (el) el.value = val ?? "";
    };
    bindVal("ce-min-price", n.minPrice);
    bindVal("ce-max-price", n.maxPrice);
    bindVal("ce-native-sorting", n.sorting);
    bindVal("ce-native-delivery", n.delivery);
    const daysOp = Filters.normalizeDeliveryDaysOp(f.deliveryDaysOp);
    bindVal("ce-min-rating", f.minRating);
    bindVal("ce-days-op", daysOp);
    bindVal("ce-max-days", f.maxDeliveryDays);
    const daysInput = shadowRoot.getElementById("ce-max-days");
    if (daysInput) {
      daysInput.placeholder = daysOp === "gte" ? "送达 ≧ 天" : "送达 ≦ 天";
    }
    bindVal("ce-min-reviews", f.minReviews);
    bindVal("ce-max-reviews", f.maxReviews);
    bindVal("ce-inc-kw", f.includeKeywords);
    bindVal("ce-exc-kw", f.excludeKeywords);
    bindVal("ce-display-mode", Filters.normalizeDisplayMode(f.displayMode));

    const hr = shadowRoot.getElementById("ce-native-high-rating");
    if (hr) hr.checked = Boolean(n.highRating);
    const cc = shadowRoot.getElementById("ce-native-china-country");
    if (cc) cc.checked = Boolean(n.chinaCountry);
    const ads = shadowRoot.getElementById("ce-hide-ads");
    if (ads) ads.checked = Boolean(f.hideAds);
    const fav = shadowRoot.getElementById("ce-hide-favorited");
    if (fav) fav.checked = Boolean(f.hideFavorited);
    renderNativeSyncButton();
  }

  function updateFilter(patch) {
    state.filters = { ...state.filters, ...patch };
    state.filters.displayMode = Filters.normalizeDisplayMode(state.filters.displayMode);
    state.filters.deliveryDaysOp = Filters.normalizeDeliveryDaysOp(state.filters.deliveryDaysOp);
    persistFilters();
    syncInputsFromState();
    refreshAllCardBadges();
  }

  function updateNativeFilter(patch) {
    state.nativeFilters = { ...state.nativeFilters, ...patch };
    state.filters.minPrice = state.nativeFilters.minPrice;
    state.filters.maxPrice = state.nativeFilters.maxPrice;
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

    shadowRoot.getElementById("ce-tab-filters").addEventListener("click", () => {
      state.activeTab = "filters";
      applyActiveTab();
    });
    shadowRoot.getElementById("ce-tab-matched").addEventListener("click", () => {
      state.activeTab = "matched";
      applyActiveTab();
    });
    shadowRoot.getElementById("ce-tab-favorites").addEventListener("click", () => {
      state.activeTab = "favorites";
      applyActiveTab();
    });
    shadowRoot.getElementById("ce-dtab-product").addEventListener("click", () => {
      state.detailShowFavorites = false;
      applyActiveTab();
    });
    shadowRoot.getElementById("ce-dtab-favorites").addEventListener("click", () => {
      state.detailShowFavorites = true;
      applyActiveTab();
    });

    const toggleZh = shadowRoot.getElementById("ce-toggle-zh");
    if (toggleZh) {
      toggleZh.addEventListener("change", () => {
        handleUserDisplayToggle("zh", toggleZh.checked);
      });
    }
    const toggleCny = shadowRoot.getElementById("ce-toggle-cny");
    if (toggleCny) {
      toggleCny.addEventListener("change", () => {
        handleUserDisplayToggle("cny", toggleCny.checked);
      });
    }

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

    // 原生筛选控件
    const nativeInputMap = [
      ["ce-min-price", "minPrice", "input"],
      ["ce-max-price", "maxPrice", "input"],
      ["ce-native-sorting", "sorting", "change"],
      ["ce-native-delivery", "delivery", "change"],
    ];
    for (const [id, key, evt] of nativeInputMap) {
      const el = shadowRoot.getElementById(id);
      if (el) {
        el.addEventListener(evt, () => updateNativeFilter({ [key]: el.value }));
      }
    }
    shadowRoot.getElementById("ce-native-high-rating").addEventListener("change", (e) => {
      updateNativeFilter({ highRating: e.target.checked });
    });
    shadowRoot.getElementById("ce-native-china-country").addEventListener("change", (e) => {
      updateNativeFilter({ chinaCountry: e.target.checked });
    });

    // 插件二次补筛控件
    for (const btn of shadowRoot.querySelectorAll("#ce-origin-seg button")) {
      btn.addEventListener("click", () => {
        updateFilter({ origin: btn.getAttribute("data-origin") || "all" });
      });
    }

    const inputMap = [
      ["ce-min-rating", "minRating", "input"],
      ["ce-days-op", "deliveryDaysOp", "change"],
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
    shadowRoot.getElementById("ce-hide-favorited").addEventListener("change", (e) => {
      updateFilter({ hideFavorited: e.target.checked });
    });

    shadowRoot.getElementById("ce-reset-filters").addEventListener("click", () => {
      updateFilter({
        ...Filters.DEFAULT_FILTERS,
        minPrice: state.nativeFilters.minPrice,
        maxPrice: state.nativeFilters.maxPrice,
      });
      showToast("已重置插件二次补筛条件", "info");
    });

    shadowRoot.getElementById("ce-jump-china").addEventListener("click", () => {
      navigateToChinaPavilion();
    });

    const chinaSearchInput = shadowRoot.getElementById("ce-china-search-input");
    const chinaSearchBtn = shadowRoot.getElementById("ce-china-search-btn");
    const triggerChinaSearch = () => {
      const kw = String(chinaSearchInput?.value || "").trim();
      updateFilter({ origin: "china_global" });
      window.location.href = Filters.buildChinaSearchUrl(kw, window.location.origin);
    };
    if (chinaSearchBtn) chinaSearchBtn.addEventListener("click", triggerChinaSearch);
    if (chinaSearchInput) {
      chinaSearchInput.addEventListener("keydown", (e) => {
        if (e.key === "Enter") {
          e.preventDefault();
          triggerChinaSearch();
        }
      });
    }
    for (const presetBtn of shadowRoot.querySelectorAll("[data-ce-china-preset]")) {
      presetBtn.addEventListener("click", () => {
        const idx = Number(presetBtn.getAttribute("data-ce-china-preset"));
        const preset = Filters.CHINA_CATEGORY_PRESETS[idx];
        if (!preset) return;
        updateFilter({ origin: "china_global" });
        window.location.href = preset.url;
      });
    }

    shadowRoot.getElementById("ce-apply-native").addEventListener("click", () => {
      if (!Filters.supportsNativeFilterUrl(window.location.href)) {
        showToast("请先进入中国商品馆、类目页或搜索关键词，再同步 Ozon 服务端筛选", "warn");
        return;
      }
      const nextUrl = Filters.buildOzonNativeFilterUrl(
        window.location.href,
        state.filters,
        state.nativeFilters
      );
      if (nextUrl === window.location.href) {
        showToast("当前页面已与 Ozon 服务端筛选参数一致", "info");
        return;
      }
      showToast("正在同步到 Ozon 服务端筛选...", "info");
      window.location.href = nextUrl;
    });

    shadowRoot.getElementById("ce-select-matched").addEventListener("click", () => {
      let added = 0;
      for (const [sku, record] of state.cardRecords.entries()) {
        if (record.matched && !isProductFavorited(sku)) {
          state.selectedSkus.add(sku);
          added += 1;
        }
      }
      refreshAllCardBadges();
      showToast(`已勾选当前页 ${added} 件未收藏且符合条件的商品`, "info");
    });

    shadowRoot.getElementById("ce-clear-selected").addEventListener("click", () => {
      state.selectedSkus.clear();
      refreshAllCardBadges();
    });

    shadowRoot.getElementById("ce-batch-fav").addEventListener("click", () => {
      favoriteSelectedBatch();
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

    window.addEventListener("popstate", handleUrlChange);
    setInterval(handleUrlChange, 1000);

    chrome.storage.onChanged.addListener((changes, area) => {
      if (area !== "local") return;
      if (changes.championOzonSettings || changes.gongluOzonBridgeTokens) {
        syncErpContext(true);
      }
      if (changes[FAVORITES_STORAGE_KEY]) {
        setFavoritesList(changes[FAVORITES_STORAGE_KEY].newValue);
        refreshAllCardBadges();
        if (state.activeTab === "favorites" || state.detailShowFavorites) {
          renderFavoritesView();
        }
        if (isProductDetailPage()) renderDetailSection();
      }
      if (changes[DISPLAY_PREFS_KEY]?.newValue) {
        const prefs = changes[DISPLAY_PREFS_KEY].newValue;
        state.displayPrefs = {
          autoZh: typeof prefs.autoZh === "boolean" ? prefs.autoZh : null,
          autoCny: typeof prefs.autoCny === "boolean" ? prefs.autoCny : null,
        };
        syncDisplaySwitchesUi();
      }
    });

    chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
      if (message?.action === "TOGGLE_PANEL") {
        state.collapsed = !state.collapsed;
        persistCollapsed();
        applyCollapsedState();
        sendResponse({ ok: true, collapsed: state.collapsed });
        return;
      }
      if (message?.action === "GET_OZON_DISPLAY_STATE") {
        fetchOzonDisplayState()
          .then((live) => sendResponse({ ok: true, ...live, prefs: state.displayPrefs }))
          .catch(() => sendResponse({
            ok: true,
            language: state.ozonLanguage,
            currency: getActiveCurrency(),
            prefs: state.displayPrefs,
          }));
        return true;
      }
      if (message?.action === "SET_OZON_DISPLAY") {
        (async () => {
          const patch = {};
          let targetLocale = "";
          let targetCurrency = "";
          if (typeof message.zh === "boolean") {
            patch.autoZh = message.zh;
            targetLocale = message.zh ? "zh-Hans" : "ru";
          }
          if (typeof message.cny === "boolean") {
            patch.autoCny = message.cny;
            targetCurrency = message.cny ? "CNY" : "RUB";
          }
          await persistDisplayPrefs(patch);
          const res = await applyOzonNativeDisplay({ targetLocale, targetCurrency, reload: true });
          sendResponse(res);
        })();
        return true;
      }
    });
  }

  async function init() {
    await loadPersistedUiState();
    mountPanel();
    ingestInitialSsrStates();
    await Promise.all([syncErpContext(false), ensurePreferredDisplayOnLoad()]);
    scanPage();
    startWatchers();
  }

  init();
})();
