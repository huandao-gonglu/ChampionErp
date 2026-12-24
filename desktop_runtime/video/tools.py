"""媒体二进制只从安装包或开发环境定位。取消时终止当前子进程。"""
from pathlib import Path
import shutil
import subprocess
import sys
import time

from desktop_runtime.operation import check_cancellation, remaining_seconds


def asset_path(*parts: str) -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys._MEIPASS, "video-assets", *parts)
    return Path(__file__).resolve().parents[2].joinpath("erp_web", "assets", *parts)


def binary(name: str) -> str:
    if name not in ("ffmpeg", "ffprobe"):
        raise ValueError("未知的本机媒体程序")
    if getattr(sys, "frozen", False):
        path = Path(sys._MEIPASS, "video-bin", name + (".exe" if sys.platform == "win32" else ""))
        if not path.is_file():
            raise FileNotFoundError("安装包缺少视频组件，请重新安装桌面客户端")
        return str(path)
    return shutil.which(name) or name


def run_media(args: list[str], *, timeout: float, check: bool = True,
              capture_output: bool = True) -> subprocess.CompletedProcess:
    command = [binary(args[0]), *args[1:]]
    deadline = time.monotonic() + remaining_seconds(timeout)
    output = subprocess.PIPE if capture_output else subprocess.DEVNULL
    with subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=output, stderr=output) as process:
        try:
            while True:
                check_cancellation()
                left = deadline - time.monotonic()
                if left <= 0:
                    raise subprocess.TimeoutExpired(command, timeout)
                try:
                    out, error = process.communicate(timeout=min(0.25, left))
                    break
                except subprocess.TimeoutExpired:
                    continue
        except BaseException:
            process.kill()
            process.communicate()
            raise
        result = subprocess.CompletedProcess(command, process.returncode, out, error)
        if check:
            result.check_returncode()
        return result
