"""主对话视频制作目标和等待组。原始素材和逐帧轨道不进入模型回执。"""
from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, field_serializer, model_validator

from erp_shared.video_contracts import DraftVideoItem, VideoReceipt, WaitVideo
from .ai_tools import JobReferenceResult
from .domain_jobs import JobStateSnapshot

DRAFT_VIDEO_JOB_TYPE = "draft_video_preparation"
_GROUP_PREFIX = "draft_video_wait_v1_"


class DraftVideosPrepareRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    items: list[DraftVideoItem] = Field(min_length=1, max_length=50, description="按草稿逐项提交，未指定的参数用制作预设。")


def _compact(items):
    return [item.model_dump(exclude_defaults=True) for item in items]


class DraftVideosPrepareResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[VideoReceipt] = Field(min_length=1, max_length=50)
    connected: bool

    _serialize = field_serializer("items")(_compact)


class DraftVideosWaitRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    items: list[WaitVideo] = Field(min_length=1, max_length=50)

    @model_validator(mode="after")
    def unique_tasks(self):
        if len({row.task_id for row in self.items}) != len(self.items):
            raise ValueError("视频等待组不可重复引用同一任务")
        return self

    def group_id(self) -> str:
        return _GROUP_PREFIX + self.model_dump_json()

    @classmethod
    def group_members(cls, job_id: str):
        if not job_id.startswith(_GROUP_PREFIX):
            raise ValueError("视频等待组无效")
        return cls.model_validate_json(job_id[len(_GROUP_PREFIX):]).items


class DraftVideosWaitResult(JobReferenceResult):
    job_id: str = Field(min_length=1, max_length=64 * 1024)


class DraftVideoSnapshot(JobStateSnapshot):
    items: list[VideoReceipt] = Field(default_factory=list, max_length=50)

    _serialize = field_serializer("items")(_compact)
