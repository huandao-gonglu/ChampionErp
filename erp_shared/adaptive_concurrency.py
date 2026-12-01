"""纯内存 AIMD 自适应并发缩放、阶梯退避与单探针恢复核（后端外部 API 与桌面端共用，零外部副作用）。"""
from __future__ import annotations

from dataclasses import dataclass
import random
import time
from typing import Callable


@dataclass
class AimdScale:
    """保守上限之下的当前有效比例；满额（1.0）时移除状态。"""

    scale: float
    changed_at: float
    decreased_at: float


@dataclass
class RateLimitCooldown:
    """单账号/单维度的阶梯退避与半开单探针状态。"""

    until: float
    level: int
    created_at: float
    probe_id: str = ""
    probe_until: float = 0.0


def effective_concurrency(ceiling: int, scale: float) -> int:
    """在保守上限之下按 AIMD 比例计算当前有效并发（下限为 1）。"""
    return max(1, int(max(1, int(ceiling)) * scale))


def decrease_aimd_scale(
    state: AimdScale | None,
    *,
    sent_at: float,
    now: float,
    decrease_factor: float = 0.5,
    min_scale: float = 0.25,
) -> AimdScale:
    """乘性减：同一批在途请求晚到的 429 只减一次，绝不重复惩罚。"""
    if state is not None and sent_at <= state.decreased_at:
        return state
    current_scale = state.scale if state is not None else 1.0
    next_scale = max(min_scale, current_scale * decrease_factor)
    return AimdScale(scale=next_scale, changed_at=now, decreased_at=now)


def increase_aimd_scale(
    state: AimdScale | None,
    *,
    now: float,
    increase_step: float = 0.125,
    increase_interval: float = 10.0,
) -> AimdScale | None:
    """加性增：每个恢复间隔最多加一步，回到 1.0 后返回 None 表示已满额。"""
    if state is None or now - state.changed_at < increase_interval:
        return state
    next_scale = state.scale + increase_step
    if next_scale >= 1.0:
        return None
    return AimdScale(scale=next_scale, changed_at=now, decreased_at=state.decreased_at)


def next_rate_limit_cooldown(
    existing: RateLimitCooldown | None,
    *,
    request_id: str,
    sent_at: float,
    now: float,
    backoff_steps: tuple[float, ...],
    escalation_window: float = 600.0,
    jitter: float = 0.0,
    explicit_resume_at: float | None = None,
) -> RateLimitCooldown:
    """按轮次阶梯退避；同一批并发在途的晚到 429 不重复升级。"""
    steps = backoff_steps or (30.0,)
    safe_jitter = max(0.0, float(jitter))
    if explicit_resume_at is not None and explicit_resume_at > now:
        until = max(existing.until, explicit_resume_at) if existing is not None else explicit_resume_at
        level = existing.level if existing is not None else 0
        created_at = existing.created_at if (existing is not None and sent_at < existing.created_at) else now
        return RateLimitCooldown(until=until, level=level, created_at=created_at)
    if existing is not None and now - existing.until <= escalation_window:
        if sent_at <= existing.created_at or (
            existing.probe_id and existing.probe_id != request_id and sent_at < existing.until
        ):
            return RateLimitCooldown(
                until=existing.until,
                level=existing.level,
                created_at=existing.created_at,
            )
        level = min(existing.level + 1, len(steps) - 1)
        return RateLimitCooldown(
            until=now + steps[level] + safe_jitter,
            level=level,
            created_at=now,
        )
    return RateLimitCooldown(
        until=now + steps[0] + safe_jitter,
        level=0,
        created_at=now,
    )


class AdaptiveAccountPool:
    """多账号保守天花板 + AIMD 自适应缩放 + 阶梯退避 + 半开单探针状态机。

    不持有锁；调用方在既有状态锁内调用以保持原子性。
    """

    def __init__(
        self,
        *,
        per_account_ceiling: int = 2,
        backoff_steps: tuple[float, ...] = (30.0, 90.0, 300.0),
        escalation_window: float = 600.0,
        decrease_factor: float = 0.5,
        min_scale: float = 0.5,
        increase_step: float = 0.25,
        increase_interval: float = 30.0,
        probe_timeout: float = 180.0,
        jitter: Callable[[], float] | None = None,
    ) -> None:
        self.per_account_ceiling = max(1, int(per_account_ceiling))
        self.backoff_steps = tuple(backoff_steps) or (30.0,)
        self.escalation_window = float(escalation_window)
        self.decrease_factor = float(decrease_factor)
        self.min_scale = float(min_scale)
        self.increase_step = float(increase_step)
        self.increase_interval = float(increase_interval)
        self.probe_timeout = float(probe_timeout)
        self._jitter = jitter or (lambda: random.uniform(0.0, 1.0))
        self._scales: dict[str, AimdScale] = {}
        self._cooldowns: dict[str, RateLimitCooldown] = {}

    def _expire_stale_probe(self, profile: str, now: float) -> RateLimitCooldown | None:
        cd = self._cooldowns.get(profile)
        if cd is None:
            return None
        if cd.probe_id and cd.probe_until <= now:
            cd.probe_id = ""
            cd.probe_until = 0.0
        return cd

    def cooldown_until(self, profile: str, now: float | None = None) -> float:
        current = time.monotonic() if now is None else now
        cd = self._expire_stale_probe(profile, current)
        if cd is None or current >= cd.until:
            return 0.0
        return cd.until

    def is_cooling(self, profile: str, now: float | None = None) -> bool:
        return self.cooldown_until(profile, now) > 0.0

    def is_half_open(self, profile: str, now: float | None = None) -> bool:
        current = time.monotonic() if now is None else now
        cd = self._expire_stale_probe(profile, current)
        return cd is not None and current >= cd.until

    def is_probe_inflight(self, profile: str, now: float | None = None) -> bool:
        current = time.monotonic() if now is None else now
        cd = self._expire_stale_probe(profile, current)
        return cd is not None and current >= cd.until and bool(cd.probe_id)

    def scale_for(self, profile: str) -> float:
        state = self._scales.get(profile)
        return state.scale if state is not None else 1.0

    def effective_limit(
        self,
        profile: str,
        now: float | None = None,
        *,
        ceiling: int | None = None,
    ) -> int:
        """返回该账号当前有效并发上限：冷却中为 0，半开探测期为 1，其余按 AIMD 缩放。"""
        current = time.monotonic() if now is None else now
        cd = self._expire_stale_probe(profile, current)
        if cd is not None:
            if current < cd.until:
                return 0
            return 1
        cap = self.per_account_ceiling if ceiling is None else max(1, int(ceiling))
        return effective_concurrency(cap, self.scale_for(profile))

    def try_claim_probe(self, profile: str, request_id: str, now: float | None = None) -> bool:
        """冷却到期后仅放行单个探针请求；返回 True 表示已获得探针资格或无需探针。"""
        current = time.monotonic() if now is None else now
        cd = self._expire_stale_probe(profile, current)
        if cd is None:
            return True
        if current < cd.until:
            return False
        if cd.probe_id and cd.probe_id != request_id:
            return False
        cd.probe_id = request_id
        cd.probe_until = current + self.probe_timeout
        return True

    def release_probe(self, profile: str, request_id: str) -> None:
        """探针异常/取消退出未结算时回收探针位，防止账号死锁。"""
        cd = self._cooldowns.get(profile)
        if cd is not None and cd.probe_id == request_id:
            cd.probe_id = ""
            cd.probe_until = 0.0

    def record_rate_limit(
        self,
        profile: str,
        *,
        request_id: str,
        sent_at: float,
        now: float | None = None,
        explicit_resume_at: float | None = None,
    ) -> RateLimitCooldown:
        current = time.monotonic() if now is None else now
        existing = self._cooldowns.get(profile)
        cd = next_rate_limit_cooldown(
            existing,
            request_id=request_id,
            sent_at=sent_at,
            now=current,
            backoff_steps=self.backoff_steps,
            escalation_window=self.escalation_window,
            jitter=self._jitter(),
            explicit_resume_at=explicit_resume_at,
        )
        self._cooldowns[profile] = cd
        self._scales[profile] = decrease_aimd_scale(
            self._scales.get(profile),
            sent_at=sent_at,
            now=current,
            decrease_factor=self.decrease_factor,
            min_scale=self.min_scale,
        )
        return cd

    def record_success(
        self,
        profile: str,
        *,
        request_id: str = "",
        now: float | None = None,
    ) -> None:
        current = time.monotonic() if now is None else now
        cd = self._cooldowns.get(profile)
        if cd is not None and (
            (request_id and cd.probe_id == request_id)
            or current >= cd.until
        ):
            self._cooldowns.pop(profile, None)
        next_scale = increase_aimd_scale(
            self._scales.get(profile),
            now=current,
            increase_step=self.increase_step,
            increase_interval=self.increase_interval,
        )
        if next_scale is None:
            self._scales.pop(profile, None)
        else:
            self._scales[profile] = next_scale

    def clear_cooldown(self, profile: str) -> None:
        self._cooldowns.pop(profile, None)

    def reset_account(self, profile: str) -> None:
        self._cooldowns.pop(profile, None)
        self._scales.pop(profile, None)

    def clear_all(self) -> None:
        self._cooldowns.clear()
        self._scales.clear()


__all__ = [
    "AdaptiveAccountPool",
    "AimdScale",
    "RateLimitCooldown",
    "decrease_aimd_scale",
    "effective_concurrency",
    "increase_aimd_scale",
    "next_rate_limit_cooldown",
]
