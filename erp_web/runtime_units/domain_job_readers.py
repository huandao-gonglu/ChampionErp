"""领域 Job 的有界只读状态；不选择或推进 Agent 工具。"""

from __future__ import annotations
from datetime import datetime
from typing import Any, Callable, Mapping, cast
from erp_web.schemas.image_capabilities import DraftImagesPrepareResult
from erp_web.schemas.domain_jobs import (
    JobLifecycleStatus,
    JobStateActivity,
    JobStateSnapshot,
)
from erp_web.services import product_research_service

def _truncate(value: Any, limit: int) -> str:
    text = str(value or "")
    return text if len(text) <= limit else text[:limit]


def _parse_datetime(value: Any) -> datetime | None:
    """把 ISO / 本地时间字符串解析为带时区 datetime；失败返回 None。"""

    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
            try:
                parsed = datetime.strptime(text, fmt)
                break
            except ValueError:
                continue
        else:
            return None
    if parsed.tzinfo is None:
        # 无时区的持久化时间按本地时区解释。
        parsed = parsed.astimezone()
    return parsed


def _research_activities(run: Mapping[str, Any]) -> tuple[JobStateActivity, ...]:
    source_status = (
        run.get("source_status") if isinstance(run.get("source_status"), list) else []
    )
    activities: list[JobStateActivity] = []
    for item in source_status:
        if not isinstance(item, dict):
            continue
        code = str(item.get("source_id") or item.get("source") or "").strip()
        if not code:
            continue
        raw_status = str(item.get("status") or "").strip().lower()
        if raw_status in {"failed", "error"}:
            activity_status = "failed"
        else:
            activity_status = "completed"
        activities.append(
            JobStateActivity(
                code=_truncate(code, 80),
                label=_truncate(str(item.get("source") or code), 200),
                status=activity_status,
            )
        )
    return tuple(activities[:50])


class ResearchJobStatusReader:
    """把热门选品研究运行状态收敛为通用 job_id → 类型化快照。

    运行记录持久化在 SQLite（ProductResearchRunRegistry），进程重启后仍可
    读取终态；后台工具对账器只依赖这里注册的通用读取器。
    """

    def __init__(
        self,
        run_loader: Callable[[str], Mapping[str, Any] | None] | None = None,
    ) -> None:
        self._run_loader = run_loader or product_research_service.get_hot_product_run

    def read_job_state(self, job_id: str) -> JobStateSnapshot:
        run = self._run_loader(str(job_id or "").strip())
        if run is None:
            return JobStateSnapshot(
                status="failed",
                error="选品研究运行不存在或已被清理。",
            )
        status = str(run.get("status") or "").strip().lower()
        error = ""
        if status == "completed":
            lifecycle: str = "success"
        elif status == "failed":
            lifecycle = "failed"
            error = str(run.get("error") or run.get("description") or "").strip()
        else:
            lifecycle = "running"

        summary = str(
            run.get("progress_description") or run.get("description") or ""
        ).strip()
        return JobStateSnapshot(
            status=cast(JobLifecycleStatus, lifecycle),
            error=_truncate(error, 2000),
            available=True,
            summary=_truncate(summary, 500),
            updated_at=_parse_datetime(
                run.get("completed_at") or run.get("created_at")
            ),
            activities=_research_activities(run),
        )


class DraftImageJobStatusReader:
    def __init__(
        self,
        load: Callable[[str], DraftImagesPrepareResult | None],
        load_batch=None,
        *,
        load_wait_group: Callable[[str], list[str] | None] | None = None,
        load_label: Callable[[str], str] | None = None,
    ):
        self.load = load
        self.load_batch = load_batch
        self.load_wait_group = load_wait_group
        self.load_label = load_label

    def _label(self, draft_id: str) -> str:
        if self.load_label is None or not draft_id:
            return ""
        try:
            text = str(self.load_label(draft_id) or "").strip()
        except Exception:
            return ""
        if len(text) > 24:
            text = text[:23] + "…"
        return f"「{text}」" if text else ""

    def _read_group(self, batch_ids: list[str]) -> JobStateSnapshot:
        running = 0
        succeeded = 0
        failed = 0
        completed_imgs = 0
        succeeded_imgs = 0
        total_imgs = 0
        active_notes: list[str] = []
        failed_notes: list[str] = []
        failed_full_notes: list[str] = []
        done_notes: list[str] = []
        for bid in batch_ids:
            result = self.load(bid)
            if result is None:
                failed += 1
                note = f"{bid}：未找到任务"
                failed_notes.append(note)
                failed_full_notes.append(note)
                continue
            label = self._label(result.draft_id) or result.draft_id
            tagged_label = (
                f"{label}({result.draft_id})"
                if result.draft_id and result.draft_id not in label
                else label
            )
            batch = self.load_batch(bid) if self.load_batch is not None else None
            counts = batch.snapshot() if batch is not None else None
            if counts is not None:
                completed_imgs += int(counts["completed"])
                succeeded_imgs += int(counts["success"])
                total_imgs += int(counts["total"])
            elif result.planned_count:
                total_imgs += int(result.planned_count)
                if result.status == "generated":
                    succeeded_imgs += int(result.planned_count)
            if result.status == "queued":
                running += 1
                if counts is not None and len(active_notes) < 3:
                    active_notes.append(f"{label} {counts['completed']}/{counts['total']}")
                elif len(active_notes) < 3:
                    active_notes.append(f"{label} 准备中")
            elif result.status == "generated":
                succeeded += 1
                if len(done_notes) < 8:
                    done_notes.append(tagged_label)
            else:
                failed += 1
                reason = (result.message or "未完成").strip()
                progress_tag = ""
                partial_hint = ""
                if counts is not None and int(counts["total"]) > 0:
                    s_ok = int(counts["success"])
                    s_tot = int(counts["total"])
                    progress_tag = f" 成功{s_ok}/{s_tot}"
                    if s_ok > 0:
                        partial_hint = "（已有部分成功页，可部分采用或重提复用）"
                short_reason = reason[:40] + "…" if len(reason) > 40 else reason
                failed_notes.append(f"{tagged_label}{progress_tag}：{short_reason}")
                full_reason = reason[:120] + "…" if len(reason) > 120 else reason
                failed_full_notes.append(
                    f"{tagged_label}[batch={bid}]{progress_tag}：{full_reason}{partial_hint}"
                )

        total_drafts = len(batch_ids)
        if running > 0:
            img_part = f"，图片进度 {completed_imgs} / {total_imgs} 张" if total_imgs else ""
            detail_parts = []
            if active_notes:
                detail_parts.append("进行中：" + "、".join(active_notes))
            if failed_notes:
                detail_parts.append(f"已失败（{failed}）：" + "；".join(failed_notes[:2]))
            tail = ("。" + "；".join(detail_parts)) if detail_parts else "。"
            summary = f"共 {total_drafts} 份套图：已完成 {succeeded} 份、失败 {failed} 份、进行中 {running} 份{img_part}{tail}"
            return JobStateSnapshot(status="running", last_external_status="queued", summary=summary[:500])

        status: JobLifecycleStatus = "success" if failed == 0 else "failed"
        external = "generated" if failed == 0 else "failed"
        img_part = f"，图片成功 {succeeded_imgs} / {total_imgs} 张" if total_imgs else ""
        parts = [f"共 {total_drafts} 份套图已结束：成功 {succeeded} 份，失败 {failed} 份{img_part}。"]
        if done_notes:
            parts.append("已成功：" + "、".join(done_notes) + "。")
        if failed_notes:
            parts.append("失败明细：" + "；".join(failed_notes[:8]))
            if len(failed_notes) > 8:
                parts.append(f"等共 {len(failed_notes)} 份失败。")
        summary = "".join(parts)
        error = "；".join(failed_full_notes) if failed_full_notes else ""
        return JobStateSnapshot(
            status=status,
            last_external_status=external,
            summary=summary[:500],
            error=error[:2000],
        )

    def read_job_state(self, job_id: str) -> JobStateSnapshot:
        if self.load_wait_group is not None:
            group = self.load_wait_group(job_id)
            if group is not None:
                return self._read_group(group)
        result = self.load(job_id)
        if result is None:
            return JobStateSnapshot(status="failed", error="未找到套图任务。")
        status = {"queued": "running", "generated": "success"}.get(result.status, "failed")
        prefix = self._label(result.draft_id)
        summary = f"{prefix}{result.message}" if prefix and not result.message.startswith(prefix) else result.message
        error = result.message if status == "failed" else ""
        if self.load_batch is not None:
            batch = self.load_batch(job_id)
            if batch is not None:
                counts = batch.snapshot()
                if status == "running":
                    summary = f"{prefix}已处理 {counts['completed']} / {counts['total']} 张，成功 {counts['success']} 张，失败 {counts['failed']} 张。"
                elif status == "failed" and int(counts["total"]) > 0 and int(counts["success"]) > 0:
                    partial_note = (
                        f"（已成功 {counts['success']}/{counts['total']} 张，"
                        f"可调用 draft_image_set_apply(allow_partial=true) 采用或重提复用）"
                    )
                    summary = f"{summary}{partial_note}"
                    error = f"{error}{partial_note}"
        return JobStateSnapshot(status=status, last_external_status=result.status, summary=summary[:500],
                                error=error[:2000] if status == "failed" else "")
