const $ = (id) => document.getElementById(id);
const DISPLAY_PREFS_KEY = "championOzonDisplayPrefs";
let current = null;

function message(text, error = false) {
  $("message").textContent = text;
  $("message").classList.toggle("error", error);
}

function render(context) {
  current = context;
  const { mode, settings, desktop, detectedDesktops = [], session, imported, today, favoritesCount } = context;
  const direct = mode === "direct";
  $("desktop").setAttribute("aria-pressed", String(!direct));
  $("direct").setAttribute("aria-pressed", String(direct));
  $("desktop-section").hidden = direct;
  $("direct-section").hidden = !direct;
  $("url").value = settings.erpBaseUrl;
  $("login").hidden = !direct || !session.reachable || session.authenticated;
  $("password").value = "";

  $("target").hidden = detectedDesktops.length < 2;
  $("target").replaceChildren(...detectedDesktops.map((item) => {
    const label = `${item.appName} · ${item.port} · ${item.paired ? "已配对" : "待配对"}`;
    return new Option(label, String(item.port), false, item.port === desktop?.port);
  }));
  $("pair").hidden = !desktop || session.paired;
  $("desktop-summary").textContent = desktop
    ? [desktop.appName, desktop.backendOrigin || `端口 ${desktop.port}`].join(" · ")
    : "";

  const account = session.user?.display_name || session.user?.email || "已登录";
  const ready = session.authenticated && (direct || session.paired);
  $("status").classList.toggle("warn", !ready);
  if (ready) {
    $("status").textContent = direct ? "直连就绪" : "桌面已就绪";
    message(`当前账号 · ${account}`);
  } else if (!session.reachable) {
    $("status").textContent = direct ? "未连接" : "未发现桌面端";
    message(session.error || "请检查连接后刷新状态。", true);
  } else if (!direct && !session.paired) {
    $("status").textContent = "待配对";
    message("首次配对时，请在桌面端点击「允许连接」。");
  } else {
    $("status").textContent = "待登录";
    message(session.error || (direct ? "请登录 gongluErp。" : "请在桌面端登录。"));
  }

  $("today").textContent = `${today?.imported ?? 0} 件`;
  $("favorites").textContent = `${favoritesCount ?? 0} 件`;
  $("alibaba").textContent = imported?.ok ? `${imported.alibabaCount} 件` : "—";
  $("total").textContent = imported?.ok ? `${imported.total} 件` : "—";
}

async function update(payload, progress = "正在同步连接状态…") {
  $("connection").disabled = true;
  message(progress);
  try {
    const result = await chrome.runtime.sendMessage(payload);
    if (!result?.ok) throw new Error(result?.error || "无法获取连接状态。");
    render(result);
  } catch (error) {
    message(error.message, true);
    if (!current) $("status").textContent = "连接异常";
  } finally {
    $("connection").disabled = false;
  }
}

function save(settings) {
  return update({ action: "SAVE_SETTINGS", settings }, "正在保存并测试连接…");
}

async function saveDirect() {
  let url;
  try {
    url = new URL($("url").value.trim());
    if (!["http:", "https:"].includes(url.protocol) || url.username || url.password) throw new Error();
  } catch {
    message("请输入有效的 HTTP 或 HTTPS 后端地址。", true);
    return;
  }
  if (!["127.0.0.1", "localhost"].includes(url.hostname)) {
    try {
      const granted = await chrome.permissions.request({ origins: [`${url.protocol}//${url.hostname}/*`] });
      if (!granted) {
        message("未授予该域名的访问权限。", true);
        return;
      }
    } catch {
      message("无法申请访问权限，请在扩展选项页中授权该地址。", true);
      return;
    }
  }
  await save({ connectionMode: "direct", erpBaseUrl: url.origin });
}

async function setupPreferences() {
  const stored = await chrome.storage.local.get(DISPLAY_PREFS_KEY);
  for (const key of ["autoZh", "autoCny"]) {
    const input = $(key);
    input.checked = Boolean(stored[DISPLAY_PREFS_KEY]?.[key]);
    input.addEventListener("change", async () => {
      const prefs = (await chrome.storage.local.get(DISPLAY_PREFS_KEY))[DISPLAY_PREFS_KEY];
      await chrome.storage.local.set({ [DISPLAY_PREFS_KEY]: { ...prefs, [key]: input.checked } });
    });
  }
  $("preferences").hidden = false;
}

async function init() {
  const embedded = window.top !== window;
  if (embedded) {
    // 只在本扩展刚创建的面板中启用表单，拒绝网页自行嵌入设置页。
    const host = await chrome.runtime.sendMessage({ action: "CHECK_SETTINGS_FRAME", nonce: location.hash.slice(1) });
    if (!host?.ok) return;
    document.body.classList.add("embedded");
    document.querySelector("header").hidden = true;
    document.querySelector("nav").hidden = true;
    // Ozon 的开关由面板直接操作当前页面，其他入口只保存自动切换偏好。
    if (host.site !== "ozon") void setupPreferences();
  } else {
    $("version").textContent = "v" + chrome.runtime.getManifest().version;
    $("library").addEventListener("click", () => chrome.runtime.sendMessage({ action: "OPEN_ERP_LIBRARY" }));
    void setupPreferences();
  }
  $("refresh").addEventListener("click", () => update({ action: "GET_CONTEXT", forceRefresh: true }));
  for (const mode of ["desktop", "direct"]) {
    $(mode).addEventListener("click", () => save({ connectionMode: mode }));
  }
  $("target").addEventListener("change", () => save({ connectionMode: "desktop", desktopTarget: $("target").value }));
  $("pair").addEventListener("click", () => update(
    { action: "PAIR_DESKTOP", port: current.desktop.port }, "请在桌面端点击「允许连接」…"
  ));
  function editAddress() {
    $("login").hidden = true;
    $("password").value = "";
    message("请先保存并测试新地址。");
  }
  $("url").addEventListener("input", editAddress);
  for (const button of document.querySelectorAll(".presets button")) {
    button.addEventListener("click", () => {
      $("url").value = "http://127.0.0.1:" + button.textContent;
      editAddress();
    });
  }
  $("save").addEventListener("click", saveDirect);
  $("login").addEventListener("submit", (event) => {
    event.preventDefault();
    if ($("login").hidden) return;
    void update({
      action: "LOGIN_ERP",
      erpBaseUrl: current.settings.erpBaseUrl,
      email: $("email").value.trim(),
      password: $("password").value,
    }, "正在登录…");
  });
  document.body.hidden = false;
  await update({ action: "GET_CONTEXT" });
}

void init();
