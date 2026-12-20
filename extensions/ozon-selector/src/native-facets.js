/* 读取 Ozon 侧栏实际提供的类目和筛选控件。只在用户选择后操作对应的原生控件。 */
((global) => {
  const Filters = global.ChampionOzonFilters;
  const CATEGORY_KEY = "championOzonPinnedCategories";
  const CATEGORY_PATH = /^\/category\/(?:[\w-]+-)?(\d+)\/?$/i;
  const CATEGORY_ROOT = '[data-widget*="categor" i], [data-widget*="breadcrumb" i], [aria-label*="breadcrumb" i]';
  const FILTER_ROOT = 'aside, [role="complementary"], [data-widget*="filter" i], [data-filter-name], [data-filter-id]';
  const CONTROL = 'input[type="checkbox"], input[type="radio"], [role="checkbox"], [role="radio"], [role="switch"]';
  const EXCLUDED = 'header, footer, .tile-root, [data-champion-ozon-badge], [hidden], [aria-hidden="true"]';
  const MORE = /^(?:посмотреть все|показать вс[её]|查看全部|显示全部|查看更多|show all)$/i;
  const groups = [
    ["促销", /^(?:финальная распродажа|распродажа|акции|清仓促销|清仓大促|最终大促|大促|促销|特卖|sale)$/i],
    ["认证品牌", /^(?:бренд проверен|品牌已认证|品牌已验证|已验证品牌|认证品牌|verified brand)$/i],
    ["品牌官方店", /^(?:официальные магазины бренда|品牌官方店铺?|品牌官方商店|官方旗舰店|official brand stores)$/i],
    ["分期付款", /^(?:рассрочка|分期付款|免息分期|installments?)/i],
    ["类目", /^(?:категория|категории|类目|类别|分类|商品分类|品类|category|categories)$/i],
    ["品牌", /^(?:бренды?|品牌|brands?)$/i],
    ["商品类型", /^(?:тип(?: товара)?|商品类型|产品类型|类型|type)$/i],
    ["材质", /^(?:материал|材料|材质|material)$/i],
    ["颜色", /^(?:цвет|颜色|colou?r)$/i],
    ["配送", /^(?:доставка|сроки? доставки|配送|送达时间|配送时间|配送时效|交货时间|delivery)$/i],
  ];
  const clean = (value) => String(value || "").replace(/\s+/g, " ").trim();
  function titleOf(value) {
    const title = clean(value);
    return title && groups.find(([, pattern]) => pattern.test(title))?.[0];
  }

  function categoryId(url) {
    const value = url.searchParams.get("category");
    return /^\d+$/.test(value) ? value : CATEGORY_PATH.exec(url.pathname)?.[1] || "";
  }

  // 收藏只保存类目本身。切换类目沿用当前的搜索词和筛选，不导入链接中的跟踪参数。
  function categoryUrl(currentUrl, category) {
    const url = new URL(currentUrl);
    const id = category?.id;
    if (!/^\d+$/.test(id)) return "";
    url.searchParams.delete("category");
    if (url.pathname.startsWith("/highlight/") || (url.pathname.startsWith("/search") && !category.path)) {
      url.searchParams.set("category", id);
    } else if (CATEGORY_PATH.exec(category.path)?.[1] === id) {
      url.pathname = category.path;
    } else {
      return "";
    }
    return Filters.firstPage(url);
  }

  function readCategories(doc, currentUrl) {
    const current = new URL(currentUrl);
    const active = categoryId(current);
    const entries = new Map();
    const crumbs = [];
    const home = Filters.isOzonHomePage(currentUrl);
    for (const a of doc.querySelectorAll('a[href*="category="], a[href*="/category/"]')) {
      if (a.closest(EXCLUDED)) continue;
      let target;
      try {
        target = new URL(a.getAttribute("href"), current);
      } catch {
        continue;
      }
      if (target.origin !== current.origin) continue;
      const same = target.pathname === current.pathname;
      const isPath = CATEGORY_PATH.test(target.pathname);
      if (!same && !isPath) continue;
      if (isPath && !home && !a.closest(CATEGORY_ROOT + ", " + FILTER_ROOT) && sectionName(a, null) !== "类目") continue;
      if (current.pathname.startsWith("/highlight/") && !same) continue;
      const id = categoryId(target);
      const label = clean(a.textContent) || clean(a.getAttribute("aria-label") || a.title);
      if (!id || !label || label.length > 100) continue;
      const item = { id, label, path: isPath ? target.pathname : "" };
      if (isPath && id !== CATEGORY_PATH.exec(target.pathname)[1]) continue;
      if (!isPath && !/^\/(?:highlight|search)(?:\/|$)/.test(current.pathname)) continue;
      if (!entries.has(id)) entries.set(id, item);
      if (a.closest('[data-widget*="breadcrumb" i], [aria-label*="breadcrumb" i]') && id !== active) crumbs.push(id);
    }
    const ordered = Array.from(entries.keys());
    const index = ordered.indexOf(active);
    const parents = new Set(crumbs.length ? crumbs : ordered.slice(0, Math.max(0, index)));
    const selected = entries.get(active) || (active ? {
      id: active,
      label: clean(doc.querySelector("h1")?.textContent) || `类目 ${active}`,
      path: CATEGORY_PATH.test(current.pathname) ? current.pathname : "",
    } : null);
    return {
      selected,
      parents: Array.from(parents, (id) => entries.get(id)),
      choices: Array.from(entries.values()).filter((item) => item.id !== active && !parents.has(item.id)),
    };
  }

  function sectionName(node, root) {
    for (let el = node, depth = 0; el && depth < 8; el = el.parentElement, depth++) {
      if (el.matches("main, body, html")) break;
      const name = titleOf(el.getAttribute("data-filter-name")) || titleOf(el.getAttribute("data-filter-id")) ||
        titleOf(el.getAttribute("aria-label"));
      if (name) return name;
      const first = el.firstElementChild;
      if (first && !first.contains(node) && !first.matches(CONTROL) && !first.querySelector(CONTROL + ", a[href]")) {
        const title = titleOf(first.textContent);
        if (title) return title;
      }
      if (el === root) break;
    }
    return "";
  }

  function optionText(node, root) {
    const label = node.labels?.[0] || node.closest("label");
    const explicit = clean(node.getAttribute("aria-label") || label?.textContent || node.textContent);
    if (explicit) return explicit;
    for (let el = node.parentElement; el && el !== root; el = el.parentElement) {
      if (el.querySelectorAll(CONTROL).length !== 1) break;
      const text = clean(el.textContent);
      if (text) return text;
    }
    return "";
  }

  function readGroups(doc) {
    const result = new Map();
    for (const node of doc.querySelectorAll(CONTROL)) {
      const root = node.closest(FILTER_ROOT);
      if (node.closest(EXCLUDED) || node.closest("a[href]") || node.querySelector(CONTROL)) continue;
      const heading = sectionName(node, root);
      if (!root && !heading) continue;
      const label = optionText(node, root || node.closest("[data-widget], main, body"));
      if (!label || label.length > 100) continue;
      const name = titleOf(label) || heading;
      if (!name || name === "类目") continue;
      if (!result.has(name)) result.set(name, []);
      const items = result.get(name);
      if (items.some((item) => item.label === label)) continue;
      items.push({
        label, node,
        checked: node.checked ?? node.getAttribute("aria-checked") === "true",
        disabled: node.matches(":disabled") || node.getAttribute("aria-disabled") === "true",
      });
    }
    return result;
  }

  function findExpanders(doc) {
    const result = new Map();
    const roots = FILTER_ROOT + ", " + CATEGORY_ROOT;
    for (const el of doc.querySelectorAll(`:is(${roots}) :is(button, [role=button], span)`)) {
      if (!MORE.test(clean(el.textContent)) || el.closest(EXCLUDED) || el.closest("a[href], form") || el.disabled) continue;
      const root = el.closest(roots);
      const name = sectionName(el, root);
      if (name) result.set(name, el);
    }
    return result;
  }

  function make(tag, className, text = "") {
    const element = document.createElement(tag);
    element.className = className;
    element.textContent = text;
    return element;
  }

  function button(label, click, selected = false) {
    const node = make("button", "ce-option", label);
    node.type = "button";
    node.setAttribute("aria-pressed", String(selected));
    node.addEventListener("click", click);
    return node;
  }

  function mount(root, { navigate, toast }) {
    const get = (id) => root.getElementById(id);
    const categoryBox = get("ce-categories");
    const groupBox = get("ce-facets");
    const search = get("ce-scope-search");
    let pinned = [];
    let currentUrl = "";
    let lastSignature = "";
    let controls = new Map();
    let expanders = new Map();
    const queries = new Map();

    function setPinned(items) {
      pinned = Array.isArray(items) ? items.filter((item) => typeof item?.label === "string" && /^\d+$/.test(item.id)) : [];
      refresh();
    }
    chrome.storage.local.get(CATEGORY_KEY).then((data) => setPinned(data[CATEGORY_KEY])).catch(() => {});
    chrome.storage.onChanged.addListener((changes, area) => {
      if (area === "local" && changes[CATEGORY_KEY]) setPinned(changes[CATEGORY_KEY].newValue);
    });

    function pin(item) {
      const exists = pinned.some((other) => other.id === item.id);
      const next = exists ? pinned.filter((other) => other.id !== item.id) : [...pinned, item];
      chrome.storage.local.set({ [CATEGORY_KEY]: next }).then(() => setPinned(next))
        .catch(() => toast("常用类目保存失败", "warn"));
    }

    function list(name, items, render) {
      const box = make("div", "ce-options");
      const choices = make("div", "ce-option-list");
      function draw() {
        const query = (queries.get(name) || "").toLowerCase();
        const matching = items.filter((item) => item.label.toLowerCase().includes(query));
        choices.replaceChildren(...matching.map(render));
        if (!matching.length) choices.append(make("span", "ce-subnote", "当前选项中没有匹配项"));
      }
      if (name === "类目" || name === "品牌" || items.length > 7) {
        const input = make("input", "ce-input");
        input.type = "search";
        input.placeholder = `搜索当前${name}选项`;
        input.setAttribute("aria-label", input.placeholder);
        input.value = queries.get(name) || "";
        input.addEventListener("input", () => {
          queries.set(name, input.value.trim());
          draw();
        });
        box.append(input);
      }
      draw();
      box.append(choices);
      return box;
    }

    function appendMore(box, name) {
      if (!expanders.has(name)) return;
      const more = button("查看全部" + name, () => {
        const target = expanders.get(name);
        if (target?.isConnected && MORE.test(clean(target.textContent))) target.click();
        refresh();
      });
      box.append(more);
    }

    function renderCategories({ selected, parents, choices }) {
      const url = new URL(currentUrl);
      const available = pinned.filter((item) => categoryUrl(currentUrl, item));
      const jump = (item) => {
        const target = categoryUrl(currentUrl, item);
        if (target) navigate(target);
      };
      const row = (item) => {
        const container = make("span", "ce-category-item");
        const saved = pinned.some((other) => other.id === item.id);
        const star = button(saved ? "★" : "☆", () => pin(item), saved);
        star.title = (saved ? "移出常用类目" : "加入常用类目") + " · " + item.label;
        star.setAttribute("aria-label", star.title);
        container.append(button(item.label, () => jump(item)), star);
        return container;
      };
      const details = make("details", "ce-facet");
      details.open = Boolean(categoryBox.querySelector("details")?.open);
      const summary = make("summary", "", "类目");
      summary.append(make("span", "ce-facet-value", selected?.label || "全部类目"));
      details.append(summary);
      if (selected) {
        const trail = make("div", "ce-option-list");
        trail.append(button("全部类目", () => {
          if (CATEGORY_PATH.test(url.pathname)) url.pathname = url.searchParams.has("text") ? "/search/" : "/";
          url.searchParams.delete("category");
          navigate(Filters.firstPage(url));
        }));
        for (const item of parents) trail.append(button(item.label, () => jump(item)));
        const saved = pinned.some((item) => item.id === selected.id);
        trail.append(button(saved ? "★ 已常用" : "☆ 加入常用", () => pin(selected), saved));
        details.append(trail);
      }
      if (available.length) {
        const box = make("div", "ce-option-list");
        box.append(...available.map(row));
        details.append(make("div", "ce-label", "常用类目"), box);
      }
      if (choices.length) details.append(list("类目", choices, row));
      else details.append(make("div", "ce-subnote", selected ? "当前页没有更多下级类目" : "当前页未提供类目链接"));
      appendMore(details, "类目");
      categoryBox.replaceChildren(details);
    }

    function renderGroups() {
      const opened = new Set(Array.from(groupBox.querySelectorAll("details[open]"), (el) => el.dataset.group));
      groupBox.replaceChildren();
      for (const [name, options] of controls) {
        function render(item) {
          const choice = button(item.label, () => {
            const current = controls.get(name)?.find((entry) => entry.label === item.label);
            if (!current?.node.isConnected || current.disabled) {
              refresh();
              return;
            }
            current.node.click();
            refresh();
          }, item.checked);
          choice.disabled = item.disabled;
          return choice;
        }
        if (options.length === 1 && titleOf(options[0].label) === name) {
          const single = render(options[0]);
          single.textContent = name;
          groupBox.append(single);
          continue;
        }
        const details = make("details", "ce-facet");
        details.dataset.group = name;
        details.open = opened.has(name);
        const summary = make("summary", "", name);
        const selected = options.filter((item) => item.checked).map((item) => item.label);
        summary.append(make("span", "ce-facet-value", selected.join("、") || "不限"));
        details.append(summary, list(name, options, render));
        appendMore(details, name);
        groupBox.append(details);
      }
    }

    function refresh() {
      if (location.pathname.startsWith("/product/")) {
        controls.clear();
        expanders.clear();
        lastSignature = "";
        return;
      }
      const url = new URL(location.href);
      if (currentUrl !== url.href) {
        const previous = currentUrl && new URL(currentUrl);
        if (!previous || previous.pathname !== url.pathname || categoryId(previous) !== categoryId(url) ||
            previous.searchParams.get("text") !== url.searchParams.get("text")) {
          search.value = url.searchParams.get("text") || "";
          queries.clear();
        }
        currentUrl = url.href;
        for (const tab of root.querySelectorAll("[data-ce-scope]")) {
          tab.classList.toggle("active", tab.dataset.ceScope === Filters.catalogScope(currentUrl));
        }
      }
      const categories = readCategories(document, currentUrl);
      controls = readGroups(document);
      expanders = findExpanders(document);
      const signature = JSON.stringify([currentUrl, categories, pinned, [...expanders.keys()], [...controls]], (key, val) => key === "node" ? undefined : val);
      if (signature === lastSignature) return;
      lastSignature = signature;
      get("ce-native-delivery").hidden = controls.has("配送") || url.pathname.startsWith("/highlight/");
      renderCategories(categories);
      renderGroups();
    }

    for (const tab of root.querySelectorAll("[data-ce-scope]")) {
      tab.addEventListener("click", () => navigate(Filters.scopeUrl(location.href, tab.dataset.ceScope, search.value)));
    }
    const submit = () => navigate(Filters.scopeUrl(location.href, Filters.catalogScope(location.href), search.value));
    get("ce-scope-submit").addEventListener("click", submit);
    search.addEventListener("keydown", (event) => {
      if (event.key === "Enter" && !event.isComposing) submit();
    });
    document.addEventListener("change", (event) => {
      if (event.target.matches?.(CONTROL)) refresh();
    }, true);
    refresh();
    return refresh;
  }

  global.ChampionNativeFacets = { mount };
})(globalThis);
