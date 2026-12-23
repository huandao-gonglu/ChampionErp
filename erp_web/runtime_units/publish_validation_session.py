"""单次发布校验（或一次批量只读预检）的共享读取；不跨请求复用、不持久化。"""
from dataclasses import dataclass, field
import json
import sqlite3
import threading
import time
from typing import Any

from erp_web.context import get_context
from erp_web.services.image_delivery_service import ImageInspectionCache


@dataclass
class PublishValidationSession:
    # 组入口已检查逐 SKU 的成本、尺寸和库存，叶子只检查报价身份与平台规则。
    sku_inputs_checked: bool = False
    images: ImageInspectionCache = field(default_factory=ImageInspectionCache)
    logistics_errors: dict[str, str] = field(default_factory=dict)
    _lock: threading.RLock = field(default_factory=threading.RLock, repr=False, compare=False)
    _key_locks: dict[tuple[Any, ...], threading.Lock] = field(
        default_factory=dict, repr=False, compare=False,
    )
    _shared_values: dict[str, Any] = field(default_factory=dict, repr=False, compare=False)
    _platform_sku_index: dict[tuple[str, str], tuple[dict[str, set[str]], set[str]]] = field(
        default_factory=dict, repr=False, compare=False,
    )
    _yandex_ancestors_by_key: dict[tuple[str, str], tuple[str, ...]] = field(
        default_factory=dict, repr=False, compare=False,
    )
    _yandex_schema_cache: tuple[dict[str, Any] | None, dict[str, dict[str, Any]], list[dict[str, Any]]] | None = field(
        default=None, repr=False, compare=False,
    )
    _stage_timings_ms: dict[str, float] = field(default_factory=dict, repr=False, compare=False)
    _stage_counts: dict[str, int] = field(default_factory=dict, repr=False, compare=False)

    def record_stage_timing(self, stage: str, elapsed_ms: float) -> None:
        with self._lock:
            self._stage_timings_ms[stage] = round(self._stage_timings_ms.get(stage, 0.0) + max(0.0, elapsed_ms), 2)
            self._stage_counts[stage] = self._stage_counts.get(stage, 0) + 1

    def timing_snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "timings_ms": dict(self._stage_timings_ms),
                "counts": dict(self._stage_counts),
            }

    def _singleflight_lock(self, namespace: str, key: Any) -> threading.Lock:
        full_key = (namespace, key)
        with self._lock:
            lock = self._key_locks.get(full_key)
            if lock is None:
                lock = threading.Lock()
                self._key_locks[full_key] = lock
            return lock

    def prime_image_config(self, context: Any = None) -> None:
        """在批量只读预检前预加载全局图床与水印配置，供所有草稿复用。"""
        active_context = context or get_context()
        delivery = getattr(active_context, "image_delivery", None)
        if delivery is None:
            return
        with self._lock:
            if self.images.watermark is None and callable(getattr(delivery, "config_loader", None)):
                try:
                    from erp_web.services.watermark_service import watermark_fingerprint, watermark_settings

                    wm = watermark_settings(delivery.config_loader())
                    self.images.watermark = wm
                    self.images.watermark_fp = watermark_fingerprint(wm)
                except Exception:
                    pass
            if self.images.profile is None and callable(getattr(delivery, "current_profile", None)):
                try:
                    self.images.profile = delivery.current_profile()
                except Exception:
                    pass

    def for_sku_group(self) -> "PublishValidationSession":
        """构造共享只读查找缓存的组内视图，隔离每份草稿的图片与类目临时缓存。"""
        return PublishValidationSession(
            sku_inputs_checked=True,
            images=ImageInspectionCache(
                profile=self.images.profile,
                watermark=self.images.watermark,
                watermark_fp=self.images.watermark_fp,
            ),
            logistics_errors=self.logistics_errors,
            _lock=self._lock,
            _key_locks=self._key_locks,
            _shared_values=self._shared_values,
            _platform_sku_index=self._platform_sku_index,
            _yandex_ancestors_by_key=self._yandex_ancestors_by_key,
            _stage_timings_ms=self._stage_timings_ms,
            _stage_counts=self._stage_counts,
        )

    def yandex_schema_definitions(
        self,
        category_record: dict[str, Any] | None,
    ) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
        """在单次发布校验中复用 Yandex 属性索引与必填属性子集。"""
        cached = self._yandex_schema_cache
        if cached is not None and cached[0] is category_record:
            return cached[1], cached[2]
        attributes = (
            category_record.get("attributes")
            if isinstance(category_record, dict)
            and isinstance(category_record.get("attributes"), dict)
            else {}
        )
        definitions: dict[str, dict[str, Any]] = {}
        for group in ("required", "optional"):
            rows = attributes.get(group) if isinstance(attributes.get(group), list) else []
            for raw in rows:
                if not isinstance(raw, dict):
                    continue
                attr_id = str(raw.get("id") or "").strip()
                if attr_id:
                    definitions[attr_id] = raw
        required_defs = [item for item in definitions.values() if item.get("required")]
        self._yandex_schema_cache = (category_record, definitions, required_defs)
        return definitions, required_defs

    def get_store_config(self, context: Any = None) -> dict[str, Any]:
        with self._lock:
            if "store_config" not in self._shared_values:
                active = context or get_context()
                self._shared_values["store_config"] = active.config.load_store_config()
            return self._shared_values["store_config"]

    @property
    def store_config(self) -> dict[str, Any]:
        return self.get_store_config()

    @property
    def forbidden_categories(self) -> dict[str, str]:
        with self._lock:
            if "forbidden_categories" not in self._shared_values:
                settings = get_context().config.forbidden_categories()
                self._shared_values["forbidden_categories"] = {
                    item["category_id"]: item["name"] for item in settings["categories"]
                }
            return self._shared_values["forbidden_categories"]

    def yandex_ancestor_ids(
        self,
        category_id: str,
        *,
        api_token: str = "",
        category_record: dict[str, Any] | None = None,
    ) -> tuple[str, ...]:
        cid = str(category_id or "").strip()
        if not cid:
            return ()
        if cid.isascii() and cid.isdigit():
            cid = str(int(cid))
        token = str(api_token or "").strip()
        cache_key = (token, cid)
        with self._lock:
            cached = self._yandex_ancestors_by_key.get(cache_key)
        if cached is None:
            with self._singleflight_lock("yandex_ancestors", cache_key):
                with self._lock:
                    cached = self._yandex_ancestors_by_key.get(cache_key)
                if cached is None:
                    # 按类目 ID 走 O(log N) 单条索引查询，不把整棵 Yandex 类目树读进内存。
                    started = time.perf_counter()
                    looked_up = get_context().category_catalog.cached_category_ancestor_ids(
                        "yandex",
                        cid,
                        api_token=token,
                    )
                    self.record_stage_timing("category_ancestors_ms", (time.perf_counter() - started) * 1000.0)
                    with self._lock:
                        cached = self._yandex_ancestors_by_key.setdefault(cache_key, tuple(looked_up or ()))
        if cached:
            return cached
        if isinstance(category_record, dict):
            raw = category_record.get("ancestor_ids")
            if isinstance(raw, (list, tuple)):
                return tuple(str(item).strip() for item in raw if str(item).strip())
        return ()

    @property
    def tariff_versions(self) -> dict[str, str]:
        with self._lock:
            if "tariff_versions" not in self._shared_values:
                self._shared_values["tariff_versions"] = get_context().tariffs.versions()
            return self._shared_values["tariff_versions"]

    @property
    def watermark_enabled(self) -> bool:
        with self._lock:
            if "watermark_enabled" in self._shared_values:
                return bool(self._shared_values["watermark_enabled"])
        from erp_web.services.watermark_service import has_watermark_content, watermark_settings

        if self.images.watermark is not None:
            enabled = has_watermark_content(self.images.watermark)
        else:
            try:
                enabled = has_watermark_content(
                    watermark_settings(get_context().config.load_app_config())
                )
            except Exception:
                enabled = False
        with self._lock:
            return bool(self._shared_values.setdefault("watermark_enabled", enabled))

    def yandex_validated_plan(self, plan: dict[str, Any]) -> dict[str, Any]:
        """在单次预检/提交会话内按方案指纹缓存 Yandex 物流方案校验结果，避免逐 SKU 重复读配置。"""
        from copy import deepcopy

        key = json.dumps(plan, sort_keys=True, ensure_ascii=False)
        with self._lock:
            validated_cache = self._shared_values.setdefault("yandex_validated_plans", {})
            if key in validated_cache:
                ok, value = validated_cache[key]
                if not ok:
                    raise ValueError(value)
                return deepcopy(value)
        with self._singleflight_lock("yandex_logistics", key):
            with self._lock:
                validated_cache = self._shared_values.setdefault("yandex_validated_plans", {})
                if key in validated_cache:
                    ok, value = validated_cache[key]
                    if not ok:
                        raise ValueError(value)
                    return deepcopy(value)
            try:
                started = time.perf_counter()
                validated = get_context().yandex_logistics.validate(plan)
                self.record_stage_timing("logistics_validate_ms", (time.perf_counter() - started) * 1000.0)
            except ValueError as exc:
                self.record_stage_timing("logistics_validate_ms", (time.perf_counter() - started) * 1000.0)
                error_text = str(exc)
                with self._lock:
                    validated_cache = self._shared_values.setdefault("yandex_validated_plans", {})
                    validated_cache[key] = (False, error_text)
                    self.logistics_errors[key] = error_text
                raise
            with self._lock:
                validated_cache = self._shared_values.setdefault("yandex_validated_plans", {})
                validated_cache[key] = (True, deepcopy(validated))
                self.logistics_errors[key] = ""
            return deepcopy(validated)

    def yandex_logistics_error(self, plan: dict[str, Any]) -> str:
        key = json.dumps(plan, sort_keys=True, ensure_ascii=False)
        with self._lock:
            if key in self.logistics_errors:
                return self.logistics_errors[key]
        try:
            self.yandex_validated_plan(plan)
        except ValueError as exc:
            return str(exc)
        return ""

    def yandex_shipping_selection_error(self, selection: dict[str, Any]) -> str:
        """校验草稿指定的 Yandex 发布仓库与物流路线是否属于当前账号可用方案。"""
        if not isinstance(selection, dict):
            return ""
        warehouse_id = str(selection.get("warehouse_id") or "").strip()
        route_id = str(selection.get("route_id") or "").strip()
        if not warehouse_id and not route_id:
            return ""
        with self._lock:
            plans_cache = self._shared_values.get("yandex_plans")
        if plans_cache is None:
            with self._singleflight_lock("yandex_plans", "shared"):
                with self._lock:
                    plans_cache = self._shared_values.get("yandex_plans")
                if plans_cache is None:
                    try:
                        plans = get_context().yandex_logistics.plans()
                        loaded_plans = list(plans) if isinstance(plans, list) else []
                    except Exception:
                        loaded_plans = []
                    with self._lock:
                        plans_cache = self._shared_values.setdefault("yandex_plans", loaded_plans)
        matched = any(
            (not warehouse_id or str(plan.get("publish_warehouse_id") or "").strip() == warehouse_id)
            and (not route_id or str(plan.get("route_id") or "").strip() == route_id)
            for plan in plans_cache
        )
        if not matched:
            return "草稿指定的 Yandex 发布仓库或物流方式在当前账号不可用，请重新选择或重算核价"
        return ""

    def _load_platform_sku_index(
        self, platform: str, account_id: str = ""
    ) -> tuple[dict[str, set[str]], set[str]]:
        key = str(platform or "").strip().lower()
        acct = str(account_id or "").strip()
        cache_key = (key, acct)
        with self._lock:
            if cache_key in self._platform_sku_index:
                return self._platform_sku_index[cache_key]
        with self._singleflight_lock("platform_sku_index", cache_key):
            with self._lock:
                if cache_key in self._platform_sku_index:
                    return self._platform_sku_index[cache_key]
            draft_skus: dict[str, set[str]] = {}
            online_skus: set[str] = set()
            started = time.perf_counter()
            try:
                db = get_context().db
                with db._connect() as conn:
                    try:
                        rows = conn.execute(
                            "SELECT pd.draft_id, json_extract(je.value, '$.sku') AS sku "
                            "FROM platform_drafts pd, json_each(pd.draft_json, '$.sku_items') je "
                            "WHERE pd.platform = ? "
                            "AND COALESCE(json_extract(je.value, '$.selected'), 1) != 0 "
                            "AND json_extract(je.value, '$.sku') IS NOT NULL "
                            "AND json_extract(je.value, '$.sku') != ''",
                            (key,),
                        ).fetchall()
                        for row in rows:
                            draft_id = str(row["draft_id"] or "").strip()
                            code = str(row["sku"] or "").strip()
                            if draft_id and code:
                                draft_skus.setdefault(code, set()).add(draft_id)
                    except sqlite3.OperationalError:
                        # 兼容包含非法 JSON 草稿或精简 SQLite 环境的读取回退。
                        rows = conn.execute(
                            "SELECT draft_id, draft_json FROM platform_drafts WHERE platform = ?",
                            (key,),
                        ).fetchall()
                        for row in rows:
                            draft_id = str(row["draft_id"] or "").strip()
                            if not draft_id:
                                continue
                            try:
                                payload = json.loads(row["draft_json"] or "{}")
                            except (TypeError, ValueError):
                                continue
                            if not isinstance(payload, dict):
                                continue
                            for item in payload.get("sku_items") or []:
                                if not isinstance(item, dict) or item.get("selected") is False:
                                    continue
                                code = str(item.get("sku") or "").strip()
                                if code:
                                    draft_skus.setdefault(code, set()).add(draft_id)
                    if acct:
                        online_rows = conn.execute(
                            "SELECT json_extract(snapshot_json, '$.seller_sku') AS seller_sku "
                            "FROM online_listings WHERE platform = ? AND account_id = ?",
                            (key, acct),
                        ).fetchall()
                    else:
                        online_rows = conn.execute(
                            "SELECT json_extract(snapshot_json, '$.seller_sku') AS seller_sku "
                            "FROM online_listings WHERE platform = ?",
                            (key,),
                        ).fetchall()
                    for row in online_rows:
                        code = str(row["seller_sku"] or "").strip()
                        if code:
                            online_skus.add(code)
            except (AttributeError, RuntimeError, sqlite3.Error):
                pass
            self.record_stage_timing("sku_conflict_scan_ms", (time.perf_counter() - started) * 1000.0)
            result = (draft_skus, online_skus)
            with self._lock:
                return self._platform_sku_index.setdefault(cache_key, result)

    def local_sku_conflict(
        self,
        platform: str,
        seller_sku: str,
        *,
        account_id: str = "",
        exclude_draft_id: str = "",
        already_published: bool = False,
    ) -> str:
        """检查卖家 SKU 是否与当前账号同平台的其他草稿或在线商品重复。"""
        code = str(seller_sku or "").strip()
        if not code:
            return ""
        draft_skus, online_skus = self._load_platform_sku_index(platform, account_id=account_id)
        other_drafts = sorted(
            did for did in draft_skus.get(code, set())
            if did and did != str(exclude_draft_id or "").strip()
        )
        reasons: list[str] = []
        if other_drafts:
            preview = "、".join(other_drafts[:2])
            suffix = f" 等 {len(other_drafts)} 份草稿" if len(other_drafts) > 2 else ""
            reasons.append(f"其他草稿（{preview}{suffix}）")
        if not already_published and code in online_skus:
            reasons.append("本地在线商品快照")
        if not reasons:
            return ""
        return f"卖家 SKU「{code}」与当前账号的{'、'.join(reasons)}重复，请确认是否为同一商品或修改 SKU 避免冲突"
