"""真实 HTTP 连接、独立本机进程和业务文件回传。"""
from http.server import ThreadingHTTPServer
from uuid import uuid4
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from threading import Thread
import time
from urllib.parse import quote

import pytest
import requests

from erp_web.context import get_context
from erp_web.facades import desktop_facade
from erp_web.http_handler import Handler
from erp_web.services.desktop_connection_service import bind_desktop_connection
from erp_web.services.video_inputs import new_job
from erp_web.services.video_projects import receipt
from erp_web.services.video_service import video_path
from erp_web.stores.video_job_store import VideoJobStore
from tests.account_test_utils import authenticated_headers

ROOT = Path(__file__).resolve().parents[1]
DRIVER = """
const path = require('node:path')
const {startRuntime} = require('./front/desktop/runtime.cjs')
const {connectDesktop} = require('./front/desktop/connection.cjs')
const lines = require('node:readline').createInterface({input: process.stdin})
lines.once('line', async line => {
  const {baseUrl, headers, root, executable, args} = JSON.parse(line)
  const runtime = startRuntime(executable, root, {cwd: process.cwd(), args})
  await runtime.started
  const connection = await connectDesktop(baseUrl, runtime, {
    session: {headers: () => headers}, localApi: {token: '2'.repeat(64)},
    video: {root: path.join(root, 'video'), idleMs: 100},
  })
  console.log('ready')
  lines.once('line', async () => {
    await connection.stop()
    await runtime.stop()
    lines.close()
  })
})
"""


def start_client(base, headers, directory, *, resources=None):
    config = {"baseUrl": base, "headers": headers, "token": uuid4().hex * 2}
    if resources:
        electron = ROOT / "front/node_modules/electron"
        binary = electron / "dist" / (electron / "path.txt").read_text().strip()
        command = [str(binary), "scripts/verify_packaged_video.cjs",
                   str(Path(resources).resolve()), str(directory.resolve())]
    else:
        command = ["node", "-e", DRIVER]
        packaged = os.environ.get("ERP_TEST_VIDEO_RUNTIME")
        config.update(root=str(directory.resolve()), executable=packaged or sys.executable,
                      args=[] if packaged else ["-m", "desktop_runtime"])
    env = {k: v for k, v in os.environ.items() if k != "ELECTRON_RUN_AS_NODE"}
    if resources and sys.platform == "darwin":
        env["PATH"] = "/usr/bin:/bin"
    client = subprocess.Popen(command, cwd=ROOT, env=env, text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    client.stdin.write(json.dumps(config) + "\n")
    client.stdin.flush()
    return client


@pytest.mark.skipif(not all(shutil.which(name) for name in ("node", "ffmpeg", "ffprobe")), reason="需要桌面开发工具")
def test_offline_web_upload_real_desktop_and_no_server_computation(tmp_path, monkeypatch):
    from tests.test_product_videos import seed

    ctx = get_context()
    seed(ctx)
    sample = tmp_path / "sample.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=512x384:r=25",
                    "-f", "lavfi", "-i", "sine=frequency=300", "-t", "0.8", "-c:v", "libx264",
                    "-c:a", "aac", str(sample)], check=True)
    real = subprocess.Popen

    def guarded(args, *rest, **kwargs):
        assert Path(args[0]).name not in {"ffmpeg", "ffprobe"}, "业务端禁止启动视频程序"
        return real(args, *rest, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", guarded)
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    headers = authenticated_headers(server)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"
    client = None
    try:
        def pool_state(**params):
            reply = requests.get(base + "/api/business-queries/video.tasks", headers=headers,
                                 params={"product_id": "video-test", "offset": 10, **params}, timeout=10)
            assert reply.status_code == 200, reply.text
            return reply.json()

        initial_pool = pool_state()
        response = requests.post(base + "/api/video-pool/upload", data=sample.read_bytes(), timeout=10, headers={
            **headers, "Content-Type": "video/mp4", "X-Video-Filename": quote("短片.mp4"),
            "X-Video-Product-Id": "video-test", "X-Video-Upload-Id": "d"*32, "X-Video-Offset": "0",
            "X-Video-Size-Bytes": str(sample.stat().st_size), "X-Video-Audio-Mode": "mute",
        })
        assert response.status_code == 200, response.text
        initial = response.json()
        assert initial["task"]["status"] == "waiting_desktop" and "video_id" not in initial
        client = start_client(base, headers, tmp_path / "desktop", resources=os.environ.get("ERP_TEST_VIDEO_RESOURCES"))
        assert client.stdout.readline().strip() == "ready"
        store = VideoJobStore(ctx.paths.data_dir)
        deadline = time.monotonic() + 18
        while time.monotonic() < deadline:
            job = store.get(initial["task_id"])
            if job["status"] in ("completed", "failed", "unknown"):
                break
            time.sleep(0.1)
        assert job["status"] == "completed", job
        assert [row["step"] for row in job["steps"]] == ["normalize", "render"]
        assert not job["steps"][-1]["quality"]["has_audio"]
        assert video_path(ctx.paths.data_dir / "videos", job["video_id"]).exists()
        pool = ctx.products.find_indexed_product("video-test")["source"]["video_pool"]
        assert [entry["kind"] for entry in pool] == ["original", "derived"]
        assert pool[-1]["source_id"] == pool[0]["id"]
        # 即使页面在查看历史任务，也要同步已在另一页完成的上传。
        update = pool_state(pool_revision=initial_pool["pool_revision"])
        assert not update["items"] and update["pool_update"]["video_pool"] == pool
        assert "pool_update" not in pool_state(pool_revision=update["pool_revision"])
    finally:
        if client and client.poll() is None:
            try:
                client.communicate("stop\n", timeout=6)
            except subprocess.TimeoutExpired:
                client.kill()
                client.wait()
        server.shutdown()
        server.server_close()
        thread.join(2)


def test_claim_pinned_across_restart_and_unknown_never_replays():
    ctx = get_context()
    store = VideoJobStore(ctx.paths.data_dir)
    task = store.create(new_job(ctx, product_id="ice", preset="upload"))
    broker = ctx.desktop_connections
    first = broker.connect(api_device_token="a"*64)["connection_id"]
    second = broker.connect(api_device_token="b"*64)["connection_id"]
    target = {k: task[k] for k in ("task_id", "ticket")}
    with bind_desktop_connection(first):
        assert not desktop_facade.video_claim({"lane": "render"})["task"]["recover"]
        assert desktop_facade.video_progress({**target, "start": True})["active"]
    assert receipt(store.get(task["task_id"]), online=broker.video_devices())["status"] == "preparing"
    broker.connections[first].touched -= broker.LEASE_SECONDS + 1
    offline = receipt(store.get(task["task_id"]), online=broker.video_devices())
    assert offline["status"] == "waiting_desktop" and "原设备" in offline["reason"]
    assert broker.has_video_device()
    with bind_desktop_connection(second):
        assert desktop_facade.video_claim({"lane": "render"})["task"] is None
        with pytest.raises(ValueError):
            desktop_facade.video_read({**target, "name": "input", "offset": 0})
    original = broker.connect(api_device_token="a"*64)["connection_id"]
    with bind_desktop_connection(original):
        assert desktop_facade.video_claim({"lane": "render"})["task"]["recover"]
        assert desktop_facade.video_report({**target, "ok": False, "outcome_unknown": True})["accepted"]
        assert desktop_facade.video_claim({"lane": "render"})["task"] is None
        assert not desktop_facade.video_report({**target, "ok": True, "result": {}})["accepted"]
    assert VideoJobStore(ctx.paths.data_dir).get(task["task_id"])["status"] == "unknown"
