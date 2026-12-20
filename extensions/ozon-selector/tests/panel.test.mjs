import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { setImmediate as flush } from "node:timers/promises";

const { JSDOM } = createRequire(new URL("../../../front/package.json", import.meta.url))("jsdom");
const source = (file) => readFileSync(new URL("../" + file, import.meta.url), "utf8");
const manifest = JSON.parse(source("manifest.json"));
const getURL = (file) => "chrome-extension://test/" + file;
const context = {
  ok: true,
  mode: "desktop",
  settings: { erpBaseUrl: "http://127.0.0.1:5050" },
  desktop: { appName: "gongluErp", port: 18923 },
  session: { reachable: true, paired: true, authenticated: true, user: { display_name: "测试账号" } },
  imported: { ok: true, total: 3, alibabaCount: 2 },
  favoritesCount: 4,
};

function setup(t, url, html = "") {
  const dom = new JSDOM(html, { url, runScripts: "outside-only" });
  const { window } = dom;
  t.after(() => window.close());
  const storage = {};
  const messages = [];
  let receive;
  window.chrome = {
    runtime: {
      getManifest: () => manifest, getURL,
      onMessage: { addListener: (listener) => { receive = listener; } },
      sendMessage: async (payload, callback) => {
        messages.push(payload);
        const result = payload.action === "GET_CONTEXT" ? context : { ok: true };
        callback?.(result);
        return result;
      },
    },
    storage: {
      local: { get: async () => storage, set: async (patch) => Object.assign(storage, patch) },
      onChanged: { addListener() {} },
    },
  };
  window.fetch = async () => ({ ok: false });
  return {
    window, storage, messages, dom,
    send(payload) {
      let result;
      receive(payload, {}, (response) => { result = response; });
      return result;
    },
  };
}

for (const [site, url, tabs, key] of [
  ["ozon", "https://www.ozon.ru/search/?text=abc", "#ce-list-top", "championOzonPanelCollapsed"],
  ["ozon", "https://www.ozon.ru/product/example-12345678/", "#ce-detail-top", "championOzonPanelCollapsed"],
  ["1688", "https://s.1688.com/selloffer/offer_search.htm", ".ce-top", "gonglu1688PanelCollapsed"],
  ["1688", "https://detail.1688.com/offer/12345678.html", ".ce-top", "gonglu1688PanelCollapsed"],
]) {
  test(`${url} 工具栏开合、设置与业务页签往返`, async (t) => {
    const { window, send, storage, messages } = setup(t, url);
    storage.gongluOzonFavorites = [{ sku: "12345678", title: "已有收藏" }];
    let root;
    const attach = window.Element.prototype.attachShadow;
    window.Element.prototype.attachShadow = function (options) {
      root = attach.call(this, options);
      return root;
    };
    const entry = manifest.content_scripts.find((item) => item.js.includes(
      site === "ozon" ? "src/content.js" : "src/1688-content.js"
    ));
    for (const script of entry.js) window.eval(source(script));
    await flush();
    const panel = root.querySelector(".ce-panel");
    assert.equal(root.host.shadowRoot, null);
    assert.match(panel.querySelector(".ce-connection").textContent, /测试账号/);
    assert.equal(send({ action: "TOGGLE_PANEL" }).collapsed, true);
    assert.equal(storage[key], true);
    assert.ok(panel.classList.contains("collapsed"));
    root.querySelector(".ce-fab").click();
    assert.equal(storage[key], false);
    const nav = panel.querySelector(tabs + " .ce-tabs");
    assert.match(nav.querySelector("button:nth-last-child(2)").textContent, /收藏 \(1\)/);
    const price = panel.querySelector("#ce-min-price");
    if (price) price.value = "75";
    nav.querySelector(".ce-tab-settings").click();
    assert.ok(panel.classList.contains("settings-open"));
    assert.equal(panel.querySelectorAll("iframe").length, 1);
    const frame = panel.querySelector("iframe");
    assert.ok(frame.src.startsWith(getURL("settings.html#")));
    const check = { action: "CHECK_SETTINGS_FRAME", nonce: new URL(frame.src).hash.slice(1) };
    assert.equal(send(check).site, site);
    assert.equal(send({ ...check, nonce: "other" }).ok, false);
    assert.equal(send({ action: "TOGGLE_PANEL" }).collapsed, true);
    assert.equal(send({ action: "TOGGLE_PANEL" }).collapsed, false);
    assert.equal(panel.querySelector("iframe"), frame);
    nav.querySelector("button:nth-last-child(2)").click();
    assert.equal(panel.classList.contains("settings-open"), false);
    assert.equal(panel.querySelector("iframe"), null);
    assert.equal(send(check).ok, false);
    assert.equal(messages.at(-1).action, "GET_CONTEXT");
    panel.querySelector(".ce-connection").click();
    nav.querySelector("button").click();
    assert.equal(panel.classList.contains("settings-open"), false);
    if (price) assert.equal(price.value, "75");
    panel.querySelector(".ce-library").click();
    assert.equal(messages.at(-1).action, "OPEN_ERP_LIBRARY");
  });
}

test("未挂载面板时打开共用设置页，已挂载时只切换当前标签页", async (t) => {
  assert.equal(manifest.action.default_popup, undefined);
  assert.equal(manifest.options_page, "settings.html");
  let onClick, onMessage, opened = 0;
  const sent = [];
  globalThis.chrome = {
    action: { onClicked: { addListener(fn) { onClick = fn; } } },
    runtime: {
      getURL, onMessage: { addListener(fn) { onMessage = fn; } },
      openOptionsPage: async () => { opened++; },
    },
    tabs: {
      async sendMessage(id, payload, options) {
        sent.push([id, payload, options]);
        if (id === 8) throw new Error("无接收端");
        return { ok: true };
      },
    },
  };
  t.after(() => { delete globalThis.chrome; });
  await import("../background.js");
  await onClick({ id: 7 });
  assert.deepEqual(sent[0], [7, { action: "TOGGLE_PANEL" }, { frameId: 0 }]);
  assert.equal(opened, 0);
  await onClick({ id: 8 });
  assert.equal(opened, 1);
  const validate = (url) => new Promise((resolve) => onMessage(
    { action: "CHECK_SETTINGS_FRAME", nonce: "test" }, { tab: { id: 7 }, frameId: 3, url }, resolve
  ));
  assert.equal((await validate("https://www.ozon.ru/")).ok, false);
  assert.equal((await validate(getURL("settings.html#test"))).ok, true);
  assert.deepEqual(sent.at(-1), [7, { action: "CHECK_SETTINGS_FRAME", nonce: "test" }, { frameId: 0 }]);
});

test("设置页复用桌面连接、直连授权、登录和 Ozon 自动设置", async (t) => {
  const { window, storage, messages } = setup(t, getURL("settings.html"), source("settings.html"));
  const el = (id) => window.document.getElementById(id);
  const direct = { ...context, mode: "direct", desktop: null, session: { reachable: true, authenticated: false } };
  window.chrome.runtime.sendMessage = async (payload) => {
    messages.push(payload);
    if (payload.action === "SAVE_SETTINGS") return { ...direct, settings: { ...context.settings, ...payload.settings } };
    if (payload.action === "LOGIN_ERP") return { ...context, mode: "direct" };
    return context;
  };
  window.eval(source("settings.js"));
  await flush();
  assert.equal(window.document.body.hidden, false);
  assert.equal(el("status").textContent, "桌面已就绪");
  assert.equal(el("alibaba").textContent, "2 件");
  el("autoZh").click();
  await flush();
  assert.equal(storage.championOzonDisplayPrefs.autoZh, true);
  el("direct").click();
  await flush();
  assert.equal(el("login").hidden, false);
  el("url").value = "https://erp.example:8443";
  el("url").dispatchEvent(new window.Event("input"));
  assert.equal(el("login").hidden, true);
  window.chrome.permissions = { request: async () => false };
  el("save").click();
  await flush();
  assert.equal(messages.length, 2);
  window.chrome.permissions.request = async ({ origins }) => origins[0] === "https://erp.example/*";
  el("save").click();
  await flush();
  assert.equal(el("login").hidden, false);
  el("email").value = "test@example.com";
  el("password").value = "test";
  el("login").requestSubmit();
  await flush();
  assert.equal(messages.at(-1).action, "LOGIN_ERP");
  assert.equal(messages.at(-1).erpBaseUrl, "https://erp.example:8443");
  assert.equal(el("password").value, "");
  assert.equal(el("status").textContent, "直连就绪");
});

test("嵌入设置只接受当前面板，Ozon 页沿用原生开关", async (t) => {
  for (const site of ["ozon", "1688", null]) {
    const { window, dom, messages } = setup(t, getURL("settings.html#test"), source("settings.html"));
    dom.reconfigure({ windowTop: {} });
    window.chrome.runtime.sendMessage = async (payload) => {
      messages.push(payload);
      if (payload.action === "CHECK_SETTINGS_FRAME") return { ok: Boolean(site), site };
      return context;
    };
    window.eval(source("settings.js"));
    await flush();
    assert.equal(messages[0].nonce, "test");
    const doc = window.document;
    assert.equal(doc.body.hidden, !site);
    if (!site) {
      assert.equal(messages.length, 1);
      continue;
    }
    assert.equal(doc.querySelector("nav").hidden, true);
    assert.equal(doc.querySelector("header").hidden, true);
    assert.equal(doc.getElementById("preferences").hidden, site === "ozon");
    assert.equal(doc.getElementById("status").textContent, "桌面已就绪");
  }
});

async function mountCatalog(t, url, html) {
  const env = setup(t, url, html);
  const { window } = env;
  for (const tile of window.document.querySelectorAll(".tile-root")) {
    tile.getBoundingClientRect = () => ({ width: 220, height: 330 });
  }
  const destinations = [];
  let root;
  let refresh;
  const entry = manifest.content_scripts.find((item) => item.js.includes("src/content.js"));
  for (const script of entry.js) {
    window.eval(source(script));
    if (script === "src/native-facets.js") {
      const mount = window.ChampionNativeFacets.mount;
      window.ChampionNativeFacets.mount = (shadow, options) => {
        root = shadow;
        refresh = mount(root, { ...options, navigate: (target) => destinations.push(new URL(target)) });
        return refresh;
      };
    }
  }
  await flush();
  const find = (selector, label) => Array.from(root.querySelectorAll(selector)).find((el) => el.textContent === label);
  const input = (selector, value) => {
    const field = root.querySelector(selector);
    field.value = value;
    field.dispatchEvent(new window.Event("input", { bubbles: true }));
  };
  return { ...env, root, refresh, destinations, find, input };
}

const china = "https://www.ozon.ru/highlight/tovary-iz-kitaya-935133/";
test("中国馆按真实类目逐级选择、返回上级、搜索和收藏，保留范围及原生筛选", async (t) => {
  const { root, destinations, find, input, storage, refresh, window } = await mountCatalog(t,
    china + "?category=14501&text=cup&brand=42&sorting=rating&page=3&paginator_token=abc", `
    <header><a href="?category=99">站点推荐</a></header>
    <aside>
      <h3>Категория</h3>
      <a href="?category=14500">家居与花园</a>
      <a href="?category=14501">餐具与厨房用品</a>
      <a href="?category=14853&brand=123&token=foo">保温壶与保温杯</a>
      <a href="?category=14853">重复链接</a>
      <a href="https://example.org/?category=987">跨站</a>
      <a href="/product/kettle-123456/?category=333">商品页</a>
      <a href="/category/other-987/">跳出中国馆</a>
      <a href="?category=oops">无效类目</a>
      <button id="more">Посмотреть все</button>
    </aside>`);
  const selector = "#ce-categories button";
  const box = root.getElementById("ce-categories");
  assert.equal(box.querySelector("summary span").textContent, "餐具与厨房用品");
  assert.doesNotMatch(box.textContent, /重复链接|跨站|商品页|跳出中国馆|无效类目|站点推荐/);
  window.document.getElementById("more").onclick = function () {
    this.insertAdjacentHTML("beforebegin", '<a href="?category=14502">厨具</a>');
    this.remove();
  };
  find(selector, "查看全部类目").click();
  assert.ok(find(selector, "厨具"));
  input("#ce-categories input", "保温");
  assert.equal(find(selector, "厨具"), undefined);
  find(selector, "☆").click();
  await flush();
  const pins = storage.championOzonPinnedCategories;
  assert.deepEqual(Object.keys(pins[0]).sort(), ["id", "label", "path"]);
  assert.equal(pins[0].id, "14853");
  find(selector, "保温壶与保温杯").click();
  const next = destinations.at(-1);
  assert.equal(next.pathname, new URL(china).pathname);
  assert.deepEqual(Object.fromEntries(next.searchParams), { category: "14853", text: "cup", brand: "42", sorting: "rating" });
  find(selector, "家居与花园").click();
  assert.equal(destinations.at(-1).searchParams.get("category"), "14500");
  find(selector, "全部类目").click();
  assert.equal(destinations.at(-1).searchParams.has("category"), false);
  window.history.pushState({}, "", next.href);
  refresh();
  assert.equal(box.querySelector("summary span").textContent, "保温壶与保温杯");
  find(selector, "★ 已常用").click();
  await flush();
  assert.equal(storage.championOzonPinnedCategories.length, 0);
  find("[data-ce-scope]", "全站").click();
  assert.equal(destinations.at(-1).href, "https://www.ozon.ru/search/?text=cup");
  find("[data-ce-scope]", "Ozon Global").click();
  assert.equal(destinations.at(-1).href, "https://www.ozon.ru/highlight/ozon-global-155600/?text=cup");
});

test("普通类目沿用原生路径，切换侧栏后不复用上一类目的字段", async (t) => {
  const { window, destinations, find, refresh, root } = await mountCatalog(t,
    "https://www.ozon.ru/category/dom-i-sad-14500/?country=20&page=4", `
    <aside>
      <a href="/category/posuda-14501/">餐具</a>
      <fieldset><legend>Материал</legend><label><input type="checkbox">陶瓷</label></fieldset>
    </aside>`);
  find("#ce-categories button", "餐具").click();
  assert.equal(destinations.at(-1).href, "https://www.ozon.ru/category/posuda-14501/?country=20");
  assert.ok(find("#ce-facets button", "陶瓷"));
  window.document.querySelector("aside").innerHTML = '<div data-filter-name="颜色"><label><input type="checkbox">白色</label></div>';
  window.history.pushState({}, "", destinations.at(-1).href);
  refresh();
  assert.ok(find("#ce-facets button", "白色"));
  assert.doesNotMatch(root.getElementById("ce-facets").textContent, /陶瓷/);
});

test("品牌搜索与多选、商品类型、配送和促销复用原生控件并回读选中状态", async (t) => {
  const { root, window, find, input, refresh } = await mountCatalog(t, china, `
    <div data-widget="searchResultsFilters">
      <section><h3>Бренд</h3>
        <label><input type="checkbox" id="a">Alpha</label>
        <label><input type="checkbox" id="b" checked>Beta</label>
        <label><input type="checkbox" disabled>Gamma</label>
      </section>
      <section><h3>Тип</h3><label><input type="checkbox">保温杯</label></section>
      <section><h3>Доставка</h3><label><input type="radio" name="delivery">До 12 дней</label></section>
      <label><input id="sale" type="checkbox">Финальная распродажа</label>
      <label><input type="checkbox">Бренд проверен</label>
      <label><input type="checkbox">Официальные магазины бренда</label>
      <label><input type="checkbox">Расcсылка</label>
    </div>
    <div class="tile-root"><label><input type="checkbox">促销</label></div>`);
  const group = "#ce-facets button";
  const page = window.document;
  assert.equal(root.getElementById("ce-native-delivery").hidden, true);
  assert.equal(find(group, "Beta").getAttribute("aria-pressed"), "true");
  assert.ok(find(group, "Gamma").disabled);
  assert.ok(find(group, "保温杯"));
  assert.ok(find(group, "认证品牌"));
  assert.ok(find(group, "品牌官方店"));
  assert.equal(find(group, "Расcсылка"), undefined);
  input('[data-group="品牌"] input', "alp");
  assert.equal(find(group, "Beta"), undefined);
  find(group, "Alpha").click();
  assert.equal(page.getElementById("a").checked, true);
  assert.equal(page.getElementById("b").checked, true);
  page.getElementById("a").click();
  assert.equal(find(group, "Alpha").getAttribute("aria-pressed"), "false");
  find(group, "До 12 дней").click();
  assert.equal(page.querySelector("input[type=radio]").checked, true);
  const old = page.getElementById("sale");
  old.replaceWith(old.cloneNode());
  refresh();
  find(group, "促销").click();
  assert.equal(page.getElementById("sale").checked, true);
  assert.equal(old.checked, false);
  assert.equal(root.getElementById("ce-apply-native").disabled, true);
});

test("精筛不隐式改原生条件，重置不会清除价格或原生高评级", async (t) => {
  const { root, input, storage } = await mountCatalog(t, china + "?currency_price=10;50", "");
  input("#ce-min-rating", "4.8");
  input("#ce-min-discount", "30");
  input("#ce-max-reviews", "0");
  root.querySelector('[data-origin="china"]').click();
  assert.equal(storage.championOzonPanelFilters.minDiscount, "30");
  assert.equal(root.getElementById("ce-native-high-rating").checked, false);
  assert.equal(root.getElementById("ce-apply-native").disabled, true);
  root.getElementById("ce-native-high-rating").click();
  assert.equal(root.getElementById("ce-apply-native").disabled, false);
  root.getElementById("ce-reset-filters").click();
  assert.equal(root.getElementById("ce-min-price").value, "10");
  assert.equal(root.getElementById("ce-min-discount").value, "");
  assert.equal(root.getElementById("ce-native-high-rating").checked, true);
});

test("同一类目修改品牌保留待应用价格，原生修改价格时回读新值", async (t) => {
  const { root, input, window } = await mountCatalog(t, china + "?category=14500", "");
  input("#ce-min-price", "80");
  function change(query) {
    window.history.pushState({}, "", china + query);
    window.dispatchEvent(new window.PopStateEvent("popstate"));
  }
  change("?category=14500&brand=12");
  assert.equal(root.getElementById("ce-min-price").value, "80");
  change("?category=14500&brand=12&currency_price=20;200");
  assert.equal(root.getElementById("ce-min-price").value, "20");
  assert.equal(root.getElementById("ce-max-price").value, "200");
  input("#ce-min-price", "60");
  change("?category=14501&brand=12&currency_price=20;200");
  assert.equal(root.getElementById("ce-min-price").value, "20");
});

test("中国馆商品卡精筛只保留有发货地、评论和降价证据的商品", async (t) => {
  const tile = (sku, info) => `<div class="tile-root">
    <a href="/product/item-${sku}/"><img src="https://ir.ozone.ru/item.jpg">商品 ${sku}</a>
    <span>70 ¥</span><del>100 ¥</del><span>${info}</span></div>`;
  const { root, input, window } = await mountCatalog(t, china,
    tile(10001, "4.8 123 评价 · 从中国发货") +
    tile(10002, "4.8 123 评价 · 预计 15 天") +
    tile(10003, "中国发货") +
    tile(10004, "跨境配送 · 暂无评价"));
  const count = () => root.getElementById("ce-stat-match").textContent;
  assert.equal(count(), "4");
  input("#ce-max-reviews", "123");
  assert.equal(count(), "3");
  root.querySelector('[data-origin="china_global"]').click();
  assert.equal(count(), "2");
  root.querySelector('[data-origin="china"]').click();
  input("#ce-min-discount", "30");
  assert.equal(count(), "1");
  root.getElementById("ce-tab-matched").click();
  const matched = root.getElementById("ce-matched-view");
  assert.match(matched.textContent, /商品 10001/);
  assert.match(matched.textContent, /降 30%/);
  assert.doesNotMatch(matched.textContent, /商品 1000[234]/);
  for (const card of window.document.querySelectorAll(".tile-root")) assert.notEqual(card.style.display, "none");
});
