"""服务端口与资产文件 URL 的纯基础工具。"""
from __future__ import annotations

import urllib.parse
from pathlib import Path


def file_url(path: Path, *, variant: str = "", v: str = "") -> str:
    params: list[tuple[str, str]] = [("path", str(path))]
    if variant:
        params.append(("variant", variant))
    if v:
        params.append(("v", v))
    encoded = "&".join(
        f"{key}={urllib.parse.quote(value, safe='')}"
        for key, value in params
    )
    return f"/file?{encoded}"


__all__ = ["file_url"]
