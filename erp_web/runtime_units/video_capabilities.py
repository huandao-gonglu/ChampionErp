"""主对话只提交制作目标或等待已有任务。没有逐帧控制或服务器媒体执行入口。"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated

from erp_web.context import AppContext
from erp_web.schemas.ai_trace import AiExecutionContext
from erp_web.schemas.video_capabilities import (
    DRAFT_VIDEO_JOB_TYPE, DraftVideosPrepareRequest, DraftVideosPrepareResult,
    DraftVideosWaitRequest, DraftVideosWaitResult,
)
from erp_web.services.ai_tool_declaration import Injected, ai_tool
from erp_web.services.capability_errors import BusinessCapabilityError
from erp_web.services.draft_video_jobs import prepare_videos
from erp_web.stores.video_job_store import VideoJobStore


@dataclass(frozen=True)
class VideoCapabilityScope:
    context: AppContext
    translate: Callable


@ai_tool(
    name="draft_videos_prepare", permission="draft.write", side_effect="write", approval_required=False,
    idempotency="required", idempotency_keys=("operation_key",), recovery_policy="idempotent",
    description=(
        "用 items 数组一次登记全批，如 items=[{draft_id,bgm_id}]。用 business_data_read 读 video.bgm_library 一次取得内置曲目 id、name、source，按商品选曲。"
        "preset=auto 优先主片去中文字幕、智能补齐并换配乐，无源片用图集。clean 去字幕。translate 明确翻译时用，未指定换曲默认保留原声。"
        "music_only 只处理音轨，只有明确要求直接用原片才传 original，普通做视频用 auto，slideshow 用有序 image_ids 或等待本草稿 image_batch_id。"
        "只去字幕保留原声传 audio_mode=keep。指定源片传 source_ref。非 Yandex 或仅制作素材传 adopt=false，只入商品池。明确重做才传 remake=true。"
        "普通制作先登记，勿提前用通用识图挑图。awaiting_selection 由你继续选材。product_image_read 传 product_id、draft_id、task_id，图集用 mode=locate，源片用 video_preview 加候选引用。"
        "图集默认不填 question，按推荐播放顺序选图。优先用有吸引力且主体清晰的使用场景开场，接商品全貌，先放操作或拆装细节，再放差异明显的款式，避免连放白底全貌。"
        "场景中的搭配设备和道具可入镜，不暗示随附。无合适场景用全貌开场。只从本次识图去重后的画面选取，优先4～6张，1～3张也直接做。"
        "排除误导规格、件数和不实宣传。可保留不影响辨认的淡水印并告知用户。"
        "可保留主体时自行用 image_crops 取景，如裁去顶部两成传 [{image_id,x:0,y:0.2,w:1,h:0.8}]，不改原图。"
        "仅补交原 task_id、draft_id 与 image_ids、可选 image_crops 或 source_ref，不改其他参数。源片确实无关才转图集，缺页不混旧图。"
        "有可用画面就继续，不要求用户选图或凑数。仅无法避开事实冲突或确无可用素材时问。登记后继续独立工作，最后一次 draft_videos_wait。"
    ),
)
def draft_videos_prepare(
    request: DraftVideosPrepareRequest,
    scope: Annotated[VideoCapabilityScope, Injected()],
    execution: Annotated[AiExecutionContext, Injected()],
) -> DraftVideosPrepareResult:
    context = scope.context
    key = str(execution.idempotency_context.get("operation_key") or "")
    if not key:
        raise BusinessCapabilityError("VIDEO_OPERATION_MISSING", "缺少本次视频操作标识")
    rows = prepare_videos(context, request.items, operation_key=key, translate=scope.translate)
    return DraftVideosPrepareResult(items=rows, connected=context.desktop_connections.has_video_device())


@ai_tool(
    name="draft_videos_wait", permission="draft.read", execution_mode="persistent_job", recovery_policy="retry_safe",
    description=(
        "文案、属性和核价等独立工作完成后，一次用 items 传入所有已登记的 draft_id 与 task_id。"
        "只读等待现有视频任务，按提交顺序核对制作、质检与实际采用结果。不轮询，不重新制作。"
    ),
)
def draft_videos_wait(
    request: DraftVideosWaitRequest,
    scope: Annotated[VideoCapabilityScope, Injected()],
) -> DraftVideosWaitResult:
    store = VideoJobStore(scope.context.paths.data_dir)
    for item in request.items:
        job = store.get(item.task_id)
        if not job or job["draft_id"] != item.draft_id:
            raise BusinessCapabilityError("VIDEO_JOB_NOT_FOUND", f"未找到属于草稿 {item.draft_id} 的视频任务")
    return DraftVideosWaitResult(job_id=request.group_id(), job_type=DRAFT_VIDEO_JOB_TYPE,
                                 summary=f"等待核对 {len(request.items)} 项视频制作与采用结果")


VIDEO_AI_CAPABILITIES = (draft_videos_prepare, draft_videos_wait)
