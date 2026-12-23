from __future__ import annotations

from unittest.mock import patch

import pytest
from tests.runtime_test_utils import sku_publish_fixture

import erp_web.runtime_units.publish_validation as publish_validation
from erp_web.context import get_context
from erp_web.runtime_units.publish_adapter import _flag_definition_unavailable
from erp_web.runtime_units.publish_context import PreparedPublishContext
from erp_web.runtime_units.category_definition_support import (
    definition_from_legacy_attributes,
)
from erp_web.runtime_units.category_refresh import normalize_ml_attribute
from erp_web.runtime_units.publish_validation import validate_mercadolibre_draft
from erp_web.schemas.category_definition import CategoryAttributeOptionPreview
from erp_web.services.listing_currency_service import compute_currency_fingerprint
from erp_web.services.mercadolibre_market_precheck import (
    MERCADOLIBRE_PACKAGE_DIMENSION_BELOW_MINIMUM,
    MERCADOLIBRE_PACKAGE_VOLUME_BELOW_MINIMUM,
    MERCADOLIBRE_PACKAGE_WEIGHT_BELOW_MINIMUM,
    mercadolibre_market_rule_errors,
    mercadolibre_parent_package_errors,
)
from erp_web.services.mercadolibre_publish_error_codes import (
    MERCADOLIBRE_PACKAGE_CARRIER_LIMIT_EXCEEDED,
)
from erp_web.services.pricing_service import pricing_calculation_fingerprint


def _ml_ready_config(
    currency: str = "USD",
    *,
    bindings: list[dict] | None = None,
    user_product_seller: bool = True,
    listing_model: str = "user_products",
) -> dict:
    fingerprint = compute_currency_fingerprint(
        "mercadolibre",
        "12345",
        currency,
        [currency],
        "locked",
        "global_selling_contract",
    )
    return {
        "mercadolibre": {
            "access_token": "x",
            "user_id": "12345",
            "site_id": "CBT",
            "account_site_id": "CBT",
            "listing_model": listing_model,
            "user_product_seller": user_product_seller,
            "marketplace_bindings": bindings
            if bindings is not None
            else [
                {
                    "seller_id": "991",
                    "site_id": "MLM",
                    "logistic_type": "remote",
                    "business_model": "",
                    "pricing_model": "price",
                    "user_product": True,
                }
            ],
            "listing_currency": currency,
            "allowed_currencies": [currency],
            "currency_mode": "locked",
            "currency_status": "ready",
            "currency_source": "global_selling_contract",
            "currency_fingerprint": fingerprint,
        },
        "listing": {},
    }


def _cn_remote_bindings(*site_ids: str) -> list[dict]:
    return [
        {
            "seller_id": f"seller-{site_id}",
            "site_id": site_id,
            "logistic_type": "remote",
            "business_model": "CBT CN International Drop Shipping",
            "pricing_model": "price",
            "user_product": True,
        }
        for site_id in site_ids
    ]


def _ml_cbt_product(
    sites_to_sell: list[dict[str, str]] | None = None,
    *,
    site: str = "CBT",
    category_id: str = "CBT1",
    language: str = "es",
) -> dict:
    targets = sites_to_sell
    if targets is None:
        targets = [{"site_id": "MLM", "logistic_type": "remote"}]
    attributes = {
        "BRAND": "Brand",
        "MODEL": "Model",
        "GTIN": "123456789012",
    }
    return sku_publish_fixture({
        "sku": "SKU-CBT",
        "drafts": {
            "mercadolibre": {
                "site": site,
                "language": language,
                "title": "Sample family name",
                "description": "Sample description",
                "category_id": category_id,
                "category_path": "Global category",
                "brand": "Brand",
                "model": "Model",
                "sku": "SKU-CBT",
                "stock": "1",
                "upc": "123456789012",
                "attributes": dict(attributes),
                "package_dimensions": {
                    "length_cm": "5",
                    "width_cm": "5",
                    "height_cm": "5",
                    "weight_kg": "0.1",
                },
                "sale_terms": [
                    {"id": "WARRANTY_TYPE", "value_name": "No warranty"}
                ],
                "shipping": {"logistic_type": "remote"},
                "sites_to_sell": targets,
                "target_sites": [
                    {
                        "platform": "mercadolibre",
                        "site": site,
                        "language": language,
                        "listing_currency": "USD",
                        "category_id": category_id,
                        "category_path": "Global category",
                        "attributes": dict(attributes),
                        "sites_to_sell": targets,
                    }
                ],
            }
        },
        "images": [
            {
                "url": "https://example.com/a.jpg",
                "selected": True,
                "platforms": ["mercadolibre"],
                "is_main": True,
            }
        ],
    }, "mercadolibre")


def _ml_category_definition():
    raw = [
        {
            "id": attribute_id,
            "name": attribute_id,
            "tags": {"required": True},
            "value_type": "number_unit" if attribute_id.startswith("PACKAGE_") else "string",
            "allowed_units": (
                [{"id": "g", "name": "g"}]
                if attribute_id == "PACKAGE_WEIGHT"
                else [{"id": "cm", "name": "cm"}]
                if attribute_id.startswith("PACKAGE_")
                else []
            ),
            "default_unit": (
                "g"
                if attribute_id == "PACKAGE_WEIGHT"
                else "cm"
                if attribute_id.startswith("PACKAGE_")
                else ""
            ),
            "values": (
                [{"id": "39205163", "name": "110/220V"}]
                if attribute_id == "VOLTAGE"
                else []
            ),
        }
        for attribute_id in (
            "BRAND",
            "MODEL",
            "VOLTAGE",
            "PACKAGE_LENGTH",
            "PACKAGE_WIDTH",
            "PACKAGE_HEIGHT",
            "PACKAGE_WEIGHT",
        )
    ]
    raw.extend(
        [
            {
                "id": "WEIGHT",
                "name": "Weight",
                "value_type": "number_unit",
                "allowed_units": [
                    {"id": "g", "name": "g"},
                    {"id": "kg", "name": "kg"},
                ],
                "default_unit": "kg",
            },
            {"id": "GTIN", "name": "GTIN", "value_type": "string"},
            {
                "id": "EMPTY_GTIN_REASON",
                "name": "Empty GTIN reason",
                "value_type": "list",
                "values": [
                    {
                        "id": "17055160",
                        "name": "The product does not have registered code",
                    }
                ],
            },
            {
                "id": "ITEM_CONDITION",
                "name": "Item condition",
                "value_type": "list",
                "values": [{"id": "2230284", "name": "New"}],
            },
            {"id": "SELLER_SKU", "name": "SKU", "value_type": "string"},
        ]
    )
    normalized = [normalize_ml_attribute(item) for item in raw]
    return definition_from_legacy_attributes(
        platform="mercadolibre",
        site="CBT",
        category_id="CBT1",
        required=[item for item in normalized if item["required"]],
        optional=[item for item in normalized if not item["required"]],
    )


def _validate(product: dict, config: dict, *, category_definition=None) -> dict:
    with patch.object(
        publish_validation,
        "mercadolibre_category_allowed_currencies",
        return_value=[],
    ):
        return validate_mercadolibre_draft(
            product,
            config,
            category_definition=category_definition,
        )


def test_mercadolibre_precheck_requires_cbt_parent_and_user_products_tag() -> None:
    regional_config = _ml_ready_config()
    regional_config["mercadolibre"]["account_site_id"] = "MLM"
    result = _validate(_ml_cbt_product(), regional_config)
    assert any(
        item["code"] == "MERCADOLIBRE_CBT_ACCOUNT_REQUIRED"
        for item in result["errors"]
    )

    no_user_products = _ml_ready_config(user_product_seller=False)
    result = _validate(_ml_cbt_product(), no_user_products)
    assert any(
        item["code"] == "MERCADOLIBRE_USER_PRODUCTS_REQUIRED"
        for item in result["errors"]
    )


def test_mercadolibre_traditional_precheck_accepts_net_proceeds_binding() -> None:
    config = _ml_ready_config(
        user_product_seller=False,
        listing_model="traditional_global_items",
        bindings=[
            {
                "seller_id": "991",
                "site_id": "MLM",
                "logistic_type": "remote",
                "business_model": "CBT CN International Drop Shipping",
                "pricing_model": "net_proceeds",
                "user_product": False,
            }
        ],
    )

    result = _validate(_ml_cbt_product(), config)

    codes = {item["code"] for item in result["errors"]}
    assert "MERCADOLIBRE_USER_PRODUCTS_REQUIRED" not in codes
    assert "MERCADOLIBRE_PRICING_MODEL_MISMATCH" not in codes
    assert "MERCADOLIBRE_SALES_TARGET_NOT_AUTHORIZED" not in codes


def test_mercadolibre_traditional_precheck_rejects_unconfirmed_parent_payload() -> None:
    product = _ml_cbt_product()
    product["drafts"]["mercadolibre"]["sku_items"][0]["publications"]["mercadolibre:cbt"] = {"result": {"publication": {
        "model": "traditional_global_items",
        "parent_item_id": "CBT100",
        "markets": [
            {
                "site_id": "MLM",
                "logistic_type": "remote",
                "item_id": "MLM100",
            }
        ],
    }}}

    result = _validate(
        product,
        _ml_ready_config(listing_model="traditional_global_items"),
    )

    assert any(
        item["code"] == "MERCADOLIBRE_PARENT_PAYLOAD_IDENTITY_MISSING"
        for item in result["errors"]
    )


def test_mercadolibre_traditional_precheck_rejects_parent_category_change() -> None:
    product = _ml_cbt_product(category_id="CBT2")
    product["drafts"]["mercadolibre"]["sku_items"][0]["publications"]["mercadolibre:cbt"] = {"result": {"publication": {
        "model": "traditional_global_items",
        "parent_item_id": "CBT100",
        "confirmed_payload": {"contract_version": 1, "category_id": "CBT1"},
        "markets": [
            {
                "site_id": "MLM",
                "logistic_type": "remote",
                "item_id": "MLM100",
            }
        ],
    }}}

    result = _validate(
        product,
        _ml_ready_config(listing_model="traditional_global_items"),
    )

    assert any(
        item["code"] == "MERCADOLIBRE_PARENT_CATEGORY_IMMUTABLE"
        for item in result["errors"]
    )


def test_mercadolibre_precheck_does_not_restore_product_upc_for_exempt_draft() -> None:
    product = _ml_cbt_product()
    product["upc"] = "725272000243"
    draft = product["drafts"]["mercadolibre"]
    product["sku_items"][0]["barcode"] = ""
    draft["allow_gtin_exemption"] = True
    draft["target_sites"][0]["attributes"].pop("GTIN", None)

    result = _validate(product, _ml_ready_config(), category_definition=_ml_category_definition())

    assert not any(item["code"] == "UPC_MISSING" for item in result["errors"])
    assert any(item["code"] == "UPC_MISSING" for item in result["warnings"])


def test_mercadolibre_precheck_rejects_brand_outside_restricted_candidates() -> None:
    product = _ml_cbt_product()
    product["brand"] = "蔚小电"
    definition = _ml_category_definition()
    brand = definition.attribute_by_id("BRAND")
    assert brand is not None
    definition = definition.model_copy(
        update={
            "required": tuple(
                brand.model_copy(
                    update={
                        "allow_custom_values": False,
                        "value_mode": "strict_enum",
                        "is_dictionary": True,
                        "options": (
                            CategoryAttributeOptionPreview(
                                value="Generic",
                                dictionary_value_id="35977846",
                            ),
                        ),
                    }
                )
                if item.id == "BRAND"
                else item
                for item in definition.required
            )
        }
    )

    result = _validate(
        product,
        _ml_ready_config(),
        category_definition=definition,
    )

    assert any(
        item["code"] == "ATTRIBUTE_ENUM_VALUE_INVALID"
        and item["field"] == "attributes.BRAND"
        for item in result["errors"]
    )


def test_mercadolibre_traditional_precheck_requires_global_english_title() -> None:
    result = _validate(
        _ml_cbt_product(),
        _ml_ready_config(listing_model="traditional_global_items"),
    )

    assert any(
        item["code"] == "GLOBAL_TITLE_MISSING"
        for item in result["errors"]
    )


def test_mercadolibre_precheck_uses_same_attribute_contract_as_payload() -> None:
    product = _ml_cbt_product()
    draft = product["drafts"]["mercadolibre"]
    draft["target_sites"][0]["attributes"].update(
        {
            "VOLTAGE": "110/220V",
            "WEIGHT": "182",
            "产地": "广东",
        }
    )

    result = _validate(
        product,
        _ml_ready_config(),
        category_definition=_ml_category_definition(),
    )
    issues = {(item["code"], item["field"]) for item in result["errors"]}

    assert ("ATTRIBUTE_UNIT_REQUIRED", "attributes.WEIGHT") in issues
    assert ("ATTRIBUTE_NOT_IN_CATEGORY", "attributes.产地") in issues


def test_manually_edited_voltage_clears_need_review_during_precheck() -> None:
    product = _ml_cbt_product()
    draft = product["drafts"]["mercadolibre"]
    target = draft["target_sites"][0]
    target["attributes"]["VOLTAGE"] = "110/220V"
    target["validation_errors"] = [
        {
            "code": "NEED_REVIEW_ATTRIBUTES",
            "field": "attributes.VOLTAGE",
            "message": "AI 暂无法从商品信息判断，请人工确认。",
        }
    ]

    result = _validate(
        product,
        _ml_ready_config(),
        category_definition=_ml_category_definition(),
    )

    assert not any(
        item["code"] == "NEED_REVIEW_ATTRIBUTES"
        and item["field"] == "attributes.VOLTAGE"
        for item in result["errors"]
    )


@pytest.mark.parametrize(
    ("language", "site_id"),
    [("es", "MLB"), ("pt-BR", "MLM"), ("zh-CN", "MLM")],
)
def test_mercadolibre_precheck_rejects_market_outside_copy_language(
    language: str,
    site_id: str,
) -> None:
    binding = {
        "seller_id": "991",
        "site_id": site_id,
        "logistic_type": "remote",
        "business_model": "",
        "pricing_model": "price",
        "user_product": True,
    }
    result = _validate(
        _ml_cbt_product(
            [{"site_id": site_id, "logistic_type": "remote"}],
            language=language,
        ),
        _ml_ready_config(bindings=[binding]),
    )

    assert any(
        item["code"] == "MERCADOLIBRE_SALES_TARGET_LANGUAGE_MISMATCH"
        for item in result["errors"]
    )


def test_mercadolibre_precheck_rejects_local_draft_target() -> None:
    with pytest.raises(ValueError, match="只允许 CBT/Siteless 一级草稿"):
        _validate(
            _ml_cbt_product(site="MLM", category_id="MLM1"),
            _ml_ready_config(),
        )


def test_mercadolibre_precheck_rejects_cbt_target_with_local_category() -> None:
    result = _validate(
        _ml_cbt_product(category_id="MLM1"),
        _ml_ready_config(),
    )

    assert any(
        item["code"] == "CATEGORY_SITE_MISMATCH"
        for item in result["errors"]
    )


def test_mercadolibre_precheck_requires_sales_targets() -> None:
    result = _validate(_ml_cbt_product([]), _ml_ready_config())

    assert any(
        item["code"] == "MERCADOLIBRE_SITES_TO_SELL_REQUIRED"
        for item in result["errors"]
    )


def test_mercadolibre_precheck_projects_raw_market_order_and_target_errors() -> None:
    product = _ml_cbt_product(
        [
            {
                "site_id": "MLU",
                "logistic_type": "remote",
                "price": "18",
            },
            {
                "site_id": "MLA",
                "logistic_type": "remote",
                "price": "19",
            },
        ]
    )
    config = _ml_ready_config(
        bindings=[
            {
                "seller_id": "991",
                "site_id": "MLU",
                "logistic_type": "remote",
                "business_model": "",
                "pricing_model": "price",
                "user_product": True,
            }
        ]
    )

    result = _validate(product, config)

    assert [market["site_id"] for market in result["markets"]] == ["MLU", "MLA"]
    assert all(
        set(market)
        == {
            "site_id",
            "logistic_type",
            "ok",
            "status",
            "errors",
            "warnings",
        }
        for market in result["markets"]
    )
    assert result["markets"][0]["ok"] is True
    assert result["markets"][0]["status"] == "passed"
    assert result["markets"][0]["errors"] == []
    assert result["markets"][1]["ok"] is False
    assert result["markets"][1]["status"] == "blocked"
    assert any(
        item["code"] == "MERCADOLIBRE_SALES_TARGET_NOT_AUTHORIZED"
        and item["field"] == "sites_to_sell[1]"
        for item in result["markets"][1]["errors"]
    )
    assert any(
        item["code"] == "MERCADOLIBRE_SALES_TARGET_NOT_AUTHORIZED"
        and item["field"] == "sites_to_sell[1]"
        for item in result["errors"]
    )
    assert not any(
        item["code"] == "MERCADOLIBRE_SALES_TARGET_NOT_AUTHORIZED"
        for item in result["parent"]["errors"]
    )
    assert result["ok"] is False


def test_mercadolibre_precheck_keeps_raw_indexes_when_targets_are_sorted_and_dropped() -> None:
    product = _ml_cbt_product(
        [
            "invalid-target",
            {},
            {
                "site_id": "MLU",
                "logistic_type": "remote",
                "price": "18",
            },
            {
                "site_id": "MLA",
                "logistic_type": "remote",
                "price": "19",
            },
        ]
    )
    config = _ml_ready_config(
        bindings=[
            {
                "seller_id": "991",
                "site_id": "MLU",
                "logistic_type": "remote",
                "business_model": "",
                "pricing_model": "price",
                "user_product": True,
            }
        ]
    )

    result = _validate(product, config)

    assert [market["site_id"] for market in result["markets"]] == [
        "",
        "",
        "MLU",
        "MLA",
    ]
    for index in (0, 1, 3):
        assert result["markets"][index]["ok"] is False
        assert result["markets"][index]["status"] == "blocked"
    assert result["markets"][2]["ok"] is True
    assert result["markets"][2]["status"] == "passed"
    assert result["markets"][2]["errors"] == []
    assert any(
        item["code"] == "MERCADOLIBRE_SALES_TARGET_INVALID"
        and item["field"] == "sites_to_sell[0]"
        for item in result["markets"][0]["errors"]
    )
    assert any(
        item["code"] == "MERCADOLIBRE_SALES_TARGET_INVALID"
        and item["field"] == "sites_to_sell[1]"
        for item in result["markets"][1]["errors"]
    )
    assert any(
        item["code"] == "MERCADOLIBRE_SALES_TARGET_NOT_AUTHORIZED"
        and item["field"] == "sites_to_sell[3]"
        for item in result["markets"][3]["errors"]
    )


def test_mercadolibre_precheck_blocks_partial_market_identity_at_raw_index() -> None:
    product = _ml_cbt_product(
        [
            {"site_id": "MLM", "logistic_type": ""},
            {"site_id": "", "logistic_type": "remote"},
            {
                "site_id": "MLU",
                "logistic_type": "remote",
                "price": "18",
            },
        ]
    )
    config = _ml_ready_config(
        bindings=[
            {
                "seller_id": "991",
                "site_id": "MLU",
                "logistic_type": "remote",
                "business_model": "",
                "pricing_model": "price",
                "user_product": True,
            }
        ]
    )

    result = _validate(product, config)

    assert result["markets"][0]["status"] == "blocked"
    assert result["markets"][1]["status"] == "blocked"
    assert result["markets"][2]["status"] == "passed"
    assert result["markets"][2]["errors"] == []
    assert any(
        item["code"] == "MERCADOLIBRE_LOGISTIC_TYPE_REQUIRED"
        and item["field"] == "sites_to_sell[0].logistic_type"
        for item in result["markets"][0]["errors"]
    )
    assert any(
        item["code"] == "MERCADOLIBRE_SALES_TARGET_INVALID"
        and item["field"] == "sites_to_sell[1].site_id"
        for item in result["markets"][1]["errors"]
    )


def test_definition_unavailable_is_projected_to_mercadolibre_parent() -> None:
    precheck = {
        "platform": "mercadolibre",
        "ok": True,
        "errors": [],
        "warnings": [],
        "parent": {
            "ok": True,
            "status": "passed",
            "errors": [],
            "warnings": [],
        },
        "markets": [],
    }
    context = PreparedPublishContext(
        product={},
        draft={"category_id": "CBT1"},
        target={},
        platform="mercadolibre",
        definition_error="平台类目接口暂时不可用",
    )

    result = _flag_definition_unavailable(context, precheck)

    assert result["ok"] is False
    assert result["parent"]["ok"] is False
    assert result["parent"]["status"] == "blocked"
    assert result["errors"][-1]["code"] == "CATEGORY_ATTRIBUTES_UNAVAILABLE"
    assert (
        result["parent"]["errors"][-1]["code"]
        == "CATEGORY_ATTRIBUTES_UNAVAILABLE"
    )
    assert precheck["errors"] == []
    assert precheck["parent"]["errors"] == []


def test_mercadolibre_precheck_projects_parent_contract() -> None:
    config = _ml_ready_config()
    config["mercadolibre"]["account_site_id"] = "MLM"

    result = _validate(_ml_cbt_product(), config)

    assert set(result["parent"]) == {
        "ok",
        "status",
        "errors",
        "warnings",
    }
    assert result["parent"]["ok"] is False
    assert result["parent"]["status"] == "blocked"
    assert any(
        item["code"] == "MERCADOLIBRE_CBT_ACCOUNT_REQUIRED"
        for item in result["parent"]["errors"]
    )
    assert result["parent"]["warnings"] == []


def test_mercadolibre_precheck_groups_official_package_minimums_under_parent() -> None:
    product = _ml_cbt_product()
    product["sku_items"][0]["package_dimensions"] = {
        "length_cm": "2.9",
        "width_cm": "4",
        "height_cm": "5",
        "weight_kg": "0.04",
    }

    result = _validate(product, _ml_ready_config())

    package_codes = {
        MERCADOLIBRE_PACKAGE_DIMENSION_BELOW_MINIMUM,
        MERCADOLIBRE_PACKAGE_WEIGHT_BELOW_MINIMUM,
        MERCADOLIBRE_PACKAGE_VOLUME_BELOW_MINIMUM,
    }
    assert package_codes <= {item["code"] for item in result["errors"]}
    assert package_codes <= {
        item["code"] for item in result["parent"]["errors"]
    }
    assert not any(
        item["code"] in package_codes
        for market in result["markets"]
        for item in market["errors"]
    )


def test_mercadolibre_package_precheck_does_not_duplicate_invalid_values() -> None:
    issues = mercadolibre_parent_package_errors(
        {
            "length_cm": "",
            "width_cm": "invalid",
            "height_cm": "0",
            "weight_kg": "NaN",
        }
    )

    assert [item["field"] for item in issues] == [
        "package_dimensions.length_cm",
        "package_dimensions.width_cm",
        "package_dimensions.height_cm",
        "package_dimensions.weight_kg",
    ]
    assert [item["message"] for item in issues] == [
        "物流包装长度缺失或无效",
        "物流包装宽度缺失或无效",
        "物流包装高度缺失或无效",
        "物流包装重量缺失或无效",
    ]
    assert not {
        MERCADOLIBRE_PACKAGE_DIMENSION_BELOW_MINIMUM,
        MERCADOLIBRE_PACKAGE_WEIGHT_BELOW_MINIMUM,
        MERCADOLIBRE_PACKAGE_VOLUME_BELOW_MINIMUM,
    } & {item["code"] for item in issues}


def test_mercadolibre_package_precheck_uses_only_official_minimums() -> None:
    assert mercadolibre_parent_package_errors(
        {
            "length_cm": "3",
            "width_cm": "3",
            "height_cm": "12",
            "weight_kg": "0.05",
        }
    ) == []
    assert mercadolibre_parent_package_errors(
        {
            "length_cm": "999",
            "width_cm": "999",
            "height_cm": "999",
            "weight_kg": "999",
        }
    ) == []
    assert {
        item["code"]
        for item in mercadolibre_parent_package_errors(
            {
                "length_cm": "4",
                "width_cm": "5",
                "height_cm": "5",
                "weight_kg": "0.05",
            }
        )
    } == {MERCADOLIBRE_PACKAGE_VOLUME_BELOW_MINIMUM}


def test_mercadolibre_market_precheck_applies_current_cainiao_limits() -> None:
    markets = [
        {"site_id": site_id, "logistic_type": "remote"}
        for site_id in ("MLM", "MLC", "MCO", "MLB", "MLA", "MLU")
    ]
    bindings = _cn_remote_bindings("MLM", "MLC", "MCO", "MLB", "MLA", "MLU")

    assert mercadolibre_market_rule_errors(
        markets,
        {
            "length_cm": "60",
            "width_cm": "40",
            "height_cm": "35",
            "weight_kg": "15",
        },
        marketplace_bindings=bindings,
    ) == []

    oversized = mercadolibre_market_rule_errors(
        markets,
        {
            "length_cm": "46",
            "width_cm": "44",
            "height_cm": "100",
            "weight_kg": "4.5",
        },
        marketplace_bindings=bindings,
    )
    assert len(oversized) == 6
    assert {
        item["code"] for item in oversized
    } == {MERCADOLIBRE_PACKAGE_CARRIER_LIMIT_EXCEEDED}
    assert all("Cainiao" in item["message"] for item in oversized)
    assert all("宽 44cm（上限 40cm）" in item["message"] for item in oversized)
    assert all("高 100cm（上限 35cm）" in item["message"] for item in oversized)
    assert all(
        "三边合计 190cm（上限 135cm）" in item["message"]
        for item in oversized
    )
    assert all(item["field"] == "package_dimensions" for item in oversized)
    assert [item["_precheck_scope"]["index"] for item in oversized] == list(
        range(6)
    )


@pytest.mark.parametrize(
    ("package", "expected_violation"),
    [
        (
            {
                "length_cm": "61",
                "width_cm": "20",
                "height_cm": "20",
                "weight_kg": "1",
            },
            "长 61cm（上限 60cm）",
        ),
        (
            {
                "length_cm": "20",
                "width_cm": "41",
                "height_cm": "20",
                "weight_kg": "1",
            },
            "宽 41cm（上限 40cm）",
        ),
        (
            {
                "length_cm": "20",
                "width_cm": "20",
                "height_cm": "36",
                "weight_kg": "1",
            },
            "高 36cm（上限 35cm）",
        ),
        (
            {
                "length_cm": "20",
                "width_cm": "20",
                "height_cm": "20",
                "weight_kg": "15.1",
            },
            "包装重量 15.1kg（上限 15kg）",
        ),
    ],
)
def test_mercadolibre_market_precheck_checks_each_cainiao_limit(
    package: dict[str, str],
    expected_violation: str,
) -> None:
    issues = mercadolibre_market_rule_errors(
        [{"site_id": "MLM", "logistic_type": "remote"}],
        package,
        marketplace_bindings=_cn_remote_bindings("MLM"),
    )

    assert [item["code"] for item in issues] == [
        MERCADOLIBRE_PACKAGE_CARRIER_LIMIT_EXCEEDED
    ]
    assert expected_violation in issues[0]["message"]


def test_mercadolibre_market_precheck_scopes_cainiao_rule_to_cn_route() -> None:
    issues = mercadolibre_market_rule_errors(
        [{"site_id": "MLC", "logistic_type": "remote"}],
        {
            "length_cm": "100",
            "width_cm": "100",
            "height_cm": "100",
            "weight_kg": "25",
        },
        marketplace_bindings=[
            {
                "site_id": "MLC",
                "logistic_type": "remote",
                "business_model": "another route",
            }
        ],
    )

    assert issues == []


def test_mercadolibre_precheck_projects_package_rule_to_market_scope() -> None:
    product = _ml_cbt_product(
        [{"site_id": "MCO", "logistic_type": "remote", "price": "18"}],
        category_id="CBT100001",
    )
    draft = product["drafts"]["mercadolibre"]
    draft["global_title"] = "Dog house"
    product["sku_items"][0]["package_dimensions"] = {
        "length_cm": "46",
        "width_cm": "44",
        "height_cm": "100",
        "weight_kg": "4.5",
    }
    config = _ml_ready_config(
        listing_model="traditional_global_items",
        user_product_seller=False,
        bindings=[
            {
                "seller_id": "991",
                "site_id": "MCO",
                "logistic_type": "remote",
                "business_model": "CBT CN International Drop Shipping",
                "pricing_model": "price",
                "user_product": False,
            }
        ],
    )

    result = _validate(product, config)

    market_codes = {item["code"] for item in result["markets"][0]["errors"]}
    assert result["markets"][0]["status"] == "blocked"
    assert market_codes == {MERCADOLIBRE_PACKAGE_CARRIER_LIMIT_EXCEEDED}
    assert result["markets"][0]["errors"][0]["field"] == "package_dimensions"
    assert "_precheck_scope" not in result["markets"][0]["errors"][0]
    flat_issue = next(
        item
        for item in result["errors"]
        if item["code"] == MERCADOLIBRE_PACKAGE_CARRIER_LIMIT_EXCEEDED
    )
    assert flat_issue["field"] == "package_dimensions"
    assert "_precheck_scope" not in flat_issue
    assert not market_codes & {
        item["code"] for item in result["parent"]["errors"]
    }


def test_mercadolibre_market_precheck_uses_uruguay_20kg_limit() -> None:
    package = {
        "length_cm": "60",
        "width_cm": "40",
        "height_cm": "35",
        "weight_kg": "20",
    }
    binding = _cn_remote_bindings("MLU")

    assert mercadolibre_market_rule_errors(
        [{"site_id": "MLU", "logistic_type": "remote"}],
        package,
        marketplace_bindings=binding,
    ) == []

    package["weight_kg"] = "20.1"
    issues = mercadolibre_market_rule_errors(
        [{"site_id": "MLU", "logistic_type": "remote"}],
        package,
        marketplace_bindings=binding,
    )
    assert [item["code"] for item in issues] == [
        MERCADOLIBRE_PACKAGE_CARRIER_LIMIT_EXCEEDED
    ]
    assert "包装重量 20.1kg（上限 20kg）" in issues[0]["message"]


def test_mercadolibre_market_precheck_requires_exact_cn_route_binding() -> None:
    assert mercadolibre_market_rule_errors(
        [{"site_id": "MLU", "logistic_type": "remote"}],
        {
            "length_cm": "100",
            "width_cm": "100",
            "height_cm": "100",
            "weight_kg": "100",
        },
        marketplace_bindings=[],
    ) == []


def test_mercadolibre_precheck_rejects_binding_without_user_products() -> None:
    config = _ml_ready_config(
        bindings=[
            {
                "seller_id": "991",
                "site_id": "MLM",
                "logistic_type": "remote",
                "user_product": False,
            }
        ]
    )
    result = _validate(_ml_cbt_product(), config)

    assert any(
        item["code"] == "MERCADOLIBRE_USER_PRODUCTS_REQUIRED"
        and item["field"] == "sites_to_sell[0]"
        for item in result["errors"]
    )


def test_mercadolibre_precheck_rejects_unbound_sales_operation() -> None:
    result = _validate(
        _ml_cbt_product(
            [{"site_id": "MLM", "logistic_type": "drop_off"}]
        ),
        _ml_ready_config(),
    )

    assert any(
        item["code"] == "MERCADOLIBRE_SALES_TARGET_NOT_AUTHORIZED"
        for item in result["errors"]
    )


def test_mercadolibre_precheck_blocks_fully_managed_standard_price_flow() -> None:
    config = _ml_ready_config(
        bindings=[
            {
                "seller_id": "991",
                "site_id": "MLM",
                "logistic_type": "remote",
                "business_model": "standard",
                "pricing_model": "price",
                "user_product": True,
            },
            {
                "seller_id": "992",
                "site_id": "MCO",
                "logistic_type": "fulfillment",
                "business_model": "CBT CN Fulfillment Managed",
                "pricing_model": "net_proceeds",
                "user_product": True,
            }
        ]
    )
    result = _validate(
        _ml_cbt_product(
            [{"site_id": "MLM", "logistic_type": "remote"}]
        ),
        config,
    )

    assert any(
        item["code"] == "MERCADOLIBRE_FULLY_MANAGED_UNSUPPORTED"
        for item in result["errors"]
    )


def test_mercadolibre_precheck_requires_usd_for_standard_cbt() -> None:
    result = _validate(_ml_cbt_product(), _ml_ready_config("MXN"))

    assert any(
        item["code"] == "MERCADOLIBRE_CBT_CURRENCY_INVALID"
        for item in result["errors"]
    )


def test_mercadolibre_precheck_does_not_restore_cleared_sale_terms_from_config() -> None:
    product = _ml_cbt_product()
    product["drafts"]["mercadolibre"]["sale_terms"] = []
    config = _ml_ready_config()
    config["listing"]["mercadolibre_sale_terms"] = [
        {"id": "WARRANTY_TYPE", "value_name": "Seller warranty"}
    ]

    result = _validate(product, config)

    assert any(
        item["code"] == "SALE_TERMS_MISSING"
        and item["field"] == "sale_terms"
        for item in result["errors"]
    )


def test_mercadolibre_precheck_requires_an_explicit_warranty_type() -> None:
    product = _ml_cbt_product()
    product["drafts"]["mercadolibre"]["sale_terms"] = [
        {
            "id": "WARRANTY_TIME",
            "value_name": "3 months",
            "value_struct": {"number": 3, "unit": "months"},
        }
    ]

    result = _validate(product, _ml_ready_config())

    assert any(
        item["code"] == "SALE_TERMS_MISSING"
        and item["field"] == "sale_terms"
        for item in result["errors"]
    )


def test_mercadolibre_precheck_invalidates_pricing_when_sales_targets_change() -> None:
    config = _ml_ready_config(
        bindings=[
            {
                "seller_id": "991",
                "site_id": "MLM",
                "logistic_type": "remote",
                "user_product": True,
            },
            {
                "seller_id": "992",
                "site_id": "MLB",
                "logistic_type": "remote",
                "user_product": True,
            },
        ]
    )
    product = _ml_cbt_product(
        [{"site_id": "MLM", "logistic_type": "remote"}]
    )
    basis = {
        "listing_currency": "USD",
        "currency_fingerprint": config["mercadolibre"]["currency_fingerprint"],
        "length_cm": "1",
        "width_cm": "1",
        "height_cm": "1",
        "weight_kg": "0.1",
        "sites_to_sell": [
            {"site_id": "MLB", "logistic_type": "remote"}
        ],
    }
    product["drafts"]["mercadolibre"]["sku_items"][0]["pricing"] = {
        "targets": {
            "mercadolibre:cbt": {
                "listing_currency": "USD",
                "applied_price": {"amount": "18.00", "currency": "USD"},
                "calculation_basis": basis,
                "calculation_fingerprint": pricing_calculation_fingerprint(basis),
            }
        }
    }

    context = get_context()
    with (
        patch.object(context.config, "load_store_config", return_value=config),
        patch.object(context.config, "load_app_config", return_value={}),
        patch.object(
            publish_validation,
            "mercadolibre_category_allowed_currencies",
            return_value=[],
        ),
    ):
        result = validate_mercadolibre_draft(product, config)

    assert any(
        item["code"] == "PRICING_STALE"
        and "销售国家或物流方式已变化" in item["message"]
        for item in result["errors"]
    )


def test_mercadolibre_review_summary_uses_current_cbt_attribute_ids() -> None:
    category_record = {
        "category_id": "CBT1",
        "category_path": "Protectors",
        "attributes": {
            "required": [
                {"id": "GTIN", "name": "GTIN", "required": True},
                {
                    "id": "RECOMMENDED_AGE_GROUP",
                    "name": "Recommended age",
                    "required": True,
                },
                {
                    "id": "ACCESSORY_TYPE",
                    "name": "Accessory type",
                    "required": True,
                },
            ],
            "optional": [],
        },
    }
    product = _ml_cbt_product()
    product["drafts"]["mercadolibre"]["target_sites"][0][
        "validation_errors"
    ] = [
        {
            "code": "NEED_REVIEW_ATTRIBUTES",
            "field": "attributes",
            "message": "仍有属性待复核",
            "severity": "error",
        }
    ]

    with patch.object(
        publish_validation,
        "mercadolibre_category_allowed_currencies",
        return_value=[],
    ):
        result = validate_mercadolibre_draft(
            product,
            _ml_ready_config(),
            category_record,
        )

    fields = [
        item["field"]
        for item in result["errors"]
        if item["code"] == "NEED_REVIEW_ATTRIBUTES"
    ]
    assert fields == [
        "attributes.ACCESSORY_TYPE",
        "attributes.RECOMMENDED_AGE_GROUP",
    ]


def _measurement_sku_product_with_basis(basis: dict[str, Any]) -> tuple[dict, dict]:
    from erp_web.services.pricing_service import pricing_calculation_fingerprint

    operations = [
        {
            "site_id": "MLM",
            "logistic_type": "remote",
            "price": "18.00",
        }
    ]
    modes = [
        {
            "site_id": "MLM",
            "logistic_type": "remote",
            "pricing_model": "price",
        }
    ]
    normalized_basis = {
        **basis,
        "commission_percent": "20",
        "commission_evidence": {
            "source": "platform_api", "purpose": "prelisting", "endpoint": "/sites/MLM/listing_prices",
            "price": {"amount": "18.00", "currency": "USD"}, "amount": "3.60", "currency": "USD",
            "quoted_at": "2026-10-18T00:00:00Z",
        },
        "sites_to_sell": [
            {"site_id": "MLM", "logistic_type": "remote"}
        ],
        "destination_pricing_modes": modes,
    }
    fingerprint = pricing_calculation_fingerprint(normalized_basis)
    draft = {
        "platform": "mercadolibre",
        "site": "CBT",
        "listing_currency": "USD",
        "sites_to_sell": operations,
        "package_dimensions": {
            "length_cm": "5.5",
            "width_cm": "6",
            "height_cm": "16",
            "weight_kg": "0.182",
        },
        "selected_pricing": {
            "listing_currency": "USD",
            "applied_price": {"amount": "18.00", "currency": "USD"},
            "calculation_basis": normalized_basis,
            "calculation_fingerprint": fingerprint,
            "destination_results": [
                {
                    **modes[0],
                    "price": {"amount": "18.00", "currency": "USD"},
                    "net_proceeds": None,
                    "calculation_fingerprint": fingerprint,
                }
            ],
        },
    }

    quote = draft.pop("selected_pricing")
    package = draft.pop("package_dimensions")
    draft["sku_items"] = [{"sku_id": "single", "sku": "SELL-FIRST", "selected": True,
                           "pricing": {"applied": True, "targets": {"mercadolibre:cbt": quote}}}]
    product = {"sku_items": [{"id": "single", "active": True, "package_dimensions": package}]}
    return product, draft


def test_same_precise_package_measurements_do_not_invalidate_pricing(monkeypatch) -> None:
    from types import SimpleNamespace
    from erp_web.runtime_units import publish_validation

    store_state = {
        "listing_currency": "USD",
        "currency_status": "ready",
        "currency_fingerprint": "store-fingerprint",
    }
    context = SimpleNamespace(
        config=SimpleNamespace(
            load_store_config=lambda: {"mercadolibre": {}},
        )
    )
    monkeypatch.setattr(publish_validation, "get_context", lambda: context)
    monkeypatch.setattr(
        publish_validation,
        "store_listing_currency_from_auth",
        lambda *_args, **_kwargs: store_state,
    )
    monkeypatch.setattr(
        publish_validation,
        "store_listing_currency_ready",
        lambda _state: True,
    )
    basis = {
        "listing_currency": "USD",
        "currency_fingerprint": "store-fingerprint",
        "length_cm": "5.5",
        "width_cm": "6",
        "height_cm": "16",
        "weight_kg": "0.182",
        "sites_to_sell": [],
    }

    product, draft = _measurement_sku_product_with_basis(basis)
    errors = publish_validation._selected_price_errors(product, draft)

    assert errors == []


def test_old_rounded_weight_basis_remains_stale(monkeypatch) -> None:
    from types import SimpleNamespace
    from erp_web.runtime_units import publish_validation

    store_state = {
        "listing_currency": "USD",
        "currency_status": "ready",
        "currency_fingerprint": "store-fingerprint",
    }
    context = SimpleNamespace(
        config=SimpleNamespace(
            load_store_config=lambda: {"mercadolibre": {}},
        )
    )
    monkeypatch.setattr(publish_validation, "get_context", lambda: context)
    monkeypatch.setattr(
        publish_validation,
        "store_listing_currency_from_auth",
        lambda *_args, **_kwargs: store_state,
    )
    monkeypatch.setattr(
        publish_validation,
        "store_listing_currency_ready",
        lambda _state: True,
    )
    basis = {
        "listing_currency": "USD",
        "currency_fingerprint": "store-fingerprint",
        "length_cm": "5.5",
        "width_cm": "6",
        "height_cm": "16",
        "weight_kg": "0.18",
        "sites_to_sell": [],
    }

    product, draft = _measurement_sku_product_with_basis(basis)
    errors = publish_validation._selected_price_errors(product, draft)

    assert errors[0]["code"] == "PRICING_STALE"
    assert "重量或包装尺寸已变化" in errors[0]["message"]


def test_sku_group_precheck_blocks_partial_sku_titles_stale_copy_scope_and_untitled_legacy_bundle() -> None:
    from copy import deepcopy
    from erp_web.product_model.merge_model import apply_copy_payload_to_draft
    from erp_web.runtime_units.publish_context import PreparedPublishContext
    from erp_web.runtime_units.sku_publish_adapter import SkuGroupPublishingAdapter

    class _LeafAdapter:
        platform = "yandex"

        def validate_draft(self, _ctx, _cfg):
            return {"ok": True, "errors": [], "warnings": []}

    adapter = SkuGroupPublishingAdapter(_LeafAdapter())  # type: ignore[arg-type]

    def _run_validate(product: dict, draft: dict) -> dict:
        full_product = {**product, "drafts": {"yandex": draft}}
        ctx = PreparedPublishContext(
            product=full_product,
            draft=draft,
            target={"platform": "yandex", "site": "global"},
            platform="yandex",
            product_normalized=True,
        )
        return adapter.validate_draft(ctx, {})

    product = {
        "product_id": "prod-1",
        "name": "测试碗盘",
        "source": {"image_pool": [{"id": "img-1", "url": "https://cdn.example/1.jpg"}]},
        "sku_items": [
            {"id": "s1", "name": "4件套", "active": True, "cost_cny": "20", "package_dimensions": {"length_cm": "20", "width_cm": "20", "height_cm": "10", "weight_kg": "1.2"}},
            {"id": "s2", "name": "2件套", "active": True, "cost_cny": "10", "bundle_components": [{"sku_id": "s1", "quantity": 1}, {"sku_id": "s1", "quantity": 1}], "package_dimensions": {"length_cm": "20", "width_cm": "15", "height_cm": "10", "weight_kg": "0.6"}},
        ],
    }

    # 场景 1：仅给部分 SKU 填了独立标题，新增 SKU 标题为空 -> 阻断 SKU_TITLE_INCOMPLETE
    draft_partial = {
        "draft_id": "d-1",
        "platform": "yandex",
        "site": "global",
        "title": "Набор посуды",
        "description": "Описание",
        "images": [{"asset_id": "img-1", "role": "main", "order": 0}],
        "sku_items": [
            {"sku_id": "s1", "sku": "SKU-1", "selected": True, "stock": "10", "title": "Набор посуды, 4 шт."},
            {"sku_id": "s2", "sku": "SKU-2", "selected": True, "stock": "10", "title": ""},
        ],
    }
    res_partial = _run_validate(product, draft_partial)
    assert res_partial["ok"] is False
    partial_err = next(e for e in res_partial["errors"] if e["code"] == "SKU_TITLE_INCOMPLETE")
    assert partial_err["affected_sku_ids"] == ["s2"]

    # 场景 2：原有 1 个 SKU 生成文案后（记录 copy_sku_ids=["s1"]），又新增/扩选 s2 -> 阻断 COPY_SKU_SCOPE_STALE
    draft_stale = {
        "draft_id": "d-2",
        "platform": "yandex",
        "site": "global",
        "images": [{"asset_id": "img-1", "role": "main", "order": 0}],
        "sku_items": [
            {"sku_id": "s1", "sku": "SKU-1", "selected": True, "stock": "10", "title": ""},
            {"sku_id": "s2", "sku": "SKU-2", "selected": False, "stock": "10", "title": ""},
        ],
    }
    apply_copy_payload_to_draft(
        draft_stale,
        "yandex",
        {"title": "Набор посуды 4 шт.", "description": "На двоих"},
        product=product,
    )
    assert draft_stale["copy_sku_ids"] == ["s1"]
    assert list(draft_stale["copy_basis"]["sku_facts"].keys()) == ["s1"]
    draft_stale["sku_items"][1]["selected"] = True
    res_stale = _run_validate(product, draft_stale)
    assert res_stale["ok"] is False
    stale_err = next(e for e in res_stale["errors"] if e["code"] == "COPY_SKU_SCOPE_STALE")
    assert stale_err["affected_sku_ids"] == ["s2"]

    # 重新为全部已选 SKU 生成文案后，copy_basis 与 copy_sku_ids 覆盖 s1/s2 且独立标题补齐 -> 不再报错
    apply_copy_payload_to_draft(
        draft_stale,
        "yandex",
        {
            "title": "Набор фарфоровой посуды",
            "description": "Описание вариантов",
            "sku_titles": {"s1": "Набор посуды, 4 шт.", "s2": "Набор посуды, 2 шт."},
        },
        product=product,
    )
    assert draft_stale["copy_sku_ids"] == ["s1", "s2"]
    assert set(draft_stale["copy_basis"]["sku_facts"].keys()) == {"s1", "s2"}
    res_fixed = _run_validate(product, draft_stale)
    assert not any(
        e["code"] in {"SKU_TITLE_INCOMPLETE", "COPY_SKU_SCOPE_STALE", "COPY_SKU_FACTS_CHANGED", "BUNDLE_SKU_TITLE_MISSING"}
        for e in res_fixed["errors"]
    )

    # 场景 2b：同一组合 SKU ID s2 组件从 2 件改成 8 件 -> copy_basis 识别事实漂移，阻断 COPY_SKU_FACTS_CHANGED
    product_changed = deepcopy(product)
    product_changed["sku_items"][1]["bundle_components"] = [{"sku_id": "s1", "quantity": 8}]
    res_changed = _run_validate(product_changed, draft_stale)
    assert res_changed["ok"] is False
    changed_err = next(e for e in res_changed["errors"] if e["code"] == "COPY_SKU_FACTS_CHANGED")
    assert changed_err["affected_sku_ids"] == ["s2"]

    # 场景 2c：仅改库存/售价不使 copy_basis 失效
    draft_stock_only = deepcopy(draft_stale)
    draft_stock_only["sku_items"][0]["stock"] = "999"
    res_stock = _run_validate(product, draft_stock_only)
    assert not any(
        e["code"] in {"SKU_TITLE_INCOMPLETE", "COPY_SKU_SCOPE_STALE", "COPY_SKU_FACTS_CHANGED", "BUNDLE_SKU_TITLE_MISSING"}
        for e in res_stock["errors"]
    )

    # 场景 2d：仅取消勾选部分 SKU 且剩余事实未变 -> 仅 warning（COPY_SKU_SCOPE_REDUCED），不阻断
    draft_reduced = deepcopy(draft_stale)
    draft_reduced["sku_items"][1]["selected"] = False
    res_reduced = _run_validate(product, draft_reduced)
    assert not any(
        e["code"] in {"SKU_TITLE_INCOMPLETE", "COPY_SKU_SCOPE_STALE", "COPY_SKU_FACTS_CHANGED", "BUNDLE_SKU_TITLE_MISSING"}
        for e in res_reduced["errors"]
    )
    assert any(w["code"] == "COPY_SKU_SCOPE_REDUCED" for w in res_reduced["warnings"])

    # 场景 3：历史旧草稿没有 copy_basis/copy_sku_ids，但已有 copy_generated_at 且包含无独立标题的组合 SKU -> 阻断 BUNDLE_SKU_TITLE_MISSING
    draft_legacy = {
        "draft_id": "d-3",
        "platform": "yandex",
        "site": "global",
        "title": "Набор посуды 4 шт.",
        "description": "На двоих",
        "copy_generated_at": "2026-12-20T16:10:25Z",
        "images": [{"asset_id": "img-1", "role": "main", "order": 0}],
        "sku_items": [
            {"sku_id": "s1", "sku": "SKU-1", "selected": True, "stock": "10", "title": ""},
            {"sku_id": "s2", "sku": "SKU-2", "selected": True, "stock": "10", "title": ""},
        ],
    }
    res_legacy = _run_validate(product, draft_legacy)
    assert res_legacy["ok"] is False
    legacy_err = next(e for e in res_legacy["errors"] if e["code"] == "BUNDLE_SKU_TITLE_MISSING")
    assert legacy_err["affected_sku_ids"] == ["s2"]

    # 场景 4：2/4/8 件套组合共用未经核对主标题 -> 阻断 BUNDLE_SKU_TITLE_MISSING；手工明确核对完整 copy_basis -> 放行
    from erp_web.product_model.copy_coverage import build_copy_basis

    bundle_product = {
        **product,
        "sku_items": [
            {"id": "s1", "name": "单支", "active": True, "cost_cny": "10", "package_dimensions": {"length_cm": "10", "width_cm": "10", "height_cm": "5", "weight_kg": "0.2"}},
            {"id": "b2", "name": "2件套", "active": True, "bundle_components": [{"sku_id": "s1", "quantity": 2}], "package_dimensions": {"length_cm": "15", "width_cm": "10", "height_cm": "5", "weight_kg": "0.4"}},
            {"id": "b4", "name": "4件套", "active": True, "bundle_components": [{"sku_id": "s1", "quantity": 4}], "package_dimensions": {"length_cm": "20", "width_cm": "15", "height_cm": "5", "weight_kg": "0.8"}},
            {"id": "b8", "name": "8件套", "active": True, "bundle_components": [{"sku_id": "s1", "quantity": 8}], "package_dimensions": {"length_cm": "25", "width_cm": "20", "height_cm": "10", "weight_kg": "1.6"}},
        ],
    }
    draft_bundles = {
        "draft_id": "d-bundles",
        "platform": "yandex",
        "site": "global",
        "language": "ru-RU",
        "title": "Набор посуды",
        "description": "Комплекты 2/4/8 шт.",
        "images": [{"asset_id": "img-1", "role": "main", "order": 0}],
        "sku_items": [
            {"sku_id": "b2", "sku": "B2", "selected": True, "stock": "10", "title": ""},
            {"sku_id": "b4", "sku": "B4", "selected": True, "stock": "10", "title": ""},
            {"sku_id": "b8", "sku": "B8", "selected": True, "stock": "10", "title": ""},
        ],
    }
    res_bundles = _run_validate(bundle_product, draft_bundles)
    assert res_bundles["ok"] is False
    b_err = next(e for e in res_bundles["errors"] if e["code"] == "BUNDLE_SKU_TITLE_MISSING")
    assert b_err["affected_sku_ids"] == ["b2", "b4", "b8"]

    draft_manual_ok = deepcopy(draft_bundles)
    draft_manual_ok["copy_basis"] = build_copy_basis(
        bundle_product,
        draft_manual_ok,
        platform="yandex",
        language="ru-RU",
        review_mode="manual_confirmed",
    )
    res_manual_ok = _run_validate(bundle_product, draft_manual_ok)
    assert not any(
        e["code"] in {"SKU_TITLE_INCOMPLETE", "COPY_SKU_SCOPE_STALE", "COPY_SKU_FACTS_CHANGED", "BUNDLE_SKU_TITLE_MISSING"}
        for e in res_manual_ok["errors"]
    )

    # 场景 5：历史普通多 SKU（无组合）无 copy_basis 共用主标题 -> 仅 warning，不阻断
    plain_product = {
        **product,
        "sku_items": [
            {"id": "c1", "name": "红", "options": {"颜色": "红"}, "active": True, "cost_cny": "10", "package_dimensions": {"length_cm": "10", "width_cm": "10", "height_cm": "5", "weight_kg": "0.2"}},
            {"id": "c2", "name": "蓝", "options": {"颜色": "蓝"}, "active": True, "cost_cny": "10", "package_dimensions": {"length_cm": "10", "width_cm": "10", "height_cm": "5", "weight_kg": "0.2"}},
        ],
    }
    draft_plain = {
        "draft_id": "d-plain",
        "platform": "yandex",
        "site": "global",
        "title": "Кружка керамическая",
        "description": "Описание кружки",
        "images": [{"asset_id": "img-1", "role": "main", "order": 0}],
        "sku_items": [
            {"sku_id": "c1", "sku": "C1", "selected": True, "stock": "10", "title": ""},
            {"sku_id": "c2", "sku": "C2", "selected": True, "stock": "10", "title": ""},
        ],
    }
    res_plain = _run_validate(plain_product, draft_plain)
    assert not any(
        e["code"] in {"SKU_TITLE_INCOMPLETE", "COPY_SKU_SCOPE_STALE", "COPY_SKU_FACTS_CHANGED", "BUNDLE_SKU_TITLE_MISSING"}
        for e in res_plain["errors"]
    )
    assert any(w["code"] == "COPY_MULTI_SKU_SHARED_TITLE" for w in res_plain["warnings"])


def test_yandex_adapter_uses_explicit_product_normalized_flag_instead_of_session_presence(
    monkeypatch,
) -> None:
    from erp_web.runtime_units import publish_adapter
    from erp_web.runtime_units.publish_context import PreparedPublishContext
    from erp_web.runtime_units.publish_validation_session import PublishValidationSession

    calls: list[tuple[str, bool]] = []
    monkeypatch.setattr(
        publish_adapter,
        "validate_yandex_draft",
        lambda *_a, **_k: calls.append(("validate_yandex_draft", False)) or {"ok": True, "errors": [], "warnings": []},
    )
    monkeypatch.setattr(
        publish_adapter,
        "validate_prepared_yandex_draft",
        lambda *_a, **_k: calls.append(("validate_prepared_yandex_draft", True)) or {"ok": True, "errors": [], "warnings": []},
    )
    monkeypatch.setattr(
        publish_adapter,
        "build_yandex_publish_payload",
        lambda *_a, **kw: calls.append(("build_yandex_publish_payload", bool(kw.get("product_normalized")))) or {},
    )

    adapter = publish_adapter.YandexPublishingAdapter()
    session = PublishValidationSession()
    # 即使传入了 validation_session，只要 product_normalized=False 也不得隐式跳过规范化。
    ctx_unnormalized = PreparedPublishContext(
        product={"product_id": "p1", "drafts": {"yandex": {}}},
        draft={},
        target={"platform": "yandex", "site": "global"},
        platform="yandex",
        validation_session=session,
        product_normalized=False,
    )
    adapter.validate_draft(ctx_unnormalized, {})
    adapter.build_payload(ctx_unnormalized, {})

    ctx_normalized = PreparedPublishContext(
        product={"product_id": "p1", "drafts": {"yandex": {}}},
        draft={},
        target={"platform": "yandex", "site": "global"},
        platform="yandex",
        validation_session=None,
        product_normalized=True,
    )
    adapter.validate_draft(ctx_normalized, {})
    adapter.build_payload(ctx_normalized, {})

    assert calls == [
        ("validate_yandex_draft", False),
        ("build_yandex_publish_payload", False),
        ("validate_prepared_yandex_draft", True),
        ("build_yandex_publish_payload", True),
    ]
