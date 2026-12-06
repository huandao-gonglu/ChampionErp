/* 注入页面 MAIN 环境：无感拦截 Ozon 的 composer-api / entrypoint-api 页面 JSON 响应，并同步 SPA 路由变化与首屏回放。 */
(() => {
  if (window.__CHAMPION_OZON_HOOK_INSTALLED__) return;
  window.__CHAMPION_OZON_HOOK_INSTALLED__ = true;

  const MESSAGE_TYPE = "CHAMPION_OZON_API_DATA";
  const URL_CHANGE_TYPE = "CHAMPION_OZON_URL_CHANGE";
  const HOOK_READY_TYPE = "CHAMPION_OZON_HOOK_READY";
  const MAX_BUFFERED_PAYLOADS = 24;
  const bufferedPayloads = [];
  let contentReady = false;
  let nextPayloadSeq = 1;
  let lastNotifiedUrl = window.location.href;
  const API_MARKERS = [
    "/api/entrypoint-api.bx/page/json/v2",
    "/api/composer-api.bx/page/json/v2",
    "composer-api.bx/page/json",
    "entrypoint-api.bx/page/json",
  ];

  function isTargetUrl(url) {
    if (!url || typeof url !== "string") return false;
    return API_MARKERS.some((marker) => url.includes(marker));
  }

  function postMessageSafe(message) {
    try {
      window.postMessage(message, window.location.origin);
    } catch (_err) {
      // 忽略超大或不可克隆响应，避免影响 Ozon 原页面。
    }
  }

  function emitPayload(url, data) {
    if (!data || typeof data !== "object") return;
    if (!data.widgetStates && !data.seo && !data.pageInfo) return;
    const message = {
      type: MESSAGE_TYPE,
      seq: nextPayloadSeq++,
      url: String(url || ""),
      pageUrl: window.location.href,
      payload: {
        widgetStates: data.widgetStates || {},
        seo: data.seo || null,
        pageInfo: data.pageInfo || null,
      },
    };
    if (!contentReady) {
      bufferedPayloads.push(message);
      if (bufferedPayloads.length > MAX_BUFFERED_PAYLOADS) {
        bufferedPayloads.shift();
      }
    }
    postMessageSafe(message);
  }

  function notifyUrlChange() {
    const nextUrl = window.location.href;
    if (nextUrl === lastNotifiedUrl) return;
    lastNotifiedUrl = nextUrl;
    postMessageSafe({ type: URL_CHANGE_TYPE, url: nextUrl });
  }

  window.addEventListener("message", (event) => {
    if (event.source !== window || event.origin !== window.location.origin) return;
    if (!event.data || event.data.type !== HOOK_READY_TYPE) return;
    contentReady = true;
    while (bufferedPayloads.length > 0) {
      const entry = bufferedPayloads.shift();
      postMessageSafe(entry);
    }
  });

  if (window.history) {
    const originalPushState = window.history.pushState;
    if (typeof originalPushState === "function") {
      window.history.pushState = function patchedPushState() {
        const res = originalPushState.apply(this, arguments);
        notifyUrlChange();
        return res;
      };
    }
    const originalReplaceState = window.history.replaceState;
    if (typeof originalReplaceState === "function") {
      window.history.replaceState = function patchedReplaceState() {
        const res = originalReplaceState.apply(this, arguments);
        notifyUrlChange();
        return res;
      };
    }
  }
  window.addEventListener("popstate", notifyUrlChange);
  window.addEventListener("hashchange", notifyUrlChange);

  const originalFetch = window.fetch;
  if (typeof originalFetch === "function") {
    window.fetch = function patchedFetch(input, init) {
      const url = typeof input === "string" ? input : (input && input.url) || "";
      const result = originalFetch.apply(this, arguments);
      if (isTargetUrl(url)) {
        result
          .then((response) => {
            if (!response || !response.ok) return null;
            const ct = response.headers ? response.headers.get("content-type") || "" : "";
            if (!ct.includes("json")) return null;
            return response.clone().json();
          })
          .then((data) => {
            if (data) emitPayload(url, data);
          })
          .catch(() => {});
      }
      return result;
    };
  }

  const originalOpen = XMLHttpRequest.prototype.open;
  const originalSend = XMLHttpRequest.prototype.send;
  XMLHttpRequest.prototype.open = function patchedOpen(method, url) {
    this.__championOzonUrl = typeof url === "string" ? url : String(url || "");
    return originalOpen.apply(this, arguments);
  };
  XMLHttpRequest.prototype.send = function patchedSend() {
    if (isTargetUrl(this.__championOzonUrl)) {
      this.addEventListener("load", () => {
        try {
          if (this.status >= 200 && this.status < 300 && typeof this.responseText === "string") {
            const data = JSON.parse(this.responseText);
            emitPayload(this.__championOzonUrl, data);
          }
        } catch (_err) {}
      });
    }
    return originalSend.apply(this, arguments);
  };
})();
