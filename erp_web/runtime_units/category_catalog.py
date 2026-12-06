# -*- coding: utf-8 -*-
"""统一类目读取入口 CategoryCatalog（类目 Schema 分离与三级自动本地化）。

业务模块不得自行解析注册表，也不得直接调用平台 API；一律通过注入的
CategoryCatalog / CategoryDefinitionLoader 读取类目事实：

```text
业务消费者
    ↓
注入的 CategoryCatalog / CategoryDefinitionLoader
    ↓
require_category_provider(platform)
    ↓
MercadoLibre / Ozon / Yandex CategoryProvider
    ↓
平台 API + 统一 SQLite CategoryCatalogStore（树 / 定义 / 枚举 / 词典）
```
"""

from __future__ import annotations

from typing import Any, Mapping, Protocol

from erp_web.marketplaces.category_provider import CategoryProvider
from erp_web.runtime_units.category_definition_support import (
    project_attribute_page,
)
from erp_web.runtime_units.category_localization import (
    enrich_attribute_page_l2,
    enrich_attribute_value_page_l2,
)
from erp_web.schemas.category_definition import (
    CategoryAttributePage,
    CategoryAttributeValuePage,
    CategoryDefinition,
    CategoryDetail,
)


class CategoryDefinitionLoader(Protocol):
    """注入式属性定义加载端口；发布/预检/填充统一消费该契约。"""

    def __call__(
        self,
        platform: str,
        category_id: str,
        *,
        site: str = "",
        timeout_seconds: float | None = None,
    ) -> CategoryDefinition:
        ...


class CategoryCatalog:
    """Provider 解析、统一读取、指纹、L2 零耗时中文化与有界公共视图。"""

    def __init__(self, providers: Mapping[str, CategoryProvider]) -> None:
        if not providers:
            raise RuntimeError("CategoryCatalog 需要至少一个平台 Provider。")
        for key, provider in providers.items():
            if not isinstance(provider, CategoryProvider):
                raise RuntimeError(
                    f"{type(provider).__name__} 必须实现 CategoryProvider ABC。"
                )
            if str(key).strip().lower() != str(provider.platform).strip().lower():
                raise RuntimeError(
                    f"Provider 注册键 {key} 与 platform {provider.platform} 不一致。"
                )
        self._providers: dict[str, CategoryProvider] = {
            str(key).strip().lower(): provider
            for key, provider in providers.items()
        }

    @property
    def platforms(self) -> tuple[str, ...]:
        return tuple(sorted(self._providers))

    def provider_for(self, platform: str) -> CategoryProvider:
        key = str(platform or "").strip().lower()
        provider = self._providers.get(key)
        if provider is None:
            raise RuntimeError(f"未注册的类目 Provider：{platform or '(空)'}")
        return provider

    def category_detail(
        self,
        platform: str,
        category_id: str,
        *,
        site: str = "",
        timeout_seconds: float | None = None,
    ) -> CategoryDetail:
        return self.provider_for(platform).category_detail(
            category_id,
            site=site,
            timeout_seconds=timeout_seconds,
        )

    def cached_category_ancestor_map(
        self,
        platform: str,
        *,
        site: str = "",
        api_token: str = "",
    ) -> dict[str, tuple[str, ...]]:
        """读取平台本地类目树缓存的祖先 ID 链映射；不触发远端请求。"""
        provider = self._providers.get(str(platform or "").strip().lower())
        if provider is None:
            return {}
        return provider.cached_category_ancestor_map(site=site, api_token=api_token)

    def cached_category_ancestor_ids(
        self,
        platform: str,
        category_id: str,
        *,
        site: str = "",
        api_token: str = "",
    ) -> tuple[str, ...]:
        """从平台本地类目树缓存反查指定类目的可信祖先 ID 链；不触发远端请求。"""
        provider = self._providers.get(str(platform or "").strip().lower())
        if provider is None:
            return ()
        return provider.cached_category_ancestor_ids(
            category_id,
            site=site,
            api_token=api_token,
        )

    def cached_attribute_labels(
        self,
        platform: str,
        category_id: str,
        *,
        site: str = "",
    ) -> dict[str, str]:
        """从平台本地类目定义缓存读取属性 ID → 名称映射；不触发远端请求。"""
        provider = self._providers.get(str(platform or "").strip().lower())
        if provider is None:
            return {}
        return provider.cached_attribute_labels(category_id, site=site)

    def attribute_definitions(
        self,
        platform: str,
        category_id: str,
        *,
        site: str = "",
        timeout_seconds: float | None = None,
        force_refresh: bool = False,
        allow_stale_revalidate: bool = False,
    ) -> CategoryDefinition:
        provider = self.provider_for(platform)
        kwargs: dict[str, Any] = {
            "site": site,
            "timeout_seconds": timeout_seconds,
        }
        if force_refresh:
            kwargs["force_refresh"] = True
        elif allow_stale_revalidate:
            kwargs["allow_stale_revalidate"] = True
        return provider.attribute_definitions(category_id, **kwargs)

    def refresh_yandex_variant_settings(
        self, category_id: str, *, site: str, timeout_seconds: float,
    ) -> CategoryDefinition:
        """核实商家操作后的变体设置，同时更新此店铺和类目的定义缓存。"""
        from .category_providers import YandexCategoryProvider

        provider = self.provider_for("yandex")
        if not isinstance(provider, YandexCategoryProvider):
            raise ValueError("当前 Yandex 类目来源不支持实时核对变体设置。")
        return provider.attribute_definitions(
            category_id,
            site=site,
            timeout_seconds=timeout_seconds,
            force_refresh=True,
        )

    def ozon_leaf_records(
        self,
        *,
        credentials: tuple[str, str] | None = None,
        timeout_seconds: float | None = None,
    ) -> list[dict[str, Any]]:
        """供佣金核价等模块经 Catalog 读取 Ozon 叶子语料，避免直连平台 API。"""
        provider = self.provider_for("ozon")
        loader = getattr(provider, "list_leaf_records", None)
        if not callable(loader):
            raise RuntimeError("当前 Ozon 类目 Provider 不支持读取叶子类目列表。")
        return list(loader(credentials=credentials, timeout_seconds=timeout_seconds))

    def attribute_values(
        self,
        platform: str,
        category_id: str,
        attribute_id: str,
        *,
        site: str = "",
        query: str = "",
        cursor: str = "",
        limit: int = 50,
        timeout_seconds: float | None = None,
    ) -> CategoryAttributeValuePage:
        page = self.provider_for(platform).attribute_values(
            category_id,
            attribute_id,
            site=site,
            query=query,
            cursor=cursor,
            limit=limit,
            timeout_seconds=timeout_seconds,
        )
        return enrich_attribute_value_page_l2(page)

    def public_attribute_page(
        self,
        platform: str,
        category_id: str,
        *,
        site: str = "",
        cursor: str = "",
        limit: int = 50,
        timeout_seconds: float | None = None,
        force_refresh: bool = False,
        allow_stale_revalidate: bool = False,
    ) -> CategoryAttributePage:
        """前端/Agent 的有界属性页；不含 platform_binding，并自动回填 L2 中文词典。"""

        definition = self.attribute_definitions(
            platform,
            category_id,
            site=site,
            timeout_seconds=timeout_seconds,
            force_refresh=force_refresh,
            allow_stale_revalidate=allow_stale_revalidate,
        )
        page = project_attribute_page(definition, cursor=cursor, limit=limit)
        return enrich_attribute_page_l2(page)

    def definition_loader(self) -> "CategoryDefinitionLoader":
        """返回可注入业务编排的定义加载 callable。"""

        return self.attribute_definitions


def build_category_catalog() -> CategoryCatalog:
    """从平台 Provider 注册表构造统一 Catalog。"""

    from erp_web.runtime_units.category_providers import (
        build_category_provider_registry,
    )

    return CategoryCatalog(build_category_provider_registry())


def get_category_catalog() -> CategoryCatalog:
    """当前 AppContext 的统一类目 Catalog。"""

    from erp_web.context import get_context

    return get_context().category_catalog


__all__ = [
    "CategoryCatalog",
    "CategoryDefinitionLoader",
    "build_category_catalog",
    "get_category_catalog",
]
