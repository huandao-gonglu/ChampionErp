"""独立账号库；业务数据继续由各用户空间内的领域 Store 持有。"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
from pathlib import Path
import secrets
import sqlite3
import time
from uuid import uuid4

from erp_web.schemas.accounts import AccountError, AccountSession, SESSION_SECONDS


class AccountStore:
    def __init__(self, path: Path):
        self.path = Path(path)
        self._session_revocation_epoch = 0
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connection() as db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version not in {0, 1, 2}:
                raise RuntimeError("账号数据库版本不受支持，请使用匹配的程序版本。")
            db.executescript("""
                PRAGMA journal_mode=WAL;
                BEGIN IMMEDIATE;
                CREATE TABLE IF NOT EXISTS users (
                    id TEXT PRIMARY KEY, email TEXT NOT NULL UNIQUE,
                    display_name TEXT NOT NULL, password_hash TEXT NOT NULL,
                    role TEXT NOT NULL CHECK(role IN ('admin','user')),
                    status TEXT NOT NULL CHECK(status IN ('enabled','disabled')),
                    workspace TEXT NOT NULL UNIQUE,
                    created_at REAL NOT NULL, updated_at REAL NOT NULL
                );
                CREATE UNIQUE INDEX IF NOT EXISTS initial_admin ON users(role) WHERE role='admin';
                CREATE TABLE IF NOT EXISTS registration_codes (
                    email TEXT PRIMARY KEY, digest TEXT NOT NULL, sent_at REAL NOT NULL, attempts INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS sessions (
                    token_hash TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id),
                    csrf_token TEXT NOT NULL, created_at REAL NOT NULL, expires_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS sessions_user ON sessions(user_id);
                CREATE TABLE IF NOT EXISTS newapi_tickets (
                    ticket_hash TEXT PRIMARY KEY, flow_id TEXT NOT NULL UNIQUE,
                    challenge TEXT NOT NULL, target TEXT NOT NULL,
                    session_hash TEXT NOT NULL REFERENCES sessions(token_hash) ON DELETE CASCADE,
                    expires_at REAL NOT NULL, reauthenticated INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS newapi_sync (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT NOT NULL,
                    session_ref TEXT NOT NULL, action TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS admin_events (
                    id INTEGER PRIMARY KEY, created_at REAL NOT NULL, action TEXT NOT NULL,
                    actor_id TEXT NOT NULL, actor_name TEXT NOT NULL, actor_email TEXT NOT NULL,
                    target_id TEXT, target_name TEXT, target_email TEXT, detail TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS admin_events_time ON admin_events(created_at DESC, id DESC);
            """)
            if db.execute("PRAGMA user_version").fetchone()[0] < 2:
                db.execute("ALTER TABLE users ADD COLUMN last_login_at REAL")
                db.execute("ALTER TABLE sessions ADD COLUMN device TEXT NOT NULL DEFAULT '未知设备'")
                db.execute("UPDATE users SET last_login_at=(SELECT MAX(created_at) FROM sessions WHERE user_id=users.id)")
                db.execute("PRAGMA user_version=2")
        self.path.chmod(0o600)

    @contextmanager
    def _connection(self):
        db = sqlite3.connect(self.path, timeout=15)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        try:
            with db:
                yield db
        finally:
            db.close()

    def admin(self):
        with self._connection() as db:
            row = db.execute("SELECT * FROM users WHERE role='admin'").fetchone()
            return dict(row) if row else None

    def users(self):
        with self._connection() as db:
            return [dict(row) for row in db.execute("SELECT * FROM users ORDER BY created_at,id")]

    @staticmethod
    def _event(db, actor_id, action, target_id=None, detail=""):
        # 姓名和邮箱按操作发生时快照，详情只接收业务层挑选的可公开结果。
        db.execute("""
            INSERT INTO admin_events(created_at,action,actor_id,actor_name,actor_email,
                                     target_id,target_name,target_email,detail)
            SELECT ?,?,a.id,a.display_name,a.email,t.id,t.display_name,t.email,?
            FROM users a LEFT JOIN users t ON t.id=? WHERE a.id=? AND a.role='admin'
        """, (time.time(), action, detail, target_id, actor_id))

    def record_admin_event(self, actor_id, action, target_id=None, detail=""):
        with self._connection() as db:
            self._event(db, actor_id, action, target_id, detail)

    def admin_events(self, *, actor, target, action, start, end, page, limit):
        conditions = []
        args = []
        for column, value in (("actor", actor), ("target", target)):
            if value:
                conditions.append(f"(instr(lower({column}_name), lower(?)) OR instr({column}_email, lower(?)) OR {column}_id=?)")
                args.extend([value] * 3)
        for predicate, value in (("action=?", action), ("created_at>=?", start), ("created_at<?", end)):
            if value is not None and value != "":
                conditions.append(predicate)
                args.append(value)
        where = " WHERE " + " AND ".join(conditions) if conditions else ""
        with self._connection() as db:
            db.execute("BEGIN")
            total = db.execute("SELECT COUNT(*) FROM admin_events" + where, args).fetchone()[0]
            rows = db.execute("SELECT * FROM admin_events" + where +
                              " ORDER BY created_at DESC,id DESC LIMIT ? OFFSET ?", (*args, limit, (page - 1) * limit))
            return {"items": [dict(row) for row in rows], "total": total, "page": page, "limit": limit}

    def rename(self, user_id, name, *, actor_id=None):
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT display_name,role FROM users WHERE id=?", (user_id,)).fetchone()
            if not row or (actor_id and row["role"] != "user"):
                raise AccountError("无法修改该账号的名称。", status_code=403, error_code="FORBIDDEN")
            if row["display_name"] != name:
                db.execute("UPDATE users SET display_name=?,updated_at=? WHERE id=?", (name, time.time(), user_id))
                if actor_id:
                    self._event(db, actor_id, "rename", user_id, f"{row['display_name']} → {name}")
            return dict(db.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone())

    def devices(self, session):
        with self._connection() as db:
            rows = db.execute("SELECT device,created_at,token_hash=? AS is_current FROM sessions "
                              "WHERE user_id=? AND expires_at>? ORDER BY is_current DESC,created_at DESC",
                              (session.token_hash, session.user["id"], time.time()))
            return [{**dict(row), "is_current": bool(row["is_current"])} for row in rows]

    def revoke_logins(self, user_id, *, keep=None, actor_id=None):
        """本人保留当前登录，管理员下线普通用户。仅同步被撤销的登录，避免误伤后续登录。"""
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if actor_id:
                if not db.execute("SELECT 1 FROM users WHERE id=? AND role='user'", (user_id,)).fetchone():
                    raise AccountError("只能管理普通用户。", status_code=403, error_code="FORBIDDEN")
            elif not db.execute("SELECT 1 FROM sessions WHERE user_id=? AND token_hash=? AND expires_at>?",
                                (user_id, keep, time.time())).fetchone():
                raise AccountError("请重新登录。", status_code=401, error_code="SESSION_EXPIRED")
            revoked = [row[0] for row in db.execute(
                "SELECT token_hash FROM sessions WHERE user_id=? AND token_hash<>? AND expires_at>?",
                (user_id, keep or "", time.time()))]
            db.executemany("INSERT INTO newapi_sync(user_id,session_ref,action) VALUES (?,?,'revoke')",
                           [(user_id, self.newapi_session_ref(digest)) for digest in revoked])
            db.executemany("DELETE FROM sessions WHERE token_hash=?", [(digest,) for digest in revoked])
            if actor_id:
                self._event(db, actor_id, "sign_out", user_id, f"已结束 {len(revoked)} 个登录")
        if revoked:
            self._session_revocation_epoch += 1
        return revoked

    def by_email(self, email):
        with self._connection() as db:
            row = db.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
            return dict(row) if row else None

    def reserve_registration_code(self, email, digest):
        now = time.time()
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM registration_codes WHERE sent_at<=?", (now - 600,))
            row = db.execute("SELECT sent_at FROM registration_codes WHERE email=?", (email,)).fetchone()
            if row and row["sent_at"] > now - 60:
                raise AccountError("请在上次发送 60 秒后重试。", status_code=429)
            db.execute("INSERT OR REPLACE INTO registration_codes VALUES (?,?,?,0)", (email, digest, now))

    def discard_registration_code(self, email, digest):
        with self._connection() as db:
            db.execute("DELETE FROM registration_codes WHERE email=? AND digest=?", (email, digest))

    def create_user(self, email, name, password_hash, *, admin=False, registration_digest=None, actor_id=None):
        identity = uuid4().hex
        now = time.time()
        try:
            with self._connection() as db:
                db.execute("BEGIN IMMEDIATE")
                if admin:
                    existing = db.execute("SELECT * FROM users WHERE role='admin'").fetchone()
                    if existing:
                        return dict(existing)
                elif not db.execute("SELECT 1 FROM users WHERE role='admin'").fetchone():
                    raise AccountError("请先通过部署命令初始化管理员。", status_code=503, error_code="ACCOUNT_NOT_INITIALIZED")
                if registration_digest is not None:
                    row = db.execute("SELECT digest FROM registration_codes WHERE email=? AND sent_at>? AND attempts<5",
                                     (email, now - 600)).fetchone()
                    if not row or not secrets.compare_digest(row["digest"], registration_digest):
                        db.execute("UPDATE registration_codes SET attempts=attempts+1 WHERE email=? AND attempts<5", (email,))
                        db.commit()
                        raise AccountError("邮箱验证码错误或已失效，请重新核对。")
                    db.execute("DELETE FROM registration_codes WHERE email=?", (email,))
                db.execute("INSERT INTO users(id,email,display_name,password_hash,role,status,workspace,created_at,updated_at) "
                           "VALUES (?,?,?,?,?,?,?,?,?)", (
                    identity, email, name, password_hash, "admin" if admin else "user",
                    "enabled", "." if admin else f"users/{identity}", now, now,
                ))
                if actor_id:
                    self._event(db, actor_id, "create", identity)
                return dict(db.execute("SELECT * FROM users WHERE id=?", (identity,)).fetchone())
        except sqlite3.IntegrityError as exc:
            raise AccountError("该邮箱已注册。", status_code=409, error_code="EMAIL_EXISTS") from exc

    def create_session(self, user_id, password_hash, *, device=None):
        token = secrets.token_urlsafe(48)
        digest = hashlib.sha256(token.encode()).hexdigest()
        csrf = secrets.token_urlsafe(32)
        now = time.time()
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            user = db.execute("SELECT * FROM users WHERE id=? AND status='enabled' AND password_hash=?",
                              (user_id, password_hash)).fetchone()
            if not user:
                raise AccountError("邮箱或密码错误，或账号已停用。", status_code=401, error_code="INVALID_CREDENTIALS")
            db.execute("DELETE FROM sessions WHERE expires_at<=?", (now,))
            db.execute("INSERT INTO sessions(token_hash,user_id,csrf_token,created_at,expires_at,device) VALUES (?,?,?,?,?,?)",
                       (digest, user_id, csrf, now, now + SESSION_SECONDS, device or "未知设备"))
        return token, AccountSession(dict(user), digest, csrf, now + SESSION_SECONDS)

    def confirm_login(self, session):
        """旧登录退出成功后再记录新登录。等待回执期间已被撤销的登录不能交付。"""
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            now = time.time()
            updated = db.execute(
                "UPDATE users SET last_login_at=? WHERE id=? AND status='enabled' AND EXISTS "
                "(SELECT 1 FROM sessions WHERE token_hash=? AND user_id=users.id AND expires_at>?)",
                (now, session.user["id"], session.token_hash, now))
            if not updated.rowcount:
                raise AccountError("登录已失效，请重新登录。", status_code=401, error_code="SESSION_EXPIRED")
            return now

    def session(self, token):
        if not token or len(token) > 256:
            return None
        digest = hashlib.sha256(token.encode()).hexdigest()
        with self._connection() as db:
            row = db.execute("SELECT u.*,s.csrf_token,s.expires_at FROM sessions s JOIN users u ON u.id=s.user_id "
                             "WHERE s.token_hash=? AND s.expires_at>? AND u.status='enabled'", (digest, time.time())).fetchone()
            if not row:
                return None
            user = dict(row)
            return AccountSession(user, digest, user.pop("csrf_token"), user.pop("expires_at"))

    @property
    def session_revocation_epoch(self) -> int:
        return self._session_revocation_epoch

    def revoke_session(self, token_hash):
        with self._connection() as db:
            db.execute("DELETE FROM sessions WHERE token_hash=?", (token_hash,))
        self._session_revocation_epoch += 1

    def session_valid(self, token_hash):
        with self._connection() as db:
            return db.execute("SELECT 1 FROM sessions s JOIN users u ON u.id=s.user_id "
                              "WHERE s.token_hash=? AND s.expires_at>? AND u.status='enabled'",
                              (token_hash, time.time())).fetchone() is not None

    def update_password(self, user_id, password_hash, *, expected_hash=None, ordinary_only=False, actor_id=None):
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
            if not row or (ordinary_only and row["role"] != "user"):
                raise AccountError("只能管理普通用户。", status_code=403, error_code="FORBIDDEN")
            if expected_hash is not None and row["password_hash"] != expected_hash:
                raise AccountError("密码已变更，请重新登录。", status_code=401, error_code="SESSION_EXPIRED")
            db.execute("UPDATE users SET password_hash=?,updated_at=? WHERE id=?", (password_hash, time.time(), user_id))
            db.execute("INSERT INTO newapi_sync(user_id,session_ref,action) VALUES (?,?,'revoke')", (user_id, ""))
            db.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
            if actor_id:
                self._event(db, actor_id, "reset_password", user_id)
        self._session_revocation_epoch += 1

    def rehash_password(self, user_id, old_hash, new_hash):
        with self._connection() as db:
            db.execute("UPDATE users SET password_hash=? WHERE id=? AND password_hash=?", (new_hash, user_id, old_hash))

    def set_status(self, user_id, status, *, actor_id=None):
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            result = db.execute("UPDATE users SET status=?,updated_at=? WHERE id=? AND role='user'", (status, time.time(), user_id))
            if not result.rowcount:
                raise AccountError("只能管理普通用户。", status_code=403, error_code="FORBIDDEN")
            db.execute("INSERT INTO newapi_sync(user_id,session_ref,action) VALUES (?,?,?)",
                       (user_id, "", "disable" if status == "disabled" else "enable"))
            if status == "disabled":
                db.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
            if actor_id:
                self._event(db, actor_id, "disable" if status == "disabled" else "enable", user_id)
        if status == "disabled":
            self._session_revocation_epoch += 1

    @staticmethod
    def newapi_session_ref(token_hash):
        return hashlib.sha256(("newapi-session-v1:" + token_hash).encode()).hexdigest()

    def newapi_ticket(self, session, flow, *, reauthenticated=False):
        ticket = secrets.token_urlsafe(48)
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT u.password_hash FROM sessions s JOIN users u ON u.id=s.user_id "
                             "WHERE s.token_hash=? AND s.user_id=? AND s.expires_at>? AND u.status='enabled'",
                             (session.token_hash, session.user["id"], time.time())).fetchone()
            if not row or row["password_hash"] != session.user["password_hash"]:
                raise AccountError("会话已失效，请重新登录。", status_code=401)
            db.execute("DELETE FROM newapi_tickets WHERE expires_at<=?", (time.time(),))
            try:
                db.execute("INSERT INTO newapi_tickets VALUES (?,?,?,?,?,?,?)", (
                    hashlib.sha256(ticket.encode()).hexdigest(), flow["flow_id"], flow["challenge"],
                    flow["target"], session.token_hash, min(flow["expires_at"], time.time()+120), int(reauthenticated)))
            except sqlite3.IntegrityError as exc:
                raise AccountError("该交接已经授权，请重新发起。", status_code=409) from exc
        return ticket

    def exchange_newapi_ticket(self, body):
        digest = hashlib.sha256(body["ticket"].encode()).hexdigest()
        challenge = hashlib.sha256(body["verifier"].encode()).hexdigest()
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT t.*,u.id AS user_id,u.display_name,u.email FROM newapi_tickets t "
                             "JOIN sessions s ON s.token_hash=t.session_hash JOIN users u ON u.id=s.user_id "
                             "WHERE t.ticket_hash=? AND t.flow_id=? AND t.challenge=? AND t.target=? "
                             "AND t.expires_at>? AND s.expires_at>? AND u.status='enabled'", (
                                 digest, body["flow_id"], challenge, body["target"], time.time(), time.time())).fetchone()
            if not row:
                raise AccountError("交接已过期、已使用或与浏览器不匹配。", status_code=401)
            db.execute("DELETE FROM newapi_tickets WHERE ticket_hash=?", (digest,))
            return {"user_id": row["user_id"], "display_name": row["display_name"], "erp_email": row["email"],
                    "session_ref": self.newapi_session_ref(row["session_hash"]), "reauthenticated": bool(row["reauthenticated"])}

    def newapi_session_active(self, user_id, session_ref):
        with self._connection() as db:
            rows = db.execute("SELECT s.token_hash FROM sessions s JOIN users u ON u.id=s.user_id "
                              "WHERE s.user_id=? AND s.expires_at>? AND u.status='enabled'", (user_id, time.time())).fetchall()
            return any(secrets.compare_digest(self.newapi_session_ref(row[0]), session_ref) for row in rows)

    def exchange_newapi_launch(self, body):
        digest = hashlib.sha256(body["ticket"].encode()).hexdigest()
        with self._connection() as db:
            row = db.execute("SELECT flow_id,target FROM newapi_tickets WHERE ticket_hash=?", (digest,)).fetchone()
        if not row or not row["flow_id"].startswith("launch-") or row["target"] not in {"keys", "wallet", "usage"}:
            raise AccountError("登录交接已过期或已使用。", status_code=401)
        identity = self.exchange_newapi_ticket({"ticket": body["ticket"], "verifier": body["origin"],
                                               "flow_id": row["flow_id"], "target": row["target"]})
        return {**identity, "target": row["target"]}

    def newapi_user_info(self, user_id):
        with self._connection() as db:
            row = db.execute("SELECT email FROM users WHERE id=? AND status='enabled'", (user_id,)).fetchone()
            if not row:
                return {"active": False}
            return {"active": True, "erp_email": row["email"]}

    def newapi_pending(self, user_id=None):
        with self._connection() as db:
            if user_id is None:
                rows = db.execute("SELECT * FROM newapi_sync ORDER BY id LIMIT 100")
            else:
                rows = db.execute("SELECT * FROM newapi_sync WHERE user_id=? ORDER BY id LIMIT 100", (user_id,))
            return [dict(row) for row in rows]

    def newapi_ack(self, identity):
        with self._connection() as db:
            db.execute("DELETE FROM newapi_sync WHERE id=?", (identity,))
