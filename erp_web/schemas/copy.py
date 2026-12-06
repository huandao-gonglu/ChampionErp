"""商品本地化文案的模型输出 Schema。"""

from __future__ import annotations

from functools import lru_cache
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, create_model


CopyText = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1),
]


class SkuLocalizedTitle(BaseModel):
    """单个 SKU 在目标平台的独立完整标题。"""

    model_config = ConfigDict(extra="forbid")

    sku_id: CopyText = Field(
        description="与输入 SKU options 中完全一致的 sku_id"
    )
    title: CopyText = Field(
        description="该 SKU 在目标平台的独立完整标题，包含与公共标题一致的核心主干及该 SKU 自身准确规格/件数"
    )


class LocalizedCopyOutput(BaseModel):
    """通用目标市场文案。"""

    model_config = ConfigDict(extra="forbid")

    title: CopyText = Field(description="目标市场语言的商品公共主干标题")
    description: CopyText = Field(
        description="目标市场语言的完整商品描述；将有事实依据的优势、用途、规格与包装清单组织成自然段或要点，自然覆盖相关搜索词，禁止堆砌关键词、照抄内部编号或写入后台纠错话术"
    )
    alt_titles: list[CopyText] = Field(
        default_factory=list,
        max_length=3,
        description="目标市场语言的备选标题",
    )
    search_keywords: list[CopyText] = Field(
        default_factory=list,
        max_length=20,
        description="目标市场语言的搜索关键词",
    )
    warnings: list[CopyText] = Field(
        default_factory=list,
        max_length=10,
        description=(
            "仅展示给 ERP 运营人员的数据核对提醒（使用简洁中文，绝不发送给平台或买家）；"
            "仅当商品主档、来源属性、平台属性或规格事实之间存在明显矛盾、缺漏或疑点时填写，"
            "无异常则留空列表；严禁把此类提示写入 title、sku_titles 或 description"
        ),
    )


class MercadoLibreCbtLocalizedCopyOutput(LocalizedCopyOutput):
    """包含传统 CBT 根刊登英文标题的 Mercado Libre 文案。"""

    global_title: Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=1, max_length=60),
    ] = Field(
        description=(
            "Mercado Libre CBT 根 global item 使用的简洁英文标题；"
            "即使其他字段使用目标市场语言，本字段也必须使用英文"
        )
    )


@lru_cache(maxsize=32)
def localized_copy_output_type(
    title_limit: int,
    require_global_title: bool = False,
    include_sku_titles: bool = False,
) -> type[LocalizedCopyOutput]:
    """将平台标题上限写入原生输出校验，供模型按错误反馈改写。"""
    base = MercadoLibreCbtLocalizedCopyOutput if require_global_title else LocalizedCopyOutput
    title_type = Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=1, max_length=title_limit),
    ]
    fields: dict[str, object] = {
        "title": (title_type, Field(description="目标市场语言的商品公共主干标题")),
        "alt_titles": (
            list[title_type],
            Field(
                default_factory=list,
                max_length=3,
                description="目标市场语言的备选标题，每个标题均须遵守平台字符上限",
            ),
        ),
    }
    suffix = f"{title_limit}Sku" if include_sku_titles else str(title_limit)
    if include_sku_titles:
        sku_title_model = create_model(
            f"SkuLocalizedTitle{title_limit}",
            __base__=SkuLocalizedTitle,
            title=(
                title_type,
                Field(
                    description=(
                        f"该 SKU 在目标平台的独立完整标题（不超过 {title_limit} 字符），"
                        "保持与公共标题一致的核心品类词与卖点主干，并自然补充该 SKU 准确的件数、容量或差异规格；"
                        "组合套装 SKU 须明确标出准确件数并尽量靠前放置（优先落在前 50–60 字符内，避免移动端截断）"
                    )
                ),
            ),
        )
        fields["sku_titles"] = (
            list[sku_title_model],
            Field(
                default_factory=list,
                description=(
                    "为输入 SKU options 中每个所选 sku_id 生成一条独立完整标题；"
                    "sku_id 必须与输入完全一致，每条标题均须遵守平台字符上限且仅描述该 SKU 的真实事实"
                ),
            ),
        )
    return create_model(
        f"{base.__name__}{suffix}",
        __base__=base,
        **fields,
    )


__all__ = [
    "LocalizedCopyOutput",
    "MercadoLibreCbtLocalizedCopyOutput",
    "SkuLocalizedTitle",
    "localized_copy_output_type",
]
