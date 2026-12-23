from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from erp_web.schemas.publish_capabilities import (
    ProductPublishCapabilityRequest,
    ProductPublishDestination,
    ProductPublishRequest,
    ProductPublishValidateRequest,
    PublishRequestConfirmation,
)
from erp_web.services.capability_errors import BusinessCapabilityError
from erp_web.runtime_units import publish_capabilities
from erp_web.stores.product_store import normalize_product_fields


@pytest.fixture(autouse=True)
def _no_live_category_provider(monkeypatch):
    """纯 Capability 单测不触网：跳过当次类目定义加载。"""

    from erp_web.runtime_units import category_providers

    monkeypatch.setattr(
        category_providers, "category_provider_for", lambda platform: None
    )


class _Adapter:
    def __init__(self, errors: list[dict] | None = None) -> None:
        self.errors = errors or []
        self.prepare_calls = 0

    def prepare_product(self, product: dict, config: dict) -> dict:
        self.prepare_calls += 1
        return deepcopy(product)

    def validate_draft(self, context, config: dict) -> dict:
        return {
            "platform": "mercadolibre",
            "ok": not self.errors,
            "errors": deepcopy(self.errors),
            "warnings": [],
            "checked_at": "2026-08-13T00:00:00Z",
        }

    def build_payload(self, context, config: dict) -> dict:
        draft = context.product["drafts"]["mercadolibre"]
        payload = {
            "title": draft["title"],
            "category_id": draft["category_id"],
            "price": draft["sku_items"][0]["pricing"]["targets"][f"mercadolibre:{draft['site'].lower()}"]["applied_price"]["amount"],
            "pictures": [{"id": "image-1"}],
        }
        if isinstance(draft.get("sites_to_sell"), list):
            payload["sites_to_sell"] = deepcopy(draft["sites_to_sell"])
        return payload

    def validate_payload(
        self,
        payload: dict,
        config: dict,
        *,
        allow_pending_images: bool = False,
        session=None,
    ) -> list[str]:
        return []


class _Products:
    def publish_queue_platforms(
        self,
        product: dict,
        requested_platforms: list[str] | None = None,
    ) -> list[str]:
        return list(requested_platforms or [])


class _Bus:
    def __init__(self) -> None:
        self.calls: list[dict] = []
        self.recovered: dict | None = None

    def recover_publish_job(self, **facts) -> dict | None:
        self.calls.append({"recovery": facts})
        return deepcopy(self.recovered)

    def enqueue(
        self,
        product: dict,
        platforms: list[str],
        *,
        targets: dict[str, dict],
        idempotency_key: str,
        approved_publications: dict[str, dict] | None = None,
    ) -> dict:
        self.calls.append(
            {
                "product": product,
                "platforms": platforms,
                "targets": targets,
                "idempotency_key": idempotency_key,
                "approved_publications": approved_publications,
            }
        )
        return {"job_id": "job-1", "status": "queued"}


def _context() -> dict:
    draft = {
        "draft_id": "draft-1",
        "product_id": "product-1",
        "source_product_id": "product-1",
        "platform": "mercadolibre",
        "site": "MLM",
        "title": "Portable fan",
        "category_id": "MLM123",
        "listing_currency": "MXN",
        "sku_items": [{"sku_id": "single", "sku": "SELL-1", "selected": True, "stock": "5",
                       "pricing": {"targets": {"mercadolibre:mlm": {"applied_price": {"amount": "199", "currency": "MXN"}}}}}],
        "images": [{"asset_id": "image-1", "role": "main", "order": 0}],
        "selected_pricing": {"applied_price": {"amount": "199", "currency": "MXN"}},
    }
    return {
        "draft": deepcopy(draft),
        "product": {
            "product_id": "product-1",
            "name": "Portable fan",
            "drafts": {"mercadolibre": deepcopy(draft)},
        },
        "platform": "mercadolibre",
        "site": "MLM",
        "target": {"platform": "mercadolibre", "site": "MLM"},
        "targets": [{"platform": "mercadolibre", "site": "MLM"}],
    }


@pytest.fixture()
def publish_boundary(monkeypatch):
    adapter = _Adapter()
    monkeypatch.setattr(
        publish_capabilities,
        "load_required_draft_publish_context",
        lambda body, **_kwargs: (deepcopy(_context()), None, 200),
    )
    monkeypatch.setattr(
        publish_capabilities,
        "publishing_adapter_for",
        lambda platform: adapter,
    )
    store_config = {
        "mercadolibre": {
            "user_id": "seller-1",
            "shop_name": "示例店铺",
        }
    }
    context = SimpleNamespace(
        config=SimpleNamespace(load_store_config=lambda: deepcopy(store_config)),
        products=_Products(),
    )
    monkeypatch.setattr(publish_capabilities, "get_context", lambda: context)
    # 提交发布是写路径：按版本 CAS 回写派生预检投影；测试用轻量 stub 代替真实 DB 写入。
    monkeypatch.setattr(
        publish_capabilities,
        "persist_draft_precheck_if_current",
        lambda publish_context, precheck, **_kwargs: True,
    )
    return adapter, store_config


def test_publish_validate_returns_stable_digest_and_is_pure(
    publish_boundary,
    monkeypatch,
) -> None:
    adapter, _store_config = publish_boundary
    request = ProductPublishValidateRequest(
        draft_id="draft-1",
        platform="mercadolibre",
        site="MLM",
    )

    # 纯计算边界：评估绝不持久化预检结果（side_effect="none" 契约）。
    def _explode(*args, **kwargs):
        pytest.fail("发布校验评估不得持久化预检结果")

    monkeypatch.setattr(
        "erp_web.runtime_units.draft_publish_context.save_draft_precheck_result",
        _explode,
    )
    # 同时守卫 capability 模块内的 CAS 写回引用，防止纯评估路径落盘。
    monkeypatch.setattr(
        publish_capabilities,
        "persist_draft_precheck_if_current",
        _explode,
    )

    first = publish_capabilities.validate_product_publish(request)
    second = publish_capabilities.validate_product_publish(request)

    assert first.passed is True
    assert first.validation_digest == second.validation_digest
    assert len(first.validation_digest) == 64
    assert first.summary.sku_items[0].price == "199"
    assert first.summary.sku_items[0].stock == "5"
    assert first.summary.store_label == "示例店铺"
    assert "seller-1" not in first.summary.store_identity

    evaluation = publish_capabilities.evaluate_publish_validation(request)
    assert evaluation.precheck["ok"] is True
    assert evaluation.approved_payload is not None
    assert adapter.prepare_calls == 0


def test_validation_preserves_grouped_sku_issue_details(publish_boundary):
    adapter, _store_config = publish_boundary
    affected = [
        {"sku_id": "first", "sku": "SELL-1", "name": "红色"},
        {"sku_id": "second", "sku": "SELL-2", "name": "蓝色"},
    ]
    related = [
        {
            "code": "SKU_VARIATION_ATTRIBUTES_EMPTY",
            "field": "sku_items",
            "message": "差异属性为空，无法区分组合内的规格",
            "severity": "error",
            "next_action": "填写真实规格",
        }
    ]
    adapter.errors = [
        {
            "code": "REQUIRED_ATTRIBUTE_MISSING",
            "field": "attributes.COLOR",
            "message": "缺少颜色",
            "severity": "error",
            "affected_skus": affected,
            "related_issues": related,
        }
    ]

    evaluation = publish_capabilities.evaluate_publish_validation(
        ProductPublishValidateRequest(
            draft_id="draft-1", platform="mercadolibre", site="MLM"
        )
    )

    assert evaluation.result.passed is False
    assert evaluation.result.errors[0].model_dump()["affected_sku_ids"] == ["first", "second"]
    assert evaluation.precheck["errors"][0]["affected_sku_ids"] == ["first", "second"]
    assert evaluation.precheck["errors"][0]["related_issues"] == related
    assert evaluation.result.errors[0].model_dump()["related_issues"] == related
    assert evaluation.approved_payload is None


def test_publish_validation_stays_readonly_without_calling_prepare_product(
    publish_boundary,
) -> None:
    adapter, _store_config = publish_boundary
    request = ProductPublishValidateRequest(
        draft_id="draft-1",
        platform="mercadolibre",
        site="MLM",
    )

    evaluation = publish_capabilities.evaluate_publish_validation(request)

    assert evaluation.result.passed is True
    assert evaluation.result.validation_digest
    assert adapter.prepare_calls == 0


def test_publish_request_revalidates_digest_and_forwards_idempotency_key(
    publish_boundary,
) -> None:
    _adapter, _store_config = publish_boundary
    validation = publish_capabilities.validate_product_publish(
        ProductPublishValidateRequest(
            draft_id="draft-1",
            platform="mercadolibre",
            site="MLM",
        )
    )
    bus = _Bus()

    result = publish_capabilities.request_product_publish(
        ProductPublishRequest(
            draft_id="draft-1",
            platform="mercadolibre",
            site="MLM",
            idempotency_key="task-1:publish-step",
            confirmation=PublishRequestConfirmation(
                conversation_id="task-1",
                tool_call_id="publish-step",
                validation_digest=validation.validation_digest,
                confirmed_at=datetime.now(timezone.utc),
            ),
        ),
        publishing_bus=bus,
    )

    assert result.job_id == "job-1"
    enqueue_call = next(item for item in bus.calls if "idempotency_key" in item)
    assert enqueue_call["idempotency_key"] == "task-1:publish-step"
    assert enqueue_call["targets"] == {
        "mercadolibre": {
            "draft_id": "draft-1",
            "site": "MLM",
            "product_id": "product-1",
        }
    }
    approval = enqueue_call["approved_publications"]["mercadolibre"]
    assert approval["validation_digest"] == validation.validation_digest
    assert approval["payload"]["price"] == "199"
    assert "seller-1" not in approval["store_identity"]


def test_cbt_publish_approval_shows_and_binds_actual_destinations(
    publish_boundary,
    monkeypatch,
) -> None:
    _adapter, _store_config = publish_boundary
    loaded = _context()
    draft = loaded["product"]["drafts"]["mercadolibre"]
    draft.update(
        {
            "site": "CBT",
            "category_id": "CBT123",
            "listing_currency": "USD",
            "price": "18",
            "sites_to_sell": [
                {
                    "site_id": "MLB",
                    "logistic_type": "remote",
                    "price": 200.0,
                    "listing_type_id": "gold_special",
                },
                {
                    "site_id": "MLM",
                    "logistic_type": "remote",
                    "net_proceeds": "15.50",
                    "listing_type_id": "gold_special",
                    "status": "active",
                    "free_shipping": True,
                    "sale_terms": [
                        {
                            "id": "WARRANTY_TYPE",
                            "value_name": "No warranty",
                        }
                    ],
                },
            ],
            "selected_pricing": {"applied_price": {"amount": "18", "currency": "USD"}},
        }
    )
    draft["sku_items"][0]["pricing"] = {"targets": {"mercadolibre:cbt": {
        "applied_price": {"amount": "18", "currency": "USD"},
        "sites_to_sell": deepcopy(draft["sites_to_sell"]),
    }}}
    loaded["draft"] = deepcopy(draft)
    loaded["site"] = "CBT"
    loaded["target"] = {
        "platform": "mercadolibre",
        "site": "CBT",
        "sites_to_sell": deepcopy(draft["sites_to_sell"]),
    }
    loaded["targets"] = [deepcopy(loaded["target"])]
    monkeypatch.setattr(
        publish_capabilities,
        "load_required_draft_publish_context",
        lambda body, **_kwargs: (deepcopy(loaded), None, 200),
    )
    request = ProductPublishCapabilityRequest(
        draft_id="draft-1",
        platform="mercadolibre",
        site="CBT",
    )
    scope = publish_capabilities.PublishCapabilityScope(
        context=publish_capabilities.get_context(),
        publishing_bus=_Bus(),
    )

    first = publish_capabilities._publish_request_approval_snapshot(
        request,
        scope,
    )

    assert "MLB/remote" in first.summary
    assert "MLM/remote" in first.summary
    assert first.canonical_payload["destinations"] == [
        {
            "site_id": "MLB",
            "logistic_type": "remote",
            "listing_type_id": "gold_special",
        },
        {
            "site_id": "MLM",
            "logistic_type": "remote",
            "listing_type_id": "gold_special",
            "status": "active",
            "free_shipping": True,
            "sale_terms": [
                {
                    "id": "WARRANTY_TYPE",
                    "value_name": "No warranty",
                }
            ],
        },
    ]

    assert first.canonical_payload["sku_items"][0]["destinations"][0]["price"] == 200.0

    loaded["product"]["drafts"]["mercadolibre"]["sites_to_sell"] = [
        {"site_id": "MLM", "logistic_type": "remote"}
    ]
    loaded["draft"]["sites_to_sell"] = [{"site_id": "MLM", "logistic_type": "remote"}]
    second = publish_capabilities._publish_request_approval_snapshot(
        request,
        scope,
    )

    assert second.canonical_payload["destinations"] == [
        {"site_id": "MLM", "logistic_type": "remote"}
    ]
    assert (
        second.canonical_payload["validation_digest"]
        != first.canonical_payload["validation_digest"]
    )


def test_publish_destination_accepts_current_mercadolibre_sales_conditions() -> None:
    destination = ProductPublishDestination(
        site_id="MLM",
        logistic_type="remote",
        price=200.0,
        listing_type_id="gold_special",
    )

    assert destination.model_dump(exclude_none=True) == {
        "site_id": "MLM",
        "logistic_type": "remote",
        "price": 200.0,
        "listing_type_id": "gold_special",
    }


def test_publish_request_recovers_lost_job_id_before_revalidation(
    publish_boundary,
    monkeypatch,
) -> None:
    validation = publish_capabilities.validate_product_publish(
        ProductPublishValidateRequest(
            draft_id="draft-1",
            platform="mercadolibre",
            site="MLM",
        )
    )
    bus = _Bus()
    bus.recovered = {
        "job_id": "job-already-published",
        "platforms": ["mercadolibre"],
        "status": "completed",
        "idempotent_replay": True,
    }
    monkeypatch.setattr(
        publish_capabilities,
        "evaluate_publish_validation",
        lambda *_args, **_kwargs: pytest.fail("恢复已有 job 时不应重新校验"),
    )

    result = publish_capabilities.request_product_publish(
        ProductPublishRequest(
            draft_id="draft-1",
            platform="mercadolibre",
            site="MLM",
            idempotency_key="task-crashed:publish-step",
            confirmation=PublishRequestConfirmation(
                conversation_id="task-crashed",
                tool_call_id="publish-step",
                validation_digest=validation.validation_digest,
                confirmed_at=datetime.now(timezone.utc),
            ),
        ),
        publishing_bus=bus,
    )

    assert result.job_id == "job-already-published"
    assert result.status == "completed"
    assert result.idempotent_replay is True
    assert bus.calls == [
        {
            "recovery": {
                "idempotency_key": "task-crashed:publish-step",
                "product_id": "product-1",
                "draft_id": "draft-1",
                "validation_digest": validation.validation_digest,
                "platform": "mercadolibre",
                "site": "MLM",
            }
        }
    ]


def test_publish_request_rejects_stale_confirmation_before_enqueue(
    publish_boundary,
) -> None:
    bus = _Bus()

    with pytest.raises(BusinessCapabilityError) as exc_info:
        publish_capabilities.request_product_publish(
            ProductPublishRequest(
                draft_id="draft-1",
                platform="mercadolibre",
                site="MLM",
                idempotency_key="task-1:publish-step",
                confirmation=PublishRequestConfirmation(
                    conversation_id="task-1",
                    tool_call_id="publish-step",
                    validation_digest="0" * 64,
                    confirmed_at=datetime.now(timezone.utc),
                ),
            ),
            publishing_bus=bus,
        )

    assert exc_info.value.code == "PUBLISH_CONFIRMATION_STALE"
    assert not any("idempotency_key" in item for item in bus.calls)


def test_publish_request_rejects_confirmation_after_store_account_changes(
    publish_boundary,
) -> None:
    _adapter, store_config = publish_boundary
    validation = publish_capabilities.validate_product_publish(
        ProductPublishValidateRequest(
            draft_id="draft-1",
            platform="mercadolibre",
            site="MLM",
        )
    )
    store_config["mercadolibre"]["user_id"] = "seller-2"
    bus = _Bus()

    with pytest.raises(BusinessCapabilityError) as exc_info:
        publish_capabilities.request_product_publish(
            ProductPublishRequest(
                draft_id="draft-1",
                platform="mercadolibre",
                site="MLM",
                idempotency_key="task-1:publish-step",
                confirmation=PublishRequestConfirmation(
                    conversation_id="task-1",
                    tool_call_id="publish-step",
                    validation_digest=validation.validation_digest,
                    confirmed_at=datetime.now(timezone.utc),
                ),
            ),
            publishing_bus=bus,
        )

    assert exc_info.value.code == "PUBLISH_CONFIRMATION_STALE"
    assert not any("idempotency_key" in item for item in bus.calls)


def test_publish_validate_returns_structured_hard_errors(
    publish_boundary,
) -> None:
    adapter, _store_config = publish_boundary
    adapter.errors = [
        {
            "code": "TITLE_MISSING",
            "field": "title",
            "message": "缺少标题",
            "severity": "error",
        }
    ]

    request = ProductPublishValidateRequest(draft_id="draft-1")
    result = publish_capabilities.validate_product_publish(request)

    assert result.passed is False
    assert result.validation_digest == ""
    assert result.errors[0].code == "TITLE_MISSING"

    evaluation = publish_capabilities.evaluate_publish_validation(request)
    assert evaluation.precheck["ok"] is False
    assert evaluation.approved_payload is None


def test_publish_validation_session_singleflight_prevents_concurrent_duplicate_sku_index_scans(
    monkeypatch,
) -> None:
    from concurrent.futures import ThreadPoolExecutor
    import threading
    import time
    from erp_web.runtime_units import publish_validation_session as session_mod

    query_count = 0
    query_lock = threading.Lock()
    barrier = threading.Barrier(8)

    class _FakeCursor:
        def __init__(self, rows):
            self._rows = rows

        def fetchall(self):
            return list(self._rows)

    class _FakeConn:
        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

        def execute(self, sql, _params=()):
            nonlocal query_count
            if "FROM platform_drafts" in sql:
                with query_lock:
                    query_count += 1
                time.sleep(0.05)
                return _FakeCursor([{"draft_id": "other-draft", "sku": "SKU-DUP"}])
            return _FakeCursor([])

    fake_ctx = SimpleNamespace(db=SimpleNamespace(_connect=lambda: _FakeConn()))
    monkeypatch.setattr(session_mod, "get_context", lambda: fake_ctx)

    shared = session_mod.PublishValidationSession()

    def _worker() -> str:
        group_view = shared.for_sku_group()
        barrier.wait(timeout=2)
        return group_view.local_sku_conflict(
            "yandex",
            "SKU-DUP",
            account_id="acct-1",
            exclude_draft_id="my-draft",
        )

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = [future.result(timeout=5) for future in [pool.submit(_worker) for _ in range(8)]]

    assert query_count == 1
    assert all("other-draft" in msg for msg in results)


def test_product_publish_request_evaluates_validation_once_on_approved_execution(
    publish_boundary,
    monkeypatch,
) -> None:
    from erp_web.schemas.ai_trace import AiExecutionContext
    from erp_web.schemas.publish_capabilities import ProductPublishCapabilityRequest
    from erp_web.services.tool_approval import approval_binding_digest

    _adapter, _store_config = publish_boundary
    bus = _Bus()
    scope = publish_capabilities.PublishCapabilityScope(
        context=publish_capabilities.get_context(),
        publishing_bus=bus,
    )
    req = ProductPublishCapabilityRequest(
        draft_id="draft-1",
        platform="mercadolibre",
        site="MLM",
    )
    snapshot = publish_capabilities._publish_request_approval_snapshot(req, scope)
    digest = approval_binding_digest(
        snapshot=snapshot,
        capability_name=publish_capabilities.PRODUCT_PUBLISH_REQUEST_TOOL,
        capability_version="1",
        operation_key="op-once-1",
        tool_call_id="call-once-1",
        approval_revision=3,
    )
    execution = AiExecutionContext(
        task_run_id="run-once-1",
        attempt_id="attempt-once-1",
        deadline_at=None,
        budget_profile="global.chat.default",
        actor_id="local-user",
        tenant_id="local",
        allow_write=True,
        approved_tool_call_ids=frozenset({"call-once-1"}),
        approval_digest=digest,
        approval_revision=3,
        idempotency_context={"operation_key": "op-once-1"},
        business_scope={
            "conversation_id": "conv-once-1",
            "tool_call_id": "call-once-1",
            "approval_confirmed_at": datetime.now(timezone.utc).isoformat(),
        },
    )

    eval_calls = 0
    original_eval = publish_capabilities.evaluate_publish_validation

    def counting_eval(*args, **kwargs):
        nonlocal eval_calls
        eval_calls += 1
        return original_eval(*args, **kwargs)

    monkeypatch.setattr(publish_capabilities, "evaluate_publish_validation", counting_eval)
    result = publish_capabilities.product_publish_request(req, scope=scope, execution=execution)

    assert result.job_id == "job-1"
    assert eval_calls == 1


def test_publish_validation_session_caches_watermark_and_yandex_plan(monkeypatch) -> None:
    from erp_web.runtime_units import publish_validation_session as session_mod

    app_config_calls = 0
    logistics_calls = 0

    def fake_load_app_config():
        nonlocal app_config_calls
        app_config_calls += 1
        return {"watermark": {"enabled": False}}

    def fake_validate(plan):
        nonlocal logistics_calls
        logistics_calls += 1
        return {**plan, "validated": True}

    fake_ctx = SimpleNamespace(
        config=SimpleNamespace(load_app_config=fake_load_app_config),
        yandex_logistics=SimpleNamespace(validate=fake_validate),
    )
    monkeypatch.setattr(session_mod, "get_context", lambda: fake_ctx)

    session = session_mod.PublishValidationSession()
    group = session.for_sku_group()
    plan = {"fingerprint": "fp-1", "campaign_id": "100"}

    assert session.watermark_enabled is False
    assert group.watermark_enabled is False
    assert session.yandex_logistics_error(plan) == ""
    assert group.yandex_validated_plan(plan)["validated"] is True
    assert session.yandex_validated_plan(plan)["validated"] is True
    assert app_config_calls == 1
    assert logistics_calls == 1


def test_request_product_publish_uses_cas_without_rebuilding_indexes_and_rejects_conflict(
    tmp_path,
    monkeypatch,
) -> None:
    from tests.runtime_test_utils import temp_app_context
    from erp_web.runtime_units import draft_publish_context

    with temp_app_context(tmp_path) as app:
        store_cfg = app.config.load_store_config()
        store_cfg["mercadolibre"] = {
            "user_id": "seller-cas-1",
            "shop_name": "CAS 店铺",
            "access_token": "tok",
            "account_site_id": "CBT",
            "listing_model": "user_products",
            "user_product_seller": True,
            "listing_currency": "USD",
            "currency_mode": "locked",
            "currency_status": "ready",
        }
        app.config.save_store_config(store_cfg)

        saved = app.products.save_product(
            {
                "product_id": "prod-cas-1",
                "name": "CAS Fan",
                "sku_items": [
                    {
                        "id": "sku-cas-1",
                        "name": "默认",
                        "cost_cny": "20",
                        "active": True,
                    }
                ],
                "drafts": {
                    "mercadolibre": {
                        "draft_id": "draft-cas-1",
                        "enabled": True,
                        "platform": "mercadolibre",
                        "site": "CBT",
                        "language": "es",
                        "title": "Ventilador CAS",
                        "description": "Descripción CAS",
                        "category_id": "CBT123",
                        "images": [{"asset_id": "img-1", "role": "main", "order": 0}],
                        "target_sites": [
                            {
                                "platform": "mercadolibre",
                                "site": "CBT",
                                "language": "es",
                                "category_id": "CBT123",
                            }
                        ],
                        "sku_items": [
                            {
                                "sku_id": "sku-cas-1",
                                "sku": "SKU-CAS-1",
                                "selected": True,
                                "stock": "5",
                                "pricing": {
                                    "applied": True,
                                    "targets": {
                                        "mercadolibre:cbt": {
                                            "applied_price": {"amount": "199", "currency": "USD"},
                                            "calculation_basis": {"cost_cny": "20"},
                                            "calculation_fingerprint": "fp-1",
                                        }
                                    },
                                },
                            }
                        ],
                    }
                },
            }
        )
        del saved

        adapter = _Adapter()
        monkeypatch.setattr(publish_capabilities, "publishing_adapter_for", lambda _p: adapter)
        monkeypatch.setattr(
            app.products,
            "publish_queue_platforms",
            lambda _prod, requested=None: list(requested or []),
        )
        monkeypatch.setattr(
            app.products,
            "load_products_index",
            lambda *_a, **_k: pytest.fail("request_product_publish 不得重建整库商品索引"),
        )
        monkeypatch.setattr(
            app.products,
            "load_draft_list_rows",
            lambda *_a, **_k: pytest.fail("request_product_publish 不得重建整库草稿索引"),
        )
        monkeypatch.setattr(
            draft_publish_context,
            "save_draft_precheck_result",
            lambda *_a, **_k: pytest.fail("request_product_publish 必须走 CAS，不得调用 save_draft_precheck_result"),
        )

        # 1. 正常提交：短锁 CAS 回写预检投影，不触发任何整库索引重建
        val = publish_capabilities.validate_product_publish(
            ProductPublishValidateRequest(draft_id="draft-cas-1", platform="mercadolibre", site="CBT"),
            context=app,
        )
        assert val.passed is True
        bus = _Bus()
        res = publish_capabilities.request_product_publish(
            ProductPublishRequest(
                draft_id="draft-cas-1",
                platform="mercadolibre",
                site="CBT",
                idempotency_key="op-cas-ok",
                confirmation=PublishRequestConfirmation(
                    conversation_id="conv-cas",
                    tool_call_id="call-cas-ok",
                    validation_digest=val.validation_digest,
                    confirmed_at=datetime.now(timezone.utc),
                ),
            ),
            publishing_bus=bus,
            context=app,
        )
        assert res.job_id == "job-1"
        persisted_draft = app.db.load_draft_model("draft-cas-1")
        assert persisted_draft["last_precheck"]["ok"] is True

        # 2. CAS 冲突：在评估完成到 CAS 回写之间发生并发编辑 -> 拒绝入队且不覆盖新编辑
        evaluation = publish_capabilities.evaluate_publish_validation(
            ProductPublishValidateRequest(draft_id="draft-cas-1", platform="mercadolibre", site="CBT"),
            context=app,
        )
        concurrent = app.db.load_draft_model("draft-cas-1")
        concurrent["title"] = "并发新标题"
        _, err, status = app.products.save_draft_content(concurrent)
        assert err is None and status == 200

        bus_conflict = _Bus()
        with pytest.raises(BusinessCapabilityError) as conflict_exc:
            publish_capabilities.request_product_publish(
                ProductPublishRequest(
                    draft_id="draft-cas-1",
                    platform="mercadolibre",
                    site="CBT",
                    idempotency_key="op-cas-conflict",
                    confirmation=PublishRequestConfirmation(
                        conversation_id="conv-cas",
                        tool_call_id="call-cas-conflict",
                        validation_digest=evaluation.result.validation_digest,
                        confirmed_at=datetime.now(timezone.utc),
                    ),
                ),
                publishing_bus=bus_conflict,
                context=app,
                precomputed_evaluation=evaluation,
            )
        assert conflict_exc.value.code == "PUBLISH_CONFIRMATION_STALE"
        assert not any("idempotency_key" in item for item in bus_conflict.calls)
        assert app.db.load_draft_model("draft-cas-1")["title"] == "并发新标题"


def test_product_publish_request_batch_approval_shared_session_and_drift_rejection(monkeypatch, caplog):
    """批量发布单审批覆盖全部目标、审批准备/执行各自共用 session、任一失败或漂移整批拒绝。"""
    import logging
    from erp_web.schemas.ai_trace import AiExecutionContext
    from erp_web.schemas.publish_capabilities import (
        ProductPublishBatchCapabilityRequest,
        ProductPublishBatchItemRequest,
    )
    from erp_web.services.tool_approval import approval_binding_digest

    draft_titles = {"draft-b1": "标题一", "draft-b2": "标题二", "draft-b3": "标题三"}
    draft_errors: dict[str, list[dict]] = {}
    seen_sessions: list[Any] = []
    config_loads = {"count": 0}

    class _BatchAdapter(_Adapter):
        def validate_draft(self, context, config: dict) -> dict:
            if context.validation_session is not None:
                seen_sessions.append(context.validation_session)
            did = context.product["drafts"]["mercadolibre"]["draft_id"]
            errs = draft_errors.get(did, [])
            return {
                "platform": "mercadolibre",
                "ok": not errs,
                "errors": deepcopy(errs),
                "warnings": [],
                "checked_at": "2026-08-13T00:00:00Z",
            }

    def _load_ctx(body, **_kwargs):
        did = body["draft_id"]
        ctx = _context()
        ctx["draft"]["draft_id"] = did
        ctx["draft"]["title"] = draft_titles[did]
        ctx["product"]["product_id"] = f"prod-{did}"
        ctx["product"]["drafts"]["mercadolibre"]["draft_id"] = did
        ctx["product"]["drafts"]["mercadolibre"]["title"] = draft_titles[did]
        return ctx, None, 200

    store_config = {"mercadolibre": {"user_id": "seller-batch", "shop_name": "批量店"}}

    def _load_store_config():
        config_loads["count"] += 1
        return deepcopy(store_config)

    adapter = _BatchAdapter()
    monkeypatch.setattr(publish_capabilities, "load_required_draft_publish_context", _load_ctx)
    monkeypatch.setattr(publish_capabilities, "publishing_adapter_for", lambda _p: adapter)
    monkeypatch.setattr(publish_capabilities, "persist_draft_precheck_if_current", lambda *_a, **_k: True)
    fake_ctx = SimpleNamespace(
        config=SimpleNamespace(load_store_config=_load_store_config),
        products=_Products(),
    )
    monkeypatch.setattr(publish_capabilities, "get_context", lambda: fake_ctx)
    from erp_web.runtime_units import publish_validation_session as pvs_mod
    monkeypatch.setattr(pvs_mod, "get_context", lambda: fake_ctx)

    bus = _Bus()
    scope = publish_capabilities.PublishCapabilityScope(context=fake_ctx, publishing_bus=bus)
    req = ProductPublishBatchCapabilityRequest(
        items=[
            ProductPublishBatchItemRequest(draft_id="draft-b1", platform="mercadolibre", site="MLM"),
            ProductPublishBatchItemRequest(draft_id="draft-b2", platform="mercadolibre", site="MLM"),
            ProductPublishBatchItemRequest(draft_id="draft-b3", platform="mercadolibre", site="MLM"),
        ]
    )

    # 1. 任一草稿校验失败 -> 拒绝整批生成审批快照，绝不偷偷跳过失败项放行其余项。
    draft_errors["draft-b2"] = [{"code": "COPY_STALE", "field": "title", "message": "文案过期", "severity": "error"}]
    with pytest.raises(BusinessCapabilityError) as fail_exc:
        publish_capabilities._publish_batch_approval_snapshot(req, scope)
    assert fail_exc.value.code == "PUBLISH_VALIDATION_FAILED"
    assert fail_exc.value.details["failed_count"] == 1
    assert fail_exc.value.details["failed_items"][0]["draft_id"] == "draft-b2"
    draft_errors.clear()

    # 2. 全部通过 -> 审批准备期 3 份草稿共用 1 个 PublishValidationSession（store_config 仅加载 1 次）。
    seen_sessions.clear()
    config_loads["count"] = 0
    with caplog.at_level(logging.INFO):
        snapshot = publish_capabilities._publish_batch_approval_snapshot(req, scope)
    assert len(snapshot.canonical_payload["items"]) == 3
    assert len({item["validation_digest"] for item in snapshot.canonical_payload["items"]}) == 3
    assert len({id(s) for s in seen_sessions}) == 1
    prep_session = seen_sessions[0]
    assert config_loads["count"] == 1
    assert any("publish_stage_timing op=batch_approval_snapshot draft_count=3" in rec.message for rec in caplog.records)

    # 3. 审批后任意一份漂移 -> 获批执行期用全新 session 重算后直接拒绝整批，零入队。
    digest = approval_binding_digest(
        snapshot=snapshot,
        capability_name=publish_capabilities.PRODUCT_PUBLISH_REQUEST_BATCH_TOOL,
        capability_version="1",
        operation_key="batch-op-1",
        tool_call_id="call-batch-1",
        approval_revision=1,
    )
    execution = AiExecutionContext(
        task_run_id="run-batch-1",
        attempt_id="attempt-batch-1",
        deadline_at=None,
        budget_profile="global.chat.default",
        actor_id="local-user",
        tenant_id="local",
        allow_write=True,
        approved_tool_call_ids=frozenset({"call-batch-1"}),
        approval_digest=digest,
        approval_revision=1,
        idempotency_context={"operation_key": "batch-op-1"},
        business_scope={
            "conversation_id": "conv-batch-1",
            "tool_call_id": "call-batch-1",
            "approval_confirmed_at": datetime.now(timezone.utc).isoformat(),
        },
    )
    draft_titles["draft-b2"] = "审批后被改动的标题"
    seen_sessions.clear()
    from erp_web.schemas.ai_tools import AiToolExecutionError
    with pytest.raises(AiToolExecutionError) as stale_exc:
        publish_capabilities.product_publish_request_batch(req, scope=scope, execution=execution)
    assert stale_exc.value.code == "PUBLISH_CONFIRMATION_STALE"
    assert len({id(s) for s in seen_sessions}) == 1 and seen_sessions[0] is not prep_session
    assert config_loads["count"] == 2
    assert bus.calls == []


def test_product_publish_request_batch_partial_enqueue_and_idempotent_replay(monkeypatch):
    """部分入队保留已成功草稿的真实 Job 回执；相同 operation_key 重放时已入队项幂等复用不重复提交。"""
    from erp_web.schemas.ai_trace import AiExecutionContext
    from erp_web.schemas.publish_capabilities import (
        ProductPublishBatchCapabilityRequest,
        ProductPublishBatchItemRequest,
    )
    from erp_web.services.tool_approval import approval_binding_digest

    def _load_ctx(body, **_kwargs):
        did = body["draft_id"]
        ctx = _context()
        ctx["draft"]["draft_id"] = did
        ctx["draft"]["title"] = f"商品-{did}"
        ctx["product"]["product_id"] = f"prod-{did}"
        ctx["product"]["drafts"]["mercadolibre"]["draft_id"] = did
        ctx["product"]["drafts"]["mercadolibre"]["title"] = f"商品-{did}"
        return ctx, None, 200

    class _PartialBus:
        def __init__(self) -> None:
            self.jobs_by_key: dict[str, dict] = {}
            self.enqueue_calls: list[tuple[str, str]] = []
            self.fail_drafts: set[str] = {"draft-p2"}

        def recover_publish_job(self, *, idempotency_key: str, **_facts):
            return deepcopy(self.jobs_by_key.get(idempotency_key))

        def enqueue(self, product, platforms, *, targets, idempotency_key, approved_publications=None):
            did = targets[platforms[0]]["draft_id"]
            self.enqueue_calls.append((did, idempotency_key))
            if did in self.fail_drafts:
                raise RuntimeError("模拟队列瞬时故障")
            job = {"job_id": f"job-{did}", "status": "queued"}
            self.jobs_by_key[idempotency_key] = deepcopy(job)
            return job

    adapter = _Adapter()
    monkeypatch.setattr(publish_capabilities, "load_required_draft_publish_context", _load_ctx)
    monkeypatch.setattr(publish_capabilities, "publishing_adapter_for", lambda _p: adapter)
    monkeypatch.setattr(publish_capabilities, "persist_draft_precheck_if_current", lambda *_a, **_k: True)
    store_config = {"mercadolibre": {"user_id": "seller-partial", "shop_name": "批量店"}}
    fake_ctx = SimpleNamespace(
        config=SimpleNamespace(load_store_config=lambda: deepcopy(store_config)),
        products=_Products(),
    )
    monkeypatch.setattr(publish_capabilities, "get_context", lambda: fake_ctx)
    from erp_web.runtime_units import publish_validation_session as pvs_mod
    monkeypatch.setattr(pvs_mod, "get_context", lambda: fake_ctx)

    bus = _PartialBus()
    scope = publish_capabilities.PublishCapabilityScope(context=fake_ctx, publishing_bus=bus)
    req = ProductPublishBatchCapabilityRequest(
        items=[
            ProductPublishBatchItemRequest(draft_id="draft-p1", platform="mercadolibre", site="MLM"),
            ProductPublishBatchItemRequest(draft_id="draft-p2", platform="mercadolibre", site="MLM"),
            ProductPublishBatchItemRequest(draft_id="draft-p3", platform="mercadolibre", site="MLM"),
        ]
    )
    snapshot = publish_capabilities._publish_batch_approval_snapshot(req, scope)
    digest = approval_binding_digest(
        snapshot=snapshot,
        capability_name=publish_capabilities.PRODUCT_PUBLISH_REQUEST_BATCH_TOOL,
        capability_version="1",
        operation_key="batch-op-partial",
        tool_call_id="call-batch-partial",
        approval_revision=1,
    )
    execution = AiExecutionContext(
        task_run_id="run-batch-partial",
        attempt_id="attempt-batch-partial",
        deadline_at=None,
        budget_profile="global.chat.default",
        actor_id="local-user",
        tenant_id="local",
        allow_write=True,
        approved_tool_call_ids=frozenset({"call-batch-partial"}),
        approval_digest=digest,
        approval_revision=1,
        idempotency_context={"operation_key": "batch-op-partial"},
        business_scope={
            "conversation_id": "conv-batch-partial",
            "tool_call_id": "call-batch-partial",
            "approval_confirmed_at": datetime.now(timezone.utc).isoformat(),
        },
    )

    first = publish_capabilities.product_publish_request_batch(req, scope=scope, execution=execution)
    assert first.total == 3 and first.accepted_count == 2 and first.failed_count == 1
    by_draft = {item.draft_id: item for item in first.items}
    assert by_draft["draft-p1"].accepted is True and by_draft["draft-p1"].job_id == "job-draft-p1"
    assert by_draft["draft-p3"].accepted is True and by_draft["draft-p3"].job_id == "job-draft-p3"
    assert by_draft["draft-p2"].accepted is False and by_draft["draft-p2"].error_code == "PUBLISH_ENQUEUE_FAILED"
    assert len({key for _, key in bus.enqueue_calls}) == 3

    # 同一 operation_key 幂等重放：p1/p3 直接复用已有 Job（不再重复 enqueue），仅 p2 补入队。
    bus.fail_drafts.clear()
    bus.enqueue_calls.clear()
    replay = publish_capabilities.product_publish_request_batch(req, scope=scope, execution=execution)
    assert replay.total == 3 and replay.accepted_count == 3 and replay.failed_count == 0
    replay_map = {item.draft_id: item for item in replay.items}
    assert replay_map["draft-p1"].idempotent_replay is True and replay_map["draft-p1"].job_id == "job-draft-p1"
    assert replay_map["draft-p3"].idempotent_replay is True and replay_map["draft-p3"].job_id == "job-draft-p3"
    assert replay_map["draft-p2"].idempotent_replay is False and replay_map["draft-p2"].job_id == "job-draft-p2"
    assert [did for did, _ in bus.enqueue_calls] == ["draft-p2"]


def test_product_publish_request_batch_enforces_nested_draft_scope_and_benchmarks_1_2_12(monkeypatch):
    """嵌套 items[].draft_id 受 agent_capability_facade 范围守卫保护，并验证 1/2/12 份批量耗时计量。"""
    import json
    from dataclasses import replace
    from erp_web.context import get_context
    from erp_web.facades.agent_capability_facade import build_global_chat_toolset
    from erp_web.schemas.ai_tools import AiToolCommand
    from erp_web.schemas.publish_capabilities import (
        ProductPublishBatchCapabilityRequest,
        ProductPublishBatchItemRequest,
    )
    from erp_web.services.ai_tool_runtime import AiToolRuntime
    from tests.approval_support import _execution

    app = get_context()
    monkeypatch.setattr(
        app.products,
        "draft_record",
        lambda did: {"draft_id": did, "product_id": f"prod-{did}", "sites_to_sell": [{"site_id": "MLM", "logistic_type": "remote"}]},
    )
    toolset = build_global_chat_toolset(app)
    scoped_exec = replace(
        _execution(),
        permissions=frozenset({"product.publish"}),
        allow_write=True,
        approved_tool_call_ids=frozenset({"batch-out-of-scope"}),
        business_scope={
            **_execution().business_scope,
            "target_draft_ids": json.dumps(["draft-allowed"]),
        },
    )
    runtime = AiToolRuntime(toolset=toolset, execution_context=scoped_exec)
    blocked = runtime.execute(
        AiToolCommand(
            call_id="batch-out-of-scope",
            tool_name="product_publish_request_batch",
            tool_version="1",
            arguments={
                "items": [
                    {"draft_id": "draft-allowed", "platform": "mercadolibre", "site": "MLM"},
                    {"draft_id": "draft-forbidden", "platform": "mercadolibre", "site": "MLM"},
                ]
            },
            round=1,
        )
    )
    assert not blocked.ok and blocked.error["code"] == "DRAFT_OUTSIDE_AUTHORIZED_SCOPE"

    # 量化 1 / 2 / 12 份批量审批快照的阶段耗时统计与共享会话复用。
    def _load_ctx(body, **_kwargs):
        did = body["draft_id"]
        ctx = _context()
        ctx["draft"]["draft_id"] = did
        ctx["product"]["product_id"] = f"prod-{did}"
        ctx["product"]["drafts"]["mercadolibre"]["draft_id"] = did
        return ctx, None, 200

    monkeypatch.setattr(publish_capabilities, "load_required_draft_publish_context", _load_ctx)
    monkeypatch.setattr(publish_capabilities, "publishing_adapter_for", lambda _p: _Adapter())
    fake_ctx = SimpleNamespace(
        config=SimpleNamespace(load_store_config=lambda: {"mercadolibre": {"user_id": "seller-bench", "shop_name": "测试店"}}),
        products=_Products(),
    )
    monkeypatch.setattr(publish_capabilities, "get_context", lambda: fake_ctx)
    from erp_web.runtime_units import publish_validation_session as pvs_mod
    monkeypatch.setattr(pvs_mod, "get_context", lambda: fake_ctx)
    scope = publish_capabilities.PublishCapabilityScope(context=fake_ctx, publishing_bus=_Bus())
    for count in (1, 2, 12):
        req = ProductPublishBatchCapabilityRequest(
            items=[
                ProductPublishBatchItemRequest(draft_id=f"draft-{i}", platform="mercadolibre", site="MLM")
                for i in range(count)
            ]
        )
        evaluations, snapshot, session = publish_capabilities._evaluate_publish_batch(req, scope)
        assert len(evaluations) == count and len(snapshot.canonical_payload["items"]) == count
        stats = session.timing_snapshot()
        assert stats["counts"]["context_load_ms"] == count
        assert stats["counts"]["validate_draft_ms"] == count
        assert stats["counts"]["payload_build_validate_ms"] == count
