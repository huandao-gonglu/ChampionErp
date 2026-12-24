"""仅在本机解码并规范化上传音轨。"""
import json
import math
from pathlib import Path
import subprocess
import threading
from .tools import run_media

MIN_BGM_DURATION = 1.0
MAX_BGM_DURATION = 600.0
_audio_slots = threading.BoundedSemaphore(1)


def normalize_audio(src_path: Path, dest_mp3: Path) -> float:
    try:
        with _audio_slots:
            raw = run_media(
                [
                    "ffprobe",
                    "-v", "error",
                    "-protocol_whitelist", "file",
                    "-format_whitelist", "mp3,mov,wav,flac,aac,ogg",
                    "-i", str(src_path),
                    "-select_streams", "a",
                    "-show_entries", "format=duration:stream=codec_type",
                    "-of", "json",
                ],
                check=True,
                capture_output=True,
                timeout=20,
            )
            info = json.loads(raw.stdout)
            streams = [s for s in (info.get("streams") or []) if isinstance(s, dict) and s.get("codec_type") == "audio"]
            if not streams:
                raise ValueError("未检测到有效音频流，请上传有效的音频文件")
            duration = float((info.get("format") or {}).get("duration"))
            if not (math.isfinite(duration) and MIN_BGM_DURATION <= duration <= MAX_BGM_DURATION):
                raise ValueError("背景音乐时长需为 1 秒至 10 分钟")
            run_media(
                [
                    "ffmpeg",
                    "-nostdin",
                    "-v", "error",
                    "-protocol_whitelist", "file",
                    "-format_whitelist", "mp3,mov,wav,flac,aac,ogg",
                    "-i", str(src_path),
                    "-vn",
                    "-map", "0:a:0",
                    "-c:a", "libmp3lame",
                    "-b:a", "128k",
                    "-ar", "44100",
                    "-ac", "2",
                    "-y", str(dest_mp3),
                ],
                check=True,
                capture_output=True,
                timeout=120,
            )
            out_probe = run_media(
                [
                    "ffprobe",
                    "-v", "error",
                    "-protocol_whitelist", "file",
                    "-i", str(dest_mp3),
                    "-show_entries", "format=duration",
                    "-of", "json",
                ],
                check=True,
                capture_output=True,
                timeout=20,
            )
            out_duration = float((json.loads(out_probe.stdout).get("format") or {}).get("duration"))
            if not (math.isfinite(out_duration) and MIN_BGM_DURATION <= out_duration <= MAX_BGM_DURATION):
                raise ValueError("背景音乐转码后时长异常，请检查音频文件")
            return round(out_duration, 2)
    except FileNotFoundError as exc:
        raise ValueError("本机音频组件缺失，请重新安装桌面客户端") from exc
    except ValueError:
        raise
    except (subprocess.SubprocessError, KeyError, TypeError, ValueError, OSError) as exc:
        raise ValueError("无法读取音频文件，请上传完整的 MP3 / M4A / WAV / AAC / OGG 音频") from exc
