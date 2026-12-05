const DEFAULT_SETTINGS = {
  connectionMode: "desktop", // desktop（优先本地桌面端免登录桥接）| direct（直连后端）
  desktopTarget: "auto", // auto | "18923" | "18924"
  erpBaseUrl: "http://127.0.0.1:5050",
  fallbackRubCnyRate: 12.5,
  fetchDetailOnImport: true,
};

const DESKTOP_BRIDGE_PORTS = [18923, 18924];
const LOCAL_PROBE_URLS = [
  "http://127.0.0.1:5050",
  "http://127.0.0.1:3000",
  "http://127.0.0.1:5000",
];

const STORAGE_KEYS = {
  SETTINGS: "championOzonSettings",
  BRIDGE_TOKENS: "gongluOzonBridgeTokens",
  RATE_CACHE: "championOzonRateCache",
  IMPORTED_CACHE: "championOzonImportedCache",
  TODAY_STATS: "championOzonTodayStats",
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
    fallbackRubCnyRate: Number(saved.fallbackRubCnyRate) > 0
      ? Number(saved.fallbackRubCnyRate)
      : DEFAULT_SETTINGS.fallbackRubCnyRate,
    fetchDetailOnImport: saved.fetchDetailOnImport !== false,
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
    fallbackRubCnyRate: Number(partial.fallbackRubCnyRate) > 0
      ? Number(partial.fallbackRubCnyRate)
      : current.fallbackRubCnyRate,
    fetchDetailOnImport: partial.fetchDetailOnImport !== undefined
      ? Boolean(partial.fetchDetailOnImport)
      : current.fetchDetailOnImport,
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
    return { ok: false, status: 0, data: null, error: err?.message || "连接超时" };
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

async function getDesktopBridgeContext(settings, forceRefresh = false) {
  const detected = await discoverDesktopBridges();
  const active = pickDesktopBridge(detected, settings.desktopTarget);
  const today = await getTodayStats();
  const fallbackRate = {
    rubCnyRate: settings.fallbackRubCnyRate,
    source: "fallback",
    fetchedAt: Date.now(),
    stale: true,
  };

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
      rate: fallbackRate,
      imported: { ok: false, urls: [], skus: [], total: 0, ozonCount: 0 },
      today,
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
      rate: fallbackRate,
      imported: { ok: false, urls: [], skus: [], total: 0, ozonCount: 0 },
      today,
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
      rate: fallbackRate,
      imported: { ok: false, urls: [], skus: [], total: 0, ozonCount: 0 },
      today,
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
      rate: fallbackRate,
      imported: { ok: false, urls: [], skus: [], total: 0, ozonCount: 0 },
      today,
    };
  }

  const data = ctxRes.data;
  const rate = data.rate && Number(data.rate.rubCnyRate) > 0
    ? { ...data.rate, fetchedAt: Date.now() }
    : fallbackRate;
  const imported = data.imported && data.imported.ok
    ? data.imported
    : { ok: false, urls: [], skus: [], total: 0, ozonCount: 0 };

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
    rate,
    imported,
    today,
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
    body: { name: "gongluErp · Ozon 选品助手" },
    timeoutMs: 65000, // 等待用户在桌面弹窗点确认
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
    timeoutMs: 45000,
  });
  if (res.status === 401 && res.data?.error_code === "BRIDGE_PAIRING_REQUIRED") {
    await saveBridgeToken(target.port, "");
  }
  if (!res.ok || !res.data?.ok) {
    return {
      ok: false,
      code: res.data?.error_code || `HTTP_${res.status}`,
      error: res.data?.error || `桌面端推送失败 (HTTP ${res.status})`,
    };
  }
  await incrementTodayImported(1);
  return { ok: true, ...res.data };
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
  const response = await fetch(url, {
    method: options.method || "GET",
    credentials: "include",
    headers,
    body: options.body !== undefined ? JSON.stringify(options.body) : undefined,
  });
  let data = null;
  try {
    data = await response.json();
  } catch {
    data = { ok: false, error: `HTTP ${response.status}` };
  }
  return { ok: response.ok, status: response.status, data };
}

async function fetchDirectSession(baseUrl) {
  try {
    const res = await erpFetch(baseUrl, "/api/account/session");
    const isErpJson = Boolean(res.ok && res.data && typeof res.data.initialized === "boolean");
    if (!isErpJson) {
      const hint =
        res.status === 403 && baseUrl.endsWith(":5000")
          ? "5000 端口通常被 macOS 隔空播放占用，请改用 http://127.0.0.1:5050"
          : res.data?.error || `无法连接 gongluErp (HTTP ${res.status})`;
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
    return { ok: false, error: res.data?.error || `登录失败 (HTTP ${res.status})` };
  }
  return { ok: true, user: res.data.user || null, csrfToken: String(res.data.csrf_token || "") };
}

async function fetchDirectExchangeRate(settings, forceRefresh = false) {
  const cachedWrap = await chrome.storage.local.get(STORAGE_KEYS.RATE_CACHE);
  const cached = cachedWrap[STORAGE_KEYS.RATE_CACHE];
  const now = Date.now();
  if (
    !forceRefresh &&
    cached &&
    cached.baseUrl === settings.erpBaseUrl &&
    now - Number(cached.fetchedAt || 0) < 15 * 60 * 1000 &&
    Number(cached.rubCnyRate) > 0
  ) {
    return cached;
  }
  try {
    const res = await erpFetch(settings.erpBaseUrl, `/api/pricing/exchange-rates${forceRefresh ? "?refresh=1" : ""}`);
    const rubCny = Number(res.data?.rates?.rub_cny_rate || 0);
    if (res.ok && res.data?.ok && rubCny > 0) {
      const next = {
        baseUrl: settings.erpBaseUrl,
        rubCnyRate: rubCny,
        source: "erp",
        fetchedAt: now,
        stale: Boolean(res.data.stale),
      };
      await chrome.storage.local.set({ [STORAGE_KEYS.RATE_CACHE]: next });
      return next;
    }
  } catch {}
  return {
    baseUrl: settings.erpBaseUrl,
    rubCnyRate: settings.fallbackRubCnyRate,
    source: "fallback",
    fetchedAt: now,
    stale: true,
  };
}

function extractOzonSkuFromUrl(url) {
  const match = String(url || "").match(/\/product\/(?:[^/?#]*-)?(\d{4,})(?:\/|$|\?)/);
  return match ? match[1] : "";
}

function normalizeUrlIdentity(url) {
  return String(url || "").split("?")[0].split("#")[0].replace(/\/+$/, "");
}

async function fetchDirectImportedIndex(settings) {
  try {
    const res = await erpFetch(settings.erpBaseUrl, "/api/products-index?view=list");
    if (!res.ok || !res.data?.ok || !Array.isArray(res.data.items)) {
      return { ok: false, urls: [], skus: [], total: 0, ozonCount: 0 };
    }
    const urls = [];
    const skus = [];
    const seenUrls = new Set();
    const seenSkus = new Set();
    for (const item of res.data.items) {
      const sourceUrl = normalizeUrlIdentity(item.source_url || item.sourceUrl || "");
      if (sourceUrl && !seenUrls.has(sourceUrl)) {
        seenUrls.add(sourceUrl);
        urls.push(sourceUrl);
      }
      const sku = extractOzonSkuFromUrl(sourceUrl);
      if (sku && !seenSkus.has(sku)) {
        seenSkus.add(sku);
        skus.push(sku);
      }
    }
    const snapshot = {
      ok: true,
      urls,
      skus,
      total: res.data.items.length,
      ozonCount: skus.length,
      fetchedAt: Date.now(),
    };
    await chrome.storage.local.set({ [STORAGE_KEYS.IMPORTED_CACHE]: snapshot });
    return snapshot;
  } catch {
    return { ok: false, urls: [], skus: [], total: 0, ozonCount: 0 };
  }
}

async function getDirectContext(settings, forceRefresh = false) {
  const [resolved, detectedDesktops, today] = await Promise.all([
    resolveDirectSessionAndSettings(settings),
    discoverDesktopBridges(),
    getTodayStats(),
  ]);
  const activeSettings = resolved.settings;
  const session = resolved.session;
  const [rate, imported] = await Promise.all([
    fetchDirectExchangeRate(activeSettings, forceRefresh),
    fetchDirectImportedIndex(activeSettings),
  ]);
  return {
    ok: true,
    mode: "direct",
    settings: activeSettings,
    detectedDesktops,
    desktop: null,
    session,
    rate,
    imported,
    today,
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
  });
  if (!res.ok || !res.data?.ok) {
    return {
      ok: false,
      code: res.data?.error_code || `HTTP_${res.status}`,
      error: res.data?.error || `导入失败 (HTTP ${res.status})`,
    };
  }
  await incrementTodayImported(1);
  return { ok: true, ...res.data };
}

// -----------------------------------------------------------------------------
// 图片与 1688 图搜
// -----------------------------------------------------------------------------

async function fetchImageAsBase64(imageUrl) {
  const url = String(imageUrl || "").trim();
  if (!url.startsWith("http://") && !url.startsWith("https://")) {
    return { ok: false, error: "图片地址无效" };
  }
  try {
    const response = await fetch(url);
    if (!response.ok) return { ok: false, error: `图片下载失败 (HTTP ${response.status})` };
    const contentType = response.headers.get("content-type") || "image/jpeg";
    const buffer = await response.arrayBuffer();
    const bytes = new Uint8Array(buffer);
    let binary = "";
    const chunkSize = 0x8000;
    for (let i = 0; i < bytes.length; i += chunkSize) {
      binary += String.fromCharCode(...bytes.subarray(i, i + chunkSize));
    }
    return { ok: true, contentType, base64: btoa(binary) };
  } catch (err) {
    return { ok: false, error: err?.message || "图片读取失败" };
  }
}

async function open1688ImageSearch(imageUrl, keyword = "") {
  const cleanUrl = String(imageUrl || "").trim();
  let targetUrl = "https://www.1688.com/";
  if (cleanUrl) {
    targetUrl = `https://s.1688.com/youyuan/index.htm?tab=imageSearch&imageAddress=${encodeURIComponent(cleanUrl)}`;
  } else if (keyword) {
    targetUrl = `https://s.1688.com/selloffer/offer_search.htm?keywords=${encodeURIComponent(keyword)}`;
  }
  await chrome.tabs.create({ url: targetUrl });
  return { ok: true, url: targetUrl };
}

// -----------------------------------------------------------------------------
// 消息分派
// -----------------------------------------------------------------------------

async function getActiveContext(settings, forceRefresh = false) {
  if (settings.connectionMode === "direct") {
    return await getDirectContext(settings, forceRefresh);
  }
  return await getDesktopBridgeContext(settings, forceRefresh);
}

chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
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
      return await getDirectContext(saved, true);
    }

    if (action === "PUSH_TO_ERP") {
      if (settings.connectionMode === "direct") {
        return await pushSnapshotViaDirect(settings, message.snapshot || {});
      }
      return await pushSnapshotViaDesktop(settings, message.snapshot || {});
    }

    if (action === "FETCH_IMAGE_BASE64") {
      return await fetchImageAsBase64(message.imageUrl);
    }

    if (action === "OPEN_1688_SEARCH") {
      return await open1688ImageSearch(message.imageUrl, message.keyword);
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
