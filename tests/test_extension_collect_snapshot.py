from __future__ import annotations

import io
import json
from email.message import Message
from pathlib import Path
from typing import Any

import pytest
import requests
from PIL import Image

from erp_web.context import AppContext, AppPaths, bind_context
from erp_web.db import ErpDatabase
from erp_web.facades import collect_facade
from erp_web.http_request import validate_request_metadata
from erp_web.schemas.requests import RequestValidationError, validate_request_payload
from erp_web.services import html_extract_service, image_service


def _build_temp_context(app_dir: Path) -> AppContext:
    paths = AppPaths.from_app_dir(app_dir)
    return AppContext(paths, ErpDatabase(paths.db_path))


def _headers(**items: str) -> Message:
    msg = Message()
    for key, value in items.items():
        msg[key.replace("_", "-")] = value
    return msg


class _DummyHandler:
    def __init__(self, *, command: str = "POST", path: str = "/api/collect-snapshot", headers: Message) -> None:
        self.command = command
        self.path = path
        self.headers = headers


def _sample_png_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), color=(22, 163, 74)).save(buf, format="PNG")
    return buf.getvalue()


class _FakeUrlResponse:
    def __init__(self, raw: bytes, content_type: str = "image/png") -> None:
        self._raw = raw
        self.headers = {"Content-Type": content_type}

    def read(self, _limit: int = -1) -> bytes:
        return self._raw

    def __enter__(self) -> "_FakeUrlResponse":
        return self

    def __exit__(self, *_args: Any) -> None:
        return None


def _build_1688_detail_html(
    *,
    offer_id: str = "812345678901",
    title: str = "强力304不锈钢厨房剪刀",
    price: str = "8.5",
    signed_in: bool = True,
    detail_url: str = "",
    main_images: list[str] | None = None,
    include_sku_image: bool = True,
) -> str:
    imgs = (
        ["https://cbu01.alicdn.com/img/main1.jpg", "https://cbu01.alicdn.com/img/main2.jpg"]
        if main_images is None
        else main_images
    )
    payload = {
        "buyerModel": {"userId": 42001} if signed_in else {"userId": None, "lastLoginId": "old_user"},
        "gallery": {"fields": {"subject": title, "mainImage": imgs}},
        "description": {"fields": {"detailUrl": detail_url}} if detail_url else {"fields": {}},
        "CpvEnhance": {
            "normalCpv": [
                {"name": "品牌", "value": "阳江精工"},
                {"name": "材质", "value": "304不锈钢"},
                {"name": "货号", "value": "YJ-2026"},
            ]
        },
        "pieceWeightScale": {
            "pieceWeightScaleInfo": [
                {"skuId": "1001", "weight": 260, "length": 25, "width": 10, "height": 2},
                {"skuId": "1002", "weight": 280, "length": 26, "width": 10, "height": 2},
            ]
        },
        "dataJson": {
            "offerBaseInfo": {"offerId": int(offer_id)},
            "skuModel": {
                "skuProps": [
                    {
                        "prop": "颜色",
                        "value": [
                            {"name": "银色", "imageUrl": "https://cbu01.alicdn.com/img/sku_silver.jpg"}
                            if include_sku_image
                            else {"name": "银色"},
                            {"name": "黑色"},
                        ],
                    }
                ],
                "skuInfoMap": {
                    "银色": {"skuId": "1001", "specId": "sp-1", "price": "9.8", "discountPrice": price, "canBookCount": 500},
                    "黑色": {"skuId": "1002", "specId": "sp-2", "price": "10.5", "canBookCount": 300},
                },
            },
        },
    }
    return f"<!doctype html><html><head><title>{title} - 阿里巴巴</title></head><body><script>window.__INIT_DATA = {json.dumps(payload, ensure_ascii=False)};</script></body></html>"


def test_loopback_chrome_extension_origin_is_allowed_strictly(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ERP_PUBLIC_URL", raising=False)
    monkeypatch.delenv("ERP_ALLOWED_ORIGINS", raising=False)
    monkeypatch.delenv("ERP_ALLOWED_HOSTS", raising=False)

    valid_ext = "chrome-extension://" + ("a" * 32)
    validate_request_metadata(
        _DummyHandler(
            headers=_headers(
                Host="127.0.0.1:5000",
                Origin=valid_ext,
                Sec_Fetch_Site="cross-site",
            )
        )
    )

    with pytest.raises(RequestValidationError) as bad_id:
        validate_request_metadata(
            _DummyHandler(
                headers=_headers(
                    Host="127.0.0.1:5000",
                    Origin="chrome-extension://not-a-valid-id",
                )
            )
        )
    assert bad_id.value.error_code == "UNTRUSTED_ORIGIN"

    monkeypatch.setenv("ERP_ALLOWED_HOSTS", "erp.example.com")
    with pytest.raises(RequestValidationError) as non_loopback:
        validate_request_metadata(
            _DummyHandler(
                headers=_headers(
                    Host="erp.example.com",
                    Origin=valid_ext,
                )
            )
        )
    assert non_loopback.value.error_code == "UNTRUSTED_ORIGIN"

    monkeypatch.setenv("ERP_ALLOWED_ORIGINS", valid_ext)
    validate_request_metadata(
        _DummyHandler(
            headers=_headers(
                Host="erp.example.com",
                Origin=valid_ext,
                Sec_Fetch_Site="cross-site",
            )
        )
    )


def test_collect_extension_snapshot_parses_1688_html_downloads_images_and_deduplicates(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    png_bytes = _sample_png_bytes()
    requested_urls: list[tuple[str, str]] = []

    def fake_urlopen(req: Any, timeout: int = 15, source: str = "") -> _FakeUrlResponse:
        requested_urls.append((req.full_url, str(req.get_header("Referer") or "")))
        return _FakeUrlResponse(png_bytes, "image/png")

    monkeypatch.setattr(image_service, "managed_urlopen", fake_urlopen)

    html = _build_1688_detail_html(
        offer_id="812345678901",
        title="强力304不锈钢厨房剪刀",
        price="8.5",
        detail_url="https://itemcdn.tmall.com/1688offer/desc_812345678901",
    )
    detail_html = 'var offer_details={"content":"<p><img src=\\"https://cbu01.alicdn.com/img/detail1.jpg\\"/></p>"};'

    ctx = _build_temp_context(tmp_path)
    try:
        with bind_context(ctx):
            payload = validate_request_payload(
                {
                    "source_url": "https://detail.1688.com/offer/812345678901.html?spm=a261y.7663282&sk=consign",
                    "final_url": "https://detail.1688.com/offer/812345678901.html?spm=a261y.7663282&sk=consign",
                    "platform": "1688",
                    "title": "强力304不锈钢厨房剪刀 - 阿里巴巴",
                    "html": html,
                    "detail_html": detail_html,
                },
                endpoint="/api/collect-snapshot",
            )
            result, status = collect_facade.collect_snapshot_payload(payload)
            assert status == 200
            assert result["ok"] is True
            assert result["partial"] is False
            assert result["already_existed"] is False
            assert result["source_platform"] == "1688"
            assert result["offer_id"] == "812345678901"
            assert result["source_url"] == "https://detail.1688.com/offer/812345678901.html"
            assert result["sku_count"] == 2
            # 2 张主图 + 1 张详情图 + 1 张 SKU 规格图
            assert result["image_count"] == 4
            assert result["downloaded_image_count"] == 4
            assert all(referer == "https://detail.1688.com/" for _, referer in requested_urls)

            product_id = result["product_id"]
            saved = ctx.products.load_product_from_index(product_id, "")
            assert saved["source"]["source_platform"] == "1688"
            assert saved["source"]["title"] == "强力304不锈钢厨房剪刀"
            assert saved["source"]["price"] == "8.5"
            assert saved["source"]["currency"] == "CNY"
            assert saved["source"]["brand"] == "阳江精工"
            assert saved["source"]["material"] == "304不锈钢"
            assert saved["source"]["weight_kg"] == "0.26"
            assert saved["source"]["dimensions"] == {"length_cm": "", "width_cm": "", "height_cm": ""}
            assert len(saved["sku_items"]) == 2
            assert saved["sku_items"][0]["package_dimensions"] == {"length_cm": "25", "width_cm": "10", "height_cm": "2", "weight_kg": "0.26"}
            assert saved["sku_items"][0]["package_estimates"]["length_cm"]["origin"] == "supplier"
            assert all(item["status"] == "ready" for item in saved["source"]["image_pool"])
            assert all(item["origin"] == "extension" for item in saved["source"]["image_pool"])

            # 同一 Offer ID 携带不同查询参数或页面入口再次采集，应去重更新而非新建第二条
            updated_html = _build_1688_detail_html(
                offer_id="812345678901",
                title="强力304不锈钢厨房剪刀（升级款）",
                price="7.9",
            )
            second_result, second_status = collect_facade.collect_snapshot_payload(
                validate_request_payload(
                    {
                        "source_url": "https://m.1688.com/offer/812345678901.html?cosite=track",
                        "html": updated_html,
                    },
                    endpoint="/api/collect-snapshot",
                )
            )
            assert second_status == 200
            assert second_result["ok"] is True
            assert second_result["already_existed"] is True
            assert second_result["product_id"] == product_id
            assert len(ctx.products.load_product_list_rows()) == 1
    finally:
        ctx.close()


def test_collect_extension_snapshot_rejects_ozon_and_credentials(tmp_path: Path) -> None:
    ctx = _build_temp_context(tmp_path)
    try:
        with bind_context(ctx):
            with pytest.raises(RequestValidationError) as ozon_exc:
                collect_facade.collect_snapshot_payload(
                    validate_request_payload(
                        {
                            "source_url": "https://www.ozon.ru/product/umnye-chasy-145678901/",
                            "platform": "ozon",
                            "html": "<html><body>Ozon</body></html>",
                        },
                        endpoint="/api/collect-snapshot",
                    )
                )
            assert ozon_exc.value.error_code == "INVALID_EXTENSION_SNAPSHOT"

            with pytest.raises(RequestValidationError) as cred_exc:
                collect_facade.collect_snapshot_payload(
                    validate_request_payload(
                        {
                            "source_url": "https://user:pass@detail.1688.com/offer/812345678901.html",
                            "html": "<html></html>",
                        },
                        endpoint="/api/collect-snapshot",
                    )
                )
            assert cred_exc.value.error_code == "INVALID_EXTENSION_SNAPSHOT"
            assert ctx.products.load_product_list_rows() == []
    finally:
        ctx.close()


def test_collect_extension_snapshot_returns_409_on_1688_verification_without_saving(tmp_path: Path) -> None:
    ctx = _build_temp_context(tmp_path)
    try:
        with bind_context(ctx):
            # 1. 未登录买家
            res_login, status_login = collect_facade.collect_snapshot_payload(
                validate_request_payload(
                    {
                        "source_url": "https://detail.1688.com/offer/812345678901.html",
                        "html": _build_1688_detail_html(signed_in=False),
                    },
                    endpoint="/api/collect-snapshot",
                )
            )
            assert status_login == 409
            assert res_login["ok"] is False
            assert res_login["status"] == "verification_required"
            assert res_login["error_code"] == "1688_LOGIN_REQUIRED"

            # 2. 页面内可见验证码 iframe
            res_frame, status_frame = collect_facade.collect_snapshot_payload(
                validate_request_payload(
                    {
                        "source_url": "https://detail.1688.com/offer/812345678901.html",
                        "html": _build_1688_detail_html(signed_in=True),
                        "frame_reason": "CAPTCHA",
                    },
                    endpoint="/api/collect-snapshot",
                )
            )
            assert status_frame == 409
            assert res_frame["error_code"] == "1688_CAPTCHA_REQUIRED"

            # 3. 发生跳转离开目标商品
            res_redir, status_redir = collect_facade.collect_snapshot_payload(
                validate_request_payload(
                    {
                        "source_url": "https://detail.1688.com/offer/812345678901.html",
                        "final_url": "https://www.1688.com/",
                        "html": _build_1688_detail_html(signed_in=True),
                    },
                    endpoint="/api/collect-snapshot",
                )
            )
            assert status_redir == 409
            assert res_redir["error_code"] == "1688_REDIRECTED"

            # 任何验证失败均不得写入采集箱
            assert ctx.products.load_product_list_rows() == []
    finally:
        ctx.close()


def test_collect_extension_snapshot_falls_back_when_extension_detail_html_is_invalid(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    png_bytes = _sample_png_bytes()
    monkeypatch.setattr(image_service, "managed_urlopen", lambda *_a, **_kw: _FakeUrlResponse(png_bytes, "image/png"))
    monkeypatch.setattr(
        html_extract_service,
        "fetch_1688_detail_html",
        lambda _url: '<p><img src="https://cbu01.alicdn.com/img/fallback_detail.jpg"/></p>',
    )
    html = _build_1688_detail_html(detail_url="https://itemcdn.tmall.com/1688offer/desc_1")
    ctx = _build_temp_context(tmp_path)
    try:
        with bind_context(ctx):
            result, status = collect_facade.collect_snapshot_payload(
                validate_request_payload(
                    {
                        "source_url": "https://detail.1688.com/offer/812345678901.html",
                        "html": html,
                        "detail_html": "not-valid-json",
                    },
                    endpoint="/api/collect-snapshot",
                )
            )
            assert status == 200
            assert result["ok"] is True
            assert result["image_count"] == 4
    finally:
        ctx.close()


def test_collect_snapshot_http_e2e_with_chrome_extension_origin(backend_server) -> None:
    ext_headers = {
        "Origin": "chrome-extension://" + ("b" * 32),
        "Sec-Fetch-Site": "cross-site",
    }
    sample_html = _build_1688_detail_html(
        offer_id="9988776655",
        title="无线 LED 台灯 1688 工厂直供",
        main_images=[],
        include_sku_image=False,
    )

    # 未登录请求必须返回 401
    unauth = requests.post(
        f"{backend_server}/api/collect-snapshot",
        headers=ext_headers,
        json={
            "source_url": "https://detail.1688.com/offer/9988776655.html",
            "html": sample_html,
        },
        timeout=10,
    )
    assert unauth.status_code == 401

    session_res = backend_server.client.get(
        f"{backend_server}/api/account/session",
        headers=ext_headers,
        timeout=10,
    )
    assert session_res.status_code == 200
    assert session_res.json()["csrf_token"]

    # Ozon 商品直接推送必须被拒绝 (400)
    rejected = backend_server.client.post(
        f"{backend_server}/api/collect-snapshot",
        headers=ext_headers,
        json={
            "source_url": "https://www.ozon.ru/product/test-lamp-77889900/",
            "platform": "ozon",
            "html": "<html><body>Ozon</body></html>",
        },
        timeout=10,
    )
    assert rejected.status_code == 400

    # 已登录且携带 CSRF + chrome-extension Origin 成功写入 1688 快照（无外网图片时允许 partial）
    res = backend_server.client.post(
        f"{backend_server}/api/collect-snapshot",
        headers=ext_headers,
        json={
            "source_url": "https://detail.1688.com/offer/9988776655.html?spm=demo",
            "platform": "1688",
            "title": "无线 LED 台灯 1688 工厂直供 - 阿里巴巴",
            "html": sample_html,
        },
        timeout=15,
    )
    assert res.status_code == 200
    body = res.json()
    assert body["ok"] is True or body["partial"] is True
    assert body["source_platform"] == "1688"
    assert body["offer_id"] == "9988776655"
    assert body["source_url"] == "https://detail.1688.com/offer/9988776655.html"
    assert body["product_id"]

    # 插件读取采集箱列表进行 1688 已入库查重
    list_res = backend_server.client.get(
        f"{backend_server}/api/products-index?view=list",
        headers=ext_headers,
        timeout=10,
    )
    assert list_res.status_code == 200
    items = list_res.json()["items"]
    matched = [item for item in items if item.get("product_id") == body["product_id"]]
    assert len(matched) == 1
    assert matched[0]["source_platform"] == "1688"
    assert matched[0]["source_url"] == "https://detail.1688.com/offer/9988776655.html"
