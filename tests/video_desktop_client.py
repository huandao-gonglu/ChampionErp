"""隔离测试用本机端。真实领取、分片和执行引擎，网络边界另由 HTTP 集成用例覆盖。"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import copy_context
from pathlib import Path
from threading import Event, Thread
from uuid import uuid4

from desktop_runtime.config import LocalConfig
from desktop_runtime.dispatcher import dispatch
from erp_shared.video_contracts import CHUNK_BYTES
from erp_web.facades import desktop_facade
from erp_web.services.desktop_connection_service import bind_desktop_connection


def execute_task(config: LocalConfig, task: dict, *, ocr=None, before_report=None):
    params = task["params"]
    target = {k: params[k] for k in ("task_id", "ticket")}
    params["scope"] = "a" * 64
    folder = config.directory / "video" / params["scope"] / target["task_id"] / target["ticket"]
    folder.mkdir(parents=True, exist_ok=True)
    for item in params["inputs"]:
        with (folder / item["name"]).open("wb") as out:
            for offset in range(0, item["size"], CHUNK_BYTES):
                out.write(desktop_facade.video_read({**target, "name": item["name"], "offset": offset}))
    assert not task["recover"]
    assert desktop_facade.video_progress({**target, "start": True})["active"]
    try:
        result = ocr(folder, params) if task["operation"] == "video.ocr" else dispatch(config, task["operation"], params)
    except Exception as exc:
        desktop_facade.video_report({**target, "ok": False, "error": str(exc)})
        raise
    for item in result["files"]:
        with (folder / item["name"]).open("rb") as stream:
            for offset in range(0, item["size"], CHUNK_BYTES):
                body = {**target, "name": item["name"], "offset": offset, "size": item["size"],
                        "chunk": stream.read(CHUNK_BYTES)}
                assert desktop_facade.video_write(body)["offset"] == offset + len(body["chunk"])
    report = {**target, "ok": True, "result": result}
    if before_report:
        before_report(report)
    return desktop_facade.video_report(report)


@contextmanager
def connected_video_client(ctx, root: Path, *, ocr=None, before_report=None):
    key = ctx.desktop_connections.connect(api_device_token=uuid4().hex * 2)["connection_id"]
    config = LocalConfig(root.resolve())
    stopped = Event()
    calls, errors = [], []

    def run():
        with bind_desktop_connection(key):
            try:
                while not stopped.wait(0.02):
                    for lane in ("render", "ocr"):
                        task = desktop_facade.video_claim({"lane": lane})["task"]
                        if task:
                            calls.append(task["operation"])
                            execute_task(config, task, ocr=ocr, before_report=before_report)
            except BaseException as exc:
                errors.append(exc)
    thread = Thread(target=copy_context().run, args=(run,), daemon=True)
    thread.start()
    try:
        yield calls
    finally:
        stopped.set()
        thread.join(timeout=10)
        ctx.desktop_connections.disconnect(key)
        if errors:
            raise errors[0]
