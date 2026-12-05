const els = {
  badge: document.getElementById("status-badge"),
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
  fallbackRate: document.getElementById("fallback-rate"),
  fetchDetail: document.getElementById("fetch-detail"),
  savePrefsBtn: document.getElementById("save-prefs-btn"),
  curRate: document.getElementById("cur-rate"),
  todayCount: document.getElementById("today-count"),
  inboxTotal: document.getElementById("inbox-total"),
  inboxOzon: document.getElementById("inbox-ozon"),
  refreshBtn: document.getElementById("refresh-btn"),
  openOzonChina: document.getElementById("open-ozon-china"),
  msg: document.getElementById("msg"),
};

let lastContext = null;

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

function renderModeToggle(mode) {
  const isDesktop = mode !== "direct";
  els.modeDesktop.classList.toggle("active", isDesktop);
  els.modeDirect.classList.toggle("active", !isDesktop);
  els.desktopSection.style.display = isDesktop ? "flex" : "none";
  els.directSection.style.display = isDesktop ? "none" : "flex";
}

function renderContext(res) {
  lastContext = res;
  if (!res || !res.ok) {
    els.badge.textContent = "异常";
    els.badge.className = "badge warn";
    setMsg(res?.error || "获取插件状态失败", "err");
    return;
  }

  const { mode, settings, desktop, detectedDesktops = [], session, rate, imported, today } = res;
  renderModeToggle(mode || settings.connectionMode);
  els.erpUrl.value = settings.erpBaseUrl || "http://127.0.0.1:5050";
  els.fallbackRate.value = settings.fallbackRubCnyRate ?? 12.5;
  els.fetchDetail.checked = settings.fetchDetailOnImport !== false;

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

  const rubCny = Number(rate?.rubCnyRate || settings.fallbackRubCnyRate || 12.5);
  els.curRate.textContent = `1¥ = ${rubCny.toFixed(2)}₽ (${rate?.source === "erp" ? "ERP" : "备用"})`;
  els.todayCount.textContent = `${today?.imported ?? 0} 件`;
  els.inboxTotal.textContent = imported?.ok ? `${imported.total} 件` : "-";
  els.inboxOzon.textContent = imported?.ok ? `${imported.ozonCount} 件` : "-";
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
  const res = await send({ action: "GET_CONTEXT", forceRefresh });
  renderContext(res);
}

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
      fallbackRubCnyRate: Number(els.fallbackRate.value) || 12.5,
      fetchDetailOnImport: els.fetchDetail.checked,
    },
  });
  renderContext(res);
});

els.savePrefsBtn.addEventListener("click", async () => {
  setMsg("正在保存选项...");
  const res = await send({
    action: "SAVE_SETTINGS",
    settings: {
      fallbackRubCnyRate: Number(els.fallbackRate.value) || 12.5,
      fetchDetailOnImport: els.fetchDetail.checked,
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
els.openOzonChina.addEventListener("click", () => {
  chrome.tabs.create({ url: "https://www.ozon.ru/search/?from_global=true" });
});

load(false);
