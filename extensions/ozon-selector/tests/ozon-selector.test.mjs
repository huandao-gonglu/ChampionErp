import test from "node:test";
import assert from "node:assert/strict";
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
const Parser = require("../src/ozon-parser.js");
const Filters = require("../src/filters.js");

test("解析俄语卢布价格、评分与评论数", () => {
  assert.deepEqual(
    Parser.parseRubPricesFromText("1\u00a0590 ₽  2\u202f490 ₽"),
    [1590, 2490]
  );
  assert.equal(Parser.parseRating("4,8 ★ 1 245 отзывов"), 4.8);
  assert.equal(Parser.parseReviewsCount("4,8 ★ 1 245 отзывов"), 1245);
  assert.equal(Parser.parseReviewsCount("2,5K отзывов"), 2500);
  assert.equal(Parser.parseReviewsCount("1 отзыв"), 1);
});

test("解析俄语送达日期并识别跨年日期", () => {
  const dec4 = new Date(2026, 11, 4); // 2026-12-04
  assert.equal(Parser.parseDeliveryDays("Завтра, склад Ozon", dec4), 1);
  assert.equal(Parser.parseDeliveryDays("Послезавтра", dec4), 2);
  assert.equal(Parser.parseDeliveryDays("18 декабря", dec4), 14);
  assert.equal(Parser.parseDeliveryDays("10 января", dec4), 37);
  assert.equal(Parser.parseDeliveryDays("Доставка 12-16 дней", dec4), 14);
});

test("发货地分类：中国馆/海外 vs 俄区本土 vs 未知", () => {
  const dec4 = new Date(2026, 11, 4);
  const chinaExplicit = Parser.classifyOrigin("Доставка из-за рубежа · 20 декабря", { nowDate: dec4 });
  assert.equal(chinaExplicit.origin, "china_global");
  assert.equal(chinaExplicit.deliveryDays, 16);

  const chinaDuty = Parser.classifyOrigin("Пошлина 0 ₽ · Из Китая", { nowDate: dec4 });
  assert.equal(chinaDuty.origin, "china_global");

  const localTomorrow = Parser.classifyOrigin("Завтра · Со склада Ozon", { nowDate: dec4 });
  assert.equal(localTomorrow.origin, "local_ru");
  assert.equal(localTomorrow.deliveryDays, 1);

  const inferredChina = Parser.classifyOrigin("Доставка 22 декабря", { nowDate: dec4 });
  assert.equal(inferredChina.origin, "china_global");
  assert.equal(inferredChina.deliveryDays, 18);
});

test("解析 Ozon 列表页 composer-api searchResultsV2 JSON 并升级高清图", () => {
  const widgetStates = {
    "searchResultsV2-252189-default-1": JSON.stringify({
      items: [
        {
          action: { link: "/product/umnye-chasy-sport-145678901/?advert=abc123&from_sku=1" },
          mainState: [
            {
              type: "priceV2",
              priceV2: {
                price: [{ text: "1 890 ₽" }, { text: "3 200 ₽" }],
              },
            },
            { type: "textAtom", id: "name", textAtom: { text: "Умные часы спортивные водонепроницаемые" } },
            {
              type: "labelList",
              labelList: {
                items: [{ title: "4.8" }, { title: "342 отзыва" }],
              },
            },
          ],
          tileImage: {
            items: [{ image: { link: "https://ir.ozone.ru/s3/multimedia-1-a/wc500/70012345.jpg" } }],
          },
          bottomButtons: [{ text: "Доставка из-за рубежа · 22 декабря" }],
        },
      ],
    }),
  };

  const parsedMap = Parser.parseCatalogWidgetStates(widgetStates, {
    origin: "https://www.ozon.ru",
    nowDate: new Date(2026, 11, 4),
  });
  const item = parsedMap.get("145678901");
  assert.ok(item);
  assert.equal(item.url, "https://www.ozon.ru/product/umnye-chasy-sport-145678901/");
  assert.equal(item.priceRub, 1890);
  assert.equal(item.originalPriceRub, 3200);
  assert.equal(item.rating, 4.8);
  assert.equal(item.reviewsCount, 342);
  assert.equal(item.origin, "china_global");
  assert.equal(item.isAd, true);
  assert.equal(item.mainImage, "https://ir.ozone.ru/s3/multimedia-1-a/wc1000/70012345.jpg");
});

test("解析 Ozon 详情页 widgetStates：多图、重量克转千克、毫米转厘米、卖家与跟卖数", () => {
  const widgetStates = {
    "webProductHeading-1": JSON.stringify({ title: "Органайзер настольный складной" }),
    "webPrice-1": JSON.stringify({ cardPrice: "1 250 ₽", price: "1 400 ₽", originalPrice: "2 100 ₽" }),
    "webGallery-1": JSON.stringify({
      images: [
        { src: "https://ir.ozone.ru/s3/multimedia-1/wc500/111.jpg" },
        { src: "https://ir.ozone.ru/s3/multimedia-1/wc500/222.jpg" },
      ],
    }),
    "webCharacteristics-1": JSON.stringify({
      characteristics: [
        {
          short: [
            { name: "Бренд", values: [{ text: "HomeFlex" }] },
            { name: "Материал", values: [{ text: "ABS пластик" }] },
            { name: "Вес товара, г", values: [{ text: "350" }] },
            { name: "Размеры, мм", values: [{ text: "220 x 140 x 85" }] },
          ],
        },
      ],
    }),
    "webCurrentSeller-1": JSON.stringify({ name: "Shenzhen Global Store", country: "China" }),
    "webOtherOffers-1": JSON.stringify({ title: "Есть ещё у 4 продавцов" }),
    "webDelivery-1": JSON.stringify({ isGlobal: true, text: "Доставка из Китая" }),
  };

  const detail = Parser.parseDetailWidgetStates(widgetStates, {
    sku: "987654321",
    url: "https://www.ozon.ru/product/organayzer-987654321/?at=xyz",
  });
  assert.ok(detail);
  assert.equal(detail.title, "Органайзер настольный складной");
  assert.equal(detail.priceRub, 1250);
  assert.equal(detail.brand, "HomeFlex");
  assert.equal(detail.material, "ABS пластик");
  assert.equal(detail.weight_kg, "0.35");
  assert.deepEqual(detail.dimensions, { length_cm: "22", width_cm: "14", height_cm: "8.5" });
  assert.equal(detail.otherSellersCount, 4);
  assert.equal(detail.origin, "china_global");
  assert.equal(detail.images.length, 2);
  assert.equal(detail.images[0], "https://ir.ozone.ru/s3/multimedia-1/wc1000/111.jpg");

  const snap = Parser.buildErpSnapshot(detail, 12.5);
  assert.equal(snap.platform, "ozon");
  assert.equal(snap.source_url, "https://www.ozon.ru/product/organayzer-987654321/");
  assert.equal(snap.attributes["折合人民币参考价"], "¥100.00");
  assert.equal(snap.attributes["跟卖/其他卖家数"], "4");
});

test("筛选引擎：中国馆 + 人民币价格区间 + 评分/评论/关键词 + 隐藏广告/已入库", () => {
  const product = {
    sku: "11223344",
    title: "Беспроводные наушники Bluetooth Pro",
    priceRub: 1250, // 按 12.5 汇率 = 100 CNY
    rating: 4.7,
    reviewsCount: 85,
    origin: "china_global",
    deliveryDays: 14,
    isAd: false,
  };

  const pass = Filters.evaluateProduct(
    product,
    {
      origin: "china_global",
      priceCurrency: "CNY",
      minPrice: "50",
      maxPrice: "150",
      minRating: "4.5",
      minReviews: "20",
      maxReviews: "200",
      maxDeliveryDays: "20",
      includeKeywords: "наушники",
      excludeKeywords: "apple, samsung",
      hideAds: true,
      hideImported: true,
    },
    { rubCnyRate: 12.5, importedSkus: new Set(["999999"]) }
  );
  assert.equal(pass.matched, true);

  const failOrigin = Filters.evaluateProduct(product, { origin: "local_ru" }, { rubCnyRate: 12.5 });
  assert.equal(failOrigin.matched, false);

  const failCny = Filters.evaluateProduct(
    product,
    { priceCurrency: "CNY", minPrice: "120" },
    { rubCnyRate: 12.5 }
  );
  assert.equal(failCny.matched, false);

  const failImported = Filters.evaluateProduct(
    product,
    { hideImported: true },
    { rubCnyRate: 12.5, importedSkus: new Set(["11223344"]) }
  );
  assert.equal(failImported.matched, false);
});

test("构造 Ozon 原生 URL 筛选参数（价格 CNY->RUB、from_global、is_high_rating）", () => {
  const nextUrl = Filters.buildOzonNativeFilterUrl(
    "https://www.ozon.ru/search/?text=lamp&page=3",
    {
      origin: "china_global",
      priceCurrency: "CNY",
      minPrice: "40",
      maxPrice: "120",
      minRating: "4.6",
    },
    12.5
  );
  const parsed = new URL(nextUrl);
  assert.equal(parsed.searchParams.get("text"), "lamp");
  assert.equal(parsed.searchParams.get("currency_price"), "500.000;1500.000");
  assert.equal(parsed.searchParams.get("from_global"), "true");
  assert.equal(parsed.searchParams.get("is_high_rating"), "t");
  assert.equal(parsed.searchParams.get("page"), null);

  assert.equal(
    Filters.buildChinaPavilionUrl("https://www.ozon.ru/category/dom-i-sad-14500/?page=2"),
    "https://www.ozon.ru/category/dom-i-sad-14500/?from_global=true"
  );
});
