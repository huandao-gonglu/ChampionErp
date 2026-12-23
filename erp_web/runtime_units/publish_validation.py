# -*- coding: utf-8 -*-
from __future__ import annotations

from copy import deepcopy
from typing import Any

from erp_web.product_model.yandex_warranty_model import compile_yandex_guarantee_period
from erp_web.services.forbidden_category_service import forbidden_category_issue

from erp_web.product_model.precheck_model import PrecheckIssues
from erp_web.context import get_context
from erp_web.marketplace_registry import platform_title_limit
from erp_web.marketplaces import mercadolibre_category_allowed_currencies
from erp_web.services.mercadolibre_target_contract import (
    MERCADOLIBRE_CBT_CURRENCY_INVALID,
    MERCADOLIBRE_FULLY_MANAGED_UNSUPPORTED,
    MERCADOLIBRE_SALES_TARGET_NOT_AUTHORIZED,
    mercadolibre_global_target_contract,
)
from erp_web.services.mercadolibre_listing_model import (
    MERCADOLIBRE_LISTING_MODEL_TRADITIONAL_GLOBAL_ITEMS,
    MERCADOLIBRE_LISTING_MODEL_USER_PRODUCTS,
    MERCADOLIBRE_TRADITIONAL_CONFIRMED_PAYLOAD_VERSION,
)
from erp_web.services.mercadolibre_publish_error_codes import (
    MERCADOLIBRE_PARENT_CATEGORY_IMMUTABLE,
    MERCADOLIBRE_PARENT_PAYLOAD_IDENTITY_MISSING,
)
from erp_web.services.mercadolibre_market_precheck import (
    build_mercadolibre_market_precheck,
    mercadolibre_market_rule_errors,
    mercadolibre_parent_package_errors,
    mercadolibre_public_precheck_issues,
    mercadolibre_selected_raw_sites_to_sell,
)
from erp_web.product_model import (
    mercadolibre_sales_condition_basis,
    normalize_mercadolibre_publication,
    normalize_mercadolibre_sites_to_sell,
    validate_category_precheck,
)
from erp_web.services.pricing_service import pricing_calculation_fingerprint_matches
from erp_web.services.listing_currency_service import (
    PRICING_STALE,
    STORE_CURRENCY_CHANGED,
    STORE_CURRENCY_MANUAL_REQUIRED,
    STORE_CURRENCY_REFRESH_FAILED,
    STORE_CURRENCY_SELECTION_REQUIRED,
    STORE_CURRENCY_UNRESOLVED,
    store_identity_for_platform,
    store_listing_currency_from_auth,
    store_listing_currency_ready,
)
from erp_web.product_model.sku_model import single_sku_publish_draft
from erp_web.stores.product_store import normalize_product_fields
from erp_web.schemas.category_definition import CategoryDefinition
from erp_web.runtime_units.category_definition_support import (
    definition_to_legacy_record,
)
from erp_web.services.mercadolibre_attribute_contract import (
    compile_mercadolibre_attributes,
)

from .publish_validation_session import PublishValidationSession
from .collect_helpers import collect_time_iso
from .publish_helpers import (
    _draft_for_platform,
    _draft_for_selected_target,
    _draft_images,
    _has_main_image,
    _masked_auth_status,
    _required_attribute_summary,
    precheck_item,
)
from .publish_ozon import (
    ozon_category_pair,
    ozon_invalid_dictionary_attributes,
    ozon_required_attributes_missing,
)
from .pricing_results import _pricing_target_is_usable
from .publish_yandex import (
    yandex_attribute_checks,
    yandex_offer_identity_conflict,
)


def _review_field_from_item(item: Any) -> str:
    if isinstance(item, dict):
        if str(item.get("code") or "") != "NEED_REVIEW_ATTRIBUTES":
            return ""
        return str(item.get("field") or "").strip()
    return str(item or "").strip()


def _review_attr_id(field: str) -> str:
    value = str(field or "").strip()
    if value == "attributes":
        return ""
    return value.split(".", 1)[-1] if value.startswith("attributes.") else value


def _review_attr_field(attr_id: str) -> str:
    value = _review_attr_id(attr_id)
    return f"attributes.{value}" if value else "attributes"


def _review_precheck_items(need_review: list[str], severity: str) -> list[dict[str, str]]:
    attr_ids = sorted({_review_attr_id(item) for item in need_review if _review_attr_id(item)})
    return [
        precheck_item(
            "NEED_REVIEW_ATTRIBUTES",
            _review_attr_field(attr_id),
            f"属性待复核：{attr_id}",
            severity,
            f"前往类目属性页补齐或确认 {attr_id}",
        )
        for attr_id in attr_ids
    ]


def _normalized_number(value: Any) -> str:
    try:
        return format(float(str(value or "0").replace(",", ".")), ".8f").rstrip("0").rstrip(".") or "0"
    except (TypeError, ValueError):
        return "0"


_STORE_CURRENCY_PRECHECK_ERRORS: dict[str, tuple[str, str, str]] = {
    # status -> (error_code, 消息, 下一步)
    "unresolved": (
        STORE_CURRENCY_UNRESOLVED,
        "店铺发布币种未解析",
        "前往授权页测试授权并读取发布货币，再重新核价",
    ),
    "selection_required": (
        STORE_CURRENCY_SELECTION_REQUIRED,
        "店铺发布币种待选择",
        "前往授权页从允许币种中选择发布货币，再重新核价",
    ),
    "manual_required": (
        STORE_CURRENCY_MANUAL_REQUIRED,
        "店铺发布币种需人工填写",
        "前往授权页填写 ISO 4217 币种代码，再重新核价",
    ),
    "refresh_failed": (
        STORE_CURRENCY_REFRESH_FAILED,
        "店铺发布币种读取失败",
        "前往授权页重新验证授权并读取币种，再重新核价",
    ),
}


def _selected_price_errors(product: dict[str, Any], draft: dict[str, Any], *, session: PublishValidationSession | None = None) -> list[dict[str, str]]:
    draft = single_sku_publish_draft(product, draft)
    platform = str(draft.get("platform") or "").strip().lower()
    # 发布前必须重新加载当前店铺配置：店铺授权配置是发布币种唯一事实源。
    store_config = session.store_config if session is not None else get_context().config.load_store_config()
    store = (
        store_config.get(platform)
        if isinstance(store_config.get(platform), dict)
        else {}
    )
    store_state = store_listing_currency_from_auth(
        platform,
        store_identity_for_platform(platform, store),
        store,
    )
    if not store_listing_currency_ready(store_state):
        code, message, next_action = _STORE_CURRENCY_PRECHECK_ERRORS.get(
            store_state["currency_status"],
            _STORE_CURRENCY_PRECHECK_ERRORS["unresolved"],
        )
        return [precheck_item(code, "listing_currency", message, "error", next_action)]
    store_currency = store_state["listing_currency"]

    snapshot_currency = str(draft.get("listing_currency") or "").strip().upper()
    selected = draft.get("selected_pricing") if isinstance(draft.get("selected_pricing"), dict) else {}
    if not selected:
        site = str(draft.get("site") or draft.get("site_id") or "").strip().lower()
        target_key = f"{platform}:{site}"
        pricing = draft.get("pricing") if isinstance(draft.get("pricing"), dict) else {}
        targets = pricing.get("targets") if isinstance(pricing.get("targets"), dict) else {}
        selected = next(
            (item for key, item in targets.items() if str(key).lower() == target_key and isinstance(item, dict)),
            {},
        )
        target_sites = draft.get("target_sites") if isinstance(draft.get("target_sites"), list) else []
        target = next(
            (
                item for item in target_sites
                if isinstance(item, dict)
                and str(item.get("platform") or "").lower() == platform
                and str(item.get("site") or "").lower() == site
            ),
            {},
        )
        snapshot_currency = str(
            target.get("listing_currency")
            or selected.get("listing_currency")
            or snapshot_currency
        ).strip().upper()
    if not snapshot_currency:
        return [
            precheck_item(
                PRICING_STALE,
                "pricing",
                "缺少核价币种快照，请计算并应用售价",
                "error",
                "前往核价页计算并应用当前 SKU 的售价",
            )
        ]
    if snapshot_currency != store_currency:
        return [
            precheck_item(
                STORE_CURRENCY_CHANGED,
                "listing_currency",
                "草稿币种快照与当前店铺发布币种不一致",
                "error",
                "店铺发布币种已变化，前往核价页重新核价",
            )
        ]
    listing_currency = store_currency
    applied = selected.get("applied_price") if isinstance(selected.get("applied_price"), dict) else {}
    applied_currency = str(applied.get("currency") or "").strip().upper()
    basis = selected.get("calculation_basis") if isinstance(selected.get("calculation_basis"), dict) else {}
    fingerprint = str(selected.get("calculation_fingerprint") or "").strip()
    try:
        amount_valid = float(str(applied.get("amount") or "0").replace(",", ".")) > 0
    except (TypeError, ValueError):
        amount_valid = False
    if not amount_valid or applied_currency != listing_currency:
        return [precheck_item(PRICING_STALE, "pricing", f"{listing_currency} 发布目标没有有效核价结果", "error", "前往核价页重新计算并应用该目标售价")]
    if (
        not basis
        or not pricing_calculation_fingerprint_matches(basis, fingerprint)
        or str(basis.get("listing_currency") or "").upper() != listing_currency
    ):
        return [precheck_item(PRICING_STALE, "pricing", "核价依据缺失或已变化", "error", "前往核价页重新计算并应用售价")]
    shipping = basis.get('shipping_evidence') if isinstance(basis.get('shipping_evidence'), dict) else {}
    tariff_version = shipping.get('tariff_version')
    if platform in {'yandex', 'ozon'} and tariff_version:
        versions = session.tariff_versions if session is not None else get_context().tariffs.versions()
        if tariff_version != versions.get(platform):
            return [precheck_item(PRICING_STALE, 'pricing', '国际物流运费表已更新，旧核价结果已失效',
                                 'error', '前往核价页重新计算并应用售价')]
    if (
        platform == "mercadolibre"
        and str(draft.get("site") or draft.get("site_id") or "")
        .strip()
        .upper()
        == "CBT"
        and mercadolibre_sales_condition_basis(basis.get("sites_to_sell"))
        != mercadolibre_sales_condition_basis(draft.get("sites_to_sell"))
    ):
        return [
            precheck_item(
                PRICING_STALE,
                "pricing",
                "CBT 销售国家或物流方式已变化，或其他销售条件已变化，旧核价结果失效",
                "error",
                "前往核价页重新计算并应用售价",
            )
        ]
    if (
        platform == "mercadolibre"
        and str(draft.get("site") or draft.get("site_id") or "")
        .strip()
        .upper()
        == "CBT"
        and not _pricing_target_is_usable(draft, selected)
    ):
        return [
            precheck_item(
                PRICING_STALE,
                "pricing",
                "CBT 核价结果缺少完整的市场计价模式或已应用金额",
                "error",
                "前往核价页重新计算并应用各市场价格",
            )
        ]
    basis_currency_fingerprint = str(basis.get("currency_fingerprint") or "").strip()
    if not basis_currency_fingerprint:
        return [precheck_item(PRICING_STALE, "pricing", "核价依据缺少币种指纹", "error", "前往核价页重新计算并应用售价")]
    if basis_currency_fingerprint != store_state["currency_fingerprint"]:
        return [
            precheck_item(
                STORE_CURRENCY_CHANGED,
                "pricing",
                "店铺发布币种或店铺身份已变化，旧核价失效",
                "error",
                "前往核价页重新计算并应用售价",
            )
        ]
    if session is not None and session.sku_inputs_checked:
        return []
    product_cost = product.get("cost")
    if product_cost not in (None, "") and _normalized_number(product_cost) != _normalized_number(basis.get("cost_cny")):
        return [precheck_item("PRICING_STALE", "pricing", "商品成本已变化，旧核价结果已失效", "error", "前往核价页重新计算并应用售价")]
    package = draft.get("package_dimensions") if isinstance(draft.get("package_dimensions"), dict) else {}
    draft_sku_rows = draft.get("sku_items") if isinstance(draft.get("sku_items"), list) else []
    selected_rows = [row for row in draft_sku_rows if isinstance(row, dict) and row.get("selected")]
    if len(selected_rows) == 1 and isinstance(product, dict):
        from erp_web.product_model.package_facts import pricing_package_dimensions

        target_sku_id = str(selected_rows[0].get("sku_id") or "").strip()
        fact_row = next(
            (row for row in (product.get("sku_items") or []) if isinstance(row, dict) and str(row.get("id") or "").strip() == target_sku_id),
            None,
        )
        if fact_row is not None:
            package = pricing_package_dimensions(product, fact_row)
    for package_key, basis_key in (
        ("weight_kg", "weight_kg"),
        ("length_cm", "length_cm"),
        ("width_cm", "width_cm"),
        ("height_cm", "height_cm"),
    ):
        if _normalized_number(package.get(package_key)) != _normalized_number(basis.get(basis_key)):
            return [precheck_item("PRICING_STALE", "pricing", "重量或包装尺寸已变化，旧核价结果已失效", "error", "前往核价页重新计算并应用售价")]
    return []


def _draft_already_published_sku(draft: dict[str, Any], sku_code: str) -> bool:
    status = str(draft.get("publish_status") or "").strip().lower()
    if status in {"published", "real_publish_success", "success"}:
        return True
    last_task = draft.get("last_publish_task") if isinstance(draft.get("last_publish_task"), dict) else {}
    if sku_code and str(last_task.get("offer_id") or "").strip() == sku_code:
        return True
    for row in draft.get("sku_items") or []:
        if not isinstance(row, dict):
            continue
        if sku_code and str(row.get("sku") or "").strip() != sku_code:
            continue
        pubs = row.get("publications")
        if isinstance(pubs, dict) and any(bool(v) for v in pubs.values()):
            return True
    return False


def _local_sku_conflict_warning(
    session: PublishValidationSession,
    platform: str,
    draft: dict[str, Any],
    sku_code: str,
    store: dict[str, Any] | None = None,
) -> dict[str, str] | None:
    if not sku_code:
        return None
    from erp_web.services.online_product_service import account_identity

    acct = account_identity(platform, {platform: store or {}}) if isinstance(store, dict) else ""
    message = session.local_sku_conflict(
        platform,
        sku_code,
        account_id=acct,
        exclude_draft_id=str(draft.get("draft_id") or "").strip(),
        already_published=_draft_already_published_sku(draft, sku_code),
    )
    if not message:
        return None
    return precheck_item(
        "LOCAL_SKU_CONFLICT",
        "sku",
        message,
        "warning",
        "前往 SKU 资料核对或修改卖家 SKU 编码，避免同店重复",
    )


def _draft_yandex_shipping_selection(draft: dict[str, Any]) -> dict[str, Any]:
    site = str(draft.get("site") or draft.get("site_id") or "global").strip().lower()
    key = f"yandex:{site}"
    pricing = draft.get("pricing") if isinstance(draft.get("pricing"), dict) else {}
    targets = pricing.get("targets") if isinstance(pricing.get("targets"), dict) else {}
    target_quote = next(
        (val for tkey, val in targets.items() if str(tkey).lower() == key and isinstance(val, dict)),
        {},
    )
    selection = target_quote.get("shipping_selection")
    if isinstance(selection, dict) and selection:
        return selection
    basis = target_quote.get("calculation_basis") if isinstance(target_quote.get("calculation_basis"), dict) else {}
    basis_selection = basis.get("shipping_selection")
    return basis_selection if isinstance(basis_selection, dict) else {}


def validate_mercadolibre_draft(
    product: dict[str, Any],
    config: dict[str, Any],
    category_record: dict[str, Any] | None = None,
    *,
    category_definition: CategoryDefinition | None = None,
    category_currency_cache: dict[tuple[str, str], tuple[str, ...]] | None = None,
    session: PublishValidationSession | None = None,
) -> dict[str, Any]:
    session = session if session is not None else PublishValidationSession()
    raw_sites_to_sell = mercadolibre_selected_raw_sites_to_sell(product)
    product = normalize_product_fields(product)
    draft = _draft_for_selected_target(product, "mercadolibre")
    store = config.get("mercadolibre", {}) if isinstance(config.get("mercadolibre"), dict) else {}
    if category_record is None and category_definition is not None:
        category_record = definition_to_legacy_record(category_definition)
    summary = _required_attribute_summary(product, "mercadolibre", category_record)
    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    auth_status, auth_next = _masked_auth_status("mercadolibre", config)
    title_limit = platform_title_limit("mercadolibre")
    title = str(draft.get("title") or "").strip()
    global_title = str(draft.get("global_title") or "").strip()
    description = str(draft.get("description") or "").strip()
    category_id = str(draft.get("category_id") or "").strip()
    category_id_upper = category_id.upper()
    site_id = str(draft.get("site") or draft.get("site_id") or store.get("site_id") or "").strip().upper()
    category_path = str(draft.get("category_path") or "").strip()
    attrs = draft.get("attributes") if isinstance(draft.get("attributes"), dict) else {}
    pkg = draft.get("package_dimensions") if isinstance(draft.get("package_dimensions"), dict) else {}
    images = _draft_images(product, "mercadolibre", draft)
    for problem in get_context().image_delivery.inspect_mercado_sources(product):
        errors.append({**precheck_item(problem.code, "images", problem.message, "error", problem.next_action),
                       "affected_asset_ids": [problem.asset_id]})
    listing_model = str(store.get("listing_model") or "").strip()
    if auth_status in {"未配置", "已保存，未测试", "测试失败", "Token 过期", "权限不足", "被限流"}:
        code = "AUTH_TOKEN_EXPIRED" if auth_status == "Token 过期" else "AUTH_NOT_CONFIGURED"
        errors.append(precheck_item(code, "auth", f"Mercado Libre 授权状态：{auth_status}", "error", auth_next or "前往授权页测试授权"))
    if site_id != "CBT":
        errors.append(
            precheck_item(
                "MERCADOLIBRE_CBT_TARGET_REQUIRED",
                "site",
                "Mercado Libre 只允许 CBT Global Selling 一级草稿",
                "error",
                "将 MLM、MLB、MLC、MCO 等市场改到 sites_to_sell 中选择",
            )
        )
    if str(store.get("account_site_id") or "").strip().upper() != "CBT":
        errors.append(
            precheck_item(
                "MERCADOLIBRE_CBT_ACCOUNT_REQUIRED",
                "auth",
                "当前授权不是 CBT Global Selling 父账号",
                "error",
                "前往授权页重新授权 CBT 父账号",
            )
        )
    if listing_model not in {
        MERCADOLIBRE_LISTING_MODEL_USER_PRODUCTS,
        MERCADOLIBRE_LISTING_MODEL_TRADITIONAL_GLOBAL_ITEMS,
    }:
        errors.append(
            precheck_item(
                "MERCADOLIBRE_LISTING_MODEL_REQUIRED",
                "auth",
                "尚未从 /users tags 解析 Mercado Libre 刊登模型",
                "error",
                "前往授权页重新验证账号并读取刊登模型",
            )
        )
    if (
        listing_model == MERCADOLIBRE_LISTING_MODEL_USER_PRODUCTS
        and store.get("user_product_seller") is not True
    ):
        errors.append(
            precheck_item(
                "MERCADOLIBRE_USER_PRODUCTS_REQUIRED",
                "auth",
                "当前账号未返回 user_product_seller 标签",
                "error",
                "联系 Mercado Libre 为账号开通 User Products 后重新测试授权",
            )
        )
    if not title:
        errors.append(precheck_item("TITLE_MISSING", "title", "缺少本地化标题", "error", "前往商品编辑页补齐本地化标题"))
    elif len(title) > title_limit:
        errors.append(precheck_item("TITLE_TOO_LONG", "title", f"标题长度超过 {title_limit} 字符限制", "error", "压缩 Mercado Libre 标题长度"))
    if listing_model == MERCADOLIBRE_LISTING_MODEL_TRADITIONAL_GLOBAL_ITEMS:
        if not global_title:
            errors.append(
                precheck_item(
                    "GLOBAL_TITLE_MISSING",
                    "global_title",
                    "缺少 CBT 根英文标题",
                    "error",
                    "前往商品编辑页填写 Mercado Libre CBT 根英文标题",
                )
            )
        elif len(global_title) > title_limit:
            errors.append(
                precheck_item(
                    "GLOBAL_TITLE_TOO_LONG",
                    "global_title",
                    f"CBT 根英文标题长度超过 {title_limit} 字符限制",
                    "error",
                    "压缩 Mercado Libre CBT 根英文标题长度",
                )
            )
    if not description:
        errors.append(precheck_item("DESCRIPTION_MISSING", "description", "缺少描述", "error", "前往商品编辑页补齐描述"))
    if not category_id:
        errors.append(precheck_item("CATEGORY_MISSING", "category_id", "缺少 Mercado Libre 类目 ID", "error", "前往类目属性页选择类目"))
    elif not category_path:
        warnings.append(precheck_item("CATEGORY_PATH_MISSING", "category_path", "类目路径为空，建议重新实时匹配类目", "warning", "前往类目属性页重新选择类目"))
    if site_id == "CBT" and category_id and not category_id_upper.startswith("CBT"):
        errors.append(precheck_item("CATEGORY_SITE_MISMATCH", "category_id", "CBT 发布必须使用 CBT 类目 ID", "error", "前往类目属性页重新实时选择 CBT 类目"))
    if listing_model == MERCADOLIBRE_LISTING_MODEL_TRADITIONAL_GLOBAL_ITEMS:
        publication = normalize_mercadolibre_publication(
            draft.get("publication")
        )
        parent_item_id = str(
            publication.get("parent_item_id") or ""
        ).strip()
        if parent_item_id:
            confirmed_payload = (
                publication.get("confirmed_payload")
                if isinstance(publication.get("confirmed_payload"), dict)
                else {}
            )
            confirmed_category_id = str(
                confirmed_payload.get("category_id") or ""
            ).strip().upper()
            if (
                confirmed_payload.get("contract_version")
                != MERCADOLIBRE_TRADITIONAL_CONFIRMED_PAYLOAD_VERSION
                or not confirmed_category_id
            ):
                errors.append(
                    precheck_item(
                        MERCADOLIBRE_PARENT_PAYLOAD_IDENTITY_MISSING,
                        "publication.confirmed_payload",
                        "已有父刊登缺少最新的已确认 payload 快照。",
                        "error",
                        "删除当前草稿并按最新发布契约重新创建。",
                    )
                )
            elif category_id_upper != confirmed_category_id:
                errors.append(
                    precheck_item(
                        MERCADOLIBRE_PARENT_CATEGORY_IMMUTABLE,
                        "category_id",
                        (
                            f"已有父刊登使用 {confirmed_category_id}，不能改为 "
                            f"{category_id_upper}。"
                        ),
                        "error",
                        (
                            "使用新共享类目重新创建父刊登；旧刊登是否暂停需"
                            "单独确认。"
                        ),
                    )
                )
    if summary["missing"]:
        for field in summary["missing"]:
            attr_id = str(field).split(".", 1)[-1]
            errors.append(precheck_item("REQUIRED_ATTRIBUTE_MISSING", field, f"缺少必填属性：{attr_id}", "error", "前往类目属性页补齐必填属性"))
    if category_definition is not None and listing_model in {
        MERCADOLIBRE_LISTING_MODEL_USER_PRODUCTS,
        MERCADOLIBRE_LISTING_MODEL_TRADITIONAL_GLOBAL_ITEMS,
    }:
        compilation = compile_mercadolibre_attributes(
            draft,
            category_definition,
            listing_model=listing_model,
        )
        if any(item.get("id") == "EMPTY_GTIN_REASON" for item in compilation.attributes):
            warnings.append(precheck_item(
                "UPC_MISSING", "attributes.EMPTY_GTIN_REASON",
                "UPC / GTIN 为空，将提交所填的条码缺失原因", "warning",
                "确认缺失原因符合商品实际情况",
            ))
        for issue in compilation.issues:
            errors.append(
                precheck_item(
                    issue.code,
                    issue.field,
                    issue.message,
                    "error",
                    "前往类目属性页修正该属性后重新预检",
                )
            )
    if not str(draft.get("brand") or "").strip():
        errors.append(precheck_item("BRAND_MISSING", "brand", "Brand 为空", "error", "前往类目属性页确认 Brand"))
    if not str(draft.get("model") or "").strip():
        errors.append(precheck_item("MODEL_MISSING", "model", "Model 为空", "error", "前往类目属性页确认 Model"))
    sku = str(draft.get("sku") or "").strip()
    if not sku:
        errors.append(precheck_item("SKU_MISSING", "sku", "SKU 为空", "error", "前往商品编辑页填写 SKU"))
    elif warning := _local_sku_conflict_warning(session, "mercadolibre", draft, sku, store):
        warnings.append(warning)
    errors.extend(_selected_price_errors(product, draft, session=session))
    # 类目级允许币种约束（迁移方案 §12 检查 5）：仅当店铺币种已 ready 且类目
    # 返回允许集时校验；读取失败或类目无允许集视为无约束，绝不反向改店铺币种。
    store_state = store_listing_currency_from_auth(
        "mercadolibre",
        store_identity_for_platform("mercadolibre", store),
        store,
    )
    if site_id == "CBT":
        if (
            store_listing_currency_ready(store_state)
            and store_state["listing_currency"] != "USD"
        ):
            errors.append(
                precheck_item(
                    MERCADOLIBRE_CBT_CURRENCY_INVALID,
                    "listing_currency",
                    "标准 CBT Global Selling 刊登币种必须为 USD",
                    "error",
                    "前往授权页重新验证 CBT 店铺币种，再重新核价",
                )
            )
        _, target_issues = mercadolibre_global_target_contract(
            raw_sites_to_sell,
            store.get("marketplace_bindings"),
            listing_model=listing_model,
            require_user_products=(
                listing_model == MERCADOLIBRE_LISTING_MODEL_USER_PRODUCTS
            ),
            require_pricing_amounts=True,
            language=str(draft.get("language") or "").strip(),
        )
        for issue in target_issues:
            code = issue["code"]
            if code == MERCADOLIBRE_SALES_TARGET_NOT_AUTHORIZED:
                next_action = "前往授权页重新验证账号并读取已开通市场"
            elif code == MERCADOLIBRE_FULLY_MANAGED_UNSUPPORTED:
                next_action = (
                    "当前 CBT 卖家属于 Fully Managed，需另行接入 "
                    "global_net_proceeds 价格流程"
                )
            else:
                next_action = "前往商品草稿选择账号已开通的销售国家与物流方式"
            errors.append(
                precheck_item(
                    code,
                    issue["field"],
                    issue["message"],
                    "error",
                    next_action,
                )
            )
    if store_listing_currency_ready(store_state) and category_id:
        # SKU 投影共享本次评估的查询结果；空结果也必须复用，避免失败时逐 SKU 重试。
        currency_cache = category_currency_cache if category_currency_cache is not None else {}
        currency_key = (category_id, str(store.get("access_token") or "").strip())
        if currency_key not in currency_cache:
            currency_cache[currency_key] = tuple(mercadolibre_category_allowed_currencies(*currency_key))
        allowed_currencies = currency_cache[currency_key]
        if allowed_currencies and store_state["listing_currency"] not in allowed_currencies:
            errors.append(
                precheck_item(
                    "CATEGORY_CURRENCY_MISMATCH",
                    "listing_currency",
                    (
                        f"该类目仅允许 {('、'.join(allowed_currencies))} 发布，"
                        f"店铺发布币种 {store_state['listing_currency']} 不在允许集内"
                    ),
                    "error",
                    "前往类目属性页重新选择类目，或在授权页调整店铺发布币种后重新核价",
                )
            )
    raw_stock = str(draft.get("stock") or "").strip()
    if not (session.sku_inputs_checked and not raw_stock.isdigit()):
        try:
            if int(float(raw_stock or "0")) <= 0:
                raise ValueError
        except Exception:
            errors.append(precheck_item("STOCK_MISSING", "stock", "库存缺失或无效", "error", "前往商品编辑页填写库存"))
    if not images:
        errors.append(precheck_item("IMAGE_MISSING", "images", "缺少商品图片", "error", "前往图片池导入并勾选图片"))
    if images and not _has_main_image(product, "mercadolibre", draft):
        errors.append(precheck_item("MAIN_IMAGE_MISSING", "images", "缺少主图", "error", "前往图片池设置主图"))
    errors.extend(mercadolibre_parent_package_errors(pkg))
    errors.extend(
        mercadolibre_market_rule_errors(
            raw_sites_to_sell,
            pkg,
            marketplace_bindings=store.get("marketplace_bindings"),
        )
    )

    def review_item_resolved(item: str) -> bool:
        field = str(item or "").strip()
        attr_id = field.split(".", 1)[-1] if field.startswith("attributes.") else field
        package_map = {
            "PACKAGE_LENGTH": "length_cm",
            "PACKAGE_WIDTH": "width_cm",
            "PACKAGE_HEIGHT": "height_cm",
            "PACKAGE_WEIGHT": "weight_kg",
            "SELLER_PACKAGE_LENGTH": "length_cm",
            "SELLER_PACKAGE_WIDTH": "width_cm",
            "SELLER_PACKAGE_HEIGHT": "height_cm",
            "SELLER_PACKAGE_WEIGHT": "weight_kg",
        }
        if attr_id in package_map and str(pkg.get(package_map[attr_id]) or "").strip():
            return True
        return bool(attr_id and str(attrs.get(attr_id) or "").strip())

    need_review: list[str] = []
    local_missing_attributes = [
        field
        for field in validate_category_precheck(product, "mercadolibre", category_record)
        if str(field).startswith("attributes.") and not review_item_resolved(str(field))
    ] if isinstance(category_record, dict) else []
    for item in draft.get("validation_errors") or []:
        raw_field = _review_field_from_item(item)
        if raw_field == "attributes":
            need_review.extend(local_missing_attributes)
        elif raw_field and not review_item_resolved(raw_field):
            need_review.append(raw_field)
    if need_review:
        errors.extend(_review_precheck_items(need_review, "error"))
    # Mercado 发布条款的唯一事实源是当前草稿；配置或商品级旧值不能在用户
    # 清空保修条款后悄悄回流到预检与 payload。
    sale_terms: Any = (
        draft.get("sale_terms")
        if isinstance(draft.get("sale_terms"), list)
        else []
    )
    warranty_type = next(
        (
            item
            for item in sale_terms
            if isinstance(item, dict)
            and str(item.get("id") or "").strip() == "WARRANTY_TYPE"
            and str(
                item.get("value_id")
                or item.get("value_name")
                or ""
            ).strip()
        ),
        None,
    )
    if warranty_type is None:
        errors.append(precheck_item("SALE_TERMS_MISSING", "sale_terms", "sale_terms / warranty 尚未配置完整", "error", "前往平台属性页补齐保修条款"))
    market_precheck = build_mercadolibre_market_precheck(
        raw_sites_to_sell,
        errors=errors,
        warnings=warnings,
    )
    public_errors = mercadolibre_public_precheck_issues(errors)
    public_warnings = mercadolibre_public_precheck_issues(warnings)
    return {
        "platform": "mercadolibre",
        "ok": not public_errors,
        "errors": public_errors,
        "warnings": public_warnings,
        "parent": market_precheck["parent"],
        "markets": market_precheck["markets"],
        "checked_at": collect_time_iso(),
    }


def validate_yandex_draft(
    product: dict[str, Any], config: dict[str, Any], category_record: dict[str, Any] | None = None,
    *, session: PublishValidationSession | None = None,
) -> dict[str, Any]:
    """原始商品入口；规范化一次后交给无重复规范化的校验主体。"""
    return validate_prepared_yandex_draft(
        normalize_product_fields(product), config, category_record,
        session=session,
    )


def validate_prepared_yandex_draft(
    product: dict[str, Any], config: dict[str, Any], category_record: dict[str, Any] | None = None,
    *, session: PublishValidationSession | None = None,
) -> dict[str, Any]:
    """检查规范化后的单 SKU 投影；组入口只需规范化一次整组商品。"""
    session = session if session is not None else PublishValidationSession()
    draft = _draft_for_selected_target(product, "yandex")
    store = config.get("yandex", {}) if isinstance(config.get("yandex"), dict) else {}
    errors: list[dict[str, str]] = []
    warnings: list[dict[str, str]] = []
    try:
        guarantee = compile_yandex_guarantee_period(draft.get("guarantee_period"))
        if guarantee is None:
            warnings.append(precheck_item("YANDEX_GUARANTEE_PERIOD_MISSING", "guarantee_period", "尚未填写保修期限，平台可能要求补充", "warning", "按实际售后承诺填写 Yandex 保修期限"))
    except ValueError as exc:
        errors.append(precheck_item("YANDEX_GUARANTEE_PERIOD_INVALID", "guarantee_period", str(exc), "error", "检查保修时长、单位和说明"))
    yandex_logistics_failed = False
    if str(store.get('placement_type') or '').upper() == 'FBS':
        from erp_web.services.yandex_logistics_service import draft_fulfillment_plan
        if error := session.yandex_logistics_error(draft_fulfillment_plan(draft)):
            yandex_logistics_failed = True
            errors.append(precheck_item('YANDEX_LOGISTICS_INVALID', 'pricing', error, 'error', '在系统设置中指定 Yandex 发布仓库运输模式后重新核价'))
    if not yandex_logistics_failed:
        selection = _draft_yandex_shipping_selection(draft)
        if selection_error := session.yandex_shipping_selection_error(selection):
            errors.append(precheck_item(
                'YANDEX_SHIPPING_SELECTION_INVALID',
                'pricing',
                selection_error,
                'error',
                '前往核价页重新选择当前账号可用的发布仓库与物流方式并应用售价',
            ))
    auth_status, auth_next = _masked_auth_status("yandex", config)
    # “已保存，未测试”同样阻断发布：凭证或 Campaign ID 切换后必须重新
    # 通过在线授权校验，才能派生 business_id 与价格/库存能力。
    if auth_status in {"未配置", "已保存，未测试", "测试失败", "Token 过期", "权限不足", "被限流"}:
        code = "AUTH_TOKEN_EXPIRED" if auth_status == "Token 过期" else "AUTH_NOT_CONFIGURED"
        errors.append(precheck_item(code, "auth", f"Yandex 授权状态：{auth_status}", "error", auth_next or "前往授权页测试授权"))
    if auth_status == "测试成功" and not str(store.get("business_id") or "").strip():
        errors.append(precheck_item("AUTH_DETAIL_MISSING", "auth", "Yandex business_id 尚未通过在线授权校验派生", "error", "前往授权页重新测试授权"))
    title = str(draft.get("title") or "").strip()
    title_limit = platform_title_limit("yandex")
    description = str(draft.get("description") or "").strip()
    category_id = str(draft.get("category_id") or store.get("category_id") or "").strip()
    sku = str(draft.get("sku") or "").strip()
    if not title:
        errors.append(precheck_item("TITLE_MISSING", "title", "缺少标题", "error", "前往商品编辑页补齐标题"))
    elif len(title) > title_limit:
        errors.append(precheck_item("TITLE_TOO_LONG", "title", f"标题长度超过 {title_limit} 字符限制", "error", "压缩 Yandex 公共标题或该 SKU 独立标题长度"))
    if not description:
        errors.append(precheck_item("DESCRIPTION_MISSING", "description", "缺少描述", "error", "前往商品编辑页补齐描述"))
    if not category_id:
        errors.append(precheck_item("CATEGORY_MISSING", "category_id", "缺少 Yandex 类目 ID", "error", "前往类目属性页选择叶子类目"))
    elif not category_id.isdigit() or int(category_id) <= 0:
        errors.append(precheck_item("CATEGORY_INVALID", "category_id", "Yandex 类目 ID 必须是正整数（只能选择叶子类目）", "error", "前往类目属性页重新选择叶子类目"))
    ancestor_ids = session.yandex_ancestor_ids(
        category_id,
        api_token=str(store.get("api_token") or ""),
        category_record=category_record,
    )
    if issue := forbidden_category_issue(
        "yandex", category_id, session.forbidden_categories, ancestor_ids=ancestor_ids,
    ):
        errors.append(issue)
    # 稳定 offerId 身份：服务端比较 draft.sku 与历史发布身份，前端锁定
    # 输入只是交互提示，不能充当约束。
    conflict = yandex_offer_identity_conflict(draft)
    if conflict:
        errors.append(precheck_item("OFFER_IDENTITY_CHANGED", "sku", conflict, "error", "确认要创建新的远端商品，或恢复原 SKU 后再发布"))
    definitions_map, required_definitions = session.yandex_schema_definitions(category_record)
    attribute_checks = yandex_attribute_checks(
        product,
        draft,
        category_record,
        definitions_map=definitions_map,
        required_definitions=required_definitions,
    )
    invalid_dictionary_ids = set(attribute_checks["dictionary"])
    for attr_id in sorted(invalid_dictionary_ids):
        errors.append(
            precheck_item(
                "ATTRIBUTE_DICTIONARY_VALUE_REQUIRED",
                f"attributes.{attr_id}",
                f"Yandex 属性 {attr_id} 必须从平台枚举中选择",
                "error",
                "前往类目属性页搜索并选择平台允许的值",
            )
        )
    for attr_id in attribute_checks["units"]:
        errors.append(
            precheck_item(
                "ATTRIBUTE_UNIT_INVALID",
                f"attributes.{attr_id}",
                f"Yandex 属性 {attr_id} 的单位不在类目允许范围内",
                "error",
                "前往类目属性页选择类目允许的单位",
            )
        )
    for attr_id, message in attribute_checks["text"].items():
        errors.append(precheck_item(
            "ATTRIBUTE_TEXT_FORMAT_INVALID", f"attributes.{attr_id}",
            message if message.startswith("Yandex ") else f"Yandex 属性 {attr_id}：{message}", "error",
            "前往类目属性页按每行一个“属性名:属性值”修正，选填且无额外信息时可清空",
        ))
    # 必填属性是否解决由共享 owner 唯一裁定，这里不复制规则。
    for field in attribute_checks["missing"]:
        attr_id = str(field).split(".", 1)[-1]
        if attr_id in invalid_dictionary_ids:
            continue
        errors.append(precheck_item("REQUIRED_ATTRIBUTE_MISSING", field, f"缺少 Yandex 必填属性：{attr_id}", "error", "前往类目属性页补齐必填属性"))
    if not str(draft.get("brand") or "").strip():
        errors.append(precheck_item("BRAND_MISSING", "brand", "品牌为空", "error", "前往类目属性页确认 Brand"))
    if not sku:
        errors.append(precheck_item("SKU_MISSING", "sku", "SKU 为空", "error", "前往商品编辑页填写 SKU"))
    elif warning := _local_sku_conflict_warning(session, "yandex", draft, sku, store):
        warnings.append(warning)
    errors.extend(_selected_price_errors(product, draft, session=session))
    if not session.sku_inputs_checked and not str(draft.get("stock") or "").strip():
        errors.append(precheck_item("STOCK_MISSING", "stock", "库存缺失", "error", "前往商品编辑页填写库存"))
    if draft.get("video_asset_ids"):
        from erp_web.product_model.video_model import validate_video_bindings
        from erp_web.services.video_service import video_path
        try:
            validate_video_bindings(product, draft)
            ctx = get_context()
            if session.images.profile is None:
                session.images.profile = ctx.image_delivery.current_profile()
            for digest in draft["video_asset_ids"]:
                if not video_path(ctx.paths.data_dir / "videos", digest).is_file():
                    raise ValueError("本地视频文件缺失")
        except ValueError as exc:
            errors.append(precheck_item("VIDEO_INVALID", "video_asset_ids", str(exc), "error", "检查草稿视频和默认 S3 托管配置"))
    images = _draft_images(product, "yandex", draft, watermark_enabled=session.watermark_enabled)
    if not images:
        errors.append(precheck_item("IMAGE_MISSING", "images", "缺少图片", "error", "前往图片池导入图片"))
    else:
        problems = get_context().image_delivery.inspect_product(product, "yandex", cache=session.images)
        image_issues = PrecheckIssues()
        for problem in problems:
            image_issues.add({**precheck_item(problem.code, "images", problem.message, "error", problem.next_action),
                              "affected_asset_ids": [problem.asset_id]})
        errors.extend(image_issues.values())
    pkg = draft.get("package_dimensions") if isinstance(draft.get("package_dimensions"), dict) else {}
    for field in ("length_cm", "width_cm", "height_cm"):
        try:
            if float(str(pkg.get(field) or "0").replace(",", ".")) <= 0:
                raise ValueError
        except (TypeError, ValueError):
            errors.append(precheck_item("PACKAGE_DIMENSIONS_MISSING", f"package_dimensions.{field}", f"{field} 缺失", "error", "前往核价页补齐尺寸"))
    try:
        if float(str(pkg.get("weight_kg") or "0").replace(",", ".")) <= 0:
            raise ValueError
    except (TypeError, ValueError):
        errors.append(precheck_item("WEIGHT_MISSING", "package_dimensions.weight_kg", "重量缺失", "error", "前往核价页补齐重量"))
    need_review = [field for item in draft.get("validation_errors") or [] if (field := _review_field_from_item(item))]
    if need_review:
        warnings.extend(_review_precheck_items(need_review, "warning"))
    if not str(draft.get("language") or "").strip():
        warnings.append(precheck_item("LANGUAGE_MISSING", "language", "俄语标题/描述尚未确认", "warning", "发布前确认 Yandex 文案语言"))
    return {"platform": "yandex", "ok": not errors, "errors": errors, "warnings": warnings, "checked_at": collect_time_iso()}


def validate_ozon_draft(
    product: dict[str, Any],
    config: dict[str, Any],
    category_record: dict[str, Any] | None = None,
    *,
    session: PublishValidationSession | None = None,
) -> dict[str, Any]:
    session = session if session is not None else PublishValidationSession()
    product = normalize_product_fields(product)
    draft = _draft_for_selected_target(product, "ozon")
    store = config.get("ozon", {}) if isinstance(config.get("ozon"), dict) else {}
    errors: list[dict[str, str]] = []
    warnings: list[dict[str, str]] = []
    auth_status, auth_next = _masked_auth_status("ozon", config)
    if auth_status in {"未配置", "测试失败", "Token 过期", "权限不足", "被限流"}:
        errors.append(precheck_item("AUTH_NOT_CONFIGURED", "auth", f"Ozon 授权状态：{auth_status}", "error", auth_next or "前往授权页测试授权"))
    title = str(draft.get("title") or "").strip()
    title_limit = platform_title_limit("ozon")
    if not title:
        errors.append(precheck_item("TITLE_MISSING", "title", "缺少标题", "error", "前往商品编辑页补齐标题"))
    elif len(title) > title_limit:
        errors.append(precheck_item("TITLE_TOO_LONG", "title", f"标题长度超过 {title_limit} 字符限制", "error", "压缩 Ozon 公共标题或该 SKU 独立标题长度"))
    if not str(draft.get("description") or "").strip():
        errors.append(precheck_item("DESCRIPTION_MISSING", "description", "缺少描述", "error", "前往商品编辑页补齐描述"))
    type_id, description_category_id = ozon_category_pair(product)
    if not type_id:
        errors.append(precheck_item("CATEGORY_MISSING", "category_id", "缺少 Ozon Category / Type ID", "error", "前往类目属性页选择类目"))
    elif not description_category_id:
        errors.append(precheck_item("CATEGORY_PAIR_MISSING", "category_id", "Ozon 类目缺少 type_id 与 description_category_id 配对", "error", "前往类目属性页重新选择 Ozon 实时类目"))
    invalid_dictionary_ids = set(ozon_invalid_dictionary_attributes(product, category_record))
    for attr_id in sorted(invalid_dictionary_ids):
        errors.append(
            precheck_item(
                "ATTRIBUTE_DICTIONARY_VALUE_REQUIRED",
                f"attributes.{attr_id}",
                f"Ozon 属性 {attr_id} 必须从平台枚举中选择",
                "error",
                "前往类目属性页搜索并选择平台允许的值",
            )
        )
    for field in ozon_required_attributes_missing(product, category_record):
        attr_id = str(field).split(".", 1)[-1]
        if attr_id in invalid_dictionary_ids:
            continue
        errors.append(precheck_item("REQUIRED_ATTRIBUTE_MISSING", field, f"缺少 Ozon 必填属性：{attr_id}", "error", "前往类目属性页补齐必填属性"))
    if not str(draft.get("brand") or "").strip():
        errors.append(precheck_item("BRAND_MISSING", "brand", "品牌为空", "error", "前往类目属性页确认 Brand"))
    if not str(draft.get("model") or "").strip():
        errors.append(precheck_item("MODEL_MISSING", "model", "型号为空", "error", "前往类目属性页确认 Model"))
    sku = str(draft.get("sku") or "").strip()
    if not sku:
        errors.append(precheck_item("SKU_MISSING", "sku", "SKU 为空", "error", "前往商品编辑页填写 SKU"))
    elif warning := _local_sku_conflict_warning(session, "ozon", draft, sku, store):
        warnings.append(warning)
    errors.extend(_selected_price_errors(product, draft, session=session))
    if not session.sku_inputs_checked and not str(draft.get("stock") or "").strip():
        errors.append(precheck_item("STOCK_MISSING", "stock", "库存缺失", "error", "前往商品编辑页填写库存"))
    images = _draft_images(product, "ozon", draft, watermark_enabled=session.watermark_enabled)
    if not images:
        errors.append(precheck_item("IMAGE_MISSING", "images", "缺少图片", "error", "前往图片池导入图片"))
    else:
        problems = get_context().image_delivery.inspect_product(product, "ozon", cache=session.images)
        image_issues = PrecheckIssues()
        for problem in problems:
            image_issues.add({**precheck_item(problem.code, "images", problem.message, "error", problem.next_action),
                              "affected_asset_ids": [problem.asset_id]})
        errors.extend(image_issues.values())
    pkg = draft.get("package_dimensions") if isinstance(draft.get("package_dimensions"), dict) else {}
    for field in ("length_cm", "width_cm", "height_cm"):
        try:
            if float(str(pkg.get(field) or "0").replace(",", ".")) <= 0:
                raise ValueError
        except (TypeError, ValueError):
            errors.append(precheck_item("PACKAGE_DIMENSIONS_MISSING", f"package_dimensions.{field}", f"{field} 缺失", "error", "前往核价页补齐尺寸"))
    try:
        if float(str(pkg.get("weight_kg") or "0").replace(",", ".")) <= 0:
            raise ValueError
    except (TypeError, ValueError):
        errors.append(precheck_item("WEIGHT_MISSING", "package_dimensions.weight_kg", "重量缺失", "error", "前往核价页补齐重量"))
    need_review = [field for item in draft.get("validation_errors") or [] if (field := _review_field_from_item(item))]
    if need_review:
        warnings.extend(_review_precheck_items(need_review, "warning"))
    return {"platform": "ozon", "ok": not errors, "errors": errors, "warnings": warnings, "checked_at": collect_time_iso()}


def validate_platform_draft(
    product: dict[str, Any],
    platform: str,
    config: dict[str, Any],
    category_record: dict[str, Any] | None = None,
) -> dict[str, Any]:
    platform = str(platform or "").strip().lower()
    if platform == "mercadolibre":
        return validate_mercadolibre_draft(product, config, category_record)
    if platform == "yandex":
        return validate_yandex_draft(product, config, category_record)
    if platform == "ozon":
        return validate_ozon_draft(product, config, category_record)
    return {
        "platform": platform,
        "ok": False,
        "errors": [precheck_item("UNSUPPORTED_PLATFORM", "platform", "不支持的平台", "error", "切换到受支持的平台")],
        "warnings": [],
        "checked_at": collect_time_iso(),
    }


def apply_precheck_to_product(product: dict[str, Any], platform: str, precheck: dict[str, Any], status: str = "") -> dict[str, Any]:
    normalized = normalize_product_fields(product)
    draft = deepcopy(_draft_for_platform(normalized, platform))
    combined = list(precheck.get("errors") or []) + list(precheck.get("warnings") or [])
    draft["validation_errors"] = combined
    requested_status = status or ("ready" if precheck.get("ok") else "not_ready")
    current_publish_status = str(draft.get("publish_status") or "").strip().lower()
    if current_publish_status in {"published", "real_publish_success", "success"} and requested_status in {"ready", "not_ready", "local_precheck_passed"}:
        draft["publish_status"] = current_publish_status
    else:
        draft["publish_status"] = requested_status
    # 预检历史不再内嵌 draft_json（publish_logs 统一走 SQLite 表）。
    draft.pop("publish_logs", None)
    normalized.setdefault("drafts", {})[platform] = draft
    normalized["publish_preview"] = {
        **(normalized.get("publish_preview") if isinstance(normalized.get("publish_preview"), dict) else {}),
        platform: precheck,
    }
    return normalize_product_fields(normalized)


__all__ = [
    "apply_precheck_to_product",
    "validate_mercadolibre_draft",
    "validate_ozon_draft",
    "validate_platform_draft",
    "validate_yandex_draft",
]
