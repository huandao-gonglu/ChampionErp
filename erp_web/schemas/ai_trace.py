"""AI 任务执行标识与受限执行上下文。"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import math
from types import MappingProxyType
from typing import Any, Callable, Mapping, TypedDict
from uuid import uuid4


class AiTraceIdentifiers(TypedDict, total=False):
    task_run_id: str
    attempt_id: str
    workflow_run_id: str | None
    parent_task_run_id: str | None


@dataclass(frozen=True)
class AiExecutionContext:
    """一次 AI Task attempt 的不可变执行边界。

    权限与审批信息只供确定性 Runtime 使用，不应序列化进模型消息。
    """

    task_run_id: str
    attempt_id: str
    deadline_at: datetime | None
    budget_profile: str
    io_timeout_seconds: float = 300
    actor_id: str = "local-user"
    tenant_id: str = "local"
    permissions: frozenset[str] = frozenset()
    business_scope: Mapping[str, str] = field(default_factory=dict)
    idempotency_context: Mapping[str, str] = field(default_factory=dict)
    workflow_run_id: str | None = None
    parent_task_run_id: str | None = None
    approved_tool_call_ids: frozenset[str] = frozenset()
    allow_write: bool = False
    # 审批绑定：原生审批恢复时注入已持久化请求的 digest 与
    # 任务版本；approval-required Capability 必须在执行侧重算快照并复核。
    approval_digest: str = ""
    approval_revision: int = 0
    cancellation_check: Callable[[], None] | None = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        if not self.task_run_id:
            raise ValueError("task_run_id 不能为空")
        if not self.attempt_id:
            raise ValueError("attempt_id 不能为空")
        if self.deadline_at is not None and self.deadline_at.tzinfo is None:
            raise ValueError("deadline_at 必须包含时区")
        if not math.isfinite(self.io_timeout_seconds) or self.io_timeout_seconds <= 0:
            raise ValueError("io_timeout_seconds 必须是有限正数")
        if not self.budget_profile:
            raise ValueError("budget_profile 不能为空")
        if not str(self.tenant_id or "").strip():
            raise ValueError("tenant_id 不能为空")
        object.__setattr__(self, "permissions", frozenset(self.permissions))
        object.__setattr__(
            self,
            "business_scope",
            MappingProxyType(
                {
                    str(key): str(value)
                    for key, value in dict(self.business_scope).items()
                    if str(key)
                }
            ),
        )
        object.__setattr__(
            self,
            "idempotency_context",
            MappingProxyType(
                {
                    str(key): str(value)
                    for key, value in dict(self.idempotency_context).items()
                    if str(key)
                }
            ),
        )
        object.__setattr__(
            self,
            "approved_tool_call_ids",
            frozenset(self.approved_tool_call_ids),
        )

    @classmethod
    def create(
        cls,
        *,
        timeout_seconds: float | None,
        budget_profile: str,
        io_timeout_seconds: float | None = None,
        task_run_id: str = "",
        attempt_id: str = "",
        workflow_run_id: str | None = None,
        parent_task_run_id: str | None = None,
        actor_id: str = "local-user",
        tenant_id: str = "local",
        permissions: frozenset[str] | set[str] | tuple[str, ...] = frozenset(),
        business_scope: Mapping[str, str] | None = None,
        idempotency_context: Mapping[str, str] | None = None,
        approved_tool_call_ids: frozenset[str]
        | set[str]
        | tuple[str, ...] = frozenset(),
        allow_write: bool = False,
        approval_digest: str = "",
        approval_revision: int = 0,
        cancellation_check: Callable[[], None] | None = None,
        now: datetime | None = None,
    ) -> "AiExecutionContext":
        safe_timeout = float(timeout_seconds) if timeout_seconds is not None else None
        if safe_timeout is not None and (not math.isfinite(safe_timeout) or safe_timeout <= 0):
            raise ValueError("timeout_seconds 必须是有限正数")
        safe_revision = int(approval_revision)
        if safe_revision < 0:
            raise ValueError("approval_revision 不能为负数")
        started_at = now or datetime.now(timezone.utc)
        if started_at.tzinfo is None:
            raise ValueError("now 必须包含时区")
        return cls(
            task_run_id=task_run_id or f"task_{uuid4().hex}",
            attempt_id=attempt_id or f"attempt_{uuid4().hex}",
            workflow_run_id=workflow_run_id or None,
            parent_task_run_id=parent_task_run_id or None,
            actor_id=str(actor_id or "local-user"),
            tenant_id=str(tenant_id or "").strip(),
            permissions=frozenset(permissions),
            business_scope=dict(business_scope or {}),
            idempotency_context=dict(idempotency_context or {}),
            deadline_at=started_at + timedelta(seconds=safe_timeout) if safe_timeout is not None else None,
            io_timeout_seconds=io_timeout_seconds if io_timeout_seconds is not None else (safe_timeout or 300),
            budget_profile=budget_profile,
            approved_tool_call_ids=frozenset(approved_tool_call_ids),
            allow_write=bool(allow_write),
            approval_digest=str(approval_digest or "").strip(),
            approval_revision=safe_revision,
            cancellation_check=cancellation_check,
        )

    def remaining_seconds(self, *, now: datetime | None = None) -> float | None:
        """只有显式设置截止时间的领域操作才有剩余时限；Agent 对话不设总时限。"""
        current = now or datetime.now(timezone.utc)
        if current.tzinfo is None:
            raise ValueError("now 必须包含时区")
        if self.deadline_at is None:
            return None
        return max(0.0, (self.deadline_at - current).total_seconds())

    def expired(self, *, now: datetime | None = None) -> bool:
        remaining = self.remaining_seconds(now=now)
        return remaining is not None and remaining <= 0

    def bounded_timeout_seconds(
        self,
        maximum_seconds: float | None = None,
        *,
        now: datetime | None = None,
    ) -> float:
        """返回单次 I/O 时限，同时检查取消及显式领域截止时间。

        Agent 不随运行时间压缩后续请求的可用时间。同步线程不能安全强杀，
        executor 仍须将时限传给每次网络或外部进程调用。
        """

        if self.cancellation_check is not None:
            self.cancellation_check()
        remaining = self.remaining_seconds(now=now)
        if remaining is not None and remaining <= 0:
            raise TimeoutError("AI Task 总 deadline 已耗尽")
        safe_maximum = self.io_timeout_seconds if maximum_seconds is None else float(maximum_seconds)
        if not math.isfinite(safe_maximum) or safe_maximum <= 0:
            raise ValueError("maximum_seconds 必须是有限正数")
        timeout = min(self.io_timeout_seconds, safe_maximum)
        return min(remaining, timeout) if remaining is not None else timeout

    def trace_payload(self) -> dict[str, Any]:
        return {
            "task_run_id": self.task_run_id,
            "attempt_id": self.attempt_id,
            "workflow_run_id": self.workflow_run_id,
            "parent_task_run_id": self.parent_task_run_id,
            "actor_id": self.actor_id,
            "tenant_id": self.tenant_id,
            "deadline_at": self.deadline_at.isoformat() if self.deadline_at is not None else None,
            "io_timeout_seconds": self.io_timeout_seconds,
            "budget_profile": self.budget_profile,
        }


__all__ = ["AiExecutionContext", "AiTraceIdentifiers"]
