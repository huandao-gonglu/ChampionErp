import test from "node:test";
import assert from "node:assert/strict";
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
const Parser = require("../src/ozon-parser.js");
const Filters = require("../src/filters.js");
const Parser1688 = require("../src/1688-parser.js");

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

test("发货地分类区分中国发货、跨境、俄罗斯和未知（兼容中/俄文）", () => {
  const dec5 = new Date(2026, 11, 5);
  const chinaExplicit = Parser.classifyOrigin("Доставка из-за рубежа · 20 декабря", { nowDate: dec5 });
  assert.equal(chinaExplicit.origin, "china_global");
  assert.equal(chinaExplicit.deliveryDays, 15);

  const chinaCn = Parser.classifyOrigin("从Ozon合作伙伴仓库，吉林省 跨境配送条件 12月12日开始发货", { nowDate: dec5 });
  assert.equal(chinaCn.origin, "china");
  assert.equal(chinaCn.deliveryDays, 7);

  const localCn = Parser.classifyOrigin("明天 · 俄罗斯仓库", { nowDate: dec5 });
  assert.equal(localCn.origin, "local_ru");
  assert.equal(localCn.deliveryDays, 1);

  const slow = Parser.classifyOrigin("十二月24日", { nowDate: dec5, pageIsGlobal: true });
  assert.equal(slow.origin, "unknown");
  assert.equal(slow.deliveryDays, 19);
  assert.equal(Parser.classifyOrigin("明天 · Ozon 仓库").origin, "unknown");
  assert.equal(Parser.classifyOrigin("中国原产 · 预计 15 天").origin, "unknown");
  assert.equal(Parser.classifyOrigin("Доставка из Китая", { isGlobal: true }).origin, "china");
  assert.equal(Parser.classifyOrigin("Склад Ozon · доставка из России").origin, "local_ru");
  assert.equal(Parser.classifyOrigin("跨境配送 · 俄罗斯发货").origin, "unknown");
  assert.equal(Filters.evaluateProduct(chinaExplicit, { origin: "china" }).matched, false);
  assert.equal(Filters.evaluateProduct(chinaCn, { origin: "china_global" }).matched, true);
  assert.equal(Filters.evaluateProduct(slow, { origin: "china_global" }).matched, false);
  assert.equal(Filters.evaluateProduct(slow, { deliveryDaysOp: "gte", maxDeliveryDays: 15 }).matched, true);
  assert.equal(Parser.mergeProductData(chinaCn, { ...chinaExplicit, source: "api" }).origin, "china");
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
  assert.equal(item.origin, "unknown", "中国馆与长时效不能推断发货地");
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
  assert.equal(detail.price, 14.15, "同时存在普通价与 Ozon 卡价时主显普通价");
  assert.equal(detail.regularPrice, 14.15);
  assert.equal(detail.cardPrice, 13.27);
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

  const fav = Parser.buildFavoriteRecord(detail, {
    sku: "4994551244",
    note: "重点关注",
    savedAt: 1700000000000,
    matchedOffers: [{ offerId: "812345678", url: "https://detail.1688.com/offer/812345678.html" }],
  });
  assert.equal(fav.sku, "4994551244");
  assert.equal(fav.url, "https://www.ozon.ru/product/nozhnitsy-4994551244/");
  assert.equal(fav.price, 14.15);
  assert.equal(fav.regularPrice, 14.15);
  assert.equal(fav.cardPrice, 13.27);
  assert.equal(fav.currency, "CNY");
  assert.equal(fav.note, "重点关注");
  assert.equal(fav.savedAt, 1700000000000);
  assert.equal(fav.matchedOffers.length, 1);
  assert.equal(fav.otherSellersCount, 18);
  assert.equal("buildErpSnapshot" in Parser, false, "Ozon 解析器不再提供直接入采集箱快照构造");
});

test("Ozon 标题清洗与 1688 标题搜索关键词生成及俄文识别", () => {
  assert.equal(
    Parser.build1688TitleQuery("【热卖】不锈钢厨房剪刀，家用强力鸡骨剪（包邮）"),
    "不锈钢厨房剪刀 家用强力鸡骨剪"
  );
  const longCn = Parser.build1688TitleQuery(
    "家用多功能无线手持电动螺丝刀套装 4.2 V 36 件 1500 mah 锂电池 25 cm 便携维修工具箱迷你电钻"
  );
  assert.ok(longCn.length <= 36);
  assert.ok(longCn.includes("家用多功能无线手持电动螺丝刀套装"));
  assert.equal(Parser.isMostlyCyrillic("Умные часы спортивные водонепроницаемые"), true);
  assert.equal(Parser.isMostlyCyrillic("剪刀 25.5 厘米 HomeFlex"), false);
  const longRu = Parser.build1688TitleQuery(
    "Умные часы спортивные водонепроницаемые мужские с пульсометром и шагомером черные",
    36,
    45
  );
  assert.ok(longRu.length <= 45);
  assert.ok(!longRu.endsWith(" "));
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
      hideFavorited: true,
    },
    { favoriteSkus: new Set(["999999"]) }
  );
  assert.equal(pass.matched, true);

  const failOrigin = Filters.evaluateProduct(product, { origin: "local_ru" });
  assert.equal(failOrigin.matched, false);

  const failMinPrice = Filters.evaluateProduct(product, { minPrice: "15" });
  assert.equal(failMinPrice.matched, false);

  const failFavorited = Filters.evaluateProduct(
    product,
    { hideFavorited: true },
    { favoriteSkus: new Set(["4994551244"]) }
  );
  assert.equal(failFavorited.matched, false);

  // 送达天数支持 ≦ (lte) 与 ≧ (gte) 运算符
  assert.equal(Filters.normalizeDeliveryDaysOp("lte"), "lte");
  assert.equal(Filters.normalizeDeliveryDaysOp("≦"), "lte");
  assert.equal(Filters.normalizeDeliveryDaysOp("gte"), "gte");
  assert.equal(Filters.normalizeDeliveryDaysOp("≧"), "gte");
  assert.equal(Filters.normalizeDeliveryDaysOp(">="), "gte");
  assert.equal(Filters.normalizeDeliveryDaysOp("invalid"), "lte");
  assert.equal(Filters.hasActiveFilters({ deliveryDaysOp: "gte", maxDeliveryDays: "" }), false);

  assert.equal(Filters.evaluateProduct(product, { deliveryDaysOp: "lte", maxDeliveryDays: "7" }).matched, true);
  assert.equal(Filters.evaluateProduct(product, { deliveryDaysOp: "lte", maxDeliveryDays: "6" }).matched, false);
  assert.equal(Filters.evaluateProduct(product, { deliveryDaysOp: "gte", maxDeliveryDays: "7" }).matched, true);
  assert.equal(Filters.evaluateProduct(product, { deliveryDaysOp: "gte", maxDeliveryDays: "10" }).matched, false);
  assert.equal(
    Filters.evaluateProduct({ ...product, deliveryDays: 18 }, { deliveryDaysOp: "gte", maxDeliveryDays: "12" }).matched,
    true
  );
  assert.equal(
    Filters.evaluateProduct({ ...product, deliveryDays: null }, { deliveryDaysOp: "gte", maxDeliveryDays: "12" }).matched,
    false
  );
});

test("构造与回读 Ozon 原生 URL 筛选/排序参数与真实中国商品馆入口（保留左侧栏参数并防止隐藏塌缩）", () => {
  const nextUrl = Filters.buildOzonNativeFilterUrl(
    "https://www.ozon.ru/highlight/tovary-iz-kitaya-935133/?brand=87355184&page=3&layout_page_index=3&paginator_token=999",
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
    { chinaCountry: false }
  );
  assert.equal(new URL(multiCountryRemoved).searchParams.get("country"), "9");

  // 旧配置中的 hide 必须降级为安全的 placeholder（严禁 display:none 塌缩高度）
  assert.equal(Filters.normalizeDisplayMode("hide"), "placeholder");
  assert.equal(Filters.normalizeDisplayMode("placeholder"), "placeholder");
  assert.equal(Filters.normalizeDisplayMode("dim"), "dim");

  // 无论从首页、空搜索还是类目页点直达中国馆，都直达真实中国商品馆（保留搜索关键词）
  assert.equal(
    Filters.scopeUrl("https://www.ozon.ru/", "china"),
    "https://www.ozon.ru/highlight/tovary-iz-kitaya-935133/"
  );
  assert.equal(
    Filters.scopeUrl("https://www.ozon.ru/category/dom-i-sad-14500/?page=2", "china"),
    "https://www.ozon.ru/highlight/tovary-iz-kitaya-935133/"
  );
  assert.equal(
    Filters.scopeUrl("https://www.ozon.ru/search/?text=lamp&page=2", "china"),
    "https://www.ozon.ru/highlight/tovary-iz-kitaya-935133/?text=lamp"
  );
  assert.equal(
    Filters.scopeUrl("https://www.ozon.ru/", "china", "剪刀"),
    "https://www.ozon.ru/highlight/tovary-iz-kitaya-935133/?text=%E5%89%AA%E5%88%80"
  );
  assert.equal(Filters.catalogScope(Filters.CHINA_PAVILION_URL), "china");
  assert.equal(Filters.catalogScope(Filters.OZON_GLOBAL_URL), "global");
  assert.equal(Filters.scopeUrl(Filters.CHINA_PAVILION_URL + "?text=abc", "all"), "https://www.ozon.ru/search/?text=abc");
  assert.equal(Filters.isOzonHomePage("https://www.ozon.ru/"), true);
  assert.equal(Filters.supportsNativeFilterUrl("https://www.ozon.ru/"), false);
  assert.equal(Filters.supportsNativeFilterUrl("https://www.ozon.ru/highlight/tovary-iz-kitaya-935133/"), true);
});

test("1688 解析器：OfferId 规范化、详情图域名白名单、登录态与 HTML 上下文预览", () => {
  assert.equal(Parser1688.is1688Url("https://detail.1688.com/offer/812345678901.html?spm=a1"), true);
  assert.equal(Parser1688.is1688Url("https://www.ozon.ru/product/123456/"), false);
  assert.equal(Parser1688.shouldSkip1688Panel("https://login.1688.com/member/signin.htm"), true);
  assert.equal(Parser1688.shouldSkip1688Panel("https://detail.1688.com/offer/812345678901.html"), false);
  assert.equal(Parser1688.is1688DetailPage("https://detail.1688.com/offer/812345678901.html?sk=consign"), true);
  assert.equal(Parser1688.is1688DetailPage("https://s.1688.com/selloffer/offer_search.htm?keywords=test"), false);

  assert.equal(
    Parser1688.canonical1688OfferUrl("https://detail.1688.com/offer/812345678901.html?cosite=abc"),
    "https://detail.1688.com/offer/812345678901.html"
  );
  assert.equal(
    Parser1688.extract1688OfferId("https://air.1688.com/app/test?offerId=7654321098&foo=1"),
    "7654321098"
  );
  assert.equal(
    Parser1688.extractOfferIdFromElement({
      getAttribute(name) {
        return name === "data-renderkey" ? "1_0_normal_b2b-222082814279275a2c_1043791954056" : null;
      },
    }),
    "1043791954056"
  );
  assert.equal(
    Parser1688.validated1688DetailUrl("http://itemcdn.tmall.com/1688offer/desc_123"),
    "https://itemcdn.tmall.com/1688offer/desc_123"
  );
  assert.equal(Parser1688.validated1688DetailUrl("https://evil.example/desc"), "");
  assert.equal(Parser1688.validated1688DetailUrl("https://user:pass@desc.alicdn.com/x"), "");

  assert.equal(Parser1688.has1688SignedInBuyer('<script>{"buyerModel":{"userId":123456}}</script>'), true);
  assert.equal(Parser1688.has1688SignedInBuyer('<script>{"buyerModel":{"lastLoginId":"old"},"sellerModel":{"userId":99}}</script>'), false);
  assert.equal(Parser1688.has1688SignedInBuyer('<script>{"buyerModel":{"userId":0}}</script>'), false);

  assert.equal(Parser1688.hasValid1688DetailPayload('var offer_details={"content":"<p><img src=\\"a.jpg\\"/></p>"};'), true);
  assert.equal(Parser1688.hasValid1688DetailPayload("<p>detail</p>"), true);
  assert.equal(Parser1688.hasValid1688DetailPayload('{"ok":false}'), false);

  const mockHtml = `
    <html><head><title>不锈钢厨房剪刀 - 阿里巴巴</title></head><body>
    <script>
      window.__INIT_DATA = {
        "buyerModel": {"userId": 88888},
        "gallery": {"fields": {"subject": "强力不锈钢厨房剪刀", "mainImage": ["//cbu01.alicdn.com/img/a.jpg", "https://cbu01.alicdn.com/img/b.jpg"]}},
        "description": {"fields": {"detailUrl": "https://desc.alicdn.com/i4/detail.js"}},
        "CpvEnhance": {"normalCpv": [{"name": "材质", "value": "304不锈钢"}, {"name": "产地", "value": "阳江"}]},
        "pieceWeightScale": {"pieceWeightScaleInfo": [{"skuId": "1001", "weight": 260, "length": 25, "width": 10, "height": 2}]},
        "dataJson": {
          "offerBaseInfo": {"offerId": 812345678901},
          "skuModel": {
            "skuProps": [{"prop": "颜色", "value": [{"name": "银色"}, {"name": "黑色"}]}],
            "skuInfoMap": {
              "银色": {"skuId": "1001", "price": "9.8", "discountPrice": "8.5", "canBookCount": 500},
              "黑色": {"skuId": "1002", "price": "10.5", "canBookCount": 300}
            }
          }
        }
      };
    </script></body></html>
  `;
  const preview = Parser1688.extract1688ContextPreview(
    mockHtml,
    "https://detail.1688.com/offer/812345678901.html?spm=xyz",
    "fallback"
  );
  assert.equal(preview.offerId, "812345678901");
  assert.equal(preview.title, "强力不锈钢厨房剪刀");
  assert.equal(preview.price, "8.5");
  assert.equal(preview.skuCount, 2);
  assert.equal(preview.attributeCount, 2);
  assert.equal(preview.weightKg, "0.26");
  assert.equal(preview.dimensionsText, "25×10×2 cm");
  assert.equal(preview.mainImages[0], "https://cbu01.alicdn.com/img/a.jpg");
  assert.equal(preview.detailUrl, "https://desc.alicdn.com/i4/detail.js");
  assert.equal(preview.signedInBuyer, true);

  assert.equal(
    Parser1688.detect1688PageIssue({
      url: "https://detail.1688.com/offer/812345678901.html",
      expectedUrl: "https://detail.1688.com/offer/812345678901.html",
      html: mockHtml,
      title: "不锈钢厨房剪刀 - 阿里巴巴",
    }),
    ""
  );
  assert.equal(
    Parser1688.detect1688PageIssue({
      url: "https://detail.1688.com/offer/812345678901.html",
      expectedUrl: "https://detail.1688.com/offer/812345678901.html",
      html: "<html><body>no buyer</body></html>",
    }),
    "LOGIN"
  );
  assert.equal(
    Parser1688.detect1688PageIssue({
      url: "https://detail.1688.com/offer/812345678901.html/_____tmd_____/punish",
      expectedUrl: "https://detail.1688.com/offer/812345678901.html",
      html: mockHtml,
    }),
    "CAPTCHA"
  );
  assert.equal(
    Parser1688.build1688TitleSearchUrl("厨房剪刀"),
    "https://s.1688.com/selloffer/offer_search.htm?keywords=%E5%8E%A8%E6%88%BF%E5%89%AA%E5%88%80&charset=utf8"
  );
  assert.equal(
    Parser1688.build1688ImageSearchUrl("https://ir.ozone.ru/s3/multimedia-1/wc1000/111.jpg"),
    "https://air.1688.com/kapp/1688-search/pc-image-search/?tab=imageSearch",
    "1688 图搜直接打开新版 pc-image-search 落地页，不再拼接 1688 服务端无法访问的 Ozon 外链 imageAddress"
  );
  assert.equal(
    Parser1688.build1688ImageSearchResultUrl("1511508908242731287"),
    "https://air.1688.com/kapp/1688-search/pc-image-search/?tab=imageSearch&imageId=1511508908242731287&imageIdList=1511508908242731287"
  );
  assert.equal(
    Parser1688.build1688ImageSearchResultUrl("1511508908242731287", "https://pre-air.1688.com/kapp/1688-search/pc-image-search/?tab=imageSearch"),
    "https://pre-air.1688.com/kapp/1688-search/pc-image-search/?tab=imageSearch&imageId=1511508908242731287&imageIdList=1511508908242731287"
  );
  assert.equal(Parser1688.build1688ImageSearchResultUrl("bad id / xss"), "");
  assert.equal(
    Parser1688.is1688ImageSearchPage("https://air.1688.com/kapp/1688-search/pc-image-search/"),
    true
  );
  assert.equal(
    Parser1688.is1688ImageSearchPage("https://air.1688.com/kapp/1688-search/pc-image-search/?tab=imageSearch&imageId=1511508908242731287"),
    true
  );
  assert.equal(
    Parser1688.is1688ImageSearchPage("https://s.1688.com/youyuan/index.htm?tab=imageSearch"),
    true
  );
  assert.equal(
    Parser1688.is1688ImageSearchPage("https://s.1688.com/selloffer/offer_search.htm?keywords=test"),
    false
  );
  assert.equal(
    Parser1688.has1688ImageSearchResultId("https://air.1688.com/kapp/1688-search/pc-image-search/?tab=imageSearch"),
    false
  );
  assert.equal(
    Parser1688.has1688ImageSearchResultId("https://air.1688.com/kapp/1688-search/pc-image-search/?tab=imageSearch&imageId=1511508908242731287"),
    true
  );

  const rankedInputs = Parser1688.rankImageSearchFileInputs([
    { id: "disabled", disabled: true, accept: "image/*", contextText: "上传图片" },
    { id: "feedback", disabled: false, accept: "image/*", contextText: "意见反馈 上传截图" },
    { id: "header", disabled: false, accept: "image/jpeg,image/png", contextText: "以图搜款", visibleContainer: true },
    { id: "img-search-upload", disabled: false, accept: ".jpg,.jpeg,.png,.bmp,.webp", attrText: "img-search-upload image-file-reader-wrapper", multiple: true, contextText: "以图搜款", visibleContainer: true },
    { id: "main-tile", disabled: false, accept: "image/*", multiple: true, contextText: "上传图片 (0/6) 上传图片（多选）", visibleContainer: true },
  ]);
  assert.deepEqual(
    rankedInputs.map((x) => x.id),
    ["img-search-upload", "main-tile", "header"]
  );
});

test("Ozon 单价/优惠噪声过滤、数字解析与 webPrice 区块普通价/卡价分离", () => {
  // 跳过每 100 克/每件单价（截图真实格式：15,76 ¥/100 克、18,90 ¥/100 克）
  const teaVariants = Parser.parsePricesFromText(
    "150 15,76\u2009¥/100 克 240 18,90\u2009¥/100 克 245 14,96\u2009¥/100 克 23,64\u2009¥"
  );
  assert.equal(teaVariants.price, 23.64);
  assert.equal(teaVariants.currency, "CNY");
  assert.deepEqual(teaVariants.matches.map((m) => m.value), [23.64]);

  assert.equal(Parser.parsePricesFromText("120 ₽/шт 450 ₽/кг 120 ₽ за 100 г 每100克 15,76 ¥").price, null);
  assert.equal(Parser.parsePricesFromText("−200 ₽ 优惠券 10 ¥ 满 100 ¥ 减 10 ¥ Скидка 300 ₽ 89,50 ¥").price, 89.5);

  // parseNumber 不拼接后续数字，并兼容欧式千位点 + 逗号小数
  assert.equal(Parser.parseNumber("13,27 ¥ за 1 шт"), 13.27);
  assert.equal(Parser.parseNumber("1.608,17 ¥"), 1608.17);
  assert.equal(Parser.parseNumber("1,608.17"), 1608.17);
  assert.equal(Parser.parseNumber("0,350 кг"), 0.35);
  assert.equal(Parser.parseNumber("3,219"), 3219);

  // DOM webPrice 区块：同时含卡价 + 普通价 + 划线原价 + 单价
  const dual = Parser.parseWebPriceBlock(
    "13,27 ¥ с Ozon Картой 14,15 ¥ без Ozon Карты 16,56 ¥ 9,43 ¥/100 г",
    [16.56]
  );
  assert.equal(dual.price, 14.15);
  assert.equal(dual.regularPrice, 14.15);
  assert.equal(dual.cardPrice, 13.27);
  assert.equal(dual.originalPrice, 16.56);
  assert.equal(dual.currency, "CNY");

  // 仅单一普通价 + 每 100 克单价（对应截图 6580721028）
  const single = Parser.parseWebPriceBlock("23,64 ¥ 15,76 ¥/100 克", []);
  assert.equal(single.price, 23.64);
  assert.equal(single.regularPrice, 23.64);
  assert.equal(single.cardPrice, null);
  assert.equal(single.originalPrice, null);

  // 仅 Ozon 卡价时回退展示卡价
  const cardOnly = Parser.parseWebPriceBlock("19,90 ¥ 使用 Ozon 卡", []);
  assert.equal(cardOnly.price, 19.9);
  assert.equal(cardOnly.regularPrice, null);
  assert.equal(cardOnly.cardPrice, 19.9);
});

test("Ozon 详情页严格 widget 隔离、无评论识别、懒加载分片保留与规格重量提取", () => {
  const dec6 = new Date(2026, 11, 6);

  // 1. 首屏包：辅助 webPricePerUnit 排在前面、marketing 含 "明天/express"、店铺评分 4.6、评论画廊与 "没有评论"
  const initialDetail = Parser.parseDetailWidgetStates(
    {
      "webProductHeading-1": JSON.stringify({ title: "散叶茶 红 150 克 1个" }),
      "webPricePerUnit-1": JSON.stringify({ price: "15,76 ¥/100 克" }),
      "webPriceHistory-1": JSON.stringify({ price: "18,90 ¥" }),
      "webPrice-1": JSON.stringify({ cardPrice: "21,50 ¥", price: "23,64 ¥", originalPrice: "37,50 ¥" }),
      "webSingleProductScore-1": JSON.stringify({ text: "没有评论" }),
      "webSellerScore-1": JSON.stringify({ totalScore: 4.8, reviewsCount: 17 }),
      "webMarketingBanner-1": JSON.stringify({ text: "明日恢复原价", icon: "ic_m_express" }),
      "webStickyProducts-1": JSON.stringify({ text: "明天达 Ozon 仓库 4.8 ★ 17 评价" }),
      "webReviewGallery-1": JSON.stringify({ images: [{ src: "https://ir.ozone.ru/s3/multimedia-1/wc500/review999.jpg" }] }),
      "webGallery-1": JSON.stringify({
        images: [
          { src: "https://ir.ozone.ru/s3/multimedia-1/wc500/main1.jpg" },
          { src: "https://ir.ozone.ru/s3/multimedia-1/wc500/vid.jpg", isVideo: true },
        ],
      }),
      "webShortCharacteristics-1": JSON.stringify({
        characteristics: [{ name: "类型", value: "散叶茶" }],
      }),
      "webAspects-1": JSON.stringify({
        aspects: [
          {
            description: "商品重量，克",
            variants: [
              { active: true, data: { title: "150" } },
              { active: false, data: { title: "245" } },
            ],
          },
        ],
      }),
    },
    { sku: "6580721028", url: "https://www.ozon.ru/product/chay-6580721028/", nowDate: dec6 }
  );
  assert.ok(initialDetail);
  assert.equal(initialDetail.price, 23.64);
  assert.equal(initialDetail.regularPrice, 23.64);
  assert.equal(initialDetail.cardPrice, 21.5);
  assert.equal(initialDetail.originalPrice, 37.5);
  assert.equal(initialDetail.noReviews, true);
  assert.equal(initialDetail.reviewsCount, 0);
  assert.equal(initialDetail.rating, null);
  assert.equal(initialDetail.origin, "unknown", "不应被 marketing / webSticky 的明天/express 误判为俄区本土");
  assert.equal(initialDetail.deliveryDays, null);
  assert.equal(initialDetail.weight_kg, "0.15", "应从选中规格提取重量");
  assert.deepEqual(initialDetail.images, ["https://ir.ozone.ru/s3/multimedia-1/wc1000/main1.jpg"]);

  // 2. 懒加载分片（无 title/price/images）：不得被 return null 丢弃，且能识别 rich text 卖家与跨境配送
  const lazyChunk = Parser.parseDetailWidgetStates(
    {
      "webCurrentSeller-2": JSON.stringify({
        title: "商店",
        cells: [{ link: "/seller/pianan-12345/", title: { textRs: [{ type: "text", content: "pianan" }] } }],
      }),
      "webDelivery-2": JSON.stringify({
        icon: "ic_m_express",
        text: "从12月30日开始 | 跨境配送条件 | 商品支持 7-14 天退货",
      }),
      "webCharacteristics-2": JSON.stringify({
        characteristics: [{ name: "Вес", value: "250 г" }, { name: "Длина", value: "180 мм" }],
      }),
    },
    { sku: "6580721028", nowDate: dec6 }
  );
  assert.ok(lazyChunk);
  assert.equal(lazyChunk.currency, "", "无价格分片不得默认写入 RUB");
  assert.equal(lazyChunk.sellerName, "pianan");
  assert.equal(lazyChunk.origin, "china_global");
  assert.equal(lazyChunk.deliveryDays, 24);
  assert.equal(lazyChunk.weight_kg, "0.25");
  assert.equal(lazyChunk.dimensions.length_cm, "18");

  const merged = Parser.mergeProductData(initialDetail, lazyChunk);
  assert.equal(merged.currency, "CNY");
  assert.equal(merged.price, 23.64);
  assert.equal(merged.cardPrice, 21.5);
  assert.equal(merged.sellerName, "pianan");
  assert.equal(merged.origin, "china_global");
  assert.equal(merged.deliveryDays, 24);
  assert.equal(merged.weight_kg, "0.25", "完整参数表重量覆盖规格重量");
  assert.equal(merged.noReviews, true);
  assert.equal(merged.rating, null);
  assert.equal(merged.reviewsCount, 0);
});

test("西里尔词边界、发货地抗污染、API 路由校验与跨币种合并安全", () => {
  const dec6 = new Date(2026, 11, 6);

  // 西里尔单位与评分/广告边界（修复 JS \\b 不支持西里尔字母缺陷）
  assert.equal(Parser.parseWeightToKg("Вес", "25 г"), "0.025");
  assert.equal(Parser.parseWeightToKg("Вес", "2 кг"), "2");
  assert.equal(Parser.parseDimensionToCm("Длина", "250 мм"), "25");
  assert.equal(Parser.parseDimensionToCm("Длина", "2 м"), "200");
  assert.equal(Parser.parseRating("Вес 4.2 г"), null);
  assert.equal(Parser.parseRating("Длина 4.2 м"), null);

  // 发货日期锚点优先于零散相对词与退货天数，并跳过俄文非月份词
  assert.equal(Parser.parseDeliveryDays("从12月30日起发货 | 明日恢复原价", dec6), 24);
  assert.equal(Parser.parseDeliveryDays("商品支持 7-14 天退货 从12月30日起发货", dec6), 24);
  assert.equal(Parser.parseDeliveryDays("商品支持 7-14 天退货", dec6), null);
  assert.equal(Parser.parseDeliveryDays("15 шт, 18 декабря", new Date(2026, 11, 5)), 13);

  // 列表项标题含 "Чай из Китая" 不得污染本土仓发货地，俄文 "Реклама" 正常识别为广告
  const localTea = Parser.parseTileItem(
    {
      action: { link: "/product/chay-iz-kitaya-99887766/" },
      mainState: [
        { type: "priceV2", priceV2: { price: [{ text: "450 ₽" }] } },
        { type: "textAtom", id: "name", textAtom: { text: "Чай из Китая Bone China 150 г" } },
      ],
      bottomButtons: [{ text: "Завтра, со склада в России" }],
      badges: [{ text: "Реклама" }],
    },
    { nowDate: dec6 }
  );
  assert.equal(localTea.origin, "local_ru");
  assert.equal(localTea.deliveryDays, 1);
  assert.equal(localTea.isAd, true);

  // API URL 所属详情 SKU 提取与非商品弹窗隔离
  assert.deepEqual(
    Parser.extractDetailRouteFromApiUrl(
      "https://www.ozon.ru/api/entrypoint-api.bx/page/json/v2?url=%2Fproduct%2Fchay-6580721028%2F%3Flayout_container%3DpdpPage2column"
    ),
    { isDetail: true, sku: "6580721028", innerPath: "/product/chay-6580721028/" }
  );
  assert.equal(
    Parser.extractDetailRouteFromApiUrl(
      "https://www.ozon.ru/api/entrypoint-api.bx/page/json/v2?url=%2Fmodal%2FselectLanguageCurrency%2F"
    ).isDetail,
    false
  );
  assert.equal(
    Parser.extractDetailRouteFromApiUrl(
      "https://www.ozon.ru/api/entrypoint-api.bx/page/json/v2?url=%2Fsearch%2F%3Ftext%3Dtea"
    ).isDetail,
    false
  );

  // 跨币种合并不残留旧 originalPrice，显式跨境覆盖误判本土且不继承旧 1 天时效
  const mergedCross = Parser.mergeProductData(
    {
      sku: "1",
      source: "dom_detail",
      price: 1000,
      originalPrice: 1500,
      currency: "RUB",
      origin: "local_ru",
      originLabel: "俄区本土",
      originReason: "预计 1 天(本土)",
      deliveryDays: 1,
    },
    {
      sku: "1",
      source: "detail_api",
      price: 80,
      regularPrice: 80,
      cardPrice: null,
      originalPrice: null,
      currency: "CNY",
      origin: "china_global",
      originLabel: "中国馆/海外",
      originReason: "海外发货",
      deliveryDays: null,
    }
  );
  assert.equal(mergedCross.currency, "CNY");
  assert.equal(mergedCross.price, 80);
  assert.equal(mergedCross.originalPrice, null);
  assert.equal(mergedCross.origin, "china_global");
  assert.equal(mergedCross.deliveryDays, null);

  // 同为 dom_detail 刷新时新价格覆盖旧价格
  const refreshedDom = Parser.mergeProductData(
    { sku: "2", source: "dom_detail", price: 23.64, regularPrice: 23.64, currency: "CNY", origin: "unknown" },
    { sku: "2", source: "dom_detail", price: 36.65, regularPrice: 36.65, currency: "CNY", origin: "china_global", originLabel: "中国馆/海外", originReason: "海外发货", deliveryDays: 24 }
  );
  assert.equal(refreshedDom.price, 36.65);
  assert.equal(refreshedDom.origin, "china_global");
  assert.equal(refreshedDom.deliveryDays, 24);
});

test("Ozon 详情页 webBestSeller 跟卖数、最低跟卖价、新版 webCurrentSeller 店铺名与 SSR data-state 前缀解析", () => {
  // 1. 模拟真实 Ozon SSR DOM：<div id="state-webBestSeller-..." data-state="..."> 与 state-webCurrentSeller-...
  const bestSellerStateJson = JSON.stringify({
    textRs: [
      { type: "textGray", content: "来自其他卖家" },
      { type: "newLine" },
      { type: "textMediumBold", content: "从 560,73\u2009¥" },
    ],
    count: "6",
    modalLink: "/modal/otherOffersFromSellers?product_id=3634042463&sort=price",
    params: { mode: "cheaperOrFasterWithModal", popoverPlacement: "top", popoverText: "" },
  });
  const currentSellerStateJson = JSON.stringify({
    header: { title: { text: "商店" } },
    sellerCell: {
      centerBlock: {
        title: { text: "Электронная оптовая..." },
        subtitle: { text: "转到" },
      },
      common: {
        action: { link: "https://www.ozon.ru/seller/elektronnaya-optovaya-torgovlya-3143507/" },
      },
    },
  });

  const mockDoc = {
    querySelectorAll(selector) {
      if (selector === 'script[id^="state-"]') return [];
      if (selector === "[data-state]") {
        return [
          {
            id: "state-webBestSeller-4993840-default-1",
            getAttribute(name) {
              if (name === "id") return this.id;
              if (name === "data-state") return bestSellerStateJson;
              return null;
            },
          },
          {
            id: "state-webCurrentSeller-7772769-default-1",
            getAttribute(name) {
              if (name === "id") return this.id;
              if (name === "data-state") return currentSellerStateJson;
              return null;
            },
          },
        ];
      }
      return [];
    },
  };

  const ssrStates = Parser.extractSsrWidgetStates(mockDoc);
  assert.ok("webBestSeller-4993840-default-1" in ssrStates, "data-state 应剥离 state- 前缀");
  assert.ok("webCurrentSeller-7772769-default-1" in ssrStates);

  const detail = Parser.parseDetailWidgetStates(ssrStates, {
    sku: "3634042463",
    url: "https://www.ozon.ru/product/3634042463/",
  });
  assert.ok(detail);
  assert.equal(detail.sellerName, "Электронная оптовая...");
  assert.equal(detail.otherSellersCount, 6);
  assert.equal(detail.otherSellersMinPrice, 560.73);
  assert.equal(detail.otherSellersCurrency, "CNY");
  assert.equal(detail.otherSellersHasCheaper, false, "主坑位「来自其他卖家」不得误判为有更低价");

  // 2. 非主坑位：「更便宜还是更快」
  const cheaperDetail = Parser.parseDetailWidgetStates(
    {
      "webBestSeller-4993840-default-1": JSON.stringify({
        textRs: [
          { type: "textGray", content: "更便宜还是更快" },
          { type: "newLine" },
          { type: "textMediumBold", content: "从 544,63\u2009¥" },
        ],
        count: "5",
        modalLink: "/modal/otherOffersFromSellers?product_id=4432073576&sort=price",
      }),
    },
    { sku: "4432073576", url: "https://www.ozon.ru/product/4432073576/" }
  );
  assert.equal(cheaperDetail.otherSellersCount, 5);
  assert.equal(cheaperDetail.otherSellersMinPrice, 544.63);
  assert.equal(cheaperDetail.otherSellersCurrency, "CNY");
  assert.equal(cheaperDetail.otherSellersHasCheaper, true);

  // 3. 防误判：非跟卖含义的 webBestSeller 不得输出跟卖数
  const unrelatedBest = Parser.extractOtherSellersFromState(
    { title: "Бестселлер #1", count: "1" },
    { requireMarker: true }
  );
  assert.equal(unrelatedBest.count, null);

  // 4. DOM 文本兜底解析（多行/单行、中文/俄文、旧后缀格式）
  assert.deepEqual(
    Parser.extractOtherSellersFromText("来自其他卖家\n从 560,73\u2009¥\n6", { requireMarker: true }),
    { count: 6, minPrice: 560.73, minPriceCurrency: "CNY", hasCheaperOrFaster: false }
  );
  assert.deepEqual(
    Parser.extractOtherSellersFromText("更便宜还是更快\n从 544,63\u2009¥\n5", { requireMarker: true }),
    { count: 5, minPrice: 544.63, minPriceCurrency: "CNY", hasCheaperOrFaster: true }
  );
  assert.deepEqual(
    Parser.extractOtherSellersFromText("来自其他卖家 从 560,73 ¥ 6", { requireMarker: true }),
    { count: 6, minPrice: 560.73, minPriceCurrency: "CNY", hasCheaperOrFaster: false }
  );
  assert.deepEqual(
    Parser.extractOtherSellersFromText("От других продавцов\nот 5 490 ₽\n12", { requireMarker: true }),
    { count: 12, minPrice: 5490, minPriceCurrency: "RUB", hasCheaperOrFaster: false }
  );
  assert.deepEqual(
    Parser.extractOtherSellersFromText("Есть дешевле\nот 4 990 ₽\n3", { requireMarker: true }),
    { count: 3, minPrice: 4990, minPriceCurrency: "RUB", hasCheaperOrFaster: true }
  );
  assert.equal(
    Parser.extractOtherSellersFromText("Есть дешевле: 7 продавцов", { requireMarker: false }).count,
    7
  );

  // 5. mergeProductData 与 buildFavoriteRecord 保留跟卖数与最低跟卖价
  const merged = Parser.mergeProductData(detail, {
    sku: "3634042463",
    source: "dom_detail",
    sellerName: "",
    otherSellersCount: null,
    otherSellersMinPrice: null,
    otherSellersCurrency: "",
    otherSellersHasCheaper: false,
  });
  assert.equal(merged.sellerName, "Электронная оптовая...");
  assert.equal(merged.otherSellersCount, 6);
  assert.equal(merged.otherSellersMinPrice, 560.73);
  const fav = Parser.buildFavoriteRecord(merged);
  assert.equal(fav.otherSellersCount, 6);
  assert.equal(fav.otherSellersMinPrice, 560.73);
  assert.equal(fav.otherSellersCurrency, "CNY");
});

test("评论数仅以已确认的值参与筛选，评分小数不拼入三位评论数", () => {
  assert.equal(Parser.parseReviewsCount("4.8 123 отзыва"), 123);
  assert.equal(Parser.parseReviewsCount("4,8 123 456 отзывов"), 123456);
  assert.equal(Parser.parseReviewsCount("4.8 100 条评价"), 100);
  for (const text of ["暂无评论", "Нет отзывов", "0 条评价"]) {
    assert.equal(Parser.parseReviewsCount(text), 0);
    const tile = Parser.parseTileItem({ sku: 123456, labels: [{ text }] });
    assert.equal(tile.reviewsCount, 0);
    assert.equal(Filters.evaluateProduct(tile, { maxReviews: "0" }).matched, true);
  }
  assert.equal(Parser.parseReviewsCount("店铺新品"), null);
  for (const value of [null, undefined, ""]) {
    const result = Filters.evaluateProduct({ reviewsCount: value }, { maxReviews: 50 });
    assert.deepEqual(result.reasons, ["评论数未知"]);
  }
  assert.equal(Filters.evaluateProduct({}, {}).matched, true);
  assert.equal(Filters.hasActiveFilters({ maxReviews: 0 }), true);
});

test("降价比例按可比原价计算，边界按实际降幅判断", () => {
  assert.equal(Filters.hasActiveFilters({ minDiscount: 30 }), true);
  assert.equal(Filters.evaluateProduct({ price: 7, originalPrice: 10 }, { minDiscount: 30 }).matched, true);
  assert.equal(Filters.evaluateProduct({ price: 7.01, originalPrice: 10 }, { minDiscount: 30 }).matched, false);
  for (const originalPrice of [null, 0, 9, 10]) {
    assert.equal(Filters.evaluateProduct({ price: 10, originalPrice }, { minDiscount: 1 }).matched, false);
  }
  assert.equal(Filters.evaluateProduct({ price: 10 }, { minDiscount: 0 }).matched, true);
});

test("原生筛选只改用户指定字段，保留动态配送、品牌、类目、海外范围及分页状态", () => {
  const url = "https://www.ozon.ru/search/?text=lamp&from_global=true&delivery=99&brand=1&brand=2&category=14500&page=3";
  assert.equal(Filters.buildOzonNativeFilterUrl(url, Filters.parseOzonNativeFiltersFromUrl(url)), url);
  const next = new URL(Filters.buildOzonNativeFilterUrl(url, { sorting: "price", minRating: "4.9", origin: "local_ru" }));
  assert.equal(next.searchParams.get("is_high_rating"), null);
  assert.equal(next.searchParams.get("delivery"), "99");
  assert.deepEqual(next.searchParams.getAll("brand"), ["1", "2"]);
  assert.equal(next.searchParams.get("category"), "14500");
  assert.equal(next.searchParams.get("from_global"), "true");
  assert.equal(next.searchParams.has("page"), false);
});
