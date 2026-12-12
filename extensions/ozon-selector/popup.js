const DISPLAY_PREFS_KEY = "championOzonDisplayPrefs";
const CHINA_PAVILION_URL = "https://www.ozon.ru/highlight/tovary-iz-kitaya-935133/";

const els = {
  badge: document.getElementById("status-badge"),
  extVersion: document.getElementById("ext-version"),
  toggleZh: document.getElementById("toggle-zh"),
  toggleCny: document.getElementById("toggle-cny"),
  zhSub: document.getElementById("zh-sub"),
  cnySub: document.getElementById("cny-sub"),
  modeDesktop: document.getElementById("mode-desktop"),
  modeDirect: document.getElementById("mode-direct"),
  desktopSection: document.getElementById("desktop-section"),
  desktopSummary: document.getElementById("desktop-summary"),
  desktopTargetWrap: document.getElementById("desktop-target-wrap"),
  desktopTarget: document.getElementById("desktop-target"),
  pairBtn: document.getElementById("pair-btn"),
  switchDirectBtn: document.getElementById("switch-direct-btn"),
  openDesktopLibrary: document.getElementById("open-desktop-library"),
  directSection: document.getElementById("direct-section"),
  erpUrl: document.getElementById("erp-url"),
  saveDirectBtn: document.getElementById("save-direct-btn"),
  openWebLibrary: document.getElementById("open-web-library"),
  loginCard: document.getElementById("login-card"),
  loginEmail: document.getElementById("login-email"),
  loginPassword: document.getElementById("login-password"),
  loginBtn: document.getElementById("login-btn"),
  curDisplay: document.getElementById("cur-display"),
  favCount: document.getElementById("fav-count"),
  todayCount: document.getElementById("today-count"),
  inboxSummary: document.getElementById("inbox-summary"),
  refreshBtn: document.getElementById("refresh-btn"),
  togglePanelBtn: document.getElementById("toggle-panel-btn"),
  openOzonChina: document.getElementById("open-ozon-china"),
  msg: document.getElementById("msg"),
};

let lastContext = null;
let activeOzonTabId = null;
let activePanelTabId = null;
let activeTabSite = ""; // ozon | 1688 | ""

function setMsg(text, kind = "") {
  els.msg.textContent = text;
  els.msg.className = `msg ${kind}`;
}

function send(message) {
  return new Promise((resolve) => {
    chrome.runtime.sendMessage(message, (res) => {
      if (chrome.runtime.lastError) {
        resolve({ ok: false, error: chrome.runtime.lastError.message });
        return;
      }
      resolve(res || { ok: false, error: "无响应" });
    });
  });
}

function sendToOzonTab(tabId, message) {
  return new Promise((resolve) => {
    if (!tabId) {
      resolve({ ok: false });
      return;
    }
    chrome.tabs.sendMessage(tabId, message, (res) => {
      if (chrome.runtime.lastError) {
        resolve({ ok: false, error: chrome.runtime.lastError.message });
        return;
      }
      resolve(res || { ok: false });
    });
  });
}

function renderModeToggle(mode) {
  const isDesktop = mode !== "direct";
  els.modeDesktop.setAttribute("aria-pressed", String(isDesktop));
  els.modeDirect.setAttribute("aria-pressed", String(!isDesktop));
  els.desktopSection.style.display = isDesktop ? "flex" : "none";
  els.directSection.style.display = isDesktop ? "none" : "flex";
}

function renderDisplaySummary(langCode, currencyCode, tabUrl = "") {
  if (activeTabSite === "1688") {
    const isDetail = /\/offer\/\d{6,}\.html/i.test(tabUrl);
    els.curDisplay.textContent = isDetail ? "1688 商详页" : "1688 列表/搜索";
    return;
  }
  const isZh = String(langCode || "").toLowerCase().startsWith("zh");
  const curr = String(currencyCode || "").toUpperCase();
  if (langCode || curr) {
    const langLabel = isZh ? "中文" : (langCode || "默认");
    els.curDisplay.textContent = `Ozon · ${langLabel} · ${curr || "-"}`;
  } else {
    els.curDisplay.textContent = "未在选品页";
  }
}

async function loadDisplayPrefsAndLiveTab() {
  const stored = await chrome.storage.local.get(DISPLAY_PREFS_KEY);
  const prefs = stored[DISPLAY_PREFS_KEY] && typeof stored[DISPLAY_PREFS_KEY] === "object"
    ? stored[DISPLAY_PREFS_KEY]
    : {};

  let tabUrl = "";
  try {
    const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
    tabUrl = String(tab?.url || "");
    const onOzon = /^https:\/\/(?:www\.)?ozon\.(?:ru|by|kz)\//i.test(tabUrl);
    const on1688 = /^https:\/\/(?:[a-z0-9-]+\.)*1688\.com\//i.test(tabUrl) && !/^https:\/\/(?:login|slide|captcha)\./i.test(tabUrl);
    activeOzonTabId = onOzon && tab?.id ? tab.id : null;
    activePanelTabId = (onOzon || on1688) && tab?.id ? tab.id : null;
    activeTabSite = onOzon ? "ozon" : on1688 ? "1688" : "";
    if (els.togglePanelBtn) els.togglePanelBtn.style.display = activePanelTabId ? "inline-block" : "none";
    if (els.openOzonChina) els.openOzonChina.style.display = activePanelTabId ? "none" : "inline-block";
  } catch {
    activeOzonTabId = null;
    activePanelTabId = null;
    activeTabSite = "";
  }

  let liveLang = "";
  let liveCurrency = "";
  if (activeOzonTabId) {
    const res = await sendToOzonTab(activeOzonTabId, { action: "GET_OZON_DISPLAY_STATE" });
    if (res?.ok) {
      liveLang = String(res.language || "");
      liveCurrency = String(res.currency || "");
    }
  }

  const zhChecked = liveLang
    ? liveLang.toLowerCase().startsWith("zh")
    : Boolean(prefs.autoZh);
  const cnyChecked = liveCurrency
    ? liveCurrency.toUpperCase() === "CNY"
    : Boolean(prefs.autoCny);

  els.toggleZh.checked = zhChecked;
  els.toggleCny.checked = cnyChecked;
  els.zhSub.textContent = liveLang
    ? (liveLang.toLowerCase().startsWith("zh") ? "当前：简体中文" : `当前：${liveLang}`)
    : "打开后自动设为中文";
  els.cnySub.textContent = liveCurrency
    ? `当前：${liveCurrency}`
    : "打开后自动设为 CNY";
  renderDisplaySummary(liveLang, liveCurrency, tabUrl);
}

async function applyDisplayToggle(kind, enabled) {
  const stored = await chrome.storage.local.get(DISPLAY_PREFS_KEY);
  const prev = stored[DISPLAY_PREFS_KEY] && typeof stored[DISPLAY_PREFS_KEY] === "object"
    ? stored[DISPLAY_PREFS_KEY]
    : {};
  const next = {
    ...prev,
    ...(kind === "zh" ? { autoZh: Boolean(enabled) } : { autoCny: Boolean(enabled) }),
  };
  await chrome.storage.local.set({ [DISPLAY_PREFS_KEY]: next });

  if (!activeOzonTabId) {
    setMsg(
      enabled
        ? `已开启「${kind === "zh" ? "中文" : "CNY"}」，打开 Ozon 页面时将自动设置。`
        : `已关闭「${kind === "zh" ? "中文" : "CNY"}」自动设置。`,
      "ok"
    );
    return;
  }

  els.toggleZh.disabled = true;
  els.toggleCny.disabled = true;
  setMsg(`正在设置 Ozon 页面${kind === "zh" ? (enabled ? "为中文" : "为俄文") : (enabled ? "为 CNY" : "为 RUB")}...`);
  try {
    const payload = kind === "zh" ? { action: "SET_OZON_DISPLAY", zh: Boolean(enabled) } : { action: "SET_OZON_DISPLAY", cny: Boolean(enabled) };
    const res = await sendToOzonTab(activeOzonTabId, payload);
    if (res?.ok) {
      setMsg("已下发 Ozon 原生设置，页面正在刷新生效...", "ok");
    } else {
      setMsg(res?.error || "请先刷新当前 Ozon 页面后再切换。", "err");
    }
  } finally {
    els.toggleZh.disabled = false;
    els.toggleCny.disabled = false;
  }
}

function renderContext(res) {
  lastContext = res;
  if (!res || !res.ok) {
    els.badge.textContent = "异常";
    els.badge.className = "badge warn";
    setMsg(res?.error || "获取插件状态失败", "err");
    return;
  }

  const { mode, settings, desktop, detectedDesktops = [], session, imported, today, favoritesCount = 0 } = res;
  renderModeToggle(mode || settings.connectionMode);
  els.erpUrl.value = settings.erpBaseUrl || "http://127.0.0.1:5050";

  if ((mode || settings.connectionMode) === "desktop") {
    els.loginCard.style.display = "none";
    if (detectedDesktops.length > 1) {
      els.desktopTargetWrap.style.display = "block";
      els.desktopTarget.innerHTML = detectedDesktops
        .map((d) => {
          const label = `${d.appName} (端口 ${d.port}${d.paired ? " · 已配对" : " · 待配对"})`;
          const selected = desktop && d.port === desktop.port ? "selected" : "";
          return `<option value="${d.port}" ${selected}>${label}</option>`;
        })
        .join("");
    } else {
      els.desktopTargetWrap.style.display = "none";
    }

    if (!desktop) {
      els.badge.textContent = "未发现桌面";
      els.badge.className = "badge warn";
      els.desktopSummary.textContent = "未检测到运行中的本地 gongluErp 桌面端（若已安装旧版桌面端请更新后重启，或直接切换为直连后端）。";
      els.pairBtn.style.display = "none";
      els.openDesktopLibrary.style.display = "none";
      els.switchDirectBtn.style.display = "block";
      setMsg(session?.error || "未检测到本地桌面端。", "err");
    } else if (!session?.paired) {
      els.badge.textContent = "待配对";
      els.badge.className = "badge warn";
      els.desktopSummary.textContent = `已检测到本地 ${desktop.appName}（端口 ${desktop.port}），点击下方按钮并在桌面弹窗确认一次，之后永久免登录。`;
      els.pairBtn.style.display = "block";
      els.switchDirectBtn.style.display = "none";
      els.openDesktopLibrary.style.display = "none";
      setMsg("等待首次配对授权。", "");
    } else if (!session?.authenticated) {
      els.badge.textContent = "桌面未登录";
      els.badge.className = "badge warn";
      els.desktopSummary.textContent = `已配对本地 ${desktop.appName}，请在桌面窗口登录账号后即可直接推送。`;
      els.pairBtn.style.display = "none";
      els.switchDirectBtn.style.display = "none";
      els.openDesktopLibrary.style.display = "block";
      setMsg(session?.error || "请在 gongluErp 桌面端登录。", "");
    } else {
      els.badge.textContent = "桌面已就绪";
      els.badge.className = "badge ok";
      const who = session.user?.display_name || session.user?.email || "已登录";
      const originTip = desktop.backendOrigin ? ` → ${desktop.backendOrigin}` : "";
      els.desktopSummary.textContent = `免登录桥接中：${desktop.appName}${originTip}`;
      els.pairBtn.style.display = "none";
      els.switchDirectBtn.style.display = "none";
      els.openDesktopLibrary.style.display = "block";
      setMsg(`当前桌面账号：${who}`, "ok");
    }
  } else {
    if (!session?.reachable) {
      els.badge.textContent = "未连接";
      els.badge.className = "badge warn";
      els.loginCard.style.display = "none";
      setMsg(session?.error || "无法连接 gongluErp，请确认服务已启动。", "err");
    } else if (!session?.authenticated) {
      els.badge.textContent = "待登录";
      els.badge.className = "badge warn";
      els.loginCard.style.display = "flex";
      setMsg("已连上 gongluErp 后端，请登录账号（或切回桌面端免登录模式）。", "");
    } else {
      els.badge.textContent = "直连就绪";
      els.badge.className = "badge ok";
      els.loginCard.style.display = "none";
      const who = session.user?.display_name || session.user?.email || "已登录";
      setMsg(`直连账号：${who}`, "ok");
    }
  }

  els.favCount.textContent = `${favoritesCount} 件`;
  els.todayCount.textContent = `${today?.imported ?? 0} 件`;
  els.inboxSummary.textContent = imported?.ok
    ? `${imported.alibabaCount ?? 0} / ${imported.total ?? 0} 件`
    : "-";
}

async function ensureHostPermissionIfNeeded(urlString) {
  try {
    const parsed = new URL(urlString);
    if (parsed.hostname === "127.0.0.1" || parsed.hostname === "localhost") return true;
    const originPattern = `${parsed.protocol}//${parsed.host}/*`;
    return await chrome.permissions.request({ origins: [originPattern] });
  } catch {
    return false;
  }
}

async function load(forceRefresh = false) {
  setMsg("正在同步连接状态...");
  const [res] = await Promise.all([
    send({ action: "GET_CONTEXT", forceRefresh }),
    loadDisplayPrefsAndLiveTab(),
  ]);
  renderContext(res);
}

els.toggleZh.addEventListener("change", () => {
  applyDisplayToggle("zh", els.toggleZh.checked);
});

els.toggleCny.addEventListener("change", () => {
  applyDisplayToggle("cny", els.toggleCny.checked);
});

els.modeDesktop.addEventListener("click", async () => {
  setMsg("正在切换到本地桌面端免登录桥接...");
  const res = await send({ action: "SAVE_SETTINGS", settings: { connectionMode: "desktop" } });
  renderContext(res);
});

els.modeDirect.addEventListener("click", async () => {
  setMsg("正在切换到直连后端模式...");
  const res = await send({ action: "SAVE_SETTINGS", settings: { connectionMode: "direct" } });
  renderContext(res);
});

els.switchDirectBtn.addEventListener("click", async () => {
  setMsg("正在切换到直连后端模式...");
  const res = await send({ action: "SAVE_SETTINGS", settings: { connectionMode: "direct" } });
  renderContext(res);
});

els.desktopTarget.addEventListener("change", async () => {
  setMsg("正在切换目标桌面端...");
  const res = await send({
    action: "SAVE_SETTINGS",
    settings: { connectionMode: "desktop", desktopTarget: els.desktopTarget.value },
  });
  renderContext(res);
});

els.pairBtn.addEventListener("click", async () => {
  els.pairBtn.disabled = true;
  setMsg("请在弹出的 gongluErp 桌面确认框中点击「允许连接」...");
  try {
    const port = lastContext?.desktop?.port || 0;
    const res = await send({ action: "PAIR_DESKTOP", port });
    if (!res?.ok) {
      setMsg(res?.error || "配对失败或已取消。", "err");
      return;
    }
    renderContext(res);
  } finally {
    els.pairBtn.disabled = false;
  }
});

for (const chip of document.querySelectorAll(".chip[data-preset]")) {
  chip.addEventListener("click", () => {
    els.erpUrl.value = chip.getAttribute("data-preset") || "http://127.0.0.1:5050";
  });
}

els.saveDirectBtn.addEventListener("click", async () => {
  const url = els.erpUrl.value.trim();
  const granted = await ensureHostPermissionIfNeeded(url);
  if (!granted) {
    setMsg("未授予该域名的访问权限。", "err");
    return;
  }
  setMsg("正在保存并测试直连...");
  const res = await send({
    action: "SAVE_SETTINGS",
    settings: {
      connectionMode: "direct",
      erpBaseUrl: url,
    },
  });
  renderContext(res);
});

els.loginBtn.addEventListener("click", async () => {
  const email = els.loginEmail.value.trim();
  const password = els.loginPassword.value;
  if (!email || !password) {
    setMsg("请输入 gongluErp 邮箱和密码。", "err");
    return;
  }
  setMsg("正在登录 gongluErp...");
  const res = await send({
    action: "LOGIN_ERP",
    erpBaseUrl: els.erpUrl.value.trim(),
    email,
    password,
  });
  if (!res?.ok) {
    setMsg(res?.error || "登录失败", "err");
    return;
  }
  els.loginPassword.value = "";
  renderContext(res);
});

els.refreshBtn.addEventListener("click", () => load(true));
els.openDesktopLibrary.addEventListener("click", () => send({ action: "OPEN_ERP_LIBRARY" }));
els.openWebLibrary.addEventListener("click", () => send({ action: "OPEN_ERP_LIBRARY" }));
els.togglePanelBtn.addEventListener("click", async () => {
  if (!activePanelTabId) return;
  try {
    await chrome.tabs.sendMessage(activePanelTabId, { action: "TOGGLE_PANEL" });
    window.close();
  } catch {
    setMsg("请先刷新当前页面后再控制页内面板。", "err");
  }
});
els.openOzonChina.addEventListener("click", () => {
  chrome.tabs.create({ url: CHINA_PAVILION_URL });
});

const extVersion = String(chrome.runtime.getManifest?.()?.version || "").trim();
if (els.extVersion && extVersion) {
  els.extVersion.textContent = `v${extVersion}`;
  els.extVersion.style.display = "inline-block";
}

load(false);
