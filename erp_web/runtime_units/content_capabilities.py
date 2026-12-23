from __future__ import annotations

"""文案生成、批量文案、图片提示词与文本翻译 Capability。

领域 AI 调用与持久化仍由 ``copy_generation`` / ``text_translation`` 拥有；
本模块只做类型化编排，与 HTTP facade 复用同一领域函数。
"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated, Any, Protocol

from erp_web.marketplace_registry import default_marketplace_site
from erp_web.product_model import PLATFORMS
from erp_web.runtime_units.copy_generation import (
    apply_product_drafts_to_plan,
    batch_generate_copy_for_products,
    build_image_prompt_pack,
    build_plan_for_platform,
    generate_ai_copy_bundle,
    platform_to_preset_key,
    save_copy_result,
)
from erp_web.runtime_units.text_translation import (
    TranslationRequestError,
    translate_texts,
)
from erp_web.schemas.ai_trace import AiExecutionContext
from erp_web.schemas.content_capabilities import (
    CopyGenerateBatchRequest,
    CopyGenerateBatchResult,
    CopyGenerateRequest,
    CopyGenerateResult,
    ImagePromptsGenerateRequest,
    ImagePromptsGenerateResult,
    TextTranslateRequest,
    TextTranslateResult,
)
from erp_web.services.ai_model_errors import (
    AI_FATAL_MODEL_ERROR_CODES,
    AI_FATAL_MODEL_HTTP_STATUSES,
    direct_model_error_payload,
)
from erp_web.services.ai_tool_declaration import Injected, ai_tool
from erp_web.services.capability_errors import BusinessCapabilityError


class ContentProductStore(Protocol):
    def load_required_product_from_body(
        self,
        body: dict[str, Any],
    ) -> tuple[dict[str, Any], dict[str, Any] | None, int]:
        ...

    def load_draft_from_index(self, draft_id: str) -> dict[str, Any]:
        ...


def _text(value: Any) -> str:
    return str(value or "").strip()


def _dict_rows(value: Any) -> tuple[dict[str, Any], ...]:
    if not isinstance(value, (list, tuple)):
        return ()
    return tuple(item for item in value if isinstance(item, dict))


@dataclass(frozen=True)
class ContentCapabilityScope:
    """文案与翻译能力的可信依赖边界。"""

    products: ContentProductStore
    app_config_loader: Callable[[], dict[str, Any]]


COPY_GENERATE_TOOL = "copy_generate"
COPY_GENERATE_BATCH_TOOL = "copy_generate_batch"
IMAGE_PROMPTS_GENERATE_TOOL = "image_prompts_generate"
TEXT_TRANSLATE_TOOL = "text_translate"


def _load_copy_subject(
    request: CopyGenerateRequest,
    scope: ContentCapabilityScope,
) -> tuple[dict[str, Any], str]:
    if request.draft_id:
        product = scope.products.load_draft_from_index(request.draft_id)
        if not _text(product.get("current_draft_id")):
            raise BusinessCapabilityError(
                "DRAFT_NOT_FOUND",
                "草稿不存在。",
            )
        requested_product_id = request.product_id
        loaded_product_id = _text(product.get("product_id"))
        if requested_product_id and requested_product_id != loaded_product_id:
            raise BusinessCapabilityError(
                "DRAFT_PRODUCT_MISMATCH",
                "草稿与商品不匹配。",
            )
        return product, request.draft_id
    product, error, _status = scope.products.load_required_product_from_body(
        {"product_id": request.product_id}
    )
    if error is not None:
        raise BusinessCapabilityError(
            _text(error.get("error_code")) or "PRODUCT_NOT_FOUND",
            _text(error.get("error")) or "商品不存在。",
        )
    return product, ""


def _copy_language(
    language: str,
    product: dict[str, Any],
    platform: str,
) -> str:
    if language:
        return language
    drafts = product.get("drafts") if isinstance(product.get("drafts"), dict) else {}
    draft = drafts.get(platform) if isinstance(drafts.get(platform), dict) else {}
    draft_language = _text(draft.get("language"))
    return draft_language or _text(
        default_marketplace_site(platform).get("language")
    ) or "English"


@ai_tool(
    name=COPY_GENERATE_TOOL,
    description="为单个商品/草稿生成目标市场本地化文案（标题、描述、卖点；title/description/text）并保存到草稿。",
    permission="content.write",
    side_effect="write",
    approval_required=False,
    idempotency="required",
    idempotency_keys=("operation_key",),
    recovery_policy="manual",
    version="1",
)
def copy_generate(
    request: CopyGenerateRequest,
    scope: Annotated[ContentCapabilityScope, Injected()],
    execution: Annotated[AiExecutionContext, Injected()],
) -> CopyGenerateResult:
    del execution
    product, draft_id = _load_copy_subject(request, scope)
    platform = _text(request.platform).lower()
    if platform not in PLATFORMS:
        raise BusinessCapabilityError(
            "COPY_PLATFORM_UNSUPPORTED",
            f"不支持的平台：{request.platform}",
        )
    result = generate_ai_copy_bundle(
        product,
        platform,
        platform,
        _copy_language(request.language, product, platform),
        request.mode or "rewrite",
        scope.app_config_loader(),
    )
    if not isinstance(result, dict) or not result.get("ok"):
        error_code = (
            _text(result.get("error_code"))
            if isinstance(result, dict)
            else ""
        ) or "COPY_GENERATE_FAILED"
        error_details = (
            dict(result["error_details"])
            if isinstance(result, dict) and isinstance(result.get("error_details"), dict)
            else None
        )
        retryable = (
            bool(result.get("retryable", True))
            if isinstance(result, dict)
            else False
        )
        raise BusinessCapabilityError(
            error_code,
            _text(result.get("error") if isinstance(result, dict) else "")
            or "本地化文案生成失败。",
            retryable=retryable,
            details=error_details,
        )
    copy_record = {
        **result["copy"],
        "language": result["language"],
        "source_platform": result["source_platform"],
        "mode": result["mode"],
    }
    copy_for_save = (
        {**copy_record, "_input_sku_facts": dict(result["input_sku_facts"])}
        if isinstance(result.get("input_sku_facts"), dict)
        else copy_record
    )
    try:
        saved_product = save_copy_result(product, result["target_market"], copy_for_save)
    except ValueError as exc:
        message = str(exc)
        code = "COPY_FACTS_DRIFTED" if "变化" in message else "COPY_RESULT_INVALID"
        raise BusinessCapabilityError(code, message, retryable=True) from exc
    saved_drafts = saved_product.get("drafts") if isinstance(saved_product.get("drafts"), dict) else {}
    saved_draft = saved_drafts.get(platform) if isinstance(saved_drafts.get(platform), dict) else {}
    plan = apply_product_drafts_to_plan(
        saved_product,
        build_plan_for_platform(saved_product, platform),
    )
    listing = (
        plan.get("platforms", {})
        .get(platform_to_preset_key(platform), {})
        .get("listing", {})
    )
    return CopyGenerateResult(
        product_id=_text(saved_product.get("product_id")),
        draft_id=draft_id,
        platform=platform,
        target_market=_text(result.get("target_market")),
        language=_text(result.get("language")),
        mode=_text(result.get("mode")),
        copy_record=dict(copy_record),
        listing=dict(listing) if isinstance(listing, dict) else {},
        updated_at=_text(saved_draft.get("updated_at")),
    )


@ai_tool(
    name=COPY_GENERATE_BATCH_TOOL,
    description=(
        "批量为多个商品或草稿生成目标市场本地化文案（标题、描述、卖点；batch copy/title/description/text）。"
        "按草稿批量生成请传 draft_ids，按商品批量生成请传 product_ids，切勿把 draft_id 填入 product_ids。"
    ),
    permission="content.write",
    side_effect="write",
    approval_required=False,
    idempotency="required",
    idempotency_keys=("operation_key",),
    recovery_policy="manual",
    version="1",
)
def copy_generate_batch(
    request: CopyGenerateBatchRequest,
    scope: Annotated[ContentCapabilityScope, Injected()],
    execution: Annotated[AiExecutionContext, Injected()],
) -> CopyGenerateBatchResult:
    del execution
    result = batch_generate_copy_for_products(
        list(request.product_ids),
        request.platform or ("" if request.draft_ids else "mercadolibre"),
        request.language,
        request.mode or "rewrite",
        draft_ids=list(request.draft_ids) if request.draft_ids else None,
        include_products=False,
        include_index=False,
    )
    if not isinstance(result, dict) or not result.get("ok"):
        raise BusinessCapabilityError(
            "COPY_GENERATE_BATCH_FAILED",
            _text(result.get("error") if isinstance(result, dict) else "")
            or "批量文案生成失败。",
        )
    # 批量文案回执只返回有界摘要，不把整份商品与图片池塞进模型输出导致超限。
    compact_items = tuple(
        {
            key: value
            for key, value in item.items()
            if key != "product"
        }
        for item in _dict_rows(result.get("items"))
    )
    success_count = int(result.get("success_count") or 0)
    failed_count = int(result.get("failed_count") or 0)
    if success_count == 0 and failed_count > 0:
        for item in compact_items:
            item_code = _text(item.get("error_code"))
            item_details = item.get("error_details") if isinstance(item.get("error_details"), dict) else {}
            item_status = item_details.get("status_code")
            if item_code in AI_FATAL_MODEL_ERROR_CODES or item_status in AI_FATAL_MODEL_HTTP_STATUSES:
                raise BusinessCapabilityError(
                    item_code or f"HTTP_{item_status}",
                    _text(item.get("error")) or "批量文案生成失败。",
                    retryable=False,
                    details=dict(item_details) if item_details else None,
                )
    return CopyGenerateBatchResult(
        success_count=success_count,
        failed_count=failed_count,
        items=compact_items,
    )


@ai_tool(
    name=IMAGE_PROMPTS_GENERATE_TOOL,
    description="基于商品文案与图片构建图片生成提示词包（纯计算）。",
    permission="content.read",
    side_effect="none",
    recovery_policy="retry_safe",
    version="1",
)
def image_prompts_generate(
    request: ImagePromptsGenerateRequest,
    scope: Annotated[ContentCapabilityScope, Injected()],
) -> ImagePromptsGenerateResult:
    product, error, _status = scope.products.load_required_product_from_body(
        {"product_id": request.product_id}
    )
    if error is not None:
        raise BusinessCapabilityError(
            _text(error.get("error_code")) or "PRODUCT_NOT_FOUND",
            _text(error.get("error")) or "商品不存在。",
        )
    prompt = build_image_prompt_pack(
        product,
        request.platform or "mercadolibre",
        list(request.selected_image_ids),
        request.include_description,
        request.target_language,
    )
    return ImagePromptsGenerateResult(
        prompt=_text(prompt),
        selected_image_ids=tuple(request.selected_image_ids),
    )


@ai_tool(
    name=TEXT_TRANSLATE_TOOL,
    description=(
        "把调用方明确提供的键值文本翻译为目标语言（不修改商品数据）；"
        "品牌、型号或标识符需要原样保留时放入 preserve_terms。"
    ),
    permission="content.read",
    side_effect="none",
    recovery_policy="retry_safe",
    version="1",
)
def text_translate(
    request: TextTranslateRequest,
    scope: Annotated[ContentCapabilityScope, Injected()],
) -> TextTranslateResult:
    del scope
    try:
        translations = translate_texts(
            request.target_language,
            dict(request.content),
            preserve_terms=request.preserve_terms,
        )
    except TranslationRequestError as exc:
        raise BusinessCapabilityError(
            "INVALID_TRANSLATION_REQUEST",
            str(exc) or "翻译请求无效。",
        ) from exc
    except Exception as exc:
        direct_error = direct_model_error_payload(exc, use_case_id="text.translate")
        if direct_error is not None:
            raise BusinessCapabilityError(
                str(direct_error["code"]),
                str(direct_error["message"]),
                retryable=bool(direct_error.get("retryable", False)),
                details=dict(direct_error.get("details") or {}),
            ) from exc
        raise
    return TextTranslateResult(
        target_language=request.target_language,
        translations=dict(translations),
    )


CONTENT_AI_CAPABILITIES = (
    copy_generate,
    copy_generate_batch,
    image_prompts_generate,
    text_translate,
)


__all__ = [
    "CONTENT_AI_CAPABILITIES",
    "COPY_GENERATE_BATCH_TOOL",
    "COPY_GENERATE_TOOL",
    "ContentCapabilityScope",
    "ContentProductStore",
    "IMAGE_PROMPTS_GENERATE_TOOL",
    "TEXT_TRANSLATE_TOOL",
    "copy_generate",
    "copy_generate_batch",
    "image_prompts_generate",
    "text_translate",
]
