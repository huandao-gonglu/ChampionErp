"""发布预检免上传、确认指纹绑定源图哈希、以及 PublishingBus 发布期水印与上传物化回归。"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path

import pytest

from erp_web.marketplaces.publisher import PublishAdapterError
from erp_web.runtime_units import publish_capabilities, publish_mercadolibre, publish_workflows
from erp_web.runtime_units.publish_adapter import (
    MercadoLibrePublishingAdapter,
    OzonPublishingAdapter,
    YandexPublishingAdapter,
)
from erp_web.runtime_units.publish_helpers import _draft_images
from erp_web.runtime_units.publishing_bus_core import PublishingBus
from erp_web.schemas.config import WatermarkSettingsRequest
from erp_web.schemas.publish import is_pending_asset_ref, parse_pending_asset_ref
from erp_web.schemas.publish_capabilities import (
    ProductPublishRequest,
    ProductPublishValidateRequest,
    PublishRequestConfirmation,
)
from erp_web.services.capability_errors import BusinessCapabilityError
from erp_web.services.watermark_service import apply_watermark
from tests.image_hosting_test_utils import FakeS3, configure, image_bytes
from tests.runtime_test_utils import temp_app_context
from tests.test_publish_image_materialization import _yandex_product


class _ImageAdapter(YandexPublishingAdapter):
    """保留真实图片校验、水印合成与上传边界，隔离与此测试无关的类目和核价规则。"""

    def validate_draft(self, context, config):
        from erp_web.context import get_context

        issues = get_context().image_delivery.inspect_product(context.product, "yandex")
        return {
            "ok": not issues,
            "errors": [{**asdict(issue), "field": "images"} for issue in issues],
            "warnings": [],
        }

    def build_payload(self, context, config):
        return {
            "platform": "yandex",
            "catalog": {"offer": {"pictures": _draft_images(context.product, "yandex", context.draft)}},
        }

    def validate_payload(self, payload, config, *, allow_pending_images: bool = False, session=None):
        pics = ((payload.get("catalog") or {}).get("offer") or {}).get("pictures") or []
        if not pics:
            return ["图片"]
        invalid = [
            ref
            for ref in pics
            if not (
                str(ref).startswith(("https://", "http://"))
                or (allow_pending_images and is_pending_asset_ref(ref))
            )
        ]
        return ["图片必须是平台可访问的 HTTPS 公网 URL"] if invalid else []


class _CaptureBus:
    def __init__(self):
        self.calls = []

    def recover_publish_job(self, **facts):
        return None

    def enqueue(self, product, platforms, **facts):
        self.calls.append({"product": deepcopy(product), "platforms": platforms, **deepcopy(facts)})
        return {"job_id": "test-job-1", "status": "queued"}


def _confirmed_request(request: ProductPublishValidateRequest, validation) -> ProductPublishRequest:
    return ProductPublishRequest(
        draft_id=request.draft_id,
        platform=request.platform,
        site=request.site,
        idempotency_key="test-publish-confirm-key",
        confirmation=PublishRequestConfirmation(
            conversation_id="test",
            tool_call_id="test-call",
            validation_digest=validation.validation_digest,
            confirmed_at=datetime.now(timezone.utc),
        ),
    )


def _watermark_settings(text: str = "Brand WM") -> dict:
    return WatermarkSettingsRequest.model_validate({"text": text}).model_dump()


def _make_worker(set_platform=None) -> PublishingBus:
    worker = PublishingBus.__new__(PublishingBus)
    worker._set_platform = set_platform or (lambda *args, **kwargs: None)
    return worker


def _photo_bytes(color: str = "white", size: tuple[int, int] = (160, 120)) -> bytes:
    import io
    from PIL import Image

    stream = io.BytesIO()
    Image.new("RGB", size, color).save(stream, format="PNG")
    return stream.getvalue()


@pytest.fixture
def boundary(tmp_path, monkeypatch):
    image = tmp_path / "main.png"
    image.write_bytes(_photo_bytes(color="white"))
    remote = FakeS3(monkeypatch)
    monkeypatch.setattr(publish_capabilities, "publishing_adapter_for", lambda platform: _ImageAdapter())
    monkeypatch.setattr(publish_workflows, "publishing_adapter_for", lambda platform: _ImageAdapter())
    with temp_app_context(tmp_path / "app") as context:
        configure(context, public_base_url="https://first.example.test", key_prefix="")
        context.test_remote = remote
        monkeypatch.setattr(
            context.config,
            "load_store_config",
            lambda: {"yandex": {"business_id": "123", "campaign_id": "456", "placement_type": "FBS"}},
        )
        product = _yandex_product(image)
        product["source"]["image_pool"].append(
            {
                "id": "unused",
                "url": "https://supplier.example/unused.jpg",
                "selected": True,
                "delivery_error": "无关历史错误",
            }
        )
        saved = context.products.save_product(product)
        product_id = saved["product_id"]
        request = ProductPublishValidateRequest(
            draft_id=saved["drafts"]["yandex"]["draft_id"],
            platform="yandex",
            site="global",
        )
        yield context, request, product_id, image


def test_precheck_passes_without_uploading_even_when_watermark_changes(boundary):
    context, request, product_id, image = boundary
    before_product = context.db.load_product_model(product_id)

    # 水印开启与变更都不应阻断预检，且预检绝不上传 S3 或修改本地原图。
    context.config.save_system_settings({"watermark": _watermark_settings("水印一")})
    first = publish_capabilities.validate_product_publish(request)
    assert first.passed is True
    assert first.validation_digest
    assert not context.test_remote.calls

    context.config.save_system_settings({"watermark": _watermark_settings("水印二")})
    second = publish_capabilities.validate_product_publish(request)
    assert second.passed is True
    assert second.validation_digest == first.validation_digest
    assert not context.test_remote.calls
    assert context.db.load_product_model(product_id) == before_product
    assert image.read_bytes() == _photo_bytes(color="white")

    # Web 预检单步直接返回 digest、summary 与 payload 预览，无需中间 prepare 步骤。
    response, status = publish_workflows.precheck_publish_payload(request.model_dump())
    assert status == 200
    assert response["status"] == "ready"
    assert response["validation_digest"] == first.validation_digest
    pictures = response["payload"]["catalog"]["offer"]["pictures"]
    assert len(pictures) == 1 and is_pending_asset_ref(pictures[0])
    assert not context.test_remote.calls


def test_source_image_change_invalidates_confirmation_digest(boundary):
    context, request, _product_id, image = boundary
    validation = publish_capabilities.validate_product_publish(request)
    assert validation.passed is True

    # 修改原图字节内容后，确认 digest 立即失效并阻断提交。
    image.write_bytes(image_bytes(color="blue"))
    bus = _CaptureBus()
    with pytest.raises(BusinessCapabilityError) as err:
        publish_capabilities.request_product_publish(_confirmed_request(request, validation), publishing_bus=bus)
    assert err.value.code == "PUBLISH_CONFIRMATION_STALE"
    assert not bus.calls
    assert not context.test_remote.calls


def test_publishing_bus_watermarks_uploads_and_materializes_yandex_at_submit_time(boundary, monkeypatch):
    context, request, _product_id, image = boundary
    raw_bytes = image.read_bytes()
    wm_settings = _watermark_settings("发布期水印")
    context.config.save_system_settings({"watermark": wm_settings})
    logistics_calls = []
    monkeypatch.setattr(
        context.yandex_logistics,
        "pricing_plans",
        lambda *, force_refresh=False: logistics_calls.append(force_refresh) or [],
    )

    validation = publish_capabilities.validate_product_publish(request)
    assert validation.passed is True
    assert not context.test_remote.uploads

    bus = _CaptureBus()
    enqueued = publish_capabilities.request_product_publish(_confirmed_request(request, validation), publishing_bus=bus)
    assert enqueued.job_id == "test-job-1"
    assert not context.test_remote.uploads

    queued = bus.calls[0]
    approval = queued["approved_publications"]["yandex"]
    approved_ref = approval["payload"]["catalog"]["offer"]["pictures"][0]
    assert parse_pending_asset_ref(approved_ref) is not None

    stages = []
    sent = []
    adapter = _ImageAdapter()
    monkeypatch.setattr(adapter, "publish_payload", lambda payload, config: sent.append(payload) or {"ok": True, "status": "published"})
    worker = _make_worker(lambda job_id, platform, **updates: stages.append(updates.get("stage")))
    state = {"product": queued["product"], "platforms": {"yandex": queued["targets"]["yandex"]}}
    result = worker._publish_approved_payload(
        job_id=enqueued.job_id,
        platform="yandex",
        state=state,
        approval=approval,
        adapter=adapter,
        config=context.config.load_store_config(),
        attempts=1,
    )

    assert result["ok"] is True
    assert stages == ["preparing_images", "publishing_approved_payload"]
    # Yandex 仓库刷新不再传入 force_refresh=True，复用 300s 缓存。
    assert logistics_calls == [False]
    # 已发送给平台的是最终公网 HTTPS URL，且上传到 S3 的字节带有最新水印；本地原图无水印。
    assert len(context.test_remote.uploads) == 1
    uploaded_bytes = next(iter(context.test_remote.objects.values()))[0]
    assert uploaded_bytes == apply_watermark(raw_bytes, wm_settings)
    assert sent[0]["catalog"]["offer"]["pictures"][0].startswith("https://first.example.test/assets/")
    assert not is_pending_asset_ref(sent[0]["catalog"]["offer"]["pictures"][0])
    # 原 approved_payload 保持不变（不破坏重试和 digest）。
    assert approval["payload"]["catalog"]["offer"]["pictures"] == [approved_ref]
    assert image.read_bytes() == raw_bytes


def test_publishing_bus_rejects_source_tampered_after_approval(boundary, monkeypatch):
    context, request, _product_id, image = boundary
    validation = publish_capabilities.validate_product_publish(request)
    bus = _CaptureBus()
    publish_capabilities.request_product_publish(_confirmed_request(request, validation), publishing_bus=bus)
    queued = bus.calls[0]
    approval = queued["approved_publications"]["yandex"]

    # 审批入队后本地原图被篡改，worker 在上传前立即拦截。
    image.write_bytes(image_bytes(color="red"))
    adapter = _ImageAdapter()
    monkeypatch.setattr(adapter, "publish_payload", lambda *a, **k: pytest.fail("原图被篡改时不得外发"))
    worker = _make_worker()
    state = {"product": queued["product"], "platforms": {"yandex": queued["targets"]["yandex"]}}
    with pytest.raises(PublishAdapterError) as err:
        worker._publish_approved_payload(
            job_id="test-job-1",
            platform="yandex",
            state=state,
            approval=approval,
            adapter=adapter,
            config=context.config.load_store_config(),
            attempts=1,
        )
    assert err.value.code == "IMAGE_SOURCE_CHANGED"
    assert err.value.retryable is False
    assert not context.test_remote.uploads


def test_publishing_bus_upload_failure_is_cleanly_failed_and_retryable(boundary, monkeypatch):
    context, request, _product_id, _image = boundary
    validation = publish_capabilities.validate_product_publish(request)
    bus = _CaptureBus()
    publish_capabilities.request_product_publish(_confirmed_request(request, validation), publishing_bus=bus)
    queued = bus.calls[0]
    approval = queued["approved_publications"]["yandex"]

    adapter = _ImageAdapter()
    monkeypatch.setattr(adapter, "publish_payload", lambda *a, **k: pytest.fail("上传失败时不得外发平台"))
    context.test_remote.on_put = lambda: (_ for _ in ()).throw(RuntimeError("S3 临时网络抖动"))

    worker = _make_worker()
    state = {"product": queued["product"], "platforms": {"yandex": queued["targets"]["yandex"]}}
    with pytest.raises(PublishAdapterError) as err:
        worker._publish_approved_payload(
            job_id="test-job-1",
            platform="yandex",
            state=state,
            approval=approval,
            adapter=adapter,
            config=context.config.load_store_config(),
            attempts=1,
        )
    assert not err.value.details.get("outcome_unknown")


def test_publishing_bus_materializes_mercado_pictures_with_watermark(tmp_path, monkeypatch):
    image = tmp_path / "ml-main.png"
    raw = _photo_bytes(color="white")
    image.write_bytes(raw)
    wm_settings = _watermark_settings("ML WM")
    uploads = []

    def fake_upload(path: Path, token: str):
        uploads.append(path.read_bytes())
        return {"id": f"ML-PIC-{len(uploads)}"}

    monkeypatch.setattr(publish_mercadolibre.publisher, "upload_mercadolibre_picture", fake_upload)
    with temp_app_context(tmp_path / "app") as context:
        context.config.save_system_settings({"watermark": wm_settings})
        product = {
            "name": "ML 商品",
            "source": {
                "image_pool": [
                    {"id": "img-ml-1", "path": str(image), "platforms": ["mercadolibre"], "is_main": True, "selected": True}
                ]
            },
            "drafts": {
                "mercadolibre": {
                    "draft_id": "draft-ml-1",
                    "images": [{"asset_id": "img-ml-1", "role": "main", "order": 0}],
                    "site": "CBT",
                }
            },
        }
        saved = context.products.save_product(product)
        ref = _draft_images(saved, "mercadolibre", saved["drafts"]["mercadolibre"])[0]
        assert is_pending_asset_ref(ref)

        adapter = MercadoLibrePublishingAdapter()
        monkeypatch.setattr(adapter, "validate_payload", lambda payload, config, *, allow_pending_images=False, session=None: (
            ["Mercado 图片必须先上传并只使用 picture ID"]
            if (not allow_pending_images and any(is_pending_asset_ref(p.get("id")) for p in payload.get("pictures", [])))
            else []
        ))
        sent = []
        monkeypatch.setattr(adapter, "publish_payload", lambda payload, config: sent.append(payload) or {"ok": True, "id": "CBT-1"})
        monkeypatch.setattr(adapter, "_require_auth_token", lambda config, force_refresh=False: "ml-token")

        payload = {"pictures": [{"id": ref}]}
        config = {"mercadolibre": {"user_id": "ml-user-1", "access_token": "ml-token"}}
        from erp_web.runtime_units.publish_confirmation import canonical_publish_digest, resolve_publish_store_binding

        binding = resolve_publish_store_binding("mercadolibre", config)
        digest = canonical_publish_digest(
            product_id=saved["product_id"],
            draft_id="draft-ml-1",
            platform="mercadolibre",
            site="CBT",
            store_identity=binding.identity,
            payload=payload,
        )
        approval = {"payload": payload, "validation_digest": digest, "store_identity": binding.identity}
        state = {
            "product": saved,
            "platforms": {"mercadolibre": {"draft_id": "draft-ml-1", "site": "CBT", "product_id": saved["product_id"]}},
        }
        worker = _make_worker()
        result = worker._publish_approved_payload(
            job_id="job-ml-1",
            platform="mercadolibre",
            state=state,
            approval=approval,
            adapter=adapter,
            config=config,
            attempts=1,
        )
        assert result["ok"] is True
        assert sent[0]["pictures"] == [{"id": "ML-PIC-1"}]
        assert len(uploads) == 1 and uploads[0] == apply_watermark(raw, wm_settings)
        assert image.read_bytes() == raw


def test_strict_payload_validators_reject_unmaterialized_pending_assets():
    pending_ref = "pending-asset:img-1:" + "a" * 64
    yandex_adapter = YandexPublishingAdapter()
    ozon_adapter = OzonPublishingAdapter()
    ml_adapter = MercadoLibrePublishingAdapter()

    yandex_payload = {
        "platform": "yandex",
        "authorization_campaign_id": "111",
        "business_id": "222",
        "catalog": {
            "offer": {
                "offerId": "SKU-1",
                "name": "Title",
                "marketCategoryId": 91596,
                "vendor": "Brand",
                "description": "Desc",
                "pictures": [pending_ref],
            }
        },
    }
    yandex_config = {"yandex": {"api_token": "tok", "campaign_id": "111", "business_id": "222"}}
    assert any("HTTPS" in err for err in yandex_adapter.validate_payload(yandex_payload, yandex_config, allow_pending_images=False))
    assert not any("HTTPS" in err for err in yandex_adapter.validate_payload(yandex_payload, yandex_config, allow_pending_images=True))

    ozon_payload = {
        "items": [
            {
                "name": "Title",
                "offer_id": "SKU-1",
                "description_category_id": 1,
                "type_id": 2,
                "price": "100",
                "currency_code": "RUB",
                "depth": 100,
                "width": 100,
                "height": 100,
                "weight": 500,
                "attributes": [{"id": 85, "values": [{"value": "Brand"}]}],
                "images": [pending_ref],
            }
        ]
    }
    ozon_config = {"ozon": {"client_id": "c1", "api_key": "k1"}}
    assert any("HTTP(S)" in err for err in ozon_adapter.validate_payload(ozon_payload, ozon_config, allow_pending_images=False))
    assert not any("HTTP(S)" in err for err in ozon_adapter.validate_payload(ozon_payload, ozon_config, allow_pending_images=True))

    ml_payload = {
        "_listing_model": "user_products",
        "family_name": "Fan",
        "category_id": "CBT123",
        "currency_id": "USD",
        "price": 19.99,
        "attributes": [{"id": "ITEM_CONDITION", "values": [{"id": "2230284"}]}],
        "sale_terms": [{"id": "WARRANTY_TYPE", "value_id": "6150835"}],
        "sites_to_sell": [{"site_id": "MLM", "logistic_type": "remote", "price": 19.99}],
        "pictures": [{"id": pending_ref}],
    }
    ml_config = {
        "mercadolibre": {
            "access_token": "tok",
            "user_id": "u1",
            "account_site_id": "CBT",
            "listing_model": "user_products",
            "user_product_seller": True,
            "marketplace_bindings": [{"site_id": "MLM", "logistic_type": "remote", "seller_id": "s1", "user_product": True}],
        }
    }
    assert any("picture ID" in err for err in ml_adapter.validate_payload(ml_payload, ml_config, allow_pending_images=False))
    assert not any("picture ID" in err for err in ml_adapter.validate_payload(ml_payload, ml_config, allow_pending_images=True))
