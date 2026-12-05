/* 注入页面 MAIN 环境：无感拦截 Ozon 的 composer-api / entrypoint-api 页面 JSON 响应。 */
(() => {
  if (window.__CHAMPION_OZON_HOOK_INSTALLED__) return;
  window.__CHAMPION_OZON_HOOK_INSTALLED__ = true;

  const MESSAGE_TYPE = "CHAMPION_OZON_API_DATA";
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

  function emitPayload(url, data) {
    if (!data || typeof data !== "object") return;
    if (!data.widgetStates && !data.seo && !data.pageInfo) return;
    try {
      window.postMessage(
        {
          type: MESSAGE_TYPE,
          url: String(url || ""),
          payload: {
            widgetStates: data.widgetStates || {},
            seo: data.seo || null,
            pageInfo: data.pageInfo || null,
          },
        },
        window.location.origin
      );
    } catch (_err) {
      // 忽略超大或不可克隆响应，避免影响 Ozon 原页面。
    }
  }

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
