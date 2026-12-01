"""多路并发图片领域任务；每张调用既有 Pydantic Direct 入口。"""

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import copy_context
from dataclasses import dataclass
from itertools import count
from threading import BoundedSemaphore, Condition, Event
from uuid import uuid4


from erp_shared.image_trace import normalize_image_trace
from erp_web.release_guard import release_guard
from erp_web.schemas.image_batches import ImageBatch, ImageBatchItem
from erp_web.schemas.image_sets import ImageSetPlan
from erp_web.stores.image_batch_store import utc_now
from .ai_model_errors import safe_model_error_text
from .ai_run_cancellation import check_cancellation
from .capability_errors import BusinessCapabilityError
from . import image_service


# 进程内所有图片批次共享安全护栏，既支持多账号横向扩容（单账号 2 并发，最高 8 路），又防止多批次叠加打爆本机/代理资源。
MAX_IMAGE_REQUEST_SLOTS = 8
image_request_slots = BoundedSemaphore(MAX_IMAGE_REQUEST_SLOTS)


@dataclass
class _BatchPriorityState:
    batch_seq: int
    remaining: int


class _ImageSlotScheduler:
    """短批次优先的全局槽位调度器，防止超大草稿长期占满 3 路并发饿死小草稿。"""

    def __init__(self) -> None:
        self._cond = Condition()
        self._batch_seq = count(1)
        self._waiter_seq = count(1)
        # waiter_id -> (state, item_index)
        self._waiters: dict[int, tuple[_BatchPriorityState, int]] = {}

    def register_batch(self, queued_count: int) -> _BatchPriorityState:
        return _BatchPriorityState(batch_seq=next(self._batch_seq), remaining=max(1, int(queued_count)))

    def notify(self) -> None:
        with self._cond:
            self._cond.notify_all()

    def _is_top_priority(self, waiter_id: int) -> bool:
        me = self._waiters.get(waiter_id)
        if me is None:
            return False
        my_key = (me[0].remaining, me[0].batch_seq, me[1], waiter_id)
        for other_id, (state, idx) in self._waiters.items():
            if other_id == waiter_id:
                continue
            if (state.remaining, state.batch_seq, idx, other_id) < my_key:
                return False
        return True

    @contextmanager
    def acquire(self, state: _BatchPriorityState, item_index: int, stopped: Event):
        waiter_id = next(self._waiter_seq)
        acquired = False
        with self._cond:
            self._waiters[waiter_id] = (state, item_index)
            self._cond.notify_all()
        try:
            while True:
                if stopped.is_set():
                    yield False
                    return
                check_cancellation()
                with self._cond:
                    if self._is_top_priority(waiter_id) and image_request_slots.acquire(blocking=False):
                        self._waiters.pop(waiter_id, None)
                        state.remaining = max(1, state.remaining - 1)
                        acquired = True
                        self._cond.notify_all()
                        break
                    self._cond.wait(timeout=0.05)
            yield True
        finally:
            if acquired:
                image_request_slots.release()
            with self._cond:
                self._waiters.pop(waiter_id, None)
                self._cond.notify_all()


_slot_scheduler = _ImageSlotScheduler()


def run_image_batch(*, store, app_dir, product_id: str, prompt: str,
                    sources: list[dict], process: Callable[[dict], dict],
                    persist: Callable[[dict], None], draft_id: str = "",
                    request_id: str = "", background: bool = False,
                    image_set: ImageSetPlan | None = None,
                    retained_items: dict[str, ImageBatchItem] | None = None,
                    request_fingerprint: str = "", before_create: Callable[[], None] | None = None,
                    preparation_fingerprint: str = "", prepare_workers: Callable[[], int] | None = None,
                    max_workers: int = 3) -> dict:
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
    # 注册与幂等检查必须先完成；异步执行仍使用同一领域批次与三路执行上限。
    with store.lock:
        existing = store.get(conversation_id)
        if existing:
            if (existing.product_id != product_id or existing.draft_id != draft_id
                    or [item.source_id for item in existing.items] != [item.source_id for item in batch.items]
                    or existing.prompt != prompt or existing.image_set != image_set
                    or existing.request_fingerprint != request_fingerprint):
                raise ValueError("图片请求标识已用于其他操作。")
            snapshot = existing.snapshot()
            return {"ok": bool(snapshot["success"] or not snapshot["terminal"]), "imagePoolItems": [], "image_batch": snapshot,
                    "conversation_id": conversation_id, "message": "已恢复原图片任务。"}
        if before_create is not None:
            before_create()
        store.create(batch)

    stopped = Event()
    queued_initial = sum(1 for item in batch.items if item.status == "queued")
    priority_state = _slot_scheduler.register_batch(queued_initial)

    def stop_queued(reason):
        stopped.set()
        store.fail_queued(conversation_id, f"此图片尚未发送。{reason}")
        _slot_scheduler.notify()

    def work(index, source):
        try:
            with _slot_scheduler.acquire(priority_state, index, stopped) as got_slot:
                if not got_slot or stopped.is_set():
                    return []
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
                    return result["imagePoolItems"]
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
                    return []
        except Exception as exc:
            error = safe_model_error_text(exc) or "图片处理已取消。"
            store.update_item(conversation_id, index, status="failed", finished_at=utc_now(), error=error,
                              error_code=str(getattr(exc, "code", "") or ""),
                              outcome_unknown=False)
            return []

    def execute():
        workers = max_workers
        if prepare_workers and any(item.status == "queued" for item in batch.items):
            try:
                with image_request_slots:
                    check_cancellation()
                    workers = prepare_workers()
            except Exception as exc:
                # 预检只读取连接状态，即使回执丢失也可以确定图片未发送。
                stop_queued(safe_model_error_text(exc))
            finally:
                _slot_scheduler.notify()
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="image-batch") as pool:
            futures = [pool.submit(copy_context().run, work, index, source) for index, source in enumerate(sources)
                       if not stopped.is_set() and batch.items[index].status == "queued"]
            # 保存发生在每个 worker 内；这里只按原图顺序汇总，不阻挡其他结果落库。
            results = [item for future in futures for item in future.result()]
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
        release_guard.start_thread("图片批次", "draft-image-batch", execute)
        return {"ok": True, "imagePoolItems": [], "image_batch": batch.snapshot(),
                "conversation_id": conversation_id, "message": "图片处理已开始。"}
    return execute()
