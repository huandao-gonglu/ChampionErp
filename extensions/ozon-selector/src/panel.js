/* 两个站点共用的工具栏、连接状态和设置页签。业务页签由各站点管理。 */
(() => {
  function mount({ root, site, collapsed, storageKey, refresh, send, toast }) {
    const panel = root.querySelector(".ce-panel");
    const fab = root.querySelector(".ce-fab");
    const status = root.querySelector(".ce-connection");
    const dot = root.querySelector(".ce-dot");
    const pair = root.querySelector(".ce-pair");
    let desktop = null;
    let frame = null;
    let nonce = "";

    function setCollapsed(value, persist = true) {
      collapsed = value;
      panel.classList.toggle("collapsed", value);
      fab.classList.toggle("visible", value);
      if (persist) chrome.storage.local.set({ [storageKey]: value }).catch(() => {});
    }

    function setSettings(open) {
      if (open === Boolean(frame)) return;
      panel.classList.toggle("settings-open", open);
      for (const tab of panel.querySelectorAll(".ce-tab-settings")) {
        tab.setAttribute("aria-pressed", String(open));
      }
      if (open) {
        // 在独立的扩展源内处理登录，避免将密码输入框暴露给商品页面。
        nonce = crypto.randomUUID();
        frame = document.createElement("iframe");
        frame.title = "连接与设置";
        frame.src = chrome.runtime.getURL("settings.html") + "#" + nonce;
        frame.style.cssText = "width:100%;height:400px;min-height:0;border:0;background:#f4f4f5;";
        panel.appendChild(frame);
      } else {
        nonce = "";
        frame.remove();
        frame = null;
        void refresh(true);
      }
    }

    for (const tabs of panel.querySelectorAll(".ce-tabs")) {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "ce-tab-settings";
      button.textContent = "连接与设置";
      button.setAttribute("aria-pressed", "false");
      tabs.appendChild(button);
      tabs.addEventListener("click", (event) => {
        const tab = event.target.closest("button");
        if (tab) setSettings(tab === button);
      });
    }

    status.addEventListener("click", () => setSettings(true));
    panel.querySelector(".ce-collapse").addEventListener("click", () => setCollapsed(true));
    fab.addEventListener("click", () => setCollapsed(false));
    setCollapsed(collapsed, false);
    panel.querySelector(".ce-library").addEventListener("click", () => send({ action: "OPEN_ERP_LIBRARY" }));
    pair.addEventListener("click", async () => {
      pair.disabled = true;
      toast(`请在 ${desktop.appName} 桌面弹窗中点击「允许连接」`, "info");
      try {
        const res = await send({ action: "PAIR_DESKTOP", port: desktop.port });
        if (res?.ok) {
          await refresh(true);
          toast("配对成功，已连接桌面端。", "success");
        } else {
          toast(res?.error || "配对失败或已取消", "warn");
        }
      } finally {
        pair.disabled = false;
      }
    });

    chrome.runtime.onMessage.addListener((message, _sender, respond) => {
      if (message?.action === "TOGGLE_PANEL") {
        setCollapsed(!collapsed);
        respond({ ok: true, collapsed });
      } else if (message?.action === "CHECK_SETTINGS_FRAME") {
        respond(nonce && message.nonce === nonce ? { ok: true, site } : { ok: false });
      }
    });

    return function renderConnection(context) {
      desktop = context.desktop;
      const session = context.session;
      const direct = context.mode === "direct";
      const name = session?.user?.display_name || session?.user?.email || "已登录";
      const needsPair = !direct && desktop && !session?.paired;
      pair.style.display = needsPair ? "inline-block" : "none";
      dot.className = "ce-dot";
      if (!session?.reachable) {
        status.textContent = direct ? "直连未接通，检查设置" : "未检测到桌面端，检查设置";
      } else if (needsPair) {
        dot.classList.add("warn");
        status.textContent = `发现 ${desktop.appName}`;
      } else if (!session.authenticated) {
        dot.classList.add("warn");
        status.textContent = direct ? "直连已接通，点击登录" : `请在 ${desktop?.appName || "gongluErp"} 桌面登录`;
      } else {
        dot.classList.add("ok");
        status.textContent = `${direct ? "直连就绪" : "桌面免登录"} · ${name}`;
      }
    };
  }

  const styles = `
    .ce-connection {
      flex: 1;
      min-width: 0;
      overflow: hidden;
      text-overflow: ellipsis;
      white-space: nowrap;
      text-align: left;
      font: inherit;
      color: inherit;
      background: none;
      border: 0;
      padding: 0;
      cursor: pointer;
    }
    .ce-connection:hover { color: var(--ce-primary-700); }
    .ce-panel.settings-open :is(.ce-status, .ce-status-bar, .ce-stats, .ce-body, .ce-scroll-body, .ce-footer) {
      display: none !important;
    }
    .ce-panel:not(.settings-open) .ce-ozon-bar { display: none; }
    .ce-panel:not(.settings-open) .ce-tabs button.active,
    .ce-tabs button[aria-pressed="true"] {
      background: var(--ce-surface-card);
      color: var(--ce-primary-700);
      box-shadow: 0 1px 2px rgba(15, 23, 42, 0.08);
    }
  `;

  window.ChampionPanel = { mount, styles };
})();
