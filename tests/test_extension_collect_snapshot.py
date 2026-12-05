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
from erp_web.services import image_service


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
    Image.new("RGB", (64, 64), color=(37, 99, 235)).save(buf, format="PNG")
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

    # 非法扩展 ID 格式必须拒绝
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

    # 非回环 Host 在未显式加入 ERP_ALLOWED_ORIGINS 时拒绝扩展来源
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

    # 显式加入 ERP_ALLOWED_ORIGINS 后允许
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


def test_collect_extension_snapshot_persists_ozon_product_downloads_images_and_deduplicates(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    png_bytes = _sample_png_bytes()
    requested_referers: list[str] = []

    def fake_urlopen(req: Any, timeout: int = 15, source: str = "") -> _FakeUrlResponse:
        requested_referers.append(str(req.get_header("Referer") or ""))
        return _FakeUrlResponse(png_bytes, "image/png")

    monkeypatch.setattr(image_service, "managed_urlopen", fake_urlopen)

    ctx = _build_temp_context(tmp_path)
    try:
        with bind_context(ctx):
            payload = validate_request_payload(
                {
                    "source_url": "https://www.ozon.ru/product/umnye-chasy-145678901/?at=xyz&from_sku=9",
                    "platform": "ozon",
                    "title": "Умные часы спортивные",
                    "price": "1890",
                    "original_price": "2990",
                    "currency": "RUB",
                    "sku": "145678901",
                    "brand": "SportTime",
                    "model": "ST-PRO-2026",
                    "material": "ABS",
                    "weight_kg": "0.28",
                    "dimensions": {"length_cm": "15", "width_cm": "10", "height_cm": "6"},
                    "images": [
                        "https://ir.ozone.ru/s3/multimedia-1/wc1000/111.jpg",
                        "https://ir.ozone.ru/s3/multimedia-1/wc1000/222.jpg",
                    ],
                    "attributes": {
                        "发货地": "中国馆/海外 (海外发货)",
                        "预计送达天数": "14",
                        "Ozon 评分": "4.8",
                        "Ozon 评论数": "126",
                    },
                },
                endpoint="/api/collect-snapshot",
            )
            result, status = collect_facade.collect_snapshot_payload(payload)
            assert status == 200
            assert result["ok"] is True
            assert result["already_existed"] is False
            assert result["source_platform"] == "ozon"
            assert result["source_url"] == "https://www.ozon.ru/product/umnye-chasy-145678901/"
            assert result["image_count"] == 2
            assert result["downloaded_image_count"] == 2
            assert requested_referers == ["https://www.ozon.ru/", "https://www.ozon.ru/"]

            product_id = result["product_id"]
            assert product_id
            saved = ctx.products.load_product_from_index(product_id, "")
            assert saved["source"]["source_platform"] == "ozon"
            assert saved["source"]["sku"] == "145678901"
            assert saved["source"]["price"] == "1890"
            assert saved["source"]["currency"] == "RUB"
            assert saved["source"]["weight_kg"] == "0.28"
            assert saved["source"]["dimensions"]["length_cm"] == "15"
            assert saved["source"]["attributes"]["发货地"] == "中国馆/海外 (海外发货)"
            assert saved["source"]["attributes"]["原价"] == "2990 RUB"
            assert len(saved["source"]["image_pool"]) == 2
            assert all(item["status"] == "ready" for item in saved["source"]["image_pool"])
            assert all(item["origin"] == "extension" for item in saved["source"]["image_pool"])

            # 采集箱列表视图可看到新入库的 Ozon 商品
            rows = ctx.products.load_product_list_rows()
            assert len(rows) == 1
            assert rows[0]["source_platform"] == "ozon"
            assert rows[0]["source_url"] == "https://www.ozon.ru/product/umnye-chasy-145678901/"

            # 同一 SKU 即使 URL slug 不同再次手动推送，应去重更新而非新建第二条
            second_result, second_status = collect_facade.collect_snapshot_payload(
                validate_request_payload(
                    {
                        "source_url": "https://www.ozon.ru/product/145678901/?tab=reviews",
                        "title": "Умные часы спортивные (обновлено)",
                        "price": "1790",
                        "images": ["https://ir.ozone.ru/s3/multimedia-1/wc1000/111.jpg"],
                    },
                    endpoint="/api/collect-snapshot",
                )
            )
            assert second_status == 200
            assert second_result["already_existed"] is True
            assert second_result["product_id"] == product_id
            assert len(ctx.products.load_product_list_rows()) == 1
    finally:
        ctx.close()


def test_collect_extension_snapshot_rejects_credentials_in_url(tmp_path: Path) -> None:
    ctx = _build_temp_context(tmp_path)
    try:
        with bind_context(ctx):
            with pytest.raises(RequestValidationError) as exc:
                collect_facade.collect_snapshot_payload(
                    validate_request_payload(
                        {
                            "source_url": "https://user:pass@www.ozon.ru/product/123456/",
                            "title": "Invalid",
                        },
                        endpoint="/api/collect-snapshot",
                    )
                )
            assert exc.value.error_code == "INVALID_EXTENSION_SNAPSHOT"
    finally:
        ctx.close()


def test_collect_snapshot_http_e2e_with_chrome_extension_origin(backend_server) -> None:
    ext_headers = {
        "Origin": "chrome-extension://" + ("b" * 32),
        "Sec-Fetch-Site": "cross-site",
    }

    # 未登录请求必须返回 401
    unauth = requests.post(
        f"{backend_server}/api/collect-snapshot",
        headers=ext_headers,
        json={
            "source_url": "https://www.ozon.ru/product/test-lamp-77889900/",
            "title": "Настольная лампа LED",
        },
        timeout=10,
    )
    assert unauth.status_code == 401

    # 已登录且携带 CSRF + chrome-extension Origin 成功写入采集箱
    session_res = backend_server.client.get(
        f"{backend_server}/api/account/session",
        headers=ext_headers,
        timeout=10,
    )
    assert session_res.status_code == 200
    assert session_res.json()["csrf_token"]

    res = backend_server.client.post(
        f"{backend_server}/api/collect-snapshot",
        headers=ext_headers,
        json={
            "source_url": "https://www.ozon.ru/product/test-lamp-77889900/?at=demo",
            "platform": "ozon",
            "title": "Настольная лампа LED",
            "price": "1490",
            "currency": "RUB",
            "sku": "77889900",
            "attributes": {"发货地": "中国馆/海外"},
        },
        timeout=15,
    )
    assert res.status_code == 200
    body = res.json()
    assert body["ok"] is True
    assert body["source_platform"] == "ozon"
    assert body["source_url"] == "https://www.ozon.ru/product/test-lamp-77889900/"
    assert body["product_id"]

    # 插件读取采集箱列表进行已入库标记
    list_res = backend_server.client.get(
        f"{backend_server}/api/products-index?view=list",
        headers=ext_headers,
        timeout=10,
    )
    assert list_res.status_code == 200
    items = list_res.json()["items"]
    matched = [item for item in items if item.get("product_id") == body["product_id"]]
    assert len(matched) == 1
    assert matched[0]["source_platform"] == "ozon"
    assert matched[0]["source_url"] == "https://www.ozon.ru/product/test-lamp-77889900/"
