from __future__ import annotations

"""发布校验与确认后提交的薄 Capability adapter。"""

from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from dataclasses import dataclass, replace
import hashlib
import hmac
import logging
import os
import time
from typing import Annotated, Any, Protocol

from erp_web.product_model.video_model import video_ids
from erp_web.product_model.precheck_model import PrecheckIssues, normalize_precheck
from erp_web.context import AppContext, get_context
from erp_web.product_model import (
    effective_sku_title_entries,
    normalize_draft_image_refs,
    mercadolibre_sales_condition_basis,
)
from erp_web.runtime_units.draft_publish_context import (
    load_required_draft_publish_context,
    persist_draft_precheck_if_current,
)
from erp_web.runtime_units.publish_adapter import (
    publishing_adapter_for,
)
from erp_web.runtime_units.publish_confirmation import (
    canonical_publish_digest,
    resolve_publish_store_binding,
)
from erp_web.runtime_units.publish_context import prepare_publish_context
from erp_web.runtime_units.publish_validation_session import PublishValidationSession
from erp_web.schemas.ai_tools import (
    ToolApprovalSnapshot,
)
from erp_web.schemas.ai_trace import AiExecutionContext
from erp_web.schemas.publish_capabilities import (
    ProductPublishBatchCapabilityRequest,
    ProductPublishBatchItemResult,
    ProductPublishBatchResult,
    ProductPublishCapabilityRequest,
    ProductPublishDestination,
    ProductPublishRequest,
    ProductPublishRequestResult,
    ProductPublishSummary,
    ProductPublishSkuSummary,
    ProductPublishValidateBatchItem,
    ProductPublishValidateBatchRequest,
    ProductPublishValidateBatchResult,
    ProductPublishValidateRequest,
    ProductPublishValidationResult,
    PublishRequestConfirmation,
    PublishValidationIssue,
)
from erp_web.services.ai_run_cancellation import RunCancelled, check_cancellation
from erp_web.services.ai_tool_declaration import Injected, ai_tool
from erp_web.services.capability_errors import BusinessCapabilityError
from erp_web.services.tool_approval import verify_execution_approval

logger = logging.getLogger(__name__)


class PublishingBusLike(Protocol):
    def recover_publish_job(
        self,
        *,
        idempotency_key: str,
        product_id: str,
        draft_id: str,
        validation_digest: str,
        platform: str,
        site: str,
    ) -> dict[str, Any] | None: ...

    def enqueue(
        self,
        product: dict[str, Any],
        platforms: list[str],
        *,
        targets: dict[str, dict[str, Any]],
        idempotency_key: str,
        approved_publications: dict[str, dict[str, Any]] | None = None,
    ) -> dict[str, Any]: ...


@dataclass(frozen=True)
class _ValidationEvaluation:
    result: ProductPublishValidationResult
    platform: str
    site: str
    context: dict[str, Any]
    prepared_product: dict[str, Any]
    approved_payload: dict[str, Any] | None
    # 合并后的预检结果；评估本身是纯计算，是否落盘由调用方决定。
    precheck: dict[str, Any]


def _text(value: Any) -> str:
    return str(value or "").strip()


def _issue(
    raw: Any,
    *,
    severity: str,
    default_code: str,
) -> PublishValidationIssue:
    item = raw if isinstance(raw, dict) else {}
    message = _text(item.get("message") if item else raw) or "发布校验失败"
    normalized_severity = (
        "warning"
        if _text(item.get("severity")).lower() == "warning" or severity == "warning"
        else "error"
    )
    return PublishValidationIssue(
        code=_text(item.get("code")) or default_code,
        field=_text(item.get("field")),
        message=message,
        severity=normalized_severity,
        next_action=_text(item.get("next_action")),
        affected_sku_ids=item.get("affected_sku_ids") or item.get("affected_skus") or [],
        affected_asset_ids=item.get("affected_asset_ids") or [],
        related_issues=item.get("related_issues") or [],
    )


def _canonical_digest(
    *,
    product_id: str,
    draft_id: str,
    platform: str,
    site: str,
    store_identity: str,
    payload: dict[str, Any],
) -> str:
    try:
        return canonical_publish_digest(
            product_id=product_id,
            draft_id=draft_id,
            platform=platform,
            site=site,
            store_identity=store_identity,
            payload=payload,
        )
    except (TypeError, ValueError) as exc:
        raise BusinessCapabilityError(
            "PUBLISH_PAYLOAD_NOT_DETERMINISTIC",
            f"发布 payload 无法稳定序列化：{exc}",
        ) from exc


def _summary(
    context: dict[str, Any],
    prepared_product: dict[str, Any],
    config: dict[str, Any],
    payload: dict[str, Any] | None = None,
) -> ProductPublishSummary:
    platform = _text(context.get("platform")).lower()
    drafts = (
        prepared_product.get("drafts")
        if isinstance(prepared_product.get("drafts"), dict)
        else {}
    )
    draft = drafts.get(platform) if isinstance(drafts.get(platform), dict) else {}
    try:
        store_binding = resolve_publish_store_binding(platform, config)
    except ValueError as exc:
        raise BusinessCapabilityError(
            "PUBLISH_STORE_IDENTITY_MISSING",
            "当前店铺缺少可绑定发布确认的稳定账号身份，请先完成店铺授权测试。",
        ) from exc
    destinations = ()
    if platform == "mercadolibre" and _text(context.get("site")).upper() == "CBT":
        source_targets = (
            payload.get("sites_to_sell")
            if isinstance(payload, dict)
            and isinstance(payload.get("sites_to_sell"), list)
            else draft.get("sites_to_sell")
        )
        destinations = tuple(
            ProductPublishDestination(**target)
            for target in mercadolibre_sales_condition_basis(source_targets)
            if target.get("site_id") and target.get("logistic_type")
        )
    videos = {item["id"]: item.get("filename") or item["id"]
              for item in prepared_product.get("source", {}).get("video_pool", [])}
    sku_summaries = []
    title_entries = effective_sku_title_entries(prepared_product, draft, platform=platform)
    key = f"{platform}:{context.get('site', '')}".lower()
    for row in draft.get("sku_items", []):
        if not row.get("selected"):
            continue
        quote = row.get("pricing", {}).get("targets", {}).get(key, {})
        price = quote.get("applied_price", {})
        title_info = title_entries.get(str(row.get("sku_id") or "").strip(), {})
        sku_summaries.append(
            ProductPublishSkuSummary(
                sku_id=row["sku_id"],
                sku=row["sku"],
                title=_text(title_info.get("title")) or _text(draft.get("title")),
                title_source=_text(title_info.get("title_source")) or "draft_title",
                stock=_text(row.get("stock")),
                video_names=tuple(videos.get(key, "视频缺失") for key in video_ids(draft, row)) if platform == "yandex" else (),
                price=_text(price.get("amount")),
                currency=_text(price.get("currency")),
                destinations=tuple(
                    ProductPublishDestination(**target)
                    for target in quote.get("sites_to_sell", [])
                ),
            )
        )
    return ProductPublishSummary(
        sku_items=tuple(sku_summaries),
        grouping_mode=_text(draft.get("grouping", {}).get("mode")),
        product_id=_text(prepared_product.get("product_id")),
        draft_id=_text(context.get("draft", {}).get("draft_id")),
        platform=platform,
        site=_text(context.get("site")),
        store_identity=store_binding.identity,
        store_label=store_binding.label,
        title=_text(payload.get("title") if isinstance(payload, dict) else "")
        or _text(payload.get("family_name") if isinstance(payload, dict) else "")
        or _text(draft.get("title")),
        category_id=_text(draft.get("category_id")),
        listing_currency=_text(draft.get("listing_currency")).upper(),
        image_count=len(normalize_draft_image_refs(draft.get("images"))),
        destinations=destinations,
    )


def _load_context(
    request: ProductPublishValidateRequest,
    *,
    context: AppContext | None = None,
) -> dict[str, Any]:
    body = {
        "draft_id": request.draft_id,
        "platform": request.platform,
        "site": request.site,
    }
    try:
        loaded, error, _status = load_required_draft_publish_context(
            body,
            context=context,
        )
    except Exception as exc:
        raise BusinessCapabilityError(
            "PUBLISH_CONTEXT_LOAD_FAILED",
            f"发布上下文读取失败：{exc}",
            retryable=True,
        ) from exc
    if error is not None:
        raise BusinessCapabilityError(
            _text(error.get("error_code")) or "PUBLISH_CONTEXT_INVALID",
            _text(error.get("error")) or "发布上下文无效。",
        )
    return loaded


def _validate_adapter_payload(
    adapter: Any,
    payload: dict[str, Any],
    config: dict[str, Any],
    *,
    session: PublishValidationSession | None = None,
) -> list[Any]:
    return list(
        adapter.validate_payload(
            payload,
            config,
            allow_pending_images=True,
            session=session,
        )
        or []
    )


def evaluate_prepared_publish_context(
    publish_context: dict[str, Any],
    *,
    platform: str,
    adapter: Any,
    config: dict[str, Any],
    prepared_context: Any,
    precheck: dict[str, Any],
) -> _ValidationEvaluation:
    """对已确定的商品/类目上下文做纯 payload 编译与 digest 计算。"""

    precheck = normalize_precheck(precheck)
    prepared_product = prepared_context.product
    errors = [
        _issue(item, severity="error", default_code="PUBLISH_VALIDATION_FAILED")
        for item in precheck.get("errors") or []
    ]
    warnings = [
        _issue(item, severity="warning", default_code="PUBLISH_VALIDATION_WARNING")
        for item in precheck.get("warnings") or []
    ]
    payload: dict[str, Any] | None = None
    if not errors:
        try:
            built = adapter.build_payload(prepared_context, config)
            if not isinstance(built, dict):
                raise TypeError("payload 不是对象")
            payload = built
            payload_errors = _validate_adapter_payload(
                adapter,
                payload,
                config,
                session=getattr(prepared_context, "validation_session", None),
            )
            merged_payload_errors = PrecheckIssues()
            for item in payload_errors:
                if isinstance(item, dict):
                    merged_payload_errors.add(
                        {
                            "code": _text(item.get("code")) or "PUBLISH_PAYLOAD_INVALID",
                            "field": _text(item.get("field")) or "payload",
                            "message": _text(item.get("message")),
                            "severity": _text(item.get("severity")) or "error",
                            "next_action": _text(item.get("next_action")),
                            **{
                                key: value
                                for key, value in item.items()
                                if key not in {"code", "field", "message", "severity", "next_action"}
                            },
                        }
                    )
                else:
                    merged_payload_errors.add(
                        {
                            "code": "PUBLISH_PAYLOAD_INVALID",
                            "field": "payload",
                            "message": _text(item),
                            "severity": "error",
                        }
                    )
            errors.extend(
                _issue(
                    item,
                    severity="error",
                    default_code="PUBLISH_PAYLOAD_INVALID",
                )
                for item in merged_payload_errors.values()
            )
        except BusinessCapabilityError:
            raise
        except Exception as exc:
            errors.append(
                _issue(
                    {
                        "code": "PUBLISH_PAYLOAD_BUILD_FAILED",
                        "field": "payload",
                        "message": f"发布 payload 构造失败：{exc}",
                    },
                    severity="error",
                    default_code="PUBLISH_PAYLOAD_BUILD_FAILED",
                )
            )

    combined_precheck = {
        **precheck,
        "platform": platform,
        "ok": not errors,
        "errors": [item.model_dump() for item in errors],
        "warnings": [item.model_dump() for item in warnings],
    }
    publish_context["product"] = prepared_product
    summary = _summary(publish_context, prepared_product, config, payload)
    digest = ""
    if not errors and payload is not None:
        digest = _canonical_digest(
            product_id=summary.product_id,
            draft_id=summary.draft_id,
            platform=summary.platform,
            site=summary.site,
            store_identity=summary.store_identity,
            payload=payload,
        )
    result = ProductPublishValidationResult(
        passed=not errors and bool(digest),
        summary=summary,
        errors=errors,
        warnings=warnings,
        validation_digest=digest,
    )
    return _ValidationEvaluation(
        result=result,
        platform=platform,
        site=_text(publish_context.get("site")),
        context=publish_context,
        prepared_product=prepared_product,
        approved_payload=payload,
        precheck=combined_precheck,
    )


def evaluate_publish_validation(
    request: ProductPublishValidateRequest,
    *,
    context: AppContext | None = None,
    validation_session: PublishValidationSession | None = None,
) -> _ValidationEvaluation:
    """只读地校验当前已持久化发布事实并生成 payload digest。

    预检阶段只检查业务字段、源图可读性/外链合法性与默认图床配置就绪状态，不调用
    ``adapter.prepare_product``；水印合成与图片上传统一下沉到发布提交执行期。
    """

    active_context = context or get_context()
    load_started = time.perf_counter()
    publish_context = _load_context(request, context=active_context)
    context_load_ms = (time.perf_counter() - load_started) * 1000.0
    platform = _text(publish_context.get("platform")).lower()
    adapter = publishing_adapter_for(platform)
    if adapter is None:
        raise BusinessCapabilityError(
            "PUBLISH_PLATFORM_UNSUPPORTED",
            f"平台 {platform or request.platform} 尚未接入发布能力。",
        )
    try:
        active_session = (
            validation_session
            if validation_session is not None
            else PublishValidationSession()
        )
        active_session.record_stage_timing("context_load_ms", context_load_ms)
        if validation_session is None:
            active_session.prime_image_config(active_context)
        config = active_session.get_store_config(active_context)
        prepared_product = publish_context["product"]
        if not isinstance(prepared_product, dict):
            raise TypeError("发布上下文中的商品不是对象")
        # 一次评估只加载一次类目定义；预检与 payload 编译/校验共享同一个只读会话。
        prep_started = time.perf_counter()
        prepared_context = replace(
            prepare_publish_context(prepared_product, platform),
            validation_session=active_session,
        )
        if platform == "yandex":
            from erp_web.stores.product_store import normalize_product_fields

            prepared_context = prepared_context.with_product(
                normalize_product_fields(prepared_context.product),
                product_normalized=True,
            )
        active_session.record_stage_timing("prepare_context_ms", (time.perf_counter() - prep_started) * 1000.0)
        draft_validate_started = time.perf_counter()
        precheck = adapter.validate_draft(prepared_context, config)
        active_session.record_stage_timing("validate_draft_ms", (time.perf_counter() - draft_validate_started) * 1000.0)
        if not isinstance(precheck, dict):
            raise TypeError("平台 adapter 返回的校验结果不是对象")
    except Exception as exc:
        raise BusinessCapabilityError(
            "PUBLISH_VALIDATION_EXECUTION_FAILED",
            f"发布校验执行失败：{exc}",
            retryable=True,
        ) from exc

    payload_started = time.perf_counter()
    evaluation = evaluate_prepared_publish_context(
        publish_context,
        platform=platform,
        adapter=adapter,
        config=config,
        prepared_context=prepared_context,
        precheck=precheck,
    )
    active_session.record_stage_timing("payload_build_validate_ms", (time.perf_counter() - payload_started) * 1000.0)
    return evaluation


_BATCH_VALIDATE_MAX_WORKERS = 8


def validate_product_publish(
    request: ProductPublishValidateRequest,
    *,
    context: AppContext | None = None,
    persist_precheck: bool = False,
) -> ProductPublishValidationResult:
    """复用平台 adapter 完成草稿预检、payload 校验与摘要 digest。"""

    active_context = context or get_context()
    evaluation = evaluate_publish_validation(request, context=active_context)
    if persist_precheck:
        persist_draft_precheck_if_current(
            evaluation.context,
            evaluation.precheck,
            context=active_context,
        )
    return evaluation.result


def validate_products_publish_batch(
    request: ProductPublishValidateBatchRequest,
    *,
    context: AppContext | None = None,
    max_workers: int = _BATCH_VALIDATE_MAX_WORKERS,
    persist_precheck: bool = False,
) -> ProductPublishValidateBatchResult:
    """并发对多份草稿执行只读发布校验，并在本批内共享只读配置与本地 SKU 索引。"""

    active_context = context or get_context()
    draft_ids = list(dict.fromkeys(request.draft_ids))
    shared_session = PublishValidationSession()
    shared_session.prime_image_config(active_context)

    def _failed(draft_id: str, exc: Exception) -> ProductPublishValidateBatchItem:
        business_error = isinstance(exc, BusinessCapabilityError)
        return ProductPublishValidateBatchItem(
            draft_id=draft_id, ok=False, passed=False,
            error_code=exc.code[:120] if business_error else "PUBLISH_VALIDATION_EXECUTION_FAILED",
            error=str(exc)[:1000] if business_error else "发布校验或预检结果保存失败。",
        )

    def _run_one(
        draft_id: str,
    ) -> tuple[ProductPublishValidateBatchItem, _ValidationEvaluation | None]:
        check_cancellation()
        try:
            evaluation = evaluate_publish_validation(
                ProductPublishValidateRequest(
                    draft_id=draft_id,
                    platform=request.platform,
                    site=request.site,
                ),
                context=active_context,
                validation_session=shared_session,
            )
            result = evaluation.result
            sku_count = len(result.summary.sku_items)
            if not request.include_sku_summaries and sku_count:
                result = result.model_copy(
                    update={"summary": result.summary.model_copy(update={"sku_items": ()})}
                )
            return (
                ProductPublishValidateBatchItem(
                    draft_id=draft_id,
                    ok=True,
                    passed=result.passed,
                    sku_count=sku_count,
                    validation=result,
                ),
                evaluation if persist_precheck else None,
            )
        except RunCancelled:
            raise
        except Exception as exc:
            return _failed(draft_id, exc), None

    # 按宿主机核心数收敛并发，避免单核/低核机器多线程争抢 GIL 与 SQLite 锁。
    cpu_cap = max(1, (os.cpu_count() or 1) * 2)
    workers = min(max(1, int(max_workers or 1)), cpu_cap, len(draft_ids))
    if workers > 1:
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="publish-validate-batch") as pool:
            futures = [pool.submit(copy_context().run, _run_one, draft_id) for draft_id in draft_ids]
            outcomes = [future.result() for future in futures]
    else:
        outcomes = [_run_one(draft_id) for draft_id in draft_ids]

    # 按输入顺序回写预检，避免竞争 SQLite 写锁。一份草稿保存失败只影响该项。
    items = []
    for item, evaluation in outcomes:
        if evaluation is not None:
            check_cancellation()
            try:
                persist_draft_precheck_if_current(
                    evaluation.context,
                    evaluation.precheck,
                    context=active_context,
                )
            except RunCancelled:
                raise
            except Exception as exc:
                item = _failed(item.draft_id, exc)
        items.append(item)

    passed_count = sum(1 for item in items if item.ok and item.passed)
    error_count = sum(1 for item in items if not item.ok)
    failed_count = len(items) - passed_count - error_count
    return ProductPublishValidateBatchResult(
        total=len(items),
        passed_count=passed_count,
        failed_count=failed_count,
        error_count=error_count,
        items=items,
    )


def _ensure_draft_images_not_pending(context: AppContext, draft_id: str) -> None:
    image_batches = getattr(context, "image_batches", None)
    if image_batches is None:
        return
    images = image_batches.latest_preparation(draft_id)
    if images and images.status == "queued":
        raise BusinessCapabilityError(
            "DRAFT_IMAGES_PENDING",
            "套图仍在准备中，请先用 draft_images_wait 等待当前批次。",
            details={"draft_id": draft_id, "batch_id": images.batch_id},
        )


def request_product_publish(
    request: ProductPublishRequest,
    *,
    publishing_bus: PublishingBusLike | None = None,
    context: AppContext | None = None,
    precomputed_evaluation: _ValidationEvaluation | None = None,
) -> ProductPublishRequestResult:
    """重校验确认 digest 后，以可信幂等键提交 PublishingBus。"""

    validation_request = ProductPublishValidateRequest(
        draft_id=request.draft_id,
        platform=request.platform,
        site=request.site,
    )
    active_context = context or get_context()
    if precomputed_evaluation is None:
        _ensure_draft_images_not_pending(active_context, request.draft_id)
    bus = publishing_bus or active_context.publishing_bus
    recovery_context = (
        precomputed_evaluation.context
        if precomputed_evaluation is not None
        else _load_context(
            validation_request,
            context=active_context,
        )
    )
    recovery_product = (
        recovery_context.get("product")
        if isinstance(recovery_context.get("product"), dict)
        else {}
    )
    try:
        recovered = bus.recover_publish_job(
            idempotency_key=request.idempotency_key,
            product_id=_text(recovery_product.get("product_id")),
            draft_id=request.draft_id,
            validation_digest=request.confirmation.validation_digest,
            platform=_text(recovery_context.get("platform")).lower(),
            site=_text(recovery_context.get("site")),
        )
    except Exception as exc:
        raise BusinessCapabilityError(
            _text(getattr(exc, "code", "")) or "PUBLISH_RECOVERY_FAILED",
            _text(exc) or "发布任务恢复失败。",
            retryable=not bool(_text(getattr(exc, "code", ""))),
        ) from exc
    if recovered is not None:
        job_id = _text(recovered.get("job_id"))
        if not job_id:
            raise BusinessCapabilityError(
                "PUBLISH_JOB_ID_MISSING",
                "PublishingBus 恢复的任务缺少 job_id。",
            )
        return ProductPublishRequestResult(
            job_id=job_id,
            draft_id=request.draft_id,
            platform=_text(recovery_context.get("platform")).lower(),
            status=_text(recovered.get("status")) or "queued",
            idempotent_replay=True,
        )

    evaluation = (
        precomputed_evaluation
        if precomputed_evaluation is not None
        else evaluate_publish_validation(
            validation_request,
            context=active_context,
        )
    )
    if not evaluation.result.passed:
        raise BusinessCapabilityError(
            "PUBLISH_VALIDATION_FAILED",
            "发布条件已不满足，请修复校验错误后重新确认。",
        )
    if not hmac.compare_digest(
        evaluation.result.validation_digest,
        request.confirmation.validation_digest,
    ):
        raise BusinessCapabilityError(
            "PUBLISH_CONFIRMATION_STALE",
            "商品或发布 payload 已变化，原发布确认已失效。",
        )

    if evaluation.approved_payload is None:
        raise BusinessCapabilityError(
            "PUBLISH_PAYLOAD_MISSING",
            "发布校验未生成可绑定的 payload。",
        )
    req_started = time.perf_counter()
    cas_writeback_ms = 0.0
    queue_check_ms = 0.0
    enqueue_ms = 0.0
    try:
        # 短锁按版本 CAS 回写派生预检投影，不重建全库商品/草稿索引，避免覆盖并发编辑。
        cas_started = time.perf_counter()
        try:
            persisted = persist_draft_precheck_if_current(
                evaluation.context,
                evaluation.precheck,
                context=active_context,
            )
        except Exception as exc:
            raise BusinessCapabilityError(
                "PUBLISH_PRECHECK_PERSIST_FAILED", f"发布预检落盘失败：{exc}", retryable=True,
            ) from exc
        cas_writeback_ms = (time.perf_counter() - cas_started) * 1000.0
        if not persisted:
            raise BusinessCapabilityError(
                "PUBLISH_CONFIRMATION_STALE",
                "草稿在发布提交期间已被修改或已不存在，原发布确认已失效，请重新预检并确认。",
            )
        check_started = time.perf_counter()
        refreshed = _load_context(validation_request, context=active_context)
        product = refreshed["product"]
        try:
            eligible = active_context.products.publish_queue_platforms(product, [evaluation.platform])
        except Exception as exc:
            raise BusinessCapabilityError(
                "PUBLISH_QUEUE_CHECK_FAILED", f"发布队列准入检查失败：{exc}", retryable=True,
            ) from exc
        queue_check_ms = (time.perf_counter() - check_started) * 1000.0
        if evaluation.platform not in eligible:
            raise BusinessCapabilityError("PUBLISH_QUEUE_NOT_READY", "当前草稿未通过发布队列准入。")
        enqueue_started = time.perf_counter()
        result = bus.enqueue(
            product,
            [evaluation.platform],
            targets={
                evaluation.platform: {
                    "draft_id": request.draft_id,
                    "site": evaluation.site,
                    "product_id": _text(product.get("product_id")),
                }
            },
            idempotency_key=request.idempotency_key,
            approved_publications={
                evaluation.platform: {
                    "payload": evaluation.approved_payload,
                    "validation_digest": evaluation.result.validation_digest,
                    "store_identity": evaluation.result.summary.store_identity,
                }
            },
        )
        enqueue_ms = (time.perf_counter() - enqueue_started) * 1000.0
    except BusinessCapabilityError:
        raise
    except Exception as exc:
        raise BusinessCapabilityError(
            _text(getattr(exc, "code", "")) or "PUBLISH_ENQUEUE_FAILED",
            _text(exc) or "发布任务提交失败。",
            retryable=not bool(_text(getattr(exc, "code", ""))),
        ) from exc
    job_id = _text(result.get("job_id"))
    if not job_id:
        raise BusinessCapabilityError(
            "PUBLISH_JOB_ID_MISSING",
            "PublishingBus 未返回 job_id。",
        )
    logger.info(
        "publish_stage_timing op=request_enqueue draft_id=%s platform=%s cas_writeback_ms=%.2f queue_check_ms=%.2f enqueue_ms=%.2f total_ms=%.2f",
        request.draft_id,
        evaluation.platform,
        cas_writeback_ms,
        queue_check_ms,
        enqueue_ms,
        (time.perf_counter() - req_started) * 1000.0,
    )
    return ProductPublishRequestResult(
        job_id=job_id,
        draft_id=request.draft_id,
        platform=evaluation.platform,
        status=_text(result.get("status")) or "queued",
        idempotent_replay=bool(result.get("idempotent_replay") or result.get("reused")),
    )


@dataclass(frozen=True)
class PublishCapabilityScope:
    """发布 Capability 的可信依赖边界。"""

    context: AppContext
    publishing_bus: PublishingBusLike


PRODUCT_PUBLISH_VALIDATE_TOOL = "product_publish_validate"
PRODUCT_PUBLISH_VALIDATE_BATCH_TOOL = "product_publish_validate_batch"
PRODUCT_PUBLISH_REQUEST_TOOL = "product_publish_request"
PRODUCT_PUBLISH_REQUEST_BATCH_TOOL = "product_publish_request_batch"


@ai_tool(
    name=PRODUCT_PUBLISH_VALIDATE_TOOL,
    description=(
        "对草稿目标市场执行确定性发布校验，检查业务字段、源图与图床配置就绪状态，返回摘要、校验错误与 "
        "validation_digest；不上传图片、不提交发布，也不修改业务字段，写权限会话下同步派生预检进度供草稿箱展示。"
        "通过后可直接提交发布（水印合成与图片上传在提交发布时自动完成）。"
    ),
    permission="product.publish",
    side_effect="none",
    recovery_policy="retry_safe",
    version="1",
)
def product_publish_validate(
    request: ProductPublishValidateRequest,
    scope: Annotated[PublishCapabilityScope, Injected()],
    execution: Annotated[AiExecutionContext, Injected()],
) -> ProductPublishValidationResult:
    return validate_product_publish(
        request,
        context=scope.context,
        persist_precheck=bool(execution.allow_write),
    )


@ai_tool(
    name=PRODUCT_PUBLISH_VALIDATE_BATCH_TOOL,
    description=(
        "批量并发对多份草稿执行发布校验，在服务端共享配置与本地 SKU 索引缓存并返回逐草稿预检摘要、错误与 digest；"
        "多份草稿统一预检优先调用本工具，避免在脚本里高并发循环调用单个 product_publish_validate。"
        "不上传图片、不提交发布，也不修改业务字段；写权限会话下按版本 CAS 同步派生预检进度供草稿箱展示。"
    ),
    permission="product.publish",
    side_effect="none",
    recovery_policy="retry_safe",
    version="1",
)
def product_publish_validate_batch(
    request: ProductPublishValidateBatchRequest,
    scope: Annotated[PublishCapabilityScope, Injected()],
    execution: Annotated[AiExecutionContext, Injected()],
) -> ProductPublishValidateBatchResult:
    return validate_products_publish_batch(
        request,
        context=scope.context,
        persist_precheck=bool(execution.allow_write),
    )


def _approval_snapshot_from_evaluation(
    evaluation: _ValidationEvaluation,
) -> ToolApprovalSnapshot:
    if not evaluation.result.passed:
        raise BusinessCapabilityError(
            "PUBLISH_VALIDATION_FAILED",
            "发布条件当前不满足，请修复校验错误后重试。",
            details={"validation": evaluation.result.model_dump(mode="json")},
        )
    summary = evaluation.result.summary
    video_skus = sum(bool(item.video_names) for item in summary.sku_items)
    destination_rows = [
        item.model_dump(mode="json", exclude_none=True) for item in summary.destinations
    ]
    destination_text = "、".join(
        f"{item.site_id}/{item.logistic_type}" for item in summary.destinations
    )
    return ToolApprovalSnapshot(
        summary=(
            f"发布草稿 {summary.draft_id} 到 {summary.platform}："
            f"《{summary.title}》，{len(summary.sku_items)} 个 SKU"
            f"，图片 {summary.image_count} 张"
            + (f"，其中 {video_skus} 个 SKU 含视频" if video_skus else "")
            + (f"，销售目标 {destination_text}" if destination_text else "")
        ),
        canonical_payload={
            "destinations": destination_rows,
            "draft_id": summary.draft_id,
            "image_count": summary.image_count,
            "listing_currency": summary.listing_currency,
            "platform": summary.platform,
            "product_id": summary.product_id,
            "site": summary.site,
            "sku_items": [item.model_dump(mode="json") for item in summary.sku_items],
            "grouping_mode": summary.grouping_mode,
            "store_identity": summary.store_identity,
            "title": summary.title,
            "validation_digest": evaluation.result.validation_digest,
        },
    )


def _publish_request_approval_snapshot(
    request: ProductPublishCapabilityRequest,
    scope: PublishCapabilityScope,
) -> ToolApprovalSnapshot:
    """服务端生成的发布审批快照：冻结发布校验摘要与 validation_digest。

    审批页面展示它与执行真正提交的内容同源；任务创建与执行复核两个时点
    都重算它，任何草稿/配置/payload 变化都会使旧审批失效。
    """

    started = time.perf_counter()
    _ensure_draft_images_not_pending(scope.context, request.draft_id)
    session = PublishValidationSession()
    session.prime_image_config(scope.context)
    evaluation = evaluate_publish_validation(
        ProductPublishValidateRequest(
            draft_id=request.draft_id,
            platform=request.platform,
            site=request.site,
        ),
        context=scope.context,
        validation_session=session,
    )
    snapshot = _approval_snapshot_from_evaluation(evaluation)
    logger.info(
        "publish_stage_timing op=approval_snapshot draft_count=1 total_ms=%.2f session=%s",
        (time.perf_counter() - started) * 1000.0,
        session.timing_snapshot(),
    )
    return snapshot


def _evaluate_publish_batch(
    request: ProductPublishBatchCapabilityRequest,
    scope: PublishCapabilityScope,
) -> tuple[list[_ValidationEvaluation], ToolApprovalSnapshot, PublishValidationSession]:
    """在单次批量审批准备或获批执行期共用一个 PublishValidationSession 评估全部显式目标。"""
    session = PublishValidationSession()
    session.prime_image_config(scope.context)
    evaluations: list[_ValidationEvaluation] = []
    item_snapshots: list[ToolApprovalSnapshot] = []
    failed_items: list[dict[str, Any]] = []
    resolved_targets: set[tuple[str, str, str]] = set()

    for item in request.items:
        check_cancellation()
        try:
            _ensure_draft_images_not_pending(scope.context, item.draft_id)
            evaluation = evaluate_publish_validation(
                ProductPublishValidateRequest(
                    draft_id=item.draft_id,
                    platform=item.platform,
                    site=item.site,
                ),
                context=scope.context,
                validation_session=session,
            )
            resolved_key = (
                evaluation.result.summary.draft_id,
                evaluation.platform,
                evaluation.site.upper(),
            )
            if resolved_key in resolved_targets:
                raise BusinessCapabilityError(
                    "PUBLISH_BATCH_DUPLICATE_TARGET",
                    f"批量发布目标重复：{evaluation.result.summary.draft_id}（{evaluation.platform}/{evaluation.site}）。",
                )
            resolved_targets.add(resolved_key)
            snap = _approval_snapshot_from_evaluation(evaluation)
            evaluations.append(evaluation)
            item_snapshots.append(snap)
        except BusinessCapabilityError as exc:
            failed_items.append({
                "draft_id": item.draft_id,
                "platform": item.platform,
                "site": item.site,
                "error_code": exc.code,
                "error": str(exc),
                **({"validation": exc.details["validation"]} if isinstance(exc.details, dict) and "validation" in exc.details else {}),
            })

    if failed_items:
        # 绝不偷偷剔除失败项后放行其余项；任何一项未通过校验则整批拒绝生成审批快照或执行。
        raise BusinessCapabilityError(
            "PUBLISH_VALIDATION_FAILED",
            f"批量发布校验未全部通过（{len(failed_items)}/{len(request.items)} 份草稿未满足发布条件），未提交任何发布任务。",
            details={
                "total": len(request.items),
                "failed_count": len(failed_items),
                "failed_items": failed_items,
            },
        )

    header = f"批量发布 {len(item_snapshots)} 份草稿到后台队列：\n"
    body_lines = "\n".join(snap.summary for snap in item_snapshots)
    summary_text = (header + body_lines)[:2000]
    snapshot = ToolApprovalSnapshot(
        summary=summary_text,
        canonical_payload={
            "items": [snap.canonical_payload for snap in item_snapshots],
        },
    )
    return evaluations, snapshot, session


def _publish_batch_approval_snapshot(
    request: ProductPublishBatchCapabilityRequest,
    scope: PublishCapabilityScope,
) -> ToolApprovalSnapshot:
    started = time.perf_counter()
    _, snapshot, session = _evaluate_publish_batch(request, scope)
    logger.info(
        "publish_stage_timing op=batch_approval_snapshot draft_count=%d total_ms=%.2f session=%s",
        len(request.items),
        (time.perf_counter() - started) * 1000.0,
        session.timing_snapshot(),
    )
    return snapshot


def _batch_item_idempotency_key(
    operation_key: str,
    *,
    draft_id: str,
    platform: str,
    site: str,
) -> str:
    raw = f"{operation_key}|{draft_id}|{platform}|{site}".encode("utf-8")
    return "publish-batch:" + hashlib.sha256(raw).hexdigest()


def _extract_trusted_approval_context(execution: AiExecutionContext) -> tuple[str, str, str, Any]:
    from datetime import datetime

    operation_key = str(
        execution.idempotency_context.get("operation_key") or ""
    ).strip()
    if not operation_key:
        raise BusinessCapabilityError(
            "PUBLISH_OPERATION_KEY_REQUIRED",
            "发布请求缺少可信 operation_key。",
        )
    conversation_id = str(execution.business_scope.get("conversation_id") or "").strip()
    tool_call_id = str(execution.business_scope.get("tool_call_id") or "").strip()
    confirmed_at_raw = str(
        execution.business_scope.get("approval_confirmed_at") or ""
    ).strip()
    if not conversation_id or not tool_call_id or not confirmed_at_raw:
        raise BusinessCapabilityError(
            "PUBLISH_APPROVAL_CONTEXT_REQUIRED",
            "发布请求缺少可信审批上下文。",
        )
    try:
        confirmed_at = datetime.fromisoformat(confirmed_at_raw)
    except ValueError as exc:
        raise BusinessCapabilityError(
            "PUBLISH_APPROVAL_CONTEXT_INVALID",
            "发布审批确认时间无效。",
        ) from exc
    return operation_key, conversation_id, tool_call_id, confirmed_at


@ai_tool(
    name=PRODUCT_PUBLISH_REQUEST_TOOL,
    description=(
        "将发布任务提交到后台队列；按服务端审批模式批准后执行，"
        "执行时会重新校验并核对冻结的审批快照。"
        "返回 job_id 即表示提交成功，本次发布操作到此结束；"
        "向用户汇报已提交，不等待或主动轮询平台发布结果。"
    ),
    permission="product.publish",
    side_effect="write",
    approval_required=True,
    approval_snapshot=_publish_request_approval_snapshot,
    idempotency="required",
    idempotency_keys=("operation_key",),
    recovery_policy="idempotent",
    version="1",
)
def product_publish_request(
    request: ProductPublishCapabilityRequest,
    scope: Annotated[PublishCapabilityScope, Injected()],
    execution: Annotated[AiExecutionContext, Injected()],
) -> ProductPublishRequestResult:
    started = time.perf_counter()
    operation_key, conversation_id, tool_call_id, confirmed_at = _extract_trusted_approval_context(execution)
    _ensure_draft_images_not_pending(scope.context, request.draft_id)
    session = PublishValidationSession()
    session.prime_image_config(scope.context)
    evaluation = evaluate_publish_validation(
        ProductPublishValidateRequest(
            draft_id=request.draft_id,
            platform=request.platform,
            site=request.site,
        ),
        context=scope.context,
        validation_session=session,
    )
    snapshot = _approval_snapshot_from_evaluation(evaluation)
    verify_started = time.perf_counter()
    verify_execution_approval(
        execution,
        snapshot=snapshot,
        capability_name=PRODUCT_PUBLISH_REQUEST_TOOL,
        capability_version="1",
        stale_code="PUBLISH_CONFIRMATION_STALE",
    )
    verify_ms = (time.perf_counter() - verify_started) * 1000.0
    validation_digest = str(snapshot.canonical_payload.get("validation_digest") or "")
    result = request_product_publish(
        ProductPublishRequest(
            draft_id=request.draft_id,
            platform=request.platform,
            site=request.site,
            idempotency_key=operation_key,
            confirmation=PublishRequestConfirmation(
                conversation_id=conversation_id,
                tool_call_id=tool_call_id,
                validation_digest=validation_digest,
                confirmed_at=confirmed_at,
            ),
        ),
        publishing_bus=scope.publishing_bus,
        context=scope.context,
        precomputed_evaluation=evaluation,
    )
    logger.info(
        "publish_stage_timing op=product_publish_request draft_count=1 verify_ms=%.2f total_ms=%.2f session=%s",
        verify_ms,
        (time.perf_counter() - started) * 1000.0,
        session.timing_snapshot(),
    )
    return result


@ai_tool(
    name=PRODUCT_PUBLISH_REQUEST_BATCH_TOOL,
    description=(
        "将多份显式草稿通过单份原生审批批量提交到发布队列；审批准备期与获批执行期各共用一次只读校验会话，"
        "逐项保留独立摘要、validation_digest、幂等键与逐草稿 Job 回执。"
        "任何一项未通过校验或审批后发生漂移均拒绝整批提交，不会跳过失败项发布其余草稿。"
        "返回逐项 job_id 即表示对应草稿已入队，不等待或主动轮询平台发布终态。"
    ),
    permission="product.publish",
    side_effect="write",
    approval_required=True,
    approval_snapshot=_publish_batch_approval_snapshot,
    idempotency="required",
    idempotency_keys=("operation_key",),
    recovery_policy="idempotent",
    version="1",
)
def product_publish_request_batch(
    request: ProductPublishBatchCapabilityRequest,
    scope: Annotated[PublishCapabilityScope, Injected()],
    execution: Annotated[AiExecutionContext, Injected()],
) -> ProductPublishBatchResult:
    started = time.perf_counter()
    operation_key, conversation_id, tool_call_id, confirmed_at = _extract_trusted_approval_context(execution)
    evaluations, snapshot, session = _evaluate_publish_batch(request, scope)
    verify_started = time.perf_counter()
    verify_execution_approval(
        execution,
        snapshot=snapshot,
        capability_name=PRODUCT_PUBLISH_REQUEST_BATCH_TOOL,
        capability_version="1",
        stale_code="PUBLISH_CONFIRMATION_STALE",
    )
    verify_ms = (time.perf_counter() - verify_started) * 1000.0

    receipts: list[ProductPublishBatchItemResult] = []
    for item, evaluation in zip(request.items, evaluations, strict=True):
        check_cancellation()
        summary = evaluation.result.summary
        item_key = _batch_item_idempotency_key(
            operation_key,
            draft_id=summary.draft_id,
            platform=evaluation.platform,
            site=evaluation.site,
        )
        try:
            enqueued = request_product_publish(
                ProductPublishRequest(
                    draft_id=item.draft_id,
                    platform=item.platform,
                    site=item.site,
                    idempotency_key=item_key,
                    confirmation=PublishRequestConfirmation(
                        conversation_id=conversation_id,
                        tool_call_id=tool_call_id,
                        validation_digest=evaluation.result.validation_digest,
                        confirmed_at=confirmed_at,
                    ),
                ),
                publishing_bus=scope.publishing_bus,
                context=scope.context,
                precomputed_evaluation=evaluation,
            )
            receipts.append(
                ProductPublishBatchItemResult(
                    draft_id=enqueued.draft_id,
                    platform=enqueued.platform,
                    site=evaluation.site,
                    accepted=True,
                    job_id=enqueued.job_id,
                    status=enqueued.status,
                    idempotent_replay=enqueued.idempotent_replay,
                )
            )
        except BusinessCapabilityError as exc:
            receipts.append(
                ProductPublishBatchItemResult(
                    draft_id=summary.draft_id,
                    platform=evaluation.platform,
                    site=evaluation.site,
                    accepted=False,
                    error_code=exc.code[:120],
                    error=str(exc)[:1000],
                )
            )

    accepted_count = sum(1 for row in receipts if row.accepted)
    failed_count = len(receipts) - accepted_count
    logger.info(
        "publish_stage_timing op=product_publish_request_batch draft_count=%d accepted=%d failed=%d verify_ms=%.2f total_ms=%.2f session=%s",
        len(receipts),
        accepted_count,
        failed_count,
        verify_ms,
        (time.perf_counter() - started) * 1000.0,
        session.timing_snapshot(),
    )
    return ProductPublishBatchResult(
        total=len(receipts),
        accepted_count=accepted_count,
        failed_count=failed_count,
        items=receipts,
        summary=f"批量发布共 {len(receipts)} 份草稿，已入队 {accepted_count} 份，未入队 {failed_count} 份；入队不代表平台已发布生效。",
    )


PUBLISH_AI_CAPABILITIES = (
    product_publish_validate,
    product_publish_validate_batch,
    product_publish_request,
    product_publish_request_batch,
)


__all__ = [
    "PRODUCT_PUBLISH_REQUEST_BATCH_TOOL",
    "PRODUCT_PUBLISH_REQUEST_TOOL",
    "PRODUCT_PUBLISH_VALIDATE_BATCH_TOOL",
    "PRODUCT_PUBLISH_VALIDATE_TOOL",
    "PUBLISH_AI_CAPABILITIES",
    "PublishCapabilityScope",
    "PublishingBusLike",
    "evaluate_prepared_publish_context",
    "evaluate_publish_validation",
    "product_publish_request",
    "product_publish_request_batch",
    "product_publish_validate",
    "product_publish_validate_batch",
    "request_product_publish",
    "validate_product_publish",
    "validate_products_publish_batch",
]
