"""多路并发图片领域任务；每张调用既有 Pydantic Direct 入口。"""

from collections import deque
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import ContextVar, copy_context
from dataclasses import dataclass
from itertools import count
from pathlib import Path
from threading import BoundedSemaphore, Condition, Event, Lock
from uuid import uuid4

from pydantic_ai.messages import CapabilityEvent


from erp_shared.image_trace import normalize_image_trace
from erp_web.release_guard import release_guard
from erp_web.schemas.image_batches import ImageBatch, ImageBatchItem
from erp_web.schemas.image_sets import ImageSetPlan
from erp_web.stores.image_batch_store import utc_now
from .ai_model_errors import safe_model_error_text
from .ai_run_cancellation import check_cancellation
from .capability_errors import BusinessCapabilityError
from .desktop_connection_service import current_desktop_connection
from .external_request_context import request_operation
from . import image_service


# 进程内所有图片批次共享安全护栏，既支持多账号横向扩容（单账号 2 并发，最高 8 路），又防止多批次叠加打爆本机/代理资源。
MAX_IMAGE_REQUEST_SLOTS = 8
image_request_slots = BoundedSemaphore(MAX_IMAGE_REQUEST_SLOTS)


def _clamp_workers(workers: int) -> int:
    return max(1, min(MAX_IMAGE_REQUEST_SLOTS, int(workers or 1)))


def _default_slot_scope(app_dir: Path | str) -> str:
    """按当前桌面连接或业务空间划分并发配额池，避免多草稿叠加突破实际通道上限。"""
    conn_id = current_desktop_connection()
    if conn_id:
        return f"desktop:{conn_id}"
    return f"app:{Path(app_dir)}"


@dataclass
class _BatchPriorityState:
    batch_seq: int
    remaining: int
    scope: str
    max_workers: int
    active: int = 0


class _ImageSlotScheduler:
    """按通道有效并发限流、短批次优先（SRPT）的槽位调度器。

    - 同一通道/空间（scope）内的多草稿并发总数严格受当前通道有效 `workers` 约束，不再无视预检上限直接打满全局 8 路。
    - 进程内所有通道继续共享 `image_request_slots` 全局安全护栏。
    - 同一通道内按剩余未启动张数最短优先调度，避免超大草稿饿死小草稿。
    """

    def __init__(self) -> None:
        self._cond = Condition()
        self._batch_seq = count(1)
        self._waiter_seq = count(1)
        # waiter_id -> (state, item_index)
        self._waiters: dict[int, tuple[_BatchPriorityState, int]] = {}
        self._scope_active: dict[str, int] = {}
        self._scope_limits: dict[str, int] = {}

    def register_batch(
        self,
        queued_count: int,
        *,
        scope: str,
        max_workers: int,
    ) -> _BatchPriorityState:
        with self._cond:
            return _BatchPriorityState(
                batch_seq=next(self._batch_seq),
                remaining=max(0, int(queued_count)),
                scope=str(scope or "default"),
                max_workers=_clamp_workers(max_workers),
            )

    def activate_batch(self, state: _BatchPriorityState, workers: int) -> None:
        limit = _clamp_workers(workers)
        with self._cond:
            state.max_workers = limit
            self._scope_limits[state.scope] = limit
            self._cond.notify_all()

    def finish_batch(self, state: _BatchPriorityState) -> None:
        with self._cond:
            self._cleanup_scope_unlocked(state.scope)
            self._cond.notify_all()

    def notify(self) -> None:
        with self._cond:
            self._cond.notify_all()

    def _scope_limit_unlocked(self, state: _BatchPriorityState) -> int:
        configured = self._scope_limits.get(state.scope, state.max_workers)
        return _clamp_workers(configured)

    def _scope_has_capacity_unlocked(self, state: _BatchPriorityState) -> bool:
        return self._scope_active.get(state.scope, 0) < self._scope_limit_unlocked(state)

    def _can_run_unlocked(self, state: _BatchPriorityState) -> bool:
        return state.active < state.max_workers and self._scope_has_capacity_unlocked(state)

    def _cleanup_scope_unlocked(self, scope: str) -> None:
        if self._scope_active.get(scope, 0) > 0:
            return
        if any(waiter_state.scope == scope for waiter_state, _ in self._waiters.values()):
            return
        self._scope_active.pop(scope, None)
        self._scope_limits.pop(scope, None)

    def _is_top_priority_unlocked(self, waiter_id: int) -> bool:
        me = self._waiters.get(waiter_id)
        if me is None:
            return False
        my_state, my_idx = me
        if not self._can_run_unlocked(my_state):
            return False
        my_key = (my_state.remaining, my_state.batch_seq, my_idx, waiter_id)
        for other_id, (other_state, other_idx) in self._waiters.items():
            if other_id == waiter_id:
                continue
            if not self._can_run_unlocked(other_state):
                continue
            if (other_state.remaining, other_state.batch_seq, other_idx, other_id) < my_key:
                return False
        return True

    def acquire_slot(
        self,
        state: _BatchPriorityState,
        item_index: int,
        stopped: Event,
    ) -> BoundedSemaphore | None:
        waiter_id = next(self._waiter_seq)
        with self._cond:
            self._waiters[waiter_id] = (state, item_index)
            self._cond.notify_all()
        try:
            while True:
                if stopped.is_set():
                    return None
                check_cancellation()
                with self._cond:
                    if self._is_top_priority_unlocked(waiter_id):
                        slots = image_request_slots
                        if slots.acquire(blocking=False):
                            self._waiters.pop(waiter_id, None)
                            state.active += 1
                            state.remaining = max(0, state.remaining - 1)
                            self._scope_active[state.scope] = self._scope_active.get(state.scope, 0) + 1
                            self._cond.notify_all()
                            return slots
                    self._cond.wait(timeout=0.05)
        finally:
            with self._cond:
                if waiter_id in self._waiters:
                    self._waiters.pop(waiter_id, None)
                    self._cleanup_scope_unlocked(state.scope)
                    self._cond.notify_all()

    def try_keep_slot(self, state: _BatchPriorityState) -> bool:
        """同批次完成一页后，若仍在配额内且无更高优先级等待批次，直接沿用当前槽位避免被长批次插队。"""
        with self._cond:
            if self._scope_active.get(state.scope, 0) > self._scope_limit_unlocked(state):
                return False
            if state.active > state.max_workers:
                return False
            my_key = (state.remaining, state.batch_seq)
            for other_state, _ in self._waiters.values():
                if (other_state.remaining, other_state.batch_seq) >= my_key:
                    continue
                if other_state.scope == state.scope:
                    return False
                if self._can_run_unlocked(other_state):
                    return False
            state.remaining = max(0, state.remaining - 1)
            return True

    def release_slot(self, state: _BatchPriorityState, slots: BoundedSemaphore) -> None:
        with self._cond:
            state.active = max(0, state.active - 1)
            remaining_active = self._scope_active.get(state.scope, 0) - 1
            if remaining_active > 0:
                self._scope_active[state.scope] = remaining_active
            else:
                self._scope_active.pop(state.scope, None)
            slots.release()
            self._cleanup_scope_unlocked(state.scope)
            self._cond.notify_all()


_slot_scheduler = _ImageSlotScheduler()


@dataclass(kw_only=True)
class ImageBatchStartedEvent(CapabilityEvent, namespace="image_batch_started"):
    """修图/翻译工具建批后立即通知前端轮询该领域批次；瞬态不写入历史。"""

    parent_tool_call_id: str
    batch_id: str
    draft_id: str = ""


_image_batch_started_emitter: ContextVar[Callable[[str, str], None] | None] = ContextVar(
    "image_batch_started_emitter",
    default=None,
)


@contextmanager
def bind_image_batch_started_emitter(emitter: Callable[[str, str], None] | None):
    token = _image_batch_started_emitter.set(emitter)
    try:
        yield
    finally:
        _image_batch_started_emitter.reset(token)


def emit_image_batch_started(batch_id: str, draft_id: str = "") -> None:
    emitter = _image_batch_started_emitter.get()
    if emitter is None or not str(batch_id or "").strip():
        return
    try:
        emitter(str(batch_id).strip(), str(draft_id or "").strip())
    except Exception:
        pass


def run_image_batch(*, store, app_dir, product_id: str, prompt: str,
                    sources: list[dict], process: Callable[[dict], dict],
                    persist: Callable[[dict], None], draft_id: str = "",
                    request_id: str = "", background: bool = False,
                    image_set: ImageSetPlan | None = None,
                    retained_items: dict[str, ImageBatchItem] | None = None,
                    request_fingerprint: str = "", before_create: Callable[[], None] | None = None,
                    on_created: Callable[[str], None] | None = None,
                    preparation_fingerprint: str = "", prepare_workers: Callable[[], int] | None = None,
                    max_workers: int = 3, slot_scope: str = "") -> dict:
    conversation_id = request_id or f"image_batch_{uuid4().hex}"
    batch = ImageBatch(
        conversation_id=conversation_id, product_id=product_id, draft_id=draft_id, prompt=prompt,
        created_at=utc_now(), updated_at=utc_now(),
        image_set=image_set, request_fingerprint=request_fingerprint, preparation_fingerprint=preparation_fingerprint,
        items=[ImageBatchItem(index=index, source_id=str(item["id"]),
                             source_url=image_service.preview_for_path(str(item.get("path") or item.get("local_path") or ""), app_dir)
                             or str(item.get("preview_url") or item.get("url") or ""))
               for index, item in enumerate(sources)],
    )
    for item in batch.items:
        retained = (retained_items or {}).get(item.source_id)
        if retained is not None:
            batch.items[item.index] = retained.model_copy(update={"index": item.index})
    effective_scope = str(slot_scope or "").strip() or _default_slot_scope(app_dir)
    queued_initial = sum(1 for item in batch.items if item.status == "queued")
    # 注册与幂等检查必须先完成；异步执行仍使用同一领域批次与通道动态并发上限。
    with store.lock:
        existing = store.get(conversation_id)
        if existing:
            if (existing.product_id != product_id or existing.draft_id != draft_id
                    or [item.source_id for item in existing.items] != [item.source_id for item in batch.items]
                    or existing.prompt != prompt or existing.image_set != image_set
                    or existing.request_fingerprint != request_fingerprint):
                raise ValueError("图片请求标识已用于其他操作。")
            snapshot = existing.snapshot()
            if on_created is not None and not snapshot["terminal"]:
                try:
                    on_created(conversation_id)
                except Exception:
                    pass
            return {"ok": bool(snapshot["success"] or not snapshot["terminal"]), "imagePoolItems": [], "image_batch": snapshot,
                    "conversation_id": conversation_id, "message": "已恢复原图片任务。"}
        if before_create is not None:
            before_create()
        store.create(batch)
        priority_state = _slot_scheduler.register_batch(
            queued_initial,
            scope=effective_scope,
            max_workers=max_workers,
        )

    if on_created is not None:
        try:
            on_created(conversation_id)
        except Exception:
            pass

    stopped = Event()
    item_results: list[list[dict]] = [[] for _ in sources]

    def stop_queued(reason):
        stopped.set()
        store.fail_queued(conversation_id, f"此图片尚未发送。{reason}")
        _slot_scheduler.notify()

    def fail_item(index: int, exc: Exception) -> None:
        error = safe_model_error_text(exc) or "图片处理已取消。"
        store.update_item(conversation_id, index, status="failed", finished_at=utc_now(), error=error,
                          error_code=str(getattr(exc, "code", "") or ""),
                          outcome_unknown=False)

    def run_one_item(index: int) -> None:
        source = sources[index]
        try:
            check_cancellation()
            store.update_item(conversation_id, index, status="running", started_at=utc_now())
            result = process(source)
            if not result.get("ok") or not result.get("imagePoolItems"):
                raise BusinessCapabilityError(result.get("error_code") or "IMAGE_GENERATE_FAILED",
                    result.get("error") or result.get("message") or "图片服务没有返回结果。")
            urls = [str(item.get("preview_url") or "") for item in result["imagePoolItems"]]
            store.update_item(conversation_id, index, result_urls=urls)
            # persist 必须完成真实商品写入后返回；失败不能标记为成功。
            check_cancellation()
            persist(result)
            store.update_item(conversation_id, index, status="success", finished_at=utc_now(),
                              result_urls=urls, result_asset_ids=[str(item["id"]) for item in result["imagePoolItems"] if item.get("id")])
            item_results[index] = list(result["imagePoolItems"])
        except Exception as exc:
            status = getattr(exc, "status_code", None)
            error = f"图片服务返回 HTTP {status}。" if status else safe_model_error_text(exc)
            err_trace = normalize_image_trace(getattr(exc, "trace", None))
            store.update_item(conversation_id, index, status="failed", finished_at=utc_now(), error=error or "图片处理失败。",
                              error_code=str(getattr(exc, "code", "") or ""),
                              outcome_unknown=bool(getattr(exc, "outcome_unknown", False)),
                              trace=err_trace or None)
            if getattr(exc, "code", "") in {"CANVAS_REQUEST_NOT_SENT", "DESKTOP_UNAVAILABLE"}:
                stop_queued(error)

    def execute():
        workers = _clamp_workers(max_workers)
        if prepare_workers and any(item.status == "queued" for item in batch.items):
            try:
                check_cancellation()
                workers = _clamp_workers(prepare_workers())
            except Exception as exc:
                # 预检只读取连接状态，即使回执丢失也可以确定图片未发送。
                stop_queued(safe_model_error_text(exc))
            finally:
                _slot_scheduler.notify()
        pending_indices = deque(
            index for index in range(len(sources))
            if not stopped.is_set() and batch.items[index].status == "queued"
        )
        pending_lock = Lock()

        def pop_next_index() -> int | None:
            with pending_lock:
                if stopped.is_set() or not pending_indices:
                    return None
                return pending_indices.popleft()

        def worker_loop() -> None:
            held_slots: BoundedSemaphore | None = None
            next_index: int | None = None
            try:
                next_index = pop_next_index()
                while next_index is not None:
                    if stopped.is_set():
                        break
                    if held_slots is None:
                        held_slots = _slot_scheduler.acquire_slot(priority_state, next_index, stopped)
                        if held_slots is None:
                            break
                    run_one_item(next_index)
                    next_index = None
                    if stopped.is_set():
                        break
                    next_index = pop_next_index()
                    if next_index is None:
                        break
                    check_cancellation()
                    if not _slot_scheduler.try_keep_slot(priority_state):
                        _slot_scheduler.release_slot(priority_state, held_slots)
                        held_slots = None
            except Exception as exc:
                if next_index is not None:
                    fail_item(next_index, exc)
                stop_queued(safe_model_error_text(exc) or "图片处理已取消。")
            finally:
                if held_slots is not None:
                    _slot_scheduler.release_slot(priority_state, held_slots)

        try:
            if pending_indices and not stopped.is_set():
                _slot_scheduler.activate_batch(priority_state, workers)
                pool_size = min(workers, len(pending_indices))
                with ThreadPoolExecutor(max_workers=pool_size, thread_name_prefix="image-batch") as pool:
                    futures = [pool.submit(copy_context().run, worker_loop) for _ in range(pool_size)]
                    for future in futures:
                        future.result()
        finally:
            _slot_scheduler.finish_batch(priority_state)

        # 保存发生在每个 worker 内；这里只按原图顺序汇总，不阻挡其他结果落库。
        results = [item for chunk in item_results for item in chunk]
        snapshot = store.get(conversation_id).snapshot()
        unknown = sum(item["outcome_unknown"] for item in snapshot["items"])
        message = f"处理结束：成功 {snapshot['success']} 张，失败 {snapshot['failed'] - unknown} 张"
        message += f"，结果待核对 {unknown} 张。" if unknown else "。"
        if not results and snapshot["items"]:
            message += " " + snapshot["items"][0]["error"]
        return {"ok": bool(results), "imagePoolItems": results, "generated_count": len(results),
                "provider": next((str(item["provider"]) for item in results if item.get("provider")), ""),
                "image_batch": snapshot, "conversation_id": conversation_id,
                "message": message}

    if background:
        def run_detached() -> None:
            # 后台图片批次不继承触发请求的 deadline_at 与请求上限，保留账号空间和桌面连接绑定。
            with request_operation(
                "image_batch",
                operation_id=conversation_id,
                trigger="background",
                detach=True,
            ):
                execute()

        release_guard.start_thread("图片批次", "draft-image-batch", run_detached)
        return {"ok": True, "imagePoolItems": [], "image_batch": batch.snapshot(),
                "conversation_id": conversation_id, "message": "图片处理已开始。"}
    return execute()
