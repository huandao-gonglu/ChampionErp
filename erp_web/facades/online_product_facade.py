"""在线管理 HTTP 与领域服务的薄边界。"""
from __future__ import annotations

from typing import Any
from pydantic import ValidationError
from erp_web.context import get_context
from erp_web.marketplaces.publisher import PublishAdapterError
from erp_web.schemas.online_products import ListingSelection, OnlineConflictResponse, OnlineAttributeQuery, RefreshDetailRequest, RefreshStatusRequest
from erp_web.schemas.ozon_template_export import OzonCommissionCommand
from erp_web.services.ozon_export_ai_fill import OzonExportAiFiller
from erp_web.stores.online_product_store import OnlineConflict


def read(query: dict[str, str]) -> dict[str, Any]:
    service = get_context().online_products
    if query.get("job_id"):
        return service.job_detail(query["job_id"])
    if query.get("id"):
        return service.detail(query["id"])
    try:
        page = max(1, int(query.get("page") or 1))
    except ValueError:
        page = 1
    return service.list(
        query.get("platform") or "mercadolibre",
        query=query.get("q", ""),
        status=query.get("status", ""),
        market=query.get("market", ""),
        page=page,
        catalog=query.get("catalog", "current"),
        warehouse_id=query.get("warehouse_id", ""),
        stock_state=query.get("stock_state", ""),
        issue_state=query.get("issue_state", ""),
        price_state=query.get("price_state", ""),
        group_kind=query.get("group_kind", ""),
        list_only=query.get("view") == "list",
    )


def read_yandex_shop_names(query: dict[str, str]) -> dict[str, Any]:
    account = query.get("account_id", "").strip()
    if not account:
        raise ValueError("缺少在线商品账号")
    return {"ok": True, "names": get_context().online_products.yandex_shop_names(account)}


def read_source_images(query: dict[str, str]) -> dict[str, Any]:
    listing_id = query.get("listing_id", "").strip()
    if not listing_id:
        raise ValueError("listing_id 不能为空")
    return get_context().online_products.source_images(listing_id)


def read_attributes(query: dict[str, str]) -> dict[str, Any]:
    return get_context().online_products.attribute_options(OnlineAttributeQuery.model_validate(query))


def ozon_commission(body: dict[str, Any]) -> tuple[dict[str, Any], int]:
    try:
        cmd = OzonCommissionCommand.model_validate(body["command"])
        context = get_context()
        recommend = (OzonExportAiFiller.from_context(context).recommend_commission
                     if cmd.action == "recommend" else None)
        return context.ozon_commissions.execute(cmd, recommend=recommend), 200
    except ValidationError:
        return {"ok": False, "error": "请检查佣金操作参数及文件大小"}, 400
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}, 400
    except (OSError, RuntimeError) as exc:
        return {"ok": False, "error": f"佣金操作失败：{exc}"}, 502


def export_ozon(body: dict[str, Any], *, download: bool = False) -> tuple[dict[str, Any], int]:
    try:
        service = get_context().online_products.ozon_export
        return (service.download(body) if download else service.preview(body)), 200
    except OnlineConflict as exc:
        return OnlineConflictResponse(error=str(exc), conflict_job_id=exc.job_id).model_dump(exclude_none=True), 409
    except (ValueError, ValidationError) as exc:
        return {"ok": False, "error": str(exc), "error_code": "OZON_EXPORT_INVALID"}, 400


def export_ozon_ai_fill(body: dict[str, Any]) -> tuple[dict[str, Any], int]:
    try:
        service = get_context().online_products.ozon_export
        return service.ai_fill(body), 200
    except OnlineConflict as exc:
        return OnlineConflictResponse(error=str(exc), conflict_job_id=exc.job_id).model_dump(exclude_none=True), 409
    except (ValueError, ValidationError) as exc:
        return {"ok": False, "error": str(exc), "error_code": "OZON_EXPORT_INVALID"}, 400
    except (RuntimeError, TimeoutError, OSError) as exc:
        return {"ok": False, "error": f"AI 属性补全失败：{exc}", "error_code": "OZON_EXPORT_AI_ERROR"}, 502


def mutate(action: str, body: dict[str, Any]) -> tuple[dict[str, Any], int]:
    service = get_context().online_products
    try:
        if action == "sync":
            result = service.sync(body["platform"], body["idempotency_key"], catalog=body.get("catalog", "current"), mode=body.get("mode", "full"))
        elif action == "selection":
            selection = ListingSelection.model_validate(body)
            options = selection.query.model_dump()
            options["query"] = options.pop("q")
            result = service.list(**options,
                                  list_only=True, selection_account=selection.account_id,
                                  selection_ids=tuple(dict.fromkeys(selection.listing_ids)))
        elif action == "change":
            result = service.change(body)
        elif action == "change-batch/preview":
            result = service.preview_batch(body)
        elif action == "change-batch":
            result = service.change_batch(body)
        elif action == "reconcile":
            result = service.reconcile(body["job_id"])
        elif action == "close":
            result = service.close_operation(body)
        elif action == "refresh-sales":
            result = service.sales.refresh(body["account_id"], body["listing_ids"])
        elif action == "refresh-status":
            result = service.refresh_status(RefreshStatusRequest.model_validate(body).listing_id)
        elif action == "refresh-detail":
            result = service.refresh_detail(RefreshDetailRequest.model_validate(body).listing_id)
        else:
            result = service.retry(body["job_id"], body["idempotency_key"])
        return result, 200
    except OnlineConflict as exc:
        return OnlineConflictResponse(error=str(exc), conflict_job_id=exc.job_id).model_dump(exclude_none=True), 409
    except (PublishAdapterError, TimeoutError, OSError) as exc:
        return {"ok": False, "error": f"平台查询失败，原数据已保留：{exc}", "error_code": "ONLINE_PLATFORM_ERROR"}, 502
    except (ValueError, ValidationError) as exc:
        return {"ok": False, "error": str(exc), "error_code": "ONLINE_INVALID_REQUEST"}, 400
