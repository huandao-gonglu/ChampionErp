import test from "node:test";
import assert from "node:assert/strict";
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
const Parser = require("../src/ozon-parser.js");
const Filters = require("../src/filters.js");

test("解析俄语卢布与中文 CNY 价格、评分与评论数（忽略分期微价与电压参数）", () => {
  const rub = Parser.parsePricesFromText("1\u00a0590 ₽  2\u202f490 ₽");
  assert.equal(rub.price, 1590);
  assert.equal(rub.originalPrice, 2490);
  assert.equal(rub.currency, "RUB");

  // 真实 Ozon 中国馆中文 + CNY 卡片文本（含分期 2 和 0,08 ¥ 与免息 0%至140天）
  const cnyCard = "0%至140天 哇-价格 13,27\u2009¥ 16,56\u2009¥ 16,56\u2009¥ −19% 2 和 0,08\u2009¥ 剪刀 25.5 厘米, 1 个 4.8 2,646 评价 最早十二月12日";
  const cny = Parser.parsePricesFromText(cnyCard);
  assert.equal(cny.price, 13.27);
  assert.equal(cny.originalPrice, 16.56);
  assert.equal(cny.currency, "CNY");
  assert.equal(Parser.parseRating(cnyCard), 4.8);
  assert.equal(Parser.parseReviewsCount(cnyCard), 2646);

  // 千位空格 + 逗号小数 CNY，且标题含 4.2 V 不得误判为评分 4.2
  const drillCard = "74,06\u2009¥ 1\u2009608,17\u2009¥ −81% 电动钻孔机器, 从电池, 4.2 V, 1 蓄电池 4.6 2,243 评价";
  const drillPrices = Parser.parsePricesFromText(drillCard);
  assert.equal(drillPrices.price, 74.06);
  assert.equal(drillPrices.originalPrice, 1608.17);
  assert.equal(drillPrices.currency, "CNY");
  assert.equal(Parser.parseRating(drillCard), 4.6);
  assert.equal(Parser.parseReviewsCount(drillCard), 2243);

  // 无评价但含 4.2 V 的商品不得误解析出评分
  assert.equal(Parser.parseRating("电动钻孔机器, 从电池, 4.2 V, 1 蓄电池"), null);

  // 千位逗号评论数（如 3,219 评价）不得把 3,2 误判为评分 3.2
  assert.equal(Parser.parseRating("堆肥箱, 80x 45 厘米 4.9 3,219 评价 十二月8日"), 4.9);
  assert.equal(Parser.parseReviewsCount("堆肥箱, 80x 45 厘米 4.9 3,219 评价 十二月8日"), 3219);
  assert.equal(Parser.parseRating("汽车刷子, 50 厘米长度 4.9 3,392 评价 十二月20日"), 4.9);
  assert.equal(Parser.parseRating("水平仪配件 4.7 2,766 评价 最早十二月23日"), 4.7);
  assert.equal(Parser.parseRating("3,219 评价"), null);

  // 俄文与详情页评论格式
  assert.equal(Parser.parseRating("4,8 ★ 1 245 отзывов"), 4.8);
  assert.equal(Parser.parseReviewsCount("4,8 ★ 1 245 отзывов"), 1245);
  assert.equal(Parser.parseReviewsCount("4.8 • 2 646 评论"), 2646);
  assert.equal(Parser.parseReviewsCount("2,5K отзывов"), 2500);
  assert.equal(Parser.parseReviewsCount("1.2万 评价"), 12000);
  assert.equal(Parser.parseReviewsCount("1 отзыв"), 1);
});

test("解析中/俄文送达日期并忽略免息天数且支持跨年日期", () => {
  const dec5 = new Date(2026, 11, 5); // 2026-12-05
  assert.equal(Parser.parseDeliveryDays("Завтра, склад Ozon", dec5), 1);
  assert.equal(Parser.parseDeliveryDays("Послезавтра", dec5), 2);
  assert.equal(Parser.parseDeliveryDays("18 декабря", dec5), 13);
  assert.equal(Parser.parseDeliveryDays("10 января", dec5), 36);
  assert.equal(Parser.parseDeliveryDays("Доставка 12-16 дней", dec5), 14);

  // 中文送达日期（真实 Ozon 卡片与详情页格式）
  assert.equal(Parser.parseDeliveryDays("今天", dec5), 0);
  assert.equal(Parser.parseDeliveryDays("明天", dec5), 1);
  assert.equal(Parser.parseDeliveryDays("后天", dec5), 2);
  assert.equal(Parser.parseDeliveryDays("0%至140天 哇-价格 13,27 ¥ 最早十二月12日", dec5), 7);
  assert.equal(Parser.parseDeliveryDays("十二月25日", dec5), 20);
  assert.equal(Parser.parseDeliveryDays("12月12日开始发货", dec5), 7);
  assert.equal(Parser.parseDeliveryDays("一月8日", dec5), 34);
  assert.equal(Parser.parseDeliveryDays("0%至140天 电动磨粉机", dec5), null);
});

test("发货地分类：中国馆/海外 vs 俄区本土 vs 未知（兼容中/俄文）", () => {
  const dec5 = new Date(2026, 11, 5);
  const chinaExplicit = Parser.classifyOrigin("Доставка из-за рубежа · 20 декабря", { nowDate: dec5 });
  assert.equal(chinaExplicit.origin, "china_global");
  assert.equal(chinaExplicit.deliveryDays, 15);

  const chinaCn = Parser.classifyOrigin("从Ozon合作伙伴仓库，吉林省 跨境配送条件 12月12日开始发货", { nowDate: dec5 });
  assert.equal(chinaCn.origin, "china_global");
  assert.equal(chinaCn.deliveryDays, 7);

  const localCn = Parser.classifyOrigin("明天 · Ozon 仓库", { nowDate: dec5 });
  assert.equal(localCn.origin, "local_ru");
  assert.equal(localCn.deliveryDays, 1);

  const inferredChina = Parser.classifyOrigin("十二月24日", { nowDate: dec5 });
  assert.equal(inferredChina.origin, "china_global");
  assert.equal(inferredChina.deliveryDays, 19);
});

test("解析 Ozon 列表页 composer-api searchResultsV2 JSON（含 CNY 价格与高清图升级）", () => {
  const widgetStates = {
    "searchResultsV2-252189-default-1": JSON.stringify({
      items: [
        {
          action: { link: "/product/umnye-chasy-sport-145678901/?advert=abc123&from_sku=1" },
          mainState: [
            {
              type: "priceV2",
              priceV2: {
                price: [{ text: "103,65\u2009¥" }, { text: "191,53\u2009¥" }],
              },
            },
            { type: "textAtom", id: "name", textAtom: { text: "电热被 120x150 厘米, 90 W" } },
            {
              type: "labelList",
              labelList: {
                items: [{ title: "4.8" }, { title: "2,646 评价" }],
              },
            },
          ],
          tileImage: {
            items: [{ image: { link: "https://ir.ozone.ru/s3/multimedia-1-a/wc500/70012345.jpg" } }],
          },
          bottomButtons: [{ text: "最早十二月20日" }],
        },
      ],
    }),
  };

  const parsedMap = Parser.parseCatalogWidgetStates(widgetStates, {
    origin: "https://www.ozon.ru",
    nowDate: new Date(2026, 11, 5),
    pageIsGlobal: true,
  });
  const item = parsedMap.get("145678901");
  assert.ok(item);
  assert.equal(item.url, "https://www.ozon.ru/product/umnye-chasy-sport-145678901/");
  assert.equal(item.price, 103.65);
  assert.equal(item.originalPrice, 191.53);
  assert.equal(item.currency, "CNY");
  assert.equal(item.rating, 4.8);
  assert.equal(item.reviewsCount, 2646);
  assert.equal(item.origin, "china_global");
  assert.equal(item.deliveryDays, 15);
  assert.equal(item.isAd, true);
  assert.equal(item.mainImage, "https://ir.ozone.ru/s3/multimedia-1-a/wc1000/70012345.jpg");

  // 真实 Ozon 2026 tileGridDesktop 结构：textDS + labelListV2 + 千位逗号评论数
  const v2Map = Parser.parseCatalogWidgetStates({
    "tileGridDesktop-3669724-default-1": JSON.stringify({
      items: [
        {
          action: { link: "/product/komposter-127-l-45x80-4852825280/" },
          mainState: [
            { type: "priceV2", priceV2: { price: [{ text: "32,49\u2009¥" }, { text: "50,26\u2009¥" }] } },
            { type: "textDS", textDS: { text: "1,658 仅剩 1 件" } },
            { type: "textDS", id: "name", textDS: { text: "堆肥箱, 80х 45 厘米" } },
            {
              type: "labelListV2",
              labelListV2: {
                items: [
                  { type: "icon", icon: { icon: { icon: "ic_s_star_filled_compact" } } },
                  { type: "text", text: { text: "4.9" } },
                  { type: "icon", icon: { icon: { icon: "ic_s_dialog_filled_compact" } } },
                  { type: "text", text: { text: "3,219\u00a0评价" } },
                ],
              },
            },
          ],
        },
      ],
    }),
  });
  const v2Item = v2Map.get("4852825280");
  assert.ok(v2Item);
  assert.equal(v2Item.title, "堆肥箱, 80х 45 厘米");
  assert.equal(v2Item.price, 32.49);
  assert.equal(v2Item.currency, "CNY");
  assert.equal(v2Item.rating, 4.9);
  assert.equal(v2Item.reviewsCount, 3219);
});

test("解析 Ozon 详情页 widgetStates（兼容中文 CNY 详情与 textRs 规格结构）", () => {
  const widgetStates = {
    "webProductHeading-3385933-default-1": JSON.stringify({ title: "剪刀 25.5 厘米, 1 个" }),
    "webPrice-3121879-default-1": JSON.stringify({
      disclaimerPriceHeader: "总计 CNY",
      cardPrice: "13,27\u2009¥",
      price: "14,15\u2009¥",
      originalPrice: "16,56\u2009¥",
    }),
    "webPricePerStars-3412663-default-1": JSON.stringify({
      textRs: [{ type: "text", content: "购买1 ₽" }],
    }),
    "webGallery-3311626-default-1": JSON.stringify({
      images: [
        { src: "https://ir.ozone.ru/s3/multimedia-1/wc500/111.jpg" },
        { src: "https://ir.ozone.ru/s3/multimedia-1/wc500/222.jpg" },
      ],
    }),
    "webShortCharacteristics-3385952-default-1": JSON.stringify({
      characteristics: [
        {
          id: "Brand",
          title: { textRs: [{ type: "text", content: "品牌" }] },
          values: [{ text: "HomeFlex" }],
        },
        {
          id: "Material",
          title: { textRs: [{ type: "text", content: "材质" }] },
          values: [{ text: "不锈钢" }],
        },
        {
          id: "Weight",
          title: { textRs: [{ type: "text", content: "重量，克" }] },
          values: [{ text: "350" }],
        },
        {
          id: "Length",
          title: { textRs: [{ type: "text", content: "长度，厘米" }] },
          values: [{ text: "25.5" }],
        },
      ],
    }),
    "webCurrentSeller-7772769-default-1": JSON.stringify({ name: "ZeeLink Market" }),
    "webOtherOffers-1": JSON.stringify({ title: "来自其他卖家 18 个其他卖家" }),
    "webDelivery-1": JSON.stringify({ isGlobal: true, text: "跨境配送条件 12月12日开始发货" }),
  };

  const detail = Parser.parseDetailWidgetStates(widgetStates, {
    sku: "4994551244",
    url: "https://www.ozon.ru/product/nozhnitsy-4994551244/?at=xyz",
    nowDate: new Date(2026, 11, 5),
  });
  assert.ok(detail);
  assert.equal(detail.title, "剪刀 25.5 厘米, 1 个");
  assert.equal(detail.price, 13.27);
  assert.equal(detail.originalPrice, 16.56);
  assert.equal(detail.currency, "CNY");
  assert.equal(detail.brand, "HomeFlex");
  assert.equal(detail.material, "不锈钢");
  assert.equal(detail.weight_kg, "0.35");
  assert.equal(detail.dimensions.length_cm, "25.5");
  assert.equal(detail.otherSellersCount, 18);
  assert.equal(detail.origin, "china_global");
  assert.equal(detail.images.length, 2);
  assert.equal(detail.images[0], "https://ir.ozone.ru/s3/multimedia-1/wc1000/111.jpg");

  const snap = Parser.buildErpSnapshot(detail);
  assert.equal(snap.platform, "ozon");
  assert.equal(snap.source_url, "https://www.ozon.ru/product/nozhnitsy-4994551244/");
  assert.equal(snap.price, "13.27");
  assert.equal(snap.currency, "CNY");
  assert.equal("折合人民币参考价" in snap.attributes, false);
  assert.equal(snap.attributes["跟卖/其他卖家数"], "18");
});

test("筛选引擎：直接按页面币种过滤价格，不再做自定义汇率换算", () => {
  const product = {
    sku: "4994551244",
    title: "剪刀 25.5 厘米, 1 个",
    price: 13.27,
    currency: "CNY",
    rating: 4.8,
    reviewsCount: 2646,
    origin: "china_global",
    deliveryDays: 7,
    isAd: false,
  };

  const pass = Filters.evaluateProduct(
    product,
    {
      origin: "china_global",
      minPrice: "10",
      maxPrice: "20",
      minRating: "4.5",
      minReviews: "100",
      maxReviews: "5000",
      maxDeliveryDays: "15",
      includeKeywords: "剪刀",
      excludeKeywords: "apple, samsung",
      hideAds: true,
      hideImported: true,
    },
    { importedSkus: new Set(["999999"]) }
  );
  assert.equal(pass.matched, true);

  const failOrigin = Filters.evaluateProduct(product, { origin: "local_ru" });
  assert.equal(failOrigin.matched, false);

  const failMinPrice = Filters.evaluateProduct(product, { minPrice: "15" });
  assert.equal(failMinPrice.matched, false);

  const failImported = Filters.evaluateProduct(
    product,
    { hideImported: true },
    { importedSkus: new Set(["4994551244"]) }
  );
  assert.equal(failImported.matched, false);
});

test("构造与回读 Ozon 原生 URL 筛选/排序参数与真实中国商品馆入口（保留左侧栏参数并防止隐藏塌缩）", () => {
  const nextUrl = Filters.buildOzonNativeFilterUrl(
    "https://www.ozon.ru/highlight/tovary-iz-kitaya-935133/?brand=87355184&page=3&layout_page_index=3&paginator_token=999",
    {
      origin: "china_global",
      minRating: "4.6",
    },
    {
      minPrice: "10",
      maxPrice: "50",
      sorting: "rating",
      highRating: true,
      chinaCountry: true,
      delivery: "4",
    }
  );
  const parsed = new URL(nextUrl);
  assert.equal(parsed.pathname, "/highlight/tovary-iz-kitaya-935133/");
  assert.equal(parsed.searchParams.get("brand"), "87355184", "应保留用户在 Ozon 左侧栏已选品牌");
  assert.equal(parsed.searchParams.get("currency_price"), "10.000;50.000");
  assert.equal(parsed.searchParams.get("sorting"), "rating");
  assert.equal(parsed.searchParams.get("is_high_rating"), "t");
  assert.equal(parsed.searchParams.get("country"), "20");
  assert.equal(parsed.searchParams.get("delivery"), "4");
  assert.equal(parsed.searchParams.get("page"), null);
  assert.equal(parsed.searchParams.get("layout_page_index"), null);
  assert.equal(parsed.searchParams.get("paginator_token"), null);

  // URL 回读应与写入完全一致
  const parsedNative = Filters.parseOzonNativeFiltersFromUrl(nextUrl);
  assert.deepEqual(parsedNative, {
    minPrice: "10",
    maxPrice: "50",
    sorting: "rating",
    highRating: true,
    chinaCountry: true,
    delivery: "4",
  });

  // 取消中国原产时，应保留用户已选的其他原产国
  const multiCountryRemoved = Filters.buildOzonNativeFilterUrl(
    "https://www.ozon.ru/search/?text=lamp&country=20,9",
    {},
    { chinaCountry: false }
  );
  assert.equal(new URL(multiCountryRemoved).searchParams.get("country"), "9");

  // 旧配置中的 hide 必须降级为安全的 placeholder（严禁 display:none 塌缩高度）
  assert.equal(Filters.normalizeDisplayMode("hide"), "placeholder");
  assert.equal(Filters.normalizeDisplayMode("placeholder"), "placeholder");
  assert.equal(Filters.normalizeDisplayMode("dim"), "dim");

  // 无论从首页、空搜索还是类目页点直达中国馆，都直达真实中国商品馆（保留搜索关键词）
  assert.equal(
    Filters.buildChinaPavilionUrl("https://www.ozon.ru/"),
    "https://www.ozon.ru/highlight/tovary-iz-kitaya-935133/"
  );
  assert.equal(
    Filters.buildChinaPavilionUrl("https://www.ozon.ru/category/dom-i-sad-14500/?page=2"),
    "https://www.ozon.ru/highlight/tovary-iz-kitaya-935133/"
  );
  assert.equal(
    Filters.buildChinaPavilionUrl("https://www.ozon.ru/search/?text=lamp&page=2"),
    "https://www.ozon.ru/highlight/tovary-iz-kitaya-935133/?text=lamp"
  );
  assert.equal(
    Filters.buildChinaSearchUrl("剪刀"),
    "https://www.ozon.ru/highlight/tovary-iz-kitaya-935133/?text=%E5%89%AA%E5%88%80"
  );
  assert.equal(Filters.isChinaPavilionUrl("https://www.ozon.ru/highlight/tovary-iz-kitaya-935133/"), true);
  assert.equal(Filters.isGlobalContextUrl("https://www.ozon.ru/highlight/tovary-iz-kitaya-935133/"), true);
  assert.equal(Filters.isGlobalContextUrl("https://www.ozon.ru/highlight/ozon-global-155600/"), true);
  assert.equal(Filters.isOzonHomePage("https://www.ozon.ru/"), true);
  assert.equal(Filters.supportsNativeFilterUrl("https://www.ozon.ru/"), false);
  assert.equal(Filters.supportsNativeFilterUrl("https://www.ozon.ru/highlight/tovary-iz-kitaya-935133/"), true);
});
