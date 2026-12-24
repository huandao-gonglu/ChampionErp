"""商品和草稿 ZIP 共用的视频处理。只信任包内校验过的内容，不使用来源账号的路径。"""
import hashlib
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from erp_web.product_model.video_model import MAX_VIDEO_BYTES, VIDEO_ID, references_video, validate_video_bindings
from erp_web.schemas.requests import RequestValidationError
from erp_web.services.video_service import video_path
from erp_web.services.video_jobs import inspect_archive_video


def export_video_paths(source: dict, app_dir: Path, paths: dict[str, Path], total: list[int],
                       limit: int, *, drafts: list[dict] | None = None) -> None:
    pool = source.get("video_pool", [])
    if drafts is not None:
        pool = [item for item in pool if any(references_video(draft, item["id"]) for draft in drafts)]
        source["video_pool"] = pool
        for draft in drafts:
            validate_video_bindings({"source": source}, draft)
    for item in pool:
        digest = item["id"]
        key = digest + ".mp4"
        if key in paths:
            continue
        path = video_path(app_dir / "data" / "videos", digest)
        if not path.is_file() or path.stat().st_size != item.get("size_bytes"):
            raise RequestValidationError("视频文件缺失或已变化，请重新上传")
        with path.open("rb") as source_file:
            if hashlib.file_digest(source_file, "sha256").hexdigest() != digest:
                raise RequestValidationError("视频内容已变化，请重新上传")
        total[0] += item["size_bytes"]
        if total[0] > limit:
            raise RequestValidationError("导出素材总大小超过限制，请分批导出")
        paths[key] = path


def check_archive_videos(products: list[dict], zf: ZipFile, total: list[int], limit: int) -> dict:
    """先验证全部文件和元数据，全部通过后才允许落盘。"""
    checked = {}
    for product in products:
        source = product.get("source")
        pool = source.get("video_pool", []) if isinstance(source, dict) else []
        if not isinstance(pool, list):
            raise RequestValidationError("导入包中的视频列表无效")
        seen = set()
        for item in pool:
            digest = item.get("id") if isinstance(item, dict) else None
            if not isinstance(digest, str) or not VIDEO_ID.fullmatch(digest):
                raise RequestValidationError("导入包中的视频编号无效")
            if digest in seen:
                raise RequestValidationError("导入包中的视频编号重复")
            seen.add(digest)
            if digest in checked:
                continue
            try:
                info = zf.getinfo(f"assets/{digest}.mp4")
            except KeyError:
                raise RequestValidationError("导入包缺少引用的视频文件") from None
            total[0] += info.file_size
            if not 0 < info.file_size <= MAX_VIDEO_BYTES or total[0] > limit:
                raise RequestValidationError("导入视频或素材总大小超出限制")
            raw = zf.read(info)
            if hashlib.sha256(raw).hexdigest() != digest or raw[4:8] != b"ftyp":
                raise RequestValidationError("视频文件和内容摘要不一致")
            with TemporaryDirectory() as tmp:
                path, poster = Path(tmp) / "video.mp4", Path(tmp) / "poster.jpg"
                path.write_bytes(raw)
                try:
                    asset = inspect_archive_video(path, poster, Path(str(item.get("filename") or "视频.mp4")).name[:240])
                except ValueError as exc:
                    raise RequestValidationError(str(exc)) from exc
                checked[digest] = (asset, raw, poster.read_bytes())
    return checked


def restored_video_asset(base_asset: dict, raw_item: dict, source: dict | None) -> dict:
    """基于探测结果构造入库元数据，仅当来源链接仍属于当前商品源视频时保留关联。"""
    asset = dict(base_asset)
    if raw_item.get("kind") in {"original", "derived"}:
        asset["kind"] = raw_item["kind"]
    raw_url = str(raw_item.get("source_url") or "").strip() if isinstance(raw_item, dict) else ""
    if raw_url and isinstance(source, dict):
        known = {
            str(entry.get("url") or "").strip()
            for entry in (source.get("source_videos") or [])
            if isinstance(entry, dict)
        }
        if raw_url in known:
            asset["source_url"] = raw_url
    return asset


def restore_archive_videos(app_dir: Path, checked: dict) -> None:
    if not checked:
        return
    root = app_dir / "data" / "videos"
    root.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=root) as tmp:
        for digest, (_, raw, poster) in checked.items():
            for content, is_poster in ((raw, False), (poster, True)):
                dest = video_path(root, digest, poster=is_poster)
                dest.parent.mkdir(exist_ok=True)
                temp = Path(tmp) / dest.name
                temp.write_bytes(content)
                os.replace(temp, dest)
