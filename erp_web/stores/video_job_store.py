"""个人空间的视频任务、步骤回执与可重开工程。事务只读写元数据。"""
from __future__ import annotations

from contextlib import contextmanager
import json
from pathlib import Path
import re
import sqlite3
import time
from uuid import uuid4

from erp_shared.video_contracts import ATTENTION_STATES, FINAL_STATES, VideoProject, fingerprint

ACTIVE_STEPS = {"normalize": "preparing", "inspect": "preparing", "audio": "preparing",
                "preview": "preparing", "ocr": "recognizing", "render": "rendering"}


def next_step(job: dict, step: str) -> None:
    job.update(step=step, ticket=uuid4().hex, status="waiting_desktop", started=False,
               connection="", lane="ocr" if step == "ocr" else "render", progress=0)
    job.pop("pending_result", None)


class VideoJobStore:
    def __init__(self, data_dir: Path):
        self.root = data_dir / "video-jobs"
        self.path = self.root / "jobs.sqlite3"

    @contextmanager
    def _connection(self, *, write=False):
        self.root.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=10)
        try:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS jobs (
                    id TEXT PRIMARY KEY, operation TEXT UNIQUE, product TEXT, draft TEXT, status TEXT,
                    lane TEXT, device TEXT, priority INTEGER, updated REAL, payload TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS video_queue ON jobs(status, lane, device, priority);
                CREATE INDEX IF NOT EXISTS video_draft ON jobs(draft, updated);
                CREATE TABLE IF NOT EXISTS projects (
                    id TEXT PRIMARY KEY, product TEXT, output TEXT, cache_key TEXT, payload TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS video_project_key ON projects(product, cache_key);
                CREATE TABLE IF NOT EXISTS cache (kind TEXT, key TEXT, payload TEXT, PRIMARY KEY(kind, key));
            """)
            if write:
                db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        finally:
            db.close()

    def directory(self, task_id: str) -> Path:
        if not re.fullmatch(r"[a-f0-9]{32}", task_id):
            raise ValueError("视频任务编号无效")
        return self.root / "files" / task_id

    @staticmethod
    def _save(db, job: dict) -> None:
        job["updated"] = time.time()
        db.execute("""INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(id) DO UPDATE SET status=excluded.status, device=excluded.device,
                updated=excluded.updated, lane=excluded.lane, payload=excluded.payload""",
            (job["task_id"], job["operation"], job["product_id"], job["draft_id"], job["status"],
             job.get("lane", ""), job.get("device", ""), job["priority"], job["updated"],
             json.dumps(job, ensure_ascii=False, allow_nan=False)))

    def create(self, job: dict) -> dict:
        with self._connection(write=True) as db:
            existing = db.execute("SELECT payload FROM jobs WHERE operation=?", (job["operation"],)).fetchone()
            if existing:
                return json.loads(existing[0])
            self._save(db, job)
        return job

    def get(self, task_id: str = "", *, operation: str = "") -> dict | None:
        if not self.path.is_file():
            return None
        with self._connection() as db:
            row = (db.execute("SELECT payload FROM jobs WHERE operation=?", (operation,)) if operation
                   else db.execute("SELECT payload FROM jobs WHERE id=?", (task_id,))).fetchone()
            return json.loads(row[0]) if row else None

    def list_jobs(self, *, draft_id="", product_id="", status="", offset=0, limit=30) -> list[dict]:
        if not self.path.is_file():
            return []
        fields = {"draft": draft_id, "product": product_id, "status": status}
        where = " AND ".join(f"{k}=?" for k, v in fields.items() if v) or "1"
        with self._connection() as db:
            return [json.loads(row[0]) for row in db.execute(
                f"SELECT payload FROM jobs WHERE {where} ORDER BY updated DESC LIMIT ? OFFSET ?",
                (*[v for v in fields.values() if v], limit, offset))]

    @contextmanager
    def edit(self, task_id: str):
        with self._connection(write=True) as db:
            row = db.execute("SELECT payload FROM jobs WHERE id=?", (task_id,)).fetchone()
            if not row:
                raise ValueError("当前账号下没有此视频任务")
            job = json.loads(row[0])
            yield job
            self._save(db, job)

    def transition(self, previous: dict, job: dict, *, join=False) -> dict:
        """文件、模型和商品操作结束后用原状态及步骤令牌提交，取消或暂停优先。"""
        with self._connection(write=True) as db:
            current = json.loads(db.execute("SELECT payload FROM jobs WHERE id=?", (job["task_id"],)).fetchone()[0])
            if (current["status"], current["ticket"]) != (previous["status"], previous["ticket"]):
                return current
            if current.get("pause_after_step") and job["status"] not in ATTENTION_STATES:
                job.update(paused_status=job["status"], status="paused")
            job.pop("pause_after_step", None)
            if join and job.get("work_key") and job["status"] in {"waiting_desktop", "translating"}:
                row = db.execute("""SELECT id FROM jobs WHERE product=? AND id!=?
                    AND status IN ('waiting_desktop','preparing','recognizing','rendering','translating','finalizing')
                    AND json_extract(payload, '$.work_key')=? ORDER BY rowid LIMIT 1""",
                    (job["product_id"], job["task_id"], job["work_key"])).fetchone()
                if row:
                    job.update(status="waiting_result", leader_id=row[0], reason="相同素材和参数正在制作，等待核对成片")
            self._save(db, job)
            return job

    def pending(self, *statuses: str, include_awaiting_apply: bool = False) -> list[dict]:
        if not self.path.is_file():
            return []
        with self._connection() as db:
            markers = ",".join("?" for _ in statuses)
            # 定期扫描只加载可能因套图采用而解锁的待选任务，跳过需要人工消歧的历史候选。
            where = f"status IN ({markers})"
            if include_awaiting_apply:
                where += " OR (status='awaiting_selection' AND json_extract(payload,'$.awaiting_apply')=1)"
            return [json.loads(row[0]) for row in db.execute(
                f"SELECT payload FROM jobs WHERE {where} ORDER BY rowid", statuses)]

    def claim(self, device: str, connection: str, lane: str, live_connections: set[str]) -> dict | None:
        if lane not in {"render", "ocr"} or not device:
            raise ValueError("本机视频通道或设备无效")
        if not self.path.exists():
            return None
        with self._connection(write=True) as db:
            # 先核对本机上次未确认的工作，任何时间都不把已领取任务改派给其他设备。
            row = db.execute("""SELECT payload FROM jobs WHERE device=? AND lane=?
                AND status IN ('preparing','recognizing','rendering') ORDER BY rowid LIMIT 1""", (device, lane)).fetchone()
            if row:
                job = json.loads(row[0])
                if job["connection"] in live_connections and job["connection"] != connection:
                    return None
            else:
                row = db.execute("""SELECT payload FROM jobs WHERE status='waiting_desktop' AND lane=?
                    AND (device='' OR device=?) ORDER BY priority, rowid LIMIT 1""", (lane, device)).fetchone()
                if not row:
                    return None
                job = json.loads(row[0])
            job.update(connection=connection, device=device, status=ACTIVE_STEPS[job["step"]])
            self._save(db, job)
            return job

    def control(self, task_id: str, action: str) -> dict:
        with self.edit(task_id) as job:
            status = job["status"]
            if status in FINAL_STATES or status == "finalizing":
                return job
            if action == "cancel":
                job.update(status="cancelled", reason="用户取消制作")
                job.pop("adoption_pending", None)
                job.pop("pause_after_step", None)
            elif action == "pause":
                if status in ACTIVE_STEPS.values() or status in {"translating", "registering"}:
                    job["pause_after_step"] = True
                elif status not in ATTENTION_STATES:
                    job.update(status="paused", paused_status=status)
            elif action == "resume":
                job.pop("pause_after_step", None)
                if status == "paused":
                    job["status"] = job.pop("paused_status")
            else:
                raise ValueError("仅支持暂停、继续或取消视频制作")
        return job

    def save_project(self, project: VideoProject, cache_key: str) -> str:
        payload = project.model_dump(mode="json")
        key = fingerprint(payload)
        with self._connection(write=True) as db:
            db.execute("INSERT OR IGNORE INTO projects VALUES(?,?,?,?,?)",
                       (key, project.product_id, project.output_id, cache_key, json.dumps(payload, ensure_ascii=False)))
        return key

    def project(self, product_id: str, *, key="", cache_key="", output_id="") -> tuple[str, dict] | None:
        if not self.path.exists():
            return None
        field, value = ("id", key) if key else ("cache_key", cache_key) if cache_key else ("output", output_id)
        if not value:
            return None
        with self._connection() as db:
            row = db.execute(f"SELECT id,payload FROM projects WHERE product=? AND {field}=? ORDER BY rowid DESC LIMIT 1",
                             (product_id, value)).fetchone()
            return (row[0], VideoProject.model_validate_json(row[1]).model_dump()) if row else None

    def cached(self, kind: str, key: str) -> dict | None:
        if not self.path.is_file():
            return None
        with self._connection() as db:
            row = db.execute("SELECT payload FROM cache WHERE kind=? AND key=?", (kind, key)).fetchone()
            return json.loads(row[0]) if row else None

    def remember(self, kind: str, key: str, value: dict) -> None:
        with self._connection(write=True) as db:
            db.execute("INSERT OR REPLACE INTO cache VALUES(?,?,?)", (kind, key, json.dumps(value, ensure_ascii=False)))
