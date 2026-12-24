from __future__ import annotations

"""商品/草稿保存、读取与删除 Capability（本地写入）。

删除能力要求审批：审批摘要与规范化参数由服务端快照函数生成，digest 绑定
冻结参数、步骤、任务版本与 Capability 版本；执行时重算快照并复核，防止
模型伪造审批或批准后目标漂移。
"""

import hashlib
import json
from dataclasses import dataclass, field
from typing import Annotated, Any, Callable, Protocol

from erp_web.runtime_units.draft_category_resolution import (
    resolve_draft_category_pairs,
)
from erp_web.product_model.dimension_checks import ImageReadings
from erp_web.runtime_units.sku_image_readings import SkuImageReadings
from erp_web.schemas.ai_tools import ToolApprovalSnapshot
from erp_web.schemas.product_facts import (
    DraftBundleSkuBatchItemResult,
    DraftBundleSkuBatchSaveRequest,
    DraftBundleSkuBatchSaveResult,
    DraftBundleSkuDeleteRequest,
    DraftBundleSkuDeleteResult,
    DraftBundleSkuSaveRequest,
    DraftBundleSkuSaveResult,
    ProductSkuFactsUpdateRequest,
    ProductSkuFactsUpdateResult,
)
from erp_web.schemas.ai_trace import AiExecutionContext
from erp_web.schemas.product_write_capabilities import (
    DraftDeleteRequest,
    DraftDeleteResult,
    DraftReadRequest,
    DraftReadResult,
    DraftReadView,
    DraftSaveRequest,
    DraftSaveResult,
    ProductDeleteRequest,
    ProductDeleteResult,
    ProductDuplicateRequest,
    ProductDuplicateResult,
    ProductProfilePatchRequest,
    ProductProfilePatchResult,
    ProductSaveRequest,
    ProductSaveResult,
)
from erp_web.services.ai_tool_declaration import Injected, ai_tool
from erp_web.services.capability_errors import BusinessCapabilityError
from erp_web.services.tool_approval import verify_execution_approval


class ProductDraftWriteStore(Protocol):
    def save_product_profile(self, data: dict[str, Any]) -> dict[str, Any]: ...

    def save_draft_bundle_sku(
        self, payload: dict[str, Any]
    ) -> tuple[dict[str, Any], dict[str, Any] | None, int]: ...

    def save_draft_bundle_skus(
        self, payload: dict[str, Any]
    ) -> tuple[dict[str, Any], dict[str, Any] | None, int]: ...

    def delete_draft_bundle_skus(
        self, payload: dict[str, Any]
    ) -> tuple[dict[str, Any], dict[str, Any] | None, int]: ...

    def delete_products_from_index(
        self,
        product_ids: list[Any],
        *,
        include_indexes: bool = True,
    ) -> dict[str, Any]: ...

    def load_product_from_index(
        self,
        product_id: str = "",
        file_path: str = "",
        *,
        include_drafts: bool = True,
    ) -> dict[str, Any]: ...

    def load_draft_content(
        self,
        draft_id: str,
        *,
        include_product_drafts: bool = True,
    ) -> tuple[dict[str, Any], dict[str, Any] | None, int]: ...

    def draft_product_context(self, product: dict[str, Any]) -> dict[str, Any]: ...

    def save_draft_content(
        self,
        draft_payload: dict[str, Any],
    ) -> tuple[dict[str, Any], dict[str, Any] | None, int]: ...

    def delete_draft_from_index(
        self,
        draft_id: Any,
        *,
        include_indexes: bool = True,
    ) -> dict[str, Any]: ...

    def duplicate_draft_from_index(
        self, draft_id: str,
    ) -> tuple[dict[str, Any], dict[str, Any] | None, int]: ...

    def duplicate_product_from_index(
        self, product_id: str,
    ) -> tuple[dict[str, Any], dict[str, Any] | None, int]: ...

    def update_draft_sku_selection(
        self,
        draft_id: str,
        selected_sku_ids: list[str],
        *,
        expected_draft_updated_at: str | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any] | None, int]: ...

    def update_product_sku_facts(
        self, payload: dict[str, Any], *, image_readings: ImageReadings | None = None,
        package_labels: dict[str, str] | None = None,
    ) -> dict[str, Any]: ...

    def draft_workflow_status(
        self,
        product: dict[str, Any],
        platform: str = "mercadolibre",
    ) -> str: ...


def _text(value: Any) -> str:
    return str(value or "").strip()


def _raise_store_error(
    error: dict[str, Any] | None,
    *,
    default_code: str,
    default_message: str,
) -> None:
    if error is None:
        return
    raise BusinessCapabilityError(
        _text(error.get("error_code")) or default_code,
        _text(error.get("error")) or default_message,
    )


def _dict_value(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, dict) else {}


def _bounded_text(value: Any, *, max_length: int = 4_000) -> str:
    """把面向模型的自由文本限制在单字段可控范围内。"""

    return _text(value)[:max_length]


def _ai_draft_product_context(value: Any) -> dict[str, Any]:
    """返回 ``draft_read`` 所需的精简商品上下文。

    ProductStore 的 ``productContext`` 同时服务前端编辑器，因此包含完整
    ``raw`` 商品与图片池。AI 工具若原样返回，会重复草稿关联商品并可能
    超过工具输出上限。这里是 AI Capability 的专属投影：保留判断草稿、
    定价和发布所需的事实，明确不暴露 ``raw``，并对图片元数据做有界化。
    """

    context = _dict_value(value)
    scalar_fields = (
        "product_id",
        "source_product_id",
        "title",
        "source_title",
        "source_platform",
        "source_url",
        "brand",
        "model",
        "sku",
        "stock",
        "cost",
        "source_price",
        "currency",
        "weight_kg",
    )
    compact: dict[str, Any] = {
        field: _bounded_text(context.get(field)) for field in scalar_fields
    }
    dimensions = _dict_value(context.get("dimensions"))
    compact["dimensions"] = {
        field: _bounded_text(dimensions.get(field), max_length=80)
        for field in ("length_cm", "width_cm", "height_cm")
    }

    image_pool = context.get("image_pool")
    images = image_pool if isinstance(image_pool, list) else []
    compact_images: list[dict[str, Any]] = []
    for value in images[:20]:
        image = _dict_value(value)
        compact_image: dict[str, Any] = {}
        for field in (
            "id",
            "url",
            "preview_url",
            "origin",
            "status",
            "mime_type",
        ):
            if field in image:
                compact_image[field] = _bounded_text(
                    image.get(field),
                    max_length=2_048,
                )
        for field in ("selected", "is_main", "order", "width", "height"):
            if field in image and isinstance(image[field], (bool, int, float)):
                compact_image[field] = image[field]
        platforms = image.get("platforms")
        if isinstance(platforms, list):
            compact_image["platforms"] = [
                _bounded_text(item, max_length=80) for item in platforms[:10]
            ]
        compact_images.append(compact_image)
    compact["image_pool"] = compact_images
    compact["image_count"] = len(images)
    compact["sku_count"] = len(context.get("sku_items", []))
    compact["sku_items"] = [
        {
            key: _bounded_attribute_value(row.get(key))
            for key in ("id", "name", "cost_cny", "supplier_stock", "barcode", "options", "package_dimensions", "active")
        }
        for row in context.get("sku_items", [])[:100]
    ]
    return compact


def _id_tuple(value: Any) -> tuple[str, ...]:
    if not isinstance(value, (list, tuple)):
        return ()
    return tuple(_text(item) for item in value if _text(item))


_DRAFT_VIEW_ATTRIBUTE_MAX = 200
_DRAFT_VIEW_TARGET_MAX = 8
_DRAFT_VIEW_TARGET_KEYS = (
    "platform",
    "site",
    "language",
    "category_id",
    "description_category_id",
    "category_path",
    "status",
    "publish_status",
)
_DRAFT_VIEW_PUBLISH_TASK_KEYS = (
    "status",
    "task_id",
    "offer_id",
    "external_id",
    "product_id",
    "operation",
    "updated_at",
)


def _bounded_dict_subset(
    value: Any,
    keys: tuple[str, ...],
    *,
    max_length: int = 4_000,
) -> dict[str, Any]:
    source = _dict_value(value)
    return {key: _bounded_text(source.get(key), max_length=max_length) for key in keys}


def _bounded_attribute_value(value: Any) -> Any:
    """属性取值有界化：字符串截断、字典限键、列表限长，杜绝无界枚举全集。"""

    if isinstance(value, str):
        return _bounded_text(value)
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    if isinstance(value, dict):
        bounded: dict[str, Any] = {}
        for inner_key, inner_value in list(value.items())[:20]:
            bounded[str(inner_key)[:80]] = _bounded_attribute_value(inner_value)
        return bounded
    if isinstance(value, (list, tuple)):
        return [_bounded_attribute_value(item) for item in list(value)[:20]]
    return None


def _ai_draft_read_view(value: Any) -> DraftReadView:
    """完整草稿 → 类型化有界视图（draft_read 专属投影）。

    视图只保留排查与下一步决策所需的业务事实；平台类目规则、完整图片列表、
    发布日志等无界内容一律不进入模型上下文。
    """

    draft = _dict_value(value)
    attributes = (
        draft.get("attributes") if isinstance(draft.get("attributes"), dict) else {}
    )
    bounded_attributes: dict[str, Any] = {}
    for index, (attr_id, attr_value) in enumerate(attributes.items()):
        if index >= _DRAFT_VIEW_ATTRIBUTE_MAX:
            break
        bounded_attributes[_text(attr_id)[:80]] = _bounded_attribute_value(attr_value)
    images = draft.get("images") if isinstance(draft.get("images"), list) else []
    validation_errors = (
        draft.get("validation_errors")
        if isinstance(draft.get("validation_errors"), list)
        else []
    )
    bounded_errors: list[Any] = []
    for item in validation_errors[:50]:
        if isinstance(item, dict):
            bounded_errors.append(
                _bounded_dict_subset(
                    item, ("code", "field", "message", "severity"), max_length=500
                )
            )
        else:
            bounded_errors.append(_bounded_text(item, max_length=500))
    target_sites = (
        draft.get("target_sites") if isinstance(draft.get("target_sites"), list) else []
    )
    bounded_targets: list[dict[str, Any]] = []
    for site in target_sites[:_DRAFT_VIEW_TARGET_MAX]:
        if isinstance(site, dict):
            bounded_targets.append(_bounded_dict_subset(site, _DRAFT_VIEW_TARGET_KEYS))
    pricing_summary: dict[str, Any] = {}
    for row in draft.get("sku_items", [])[:100]:
        if not row.get("selected"):
            continue
        pricing = _dict_value(row.get("pricing"))
        for key, quote in list(_dict_value(pricing.get("targets")).items())[:16]:
            quote = _dict_value(quote)
            applied = _dict_value(quote.get("applied_price"))
            pricing_summary.setdefault(_text(key)[:80], []).append({
                "sku_id": _bounded_text(row.get("sku_id"), max_length=160),
                "sku": _bounded_text(row.get("sku"), max_length=160),
                "amount": _bounded_text(applied.get("amount"), max_length=40),
                "currency": _bounded_text(applied.get("currency"), max_length=16),
                "applied": pricing.get("applied") is True,
            })
    return DraftReadView(
        draft_id=_bounded_text(draft.get("draft_id"), max_length=160),
        product_id=_bounded_text(draft.get("product_id"), max_length=160),
        source_product_id=_bounded_text(draft.get("source_product_id"), max_length=160),
        platform=_bounded_text(draft.get("platform"), max_length=80),
        site=_bounded_text(draft.get("site"), max_length=80),
        status=_bounded_text(draft.get("status"), max_length=80),
        publish_status=_bounded_text(draft.get("publish_status"), max_length=80),
        title=_bounded_text(draft.get("title")),
        description=_bounded_text(draft.get("description"), max_length=8_000),
        copy_warnings=tuple(
            _bounded_text(item, max_length=500)
            for item in (draft.get("copy_warnings") if isinstance(draft.get("copy_warnings"), list) else [])[:10]
            if _text(item)
        ),
        language=_bounded_text(draft.get("language"), max_length=40),
        category_id=_bounded_text(draft.get("category_id"), max_length=160),
        description_category_id=_bounded_text(
            draft.get("description_category_id"), max_length=160
        ),
        category_path=_bounded_text(draft.get("category_path"), max_length=500),
        attributes=bounded_attributes,
        image_count=len(images),
        validation_errors=tuple(bounded_errors),
        category_precheck=_dict_value(draft.get("category_precheck")),
        last_precheck=_dict_value(draft.get("last_precheck")),
        last_publish_task=_bounded_dict_subset(
            draft.get("last_publish_task"), _DRAFT_VIEW_PUBLISH_TASK_KEYS
        ),
        pricing_summary=pricing_summary,
        sku_count=len(draft.get("sku_items", [])),
        sku_items=tuple(
            {
                key: _bounded_attribute_value(row.get(key))
                for key in (
                    "sku_id",
                    "selected",
                    "sku",
                    "title",
                    "stock",
                    "overrides",
                    "attributes_by_target",
                )
            }
            for row in draft.get("sku_items", [])[:100]
        ),
        grouping=_bounded_dict_subset(draft.get("grouping"), ("mode", "name")),
        target_sites=tuple(bounded_targets),
    )


# 写回执 changed_fields 的有界化：键名截断 + 总数上限，保证 receipt 永远
# 落在设计预算内（<= 8 KiB），不会因异常输入膨胀成无界输出。
_CHANGED_FIELD_MAX_NAME = 80
_CHANGED_FIELD_MAX_COUNT = 200


def _changed_field_names(
    patch: Any,
    *,
    ignore: frozenset[str],
) -> tuple[str, ...]:
    """从模型提交的 patch 派生有界、去重、排序的变更字段名。"""

    if not isinstance(patch, dict):
        return ()
    names = sorted(
        {str(key)[:_CHANGED_FIELD_MAX_NAME] for key in patch if str(key) not in ignore}
    )
    return tuple(names[:_CHANGED_FIELD_MAX_COUNT])


@dataclass(frozen=True)
class ProductWriteCapabilityScope:
    """商品/草稿写入的可信商品存储边界。"""

    products: ProductDraftWriteStore
    image_batches: Any = None
    video_summary: Callable[[dict, dict], dict] | None = None
    sku_readings: SkuImageReadings = field(default_factory=SkuImageReadings)


PRODUCT_SAVE_TOOL = "product_save"
PRODUCT_DELETE_TOOL = "product_delete"
PRODUCT_PROFILE_PATCH_TOOL = "product_profile_patch"
DRAFT_READ_TOOL = "draft_read"
DRAFT_SAVE_TOOL = "draft_save"
DRAFT_DELETE_TOOL = "draft_delete"


def _normalized_ids(ids: Any) -> list[str]:
    return sorted({item for item in (_text(value) for value in ids) if item})


def _state_token(value: dict[str, Any] | None) -> str:
    """返回不泄露资源正文的稳定状态指纹；空资源有明确哨兵。"""

    if not value:
        return "missing"
    encoded = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _product_delete_states(
    ids: list[str],
    scope: ProductWriteCapabilityScope,
) -> dict[str, str]:
    states: dict[str, str] = {}
    for product_id in ids:
        loaded = scope.products.load_product_from_index(product_id, "")
        exact = loaded if _text(loaded.get("product_id")) == product_id else {}
        states[product_id] = _state_token(exact)
    return states


def _draft_delete_states(
    ids: list[str],
    scope: ProductWriteCapabilityScope,
) -> dict[str, str]:
    states: dict[str, str] = {}
    for draft_id in ids:
        result, error, _status = scope.products.load_draft_content(
            draft_id,
            include_product_drafts=False,
        )
        draft = (
            result.get("draft") if error is None and isinstance(result, dict) else {}
        )
        states[draft_id] = _state_token(draft if isinstance(draft, dict) else {})
    return states


def _product_delete_approval_snapshot(
    request: ProductDeleteRequest,
    scope: ProductWriteCapabilityScope,
) -> ToolApprovalSnapshot:
    """服务端生成的删除审批快照；模型不提供摘要也不提供参数。"""

    ids = _normalized_ids(request.product_ids)
    preview = "、".join(ids[:5])
    more = f"（另有 {len(ids) - 5} 个）" if len(ids) > 5 else ""
    return ToolApprovalSnapshot(
        summary=f"删除 {len(ids)} 个本地商品：{preview}{more}",
        canonical_payload={
            "product_ids": ids,
            "resource_states": _product_delete_states(ids, scope),
        },
    )


def _draft_delete_approval_snapshot(
    request: DraftDeleteRequest,
    scope: ProductWriteCapabilityScope,
) -> ToolApprovalSnapshot:
    """服务端生成的草稿删除审批快照；模型不提供摘要也不提供参数。"""

    ids = _normalized_ids(request.draft_ids)
    preview = "、".join(ids[:5])
    more = f"（另有 {len(ids) - 5} 个）" if len(ids) > 5 else ""
    return ToolApprovalSnapshot(
        summary=f"删除 {len(ids)} 个本地草稿：{preview}{more}",
        canonical_payload={
            "draft_ids": ids,
            "resource_states": _draft_delete_states(ids, scope),
        },
    )


@ai_tool(
    name=PRODUCT_SAVE_TOOL,
    description="保存/更新本地商品主档（不含草稿内容）。",
    permission="product.write",
    side_effect="write",
    approval_required=False,
    idempotency="required",
    idempotency_keys=("operation_key",),
    recovery_policy="manual",
    version="1",
)
def product_save(
    request: ProductSaveRequest,
    scope: Annotated[ProductWriteCapabilityScope, Injected()],
    execution: Annotated[AiExecutionContext, Injected()],
) -> ProductSaveResult:
    del execution
    patch = request.product.model_dump(mode="json", exclude_unset=True)
    saved = scope.products.save_product_profile(patch)
    # 写回执只投影紧凑 mutation receipt；完整 saved 对象不得进入 Tool Result。
    return ProductSaveResult(
        product_id=_text(saved.get("product_id"))[:160],
        changed_fields=_changed_field_names(
            patch,
            ignore=frozenset({"product_id"}),
        ),
        updated_at=_text(saved.get("updated_at"))[:64],
        changed=True,
    )


@ai_tool(
    name=PRODUCT_DELETE_TOOL,
    description=("删除本地商品；破坏性操作，需要人工在受信界面批准后才会执行。"),
    permission="product.write",
    side_effect="write",
    approval_required=True,
    approval_snapshot=_product_delete_approval_snapshot,
    idempotency="required",
    idempotency_keys=("operation_key",),
    recovery_policy="manual",
    version="1",
)
def product_delete(
    request: ProductDeleteRequest,
    scope: Annotated[ProductWriteCapabilityScope, Injected()],
    execution: Annotated[AiExecutionContext, Injected()],
) -> ProductDeleteResult:
    snapshot = _product_delete_approval_snapshot(request, scope)
    verify_execution_approval(
        execution,
        snapshot=snapshot,
        capability_name=PRODUCT_DELETE_TOOL,
        capability_version="1",
        stale_code="PRODUCT_DELETE_APPROVAL_STALE",
    )
    result = scope.products.delete_products_from_index(
        list(request.product_ids),
        include_indexes=False,
    )
    if not isinstance(result, dict) or not result.get("ok"):
        raise BusinessCapabilityError(
            "PRODUCT_DELETE_FAILED",
            _text(result.get("error") if isinstance(result, dict) else "")
            or "商品删除失败。",
        )
    return ProductDeleteResult(
        deleted=int(result.get("deleted") or 0),
        deleted_ids=_id_tuple(result.get("deletedIds")),
        missing_ids=_id_tuple(result.get("missingIds")),
    )


@ai_tool(
    name=DRAFT_READ_TOOL,
    description="完整准备草稿或处理素材时首先调用。按 draft_id 读取草稿公共资料、所选 SKU 编码/库存、核价摘要、image_preparation 套图与 video_preparation 视频素材和采用情况。仅完整准备时将两项未说明的素材选择合并询问一次。条码、包装及成本属于 SKU，可用 draft_attributes_read(scope=sku) 读取有效资料。",
    permission="draft.read",
    side_effect="none",
    recovery_policy="retry_safe",
    version="3",
)
def draft_read(
    request: DraftReadRequest,
    scope: Annotated[ProductWriteCapabilityScope, Injected()],
) -> DraftReadResult:
    result, error, _status = scope.products.load_draft_content(
        request.draft_id,
        include_product_drafts=False,
    )
    _raise_store_error(
        error,
        default_code="DRAFT_NOT_FOUND",
        default_message="草稿不存在。",
    )
    from erp_web.product_model.copy_coverage import evaluate_copy_coverage
    from erp_web.product_model.image_preparation import image_preparation_status
    draft = result.get("draft") or {}
    product = result.get("product") or {}
    image_prep = image_preparation_status(product, draft)
    video_prep = scope.video_summary(product, draft) if scope.video_summary else {}
    if scope.image_batches is not None:
        from erp_web.runtime_units.draft_image_prepare import pending_image_set_summary
        pending_set = pending_image_set_summary(scope.image_batches, product, draft)
        if pending_set is not None:
            image_prep = {**image_prep, "pending_image_set": pending_set}
    cov = evaluate_copy_coverage(product, draft, platform=str(draft.get("platform") or ""))
    copy_coverage_view = {
        "status": cov["status"],
        "valid": cov["valid"],
        "blocking": cov["blocking"],
        "proof_level": cov["proof_level"],
        "review_mode": cov["review_mode"],
        "covered_sku_ids": cov["covered_sku_ids"][:100],
        "added_sku_ids": cov["added_sku_ids"][:100],
        "removed_sku_ids": cov["removed_sku_ids"][:100],
        "changed_fact_sku_ids": cov["changed_fact_sku_ids"][:100],
        "missing_title_sku_ids": cov["missing_title_sku_ids"][:100],
        "untitled_bundle_sku_ids": cov["untitled_bundle_sku_ids"][:100],
        "error_codes": [err["code"] for err in cov["errors"]],
        "warning_codes": [warn["code"] for warn in cov["warnings"]],
        "summary": cov["summary"],
    }
    return DraftReadResult(
        draft=_ai_draft_read_view(draft).model_copy(
            update={"image_preparation": image_prep, "video_preparation": video_prep, "copy_coverage": copy_coverage_view}
        ),
        product_context=_ai_draft_product_context(scope.products.draft_product_context(product)),
    )


@ai_tool(
    name=DRAFT_SAVE_TOOL,
    description="保存草稿详情；Ozon 目标会自动解析实时类目对。",
    permission="draft.write",
    side_effect="write",
    approval_required=False,
    idempotency="required",
    idempotency_keys=("operation_key",),
    recovery_policy="manual",
    version="1",
)
def draft_save(
    request: DraftSaveRequest,
    scope: Annotated[ProductWriteCapabilityScope, Injected()],
    execution: Annotated[AiExecutionContext, Injected()],
) -> DraftSaveResult:
    del execution
    patch = dict(request.draft)
    try:
        resolved = resolve_draft_category_pairs(dict(patch))
    except (RuntimeError, TimeoutError, ValueError) as exc:
        raise BusinessCapabilityError(
            "OZON_CATEGORY_PAIR_RESOLVE_FAILED",
            str(exc) or "Ozon 类目对解析失败。",
        ) from exc
    result, error, status = scope.products.save_draft_content(resolved)
    _raise_store_error(
        error,
        default_code="DRAFT_NOT_FOUND" if status == 404 else "DRAFT_SAVE_FAILED",
        default_message="草稿不存在。" if status == 404 else "草稿保存失败。",
    )
    # 写回执只投影紧凑 mutation receipt：禁止返回完整 draft、
    # product_context（含 raw）、index、图片池或完整类目 Schema。
    saved_draft = _dict_value(result.get("draft"))
    return DraftSaveResult(
        draft_id=_text(saved_draft.get("draft_id"))[:160],
        product_id=_text(saved_draft.get("product_id"))[:160],
        platform=_text(saved_draft.get("platform"))[:40],
        changed_fields=_changed_field_names(
            patch,
            ignore=frozenset({"draft_id", "draftId"}),
        ),
        updated_at=_text(saved_draft.get("updated_at"))[:64],
        changed=True,
    )


@ai_tool(
    name=DRAFT_DELETE_TOOL,
    description=("删除本地草稿；破坏性操作，需要人工在受信界面批准后才会执行。"),
    permission="draft.write",
    side_effect="write",
    approval_required=True,
    approval_snapshot=_draft_delete_approval_snapshot,
    idempotency="required",
    idempotency_keys=("operation_key",),
    recovery_policy="manual",
    version="1",
)
def draft_delete(
    request: DraftDeleteRequest,
    scope: Annotated[ProductWriteCapabilityScope, Injected()],
    execution: Annotated[AiExecutionContext, Injected()],
) -> DraftDeleteResult:
    snapshot = _draft_delete_approval_snapshot(request, scope)
    verify_execution_approval(
        execution,
        snapshot=snapshot,
        capability_name=DRAFT_DELETE_TOOL,
        capability_version="1",
        stale_code="DRAFT_DELETE_APPROVAL_STALE",
    )
    result = scope.products.delete_draft_from_index(
        list(request.draft_ids),
        include_indexes=False,
    )
    if not isinstance(result, dict) or not result.get("ok"):
        raise BusinessCapabilityError(
            "DRAFT_DELETE_FAILED",
            _text(result.get("error") if isinstance(result, dict) else "")
            or "草稿删除失败。",
        )
    return DraftDeleteResult(
        deleted=int(result.get("deleted") or 0),
        deleted_ids=_id_tuple(result.get("deletedDraftIds")),
        missing_ids=_id_tuple(result.get("missingIds")),
        affected_product_ids=_id_tuple(result.get("affectedProductIds")),
    )


@ai_tool(
    name=PRODUCT_PROFILE_PATCH_TOOL,
    description=(
        "按部分补丁更新本地商品主档：只提供要改的字段，未提供字段保持原值。"
        "发布草稿的库存/售价不属于此能力，请用对应草稿 focused write。"
    ),
    permission="product.write",
    side_effect="write",
    approval_required=False,
    idempotency="required",
    idempotency_keys=("operation_key",),
    recovery_policy="manual",
    version="1",
)
def product_profile_patch(
    request: ProductProfilePatchRequest,
    scope: Annotated[ProductWriteCapabilityScope, Injected()],
    execution: Annotated[AiExecutionContext, Injected()],
) -> ProductProfilePatchResult:
    del execution
    patch = request.product.model_dump(mode="json", exclude_unset=True)
    saved = scope.products.save_product_profile(patch)
    return ProductProfilePatchResult(
        product_id=_text(saved.get("product_id"))[:160],
        changed_fields=_changed_field_names(
            patch,
            ignore=frozenset({"product_id"}),
        ),
        updated_at=_text(saved.get("updated_at"))[:64],
        changed=True,
    )


@ai_tool(
    name="product_sku_facts_update",
    description=(
        "批量修改共享商品的成本、本体、包材和计算方式、实测发货包装、条码、规格、供应商库存和电池/液体属性。"
        "复用 draft_attributes_read 的 product.updated_at 和 SKU ID，缺少时用 product_read，传商品版本 expected_updated_at。"
        "单款或多款均可直接提交 changes。若用 Python 构造批量数据，逐项追加前声明 changes: list[ProductSkuFactsChange] = []，本体字典用 ProductDimensionsPatch，包装用 PackageDimensionsPatch 标注。"
        "只提交指定字段。product_dimensions 用 cm、kg，product_dimension_basis 写明原标注、单位和适用款式。"
        "每个 SKU 本次只提交同一来源的字段。dimension_source 按实际依据填写，"
        "kind=ocr 传 product.sku_ocr 的本款 asset_id、sha256 和已核对候选，kind=image 传精读的本款绑定图或单规格、纯颜色变体的未绑定详情图 asset_id，限 SKU_BODY 或 measurements 对应 body 的明示值。"
        "原图有 SKU_PACKAGE 时用 package_image_asset_id 引用该图，服务端按原单位保存三边为供应商标注，回执见 labeled_packages。"
        "可与本体一起提交。package_dimensions 仅接受用户给定或实测的单件发货值，不接收估算。"
        "kind=group 传同规格原图精读代表款 source_sku_id，不能转引推断。kind=reference 不传 asset_id，限独立规格表明确匹配的型号、详情图 SKU_MATCHES 匹配的本款边长或用户确认的数据。依据注明真实图号和规格，未能对应的字段不提交。"
        "原图数值或适用规格冲突时不能改用 reference。"
        "按本款售卖内容选包材，外箱不能从本体推算时设 package_mode=independent。核对 derived_packages 和 package_warnings。商品事实被所有引用草稿共享，相关售价和平台属性使用前需复核。"
    ),
    permission="product.write", side_effect="write", approval_required=False,
    idempotency="required", idempotency_keys=("operation_key",), recovery_policy="manual", version="1",
)
def product_sku_facts_update(request: ProductSkuFactsUpdateRequest,
        scope: Annotated[ProductWriteCapabilityScope, Injected()],
        execution: Annotated[AiExecutionContext, Injected()]) -> ProductSkuFactsUpdateResult:
    execution.bounded_timeout_seconds()
    try:
        for change in request.changes:
            if change.product_dimensions and not change.dimension_source:
                raise ValueError(f"{change.sku_id} 缺少 dimension_source，请区分本款原图 image、本机识别 ocr、同组推断 group 和独立资料 reference。")
        readings, labels = scope.sku_readings.for_write(
            execution, request, lambda pid: scope.products.load_product_from_index(pid, include_drafts=False),
        )
        return ProductSkuFactsUpdateResult.model_validate(scope.products.update_product_sku_facts(
            request.model_dump(exclude_unset=True), image_readings=readings, package_labels=labels,
        ))
    except ValueError as exc:
        raise BusinessCapabilityError("PRODUCT_FACTS_UPDATE_FAILED", str(exc)) from exc


@ai_tool(
    name="draft_bundle_sku_save",
    description="在当前草稿中新建或修改单个同商品组合 SKU（打包出售，如多件装或 2 个以上原子 SKU 混搭）。批量新建/修改多个组合 SKU 时必须优先使用 draft_bundle_sku_save_batch 一次提交，勿循环逐条调用。先读取商品与草稿版本，传 expected_product_updated_at、expected_draft_updated_at 与 bundle_components=[{sku_id, quantity}]（总件数 ≥ 2，不能嵌套组合）。采购成本、参考库存与带电/液体自动按子 SKU 派生，重量默认按子 SKU 求和（仅人工微调时传 weight_override=true 与 weight_kg）；默认不填 image_asset_id 以便后续按套装配图，如需直接绑定商品图片池中已有图片可显式传 image_asset_id。已发布组合 SKU 禁止改构成；未发布改构成时若未同时传新长宽高，将自动清空旧三边尺寸待估算。保存会落回商品主档并同步勾选进当前草稿，不覆盖草稿标题、描述或其他属性；新增组合 SKU 后续需按需补齐文案/属性、包装尺寸、图片与核价。",
    permission="product.write", side_effect="write", approval_required=False,
    idempotency="required", idempotency_keys=("operation_key",), recovery_policy="manual", version="1",
)
def draft_bundle_sku_save(
    request: DraftBundleSkuSaveRequest,
    scope: Annotated[ProductWriteCapabilityScope, Injected()],
    execution: Annotated[AiExecutionContext, Injected()],
) -> DraftBundleSkuSaveResult:
    execution.bounded_timeout_seconds()
    result, error, _ = scope.products.save_draft_bundle_sku(
        request.model_dump(exclude_unset=True)
    )
    if error is not None:
        raise BusinessCapabilityError(
            str(error.get("error_code") or "BUNDLE_SKU_SAVE_FAILED"),
            str(error.get("error") or "保存组合 SKU 失败"),
        )
    return DraftBundleSkuSaveResult.model_validate({
        key: result[key]
        for key in DraftBundleSkuSaveResult.model_fields
        if key in result
    })


@ai_tool(
    name="draft_bundle_sku_save_batch",
    description="在单次商品锁内批量新建或修改同一草稿的多个同商品组合 SKU（1～100 个，一次提交全部校验并原子保存，大幅减少重复读写与版本冲突；新增/修改 2 个及以上组合 SKU 时必须优先使用本工具，不要在 run_code 中循环调用 draft_bundle_sku_save）。传 draft_id、expected_product_updated_at、expected_draft_updated_at 及 items=[{name, options, bundle_components, ...}]；同批请保持 options 键结构与命名规范一致。采购成本、参考库存、重量与带电/液体派生规则、可选 image_asset_id 及已发布锁定规则与 draft_bundle_sku_save 相同；保存完成后请提醒用户新增组合 SKU 尚需补齐包装尺寸、套装主图、文案/属性及核价。",
    permission="product.write", side_effect="write", approval_required=False,
    idempotency="required", idempotency_keys=("operation_key",), recovery_policy="manual", version="1",
)
def draft_bundle_sku_save_batch(
    request: DraftBundleSkuBatchSaveRequest,
    scope: Annotated[ProductWriteCapabilityScope, Injected()],
    execution: Annotated[AiExecutionContext, Injected()],
) -> DraftBundleSkuBatchSaveResult:
    execution.bounded_timeout_seconds()
    result, error, _ = scope.products.save_draft_bundle_skus(
        request.model_dump(exclude_unset=True)
    )
    if error is not None:
        raise BusinessCapabilityError(
            str(error.get("error_code") or "BUNDLE_SKU_SAVE_FAILED"),
            str(error.get("error") or "批量保存组合 SKU 失败"),
        )
    return DraftBundleSkuBatchSaveResult.model_validate({
        "product_id": result["product_id"],
        "draft_id": result["draft_id"],
        "product_updated_at": result["product_updated_at"],
        "draft_updated_at": result["draft_updated_at"],
        "saved_count": result["saved_count"],
        "created_count": result["created_count"],
        "updated_count": result["updated_count"],
        "copy_invalidated": bool(result.get("copy_invalidated", False)),
        "copy_coverage_summary": str(result.get("copy_coverage_summary") or ""),
        "invalidated_items": tuple(result.get("invalidated_items") or ()),
        "items": [
            {key: row[key] for key in DraftBundleSkuBatchItemResult.model_fields}
            for row in result["items"]
        ],
    })


def _bundle_sku_delete_approval_snapshot(
    request: DraftBundleSkuDeleteRequest,
    scope: ProductWriteCapabilityScope,
) -> ToolApprovalSnapshot:
    """服务端生成的组合 SKU 删除审批快照（高影响，ask/auto 均需人工确认）。"""
    ids = _normalized_ids(request.sku_ids)
    draft_res, draft_err, _ = scope.products.load_draft_content(
        request.draft_id, include_product_drafts=False,
    )
    draft = draft_res.get("draft") if draft_err is None and isinstance(draft_res, dict) else {}
    product = draft_res.get("product") if draft_err is None and isinstance(draft_res, dict) else {}
    preview = "、".join(ids[:5])
    more = f"（另有 {len(ids) - 5} 个）" if len(ids) > 5 else ""
    return ToolApprovalSnapshot(
        summary=f"删除 {len(ids)} 个未发布且无引用的组合 SKU：{preview}{more}",
        approval_tier="high_impact",
        canonical_payload={
            "draft_id": request.draft_id,
            "sku_ids": ids,
            "expected_product_updated_at": request.expected_product_updated_at,
            "expected_draft_updated_at": request.expected_draft_updated_at,
            "product_updated_at": _text((product or {}).get("updated_at")),
            "draft_updated_at": _text((draft or {}).get("updated_at")),
        },
    )


@ai_tool(
    name="draft_bundle_sku_delete",
    description=(
        "删除商品主档中未发布、且未被其他草稿勾选引用的组合 SKU（用于撤销或恢复原样）。"
        "严禁删除原始/原子 SKU；需传 draft_id、expected_product_updated_at、expected_draft_updated_at 与 sku_ids，"
        "高影响操作须经人工确认（ask/auto 均需审批，full 自动批准）。"
    ),
    permission="product.write",
    side_effect="write",
    approval_required=True,
    approval_snapshot=_bundle_sku_delete_approval_snapshot,
    idempotency="required",
    idempotency_keys=("operation_key",),
    recovery_policy="manual",
    version="1",
)
def draft_bundle_sku_delete(
    request: DraftBundleSkuDeleteRequest,
    scope: Annotated[ProductWriteCapabilityScope, Injected()],
    execution: Annotated[AiExecutionContext, Injected()],
) -> DraftBundleSkuDeleteResult:
    execution.bounded_timeout_seconds()
    snapshot = _bundle_sku_delete_approval_snapshot(request, scope)
    verify_execution_approval(
        execution,
        snapshot=snapshot,
        capability_name="draft_bundle_sku_delete",
        capability_version="1",
        stale_code="BUNDLE_SKU_DELETE_APPROVAL_STALE",
    )
    result, error, _ = scope.products.delete_draft_bundle_skus(request.model_dump())
    if error is not None:
        raise BusinessCapabilityError(
            str(error.get("error_code") or "BUNDLE_SKU_DELETE_FAILED"),
            str(error.get("error") or "删除组合 SKU 失败"),
        )
    return DraftBundleSkuDeleteResult.model_validate({
        key: result[key] for key in DraftBundleSkuDeleteResult.model_fields
    })


@ai_tool(
    name="product_duplicate",
    description=(
        "复制一份独立采集箱商品主档，保留原商品标题、来源、规格、尺寸、图片与视频素材并生成新 product_id；"
        "不复制草稿箱记录、平台图片上传状态和已分配 UPC 条码，副本以未推草稿状态留在采集箱。"
    ),
    permission="product.write",
    side_effect="write",
    approval_required=False,
    idempotency="required",
    idempotency_keys=("operation_key",),
    recovery_policy="manual",
    version="1",
)
def product_duplicate(
    request: ProductDuplicateRequest,
    scope: Annotated[ProductWriteCapabilityScope, Injected()],
    execution: Annotated[AiExecutionContext, Injected()],
) -> ProductDuplicateResult:
    execution.bounded_timeout_seconds()
    result, error, status = scope.products.duplicate_product_from_index(request.product_id)
    _raise_store_error(
        error,
        default_code="PRODUCT_NOT_FOUND" if status == 404 else "PRODUCT_DUPLICATE_FAILED",
        default_message="复制商品失败。",
    )
    product = _dict_value(result.get("product"))
    source = _dict_value(product.get("source"))
    return ProductDuplicateResult(
        source_product_id=request.product_id,
        product_id=_text(product.get("product_id")),
        title=_text(source.get("title") or product.get("name")),
    )


PRODUCT_WRITE_AI_CAPABILITIES = (
    product_save,
    product_delete,
    product_duplicate,
    product_profile_patch,
    product_sku_facts_update,
    draft_bundle_sku_save,
    draft_bundle_sku_save_batch,
    draft_bundle_sku_delete,
)

DRAFT_WRITE_AI_CAPABILITIES = (
    draft_read,
    draft_save,
    draft_delete,
)


__all__ = [
    "DRAFT_DELETE_TOOL",
    "DRAFT_READ_TOOL",
    "DRAFT_SAVE_TOOL",
    "DRAFT_WRITE_AI_CAPABILITIES",
    "PRODUCT_DELETE_TOOL",
    "PRODUCT_PROFILE_PATCH_TOOL",
    "PRODUCT_SAVE_TOOL",
    "PRODUCT_WRITE_AI_CAPABILITIES",
    "ProductDraftWriteStore",
    "ProductWriteCapabilityScope",
    "draft_bundle_sku_save",
    "draft_bundle_sku_save_batch",
    "draft_bundle_sku_delete",
    "draft_delete",
    "draft_read",
    "draft_save",
    "product_delete",
    "product_duplicate",
    "product_profile_patch",
    "product_sku_facts_update",
    "product_save",
]
