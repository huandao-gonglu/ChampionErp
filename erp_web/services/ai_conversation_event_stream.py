"""只通知已提交 history version；消息内容始终从原生历史派生。"""

from __future__ import annotations

from contextlib import nullcontext
import json
import threading
import time


class ConversationEventStream:
    def __init__(
        self,
        *,
        conversation_id: str,
        after_history_version: int,
        message_store,
        keepalive_interval: float = 15.0,
        max_duration: float = 60.0,
    ) -> None:
        self.conversation_id = conversation_id
        self.after_history_version = after_history_version
        self.message_store = message_store
        self.keepalive_interval = max(0.05, float(keepalive_interval))
        self.max_duration = max(0.05, float(max_duration))

    def sse_headers(self) -> dict[str, str]:
        return {
            "Content-Type": "text/event-stream",
            "Cache-Control": "no-store",
            "Connection": "close",
        }

    def _resync_payload(self, version: int) -> bytes:
        return (
            "data: "
            + json.dumps(
                {"type": "resync_required", "history_version": version}
            )
            + "\n\n"
        ).encode()

    def stream(self, write_chunk) -> None:
        watch = getattr(self.message_store, "watch_version", None)
        is_closed = getattr(self.message_store, "is_closed", lambda: False)
        waiter_cm = (
            watch(self.conversation_id)
            if callable(watch)
            else nullcontext(threading.Event())
        )
        now = time.monotonic()
        deadline = now + self.max_duration
        next_keepalive = now
        with waiter_cm as waiter:
            while True:
                waiter.clear()
                version = self.message_store.get_version(self.conversation_id)
                if version > self.after_history_version:
                    write_chunk(self._resync_payload(version))
                    return
                if is_closed():
                    return
                now = time.monotonic()
                remaining = deadline - now
                if remaining <= 0:
                    return
                if now >= next_keepalive:
                    write_chunk(b": keepalive\n\n")
                    next_keepalive = now + self.keepalive_interval
                wait_seconds = min(remaining, max(0.01, next_keepalive - now))
                waiter.wait(timeout=wait_seconds)
