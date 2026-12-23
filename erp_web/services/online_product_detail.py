"""在线 SKU 完整详情读取；同轮复用成功快照，并合并正在执行的单件/批量查询。"""
from __future__ import annotations

from concurrent.futures import Future, TimeoutError as FutureTimeoutError
from dataclasses import dataclass, field
import threading
import time
from typing import Any

from erp_web.marketplaces.publisher import PublishAdapterError
from erp_web.schemas.external_requests import ExternalRequestBlocked, ExternalRequestOutcomeUnknown
from erp_web.stores.online_product_store import OnlineConflict


_SAFE_BLOCK_DETAIL_KEYS = (
    "scope",
    "bucket",
    "used",
    "limit",
    "remaining",
    "local_rejection",
    "definitively_rejected",
    "resume_at",
    "http_status",
    "recovery",
    "outcome_unknown",
    "remote_write_dispatched",
)


@dataclass
class DetailBatchFailure:
    id: str
    code: str
    message: str
    retryable: bool = False
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "code": self.code,
            "message": self.message,
            "retryable": self.retryable,
            "details": dict(self.details),
        }


@dataclass
class DetailBatchResult:
    platform: str
    account_id: str
    listings: dict[str, Any] = field(default_factory=dict)
    failures: dict[str, DetailBatchFailure] = field(default_factory=dict)
    unattempted_ids: list[str] = field(default_factory=list)
    truncated: bool = False
    truncation_reason: str = ""
    error_code: str = ""
    error_details: dict[str, Any] = field(default_factory=dict)


def _snapshot_key(listing):
    return (
        listing.version,
        listing.synced_at,
        listing.basic_synced_at,
        listing.sales_checked_at,
        listing.status_checked_at,
        listing.details_state,
        tuple(listing.errors),
    )


def _safe_external_block_details(exc: ExternalRequestBlocked) -> dict[str, Any]:
    raw = exc.details if isinstance(exc.details, dict) else {}
    details = {
        key: raw[key]
        for key in _SAFE_BLOCK_DETAIL_KEYS
        if key in raw and raw[key] is not None
    }
    code = str(exc.code or "").strip()
    if "recovery" not in details:
        if code == "AI_EXTERNAL_REQUEST_BUDGET":
            details["recovery"] = "new_task_budget"
        elif code.endswith("_RATE_LIMITED") or code == "YANDEX_RESOURCE_LIMIT":
            details["recovery"] = "wait_cooldown"
        elif code == "EXTERNAL_WRITE_OUTCOME_UNKNOWN" or details.get("outcome_unknown"):
            details["recovery"] = "reconcile_existing_job"
        elif code == "EXTERNAL_REQUEST_DEADLINE":
            details["recovery"] = "reduce_batch_or_retry"
        elif code == "EXTERNAL_REQUEST_CANCELLED":
            details["recovery"] = "cancelled"
        elif details.get("scope") in {"account", "credential"} or code.endswith(
            ("_AUTH_INVALID", "_ACCOUNT_DISABLED", "_PERMISSION_DENIED", "_CREDENTIALS_MISSING")
        ):
            details["recovery"] = "check_authorization"
    if code == "AI_EXTERNAL_REQUEST_BUDGET":
        details.setdefault("scope", "operation")
        details.setdefault("local_rejection", True)
    return details


def _is_unattempted_block(exc: BaseException) -> bool:
    if isinstance(exc, ExternalRequestBlocked):
        code = str(exc.code or "")
        return code in {
            "AI_EXTERNAL_REQUEST_BUDGET",
            "EXTERNAL_REQUEST_DEADLINE",
            "EXTERNAL_REQUEST_CANCELLED",
        }
    return False


def _failure_from_exception(listing_id: str, exc: BaseException) -> DetailBatchFailure:
    if isinstance(exc, OnlineConflict):
        details = {**exc.details, **({"conflict_job_id": exc.job_id} if exc.job_id else {})}
        return DetailBatchFailure(id=listing_id, code=exc.code, message=str(exc), retryable=False, details=details)
    if isinstance(exc, ExternalRequestBlocked):
        return DetailBatchFailure(
            id=listing_id,
            code=str(exc.code or "EXTERNAL_REQUEST_BLOCKED"),
            message=str(exc),
            retryable=bool(exc.retryable),
            details=_safe_external_block_details(exc),
        )
    if isinstance(exc, ExternalRequestOutcomeUnknown):
        return DetailBatchFailure(
            id=listing_id,
            code=str(exc.code or "EXTERNAL_WRITE_OUTCOME_UNKNOWN"),
            message=str(exc),
            retryable=False,
            details={
                "http_status": exc.details.get("http_status", 0),
                "outcome_unknown": True,
                "remote_write_dispatched": True,
                "recovery": "reconcile_existing_job",
            },
        )
    if isinstance(exc, PublishAdapterError):
        raw = exc.details if isinstance(exc.details, dict) else {}
        safe = {
            key: raw[key]
            for key in ("http_status", "resume_at", "outcome_unknown", "remote_write_dispatched", "next_action")
            if key in raw and raw[key] is not None
        }
        if exc.code:
            safe["platform_code"] = str(exc.code)
        if exc.code.endswith("_RATE_LIMITED") or raw.get("http_status") in {420, 429}:
            safe["recovery"] = "wait_cooldown"
        elif raw.get("http_status") in {401, 403}:
            safe["recovery"] = "check_authorization"
        return DetailBatchFailure(
            id=listing_id,
            code="ONLINE_PLATFORM_ERROR",
            message=f"平台查询失败，原数据已保留：{exc}",
            retryable=bool(exc.retryable),
            details=safe,
        )
    if isinstance(exc, (TimeoutError, FutureTimeoutError)):
        return DetailBatchFailure(
            id=listing_id,
            code="ONLINE_READ_TIMEOUT",
            message=f"平台查询超时，原数据已保留：{exc}" if str(exc) else "平台查询超时，原数据已保留",
            retryable=True,
            details={"timeout": True, "recovery": "reduce_batch_or_retry"},
        )
    if isinstance(exc, OSError):
        return DetailBatchFailure(
            id=listing_id,
            code="ONLINE_PLATFORM_ERROR",
            message=f"平台查询失败，原数据已保留：{exc}",
            retryable=True,
            details={"network_error": True, "recovery": "retry_later"},
        )
    if isinstance(exc, ValueError):
        return DetailBatchFailure(id=listing_id, code="ONLINE_DETAIL_INCOMPLETE", message=str(exc), retryable=False)
    return DetailBatchFailure(id=listing_id, code="ONLINE_PLATFORM_ERROR", message=str(exc), retryable=False)


def _validate_detail_identity(before, detail) -> None:
    if (
        getattr(detail, "platform", None) != before.platform
        or getattr(detail, "account_id", None) != before.account_id
        or getattr(detail, "remote_id", None) != before.remote_id
        or getattr(detail, "id", None) != before.id
    ):
        raise ValueError("平台返回商品身份与请求目标不一致，已保留原记录")
    if detail.errors:
        raise ValueError("商品详情读取不完整：" + "；".join(detail.errors))


class OnlineProductDetailReader:
    def __init__(self, store, config, adapter, *, on_adapter_done=None):
        self.store = store
        self.config = config
        self.adapter = adapter
        self._on_adapter_done = on_adapter_done
        self._lock = threading.Lock()
        self._pending: dict[tuple[str, str, str], Future] = {}
        self._reads: dict[tuple[Any, ...], tuple[float, tuple[Any, ...]]] = {}

    def invalidate(self, listing_id):
        with self._lock:
            self._reads = {key: value for key, value in self._reads.items() if key[-1] != listing_id}

    def read(self, listing_id, *, read_scope=(), expires_at=0):
        with self._lock:
            before = self.store.get(listing_id)
            self.config(before.platform, before.account_id)
            self.store.assert_status_refreshable(before)
            target = (before.platform, before.account_id, before.id)
            key = (read_scope, *target)
            now = time.time()
            self._reads = {k: v for k, v in self._reads.items() if v[0] > now}
            previous = self._reads.get(key)
            if read_scope and previous and previous[1] == _snapshot_key(before):
                return before
            pending = self._pending.get(target)
            owner = pending is None
            if owner:
                pending = self._pending[target] = Future()
        if owner:
            adapter = None
            try:
                adapter = self.adapter(before.platform, before.account_id)
                detail = adapter.read(before.remote_id)
                _validate_detail_identity(before, detail)
                self.config(before.platform, before.account_id)
                listing = self.store.update_detail(before, detail)
            except BaseException as exc:
                with self._lock:
                    if not pending.done():
                        pending.set_exception(exc)
                    if self._pending.get(target) is pending:
                        del self._pending[target]
                raise
            finally:
                if adapter is not None and self._on_adapter_done is not None:
                    self._on_adapter_done(adapter)
            with self._lock:
                if read_scope:
                    self._reads[key] = (expires_at, _snapshot_key(listing))
                if not pending.done():
                    pending.set_result(listing)
                if self._pending.get(target) is pending:
                    del self._pending[target]
        listing = pending.result(timeout=max(0, expires_at - time.time()) if expires_at else None)
        self.config(listing.platform, listing.account_id)
        with self._lock:
            if read_scope:
                self._reads[key] = (expires_at, _snapshot_key(listing))
        return listing

    def read_many(
        self,
        listing_ids: list[str],
        *,
        expected_platform: str = "",
        read_scope: tuple[Any, ...] = (),
        expires_at: float = 0,
    ) -> DetailBatchResult:
        """批量详情读取：逐项校验 → 短锁登记 owner/waiter → 锁外合批调用 → 先结算全部 owner 再等 waiter。"""
        ordered_ids = list(listing_ids)
        if not ordered_ids:
            raise ValueError("批量详情读取至少需要 1 个商品 ID")
        if any(not item or item != item.strip() for item in ordered_ids) or len(set(ordered_ids)) != len(ordered_ids):
            raise ValueError("批量详情读取不能包含空白或重复的商品 ID")

        resolved: dict[str, Any] = {}
        failures: dict[str, DetailBatchFailure] = {}
        identities: set[tuple[str, str]] = set()
        for listing_id in ordered_ids:
            try:
                before = self.store.get(listing_id)
            except ValueError as exc:
                failures[listing_id] = DetailBatchFailure(
                    id=listing_id,
                    code="ONLINE_NOT_FOUND",
                    message=str(exc),
                    retryable=False,
                )
                continue
            if expected_platform and before.platform != expected_platform:
                raise ValueError(f"商品 {listing_id} 属于 {before.platform}，与请求的平台 {expected_platform} 不一致")
            identities.add((before.platform, before.account_id))
            resolved[listing_id] = before

        if len(identities) > 1:
            raise ValueError("批量详情读取同一批只允许同一平台和同一店铺的商品")
        if not resolved:
            return DetailBatchResult(platform=expected_platform, account_id="", failures=failures)

        platform, account_id = next(iter(identities))
        self.config(platform, account_id)

        candidates = []
        for listing_id in ordered_ids:
            before = resolved.get(listing_id)
            if before is None:
                continue
            try:
                self.store.assert_status_refreshable(before)
            except (OnlineConflict, ValueError) as exc:
                failures[listing_id] = _failure_from_exception(listing_id, exc)
                continue
            candidates.append(before)

        if not candidates:
            return DetailBatchResult(platform=platform, account_id=account_id, failures=failures)

        hits: dict[str, Any] = {}
        owned: list[tuple[Any, tuple[str, str, str], tuple[Any, ...], Future]] = []
        waited: list[tuple[Any, tuple[str, str, str], tuple[Any, ...], Future]] = []
        with self._lock:
            now = time.time()
            self._reads = {k: v for k, v in self._reads.items() if v[0] > now}
            for before in candidates:
                target = (before.platform, before.account_id, before.id)
                key = (read_scope, *target)
                previous = self._reads.get(key)
                if read_scope and previous and previous[1] == _snapshot_key(before):
                    hits[before.id] = before
                    continue
                pending = self._pending.get(target)
                if pending is None:
                    pending = self._pending[target] = Future()
                    owned.append((before, target, key, pending))
                else:
                    waited.append((before, target, key, pending))

        owner_results: dict[str, Any] = {}
        owner_errors: dict[str, BaseException] = {}
        owner_batch_exc: BaseException | None = None
        hard_raise: BaseException | None = None

        if owned:
            adapter = None
            try:
                if expires_at and time.time() >= expires_at:
                    raise TimeoutError("批量详情读取已达到超时上限，尚未发起平台请求")
                adapter = self.adapter(platform, account_id)
                read_many_fn = getattr(adapter, "read_many", None)
                if not callable(read_many_fn):
                    raise ValueError(f"平台 {platform} 暂不支持批量详情接口，请改用单件 id 读取")
                batch = read_many_fn([before.remote_id for before, _, _, _ in owned])
                # 落盘前再次核验当前店铺身份，防止查询期间切号污染快照。
                self.config(platform, account_id)
                expected_remotes = {before.remote_id for before, _, _, _ in owned}
                by_remote: dict[str, Any] = {}
                duplicate_remotes: set[str] = set()
                for detail in getattr(batch, "listings", ()) or ():
                    rid = getattr(detail, "remote_id", "")
                    if rid not in expected_remotes:
                        continue
                    if rid in by_remote:
                        duplicate_remotes.add(rid)
                    else:
                        by_remote[rid] = detail
                batch_errors = dict(getattr(batch, "errors", {}) or {})
                for before, _, _, _ in owned:
                    if before.remote_id in duplicate_remotes:
                        owner_errors[before.id] = ValueError("平台批量详情返回重复商品身份，已保留原记录")
                        continue
                    if before.remote_id in batch_errors:
                        owner_errors[before.id] = ValueError(str(batch_errors[before.remote_id]))
                        continue
                    detail = by_remote.get(before.remote_id)
                    if detail is None:
                        owner_errors[before.id] = ValueError("平台批量详情未返回该商品，已保留原记录")
                        continue
                    try:
                        _validate_detail_identity(before, detail)
                        owner_results[before.id] = self.store.update_detail(before, detail)
                    except OnlineConflict:
                        raise
                    except Exception as exc:
                        owner_errors[before.id] = exc
            except BaseException as exc:
                owner_batch_exc = exc
                if isinstance(exc, (OnlineConflict, ValueError)) or not isinstance(exc, Exception):
                    hard_raise = exc
            finally:
                if adapter is not None and self._on_adapter_done is not None:
                    self._on_adapter_done(adapter)
                # 先结算所有 owner Future 并移出 _pending，再等待任何 waiter Future，彻底消除并发互等死锁。
                with self._lock:
                    for before, target, key, fut in owned:
                        if before.id in owner_results:
                            listing = owner_results[before.id]
                            if read_scope:
                                self._reads[key] = (expires_at, _snapshot_key(listing))
                            if not fut.done():
                                fut.set_result(listing)
                        else:
                            err = owner_errors.get(before.id) or owner_batch_exc or RuntimeError("批量详情读取未完成")
                            if not fut.done():
                                fut.set_exception(err)
                        if self._pending.get(target) is fut:
                            del self._pending[target]

        if hard_raise is not None:
            raise hard_raise

        listings: dict[str, Any] = dict(hits)
        listings.update(owner_results)
        unattempted_ids: list[str] = []
        truncated = False
        truncation_reason = ""
        error_code = ""
        error_details: dict[str, Any] = {}

        if owner_batch_exc is not None:
            unsettled_owned = [before.id for before, _, _, _ in owned if before.id not in owner_results and before.id not in owner_errors]
            if _is_unattempted_block(owner_batch_exc):
                assert isinstance(owner_batch_exc, ExternalRequestBlocked)
                unattempted_ids.extend(unsettled_owned)
                truncated = True
                error_code = str(owner_batch_exc.code or "EXTERNAL_REQUEST_BLOCKED")
                error_details = _safe_external_block_details(owner_batch_exc)
                truncation_reason = (
                    f"{error_code}：{owner_batch_exc}；未完成 {len(unsettled_owned)} 个 SKU 已列入 unattempted_ids，"
                    f"请按 recovery={error_details.get('recovery') or 'retry'} 处理后再续读。"
                )
            elif isinstance(owner_batch_exc, TimeoutError) and "尚未发起平台请求" in str(owner_batch_exc):
                unattempted_ids.extend(unsettled_owned)
                truncated = True
                error_code = "ONLINE_READ_TIMEOUT"
                error_details = {"timeout": True, "recovery": "reduce_batch_or_retry"}
                truncation_reason = f"ONLINE_READ_TIMEOUT：{owner_batch_exc}；请缩小批次后使用 unattempted_ids 续读。"
            else:
                for lid in unsettled_owned:
                    failures[lid] = _failure_from_exception(lid, owner_batch_exc)
                if isinstance(owner_batch_exc, ExternalRequestBlocked):
                    error_code = str(owner_batch_exc.code or "")
                    error_details = _safe_external_block_details(owner_batch_exc)

        for lid, exc in owner_errors.items():
            failures[lid] = _failure_from_exception(lid, exc)

        for before, target, key, fut in waited:
            remaining: float | None = None
            if expires_at:
                remaining = expires_at - time.time()
                if remaining <= 0:
                    unattempted_ids.append(before.id)
                    truncated = True
                    if not truncation_reason:
                        truncation_reason = "批量详情等待超时，剩余未读取 ID 已列入 unattempted_ids，请缩小批次后续读。"
                        error_code = error_code or "ONLINE_READ_TIMEOUT"
                        error_details = error_details or {"timeout": True, "recovery": "reduce_batch_or_retry"}
                    continue
            try:
                listing = fut.result(timeout=remaining)
            except (TimeoutError, FutureTimeoutError) as exc:
                failures[before.id] = _failure_from_exception(before.id, exc)
                truncated = True
                if not truncation_reason:
                    truncation_reason = "等待并发详情读取超时，部分商品未返回，请重试失败项或缩小批次。"
                continue
            except OnlineConflict:
                raise
            except Exception as exc:
                if _is_unattempted_block(exc):
                    assert isinstance(exc, ExternalRequestBlocked)
                    unattempted_ids.append(before.id)
                    truncated = True
                    if not error_code:
                        error_code = str(exc.code or "EXTERNAL_REQUEST_BLOCKED")
                        error_details = _safe_external_block_details(exc)
                        truncation_reason = (
                            f"{error_code}：{exc}；未完成 SKU 已列入 unattempted_ids，"
                            f"请按 recovery={error_details.get('recovery') or 'retry'} 处理后再续读。"
                        )
                else:
                    failures[before.id] = _failure_from_exception(before.id, exc)
                continue
            self.config(listing.platform, listing.account_id)
            with self._lock:
                if read_scope:
                    self._reads[key] = (expires_at, _snapshot_key(listing))
            listings[before.id] = listing

        # 确认最终返回前店铺未在并发等待/缓存读取过程中切换。
        if listings:
            self.config(platform, account_id)

        return DetailBatchResult(
            platform=platform,
            account_id=account_id,
            listings=listings,
            failures=failures,
            unattempted_ids=unattempted_ids,
            truncated=truncated,
            truncation_reason=truncation_reason,
            error_code=error_code,
            error_details=error_details,
        )
