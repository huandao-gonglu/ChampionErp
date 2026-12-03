"""发布用例编排。

HTTP facade 只负责传入请求字典；本模块拥有发布预检、真实发布与队列准入。
所有入口都先解析平台注册的发布适配器，未实现平台不会写日志、生成 artifact
或创建发布任务。
"""

from __future__ import annotations

from datetime import datetime, timezone
import uuid
from typing import Any

from pydantic import ValidationError

from erp_web.context import get_context
from erp_web.schemas.api import ApiResponse
from erp_web.schemas.publish_capabilities import (
    ProductPublishRequest,
    PublishRequestConfirmation,
)
from erp_web.services.capability_errors import BusinessCapabilityError

from . import publish_logs_runtime
from .collect_helpers import collect_time_iso
from .draft_publish_context import (
    load_required_draft_publish_context,
    save_draft_precheck_result,
)
from .publish_adapter import (
    get_publishing_bus,
    publishing_adapter_for,
    unsupported_publish_response,
)
from .publish_capabilities import (
    evaluate_prepared_publish_context,
    request_product_publish,
)
from .publish_context import prepare_publish_context

ResponseWithStatus = tuple[ApiResponse, int]


def _requested_platform(body: dict[str, Any], default: str = "") -> str:
    return str(body.get("platform") or default).strip().lower()


def _unsupported_if_explicit(
    body: dict[str, Any],
    *,
    default: str = "",
) -> ResponseWithStatus | None:
    platform = _requested_platform(body, default)
    if platform and publishing_adapter_for(platform) is None:
        return unsupported_publish_response(platform), 501
    return None


def _unsupported_context_response(context: dict[str, Any]) -> ResponseWithStatus | None:
    platform = str(context["platform"]).strip().lower()
    if publishing_adapter_for(platform) is not None:
        return None
    return {
        **unsupported_publish_response(platform),
        "draft": context.get("draft") or {},
        "target": context.get("target") or {},
    }, 501


def precheck_publish_payload(body: dict[str, Any]) -> ResponseWithStatus:
    """统一发布预检：检查业务字段、源图与图床配置，通过时直接返回摘要、payload 预览与 digest。"""

    unsupported = _unsupported_if_explicit(body)
    if unsupported:
        return unsupported
    context, error_response, status = load_required_draft_publish_context(body)
    if error_response:
        return error_response, status
    unsupported = _unsupported_context_response(context)
    if unsupported:
        return unsupported
    config = get_context().config.load_store_config()
    platform = str(context["platform"])
    site = str(context["site"])
    adapter = publishing_adapter_for(platform)
    if adapter is None:
        return unsupported_publish_response(platform), 501
    prepared_context = prepare_publish_context(context["product"], platform)
    precheck = adapter.validate_draft(prepared_context, config)
    response: dict[str, Any] = {
        "ok": True,
        "platform": platform,
        "site": site,
        "target": context["target"],
        "targets": context["targets"],
    }
    if precheck.get("ok") is True and not precheck.get("errors"):
        try:
            evaluation = evaluate_prepared_publish_context(
                context,
                platform=platform,
                adapter=adapter,
                config=config,
                prepared_context=prepared_context,
                precheck=precheck,
            )
        except BusinessCapabilityError as exc:
            precheck = {
                **precheck,
                "ok": False,
                "errors": [
                    {
                        "code": exc.code,
                        "field": "auth" if exc.code == "PUBLISH_STORE_IDENTITY_MISSING" else "payload",
                        "message": str(exc),
                        "severity": "error",
                        "next_action": "请先完成店铺授权测试或修复草稿字段后重新预检",
                    }
                ],
            }
            saved = save_draft_precheck_result(context, precheck)
            response.update(
                {
                    "platforms": {platform: precheck},
                    "draft": saved["draft"],
                    "productContext": saved["productContext"],
                    "productsIndex": saved["productsIndex"],
                    "draftsIndex": saved["draftsIndex"],
                }
            )
            return response, 200
        saved = save_draft_precheck_result(evaluation.context, evaluation.precheck)
        response.update(
            {
                "platforms": {platform: evaluation.precheck},
                "draft": saved["draft"],
                "productContext": saved["productContext"],
                "productsIndex": saved["productsIndex"],
                "draftsIndex": saved["draftsIndex"],
            }
        )
        if evaluation.result.passed and evaluation.approved_payload is not None:
            payload = publish_logs_runtime._sanitize_for_log(
                dict(evaluation.approved_payload)
            )
            payload_path, _ = publish_logs_runtime.append_platform_publish_log(
                evaluation.prepared_product,
                platform,
                "payload_preview",
                collect_time_iso(),
                payload,
                {"ok": True, "status": "payload_preview"},
                next_action="预检通过，确认发布后将自动完成水印处理与图片上传",
            )
            response.update(
                {
                    "status": "ready",
                    "payload": payload,
                    "summary": evaluation.result.summary.model_dump(mode="json", exclude_none=True),
                    "validation_digest": evaluation.result.validation_digest,
                    "warnings": [item.model_dump() for item in evaluation.result.warnings],
                    "path": payload_path,
                }
            )
        return response, 200

    saved = save_draft_precheck_result(context, precheck)
    response.update(
        {
            "platforms": {platform: precheck},
            "draft": saved["draft"],
            "productContext": saved["productContext"],
            "productsIndex": saved["productsIndex"],
            "draftsIndex": saved["draftsIndex"],
        }
    )
    return response, 200


def reconcile_publish_job(body: dict[str, Any]) -> ResponseWithStatus:
    """手动检查一次发布结果，不重放发布写请求。"""

    job_id = str(body.get("job_id") or "").strip()
    platform = _requested_platform(body)
    try:
        trigger = str(body.get("trigger") or "manual")
        if trigger != "manual":
            raise ValueError("发布结果仅支持手动查询。")
        result = get_publishing_bus().check_publish_result(
            job_id,
            platform,
            trigger=trigger,
        )
        return result, 200
    except FileNotFoundError as exc:
        return {
            "ok": False,
            "error": str(exc),
            "error_code": "PUBLISH_JOB_NOT_FOUND",
        }, 404
    except ValueError as exc:
        return {
            "ok": False,
            "error": str(exc),
            "error_code": "PUBLISH_RECONCILIATION_NOT_AVAILABLE",
        }, 409
    except RuntimeError as exc:
        return {
            "ok": False,
            "error": str(exc),
            "error_code": "PUBLISH_RECONCILIATION_CONFLICT",
        }, 409
    except Exception as exc:
        return {
            "ok": False,
            "error": str(exc),
            "error_code": "PUBLISH_RECONCILIATION_FAILED",
        }, 502


def retry_publish_job(body: dict[str, Any]) -> ResponseWithStatus:
    try:
        return get_publishing_bus().retry(body["job_id"], body["platform"]), 200
    except FileNotFoundError as exc:
        return {"ok": False, "error": str(exc), "error_code": "PUBLISH_JOB_NOT_FOUND"}, 404
    except ValueError as exc:
        return {"ok": False, "error": str(exc), "error_code": "PUBLISH_RETRY_NOT_AVAILABLE"}, 409


def enqueue_publish_job(body: dict[str, Any]) -> ResponseWithStatus:
    """人工确认入队：必须携带显式确认与预览 digest。

    可信 idempotency key 与确认时间只由服务端生成；客户端不能提交幂等键，
    也不能伪造 ``confirmed_at``。入队统一走 ``request_product_publish()``，
    由其重校验 digest 并写入 ``approved_publications``。
    """

    unsupported = _unsupported_if_explicit(body)
    if unsupported:
        return unsupported
    context, error_response, status = load_required_draft_publish_context(body)
    if error_response:
        return error_response, status
    unsupported = _unsupported_context_response(context)
    if unsupported:
        return unsupported

    platform = str(context["platform"])
    draft_id = str(context["draft"].get("draft_id") or "")
    site = str(context["site"] or "")
    validation_digest = str(body.get("validation_digest") or "").strip().lower()
    confirmed = bool(
        body.get("confirm") or body.get("confirmed") or body.get("confirm_publish")
    )
    if not confirmed or not validation_digest:
        return {
            "ok": False,
            "error": "发布任务需要显式确认（confirm）与预检返回的 validation_digest。",
            "error_code": "PUBLISH_CONFIRMATION_REQUIRED",
            "draft_id": draft_id,
            "target": context["target"],
        }, 400

    # 服务端生成可信幂等键；conversation_id 复用同一 key 作为确认归属标识。
    idempotency_key = f"manual:{uuid.uuid4().hex}"
    try:
        request = ProductPublishRequest(
            draft_id=draft_id,
            platform=platform,
            site=site,
            idempotency_key=idempotency_key,
            confirmation=PublishRequestConfirmation(
                conversation_id=idempotency_key,
                tool_call_id="manual_enqueue",
                validation_digest=validation_digest,
                confirmed_at=datetime.now(timezone.utc),
            ),
        )
    except ValidationError as exc:
        return {
            "ok": False,
            "error": f"发布请求无效：{exc}",
            "error_code": "PUBLISH_REQUEST_INVALID",
            "draft_id": draft_id,
            "target": context["target"],
        }, 400

    try:
        result = request_product_publish(request)
    except BusinessCapabilityError as exc:
        status_code = (
            409
            if exc.code
            in {
                "PUBLISH_CONFIRMATION_STALE",
                "PUBLISH_IDEMPOTENCY_CONFLICT",
            }
            else 400
        )
        return {
            "ok": False,
            "error": str(exc),
            "error_code": exc.code,
            "draft_id": draft_id,
            "target": context["target"],
        }, status_code

    return {
        "ok": True,
        "job_id": result.job_id,
        "status": result.status,
        "platform": result.platform,
        "draft_id": result.draft_id,
        "idempotent_replay": result.idempotent_replay,
        "eligible_platforms": [result.platform],
        "rejected_platforms": [],
        "target": context["target"],
    }, 200


__all__ = [
    "retry_publish_job",
    "enqueue_publish_job",
    "precheck_publish_payload",
    "reconcile_publish_job",
]
