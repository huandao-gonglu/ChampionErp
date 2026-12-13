"""仅对已批准的 Yandex 视频引用执行交付，保持逐 SKU 指纹和审批原文不变。"""
from copy import deepcopy

from erp_web.context import get_context
from erp_web.marketplaces.publisher import PublishAdapterError
from erp_web.product_model.video_model import PENDING_VIDEO
from erp_web.services.image_hosting_config import config_version
from erp_web.services.s3_image_storage import S3ImageStorage
from erp_web.services.video_service import video_path


def _offers(payload: dict):
    if payload.get("kind") == "sku_group":
        for row in payload["items"]:
            yield row["payload"]["catalog"]["offer"]
    else:
        yield payload.get("catalog", {}).get("offer", {})


def materialize_yandex_videos(payload: dict, product: dict) -> dict:
    pending = dict.fromkeys(ref for offer in _offers(payload) for ref in offer.get("videos", [])
                            if ref.startswith(PENDING_VIDEO))
    if not pending:
        return payload
    pool = {asset["id"] for asset in product.get("source", {}).get("video_pool", [])}
    try:
        context = get_context()
        root = context.paths.data_dir / "videos"
        profile = context.image_delivery.current_profile()
        storage = S3ImageStorage(profile)
        urls = {}
        for ref in pending:
            digest = ref[len(PENDING_VIDEO):]
            if digest not in pool:
                raise ValueError("已确认的视频不属于当前商品")
            urls[ref] = storage.deliver_video(video_path(root, digest), digest)
        if config_version(context.image_delivery.current_profile()) != config_version(profile):
            raise ValueError("视频上传过程中托管配置已更改，请重新确认")
    except Exception as exc:
        message = str(exc) if isinstance(exc, ValueError) else "视频交付失败，请检查本地文件和 S3 托管配置"
        raise PublishAdapterError("VIDEO_DELIVERY_FAILED", message, retryable=False) from exc
    outgoing = deepcopy(payload)
    for offer in _offers(outgoing):
        if "videos" in offer:
            offer["videos"] = [urls.get(ref, ref) for ref in offer["videos"]]
    return outgoing
