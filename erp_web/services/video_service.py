"""当前账号空间内的 MP4 分片接收、源视频安全下载、自动标准转码及原子入库。"""
from __future__ import annotations

import hashlib
import http.client
import json
import math
import os
import re
import shutil
import socket
import ssl
import subprocess
import tempfile
import threading
import time
from fractions import Fraction
from pathlib import Path
from urllib.parse import unquote, urljoin, urlsplit

from erp_web.product_model.video_model import MAX_VIDEO_BYTES, VIDEO_AUDIO_MODES, VIDEO_ID
from erp_web.schemas.image_hosting import ImageHostingError
from erp_web.schemas.product import VideoAsset
from erp_web.services.image_hosting_config import validate_public_url
from erp_web.services.image_hosting_transport import public_addresses

CHUNK_BYTES = 5 * 1024 * 1024
_HDR_TRANSFERS = frozenset({"smpte2084", "arib-std-b67"})
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
_MAX_REDIRECTS = 3
_locks = [threading.Lock() for _ in range(32)]
_probe_slots = threading.BoundedSemaphore(2)
_transcode_slots = threading.BoundedSemaphore(2)


def video_path(root: Path, digest: str, *, poster: bool = False) -> Path:
    if not VIDEO_ID.fullmatch(digest):
        raise ValueError("视频编号无效")
    return root / digest[:2] / (digest + (".jpg" if poster else ".mp4"))


def _normalize_audio_mode(audio_mode: str | None) -> str:
    mode = str(audio_mode or "keep").strip().lower() or "keep"
    if mode not in VIDEO_AUDIO_MODES:
        raise ValueError("音频处理方式仅支持保留原声、静音或替换背景音乐")
    return mode


def _safe_mp4_filename(raw_name: str, *, audio_mode: str = "keep", bgm_name: str = "") -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', " ", Path(str(raw_name or "")).name).strip(" .")
    if cleaned.lower().endswith(".mp4"):
        stem = cleaned[:-4].strip(" .")
    else:
        stem = cleaned
    if audio_mode in {"mute", "replace_bgm"}:
        stem = re.sub(r"（(?:静音|配乐(?:-[^（）]*)?)）$", "", stem).strip(" .")
    stem = stem or "采集视频"
    if audio_mode == "mute":
        suffix = "（静音）.mp4"
    elif audio_mode == "replace_bgm":
        clean_bgm = re.sub(r'[\\/:*?"<>|\x00-\x1f（）]+', " ", str(bgm_name or "")).strip()[:40]
        suffix = f"（配乐-{clean_bgm}）.mp4" if clean_bgm else "（配乐）.mp4"
    else:
        suffix = ".mp4"
    return stem[: max(1, 240 - len(suffix))] + suffix


def _parse_fps(stream: dict) -> float:
    for key in ("avg_frame_rate", "r_frame_rate"):
        raw = str(stream.get(key) or "").strip()
        if not raw or raw in {"0/0", "0"}:
            continue
        try:
            value = float(Fraction(raw))
        except (ValueError, ZeroDivisionError):
            continue
        if math.isfinite(value) and value > 0:
            return value
    return 0.0


def _target_dimensions(width: int, height: int) -> tuple[int, int]:
    long_edge = max(width, height)
    if long_edge < 1080:
        scale = 1080.0 / long_edge
    elif long_edge > 1920:
        scale = 1920.0 / long_edge
    else:
        scale = 1.0
    tw = max(2, int(round(width * scale / 2.0)) * 2)
    th = max(2, int(round(height * scale / 2.0)) * 2)
    if max(tw, th) < 1080:
        if width >= height:
            tw = 1080
            th = max(2, int(round(height * (1080.0 / width) / 2.0)) * 2)
        else:
            th = 1080
            tw = max(2, int(round(width * (1080.0 / height) / 2.0)) * 2)
    elif max(tw, th) > 1920:
        if width >= height:
            tw = 1920
            th = max(2, int(round(height * (1920.0 / width) / 2.0)) * 2)
        else:
            th = 1920
            tw = max(2, int(round(width * (1920.0 / height) / 2.0)) * 2)
    return tw, th


def _inspect_media(path: Path) -> dict:
    # 只启用本地 MP4 解复用器，不解析外部播放列表。
    source = ["-v", "error", "-protocol_whitelist", "file", "-f", "mov", "-i", str(path)]
    try:
        with _probe_slots:
            raw = subprocess.run(
                [
                    "ffprobe",
                    *source,
                    "-show_entries",
                    "format=duration:stream=codec_type,width,height,avg_frame_rate,r_frame_rate,codec_name,color_transfer",
                    "-of",
                    "json",
                ],
                check=True,
                capture_output=True,
                timeout=20,
            )
        info = json.loads(raw.stdout)
        streams = info.get("streams") or []
        video_streams = [s for s in streams if isinstance(s, dict) and s.get("codec_type") == "video"]
        if not video_streams:
            raise ValueError("视频缺少有效画面流，请检查 MP4 文件")
        primary = video_streams[0]
        width, height = int(primary["width"]), int(primary["height"])
        if width <= 0 or height <= 0:
            raise ValueError("无法识别视频分辨率，请检查 MP4 文件")
        duration = float((info.get("format") or {}).get("duration"))
        if not (math.isfinite(duration) and 0 < duration <= 1200):
            raise ValueError("视频时长需大于 0 且不超过 20 分钟")
        fps = _parse_fps(primary)
        codec = str(primary.get("codec_name") or "").lower()
        color_transfer = str(primary.get("color_transfer") or "").lower()
        has_audio = any(isinstance(s, dict) and s.get("codec_type") == "audio" for s in streams)
        return {
            "video_stream_count": len(video_streams),
            "width": width,
            "height": height,
            "fps": fps,
            "duration": duration,
            "codec": codec,
            "color_transfer": color_transfer,
            "has_audio": has_audio,
        }
    except FileNotFoundError as exc:
        raise ValueError("视频服务缺少 FFmpeg 或 ffprobe，请联系管理员安装") from exc
    except ValueError:
        raise
    except (subprocess.SubprocessError, KeyError, TypeError, ZeroDivisionError, OverflowError, OSError) as exc:
        raise ValueError("无法读取视频，请检查 MP4 是否完整、可播放") from exc


def _is_video_compliant(info: dict, size_bytes: int) -> bool:
    return (
        info["video_stream_count"] == 1
        and info["codec"] == "h264"
        and info["color_transfer"] not in _HDR_TRANSFERS
        and 0 < min(info["width"], info["height"])
        and 1080 <= max(info["width"], info["height"]) <= 1920
        and 20 <= info["fps"] <= 30
        and 0 < size_bytes <= MAX_VIDEO_BYTES
    )


def _bgm_audio_filter(duration: float) -> str:
    fade_in = min(0.2, duration / 4.0)
    fade_out = 1.5 if duration > 2.0 else min(0.5, duration / 3.0)
    fade_out_start = max(0.0, duration - fade_out)
    return f"afade=t=in:st=0:d={fade_in:.3f},afade=t=out:st={fade_out_start:.3f}:d={fade_out:.3f}"


def _transcode_video(
    source_path: Path,
    dest_path: Path,
    info: dict,
    *,
    audio_mode: str,
    crf: int = 23,
    bgm_path: Path | None = None,
) -> None:
    input_args = ["-nostdin", "-v", "error", "-protocol_whitelist", "file", "-f", "mov", "-i", str(source_path)]
    video_compliant = _is_video_compliant(info, source_path.stat().st_size)
    if audio_mode == "replace_bgm":
        if bgm_path is None or not bgm_path.is_file():
            raise ValueError("请选择有效的背景音乐")
        bgm_inputs = ["-stream_loop", "-1", "-protocol_whitelist", "file", "-i", str(bgm_path)]
        bgm_audio_args = [
            "-map", "1:a:0",
            "-af", _bgm_audio_filter(info["duration"]),
            "-c:a", "aac", "-b:a", "128k", "-ar", "44100", "-ac", "2",
            "-t", f"{info['duration']:.3f}",
        ]
    else:
        bgm_inputs = []
        bgm_audio_args = []

    try:
        with _transcode_slots:
            if video_compliant and audio_mode == "mute" and info["has_audio"]:
                cmd = [
                    "ffmpeg",
                    *input_args,
                    "-map", "0:v:0",
                    "-c:v", "copy",
                    "-an",
                    "-movflags", "+faststart",
                    "-y", str(dest_path),
                ]
                subprocess.run(cmd, check=True, capture_output=True, timeout=120)
                return

            if video_compliant and audio_mode == "replace_bgm":
                cmd = [
                    "ffmpeg",
                    *input_args,
                    *bgm_inputs,
                    "-map", "0:v:0",
                    "-c:v", "copy",
                    *bgm_audio_args,
                    "-movflags", "+faststart",
                    "-y", str(dest_path),
                ]
                subprocess.run(cmd, check=True, capture_output=True, timeout=180)
                return

            tw, th = _target_dimensions(info["width"], info["height"])
            filters: list[str] = []
            if (tw, th) != (info["width"], info["height"]):
                filters.append(f"scale={tw}:{th}:flags=lanczos")
            if info["color_transfer"] in _HDR_TRANSFERS:
                filters.append("colorspace=all=bt709:iall=bt2020:fast=1")
            filters.append("format=yuv420p")

            fps = info["fps"]
            fps_args: list[str] = []
            if fps <= 0:
                fps_args = ["-r", "25"]
            elif fps < 20:
                fps_args = ["-r", "24"]
            elif fps > 30:
                fps_args = ["-r", "30"]

            if audio_mode == "mute":
                audio_args = ["-an"]
            elif audio_mode == "replace_bgm":
                audio_args = bgm_audio_args
            else:
                audio_args = ["-map", "0:a:0?", "-c:a", "aac", "-b:a", "128k"]
            cmd = [
                "ffmpeg",
                *input_args,
                *bgm_inputs,
                "-map", "0:v:0",
                "-vf", ",".join(filters),
                *fps_args,
                "-c:v", "libx264",
                "-pix_fmt", "yuv420p",
                "-preset", "veryfast",
                "-crf", str(crf),
                "-color_primaries", "bt709",
                "-color_trc", "bt709",
                "-colorspace", "bt709",
                *audio_args,
                "-movflags", "+faststart",
                "-y", str(dest_path),
            ]
            try:
                subprocess.run(cmd, check=True, capture_output=True, timeout=300)
            except subprocess.SubprocessError:
                if info["color_transfer"] not in _HDR_TRANSFERS:
                    raise
                # 某些非常规 HDR 流缺少输入色彩矩阵元数据，colorspace 滤镜可能报错，回退直接转 yuv420p + bt709 标签。
                fallback_filters = [f for f in filters if not f.startswith("colorspace=")]
                fallback_cmd = [
                    "ffmpeg",
                    *input_args,
                    *bgm_inputs,
                    "-map", "0:v:0",
                    "-vf", ",".join(fallback_filters),
                    *fps_args,
                    "-c:v", "libx264",
                    "-pix_fmt", "yuv420p",
                    "-preset", "veryfast",
                    "-crf", str(crf),
                    "-color_primaries", "bt709",
                    "-color_trc", "bt709",
                    "-colorspace", "bt709",
                    *audio_args,
                    "-movflags", "+faststart",
                    "-y", str(dest_path),
                ]
                subprocess.run(fallback_cmd, check=True, capture_output=True, timeout=300)
    except FileNotFoundError as exc:
        raise ValueError("视频服务缺少 FFmpeg 或 ffprobe，请联系管理员安装") from exc
    except (subprocess.SubprocessError, OSError) as exc:
        raise ValueError("视频自动转码失败，请检查 MP4 文件是否完整可播放") from exc


def probe_video(path: Path, poster: Path, filename: str, digest: str) -> VideoAsset:
    # 只启用本地 MP4 解复用器，不解析外部播放列表。
    source = ["-v", "error", "-protocol_whitelist", "file", "-f", "mov", "-i", str(path)]
    try:
        with _probe_slots:
            raw = subprocess.run(
                ["ffprobe", *source, "-select_streams", "v", "-show_entries",
                 "format=duration:stream=width,height,avg_frame_rate,codec_name,color_transfer",
                 "-of", "json"], check=True, capture_output=True, timeout=20,
            )
            info = json.loads(raw.stdout)
            if len(info.get("streams", [])) != 1:
                raise ValueError("请上传仅包含一个视频流的 MP4")
            stream = info["streams"][0]
            width, height = int(stream["width"]), int(stream["height"])
            fps = float(Fraction(stream["avg_frame_rate"]))
            duration = float(info["format"]["duration"])
            if stream["codec_name"] != "h264" or stream.get("color_transfer") in _HDR_TRANSFERS:
                raise ValueError("请上传 H.264 编码的非 HDR 视频")
            if not (0 < min(width, height) and 1080 <= max(width, height) <= 1920):
                raise ValueError("视频长边需为 1080 至 1920 像素")
            if not (20 <= fps <= 30 and math.isfinite(duration) and 0 < duration <= 1200):
                raise ValueError("视频需要 20 至 30 帧/秒，时长不超过 20 分钟")
            subprocess.run(["ffmpeg", "-nostdin", *source, "-frames:v", "1", "-vf",
                            "scale=480:480:force_original_aspect_ratio=decrease", "-y", str(poster)],
                           check=True, capture_output=True, timeout=30)
            if not poster.stat().st_size:
                raise ValueError("视频封面生成失败")
    except FileNotFoundError as exc:
        raise ValueError("视频服务缺少 FFmpeg 或 ffprobe，请联系管理员安装") from exc
    except (subprocess.SubprocessError, KeyError, ZeroDivisionError, OverflowError, OSError) as exc:
        raise ValueError("无法读取视频，请检查 MP4 是否完整、可播放") from exc
    return VideoAsset(id=digest, filename=filename, size_bytes=path.stat().st_size, width=width,
                      height=height, duration=duration, fps=fps, codec="h264")


def finalize_video_file(
    root: Path,
    source_path: Path,
    filename: str,
    *,
    audio_mode: str = "keep",
    bgm_path: Path | None = None,
    bgm_name: str = "",
) -> VideoAsset:
    """将本地 MP4 文件按 Yandex 标准自动检测/转码，生成封面并原子写入视频池存储。"""
    mode = _normalize_audio_mode(audio_mode)
    if mode == "replace_bgm" and (bgm_path is None or not bgm_path.is_file()):
        raise ValueError("请选择有效的背景音乐")
    final_name = _safe_mp4_filename(filename, audio_mode=mode, bgm_name=bgm_name)
    staging = root / ".uploads"
    staging.mkdir(parents=True, exist_ok=True)
    info = _inspect_media(source_path)
    source_size = source_path.stat().st_size

    with tempfile.TemporaryDirectory(dir=staging) as tmp:
        tmp_dir = Path(tmp)
        candidate = source_path
        need_process = not (
            _is_video_compliant(info, source_size)
            and ((mode == "keep") or (mode == "mute" and not info["has_audio"]))
        )
        if need_process:
            transcoded = tmp_dir / "normalized.mp4"
            _transcode_video(source_path, transcoded, info, audio_mode=mode, crf=23, bgm_path=bgm_path)
            if transcoded.stat().st_size > MAX_VIDEO_BYTES:
                compressed = tmp_dir / "compressed.mp4"
                _transcode_video(source_path, compressed, info, audio_mode=mode, crf=28, bgm_path=bgm_path)
                if compressed.stat().st_size > MAX_VIDEO_BYTES:
                    raise ValueError("转码后视频仍超过 100 MB 上限，请先裁剪或压缩后再导入")
                transcoded = compressed
            candidate = transcoded

        if candidate.stat().st_size > MAX_VIDEO_BYTES:
            raise ValueError("视频体积超过 100 MB 上限")

        with candidate.open("rb") as f:
            digest = hashlib.file_digest(f, "sha256").hexdigest()
        target = video_path(root, digest)
        target.parent.mkdir(parents=True, exist_ok=True)
        poster = tmp_dir / "poster.jpg"
        asset = probe_video(candidate, poster, final_name, digest)
        os.replace(poster, video_path(root, digest, poster=True))
        os.replace(candidate, target)
        return asset


class _PinnedVideoHTTPSConnection(http.client.HTTPSConnection):
    def connect(self):
        try:
            address = public_addresses(self.host, self.port)[0]
        except ImageHostingError as exc:
            raise ValueError(str(exc).replace("图片", "视频")) from None
        try:
            sock = socket.create_connection((address, self.port), self.timeout)
        except OSError as exc:
            raise ValueError("源视频服务器连接失败，请检查网络后重试") from exc
        try:
            self.sock = self._context.wrap_socket(sock, server_hostname=self.host)
        except (ssl.SSLError, OSError) as exc:
            sock.close()
            raise ValueError("源视频服务器 TLS 握手失败，请检查网络后重试") from exc
        except BaseException:
            sock.close()
            raise


def _validate_video_download_url(raw_url: str) -> str:
    url = str(raw_url or "").strip()
    if url.startswith("http://"):
        url = "https://" + url[len("http://"):]
    try:
        return validate_public_url(url, allow_query=True)
    except ImageHostingError as exc:
        raise ValueError(str(exc).replace("图片", "视频")) from None


def download_source_video(url: str, dest_path: Path, *, max_bytes: int = MAX_VIDEO_BYTES, timeout: float = 90.0) -> None:
    """安全流式下载公网 MP4 源视频到本地文件，防 SSRF 且限制体积与重定向次数。"""
    current_url = _validate_video_download_url(url)
    deadline = time.monotonic() + timeout
    headers = {
        "User-Agent": "Mozilla/5.0",
        "Accept": "video/mp4,video/*;q=0.9,*/*;q=0.5",
    }

    for hop in range(_MAX_REDIRECTS + 1):
        parsed = urlsplit(current_url)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ValueError("源视频下载超时，请稍后重试")
        connection = _PinnedVideoHTTPSConnection(
            parsed.hostname,
            parsed.port or 443,
            timeout=remaining,
            context=ssl.create_default_context(),
        )
        try:
            target = parsed.path or "/"
            if parsed.query:
                target += "?" + parsed.query
            connection.request("GET", target, headers=headers)
            response = connection.getresponse()
            if response.status in _REDIRECT_STATUSES:
                location = response.getheader("Location") or ""
                if not location or hop >= _MAX_REDIRECTS:
                    raise ValueError("源视频跳转次数过多或地址失效")
                current_url = _validate_video_download_url(urljoin(current_url, location))
                continue
            if response.status != 200:
                raise ValueError(f"源视频下载失败（HTTP {response.status}），链接可能已失效")
            content_type = (response.getheader("Content-Type") or "").split(";", 1)[0].strip().lower()
            if content_type and not (content_type.startswith("video/") or content_type == "application/octet-stream"):
                raise ValueError("源视频地址返回的不是有效的 MP4 视频文件")
            content_length = response.getheader("Content-Length")
            if content_length and content_length.isdigit() and int(content_length) > max_bytes:
                raise ValueError("源视频超过 100 MB 大小上限")

            total = 0
            header_bytes = bytearray()
            with dest_path.open("wb") as out:
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise ValueError("源视频下载超时，请稍后重试")
                    if connection.sock is not None:
                        connection.sock.settimeout(max(0.1, remaining))
                    chunk = response.read(65536)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > max_bytes:
                        raise ValueError("源视频超过 100 MB 大小上限")
                    if len(header_bytes) < 12:
                        header_bytes.extend(chunk[: 12 - len(header_bytes)])
                        if len(header_bytes) >= 8 and bytes(header_bytes[4:8]) != b"ftyp":
                            raise ValueError("源视频不是有效的 MP4 文件")
                    out.write(chunk)
            if total < 8 or bytes(header_bytes[4:8]) != b"ftyp":
                raise ValueError("源视频内容不完整或不是有效的 MP4 文件")
            return
        except ValueError:
            dest_path.unlink(missing_ok=True)
            raise
        except (OSError, http.client.HTTPException) as exc:
            dest_path.unlink(missing_ok=True)
            raise ValueError("源视频下载中断，请稍后重试") from exc
        finally:
            connection.close()


def _filename_from_source(source_url: str, title: str = "") -> str:
    clean_title = str(title or "").strip()
    if clean_title:
        return clean_title
    path_name = unquote(Path(urlsplit(source_url).path).name).strip()
    if path_name:
        return path_name
    return "采集视频.mp4"


def import_source_video(
    root: Path,
    source_url: str,
    *,
    title: str = "",
    audio_mode: str = "keep",
    bgm_path: Path | None = None,
    bgm_name: str = "",
) -> VideoAsset:
    """下载源商品视频并按标准自动转码入视频池。"""
    mode = _normalize_audio_mode(audio_mode)
    if mode == "replace_bgm" and (bgm_path is None or not bgm_path.is_file()):
        raise ValueError("请选择有效的背景音乐")
    staging = root / ".uploads"
    staging.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=staging) as tmp:
        downloaded = Path(tmp) / "source.mp4"
        download_source_video(source_url, downloaded)
        return finalize_video_file(
            root,
            downloaded,
            _filename_from_source(source_url, title),
            audio_mode=mode,
            bgm_path=bgm_path,
            bgm_name=bgm_name,
        )


def reprocess_pool_video(
    root: Path,
    source_video_id: str,
    filename: str,
    *,
    audio_mode: str,
    bgm_path: Path | None = None,
    bgm_name: str = "",
) -> VideoAsset:
    """对视频池已有视频执行静音或无损替换背景音乐，生成新文件入库而不破坏原件。"""
    mode = _normalize_audio_mode(audio_mode)
    if mode not in {"mute", "replace_bgm"}:
        raise ValueError("二次处理仅支持静音或替换背景音乐")
    if mode == "replace_bgm" and (bgm_path is None or not bgm_path.is_file()):
        raise ValueError("请选择有效的背景音乐")
    src = video_path(root, source_video_id)
    if not src.is_file():
        raise ValueError("原视频文件不存在，请刷新后重试")
    staging = root / ".uploads"
    staging.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=staging) as tmp:
        work_copy = Path(tmp) / "source.mp4"
        shutil.copy2(src, work_copy)
        return finalize_video_file(
            root,
            work_copy,
            filename,
            audio_mode=mode,
            bgm_path=bgm_path,
            bgm_name=bgm_name,
        )


def receive_chunk(
    root: Path,
    body: dict,
    chunk: bytes,
    *,
    bgm_path: Path | None = None,
    bgm_name: str = "",
) -> VideoAsset | None:
    upload_id, offset, size = body["upload_id"], body["offset"], body["size_bytes"]
    audio_mode = _normalize_audio_mode(body.get("audio_mode") or "keep")
    if audio_mode == "replace_bgm" and (bgm_path is None or not bgm_path.is_file()):
        raise ValueError("请选择有效的背景音乐")
    filename = Path(body["filename"]).name
    if not re.fullmatch(r"[0-9a-f]{32}", upload_id) or not filename.lower().endswith(".mp4") or len(filename) > 240:
        raise ValueError("上传标识或 MP4 文件名无效")
    if not 0 < size <= MAX_VIDEO_BYTES or not 0 <= offset < size or offset % CHUNK_BYTES or len(chunk) != min(CHUNK_BYTES, size - offset):
        raise ValueError("视频分片大小或位置无效")
    if offset == 0 and chunk[4:8] != b"ftyp":
        raise ValueError("请选择有效的 MP4 文件")
    staging = root / ".uploads"
    staging.mkdir(parents=True, exist_ok=True)
    identity = hashlib.sha256(json.dumps([body["product_id"], upload_id, filename, size]).encode()).hexdigest()
    path = staging / (identity + ".part")
    if offset == 0:
        for old in staging.glob("*.part"):
            try:
                if old.stat().st_mtime < time.time() - 86400:
                    old.unlink()
            except FileNotFoundError:
                pass
    with _locks[int(identity[:2], 16) % len(_locks)]:
        if offset and not path.exists():
            raise FileNotFoundError("分片已过期或最后一片已被接收")
        with path.open("a+b") as f:
            if f.tell() == offset:
                f.write(chunk)
            elif f.tell() >= offset + len(chunk):
                f.seek(offset)
                if f.read(len(chunk)) != chunk:
                    raise ValueError("分片内容不一致，请重新上传")
            else:
                raise ValueError("视频分片不连续，请重新上传")
        if offset + len(chunk) < size:
            return None
        try:
            return finalize_video_file(root, path, filename, audio_mode=audio_mode, bgm_path=bgm_path, bgm_name=bgm_name)
        finally:
            path.unlink(missing_ok=True)
