"""把当前对话标识传给业务内部运行，用于诊断关联。"""

from collections.abc import Callable
from contextlib import contextmanager
from contextvars import ContextVar

_conversation: ContextVar[str] = ContextVar("ai_conversation", default="")
_progress: ContextVar[Callable[[str, dict], None] | None] = ContextVar("manual_progress", default=None)


def report_manual_progress(message: str, result: dict) -> None:
    if callback := _progress.get():
        callback(message, result)


def current_ai_conversation() -> str:
    return _conversation.get()


@contextmanager
def bind_ai_conversation(conversation_id: str, *, progress: Callable[[str, dict], None] | None = None):
    token = _conversation.set(conversation_id)
    progress_token = _progress.set(progress)
    try:
        yield
    finally:
        _progress.reset(progress_token)
        _conversation.reset(token)
