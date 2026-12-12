/* 注入 1688 图搜页 MAIN 环境：复用页面原生 lib.mtop / searchSpace 通道直接上传 Base64 换取 imageId。 */
(() => {
  if (window.__CHAMPION_1688_HOOK_INSTALLED__) return;
  window.__CHAMPION_1688_HOOK_INSTALLED__ = true;

  const PING_TYPE = "CHAMPION_1688_HOOK_PING";
  const PONG_TYPE = "CHAMPION_1688_HOOK_PONG";
  const UPLOAD_REQ_TYPE = "CHAMPION_1688_MTOP_UPLOAD_REQ";
  const UPLOAD_RES_TYPE = "CHAMPION_1688_MTOP_UPLOAD_RES";

  function postMessageSafe(message) {
    try {
      window.postMessage(message, window.location.origin);
    } catch {}
  }

  function getMtopRequester() {
    if (typeof window.searchSpace?.request === "function") {
      return window.searchSpace.request.bind(window.searchSpace);
    }
    if (typeof window.lib?.mtop?.request === "function") {
      return window.lib.mtop.request.bind(window.lib.mtop);
    }
    return null;
  }

  async function waitForMtopRequester(timeoutMs = 6000) {
    const deadline = Date.now() + timeoutMs;
    while (Date.now() < deadline) {
      const req = getMtopRequester();
      if (req) return req;
      await new Promise((r) => setTimeout(r, 150));
    }
    return getMtopRequester();
  }

  function configureMtop() {
    try {
      const cfg = window.lib?.mtop?.config;
      if (cfg && typeof cfg === "object") {
        cfg.prefix = "h5api";
        cfg.mainDomain = "1688.com";
        cfg.subDomain = window.location.href.includes("__mtop_subdomain__=wapa") ? "wapa" : "m";
      }
    } catch {}
  }

  function extractImageId(response) {
    const candidates = [
      response?.data?.imageId,
      response?.data?.data?.imageId,
      response?.data?.result?.imageId,
      response?.imageId,
    ];
    for (const raw of candidates) {
      const id = String(raw || "").trim();
      if (/^[A-Za-z0-9._-]{4,128}$/.test(id)) return id;
    }
    return "";
  }

  function callMtop(requester, { api, data, jsonpIncPrefix, requestCode }) {
    return new Promise((resolve, reject) => {
      try {
        const res = requester({
          api,
          ignoreLogin: true,
          prefix: "h5api",
          data,
          v: "2.0",
          ecode: 0,
          type: "POST",
          dataType: "jsonp",
          jsonpIncPrefix,
          timeout: 20000,
          trackerConfig: { requestCode },
        });
        Promise.resolve(res).then(resolve, reject);
      } catch (err) {
        reject(err);
      }
    });
  }

  async function uploadBase64To1688(rawBase64) {
    const cleanBase64 = String(rawBase64 || "").replace(/^data:[^;]+;base64,/i, "").trim();
    if (!cleanBase64) {
      return { ok: false, imageId: "", error: "图片 Base64 数据为空" };
    }
    const requester = await waitForMtopRequester(6000);
    if (!requester) {
      return { ok: false, imageId: "", error: "1688 页面 mtop 通道未就绪" };
    }
    configureMtop();

    // 主通道：对齐 1688 图搜页原生 imageBase64ToImageId（轻量只换 imageId）
    try {
      const primary = await callMtop(requester, {
        api: "mtop.relationrecommend.WirelessRecommend.recommend",
        data: {
          appId: 32517,
          params: JSON.stringify({
            searchScene: "imageEx",
            interfaceName: "imageBase64ToImageId",
            "serviceParam.extendParam[imageBase64]": cleanBase64,
            subChannel: "pc_image_search_image_id",
          }),
        },
        jsonpIncPrefix: "search1688",
        requestCode: "32517_imageBase64ToImageId",
      });
      const imageId = extractImageId(primary);
      if (imageId) {
        return { ok: true, imageId, channel: "imageBase64ToImageId" };
      }
    } catch {}

    // 备通道：对齐 1688 图搜页 uploadBase64WithRequest
    try {
      const secondary = await callMtop(requester, {
        api: "mtop.relationrecommend.wirelessrecommend.recommend",
        data: {
          appId: 32517,
          params: JSON.stringify({
            beginPage: 1,
            pageSize: 60,
            searchScene: "pcImageSearch",
            method: "uploadBase64WithRequest",
            appName: "pctusou",
            sortType: "normal",
            imageBase64: cleanBase64,
          }),
        },
        jsonpIncPrefix: "reqTppId_32517_getOfferList",
        requestCode: "image_search_form_getOfferList",
      });
      const imageId = extractImageId(secondary);
      if (imageId) {
        return { ok: true, imageId, channel: "uploadBase64WithRequest" };
      }
      const retMsg = Array.isArray(secondary?.ret) ? secondary.ret.join("; ") : "";
      return { ok: false, imageId: "", error: retMsg || "1688 未返回 imageId" };
    } catch (err) {
      const retMsg = Array.isArray(err?.ret) ? err.ret.join("; ") : "";
      return {
        ok: false,
        imageId: "",
        error: retMsg || err?.message || "1688 mtop 传图失败",
      };
    }
  }

  window.addEventListener("message", (event) => {
    if (event.source !== window || event.origin !== window.location.origin) return;
    const msg = event.data;
    if (!msg || typeof msg !== "object") return;
    if (msg.type === PING_TYPE) {
      postMessageSafe({ type: PONG_TYPE, ready: Boolean(getMtopRequester()) });
      return;
    }
    if (msg.type !== UPLOAD_REQ_TYPE || !msg.requestId) return;
    const requestId = String(msg.requestId);
    uploadBase64To1688(msg.imageBase64)
      .then((res) => {
        postMessageSafe({ type: UPLOAD_RES_TYPE, requestId, ...res });
      })
      .catch((err) => {
        postMessageSafe({
          type: UPLOAD_RES_TYPE,
          requestId,
          ok: false,
          imageId: "",
          error: err?.message || "1688 mtop 传图异常",
        });
      });
  });
})();
