"""Pydantic ``ModelMessage`` 历史的唯一持久化边界。

保存和读取均只使用官方 ``ModelMessagesTypeAdapter``。Deferred Tool 的开口
history（存在 ``ToolCallPart`` 但尚无 ``ToolReturnPart``）是合法且必须保留
的：读取时不合成任何 tool return，真正的闭合只能通过官方
``DeferredToolResults`` 的后续 run 完成。每次成功保存都会递增
``history_version``，供 Deferred link CAS 与事件订阅 cursor 使用。
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import threading
from typing import Any, Iterator, Sequence

from pydantic_ai.messages import ModelMessage, ModelMessagesTypeAdapter

from erp_web.db import ErpDatabase
from erp_web.stores.message_history_blob import InvalidMessageHistoryBlob


class PydanticMessageStoreError(RuntimeError):
    """消息历史无法按 Pydantic 官方契约读写。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = str(code or "PYDANTIC_MESSAGE_STORE_ERROR")
        super().__init__(message)


@dataclass(frozen=True)
class PydanticConversationSummary:
    """对话列表所需的最小 SQLite 索引信息。"""

    conversation_id: str
    created_at: str
    updated_at: str


@dataclass(frozen=True)
class PydanticMessageHistory:
    """一份经过官方 adapter 验证的原生消息 JSON。"""

    conversation_id: str
    messages_json: bytes
    history_version: int
    created_at: str
    updated_at: str

    def model_messages(self) -> list[ModelMessage]:
        """按官方类型恢复消息，不创建项目自有 message shape。

        Deferred 开口保持官方消息原貌：不补齐、不合成任何 tool return。
        """

        return list(ModelMessagesTypeAdapter.validate_json(self.messages_json))


def canonical_model_messages_json(value: Any, *, stored: bool) -> bytes:
    """把消息序列/已存 BLOB 归一化为官方 adapter 的规范 JSON bytes。"""

    try:
        if stored:
            if isinstance(value, memoryview):
                value = value.tobytes()
            if not isinstance(value, (bytes, bytearray)):
                raise TypeError("messages_json 必须是 SQLite BLOB")
            messages = ModelMessagesTypeAdapter.validate_json(value)
        else:
            messages = ModelMessagesTypeAdapter.validate_python(list(value))
        return ModelMessagesTypeAdapter.dump_json(messages)
    except Exception:
        code = (
            "PYDANTIC_MESSAGE_HISTORY_CORRUPT"
            if stored
            else "PYDANTIC_MESSAGE_HISTORY_INVALID"
        )
        message = (
            "已保存的 Pydantic 消息历史损坏或格式无效。"
            if stored
            else "消息历史不符合 Pydantic ModelMessage 契约。"
        )
        raise PydanticMessageStoreError(code, message) from None


def _required_conversation_id(value: Any) -> str:
    conversation_id = str(value or "").strip()
    if not conversation_id:
        raise PydanticMessageStoreError(
            "PYDANTIC_MESSAGE_CONVERSATION_ID_INVALID",
            "conversation_id 不能为空。",
        )
    return conversation_id


def _history_from_row(row: dict[str, Any]) -> PydanticMessageHistory:
    try:
        conversation_id = _required_conversation_id(row["conversation_id"])
        created_at = str(row["created_at"] or "")
        updated_at = str(row["updated_at"] or "")
        history_version = int(row.get("history_version") or 0)
        messages_json = canonical_model_messages_json(
            row["messages_json"],
            stored=True,
        )
    except PydanticMessageStoreError:
        raise
    except Exception:
        raise PydanticMessageStoreError(
            "PYDANTIC_MESSAGE_HISTORY_CORRUPT",
            "已保存的 Pydantic 消息历史损坏或格式无效。",
        ) from None
    return PydanticMessageHistory(
        conversation_id=conversation_id,
        messages_json=messages_json,
        history_version=history_version,
        created_at=created_at,
        updated_at=updated_at,
    )


class PydanticMessageStore:
    """原子保存并验证 Pydantic 官方消息 JSON。"""

    def __init__(self, db: ErpDatabase) -> None:
        self.db = db
        self._waiters_lock = threading.Lock()
        self._waiters: dict[str, set[threading.Event]] = {}
        self._closed = False

    def is_closed(self) -> bool:
        with self._waiters_lock:
            return self._closed

    @contextmanager
    def watch_version(self, conversation_id: str) -> Iterator[threading.Event]:
        """订阅指定对话的进程内版本变化事件，退出时自动注销。"""

        normalized_id = _required_conversation_id(conversation_id)
        waiter = threading.Event()
        with self._waiters_lock:
            if self._closed:
                waiter.set()
            else:
                self._waiters.setdefault(normalized_id, set()).add(waiter)
        try:
            yield waiter
        finally:
            with self._waiters_lock:
                bucket = self._waiters.get(normalized_id)
                if bucket is not None:
                    bucket.discard(waiter)
                    if not bucket:
                        self._waiters.pop(normalized_id, None)

    def notify_version_changed(self, conversation_id: str) -> None:
        """唤醒等待该对话版本更新的进程内订阅者。"""

        normalized_id = str(conversation_id or "").strip()
        if not normalized_id:
            return
        with self._waiters_lock:
            waiters = tuple(self._waiters.get(normalized_id, ()))
        for waiter in waiters:
            waiter.set()

    def close(self) -> None:
        """关闭存储并唤醒所有阻塞中的事件流订阅者。"""

        with self._waiters_lock:
            self._closed = True
            waiters = [
                waiter
                for bucket in self._waiters.values()
                for waiter in bucket
            ]
        for waiter in waiters:
            waiter.set()

    def save(
        self,
        conversation_id: str,
        messages: Sequence[ModelMessage],
    ) -> PydanticMessageHistory:
        """以完整消息列表原子替换同一 conversation 的历史并递增版本。"""

        normalized_id = _required_conversation_id(conversation_id)
        messages_json = canonical_model_messages_json(messages, stored=False)
        row = self.db.replace_pydantic_message_history(
            normalized_id,
            messages_json,
            now=datetime.now(timezone.utc).isoformat(),
        )
        history = PydanticMessageHistory(
            conversation_id=_required_conversation_id(row["conversation_id"]),
            messages_json=messages_json,
            history_version=int(row.get("history_version") or 0),
            created_at=str(row["created_at"] or ""),
            updated_at=str(row["updated_at"] or ""),
        )
        self.notify_version_changed(normalized_id)
        return history

    def get(self, conversation_id: str) -> PydanticMessageHistory | None:
        """读取并验证一份消息历史。"""

        normalized_id = _required_conversation_id(conversation_id)
        try:
            row = self.db.get_pydantic_message_history(normalized_id)
        except InvalidMessageHistoryBlob as exc:
            raise PydanticMessageStoreError("PYDANTIC_MESSAGE_HISTORY_CORRUPT", str(exc)) from exc
        return _history_from_row(row) if row is not None else None

    def get_version(self, conversation_id: str) -> int:
        """读取当前 history version；conversation 不存在时返回 0。"""

        return self.db.get_pydantic_message_history_version(
            _required_conversation_id(conversation_id)
        )

    def list(self, *, limit: int = 100) -> list[PydanticConversationSummary]:
        """按更新时间列出最小对话索引，不读取或解释消息内容。"""

        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 1000:
            raise PydanticMessageStoreError(
                "PYDANTIC_MESSAGE_HISTORY_LIMIT_INVALID",
                "消息历史列表 limit 必须是 1 到 1000 之间的整数。",
            )
        rows = self.db.list_pydantic_message_histories(limit=limit)
        summaries: list[PydanticConversationSummary] = []
        try:
            for row in rows:
                summaries.append(
                    PydanticConversationSummary(
                        conversation_id=_required_conversation_id(
                            row["conversation_id"]
                        ),
                        created_at=str(row["created_at"] or ""),
                        updated_at=str(row["updated_at"] or ""),
                    )
                )
        except PydanticMessageStoreError:
            raise
        except Exception:
            raise PydanticMessageStoreError(
                "PYDANTIC_MESSAGE_HISTORY_CORRUPT",
                "已保存的 Pydantic 消息索引损坏或格式无效。",
            ) from None
        return summaries

    def delete(self, conversation_id: str) -> bool:
        """删除指定 conversation 的消息历史。"""

        normalized_id = _required_conversation_id(conversation_id)
        deleted = self.db.delete_pydantic_message_history(normalized_id)
        if deleted:
            self.notify_version_changed(normalized_id)
        return deleted


__all__ = [
    "PydanticConversationSummary",
    "PydanticMessageHistory",
    "PydanticMessageStore",
    "PydanticMessageStoreError",
    "canonical_model_messages_json",
]
