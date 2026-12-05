import "./src/1688-parser.js";

const Parser1688 = globalThis.Champion1688Parser;

const DEFAULT_SETTINGS = {
  connectionMode: "desktop", // desktop（优先本地桌面端免登录桥接）| direct（直连后端）
  desktopTarget: "auto", // auto | "18923" | "18924"
  erpBaseUrl: "http://127.0.0.1:5050",
};

const DESKTOP_BRIDGE_PORTS = [18923, 18924];
const LOCAL_PROBE_URLS = [
  "http://127.0.0.1:5050",
  "http://127.0.0.1:3000",
  "http://127.0.0.1:5000",
];
const COLLECT_TIMEOUT_MS = 120000;
const DETAIL_FETCH_TIMEOUT_MS = 18000;
const IMAGE_FETCH_TIMEOUT_MS = 12000;
const MAX_IMAGE_BYTES = 15 * 1024 * 1024;
const MAX_DETAIL_HTML_CHARS = 9_000_000;
const MAX_TAB_REFS = 40;
const MAX_PENDING_IMAGE_SEARCHES = 6;
const PENDING_IMAGE_TTL_MS = 10 * 60 * 1000;

const STORAGE_KEYS = {
  SETTINGS: "championOzonSettings",
  BRIDGE_TOKENS: "gongluOzonBridgeTokens",
  IMPORTED_CACHE: "gonglu1688ImportedCache",
  TODAY_STATS: "championOzonTodayStats",
  FAVORITES: "gongluOzonFavorites",
  TAB_OZON_REFS: "gongluTabOzonRefs",
  PENDING_IMAGE_SEARCHES: "gongluPendingImageSearches",
};

const memoryPendingImages = new Map();

const EMPTY_IMPORTED = {
  ok: false,
  urls: [],
  offerIds: [],
  total: 0,
  alibabaCount: 0,
};

function normalizeBaseUrl(raw) {
  const text = String(raw || DEFAULT_SETTINGS.erpBaseUrl).trim().replace(/\/+$/, "");
  if (!text) return DEFAULT_SETTINGS.erpBaseUrl;
  try {
    const parsed = new URL(text);
    if (!["http:", "https:"].includes(parsed.protocol)) {
      return DEFAULT_SETTINGS.erpBaseUrl;
    }
    return `${parsed.protocol}//${parsed.host}`;
  } catch {
    return DEFAULT_SETTINGS.erpBaseUrl;
  }
}

function isLoopbackUrl(urlString) {
  try {
    const host = new URL(urlString).hostname.toLowerCase();
    return host === "127.0.0.1" || host === "localhost" || host === "::1";
  } catch {
    return false;
  }
}

function normalizeUrlIdentity(url) {
  return String(url || "").split("?")[0].split("#")[0].replace(/\/+$/, "");
}

async function getSettings() {
  const stored = await chrome.storage.local.get(STORAGE_KEYS.SETTINGS);
  const saved = stored[STORAGE_KEYS.SETTINGS] || {};
  const connectionMode = saved.connectionMode === "direct" ? "direct" : "desktop";
  const desktopTarget = ["auto", "18923", "18924"].includes(String(saved.desktopTarget || ""))
    ? String(saved.desktopTarget)
    : "auto";
  return {
    connectionMode,
    desktopTarget,
    erpBaseUrl: normalizeBaseUrl(saved.erpBaseUrl || DEFAULT_SETTINGS.erpBaseUrl),
  };
}

async function saveSettings(partial) {
  const current = await getSettings();
  const connectionMode = partial.connectionMode === "direct"
    ? "direct"
    : partial.connectionMode === "desktop"
      ? "desktop"
      : current.connectionMode;
  const desktopTarget = ["auto", "18923", "18924"].includes(String(partial.desktopTarget || ""))
    ? String(partial.desktopTarget)
    : current.desktopTarget;
  const next = {
    connectionMode,
    desktopTarget,
    erpBaseUrl: normalizeBaseUrl(partial.erpBaseUrl ?? current.erpBaseUrl),
  };
  await chrome.storage.local.set({ [STORAGE_KEYS.SETTINGS]: next });
  return next;
}

async function getBridgeTokens() {
  const stored = await chrome.storage.local.get(STORAGE_KEYS.BRIDGE_TOKENS);
  const tokens = stored[STORAGE_KEYS.BRIDGE_TOKENS];
  return tokens && typeof tokens === "object" && !Array.isArray(tokens) ? { ...tokens } : {};
}

async function saveBridgeToken(port, token) {
  const tokens = await getBridgeTokens();
  if (token) tokens[String(port)] = String(token);
  else delete tokens[String(port)];
  await chrome.storage.local.set({ [STORAGE_KEYS.BRIDGE_TOKENS]: tokens });
  return tokens;
}

function todayKey() {
  const now = new Date();
  return `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}-${String(now.getDate()).padStart(2, "0")}`;
}

async function incrementTodayImported(count = 1) {
  const key = todayKey();
  const stored = await chrome.storage.local.get(STORAGE_KEYS.TODAY_STATS);
  const current = stored[STORAGE_KEYS.TODAY_STATS] || {};
  const nextCount = (current.date === key ? Number(current.imported || 0) : 0) + count;
  const next = { date: key, imported: nextCount };
  await chrome.storage.local.set({ [STORAGE_KEYS.TODAY_STATS]: next });
  return next;
}

async function getTodayStats() {
  const key = todayKey();
  const stored = await chrome.storage.local.get(STORAGE_KEYS.TODAY_STATS);
  const current = stored[STORAGE_KEYS.TODAY_STATS] || {};
  return {
    date: key,
    imported: current.date === key ? Number(current.imported || 0) : 0,
  };
}

async function getFavoritesCount() {
  const stored = await chrome.storage.local.get(STORAGE_KEYS.FAVORITES);
  return Array.isArray(stored[STORAGE_KEYS.FAVORITES]) ? stored[STORAGE_KEYS.FAVORITES].length : 0;
}

async function attachMatchedOfferToOzonFavorite(ozonSku, offerInfo) {
  const cleanSku = String(ozonSku || "").trim();
  const offerId = String(offerInfo?.offerId || "").trim();
  if (!cleanSku || !offerId) return;
  try {
    const stored = await chrome.storage.local.get(STORAGE_KEYS.FAVORITES);
    const list = Array.isArray(stored[STORAGE_KEYS.FAVORITES]) ? stored[STORAGE_KEYS.FAVORITES] : [];
    const idx = list.findIndex((item) => item && String(item.sku) === cleanSku);
    if (idx < 0) return;
    const target = list[idx];
    const prevOffers = Array.isArray(target.matchedOffers) ? target.matchedOffers : [];
    const entry = {
      offerId,
      url: String(offerInfo.url || Parser1688.canonical1688OfferUrl(offerId)),
      title: String(offerInfo.title || "").slice(0, 120),
      price: String(offerInfo.price || ""),
      productId: String(offerInfo.productId || ""),
      collectedAt: Date.now(),
    };
    const nextOffers = [entry, ...prevOffers.filter((item) => String(item?.offerId || "") !== offerId)].slice(0, 10);
    const nextList = [...list];
    nextList[idx] = { ...target, matchedOffers: nextOffers, updatedAt: Date.now() };
    await chrome.storage.local.set({ [STORAGE_KEYS.FAVORITES]: nextList });
  } catch {}
}

// -----------------------------------------------------------------------------
// Ozon -> 1688 标签页找货参考上下文（跨 tab 继承，方便比价与回写收藏）
// -----------------------------------------------------------------------------

function refStorageArea() {
  return chrome.storage.session || chrome.storage.local;
}

async function readTabOzonRefs() {
  try {
    const stored = await refStorageArea().get(STORAGE_KEYS.TAB_OZON_REFS);
    const map = stored[STORAGE_KEYS.TAB_OZON_REFS];
    return map && typeof map === "object" && !Array.isArray(map) ? { ...map } : {};
  } catch {
    return {};
  }
}

async function writeTabOzonRefs(map) {
  const entries = Object.entries(map || {}).sort(
    (a, b) => Number(b[1]?.openedAt || 0) - Number(a[1]?.openedAt || 0)
  );
  const trimmed = Object.fromEntries(entries.slice(0, MAX_TAB_REFS));
  try {
    await refStorageArea().set({ [STORAGE_KEYS.TAB_OZON_REFS]: trimmed });
  } catch {}
}

async function bindTabOzonRef(tabId, ozonRef) {
  if (!tabId || !ozonRef || typeof ozonRef !== "object") return;
  const map = await readTabOzonRefs();
  map[String(tabId)] = { ...ozonRef, openedAt: Number(ozonRef.openedAt || Date.now()) };
  await writeTabOzonRefs(map);
}

async function resolveTabOzonRef(tab) {
  const tabId = tab?.id;
  if (!tabId) return null;
  const map = await readTabOzonRefs();
  if (map[String(tabId)]) return map[String(tabId)];
  const openerId = tab?.openerTabId;
  if (openerId && map[String(openerId)]) {
    const inherited = { ...map[String(openerId)] };
    map[String(tabId)] = inherited;
    await writeTabOzonRefs(map);
    return inherited;
  }
  return null;
}

async function savePendingImageSearch(tabId, entry) {
  if (!tabId || !entry) return;
  const record = {
    imageUrl: String(entry.imageUrl || "").trim(),
    imageDataUrl: typeof entry.imageDataUrl === "string" && entry.imageDataUrl.startsWith("data:image/")
      ? entry.imageDataUrl
      : "",
    sku: String(entry.sku || "").trim(),
    title: String(entry.title || "").slice(0, 120),
    createdAt: Date.now(),
  };
  if (!record.imageUrl && !record.imageDataUrl) return;
  if (chrome.storage.session) {
    try {
      const stored = await chrome.storage.session.get(STORAGE_KEYS.PENDING_IMAGE_SEARCHES);
      const map = stored[STORAGE_KEYS.PENDING_IMAGE_SEARCHES] && typeof stored[STORAGE_KEYS.PENDING_IMAGE_SEARCHES] === "object"
        ? { ...stored[STORAGE_KEYS.PENDING_IMAGE_SEARCHES] }
        : {};
      const now = Date.now();
      for (const [key, val] of Object.entries(map)) {
        if (!val || now - Number(val.createdAt || 0) > PENDING_IMAGE_TTL_MS) {
          delete map[key];
        }
      }
      map[String(tabId)] = record;
      const trimmed = Object.fromEntries(
        Object.entries(map)
          .sort((a, b) => Number(b[1]?.createdAt || 0) - Number(a[1]?.createdAt || 0))
          .slice(0, MAX_PENDING_IMAGE_SEARCHES)
      );
      await chrome.storage.session.set({ [STORAGE_KEYS.PENDING_IMAGE_SEARCHES]: trimmed });
      return;
    } catch {
      // 若 session 存储受限（例如单图过大），剥离 dataUrl 改由目标页按 URL 现拉，同时保留内存副本
      try {
        const stored = await chrome.storage.session.get(STORAGE_KEYS.PENDING_IMAGE_SEARCHES);
        const map = stored[STORAGE_KEYS.PENDING_IMAGE_SEARCHES] && typeof stored[STORAGE_KEYS.PENDING_IMAGE_SEARCHES] === "object"
          ? { ...stored[STORAGE_KEYS.PENDING_IMAGE_SEARCHES] }
          : {};
        map[String(tabId)] = { ...record, imageDataUrl: "" };
        await chrome.storage.session.set({ [STORAGE_KEYS.PENDING_IMAGE_SEARCHES]: map });
      } catch {}
    }
  }
  memoryPendingImages.set(String(tabId), record);
}

async function consumePendingImageSearch(tabId) {
  if (!tabId) return null;
  const key = String(tabId);
  let found = memoryPendingImages.get(key) || null;
  memoryPendingImages.delete(key);
  if (chrome.storage.session) {
    try {
      const stored = await chrome.storage.session.get(STORAGE_KEYS.PENDING_IMAGE_SEARCHES);
      const map = stored[STORAGE_KEYS.PENDING_IMAGE_SEARCHES];
      if (map && typeof map === "object" && map[key]) {
        if (!found) found = map[key];
        const next = { ...map };
        delete next[key];
        await chrome.storage.session.set({ [STORAGE_KEYS.PENDING_IMAGE_SEARCHES]: next });
      }
    } catch {}
  }
  if (!found) return null;
  if (Date.now() - Number(found.createdAt || 0) > PENDING_IMAGE_TTL_MS) return null;
  return found;
}

if (chrome.tabs?.onRemoved) {
  chrome.tabs.onRemoved.addListener((tabId) => {
    memoryPendingImages.delete(String(tabId));
    void (async () => {
      const map = await readTabOzonRefs();
      if (map[String(tabId)]) {
        delete map[String(tabId)];
        await writeTabOzonRefs(map);
      }
      if (chrome.storage.session) {
        try {
          const stored = await chrome.storage.session.get(STORAGE_KEYS.PENDING_IMAGE_SEARCHES);
          const pending = stored[STORAGE_KEYS.PENDING_IMAGE_SEARCHES];
          if (pending && typeof pending === "object" && pending[String(tabId)]) {
            const next = { ...pending };
            delete next[String(tabId)];
            await chrome.storage.session.set({ [STORAGE_KEYS.PENDING_IMAGE_SEARCHES]: next });
          }
        } catch {}
      }
    })();
  });
}

// -----------------------------------------------------------------------------
// 桌面端免登录桥接通道（POST 确保浏览器始终携带不可伪造的 Origin: chrome-extension://<id>）
// -----------------------------------------------------------------------------

async function bridgePost(port, path, { token = "", body = {}, timeoutMs = 15000 } = {}) {
  const headers = { "Content-Type": "application/json" };
  if (token) headers["X-Extension-Bridge-Token"] = token;
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const response = await fetch(`http://127.0.0.1:${port}${path}`, {
      method: "POST",
      headers,
      body: JSON.stringify(body),
      signal: controller.signal,
    });
    let data = null;
    try {
      data = await response.json();
    } catch {
      data = { ok: false, error: `HTTP ${response.status}` };
    }
    return { ok: response.ok, status: response.status, data };
  } catch (err) {
    return {
      ok: false,
      status: 0,
      data: null,
      error: err?.name === "AbortError" ? "请求超时，请稍后重试或检查采集箱。" : err?.message || "连接超时",
    };
  } finally {
    clearTimeout(timer);
  }
}

async function probeDesktopPort(port, tokens) {
  const token = tokens[String(port)] || "";
  const res = await bridgePost(port, "/bridge/health", { token, body: {}, timeoutMs: 1200 });
  if (!res.ok || !res.data || res.data.bridge !== "gonglu-desktop") return null;
  return {
    port,
    appName: String(res.data.appName || "gongluErp"),
    isPackaged: Boolean(res.data.isPackaged),
    paired: Boolean(res.data.paired),
    authenticated: Boolean(res.data.authenticated),
    backendOrigin: String(res.data.backendOrigin || ""),
    userEmail: String(res.data.userEmail || ""),
  };
}

async function discoverDesktopBridges() {
  const tokens = await getBridgeTokens();
  const results = await Promise.all(DESKTOP_BRIDGE_PORTS.map((port) => probeDesktopPort(port, tokens)));
  return results.filter(Boolean);
}

function pickDesktopBridge(detected, target = "auto") {
  if (!detected.length) return null;
  if (target === "18923" || target === "18924") {
    const exact = detected.find((item) => String(item.port) === target);
    if (exact) return exact;
  }
  const scored = [...detected].sort((a, b) => {
    const score = (item) =>
      (item.paired && item.authenticated ? 8 : 0) +
      (item.paired ? 4 : 0) +
      (item.authenticated ? 2 : 0) +
      (item.isPackaged ? 1 : 0);
    return score(b) - score(a);
  });
  return scored[0] || null;
}

function normalizeImportedPayload(raw) {
  if (!raw || !raw.ok) return { ...EMPTY_IMPORTED };
  const urls = Array.isArray(raw.urls) ? raw.urls.map(String) : [];
  const seenOfferIds = new Set();
  const offerIds = [];
  if (Array.isArray(raw.offerIds)) {
    for (const id of raw.offerIds) {
      const clean = String(id || "").replace(/\D/g, "");
      if (clean && !seenOfferIds.has(clean)) {
        seenOfferIds.add(clean);
        offerIds.push(clean);
      }
    }
  } else {
    // 兼容尚未重启的旧桌面端仅返回 urls 的情况，直接从 urls 中提取 1688 offerId
    for (const u of urls) {
      if (!Parser1688.is1688Url(u)) continue;
      const id = Parser1688.extract1688OfferId(u);
      if (id && !seenOfferIds.has(id)) {
        seenOfferIds.add(id);
        offerIds.push(id);
      }
    }
  }
  return {
    ok: true,
    urls,
    offerIds,
    total: Number(raw.total || 0),
    alibabaCount: typeof raw.alibabaCount === "number" ? raw.alibabaCount : offerIds.length,
  };
}

async function getDesktopBridgeContext(settings, forceRefresh = false) {
  const [detected, today, favoritesCount] = await Promise.all([
    discoverDesktopBridges(),
    getTodayStats(),
    getFavoritesCount(),
  ]);
  const active = pickDesktopBridge(detected, settings.desktopTarget);

  if (!active) {
    return {
      ok: true,
      mode: "desktop",
      settings,
      detectedDesktops: [],
      desktop: null,
      session: {
        reachable: false,
        paired: false,
        authenticated: false,
        user: null,
        error: "未检测到运行中的 gongluErp 桌面端（请打开桌面端，或切换到「直连后端」模式）。",
      },
      imported: { ...EMPTY_IMPORTED },
      today,
      favoritesCount,
    };
  }

  if (!active.paired) {
    return {
      ok: true,
      mode: "desktop",
      settings,
      detectedDesktops: detected,
      desktop: active,
      session: {
        reachable: true,
        paired: false,
        authenticated: active.authenticated,
        user: null,
        error: `检测到本地 ${active.appName}，请点击「一键配对」授权后即可免登录使用。`,
      },
      imported: { ...EMPTY_IMPORTED },
      today,
      favoritesCount,
    };
  }

  const tokens = await getBridgeTokens();
  const token = tokens[String(active.port)] || "";
  const ctxRes = await bridgePost(active.port, "/bridge/context", {
    token,
    body: { refresh: Boolean(forceRefresh) },
    timeoutMs: 15000,
  });

  if (ctxRes.status === 401 && ctxRes.data?.error_code === "BRIDGE_PAIRING_REQUIRED") {
    await saveBridgeToken(active.port, "");
    return {
      ok: true,
      mode: "desktop",
      settings,
      detectedDesktops: detected.map((d) => (d.port === active.port ? { ...d, paired: false } : d)),
      desktop: { ...active, paired: false },
      session: {
        reachable: true,
        paired: false,
        authenticated: active.authenticated,
        user: null,
        error: "本机配对凭证已失效，请重新点击「一键配对」。",
      },
      imported: { ...EMPTY_IMPORTED },
      today,
      favoritesCount,
    };
  }

  if (!ctxRes.ok || !ctxRes.data?.ok) {
    return {
      ok: true,
      mode: "desktop",
      settings,
      detectedDesktops: detected,
      desktop: active,
      session: {
        reachable: true,
        paired: true,
        authenticated: false,
        user: null,
        error: ctxRes.data?.error || "桌面端暂时无法连接业务服务器。",
      },
      imported: { ...EMPTY_IMPORTED },
      today,
      favoritesCount,
    };
  }

  const data = ctxRes.data;
  const imported = normalizeImportedPayload(data.imported);

  return {
    ok: true,
    mode: "desktop",
    settings,
    detectedDesktops: detected,
    desktop: {
      ...active,
      backendOrigin: data.backendOrigin || active.backendOrigin,
      authenticated: Boolean(data.authenticated),
    },
    session: {
      reachable: true,
      paired: true,
      authenticated: Boolean(data.authenticated),
      user: data.user || null,
      error: data.authenticated ? "" : `请在本地 ${active.appName} 桌面端登录账号。`,
    },
    imported,
    today,
    favoritesCount,
  };
}

async function pairDesktopBridge(settings, preferredPort = 0) {
  const detected = await discoverDesktopBridges();
  const target = preferredPort
    ? detected.find((item) => item.port === Number(preferredPort))
    : pickDesktopBridge(detected, settings.desktopTarget);
  if (!target) {
    return { ok: false, error: "未检测到运行中的 gongluErp 桌面端，请先打开桌面端。" };
  }
  const tokens = await getBridgeTokens();
  const res = await bridgePost(target.port, "/bridge/pair", {
    token: tokens[String(target.port)] || "",
    body: { name: "gongluErp · 选品采集助手" },
    timeoutMs: 65000,
  });
  if (!res.ok || !res.data?.ok || !res.data?.token) {
    return {
      ok: false,
      code: res.data?.error_code || "PAIR_FAILED",
      error: res.data?.error || "桌面端配对失败或已取消。",
    };
  }
  await saveBridgeToken(target.port, res.data.token);
  const nextSettings = await saveSettings({
    connectionMode: "desktop",
    desktopTarget: String(target.port),
  });
  return await getDesktopBridgeContext(nextSettings, true);
}

async function pushSnapshotViaDesktop(settings, snapshot) {
  const detected = await discoverDesktopBridges();
  const target = pickDesktopBridge(detected, settings.desktopTarget);
  if (!target) {
    return {
      ok: false,
      code: "DESKTOP_NOT_RUNNING",
      error: "未检测到本地 gongluErp 桌面端，请打开桌面端（或在扩展图标里切换为「直连后端」）。",
    };
  }
  const tokens = await getBridgeTokens();
  const token = tokens[String(target.port)] || "";
  if (!target.paired || !token) {
    return {
      ok: false,
      code: "BRIDGE_PAIRING_REQUIRED",
      error: `检测到本地 ${target.appName}，请先点击「一键配对」授权免登录连接。`,
    };
  }
  const res = await bridgePost(target.port, "/bridge/collect-snapshot", {
    token,
    body: snapshot,
    timeoutMs: COLLECT_TIMEOUT_MS,
  });
  if (res.status === 401 && res.data?.error_code === "BRIDGE_PAIRING_REQUIRED") {
    await saveBridgeToken(target.port, "");
  }
  if (!res.data) {
    return {
      ok: false,
      code: `HTTP_${res.status}`,
      error: res.error || `桌面端推送失败 (HTTP ${res.status})`,
    };
  }
  if (!res.ok && !res.data.partial) {
    return {
      ok: false,
      partial: false,
      status: res.data.status || "",
      verification_reason: res.data.verification_reason || "",
      code: res.data.error_code || `HTTP_${res.status}`,
      error: res.data.error || `桌面端推送失败 (HTTP ${res.status})`,
    };
  }
  return { ...res.data };
}

async function openLibraryViaDesktop(settings) {
  const detected = await discoverDesktopBridges();
  const target = pickDesktopBridge(detected, settings.desktopTarget);
  const tokens = await getBridgeTokens();
  if (target && target.paired && tokens[String(target.port)]) {
    const res = await bridgePost(target.port, "/bridge/open-library", {
      token: tokens[String(target.port)],
      body: {},
      timeoutMs: 5000,
    });
    if (res.ok && res.data?.ok) {
      return { ok: true, openedInDesktop: true };
    }
  }
  return { ok: false, openedInDesktop: false };
}

// -----------------------------------------------------------------------------
// 直连后端通道（备选：未开桌面端或仅用网页版时使用）
// -----------------------------------------------------------------------------

async function erpFetch(baseUrl, path, options = {}) {
  const url = `${normalizeBaseUrl(baseUrl)}${path}`;
  const headers = { ...(options.headers || {}) };
  if (options.body !== undefined && !headers["Content-Type"]) {
    headers["Content-Type"] = "application/json";
  }
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), Number(options.timeoutMs || 20000));
  try {
    const response = await fetch(url, {
      method: options.method || "GET",
      credentials: "include",
      headers,
      body: options.body !== undefined ? JSON.stringify(options.body) : undefined,
      signal: controller.signal,
    });
    let data = null;
    try {
      data = await response.json();
    } catch {
      data = { ok: false, error: `HTTP ${response.status}` };
    }
    return { ok: response.ok, status: response.status, data };
  } catch (err) {
    return {
      ok: false,
      status: 0,
      data: null,
      error: err?.name === "AbortError" ? "请求 gongluErp 超时。" : err?.message || "连接失败",
    };
  } finally {
    clearTimeout(timer);
  }
}

async function fetchDirectSession(baseUrl) {
  try {
    const res = await erpFetch(baseUrl, "/api/account/session");
    const isErpJson = Boolean(res.ok && res.data && typeof res.data.initialized === "boolean");
    if (!isErpJson) {
      const hint =
        res.status === 403 && baseUrl.endsWith(":5000")
          ? "5000 端口通常被 macOS 隔空播放占用，请改用 http://127.0.0.1:5050"
          : res.data?.error || res.error || `无法连接 gongluErp (HTTP ${res.status})`;
      return {
        reachable: false,
        paired: true,
        authenticated: false,
        user: null,
        csrfToken: "",
        error: hint,
      };
    }
    return {
      reachable: true,
      paired: true,
      authenticated: Boolean(res.data.user),
      user: res.data.user || null,
      csrfToken: String(res.data.csrf_token || ""),
      initialized: Boolean(res.data.initialized),
      error: "",
    };
  } catch (err) {
    return {
      reachable: false,
      paired: true,
      authenticated: false,
      user: null,
      csrfToken: "",
      error: `无法连接 gongluErp (${baseUrl})：${err?.message || "请确认服务已启动"}`,
    };
  }
}

async function resolveDirectSessionAndSettings(settings) {
  let activeSettings = settings;
  let session = await fetchDirectSession(activeSettings.erpBaseUrl);
  if (!session.reachable && isLoopbackUrl(activeSettings.erpBaseUrl)) {
    for (const candidate of LOCAL_PROBE_URLS) {
      if (candidate === activeSettings.erpBaseUrl) continue;
      const probed = await fetchDirectSession(candidate);
      if (probed.reachable) {
        activeSettings = await saveSettings({ erpBaseUrl: candidate });
        session = probed;
        break;
      }
    }
  }
  return { settings: activeSettings, session };
}

async function loginDirectErp(baseUrl, email, password) {
  const session = await fetchDirectSession(baseUrl);
  const headers = {};
  if (session.csrfToken) headers["X-CSRF-Token"] = session.csrfToken;
  const res = await erpFetch(baseUrl, "/api/account/login", {
    method: "POST",
    headers,
    body: { email: String(email || "").trim(), password: String(password || "") },
  });
  if (!res.ok || !res.data?.ok) {
    return { ok: false, error: res.data?.error || res.error || `登录失败 (HTTP ${res.status})` };
  }
  return { ok: true, user: res.data.user || null, csrfToken: String(res.data.csrf_token || "") };
}

async function fetchDirectImportedIndex(settings) {
  try {
    const res = await erpFetch(settings.erpBaseUrl, "/api/products-index?view=list");
    if (!res.ok || !res.data?.ok || !Array.isArray(res.data.items)) {
      return { ...EMPTY_IMPORTED };
    }
    const urls = [];
    const offerIds = [];
    const seenUrls = new Set();
    const seenOfferIds = new Set();
    for (const item of res.data.items) {
      const rawUrl = String(item.source_url || item.sourceUrl || "");
      const sourceUrl = normalizeUrlIdentity(rawUrl);
      if (sourceUrl && !seenUrls.has(sourceUrl)) {
        seenUrls.add(sourceUrl);
        urls.push(sourceUrl);
      }
      if (Parser1688.is1688Url(rawUrl)) {
        const offerId = Parser1688.extract1688OfferId(rawUrl);
        if (offerId && !seenOfferIds.has(offerId)) {
          seenOfferIds.add(offerId);
          offerIds.push(offerId);
        }
      }
    }
    const snapshot = {
      ok: true,
      urls,
      offerIds,
      total: res.data.items.length,
      alibabaCount: offerIds.length,
      fetchedAt: Date.now(),
    };
    await chrome.storage.local.set({ [STORAGE_KEYS.IMPORTED_CACHE]: snapshot });
    return snapshot;
  } catch {
    return { ...EMPTY_IMPORTED };
  }
}

async function getDirectContext(settings) {
  const [resolved, detectedDesktops, today, favoritesCount] = await Promise.all([
    resolveDirectSessionAndSettings(settings),
    discoverDesktopBridges(),
    getTodayStats(),
    getFavoritesCount(),
  ]);
  const activeSettings = resolved.settings;
  const session = resolved.session;
  const imported = session.authenticated
    ? await fetchDirectImportedIndex(activeSettings)
    : { ...EMPTY_IMPORTED };
  return {
    ok: true,
    mode: "direct",
    settings: activeSettings,
    detectedDesktops,
    desktop: null,
    session,
    imported,
    today,
    favoritesCount,
  };
}

async function pushSnapshotViaDirect(settings, snapshot) {
  const resolved = await resolveDirectSessionAndSettings(settings);
  const activeSettings = resolved.settings;
  const session = resolved.session;
  if (!session.reachable) {
    return { ok: false, code: "ERP_UNREACHABLE", error: session.error };
  }
  if (!session.authenticated || !session.csrfToken) {
    return {
      ok: false,
      code: "UNAUTHENTICATED",
      error: "请先点击扩展图标登录 gongluErp（或切回「本地桌面端桥接」免登录模式）。",
    };
  }
  const res = await erpFetch(activeSettings.erpBaseUrl, "/api/collect-snapshot", {
    method: "POST",
    headers: { "X-CSRF-Token": session.csrfToken },
    body: snapshot,
    timeoutMs: COLLECT_TIMEOUT_MS,
  });
  if (!res.data) {
    return {
      ok: false,
      code: `HTTP_${res.status}`,
      error: res.error || `采集失败 (HTTP ${res.status})`,
    };
  }
  if (!res.ok && !res.data.partial) {
    return {
      ok: false,
      partial: false,
      status: res.data.status || "",
      verification_reason: res.data.verification_reason || "",
      code: res.data.error_code || `HTTP_${res.status}`,
      error: res.data.error || `采集失败 (HTTP ${res.status})`,
    };
  }
  return { ...res.data };
}

// -----------------------------------------------------------------------------
// 1688 网页直采（当前已打开页 / 浏览器登录态拉取商详 HTML + 详情图）
// -----------------------------------------------------------------------------

async function fetch1688DetailHtml(rawDetailUrl) {
  const detailUrl = Parser1688.validated1688DetailUrl(rawDetailUrl);
  if (!detailUrl) return "";
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), DETAIL_FETCH_TIMEOUT_MS);
  try {
    const response = await fetch(detailUrl, {
      method: "GET",
      credentials: "include",
      signal: controller.signal,
    });
    if (!response.ok) return "";
    const text = await response.text();
    if (!text || text.length > MAX_DETAIL_HTML_CHARS) return "";
    return Parser1688.hasValid1688DetailPayload(text) ? text : "";
  } catch {
    return "";
  } finally {
    clearTimeout(timer);
  }
}

function verificationFriendlyMessage(issue) {
  if (issue === "LOGIN") {
    return "当前 1688 未登录买家账号，请在 1688 商详页登录后采集。";
  }
  if (issue === "SLIDER") {
    return "1688 触发了滑块验证，请打开商详页完成验证后采集。";
  }
  if (issue === "REDIRECTED") {
    return "1688 页面发生跳转或需要验证，请打开商详页确认后采集。";
  }
  return "1688 触发了安全验证，请打开商详页完成验证后采集。";
}

async function submit1688Snapshot(settings, snapshot, { detailUrl = "", ozonSku = "" } = {}) {
  const offerId = Parser1688.extract1688OfferId(snapshot?.source_url || "");
  if (!offerId || !Parser1688.is1688Url(snapshot?.source_url || "")) {
    return {
      ok: false,
      code: "INVALID_EXTENSION_SNAPSHOT",
      error: "浏览器插件采集箱仅支持 1688 商品页链接。",
    };
  }
  const canonicalUrl = Parser1688.canonical1688OfferUrl(offerId);
  const payload = {
    source_url: canonicalUrl,
    final_url: String(snapshot.final_url || canonicalUrl),
    platform: "1688",
    title: String(snapshot.title || ""),
    html: String(snapshot.html || ""),
    text: String(snapshot.text || ""),
    image_urls: Array.isArray(snapshot.image_urls) ? snapshot.image_urls : [],
    frame_reason: String(snapshot.frame_reason || ""),
  };

  const targetDetailUrl =
    detailUrl || Parser1688.extract1688ContextPreview(payload.html, canonicalUrl, payload.title).detailUrl;
  if (!snapshot.detail_html && targetDetailUrl) {
    const fetchedDetail = await fetch1688DetailHtml(targetDetailUrl);
    if (fetchedDetail) {
      payload.detail_html = fetchedDetail;
    }
  } else if (typeof snapshot.detail_html === "string" && snapshot.detail_html.trim()) {
    payload.detail_html = snapshot.detail_html;
  }

  const result =
    settings.connectionMode === "direct"
      ? await pushSnapshotViaDirect(settings, payload)
      : await pushSnapshotViaDesktop(settings, payload);

  if (result?.ok || result?.partial) {
    const stats = await incrementTodayImported(1);
    if (ozonSku) {
      await attachMatchedOfferToOzonFavorite(ozonSku, {
        offerId: result.offer_id || offerId,
        url: result.source_url || canonicalUrl,
        title: result.title || payload.title,
        price: result.price || "",
        productId: result.product_id || "",
      });
    }
    return { ...result, todayImported: stats.imported };
  }
  return result;
}

async function collect1688OfferByUrl(settings, { offerId = "", url = "", titleHint = "", ozonSku = "" } = {}) {
  const resolvedOfferId = Parser1688.extract1688OfferId(offerId || url);
  if (!resolvedOfferId) {
    return { ok: false, code: "INVALID_EXTENSION_SNAPSHOT", error: "未识别到有效的 1688 商品编号。" };
  }
  const canonicalUrl = Parser1688.canonical1688OfferUrl(resolvedOfferId);
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), DETAIL_FETCH_TIMEOUT_MS);
  let html = "";
  let finalUrl = canonicalUrl;
  try {
    const response = await fetch(canonicalUrl, {
      method: "GET",
      credentials: "include",
      redirect: "follow",
      signal: controller.signal,
    });
    finalUrl = response.url || canonicalUrl;
    if (!response.ok) {
      return {
        ok: false,
        status: response.status === 403 || response.status === 429 ? "verification_required" : "",
        code: `HTTP_${response.status}`,
        error: `读取 1688 商详页失败 (HTTP ${response.status})`,
      };
    }
    html = await response.text();
  } catch (err) {
    return {
      ok: false,
      code: "FETCH_1688_FAILED",
      error: err?.name === "AbortError" ? "读取 1688 商详页超时，请打开商详页直接采集。" : err?.message || "读取 1688 商详页失败",
    };
  } finally {
    clearTimeout(timer);
  }

  const titleMatch = html.match(/<title[^>]*>([\s\S]*?)<\/title>/i);
  const pageTitle = titleMatch ? Parser1688.cleanSpaces(titleMatch[1]) : String(titleHint || "");
  const issue = Parser1688.detect1688PageIssue({
    url: finalUrl,
    expectedUrl: canonicalUrl,
    html,
    title: pageTitle,
  });
  if (issue) {
    return {
      ok: false,
      partial: false,
      status: "verification_required",
      verification_reason: issue,
      code: issue === "LOGIN" ? "1688_LOGIN_REQUIRED" : issue === "SLIDER" ? "1688_SLIDER_REQUIRED" : "1688_CAPTCHA_REQUIRED",
      error: verificationFriendlyMessage(issue),
      offer_id: resolvedOfferId,
      source_url: canonicalUrl,
    };
  }

  const preview = Parser1688.extract1688ContextPreview(html, canonicalUrl, pageTitle);
  return await submit1688Snapshot(
    settings,
    {
      source_url: canonicalUrl,
      final_url: finalUrl,
      platform: "1688",
      title: pageTitle || preview.title || titleHint,
      html,
      text: "",
      image_urls: preview.mainImages,
      frame_reason: "",
    },
    { detailUrl: preview.detailUrl, ozonSku }
  );
}

// -----------------------------------------------------------------------------
// 图片读取与 1688 搜索跳转
// -----------------------------------------------------------------------------

async function fetchImageAsBase64(imageUrl) {
  const url = String(imageUrl || "").trim();
  if (!url.startsWith("http://") && !url.startsWith("https://")) {
    return { ok: false, error: "图片地址无效" };
  }
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), IMAGE_FETCH_TIMEOUT_MS);
  try {
    const response = await fetch(url, {
      method: "GET",
      credentials: "omit",
      signal: controller.signal,
    });
    if (!response.ok) return { ok: false, error: `图片下载失败 (HTTP ${response.status})` };
    const contentType = String(response.headers.get("content-type") || "image/jpeg").split(";", 1)[0].trim().toLowerCase();
    if (contentType && (contentType.startsWith("text/") || contentType.includes("json") || contentType.includes("xml"))) {
      return { ok: false, error: `主图返回非图片内容 (${contentType})` };
    }
    const buffer = await response.arrayBuffer();
    if (!buffer.byteLength) return { ok: false, error: "图片内容为空" };
    if (buffer.byteLength > MAX_IMAGE_BYTES) return { ok: false, error: "图片超过 15MB 限制" };
    const bytes = new Uint8Array(buffer);
    let binary = "";
    const chunkSize = 0x8000;
    for (let i = 0; i < bytes.length; i += chunkSize) {
      binary += String.fromCharCode(...bytes.subarray(i, i + chunkSize));
    }
    return { ok: true, contentType: contentType || "image/jpeg", base64: btoa(binary) };
  } catch (err) {
    return {
      ok: false,
      error: err?.name === "AbortError" ? "图片下载超时，请重试" : err?.message || "图片读取失败",
    };
  } finally {
    clearTimeout(timer);
  }
}

async function open1688Tab(url, ozonRef = null) {
  const created = await chrome.tabs.create({ url });
  if (created?.id && ozonRef) {
    await bindTabOzonRef(created.id, ozonRef);
  }
  return { ok: true, url, tabId: created?.id || null };
}

function sanitizeTitleKeyword(rawKeyword) {
  const clean = Parser1688.cleanSpaces(rawKeyword);
  if (!clean) return "";
  return clean
    .replace(/[【\[][^【\[\]】]{1,18}[】\]]/g, " ")
    .replace(/[,，、;；|/\\!！?？·•~〜—–]+/g, " ")
    .replace(/\s+/g, " ")
    .trim()
    .slice(0, 64);
}

// -----------------------------------------------------------------------------
// 消息分派
// -----------------------------------------------------------------------------

async function getActiveContext(settings, forceRefresh = false) {
  if (settings.connectionMode === "direct") {
    return await getDirectContext(settings);
  }
  return await getDesktopBridgeContext(settings, forceRefresh);
}

chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
  const action = message?.action;
  (async () => {
    const settings = await getSettings();

    if (action === "GET_CONTEXT") {
      return await getActiveContext(settings, Boolean(message.forceRefresh));
    }

    if (action === "SAVE_SETTINGS") {
      const next = await saveSettings(message.settings || {});
      return await getActiveContext(next, true);
    }

    if (action === "PAIR_DESKTOP") {
      return await pairDesktopBridge(settings, message.port || 0);
    }

    if (action === "LOGIN_ERP") {
      const targetUrl = normalizeBaseUrl(message.erpBaseUrl || settings.erpBaseUrl);
      const loginResult = await loginDirectErp(targetUrl, message.email, message.password);
      if (!loginResult.ok) return loginResult;
      const saved = await saveSettings({ connectionMode: "direct", erpBaseUrl: targetUrl });
      return await getDirectContext(saved);
    }

    if (action === "COLLECT_1688_PAGE_SNAPSHOT") {
      return await submit1688Snapshot(settings, message.snapshot || {}, {
        detailUrl: String(message.detailUrl || ""),
        ozonSku: String(message.ozonSku || ""),
      });
    }

    if (action === "COLLECT_1688_OFFER_BY_URL") {
      return await collect1688OfferByUrl(settings, {
        offerId: message.offerId,
        url: message.url,
        titleHint: message.titleHint,
        ozonSku: message.ozonSku,
      });
    }

    if (action === "FETCH_IMAGE_BASE64") {
      return await fetchImageAsBase64(message.imageUrl);
    }

    if (action === "OPEN_1688_IMAGE_SEARCH") {
      const targetUrl = Parser1688.build1688ImageSearchUrl();
      const opened = await open1688Tab(targetUrl, message.ozonRef || null);
      if (opened.tabId && (message.imageUrl || message.preparedImageDataUrl)) {
        await savePendingImageSearch(opened.tabId, {
          imageUrl: message.imageUrl || message.ozonRef?.mainImage || "",
          imageDataUrl: message.preparedImageDataUrl || "",
          sku: message.ozonRef?.sku || "",
          title: message.ozonRef?.title || message.keyword || "",
        });
      }
      return opened;
    }

    if (action === "CONSUME_PENDING_IMAGE_SEARCH") {
      const pending = await consumePendingImageSearch(sender?.tab?.id);
      return { ok: true, pending };
    }

    if (action === "OPEN_1688_TITLE_SEARCH") {
      const kw = sanitizeTitleKeyword(message.keyword || "");
      const targetUrl = Parser1688.build1688TitleSearchUrl(kw);
      return await open1688Tab(targetUrl, message.ozonRef ? { ...message.ozonRef, searchQuery: kw } : null);
    }

    if (action === "OPEN_1688_OFFER_TAB") {
      const targetUrl = Parser1688.canonical1688OfferUrl(message.url || message.offerId || "");
      if (!targetUrl) return { ok: false, error: "无效的 1688 商品链接" };
      return await open1688Tab(targetUrl, message.ozonRef || null);
    }

    if (action === "GET_TAB_OZON_REF") {
      const ozonRef = await resolveTabOzonRef(sender?.tab);
      return { ok: true, ozonRef };
    }

    if (action === "OPEN_ERP_LIBRARY") {
      if (settings.connectionMode === "desktop") {
        const opened = await openLibraryViaDesktop(settings);
        if (opened.ok) return opened;
      }
      const url = `${settings.erpBaseUrl}/library`;
      await chrome.tabs.create({ url });
      return { ok: true, url };
    }

    return { ok: false, error: `未知操作: ${String(action || "")}` };
  })()
    .then(sendResponse)
    .catch((err) => sendResponse({ ok: false, error: err?.message || "插件后台执行失败" }));
  return true;
});
