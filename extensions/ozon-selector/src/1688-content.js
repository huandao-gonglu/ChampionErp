/* gongluErp · 1688 页面直接采集助手（商详页直采当前 HTML 快照 + 搜索/图搜页基于当前登录态直接采入采集箱） */
(() => {
  if (window.top !== window) return;
  if (window.__CHAMPION_1688_CONTENT_LOADED__) return;

  const Parser = window.Champion1688Parser;
  if (!Parser || Parser.shouldSkip1688Panel(window.location.href)) return;
  window.__CHAMPION_1688_CONTENT_LOADED__ = true;

  const COLLAPSED_STORAGE_KEY = "gonglu1688PanelCollapsed";
  const FAVORITES_STORAGE_KEY = "gongluOzonFavorites";
  const DIM_IMPORTED_STORAGE_KEY = "gonglu1688DimImported";
  const LOGO_URL = chrome.runtime.getURL("icons/icon48.png");

  const state = {
    connectionMode: "desktop",
    erpConnected: false,
    erpPaired: false,
    erpAuthenticated: false,
    desktopAppName: "gongluErp",
    desktopPort: 0,
    erpUser: null,
    importedOfferIds: new Set(),
    importedUrls: new Set(),
    inboxTotal: 0,
    alibabaCount: 0,
    todayImported: 0,
    ozonRef: null,
    ozonRefDismissed: false,
    ozonRefQueryDraft: "",
    favorites: [],
    activeTab: "current", // current | favorites
    collapsed: false,
    dimImported: false,
    detailPreview: null,
    detailLastResult: null,
    cardRecords: new Map(), // offerId -> { el, offer }
    selectedOfferIds: new Set(),
    collectingOfferIds: new Set(),
    verifyOfferIds: new Set(),
    batchRunning: false,
    batchProgress: "",
    currentUrl: window.location.href,
    scanTimer: null,
    toastTimer: null,
  };

  let hostEl = null;
  let shadowRoot = null;

  function isDetailPage() {
    return Parser.is1688DetailPage(window.location.href);
  }

  function escapeHtml(raw) {
    return String(raw || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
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
    const toast = shadowRoot.getElementById("ce1688-toast");
    if (!toast) return;
    toast.textContent = text;
    toast.className = `ce-toast show ${kind}`;
    if (state.toastTimer) clearTimeout(state.toastTimer);
    state.toastTimer = setTimeout(() => {
      toast.className = "ce-toast";
    }, 4200);
  }

  function isOfferImported(offerId, url = "") {
    const cleanId = String(offerId || Parser.extract1688OfferId(url) || "").trim();
    if (cleanId && state.importedOfferIds.has(cleanId)) return true;
    const canonical = Parser.canonical1688OfferUrl(cleanId || url).replace(/\/+$/, "");
    return Boolean(canonical && state.importedUrls.has(canonical));
  }

  function markOfferImported(offerId, canonicalUrl = "") {
    const cleanId = String(offerId || Parser.extract1688OfferId(canonicalUrl) || "").trim();
    if (cleanId) {
      state.importedOfferIds.add(cleanId);
      state.verifyOfferIds.delete(cleanId);
      state.selectedOfferIds.delete(cleanId);
    }
    const cleanUrl = (canonicalUrl || Parser.canonical1688OfferUrl(cleanId)).replace(/\/+$/, "");
    if (cleanUrl) state.importedUrls.add(cleanUrl);
  }

  function formatOzonPrice(ref) {
    if (!ref) return "";
    if (ref.priceLabel) return ref.priceLabel;
    const num = Number(ref.price);
    if (!Number.isFinite(num) || num <= 0) return "";
    const curr = String(ref.currency || "RUB").toUpperCase();
    const text = Number.isInteger(num) ? String(num) : num.toFixed(2).replace(/\.?0+$/, "");
    if (curr === "CNY") return `¥${text}`;
    if (curr === "RUB") return `${text} ₽`;
    return `${text} ${curr}`;
  }

  async function loadPersistedState() {
    try {
      const stored = await chrome.storage.local.get([
        COLLAPSED_STORAGE_KEY,
        FAVORITES_STORAGE_KEY,
        DIM_IMPORTED_STORAGE_KEY,
      ]);
      if (typeof stored[COLLAPSED_STORAGE_KEY] === "boolean") {
        state.collapsed = stored[COLLAPSED_STORAGE_KEY];
      }
      if (typeof stored[DIM_IMPORTED_STORAGE_KEY] === "boolean") {
        state.dimImported = stored[DIM_IMPORTED_STORAGE_KEY];
      }
      state.favorites = Array.isArray(stored[FAVORITES_STORAGE_KEY])
        ? stored[FAVORITES_STORAGE_KEY]
        : [];
    } catch {}
  }

  async function syncTabOzonRef() {
    const res = await sendBackground({ action: "GET_TAB_OZON_REF" });
    if (res?.ok && res.ozonRef) {
      state.ozonRef = res.ozonRef;
      if (!state.ozonRefQueryDraft) {
        state.ozonRefQueryDraft = String(res.ozonRef.searchQuery || res.ozonRef.title || "").slice(0, 60);
      }
      renderOzonRefBox();
    }
  }

  async function syncErpContext(forceRefresh = false) {
    const res = await sendBackground({ action: "GET_CONTEXT", forceRefresh });
    if (!res || !res.ok) return;
    state.connectionMode = res.mode || res.settings?.connectionMode || "desktop";
    state.erpConnected = Boolean(res.session?.reachable);
    state.erpPaired = res.session?.paired !== false;
    state.erpAuthenticated = Boolean(res.session?.authenticated);
    state.desktopAppName = res.desktop?.appName || "gongluErp";
    state.desktopPort = Number(res.desktop?.port || 0);
    state.erpUser = res.session?.user || null;
    state.todayImported = Number(res.today?.imported || 0);
    if (res.imported?.ok) {
      state.importedOfferIds = new Set((res.imported.offerIds || []).map(String));
      state.importedUrls = new Set((res.imported.urls || []).map(String));
      state.inboxTotal = Number(res.imported.total || 0);
      state.alibabaCount = Number(res.imported.alibabaCount || state.importedOfferIds.size);
    }
    renderHeaderAndStats();
    refreshAllCardBadges();
    if (isDetailPage()) renderDetailView();
  }

  function isOzonRefFavorited() {
    const sku = String(state.ozonRef?.sku || "");
    return Boolean(sku && state.favorites.some((item) => String(item.sku) === sku));
  }

  async function toggleFavoriteOzonRef() {
    if (!state.ozonRef?.sku) return;
    const sku = String(state.ozonRef.sku);
    const exists = state.favorites.some((item) => String(item.sku) === sku);
    let next;
    if (exists) {
      next = state.favorites.filter((item) => String(item.sku) !== sku);
      showToast("已从插件收藏夹移除该 Ozon 参考品", "info");
    } else {
      const now = Date.now();
      next = [
        {
          sku,
          url: state.ozonRef.url || `https://www.ozon.ru/product/${sku}/`,
          title: state.ozonRef.title || `Ozon 商品 ${sku}`,
          price: state.ozonRef.price ?? null,
          originalPrice: null,
          currency: state.ozonRef.currency || "RUB",
          rating: state.ozonRef.rating ?? null,
          reviewsCount: state.ozonRef.reviewsCount ?? null,
          origin: "unknown",
          originLabel: state.ozonRef.originLabel || "未明确",
          originReason: "",
          deliveryDays: null,
          mainImage: state.ozonRef.mainImage || "",
          images: state.ozonRef.mainImage ? [state.ozonRef.mainImage] : [],
          note: "",
          savedAt: now,
          updatedAt: now,
          matchedOffers: [],
        },
        ...state.favorites,
      ];
      showToast("已收藏该 Ozon 参考品", "success");
    }
    state.favorites = next;
    await chrome.storage.local.set({ [FAVORITES_STORAGE_KEY]: next });
    renderOzonRefBox();
    renderHeaderAndStats();
    if (state.activeTab === "favorites") renderFavoritesView();
  }

  function captureCurrentDetailSnapshot() {
    const html = document.documentElement ? document.documentElement.outerHTML : "";
    const text = document.body ? String(document.body.innerText || "").slice(0, 200000) : "";
    const title = String(document.title || "").trim();
    const frameReason = Parser.detectVerificationFrameInDom(document);
    const preview = Parser.extract1688ContextPreview(html, window.location.href, title);
    const offerId = preview.offerId || Parser.extract1688OfferId(window.location.href);
    const canonicalUrl = Parser.canonical1688OfferUrl(offerId || window.location.href);

    const imageUrls = [];
    const seen = new Set();
    for (const img of document.images || []) {
      const raw = img.currentSrc || img.src || "";
      if (!raw || raw.startsWith("chrome-extension://") || raw.startsWith("data:")) continue;
      const normalized = Parser.normalizeImageUrl(raw, canonicalUrl || window.location.href);
      if (!normalized || seen.has(normalized)) continue;
      seen.add(normalized);
      imageUrls.push(normalized);
      if (imageUrls.length >= 100) break;
    }

    return {
      offerId,
      preview,
      payload: {
        source_url: canonicalUrl,
        final_url: window.location.href,
        platform: "1688",
        title,
        html,
        text,
        image_urls: imageUrls,
        frame_reason: frameReason,
      },
      detailUrl: preview.detailUrl || "",
    };
  }

  async function collectCurrentDetailPage() {
    const captured = captureCurrentDetailSnapshot();
    const offerId = captured.offerId;
    if (!offerId || !captured.payload.source_url) {
      showToast("未能识别当前 1688 商品编号，请确认处于商品详情页", "error");
      return;
    }
    if (state.collectingOfferIds.has(offerId)) return;

    // 采集前先本地做一次与后端一致的验证/登录快速提示
    const issue = Parser.detect1688PageIssue({
      url: captured.payload.final_url,
      expectedUrl: captured.payload.source_url,
      html: captured.payload.html,
      text: captured.payload.text,
      title: captured.payload.title,
      frameReason: captured.payload.frame_reason,
    });
    if (issue === "LOGIN") {
      showToast("当前 1688 页面未登录买家账号，请先登录后再点击采集", "warn");
      state.detailLastResult = { ok: false, kind: "warn", message: "未登录 1688 买家账号，请先完成登录。" };
      renderDetailView();
      return;
    }
    if (issue === "SLIDER" || issue === "CAPTCHA") {
      showToast("当前 1688 页面存在滑块/安全验证，请先完成验证后再采集", "warn");
      state.detailLastResult = { ok: false, kind: "warn", message: "请先完成页面上的滑块/安全验证。" };
      renderDetailView();
      return;
    }

    state.collectingOfferIds.add(offerId);
    state.detailLastResult = null;
    renderDetailView();
    showToast("正在抓取当前 1688 商品详情与图片并写入 ERP 采集箱...", "info");

    try {
      const res = await sendBackground({
        action: "COLLECT_1688_PAGE_SNAPSHOT",
        snapshot: captured.payload,
        detailUrl: captured.detailUrl,
        ozonSku: state.ozonRef?.sku || "",
      });
      if (res?.ok || res?.partial) {
        markOfferImported(offerId, res.source_url || captured.payload.source_url);
        if (typeof res.todayImported === "number") state.todayImported = res.todayImported;
        const skuTip = res.sku_count ? `${res.sku_count} 个 SKU` : "";
        const imgTip = res.image_count
          ? `入池 ${res.downloaded_image_count ?? 0}/${res.image_count} 张图`
          : "未采到图片";
        const detailBits = [skuTip, imgTip].filter(Boolean).join("，");
        if (res.partial && !res.ok) {
          const msg = `已部分采入采集箱（${detailBits}），请在采集箱检查补充。`;
          state.detailLastResult = { ok: true, kind: "warn", message: msg, productId: res.product_id || "" };
          showToast(msg, "warn");
        } else {
          const verb = res.already_existed ? "已更新 ERP 采集箱" : "已采入 ERP 采集箱";
          const msg = `${verb}：${(res.title || captured.preview.title).slice(0, 24)}（${detailBits}）`;
          state.detailLastResult = { ok: true, kind: "ok", message: msg, productId: res.product_id || "" };
          showToast(msg, "success");
        }
      } else {
        const msg = res?.error || "采集 1688 商品失败";
        state.detailLastResult = {
          ok: false,
          kind: res?.status === "verification_required" ? "warn" : "err",
          message: msg,
        };
        showToast(msg, res?.status === "verification_required" ? "warn" : "error");
      }
    } finally {
      state.collectingOfferIds.delete(offerId);
      renderHeaderAndStats();
      renderDetailView();
    }
  }

  async function collectOfferFromCard(offer, options = {}) {
    const offerId = String(offer?.offerId || "").trim();
    if (!offerId) return { ok: false, error: "缺少 1688 商品编号" };
    if (state.collectingOfferIds.has(offerId)) return { ok: false, error: "正在采集中" };

    state.collectingOfferIds.add(offerId);
    state.verifyOfferIds.delete(offerId);
    updateCardBadge(offerId);
    try {
      const res = await sendBackground({
        action: "COLLECT_1688_OFFER_BY_URL",
        offerId,
        url: offer.url || Parser.canonical1688OfferUrl(offerId),
        titleHint: offer.title || "",
        ozonSku: state.ozonRef?.sku || "",
      });
      if (res?.ok || res?.partial) {
        markOfferImported(offerId, res.source_url || offer.url);
        if (typeof res.todayImported === "number") state.todayImported = res.todayImported;
        if (!options.silent) {
          const verb = res.already_existed ? "已更新采集箱" : "已采入采集箱";
          const bits = [
            res.sku_count ? `${res.sku_count} SKU` : "",
            res.image_count ? `${res.downloaded_image_count ?? 0}/${res.image_count} 图` : "",
          ].filter(Boolean).join(" · ");
          showToast(
            `${verb}：${(res.title || offer.title || offerId).slice(0, 22)}${bits ? `（${bits}）` : ""}`,
            res.partial && !res.ok ? "warn" : "success"
          );
        }
        return res;
      }
      if (res?.status === "verification_required") {
        state.verifyOfferIds.add(offerId);
        if (!options.silent) {
          showToast(`${res.error || "需要登录或安全验证"}，可点卡片「打开验证」在商详页直采`, "warn");
        }
      } else if (!options.silent) {
        showToast(res?.error || "采集失败", "error");
      }
      return res || { ok: false, error: "采集失败" };
    } finally {
      state.collectingOfferIds.delete(offerId);
      updateCardBadge(offerId);
      renderHeaderAndStats();
    }
  }

  async function collectSelectedBatch() {
    if (state.batchRunning) return;
    const ids = Array.from(state.selectedOfferIds).filter((id) => state.cardRecords.has(id));
    if (!ids.length) {
      showToast("请先勾选要采入 ERP 采集箱的 1688 商品", "warn");
      return;
    }
    state.batchRunning = true;
    let success = 0;
    let failed = 0;
    let lastError = "";
    let pausedByVerify = false;
    try {
      for (let i = 0; i < ids.length; i += 1) {
        const id = ids[i];
        const rec = state.cardRecords.get(id);
        if (!rec) continue;
        state.batchProgress = `正在采集 ${i + 1}/${ids.length}...`;
        renderHeaderAndStats();
        const res = await collectOfferFromCard(rec.offer, { silent: true });
        if (res?.ok || res?.partial) {
          success += 1;
        } else {
          failed += 1;
          lastError = res?.error || "未知错误";
          if (res?.status === "verification_required") {
            pausedByVerify = true;
            break;
          }
          if (
            [
              "UNAUTHENTICATED",
              "ERP_UNREACHABLE",
              "DESKTOP_NOT_RUNNING",
              "BRIDGE_PAIRING_REQUIRED",
              "DESKTOP_UNAUTHENTICATED",
            ].includes(res?.code)
          ) {
            break;
          }
        }
        if (i < ids.length - 1) {
          // 防风控随机节流：1500~2500ms
          const delayMs = 1500 + Math.floor(Math.random() * 1000);
          await new Promise((r) => setTimeout(r, delayMs));
        }
      }
      if (pausedByVerify) {
        showToast(`已成功 ${success} 件；触发 1688 登录/验证已暂停，请打开商详页验证后继续`, "warn");
      } else if (failed === 0) {
        showToast(`批量采集完成：成功入箱 ${success} 件 1688 商品`, "success");
      } else {
        showToast(`批量完成：成功 ${success} 件，失败 ${failed} 件（${lastError}）`, "warn");
      }
    } finally {
      state.batchRunning = false;
      state.batchProgress = "";
      renderHeaderAndStats();
      refreshAllCardBadges();
    }
  }

  // ---------------------------------------------------------------------------
  // 搜索页 / 图搜页卡片发现与角标注入
  // ---------------------------------------------------------------------------

  function countDistinctOfferIds(container) {
    const ids = new Set();
    const selfId = Parser.extractOfferIdFromElement(container);
    if (selfId) ids.add(selfId);
    const nodes = container.querySelectorAll('a[href*="/offer/"], a[href*="offerId="], a[href*="offer_id="], [data-offer-id], [data-offerid]');
    for (const node of nodes) {
      if (node.closest("[data-champion-1688-badge]")) continue;
      const id = Parser.extractOfferIdFromElement(node);
      if (id) ids.add(id);
      if (ids.size > 1) break;
    }
    return ids.size;
  }

  function findOfferCardContainer(seedNode) {
    let node = seedNode;
    let best = null;
    for (let depth = 0; depth < 8 && node && node !== document.body; depth += 1) {
      const tag = node.tagName;
      if (tag === "HEADER" || tag === "FOOTER" || tag === "NAV" || tag === "MAIN") break;
      const count = countDistinctOfferIds(node);
      if (count > 1) break;
      if (count === 1 && node.querySelector("img")) {
        const rect = node.getBoundingClientRect();
        if (rect.width >= 135 && rect.height >= 165 && rect.width <= 960 && rect.height <= 920) {
          best = node;
          if (rect.height >= 230) return node;
        }
      }
      node = node.parentElement;
    }
    return best;
  }

  function discoverOfferCards() {
    const seeds = document.querySelectorAll(
      'a[href*="/offer/"], a[href*="offerId="], a[href*="offer_id="], [data-offer-id], [data-offerid]'
    );
    const seenEl = new Set();
    const byOfferId = new Map();
    for (const seed of seeds) {
      if (seed.closest("header, footer, nav, [data-champion-1688-host], [data-champion-1688-badge]")) continue;
      const offerId = Parser.extractOfferIdFromElement(seed);
      if (!offerId) continue;
      const container = findOfferCardContainer(seed);
      if (!container || seenEl.has(container)) continue;
      seenEl.add(container);
      if (!byOfferId.has(offerId)) {
        byOfferId.set(offerId, container);
      }
    }
    return byOfferId;
  }

  function applyCardDimming(record) {
    const el = record.el;
    if (!el || !el.isConnected) return;
    const imported = isOfferImported(record.offer.offerId, record.offer.url);
    if (state.dimImported && imported) {
      el.style.opacity = "0.4";
    } else {
      el.style.opacity = "";
    }
  }

  function updateCardBadge(offerId) {
    const rec = state.cardRecords.get(offerId);
    if (!rec || !rec.el || !rec.el.isConnected) return;
    const { el, offer } = rec;
    let strip = el.querySelector(":scope > [data-champion-1688-badge]");
    if (!strip) {
      strip = document.createElement("div");
      strip.setAttribute("data-champion-1688-badge", offerId);
      strip.style.cssText = [
        "width: 100%;",
        "box-sizing: border-box;",
        "margin-top: 6px;",
        "padding: 5px 6px;",
        "border-radius: 6px;",
        "background: #fafafa;",
        "border: 1px solid #e4e4e7;",
        "font-family: Inter, system-ui, -apple-system, BlinkMacSystemFont, 'Segoe UI', 'PingFang SC', 'Microsoft YaHei', sans-serif;",
        "font-size: 11px;",
        "line-height: 1.3;",
        "color: #09090b;",
        "display: flex;",
        "align-items: center;",
        "justify-content: space-between;",
        "gap: 5px;",
        "position: relative;",
        "z-index: 4;",
      ].join("");
      strip.addEventListener("click", (e) => e.stopPropagation());
      el.appendChild(strip);
    }

    const imported = isOfferImported(offerId, offer.url);
    const collecting = state.collectingOfferIds.has(offerId);
    const needsVerify = state.verifyOfferIds.has(offerId);
    const checked = state.selectedOfferIds.has(offerId);
    const renderKey = `${imported ? 1 : 0}|${collecting ? 1 : 0}|${needsVerify ? 1 : 0}|${checked ? 1 : 0}`;
    if (strip.dataset.ceRenderKey === renderKey) {
      applyCardDimming(rec);
      return;
    }
    strip.dataset.ceRenderKey = renderKey;

    const btnStyle = needsVerify
      ? "background:#fffbeb;color:#b45309;border:1px solid #fcd34d;"
      : imported
        ? "background:#f0fdf4;color:#15803d;border:1px solid #bbf7d0;"
        : "background:#16a34a;color:#ffffff;border:1px solid #16a34a;";
    const btnText = collecting
      ? "采集中..."
      : needsVerify
        ? "打开验证 →"
        : imported
          ? "已入采集箱 ✓"
          : "采入采集箱";

    strip.innerHTML = `
      <label style="display:inline-flex;align-items:center;gap:4px;min-width:0;cursor:pointer;color:#71717a;font-size:10px;">
        <input type="checkbox" data-ce1688-check="1" ${checked ? "checked" : ""} ${collecting ? "disabled" : ""} style="margin:0;width:13px;height:13px;cursor:pointer;accent-color:#16a34a;flex:0 0 auto;" title="勾选用于批量采集" />
        <span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${escapeHtml(offerId.slice(-6))}</span>
      </label>
      <button type="button" data-ce1688-collect="1" ${collecting ? "disabled" : ""} style="flex:1;min-width:0;padding:4px 6px;border-radius:5px;font-size:10.5px;font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;cursor:${collecting ? "wait" : "pointer"};${btnStyle}">
        ${btnText}
      </button>
    `;

    const cb = strip.querySelector("[data-ce1688-check]");
    if (cb) {
      cb.addEventListener("change", (e) => {
        e.stopPropagation();
        if (cb.checked) state.selectedOfferIds.add(offerId);
        else state.selectedOfferIds.delete(offerId);
        renderHeaderAndStats();
      });
    }
    const btn = strip.querySelector("[data-ce1688-collect]");
    if (btn) {
      btn.addEventListener("click", (e) => {
        e.preventDefault();
        e.stopPropagation();
        if (needsVerify) {
          sendBackground({
            action: "OPEN_1688_OFFER_TAB",
            url: offer.url || Parser.canonical1688OfferUrl(offerId),
            ozonRef: state.ozonRef,
          });
          return;
        }
        collectOfferFromCard(offer);
      });
    }
    applyCardDimming(rec);
  }

  function refreshAllCardBadges() {
    for (const [id, rec] of state.cardRecords.entries()) {
      if (!rec.el || !rec.el.isConnected) {
        state.cardRecords.delete(id);
        continue;
      }
      updateCardBadge(id);
    }
  }

  function scanPage() {
    if (isDetailPage()) {
      const html = document.documentElement ? document.documentElement.outerHTML : "";
      state.detailPreview = Parser.extract1688ContextPreview(html, window.location.href, document.title);
      renderModeLayout();
      renderDetailView();
      renderHeaderAndStats();
      return;
    }

    renderModeLayout();
    const cards = discoverOfferCards();
    for (const [offerId, el] of cards.entries()) {
      const offer = Parser.parse1688SearchCardFromDom(el, offerId, window.location.origin);
      if (!offer) continue;
      state.cardRecords.set(offerId, { el, offer });
      updateCardBadge(offerId);
    }
    for (const [offerId, rec] of state.cardRecords.entries()) {
      if (!rec.el || !rec.el.isConnected) {
        state.cardRecords.delete(offerId);
      }
    }
    renderHeaderAndStats();
  }

  function scheduleScan() {
    if (state.scanTimer) clearTimeout(state.scanTimer);
    state.scanTimer = setTimeout(scanPage, 320);
  }

  // ---------------------------------------------------------------------------
  // 悬浮面板 UI
  // ---------------------------------------------------------------------------

  function mountPanel() {
    if (hostEl && hostEl.isConnected) return;
    hostEl = document.createElement("div");
    hostEl.setAttribute("data-champion-1688-host", "1");
    hostEl.style.cssText = "position:fixed;top:116px;right:14px;z-index:2147483640;";
    shadowRoot = hostEl.attachShadow({ mode: "open" });

    shadowRoot.innerHTML = `
      <style>
        :host {
          --ce-primary-50: #f0fdf4;
          --ce-primary-100: #dcfce7;
          --ce-primary-200: #bbf7d0;
          --ce-primary-500: #22c55e;
          --ce-primary-600: #16a34a;
          --ce-primary-700: #15803d;
          --ce-primary-800: #166534;
          --ce-surface-page: #f4f4f5;
          --ce-surface-card: #ffffff;
          --ce-surface-subtle: #fafafa;
          --ce-text-primary: #09090b;
          --ce-text-secondary: #3f3f46;
          --ce-text-muted: #71717a;
          --ce-border: #e4e4e7;
          --ce-border-strong: #d4d4d8;
          --ce-warn-bg: #fffbeb;
          --ce-warn-text: #b45309;
          --ce-warn-border: #fde68a;
          --ce-danger-bg: #fff1f2;
          --ce-danger-text: #be123c;
        }
        * {
          box-sizing: border-box;
          font-family: Inter, system-ui, -apple-system, BlinkMacSystemFont, 'Segoe UI', 'PingFang SC', 'Microsoft YaHei', sans-serif;
        }
        .ce-fab {
          display: none;
          align-items: center;
          gap: 7px;
          padding: 8px 12px;
          border-radius: 8px;
          border: 1px solid #27272a;
          background: #18181b;
          color: #ffffff;
          font-size: 12px;
          font-weight: 600;
          cursor: pointer;
          box-shadow: 0 12px 28px rgba(15, 23, 42, 0.22);
        }
        .ce-fab:hover { background: #27272a; }
        .ce-fab.visible { display: inline-flex; }
        .ce-fab-dot { width: 7px; height: 7px; border-radius: 999px; background: var(--ce-primary-500); }

        .ce-panel {
          width: 320px;
          max-height: calc(100vh - 136px);
          display: flex;
          flex-direction: column;
          overflow: hidden;
          background: var(--ce-surface-card);
          color: var(--ce-text-primary);
          border: 1px solid var(--ce-border);
          border-radius: 10px;
          box-shadow: 0 14px 35px rgba(15, 23, 42, 0.14);
          font-size: 12px;
          -webkit-font-smoothing: antialiased;
        }
        .ce-panel.collapsed { display: none; }
        .ce-head {
          flex: 0 0 auto;
          display: flex;
          align-items: center;
          justify-content: space-between;
          gap: 6px;
          padding: 9px 11px;
          border-bottom: 1px solid var(--ce-border);
          background: var(--ce-surface-card);
        }
        .ce-title {
          display: flex;
          align-items: center;
          gap: 6px;
          font-size: 12.5px;
          font-weight: 700;
          min-width: 0;
        }
        .ce-logo {
          width: 22px;
          height: 22px;
          border-radius: 6px;
          border: 1px solid var(--ce-border);
          padding: 2px;
          display: inline-flex;
          align-items: center;
          justify-content: center;
          flex: 0 0 auto;
        }
        .ce-logo img { width: 100%; height: 100%; border-radius: 3px; display: block; }
        .ce-dot { width: 7px; height: 7px; border-radius: 999px; background: #a1a1aa; flex: 0 0 auto; }
        .ce-dot.ok { background: var(--ce-primary-500); }
        .ce-dot.warn { background: #f59e0b; }
        .ce-head-actions { display: flex; gap: 4px; flex: 0 0 auto; }
        .ce-top {
          flex: 0 0 auto;
          padding: 8px 11px;
          border-bottom: 1px solid var(--ce-border);
          display: flex;
          flex-direction: column;
          gap: 6px;
        }
        .ce-status {
          display: flex;
          align-items: center;
          justify-content: space-between;
          gap: 6px;
          padding: 5px 8px;
          background: var(--ce-surface-subtle);
          border: 1px solid var(--ce-border);
          border-radius: 6px;
          font-size: 11px;
          color: var(--ce-text-secondary);
        }
        .ce-tabs {
          display: grid;
          grid-template-columns: 1fr 1fr;
          gap: 3px;
          background: var(--ce-surface-page);
          border: 1px solid var(--ce-border);
          padding: 2px;
          border-radius: 6px;
        }
        .ce-tabs button {
          border: none;
          background: transparent;
          color: var(--ce-text-muted);
          font-size: 11.5px;
          font-weight: 600;
          padding: 5px 6px;
          border-radius: 4px;
          cursor: pointer;
        }
        .ce-tabs button.active {
          background: var(--ce-surface-card);
          color: var(--ce-primary-700);
          box-shadow: 0 1px 2px rgba(15, 23, 42, 0.08);
        }
        .ce-body {
          flex: 1 1 auto;
          min-height: 0;
          overflow-y: auto;
          overscroll-behavior: contain;
          padding: 8px 11px;
          background: var(--ce-surface-page);
          display: flex;
          flex-direction: column;
          gap: 8px;
        }
        .ce-body::-webkit-scrollbar { width: 6px; }
        .ce-body::-webkit-scrollbar-thumb { background: #d4d4d8; border-radius: 999px; }
        .ce-card {
          background: var(--ce-surface-card);
          border: 1px solid var(--ce-border);
          border-radius: 8px;
          padding: 9px;
          display: flex;
          flex-direction: column;
          gap: 7px;
        }
        .ce-card.ref {
          border-color: #fde68a;
          background: #fffdf5;
        }
        .ce-row { display: flex; align-items: center; gap: 6px; }
        .ce-kv-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 5px; }
        .ce-kv-grid.three { grid-template-columns: repeat(3, 1fr); }
        .ce-kv {
          background: var(--ce-surface-subtle);
          border: 1px solid var(--ce-border);
          border-radius: 6px;
          padding: 5px 7px;
        }
        .ce-kv span { display: block; font-size: 10px; color: var(--ce-text-muted); }
        .ce-kv b { font-size: 11.5px; color: var(--ce-text-primary); }
        .ce-btn {
          padding: 5px 9px;
          border-radius: 6px;
          border: 1px solid var(--ce-border-strong);
          background: var(--ce-surface-card);
          color: var(--ce-text-secondary);
          font-size: 11.5px;
          font-weight: 600;
          cursor: pointer;
          white-space: nowrap;
        }
        .ce-btn:hover:not(:disabled) { background: var(--ce-surface-subtle); color: var(--ce-text-primary); }
        .ce-btn.primary { background: var(--ce-primary-600); border-color: var(--ce-primary-600); color: #ffffff; }
        .ce-btn.primary:hover:not(:disabled) { background: var(--ce-primary-700); border-color: var(--ce-primary-700); color: #ffffff; }
        .ce-btn.soft { background: var(--ce-primary-50); border-color: var(--ce-primary-200); color: var(--ce-primary-700); }
        .ce-btn.warn { background: var(--ce-warn-bg); border-color: #fcd34d; color: var(--ce-warn-text); }
        .ce-btn:disabled { opacity: 0.5; cursor: not-allowed; }
        .ce-input {
          width: 100%;
          padding: 5px 7px;
          border: 1px solid var(--ce-border-strong);
          border-radius: 5px;
          font-size: 11.5px;
          outline: none;
          background: #ffffff;
          color: var(--ce-text-primary);
        }
        .ce-input:focus { border-color: var(--ce-primary-500); box-shadow: 0 0 0 2px var(--ce-primary-100); }
        .ce-note { font-size: 10.5px; color: var(--ce-text-muted); line-height: 1.45; }
        .ce-banner {
          padding: 7px 8px;
          border-radius: 6px;
          font-size: 11px;
          line-height: 1.4;
          display: flex;
          flex-direction: column;
          gap: 5px;
        }
        .ce-banner.ok { background: var(--ce-primary-50); border: 1px solid var(--ce-primary-200); color: var(--ce-primary-800); }
        .ce-banner.warn { background: var(--ce-warn-bg); border: 1px solid var(--ce-warn-border); color: var(--ce-warn-text); }
        .ce-banner.err { background: var(--ce-danger-bg); border: 1px solid #fecdd3; color: var(--ce-danger-text); }
        .ce-footer {
          flex: 0 0 auto;
          padding: 8px 11px 10px;
          border-top: 1px solid var(--ce-border);
          background: var(--ce-surface-card);
          display: flex;
          flex-direction: column;
          gap: 6px;
        }
        .ce-thumb {
          width: 42px;
          height: 42px;
          border-radius: 5px;
          border: 1px solid var(--ce-border);
          object-fit: cover;
          background: var(--ce-surface-subtle);
          flex: 0 0 auto;
        }
        .ce-clamp2 {
          display: -webkit-box;
          -webkit-line-clamp: 2;
          -webkit-box-orient: vertical;
          overflow: hidden;
          font-size: 11.5px;
          font-weight: 600;
          line-height: 1.35;
        }
        .ce-toast {
          position: fixed;
          right: 16px;
          bottom: 16px;
          max-width: 360px;
          padding: 9px 13px;
          border-radius: 8px;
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
      </style>

      <button type="button" id="ce1688-fab" class="ce-fab">
        <img src="${LOGO_URL}" alt="" style="width:16px;height:16px;border-radius:4px;" />
        <span class="ce-fab-dot"></span>
        <span>gongluErp 采集</span>
      </button>

      <div id="ce1688-panel" class="ce-panel">
        <div class="ce-head">
          <div class="ce-title">
            <span class="ce-logo"><img src="${LOGO_URL}" alt="" /></span>
            <span id="ce1688-dot" class="ce-dot"></span>
            <span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">gongluErp · 1688 采集</span>
          </div>
          <div class="ce-head-actions">
            <button type="button" id="ce1688-open-lib" class="ce-btn" style="padding:3px 7px;font-size:11px;">采集箱</button>
            <button type="button" id="ce1688-collapse" class="ce-btn" style="padding:3px 7px;font-size:11px;">收起</button>
          </div>
        </div>

        <div class="ce-top">
          <div class="ce-status">
            <span id="ce1688-status" style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">连接 gongluErp 中...</span>
            <button type="button" id="ce1688-pair" class="ce-btn primary" style="display:none;padding:2px 7px;font-size:10.5px;">一键配对</button>
          </div>
          <div class="ce-tabs">
            <button type="button" id="ce1688-tab-current" class="active">当前页采集</button>
            <button type="button" id="ce1688-tab-favs">Ozon 收藏 (<span id="ce1688-fav-count">0</span>)</button>
          </div>
        </div>

        <div id="ce1688-body" class="ce-body">
          <div id="ce1688-ref-box" class="ce-card ref" style="display:none;"></div>

          <div id="ce1688-current-view" style="display:flex;flex-direction:column;gap:8px;">
            <div id="ce1688-detail-card" class="ce-card" style="display:none;"></div>
            <div id="ce1688-list-card" class="ce-card" style="display:none;">
              <div class="ce-kv-grid three">
                <div class="ce-kv" style="text-align:center;"><b id="ce1688-stat-found">0</b><span>已识别</span></div>
                <div class="ce-kv" style="text-align:center;"><b id="ce1688-stat-imported" style="color:var(--ce-primary-700);">0</b><span>已入箱</span></div>
                <div class="ce-kv" style="text-align:center;"><b id="ce1688-stat-selected">0</b><span>已勾选</span></div>
              </div>
              <label style="display:flex;align-items:center;gap:6px;font-size:11px;color:var(--ce-text-secondary);cursor:pointer;">
                <input id="ce1688-dim-imported" type="checkbox" style="accent-color:#16a34a;" />
                置灰弱化已在采集箱的商品
              </label>
              <div class="ce-note">直接点击卡片下方「采入采集箱」，将使用当前浏览器登录态抓取商详页并入库（不走 API、不推入待采集列表）。如遇验证提示，点「打开验证」在商详页直采即可。</div>
            </div>
          </div>

          <div id="ce1688-favs-view" style="display:none;flex-direction:column;gap:6px;"></div>
        </div>

        <div id="ce1688-footer" class="ce-footer" style="display:none;">
          <div class="ce-row" style="justify-content:space-between;">
            <span id="ce1688-selected-label" style="font-size:11.5px;font-weight:600;">已选 0 件</span>
            <div class="ce-row" style="gap:4px;">
              <button type="button" id="ce1688-select-new" class="ce-btn" style="padding:3px 7px;font-size:10.5px;">勾选未入箱</button>
              <button type="button" id="ce1688-clear-sel" class="ce-btn" style="padding:3px 7px;font-size:10.5px;">清空</button>
            </div>
          </div>
          <button type="button" id="ce1688-batch-collect" class="ce-btn primary" disabled>批量采入 ERP 采集箱 (0)</button>
        </div>
      </div>

      <div id="ce1688-toast" class="ce-toast"></div>
    `;

    document.documentElement.appendChild(hostEl);
    bindEvents();
    applyCollapsed();
    renderModeLayout();
    renderOzonRefBox();
    renderHeaderAndStats();
  }

  function applyCollapsed() {
    if (!shadowRoot) return;
    const panel = shadowRoot.getElementById("ce1688-panel");
    const fab = shadowRoot.getElementById("ce1688-fab");
    if (panel) panel.classList.toggle("collapsed", state.collapsed);
    if (fab) fab.classList.toggle("visible", state.collapsed);
  }

  function renderModeLayout() {
    if (!shadowRoot) return;
    const detail = isDetailPage();
    const isFavs = state.activeTab === "favorites";
    const tabCurrent = shadowRoot.getElementById("ce1688-tab-current");
    const tabFavs = shadowRoot.getElementById("ce1688-tab-favs");
    const currentView = shadowRoot.getElementById("ce1688-current-view");
    const favsView = shadowRoot.getElementById("ce1688-favs-view");
    const detailCard = shadowRoot.getElementById("ce1688-detail-card");
    const listCard = shadowRoot.getElementById("ce1688-list-card");
    const footer = shadowRoot.getElementById("ce1688-footer");
    const dimCheckbox = shadowRoot.getElementById("ce1688-dim-imported");

    if (tabCurrent) {
      tabCurrent.classList.toggle("active", !isFavs);
      tabCurrent.textContent = detail ? "当前商品采集" : "列表页采集";
    }
    if (tabFavs) tabFavs.classList.toggle("active", isFavs);
    if (currentView) currentView.style.display = isFavs ? "none" : "flex";
    if (favsView) favsView.style.display = isFavs ? "flex" : "none";
    if (detailCard) detailCard.style.display = detail ? "flex" : "none";
    if (listCard) listCard.style.display = detail ? "none" : "flex";
    if (footer) footer.style.display = !isFavs && !detail ? "flex" : "none";
    if (dimCheckbox) dimCheckbox.checked = Boolean(state.dimImported);
  }

  function renderOzonRefBox() {
    if (!shadowRoot) return;
    if (shadowRoot.activeElement && shadowRoot.activeElement.id === "ce1688-ref-query") return;
    const box = shadowRoot.getElementById("ce1688-ref-box");
    if (!box) return;
    if (!state.ozonRef || state.ozonRefDismissed || state.activeTab === "favorites") {
      box.style.display = "none";
      return;
    }
    const ref = state.ozonRef;
    const priceText = formatOzonPrice(ref);
    const fav = isOzonRefFavorited();
    box.style.display = "flex";
    box.innerHTML = `
      <div class="ce-row" style="justify-content:space-between;">
        <span style="font-size:10.5px;font-weight:700;color:#b45309;">当前找货 · Ozon 参考品</span>
        <div class="ce-row" style="gap:4px;">
          <button type="button" id="ce1688-ref-fav" class="ce-btn ${fav ? "warn" : ""}" style="padding:1px 6px;font-size:10px;">${fav ? "★已收藏" : "☆收藏"}</button>
          <button type="button" id="ce1688-ref-close" class="ce-btn" style="padding:1px 5px;font-size:10px;">×</button>
        </div>
      </div>
      <div class="ce-row" style="align-items:flex-start;">
        ${ref.mainImage ? `<img class="ce-thumb" src="${escapeHtml(ref.mainImage)}" alt="" />` : ""}
        <div style="flex:1;min-width:0;display:flex;flex-direction:column;gap:3px;">
          <a href="${escapeHtml(ref.url || "#")}" target="_blank" rel="noopener noreferrer" class="ce-clamp2" style="color:var(--ce-text-primary);text-decoration:none;" title="打开 Ozon 原商品页">${escapeHtml(ref.title || `Ozon #${ref.sku}`)}</a>
          <div style="font-size:10.5px;color:var(--ce-text-muted);display:flex;gap:6px;flex-wrap:wrap;">
            ${priceText ? `<b style="color:#b45309;">Ozon ${escapeHtml(priceText)}</b>` : ""}
            ${ref.originLabel ? `<span>${escapeHtml(ref.originLabel)}</span>` : ""}
            ${ref.rating ? `<span>★${escapeHtml(ref.rating)}</span>` : ""}
          </div>
        </div>
      </div>
      ${
        !isDetailPage()
          ? `<div class="ce-row">
              <input id="ce1688-ref-query" class="ce-input" type="text" value="${escapeHtml(state.ozonRefQueryDraft)}" placeholder="修改关键词重搜 1688..." />
              <button type="button" id="ce1688-ref-research" class="ce-btn" style="padding:4px 7px;font-size:10.5px;">重搜</button>
            </div>`
          : ""
      }
    `;

    const favBtn = box.querySelector("#ce1688-ref-fav");
    if (favBtn) favBtn.addEventListener("click", toggleFavoriteOzonRef);
    const closeBtn = box.querySelector("#ce1688-ref-close");
    if (closeBtn) {
      closeBtn.addEventListener("click", () => {
        state.ozonRefDismissed = true;
        renderOzonRefBox();
      });
    }
    const qInput = box.querySelector("#ce1688-ref-query");
    const researchBtn = box.querySelector("#ce1688-ref-research");
    const doResearch = () => {
      const kw = Parser.cleanSpaces(qInput ? qInput.value : state.ozonRefQueryDraft);
      if (!kw) return;
      state.ozonRefQueryDraft = kw;
      window.location.href = Parser.build1688TitleSearchUrl(kw);
    };
    if (qInput) {
      qInput.addEventListener("input", () => { state.ozonRefQueryDraft = qInput.value; });
      qInput.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); doResearch(); } });
    }
    if (researchBtn) researchBtn.addEventListener("click", doResearch);
  }

  function renderDetailView() {
    if (!shadowRoot || !isDetailPage()) return;
    const card = shadowRoot.getElementById("ce1688-detail-card");
    if (!card) return;
    const p = state.detailPreview;
    if (!p) {
      card.innerHTML = `<div class="ce-note">正在读取当前 1688 商品页信息...</div>`;
      return;
    }
    const offerId = p.offerId || Parser.extract1688OfferId(window.location.href);
    const imported = isOfferImported(offerId, p.canonicalUrl);
    const collecting = state.collectingOfferIds.has(offerId);
    const frameReason = Parser.detectVerificationFrameInDom(document);
    const loginBadge = frameReason
      ? `<span style="color:var(--ce-warn-text);">需完成验证</span>`
      : p.signedInBuyer
        ? `<span style="color:var(--ce-primary-700);">已登录 ✓</span>`
        : `<span style="color:var(--ce-warn-text);">未登录</span>`;

    const resultBanner = state.detailLastResult
      ? `<div class="ce-banner ${escapeHtml(state.detailLastResult.kind)}">
          <span>${escapeHtml(state.detailLastResult.message)}</span>
          ${
            state.detailLastResult.ok
              ? `<button type="button" id="ce1688-result-open-lib" class="ce-btn soft" style="align-self:flex-start;padding:3px 8px;font-size:10.5px;">打开 ERP 采集箱 →</button>`
              : ""
          }
        </div>`
      : "";

    card.innerHTML = `
      <div class="ce-clamp2" style="color:var(--ce-text-primary);font-size:12px;">${escapeHtml(p.title)}</div>
      <div style="font-size:10.5px;color:var(--ce-text-muted);">Offer ID：${escapeHtml(offerId || "-")}</div>
      <div class="ce-kv-grid">
        <div class="ce-kv"><span>起售价 (CNY)</span><b style="color:var(--ce-primary-700);">${p.price ? `¥${escapeHtml(p.price)}` : "按页面解析"}</b></div>
        <div class="ce-kv"><span>1688 登录态</span><b>${loginBadge}</b></div>
        <div class="ce-kv"><span>已识别 SKU</span><b>${p.skuCount} 个</b></div>
        <div class="ce-kv"><span>主图 / 详情图源</span><b>${p.mainImages.length} 张 · ${p.detailUrl ? "就绪" : "DOM"}</b></div>
        <div class="ce-kv"><span>重量 / 尺寸</span><b>${escapeHtml(p.weightKg ? `${p.weightKg}kg` : "-")} · ${escapeHtml(p.dimensionsText || "-")}</b></div>
        <div class="ce-kv"><span>采集箱状态</span><b style="color:${imported ? "var(--ce-primary-700)" : "var(--ce-text-secondary)"};">${imported ? "已在采集箱 ✓" : "未入箱"}</b></div>
      </div>
      <button type="button" id="ce1688-collect-now" class="ce-btn ${imported ? "soft" : "primary"}" style="padding:8px 10px;font-size:12px;" ${collecting ? "disabled" : ""}>
        ${collecting ? "正在采集当前页入箱..." : imported ? "已在采集箱 ✓（点击重新采集更新）" : "直接采集入 ERP 采集箱"}
      </button>
      ${resultBanner}
      <div class="ce-note">直接读取当前已打开页面 HTML 与详情图并复用后端 1688 解析器入库，无需 API 额度，也不推送待采集队列。</div>
    `;

    const btn = card.querySelector("#ce1688-collect-now");
    if (btn) btn.addEventListener("click", collectCurrentDetailPage);
    const openBtn = card.querySelector("#ce1688-result-open-lib");
    if (openBtn) openBtn.addEventListener("click", () => sendBackground({ action: "OPEN_ERP_LIBRARY" }));
  }

  function renderFavoritesView() {
    if (!shadowRoot) return;
    const box = shadowRoot.getElementById("ce1688-favs-view");
    if (!box) return;
    if (!state.favorites.length) {
      box.innerHTML = `<div class="ce-card"><div class="ce-note" style="text-align:center;padding:12px 4px;">暂无 Ozon 收藏。<br/>在 Ozon 选品页点击「☆收藏」后，这里会自动同步，方便连续在 1688 找款。</div></div>`;
      return;
    }
    box.innerHTML = state.favorites
      .map((fav) => {
        const sku = String(fav.sku || "");
        const priceText = formatOzonPrice(fav);
        const matchedCount = Array.isArray(fav.matchedOffers) ? fav.matchedOffers.length : 0;
        return `
          <div class="ce-card" style="padding:7px 8px;gap:5px;">
            <div class="ce-row" style="align-items:flex-start;">
              ${fav.mainImage ? `<img class="ce-thumb" src="${escapeHtml(fav.mainImage)}" alt="" />` : ""}
              <div style="flex:1;min-width:0;display:flex;flex-direction:column;gap:3px;">
                <a href="${escapeHtml(fav.url || "#")}" target="_blank" rel="noopener noreferrer" class="ce-clamp2" style="color:var(--ce-text-primary);text-decoration:none;">${escapeHtml(fav.title || sku)}</a>
                <div style="font-size:10px;color:var(--ce-text-muted);display:flex;gap:5px;flex-wrap:wrap;">
                  ${priceText ? `<b style="color:var(--ce-primary-700);">${escapeHtml(priceText)}</b>` : ""}
                  ${fav.originLabel ? `<span>${escapeHtml(fav.originLabel)}</span>` : ""}
                  ${matchedCount ? `<span style="color:var(--ce-primary-700);font-weight:600;">已采 ${matchedCount} 款</span>` : ""}
                </div>
              </div>
            </div>
            <div class="ce-row" style="gap:4px;">
              <button type="button" data-f-img="${escapeHtml(sku)}" class="ce-btn" style="flex:1;padding:3px 5px;font-size:10.5px;">图搜</button>
              <button type="button" data-f-title="${escapeHtml(sku)}" class="ce-btn" style="flex:1;padding:3px 5px;font-size:10.5px;">标题搜</button>
            </div>
          </div>
        `;
      })
      .join("");

    for (const btn of box.querySelectorAll("[data-f-img]")) {
      btn.addEventListener("click", () => {
        const fav = state.favorites.find((i) => String(i.sku) === btn.getAttribute("data-f-img"));
        if (!fav?.mainImage) {
          showToast("该收藏缺少主图", "warn");
          return;
        }
        sendBackground({
          action: "OPEN_1688_IMAGE_SEARCH",
          imageUrl: fav.mainImage,
          keyword: fav.title || "",
          ozonRef: { ...fav, priceLabel: formatOzonPrice(fav), searchType: "image", searchQuery: fav.title || "" },
        });
      });
    }
    for (const btn of box.querySelectorAll("[data-f-title]")) {
      btn.addEventListener("click", () => {
        const fav = state.favorites.find((i) => String(i.sku) === btn.getAttribute("data-f-title"));
        if (!fav?.title) return;
        sendBackground({
          action: "OPEN_1688_TITLE_SEARCH",
          keyword: fav.title,
          ozonRef: { ...fav, priceLabel: formatOzonPrice(fav), searchType: "title", searchQuery: fav.title },
        });
      });
    }
  }

  function renderHeaderAndStats() {
    if (!shadowRoot) return;
    const dot = shadowRoot.getElementById("ce1688-dot");
    const statusEl = shadowRoot.getElementById("ce1688-status");
    const pairBtn = shadowRoot.getElementById("ce1688-pair");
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

    const setText = (id, val) => {
      const el = shadowRoot.getElementById(id);
      if (el) el.textContent = String(val);
    };
    setText("ce1688-fav-count", state.favorites.length);

    let found = 0;
    let importedCount = 0;
    for (const [id, rec] of state.cardRecords.entries()) {
      if (!rec.el || !rec.el.isConnected) continue;
      found += 1;
      if (isOfferImported(id, rec.offer.url)) importedCount += 1;
    }
    const selectedCount = Array.from(state.selectedOfferIds).filter((id) => state.cardRecords.has(id)).length;
    setText("ce1688-stat-found", found);
    setText("ce1688-stat-imported", importedCount);
    setText("ce1688-stat-selected", selectedCount);
    setText("ce1688-selected-label", state.batchProgress || `已选 ${selectedCount} 件`);
    const batchBtn = shadowRoot.getElementById("ce1688-batch-collect");
    if (batchBtn) {
      batchBtn.disabled = state.batchRunning || selectedCount === 0;
      batchBtn.textContent = state.batchRunning
        ? state.batchProgress || "批量采集中..."
        : `批量采入 ERP 采集箱 (${selectedCount})`;
    }
  }

  function bindEvents() {
    shadowRoot.getElementById("ce1688-collapse").addEventListener("click", () => {
      state.collapsed = true;
      chrome.storage.local.set({ [COLLAPSED_STORAGE_KEY]: true }).catch(() => {});
      applyCollapsed();
    });
    shadowRoot.getElementById("ce1688-fab").addEventListener("click", () => {
      state.collapsed = false;
      chrome.storage.local.set({ [COLLAPSED_STORAGE_KEY]: false }).catch(() => {});
      applyCollapsed();
    });
    shadowRoot.getElementById("ce1688-open-lib").addEventListener("click", () => {
      sendBackground({ action: "OPEN_ERP_LIBRARY" });
    });
    shadowRoot.getElementById("ce1688-tab-current").addEventListener("click", () => {
      state.activeTab = "current";
      renderModeLayout();
      renderOzonRefBox();
    });
    shadowRoot.getElementById("ce1688-tab-favs").addEventListener("click", () => {
      state.activeTab = "favorites";
      renderModeLayout();
      renderOzonRefBox();
      renderFavoritesView();
    });
    const pairBtn = shadowRoot.getElementById("ce1688-pair");
    if (pairBtn) {
      pairBtn.addEventListener("click", async () => {
        pairBtn.disabled = true;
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
          pairBtn.disabled = false;
        }
      });
    }
    const dimCb = shadowRoot.getElementById("ce1688-dim-imported");
    if (dimCb) {
      dimCb.addEventListener("change", () => {
        state.dimImported = dimCb.checked;
        chrome.storage.local.set({ [DIM_IMPORTED_STORAGE_KEY]: state.dimImported }).catch(() => {});
        refreshAllCardBadges();
      });
    }
    shadowRoot.getElementById("ce1688-select-new").addEventListener("click", () => {
      let added = 0;
      for (const [id, rec] of state.cardRecords.entries()) {
        if (rec.el?.isConnected && !isOfferImported(id, rec.offer.url)) {
          state.selectedOfferIds.add(id);
          added += 1;
        }
      }
      refreshAllCardBadges();
      renderHeaderAndStats();
      showToast(`已勾选当前页 ${added} 件未入箱商品`, "info");
    });
    shadowRoot.getElementById("ce1688-clear-sel").addEventListener("click", () => {
      state.selectedOfferIds.clear();
      refreshAllCardBadges();
      renderHeaderAndStats();
    });
    shadowRoot.getElementById("ce1688-batch-collect").addEventListener("click", collectSelectedBatch);
  }

  function isOwnMutation(mutation) {
    const target = mutation.target;
    if (target && target.nodeType === 1 && target.closest("[data-champion-1688-badge], [data-champion-1688-host]")) {
      return true;
    }
    const nodes = [...(mutation.addedNodes || []), ...(mutation.removedNodes || [])];
    return (
      nodes.length > 0 &&
      nodes.every((n) => n.nodeType === 1 && n.matches?.("[data-champion-1688-badge], [data-champion-1688-host]"))
    );
  }

  function startWatchers() {
    if (document.body) {
      const observer = new MutationObserver((mutations) => {
        if (mutations.every(isOwnMutation)) return;
        scheduleScan();
      });
      observer.observe(document.body, { childList: true, subtree: true });
    }

    setInterval(() => {
      if (window.location.href !== state.currentUrl) {
        state.currentUrl = window.location.href;
        state.detailPreview = null;
        state.detailLastResult = null;
        state.cardRecords.clear();
        state.selectedOfferIds.clear();
        state.verifyOfferIds.clear();
        scheduleScan();
      }
    }, 800);

    chrome.storage.onChanged.addListener((changes, area) => {
      if (area !== "local") return;
      if (changes.championOzonSettings || changes.gongluOzonBridgeTokens) {
        syncErpContext(true);
      }
      if (changes[FAVORITES_STORAGE_KEY]) {
        state.favorites = Array.isArray(changes[FAVORITES_STORAGE_KEY].newValue)
          ? changes[FAVORITES_STORAGE_KEY].newValue
          : [];
        renderOzonRefBox();
        renderHeaderAndStats();
        if (state.activeTab === "favorites") renderFavoritesView();
      }
    });

    chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
      if (message?.action === "TOGGLE_PANEL") {
        state.collapsed = !state.collapsed;
        chrome.storage.local.set({ [COLLAPSED_STORAGE_KEY]: state.collapsed }).catch(() => {});
        applyCollapsed();
        sendResponse({ ok: true, collapsed: state.collapsed });
      }
    });
  }

  async function init() {
    await loadPersistedState();
    mountPanel();
    await Promise.all([syncErpContext(false), syncTabOzonRef()]);
    scanPage();
    startWatchers();
  }

  init();
})();
