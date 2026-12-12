/* gongluErp · 1688 页面采集助手（商详页直采已渲染完整 HTML 快照，列表/图搜页仅做已入箱查重与自动图搜上传） */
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
  const EXTENSION_VERSION = String(chrome.runtime.getManifest?.()?.version || "").trim();
  const VERSION_LABEL = EXTENSION_VERSION ? `v${EXTENSION_VERSION}` : "";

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
    imageSearch: {
      running: false,
      status: "", // "" | uploading | done | fallback | error
      message: "",
    },
    favorites: [],
    activeTab: "current", // current | favorites
    collapsed: false,
    dimImported: false,
    detailPreview: null,
    detailLastResult: null,
    cardRecords: new Map(), // offerId -> { el, url }
    collectingOfferIds: new Set(),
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

  const IS_MAC = /mac|iphone|ipad|ipod/i.test(String(navigator.platform || navigator.userAgent || ""));
  const AUTO_IMG_GUARD_KEY = "gonglu1688AutoImgSearchGuard";
  const HOOK_1688_PING_TYPE = "CHAMPION_1688_HOOK_PING";
  const HOOK_1688_PONG_TYPE = "CHAMPION_1688_HOOK_PONG";
  const HOOK_1688_UPLOAD_REQ_TYPE = "CHAMPION_1688_MTOP_UPLOAD_REQ";
  const HOOK_1688_UPLOAD_RES_TYPE = "CHAMPION_1688_MTOP_UPLOAD_RES";

  function dataUrlToBlob(dataUrl) {
    const raw = String(dataUrl || "");
    const comma = raw.indexOf(",");
    if (comma < 0) return null;
    const header = raw.slice(0, comma);
    const base64 = raw.slice(comma + 1);
    const mimeMatch = header.match(/^data:([^;]+);base64$/i);
    const mime = mimeMatch ? mimeMatch[1] : "image/jpeg";
    const binary = atob(base64);
    const bytes = new Uint8Array(binary.length);
    for (let i = 0; i < binary.length; i += 1) bytes[i] = binary.charCodeAt(i);
    return new Blob([bytes], { type: mime });
  }

  async function convertBlobViaCanvas(blob, mimeType = "image/jpeg", quality = 0.9, maxSide = 1000) {
    const bitmap = await createImageBitmap(blob);
    try {
      const scale = Math.min(1, maxSide / Math.max(bitmap.width || 1, bitmap.height || 1));
      const w = Math.max(1, Math.round(bitmap.width * scale));
      const h = Math.max(1, Math.round(bitmap.height * scale));
      const canvas = document.createElement("canvas");
      canvas.width = w;
      canvas.height = h;
      const ctx = canvas.getContext("2d");
      if (mimeType === "image/jpeg") {
        ctx.fillStyle = "#ffffff";
        ctx.fillRect(0, 0, w, h);
      }
      ctx.drawImage(bitmap, 0, 0, w, h);
      const out = await new Promise((resolve) => canvas.toBlob(resolve, mimeType, quality));
      return out || null;
    } finally {
      bitmap.close?.();
    }
  }

  async function build1688MtopBase64FromBlob(blob) {
    // 对齐 1688 pc-image-search 前端 el() 规格：双边均超过 360px 时按短边 360px 等比缩放，JPEG 0.8 输出纯 Base64
    const bitmap = await createImageBitmap(blob);
    try {
      let w = Math.max(1, bitmap.width || 1);
      let h = Math.max(1, bitmap.height || 1);
      if (w > 360 && h > 360) {
        if (w < h) {
          h = Math.max(1, Math.round((360 / w) * h));
          w = 360;
        } else {
          w = Math.max(1, Math.round((360 / h) * w));
          h = 360;
        }
      }
      const canvas = document.createElement("canvas");
      canvas.width = w;
      canvas.height = h;
      const ctx = canvas.getContext("2d");
      ctx.fillStyle = "#ffffff";
      ctx.fillRect(0, 0, w, h);
      ctx.drawImage(bitmap, 0, 0, w, h);
      const dataUrl = canvas.toDataURL("image/jpeg", 0.8);
      const base64 = dataUrl.replace(/^data:[^;]+;base64,/i, "").trim();
      return base64 || "";
    } finally {
      bitmap.close?.();
    }
  }

  function ping1688MainHook(timeoutMs = 1200) {
    return new Promise((resolve) => {
      let settled = false;
      const finish = (ok) => {
        if (settled) return;
        settled = true;
        window.removeEventListener("message", onMsg);
        clearTimeout(timer);
        resolve(ok);
      };
      const onMsg = (event) => {
        if (event.source !== window || event.origin !== window.location.origin) return;
        if (event.data && event.data.type === HOOK_1688_PONG_TYPE) {
          finish(true);
        }
      };
      window.addEventListener("message", onMsg);
      const timer = setTimeout(() => finish(false), timeoutMs);
      try {
        window.postMessage({ type: HOOK_1688_PING_TYPE }, window.location.origin);
      } catch {
        finish(false);
      }
    });
  }

  async function uploadImageVia1688Mtop(base64NoPrefix, timeoutMs = 15000) {
    const clean = String(base64NoPrefix || "").trim();
    if (!clean) return { ok: false, imageId: "", error: "图片 Base64 为空" };
    const alive = await ping1688MainHook(1200);
    if (!alive) {
      return { ok: false, imageId: "", error: "1688 主环境桥接未挂载" };
    }
    const requestId = `img_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`;
    return await new Promise((resolve) => {
      let settled = false;
      const finish = (result) => {
        if (settled) return;
        settled = true;
        window.removeEventListener("message", onMsg);
        clearTimeout(timer);
        resolve(result);
      };
      const onMsg = (event) => {
        if (event.source !== window || event.origin !== window.location.origin) return;
        const msg = event.data;
        if (!msg || msg.type !== HOOK_1688_UPLOAD_RES_TYPE || String(msg.requestId) !== requestId) return;
        finish({
          ok: Boolean(msg.ok && msg.imageId),
          imageId: String(msg.imageId || "").trim(),
          channel: String(msg.channel || ""),
          error: String(msg.error || ""),
        });
      };
      window.addEventListener("message", onMsg);
      const timer = setTimeout(
        () => finish({ ok: false, imageId: "", error: "1688 mtop 传图超时" }),
        timeoutMs
      );
      try {
        window.postMessage(
          { type: HOOK_1688_UPLOAD_REQ_TYPE, requestId, imageBase64: clean },
          window.location.origin
        );
      } catch (err) {
        finish({ ok: false, imageId: "", error: err?.message || "发送传图消息失败" });
      }
    });
  }

  async function resolveOzonImageBlob({ imageDataUrl = "", imageUrl = "" } = {}) {
    if (imageDataUrl && imageDataUrl.startsWith("data:image/")) {
      try {
        const blob = dataUrlToBlob(imageDataUrl);
        if (blob && blob.size > 0) return { ok: true, blob };
      } catch {}
    }
    const cleanUrl = String(imageUrl || "").trim();
    if (!cleanUrl) return { ok: false, error: "缺少 Ozon 主图地址" };
    const fetched = await sendBackground({ action: "FETCH_IMAGE_BASE64", imageUrl: cleanUrl });
    if (!fetched?.ok || !fetched.base64) {
      return { ok: false, error: fetched?.error || "读取 Ozon 主图失败" };
    }
    const binary = atob(fetched.base64);
    const bytes = new Uint8Array(binary.length);
    for (let i = 0; i < binary.length; i += 1) bytes[i] = binary.charCodeAt(i);
    return { ok: true, blob: new Blob([bytes], { type: fetched.contentType || "image/jpeg" }) };
  }

  async function buildCleanJpegFile({ blob = null, imageDataUrl = "", imageUrl = "", sku = "" } = {}) {
    let finalBlob = blob;
    if (!finalBlob) {
      const resolved = await resolveOzonImageBlob({ imageDataUrl, imageUrl });
      if (!resolved.ok) return resolved;
      finalBlob = resolved.blob;
    }
    let ext = "jpg";
    let mime = "image/jpeg";
    // 若非预转码的 JPEG（如 Ozon CDN 返回 WebP/AVIF），统一经 canvas 转为标准 JPEG，避免 1688 拒收
    const alreadyPreparedJpeg =
      Boolean(imageDataUrl && imageDataUrl.startsWith("data:image/jpeg;base64,")) &&
      finalBlob.size <= 4 * 1024 * 1024;
    if (!alreadyPreparedJpeg) {
      try {
        const converted = await convertBlobViaCanvas(finalBlob, "image/jpeg", 0.9, 1000);
        if (converted && converted.size > 0) {
          finalBlob = converted;
        }
      } catch {
        mime = finalBlob.type || "image/jpeg";
        ext = mime.includes("png") ? "png" : mime.includes("webp") ? "webp" : "jpg";
      }
    }
    const safeSku = String(sku || "item").replace(/[^A-Za-z0-9_-]/g, "").slice(0, 24) || "item";
    const stamp = Date.now().toString(36);
    const file = new File([finalBlob], `ozon-${safeSku}-${stamp}.${ext}`, {
      type: mime,
      lastModified: Date.now(),
    });
    return { ok: true, file };
  }

  function ancestorContextText(el, maxDepth = 5) {
    const parts = [];
    let node = el;
    for (let depth = 0; depth < maxDepth && node; depth += 1) {
      const text = Parser.cleanSpaces(node.textContent || "");
      if (text && text.length <= 160) parts.push(text);
      if (node.parentElement) {
        node = node.parentElement;
      } else {
        const root = node.getRootNode?.();
        node = root && root.host ? root.host : null;
      }
    }
    return parts.join(" ");
  }

  function hasVisibleContainer(el) {
    let node = el;
    for (let depth = 0; depth < 3 && node; depth += 1) {
      if (typeof node.getBoundingClientRect === "function") {
        const rect = node.getBoundingClientRect();
        if (rect.width >= 20 && rect.height >= 20) return true;
      }
      node = node.parentElement || node.getRootNode?.()?.host || null;
    }
    return false;
  }

  function findFileInputsDeep(root = document, visited = new Set(), out = []) {
    if (!root || visited.has(root)) return out;
    visited.add(root);
    let elements;
    try {
      elements = root.querySelectorAll("*");
    } catch {
      return out;
    }
    for (const el of elements) {
      if (el.matches?.("[data-champion-1688-host], [data-champion-1688-badge]")) continue;
      if (el.tagName === "INPUT" && String(el.type || "").toLowerCase() === "file") {
        out.push({
          element: el,
          disabled: Boolean(el.disabled),
          accept: String(el.getAttribute("accept") || ""),
          multiple: Boolean(el.multiple),
          contextText: ancestorContextText(el, 5),
          attrText: [
            el.id,
            el.name,
            typeof el.className === "string" ? el.className : "",
            el.getAttribute("aria-label") || "",
            el.getAttribute("title") || "",
          ].join(" "),
          visibleContainer: hasVisibleContainer(el),
        });
      }
      if (el.shadowRoot) {
        findFileInputsDeep(el.shadowRoot, visited, out);
      }
      if (el.tagName === "IFRAME") {
        try {
          if (el.contentDocument) findFileInputsDeep(el.contentDocument, visited, out);
        } catch {}
      }
    }
    return out;
  }

  function findDropZoneDeep(root = document, visited = new Set(), hits = []) {
    if (!root || visited.has(root)) return null;
    visited.add(root);
    let elements;
    try {
      elements = root.querySelectorAll("*");
    } catch {
      return null;
    }
    for (const el of elements) {
      if (el.matches?.("[data-champion-1688-host], [data-champion-1688-badge]")) continue;
      if (el.shadowRoot) findDropZoneDeep(el.shadowRoot, visited, hits);
      if (el.tagName === "SCRIPT" || el.tagName === "STYLE") continue;
      const text = Parser.cleanSpaces(el.textContent || "");
      if (!text || text.length > 48) continue;
      if (!/(?:上传图片|拖拽图片|拖到此处|点击上传)/.test(text)) continue;
      const rect = typeof el.getBoundingClientRect === "function" ? el.getBoundingClientRect() : null;
      if (!rect || rect.width < 48 || rect.height < 48 || rect.width > 700 || rect.height > 500) continue;
      hits.push({ el, area: rect.width * rect.height });
    }
    if (!hits.length) return null;
    hits.sort((a, b) => a.area - b.area);
    return hits[0].el;
  }

  function readUploadedCountFromPage() {
    const text = String(document.body?.innerText || "").slice(0, 4000);
    const m = text.match(/上传图片\s*[（(]\s*(\d+)\s*\/\s*\d+\s*[）)]/);
    return m ? Number(m[1]) : -1;
  }

  function countAlibabaPreviewImages() {
    let count = 0;
    for (const img of document.images || []) {
      if (img.closest?.("[data-champion-1688-host], [data-champion-1688-badge]")) continue;
      const src = String(img.currentSrc || img.src || "");
      if (src.startsWith("blob:") || /(?:alicdn\.com|1688\.com).*(?:search|youyuan|upload|imgextra|tfscom|O1CN)/i.test(src)) {
        count += 1;
      }
    }
    return count;
  }

  function captureImageSearchBaseline() {
    return {
      url: window.location.href,
      uploadCount: readUploadedCountFromPage(),
      offerCount: discoverOfferCards().size,
      previewImages: countAlibabaPreviewImages(),
    };
  }

  function find1688PreviewSearchButton(root = document, visited = new Set()) {
    if (!root || visited.has(root)) return null;
    visited.add(root);
    try {
      const direct =
        root.querySelector?.(".copy-image-container .search-btn") ||
        root.querySelector?.('[data-tracker="pasteImagePreview"].search-btn');
      if (direct && !direct.closest?.("[data-champion-1688-host]")) {
        return direct;
      }
      for (const el of root.querySelectorAll?.("*") || []) {
        if (el.matches?.("[data-champion-1688-host], [data-champion-1688-badge]")) continue;
        if (el.shadowRoot) {
          const nested = find1688PreviewSearchButton(el.shadowRoot, visited);
          if (nested) return nested;
        }
      }
    } catch {}
    return null;
  }

  function hasImageSearchProgressed(baseline) {
    const curUrl = window.location.href;
    if (curUrl !== baseline.url && Parser.has1688ImageSearchResultId(curUrl)) return true;
    const curUpload = readUploadedCountFromPage();
    if (curUpload > Math.max(0, baseline.uploadCount)) return true;
    if (discoverOfferCards().size > baseline.offerCount) return true;
    if (countAlibabaPreviewImages() > baseline.previewImages) return true;
    const sample = String(document.body?.innerText || "").slice(0, 3000);
    if (/(?:图片上传中|正在上传|正在识图|正在识别|图像识别中)/.test(sample)) return true;
    return false;
  }

  async function waitAndConfirm1688Upload(baseline, timeoutMs = 7000) {
    // 1688 新版 pc-image-search 通过 #img-search-upload / paste 传图拿到 imageId 后，
    // 默认会先弹出 .copy-image-container 预览浮窗，需点击其中的 .search-btn（「搜索图片」）才跳转结果页。
    const deadline = Date.now() + timeoutMs;
    let clickedConfirmAt = 0;
    while (Date.now() < deadline) {
      if (hasImageSearchProgressed(baseline)) return true;
      const confirmBtn = find1688PreviewSearchButton(document);
      if (confirmBtn) {
        const label = Parser.cleanSpaces(confirmBtn.textContent || "");
        const stillUploading = /(?:上传中|uploading|loading|请稍候)/i.test(label);
        if (!stillUploading && (!clickedConfirmAt || Date.now() - clickedConfirmAt > 1800)) {
          clickedConfirmAt = Date.now();
          setImageSearchStatus("uploading", "1688 已接收图片，正在自动确认搜索同款...", true);
          try {
            confirmBtn.click();
          } catch {}
        }
      }
      await new Promise((r) => setTimeout(r, 220));
    }
    return hasImageSearchProgressed(baseline);
  }

  function injectFileIntoInput(input, file) {
    const dt = new DataTransfer();
    dt.items.add(file);
    try {
      const valueDesc = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value");
      valueDesc?.set?.call(input, "");
    } catch {}
    const filesDesc = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "files");
    if (filesDesc && typeof filesDesc.set === "function") {
      filesDesc.set.call(input, dt.files);
    } else {
      input.files = dt.files;
    }
    try {
      input._valueTracker?.setValue?.("");
    } catch {}
    input.dispatchEvent(new Event("input", { bubbles: true, composed: true }));
    input.dispatchEvent(new Event("change", { bubbles: true, composed: true }));
  }

  function dispatchFileDrop(target, file) {
    if (!target) return false;
    try {
      const dt = new DataTransfer();
      dt.items.add(file);
      for (const type of ["dragenter", "dragover", "drop"]) {
        const evt = new DragEvent(type, {
          bubbles: true,
          cancelable: true,
          composed: true,
          dataTransfer: dt,
        });
        target.dispatchEvent(evt);
      }
      return true;
    } catch {
      return false;
    }
  }

  function dispatchFilePaste(target, file) {
    try {
      const dt = new DataTransfer();
      dt.items.add(file);
      const evt = new ClipboardEvent("paste", {
        bubbles: true,
        cancelable: true,
        composed: true,
        clipboardData: dt,
      });
      (target || document).dispatchEvent(evt);
      return true;
    } catch {
      return false;
    }
  }

  function setImageSearchStatus(status, message, running = false) {
    state.imageSearch = { running, status, message };
    renderOzonRefBox();
  }

  async function runAutoImageSearch(source, { manual = false } = {}) {
    if (state.imageSearch.running) return;
    const imageUrl = String(source?.imageUrl || state.ozonRef?.mainImage || "").trim();
    const imageDataUrl = String(source?.imageDataUrl || "").trim();
    const sku = String(source?.sku || state.ozonRef?.sku || "").trim();
    if (!imageUrl && !imageDataUrl) {
      if (manual) showToast("未找到 Ozon 主图地址", "warn");
      return;
    }

    if (!Parser.is1688ImageSearchPage(window.location.href)) {
      if (manual) {
        await sendBackground({
          action: "OPEN_1688_IMAGE_SEARCH",
          imageUrl,
          ozonRef: state.ozonRef || null,
        });
      }
      return;
    }

    if (!manual && Parser.has1688ImageSearchResultId(window.location.href)) {
      return;
    }

    if (!manual && imageUrl) {
      try {
        const prev = sessionStorage.getItem(AUTO_IMG_GUARD_KEY) || "";
        const [prevUrl, prevTs] = prev.split("@@");
        if (prevUrl === imageUrl && Date.now() - Number(prevTs || 0) < 45000) {
          return;
        }
        sessionStorage.setItem(AUTO_IMG_GUARD_KEY, `${imageUrl}@@${Date.now()}`);
      } catch {}
    }

    setImageSearchStatus("uploading", "正在准备 Ozon 主图并自动上传到 1688...", true);
    showToast("正在自动上传 Ozon 主图到 1688 搜图...", "info");

    try {
      const resolved = await resolveOzonImageBlob({ imageDataUrl, imageUrl });
      if (!resolved.ok || !resolved.blob) {
        const errMsg = resolved.error || "读取 Ozon 主图失败";
        try { sessionStorage.removeItem(AUTO_IMG_GUARD_KEY); } catch {}
        setImageSearchStatus("error", `主图读取失败：${errMsg}`, false);
        showToast(`主图读取失败：${errMsg}`, "error");
        return;
      }

      // 优先路线（方案 2）：复用 1688 图搜页原生 lib.mtop 直接换取 imageId 并直跳结果页，不依赖上传浮窗交互
      let mtopBase64 = "";
      try {
        mtopBase64 = await build1688MtopBase64FromBlob(resolved.blob);
      } catch {}

      if (mtopBase64) {
        setImageSearchStatus("uploading", "正在直传 Ozon 主图到 1688 获取同款...", true);
        const mtopRes = await uploadImageVia1688Mtop(mtopBase64, 15000);
        if (mtopRes?.ok && mtopRes.imageId) {
          const targetUrl = Parser.build1688ImageSearchResultUrl(mtopRes.imageId, window.location.href);
          if (targetUrl) {
            setImageSearchStatus("done", "已获取 1688 图搜凭证，正在打开同款结果 ✓", false);
            showToast("1688 图搜已提交，正在加载同款结果", "success");
            window.location.href = targetUrl;
            return;
          }
        }
      }

      // 兜底路线（方案 1）：注入 #img-search-upload 并自动点击 1688 预览浮窗的「搜索图片」按钮
      const built = await buildCleanJpegFile({ blob: resolved.blob, imageDataUrl, imageUrl, sku });
      if (!built.ok || !built.file) {
        const errMsg = built.error || "读取 Ozon 主图失败";
        try { sessionStorage.removeItem(AUTO_IMG_GUARD_KEY); } catch {}
        setImageSearchStatus("error", `主图读取失败：${errMsg}`, false);
        showToast(`主图读取失败：${errMsg}`, "error");
        return;
      }

      // 等待 SPA 挂载 <input type="file">（最多 8 秒）
      let ranked = [];
      const waitDeadline = Date.now() + (manual ? 3500 : 8000);
      while (Date.now() < waitDeadline) {
        if (!manual && Parser.has1688ImageSearchResultId(window.location.href)) {
          setImageSearchStatus("done", "已获取 1688 图搜结果 ✓", false);
          return;
        }
        ranked = Parser.rankImageSearchFileInputs(findFileInputsDeep(document));
        if (ranked.length > 0) break;
        await new Promise((r) => setTimeout(r, 300));
      }

      const baseline = captureImageSearchBaseline();
      const maxTries = Math.min(2, ranked.length);
      for (let i = 0; i < maxTries; i += 1) {
        setImageSearchStatus(
          "uploading",
          i === 0 ? "已定位 1688 上传控件，正在提交搜图..." : "正在尝试备用上传入口...",
          true
        );
        try {
          injectFileIntoInput(ranked[i].element, built.file);
        } catch {
          continue;
        }
        const ok = await waitAndConfirm1688Upload(baseline, 7000);
        if (ok) {
          setImageSearchStatus("done", "已自动上传 Ozon 主图，正在加载 1688 同款 ✓", false);
          showToast("已自动上传主图到 1688，正在加载同款结果", "success");
          return;
        }
      }

      // 兜底尝试拖拽到「上传图片」区域
      const dropZone = findDropZoneDeep(document);
      if (dropZone && dispatchFileDrop(dropZone, built.file)) {
        const ok = await waitAndConfirm1688Upload(baseline, 4000);
        if (ok) {
          setImageSearchStatus("done", "已自动上传 Ozon 主图，正在加载 1688 同款 ✓", false);
          showToast("已自动上传主图到 1688，正在加载同款结果", "success");
          return;
        }
      }

      // 最后尝试派发 paste 事件（1688 监听在 window 上，需同时派发并自动点确认按钮）
      if (dispatchFilePaste(window, built.file) || dispatchFilePaste(dropZone || document.body || document, built.file)) {
        const ok = await waitAndConfirm1688Upload(baseline, 4000);
        if (ok) {
          setImageSearchStatus("done", "已自动粘贴 Ozon 主图，正在加载 1688 同款 ✓", false);
          showToast("已自动提交主图到 1688 搜图", "success");
          return;
        }
      }

      try { sessionStorage.removeItem(AUTO_IMG_GUARD_KEY); } catch {}
      const shortcut = IS_MAC ? "Cmd+V" : "Ctrl+V";
      const reasonTip = ranked.length === 0 ? "未检测到上传输入框" : "1688 未响应自动上传";
      setImageSearchStatus(
        "fallback",
        `${reasonTip}：请先确认已登录 1688，可点「重试图搜」，或点「复制主图」按 ${shortcut} 粘贴 /「下载主图」拖入左侧上传框。`,
        false
      );
      showToast(`自动上传未触发，可点右侧「复制主图」后 ${shortcut} 或「下载主图」上传`, "warn");
    } catch (err) {
      try { sessionStorage.removeItem(AUTO_IMG_GUARD_KEY); } catch {}
      const msg = err?.message || "自动上传主图异常";
      setImageSearchStatus("error", msg, false);
      showToast(msg, "error");
    }
  }

  async function copyOzonImageToClipboard(imageUrl) {
    const cleanUrl = String(imageUrl || state.ozonRef?.mainImage || "").trim();
    if (!cleanUrl) {
      showToast("未找到 Ozon 主图地址", "warn");
      return false;
    }
    try {
      const resolved = await resolveOzonImageBlob({ imageUrl: cleanUrl });
      if (!resolved.ok) {
        showToast(resolved.error || "读取主图失败", "error");
        return false;
      }
      const pngBlob = await convertBlobViaCanvas(resolved.blob, "image/png", 1, 1000);
      if (!pngBlob || !navigator.clipboard || !window.ClipboardItem) {
        showToast("当前浏览器不支持直接复制图片，请点击「下载主图」", "warn");
        return false;
      }
      await navigator.clipboard.write([new ClipboardItem({ "image/png": pngBlob })]);
      const shortcut = IS_MAC ? "Cmd+V" : "Ctrl+V";
      showToast(`已复制主图到剪贴板，在页面按 ${shortcut} 即可搜图`, "success");
      return true;
    } catch (err) {
      showToast(`复制失败（${err?.message || "无权限"}），请改用「下载主图」`, "warn");
      return false;
    }
  }

  async function downloadOzonImage(imageUrl, sku = "") {
    const built = await buildCleanJpegFile({
      imageUrl: imageUrl || state.ozonRef?.mainImage || "",
      sku: sku || state.ozonRef?.sku || "",
    });
    if (!built.ok || !built.file) {
      showToast(built.error || "下载主图失败", "error");
      return;
    }
    const url = URL.createObjectURL(built.file);
    const a = document.createElement("a");
    a.href = url;
    a.download = built.file.name;
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 1500);
    showToast("主图已下载为 JPG，可直接拖入左侧「上传图片」框", "success");
  }

  async function checkPendingImageSearch() {
    if (!Parser.is1688ImageSearchPage(window.location.href)) return;
    if (Parser.has1688ImageSearchResultId(window.location.href)) return;
    const res = await sendBackground({ action: "CONSUME_PENDING_IMAGE_SEARCH" });
    if (res?.ok && res.pending) {
      await runAutoImageSearch(res.pending, { manual: false });
    }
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

  // ---------------------------------------------------------------------------
  // 搜索页 / 图搜页卡片发现与「已在采集箱 ✓」轻查重标（不提供列表页直接采集）
  // ---------------------------------------------------------------------------

  function countDistinctOfferIds(container) {
    const ids = new Set();
    const selfId = Parser.extractOfferIdFromElement(container);
    if (selfId) ids.add(selfId);
    const nodes = container.querySelectorAll('a[href*="/offer/"], a[href*="offerId="], a[href*="offer_id="], [data-offer-id], [data-offerid], [data-renderkey][data-tracker="offer"]');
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
      'a[href*="/offer/"], a[href*="offerId="], a[href*="offer_id="], [data-offer-id], [data-offerid], [data-renderkey][data-tracker="offer"]'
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
    const imported = isOfferImported(record.offerId, record.url);
    if (state.dimImported && imported) {
      el.style.opacity = "0.4";
    } else {
      el.style.opacity = "";
    }
  }

  function updateCardBadge(offerId) {
    const rec = state.cardRecords.get(offerId);
    if (!rec || !rec.el || !rec.el.isConnected) return;
    const { el, url } = rec;
    const imported = isOfferImported(offerId, url);
    let strip = el.querySelector(":scope > [data-champion-1688-badge]");

    if (!imported) {
      if (strip) strip.remove();
      applyCardDimming(rec);
      return;
    }

    if (!strip) {
      strip = document.createElement("div");
      strip.setAttribute("data-champion-1688-badge", offerId);
      strip.style.cssText = [
        "width: 100%;",
        "box-sizing: border-box;",
        "margin-top: 6px;",
        "padding: 3px 8px;",
        "border-radius: 5px;",
        "background: #f0fdf4;",
        "border: 1px solid #bbf7d0;",
        "font-family: Inter, system-ui, -apple-system, BlinkMacSystemFont, 'Segoe UI', 'PingFang SC', 'Microsoft YaHei', sans-serif;",
        "font-size: 11px;",
        "font-weight: 600;",
        "line-height: 1.35;",
        "color: #15803d;",
        "display: flex;",
        "align-items: center;",
        "justify-content: center;",
        "position: relative;",
        "z-index: 4;",
        "pointer-events: none;",
      ].join("");
      strip.textContent = "已在 ERP 采集箱 ✓";
      el.appendChild(strip);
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
      const url = Parser.canonical1688OfferUrl(offerId);
      state.cardRecords.set(offerId, { offerId, el, url });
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
          width: min(320px, 100vw - 28px);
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
          border-radius: 3px;
          background: var(--ce-surface-page);
          border: 1px solid var(--ce-border);
          color: var(--ce-text-muted);
          font-variant-numeric: tabular-nums;
          white-space: nowrap;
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
        .ce-kv span { display: block; font-size: 11px; color: var(--ce-text-muted); }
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
        .ce-note { font-size: 11px; color: var(--ce-text-muted); line-height: 1.45; }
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
        :is(input, select, textarea, button, a):focus-visible {
          outline: 2px solid var(--ce-primary-600);
          outline-offset: 2px;
        }
        @media (prefers-reduced-motion: reduce) {
          *, *::before, *::after { transition: none !important; animation: none !important; }
        }
      </style>

      <button type="button" id="ce1688-fab" class="ce-fab" title="${escapeHtml(VERSION_LABEL ? `gongluErp 采集 ${VERSION_LABEL}` : "gongluErp 采集")}">
        <img src="${LOGO_URL}" alt="" style="width:16px;height:16px;border-radius:4px;" />
        <span class="ce-fab-dot"></span>
        <span>gongluErp 采集</span>
      </button>

      <div id="ce1688-panel" class="ce-panel">
        <div class="ce-head">
          <div class="ce-title" title="${escapeHtml(VERSION_LABEL ? `gongluErp · 1688 采集 ${VERSION_LABEL}` : "gongluErp · 1688 采集")}">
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
            <span id="ce1688-status" style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;min-width:0;">连接 gongluErp 中...</span>
            <span class="ce-status-right">
              <button type="button" id="ce1688-pair" class="ce-btn primary" style="display:none;padding:2px 7px;font-size:10.5px;">一键配对</button>
              ${VERSION_LABEL ? `<span id="ce1688-ext-version" class="ce-ver-badge" title="当前插件版本">${escapeHtml(VERSION_LABEL)}</span>` : ""}
            </span>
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
              <div class="ce-kv-grid">
                <div class="ce-kv" style="text-align:center;"><b id="ce1688-stat-found">0</b><span>当前页商品</span></div>
                <div class="ce-kv" style="text-align:center;"><b id="ce1688-stat-imported" style="color:var(--ce-primary-700);">0</b><span>已在采集箱</span></div>
              </div>
              <label style="display:flex;align-items:center;gap:6px;font-size:11px;color:var(--ce-text-secondary);cursor:pointer;">
                <input id="ce1688-dim-imported" type="checkbox" style="accent-color:#16a34a;" />
                置灰弱化已在采集箱的商品
              </label>
              <div class="ce-note">为确保 SKU、属性表与详情图完整且降低风控，请点进 1688 商品详情页后再点击「直接采集入 ERP 采集箱」；列表页仅自动标记已入箱商品。</div>
            </div>
          </div>

          <div id="ce1688-favs-view" style="display:none;flex-direction:column;gap:6px;"></div>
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
    const dimCheckbox = shadowRoot.getElementById("ce1688-dim-imported");

    if (tabCurrent) {
      tabCurrent.classList.toggle("active", !isFavs);
      tabCurrent.textContent = detail ? "当前商品采集" : "列表查重";
    }
    if (tabFavs) tabFavs.classList.toggle("active", isFavs);
    if (currentView) currentView.style.display = isFavs ? "none" : "flex";
    if (favsView) favsView.style.display = isFavs ? "flex" : "none";
    if (detailCard) detailCard.style.display = detail ? "flex" : "none";
    if (listCard) listCard.style.display = detail ? "none" : "flex";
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
    const onImgSearch = Parser.is1688ImageSearchPage(window.location.href);
    const imgState = state.imageSearch;
    const imgStatusKind =
      imgState.status === "done"
        ? "ok"
        : imgState.status === "error"
          ? "err"
          : "warn";
    const imgStatusHtml =
      imgState.message && onImgSearch
        ? `<div class="ce-banner ${imgStatusKind}" style="padding:5px 7px;font-size:10.5px;">${escapeHtml(imgState.message)}</div>`
        : "";
    const imgActionsHtml =
      !isDetailPage() && ref.mainImage
        ? `<div class="ce-row" style="gap:4px;">
            <button type="button" id="ce1688-ref-retry-img" class="ce-btn ${onImgSearch && imgState.status === "fallback" ? "primary" : ""}" style="flex:1;padding:3px 5px;font-size:10.5px;" ${imgState.running ? "disabled" : ""}>${imgState.running ? "上传中..." : onImgSearch ? "重试图搜" : "1688图搜"}</button>
            <button type="button" id="ce1688-ref-copy-img" class="ce-btn" style="flex:1;padding:3px 5px;font-size:10.5px;">复制主图</button>
            <button type="button" id="ce1688-ref-dl-img" class="ce-btn" style="flex:1;padding:3px 5px;font-size:10.5px;">下载主图</button>
          </div>`
        : "";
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
      ${imgStatusHtml}
      ${imgActionsHtml}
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
    const retryImgBtn = box.querySelector("#ce1688-ref-retry-img");
    if (retryImgBtn) {
      retryImgBtn.addEventListener("click", () => {
        runAutoImageSearch({ imageUrl: ref.mainImage, sku: ref.sku }, { manual: true });
      });
    }
    const copyImgBtn = box.querySelector("#ce1688-ref-copy-img");
    if (copyImgBtn) {
      copyImgBtn.addEventListener("click", () => copyOzonImageToClipboard(ref.mainImage));
    }
    const dlImgBtn = box.querySelector("#ce1688-ref-dl-img");
    if (dlImgBtn) {
      dlImgBtn.addEventListener("click", () => downloadOzonImage(ref.mainImage, ref.sku));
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
      if (isOfferImported(id, rec.url)) importedCount += 1;
    }
    setText("ce1688-stat-found", found);
    setText("ce1688-stat-imported", importedCount);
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
        if (Parser.has1688ImageSearchResultId(state.currentUrl) && state.imageSearch.status === "fallback") {
          setImageSearchStatus("done", "已获取 1688 图搜结果 ✓", false);
        }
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
    void syncErpContext(false);
    await syncTabOzonRef();
    scanPage();
    startWatchers();
    void checkPendingImageSearch();
  }

  init();
})();
