"""个人空间的 URL 采集清单、最近结果及诊断记录。"""
from collections.abc import Callable
from contextlib import closing, contextmanager
from datetime import datetime, timezone
import json
import sqlite3
from uuid import uuid4

from pydantic import ValidationError

from erp_shared.collection import collection_link_key, extract_1688_offer_id
from erp_shared.source_sites import detect_source_site
from erp_web.schemas.collection import CollectionLink, CollectionLinkInput, LegacyCollectionLink
from erp_web.schemas.requests import RequestValidationError


def _now():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def _mode_switched_message(mode: str) -> str:
    return '已切换为 1688 API 采集' if mode == 'api' else '已切换为浏览器采集'


def _saved_product(row):
    summary = json.loads(row['summary'])
    return {key: summary[key] for key in (
        'productId', 'title', 'image', 'price', 'currency', 'skuCount', 'imageCount', 'partial',
    ) if key in summary}


def _conflict():
    return RequestValidationError('链接已在其他页面更新，请按最新状态操作。', status_code=409)


class CollectionLinks:
    def __init__(
        self,
        path,
        *,
        collected_offers: Callable[[], dict[str, dict]] | None = None,
        library_sources: Callable[[], list[dict]] | None = None,
    ):
        self._collected_offers = collected_offers
        self._library_sources = library_sources
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with self._write() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS links (
                id TEXT PRIMARY KEY, url TEXT NOT NULL UNIQUE, mode TEXT NOT NULL,
                status TEXT NOT NULL, revision INTEGER NOT NULL DEFAULT 1,
                summary TEXT NOT NULL DEFAULT '{}', verification TEXT NOT NULL DEFAULT '{}',
                updated TEXT NOT NULL, created TEXT)""")
            db.execute("""CREATE TABLE IF NOT EXISTS events (
                link_id TEXT NOT NULL REFERENCES links(id) ON DELETE CASCADE,
                status TEXT NOT NULL, message TEXT NOT NULL, code TEXT NOT NULL, at TEXT NOT NULL)""")
            db.execute("CREATE INDEX IF NOT EXISTS events_link ON events(link_id)")
            if 'created' not in {column['name'] for column in db.execute('PRAGMA table_info(links)')}:
                db.execute('ALTER TABLE links ADD COLUMN created TEXT')
                db.execute("""UPDATE links SET created = (
                    SELECT CASE WHEN message IN ('已添加链接', '从本机采集列表导入') THEN at END
                    FROM events WHERE link_id = links.id ORDER BY rowid LIMIT 1)""")

    def mark_interrupted(self):
        """仅在统一后端启动恢复阶段调用，普通页面读取不会改变运行状态。"""
        with self._write() as db:
            for row in db.execute("SELECT id FROM links WHERE status='running'").fetchall():
                self._finish(db, row['id'], 'unconfirmed', {
                    'error': '后台服务已中断，请先在采集箱核对本次结果。',
                    'errorCode': 'COLLECT_RESULT_UNCONFIRMED', 'nextAction': '',
                }, {})

    def _connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        return db

    @contextmanager
    def _write(self):
        with closing(self._connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            yield db

    @staticmethod
    def _public(row, product=None) -> CollectionLink:
        summary = json.loads(row['summary'])
        if product:
            summary = {'productId': product['product_id'], 'title': product['title'],
                       'price': product['purchase_price'], 'currency': product['purchase_currency'],
                       'message': '该商品已在采集箱中。'}
        return {**summary, 'id': row['id'], 'url': row['url'], 'mode': row['mode'],
                'status': 'success' if product else row['status'], 'revision': row['revision'],
                'createdAt': row['created'], 'updatedAt': row['updated'],
                'platform': detect_source_site(row['url'])}

    def _project(self, rows) -> list[CollectionLink]:
        # 其他入口可能已采集成功或重采生成新在库商品。按当前采集箱事实展示，保留真实执行历史和版本。
        offers = None
        items = []
        for row in rows:
            product = None
            if row['status'] in ('failed', 'success') and self._collected_offers:
                offer_id = extract_1688_offer_id(row['url'])
                if offer_id:
                    if offers is None:
                        offers = self._collected_offers()
                    candidate = offers.get(offer_id)
                    if candidate is not None:
                        if row['status'] == 'failed':
                            product = candidate
                        else:
                            saved_product_id = str(json.loads(row['summary']).get('productId') or '').strip()
                            if saved_product_id != str(candidate.get('product_id') or '').strip():
                                product = candidate
            items.append(self._public(row, product))
        return items

    def list(self):
        with closing(self._connect()) as db:
            rows = db.execute('SELECT id,url,mode,status,revision,created,updated,summary FROM links ORDER BY rowid').fetchall()
        return {'items': self._project(rows)}

    def history(self, key):
        with closing(self._connect()) as db:
            return {'items': [dict(row) for row in db.execute(
                'SELECT at,status,message,code FROM events WHERE link_id=? ORDER BY rowid DESC', (key,))]}

    @staticmethod
    def _check(db, key, revision):
        row = db.execute('SELECT * FROM links WHERE id=?', (key,)).fetchone()
        if row is None or row['revision'] != revision or row['status'] == 'running':
            raise _conflict()
        return row

    @staticmethod
    def _event(db, key, status, message, code=''):
        db.execute('INSERT INTO events VALUES(?,?,?,?,?)', (key, status, message, code, _now()))

    def _library_index(self) -> tuple[set[str], set[str]] | None:
        if self._library_sources is None:
            return None
        sources = self._library_sources()
        keys = {
            collection_link_key(str(row.get('source_url') or ''))
            for row in sources
            if str(row.get('source_url') or '').strip()
        }
        pids = {
            str(row.get('product_id') or '').strip()
            for row in sources
            if str(row.get('product_id') or '').strip()
        }
        return keys, pids

    @staticmethod
    def _is_in_library(identity: str, summary_json: str, library_index: tuple[set[str], set[str]] | None) -> bool:
        if library_index is None:
            return True
        keys, pids = library_index
        try:
            saved_pid = str(json.loads(summary_json).get('productId') or '').strip()
        except Exception:
            saved_pid = ''
        return bool((saved_pid and saved_pid in pids) or (identity and identity in keys))

    def add(self, entries, *, legacy=False):
        if not isinstance(entries, list) or not entries:
            raise RequestValidationError('请填写要添加的商品链接。')
        schema = LegacyCollectionLink if legacy else CollectionLinkInput
        items = [schema.model_validate(entry) for entry in entries]
        added = 0
        library_index = None
        library_loaded = False
        with self._write() as db:
            existing_rows = {
                collection_link_key(row['url']): row
                for row in db.execute('SELECT id, url, status, summary FROM links')
            }
            seen_batch: set[str] = set()
            for item in items:
                identity = collection_link_key(item.url)
                if identity in seen_batch:
                    continue
                seen_batch.add(identity)
                existing_row = existing_rows.get(identity)
                if existing_row is not None:
                    if not legacy and existing_row['status'] == 'success':
                        if not library_loaded:
                            library_index = self._library_index()
                            library_loaded = True
                        if not self._is_in_library(identity, existing_row['summary'], library_index):
                            now = _now()
                            # 清理可能与新 url 冲突的陈旧记录后再重新激活该链接进入「未采集」。
                            conflict = db.execute(
                                'SELECT id FROM links WHERE url=? AND id!=?',
                                (item.url, existing_row['id']),
                            ).fetchone()
                            if conflict:
                                continue
                            db.execute(
                                """UPDATE links
                                SET url=?, mode=?, status='pending', revision=revision+1,
                                    summary='{}', verification='{}', updated=?, created=?
                                WHERE id=?""",
                                (item.url, item.mode, now, now, existing_row['id']),
                            )
                            self._event(db, existing_row['id'], 'pending', '已添加链接')
                            added += 1
                    continue
                key, status, summary, verification = str(uuid4()), 'pending', {}, {}
                if legacy:
                    status = item.status
                    summary = item.model_dump(include={'title', 'image', 'productId', 'error', 'errorCode', 'nextAction'})
                    old = item.verification or {}
                    if status == 'waiting_verification':
                        if old.get('sourceUrl') == item.url and old.get('browserTabId'):
                            verification = {'source_url': item.url, 'browser_tab_id': old['browserTabId'],
                                            'platform': detect_source_site(item.url)}
                        else:
                            status = 'pending'
                now = _now()
                inserted = db.execute("""INSERT INTO links(id,url,mode,status,summary,verification,updated,created)
                    VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(url) DO NOTHING""",
                    (key, item.url, item.mode, status, json.dumps(summary), json.dumps(verification), now, now))
                if inserted.rowcount:
                    added += 1
                    self._event(db, key, status, '从本机采集列表导入' if legacy else '已添加链接')
        return {'added': added, 'duplicates': len(items) - added}

    @staticmethod
    def _mode_transition(row):
        if row['status'] == 'waiting_verification':
            return 'pending', json.dumps(_saved_product(row))
        return row['status'], row['summary']

    def set_mode(self, items, mode):
        if mode not in ('browser', 'api'):
            raise RequestValidationError('采集方式仅支持浏览器采集和 1688 API 采集。')
        if not isinstance(items, list) or not items:
            raise RequestValidationError('请选择要切换采集方式的链接。')
        targets: list[tuple[str, int]] = []
        seen: set[str] = set()
        for entry in items:
            if not isinstance(entry, dict):
                raise RequestValidationError('请选择有效的采集链接和版本号。')
            key = str(entry.get('id') or '').strip()
            revision = entry.get('revision')
            if not key or isinstance(revision, bool) or not isinstance(revision, int) or revision < 1:
                raise RequestValidationError('请选择有效的采集链接和版本号。')
            if key in seen:
                continue
            seen.add(key)
            targets.append((key, revision))

        single = len(targets) == 1
        updated = unchanged = unsupported = conflicts = 0
        result_rows = []
        with self._write() as db:
            for key, revision in targets:
                row = db.execute('SELECT * FROM links WHERE id=?', (key,)).fetchone()
                if row is None or row['revision'] != revision or row['status'] == 'running':
                    if single:
                        raise _conflict()
                    conflicts += 1
                    continue
                try:
                    CollectionLinkInput.model_validate({'url': row['url'], 'mode': mode})
                except ValidationError as exc:
                    detail = exc.errors(include_input=False)[0]
                    reason = (detail.get('ctx') or {}).get('error') or '该链接不支持所选采集方式。'
                    if single:
                        raise RequestValidationError(str(reason)) from None
                    unsupported += 1
                    continue
                if row['mode'] == mode:
                    unchanged += 1
                    result_rows.append(row)
                    continue
                next_status, next_summary = self._mode_transition(row)
                db.execute(
                    """UPDATE links SET mode=?,revision=revision+1,status=?,
                    summary=?,verification='{}',updated=? WHERE id=?""",
                    (mode, next_status, next_summary, _now(), key),
                )
                self._event(db, key, next_status, _mode_switched_message(mode))
                updated += 1
                result_rows.append(db.execute('SELECT * FROM links WHERE id=?', (key,)).fetchone())
        return {
            'ok': True,
            'updated': updated,
            'unchanged': unchanged,
            'unsupported': unsupported,
            'conflicts': conflicts,
            'items': self._project(result_rows),
        }

    def manage(self, body):
        action = body['action']
        if action in ('add', 'import'):
            return self.add(body.get('items'), legacy=action == 'import')
        if action == 'set_mode':
            return self.set_mode(body.get('items'), body.get('mode'))
        key = body.get('id')
        updated_row = None
        with self._write() as db:
            row = self._check(db, key, body.get('revision'))
            if action == 'remove':
                db.execute('DELETE FROM links WHERE id=?', (key,))
            elif action == 'edit':
                item = CollectionLinkInput.model_validate(body)
                if item.url != row['url']:
                    identity = collection_link_key(item.url)
                    others = [
                        other
                        for other in db.execute('SELECT id, url, status, summary FROM links WHERE id != ?', (key,))
                        if collection_link_key(other['url']) == identity
                    ]
                    if others:
                        library_index = self._library_index()
                        removable_stale = [
                            other['id']
                            for other in others
                            if other['status'] == 'success'
                            and not self._is_in_library(identity, other['summary'], library_index)
                        ]
                        if len(removable_stale) != len(others):
                            raise RequestValidationError('该商品链接已在列表中。')
                        for stale_id in removable_stale:
                            db.execute('DELETE FROM links WHERE id=?', (stale_id,))
                    if identity == collection_link_key(row['url']):
                        if item.mode == row['mode'] and row['status'] in ('success', 'failed'):
                            db.execute('UPDATE links SET url=?,revision=revision+1,updated=? WHERE id=?',
                                       (item.url, _now(), key))
                            self._event(db, key, row['status'], '已更新商品链接')
                        else:
                            next_status, next_summary = self._mode_transition(row)
                            if item.mode == row['mode'] and row['status'] not in ('success', 'failed'):
                                next_status = 'pending'
                                next_summary = json.dumps(_saved_product(row))
                            db.execute(
                                """UPDATE links SET url=?,mode=?,revision=revision+1,status=?,
                                summary=?,verification='{}',updated=? WHERE id=?""",
                                (item.url, item.mode, next_status, next_summary, _now(), key),
                            )
                            self._event(db, key, next_status, '已更新链接设置')
                    else:
                        db.execute('DELETE FROM events WHERE link_id=?', (key,))
                        db.execute(
                            """UPDATE links SET url=?,mode=?,revision=revision+1,status='pending',
                            summary='{}',verification='{}',updated=? WHERE id=?""",
                            (item.url, item.mode, _now(), key),
                        )
                        self._event(db, key, 'pending', '已更新链接设置')
                    updated_row = db.execute('SELECT * FROM links WHERE id=?', (key,)).fetchone()
                elif item.mode == row['mode']:
                    updated_row = row
                else:
                    next_status, next_summary = self._mode_transition(row)
                    db.execute(
                        """UPDATE links SET mode=?,revision=revision+1,status=?,
                        summary=?,verification='{}',updated=? WHERE id=?""",
                        (item.mode, next_status, next_summary, _now(), key),
                    )
                    self._event(db, key, next_status, _mode_switched_message(item.mode))
                    updated_row = db.execute('SELECT * FROM links WHERE id=?', (key,)).fetchone()
            else:
                raise RequestValidationError('未知的链接操作。')
        if updated_row is not None:
            return {'ok': True, 'item': self._project([updated_row])[0]}
        return {'ok': True}

    def target(self, key, revision):
        with closing(self._connect()) as db:
            row = self._check(db, key, revision)
        return self._project([row])[0], json.loads(row['verification'])

    def begin(self, key, revision):
        with self._write() as db:
            row = self._check(db, key, revision)
            db.execute("""UPDATE links SET status='running',revision=revision+1,summary=?,updated=? WHERE id=?""",
                       (json.dumps(_saved_product(row)), _now(), key))
            self._event(db, key, 'running', '开始采集')
            return revision + 1

    def verification_failed(self, key, revision, message):
        with self._write() as db:
            self._check(db, key, revision)
            self._finish(db, key, 'failed', {'error': message, 'errorCode': 'TAB_NOT_ACCESSIBLE', 'nextAction': '请重新开始采集。'}, {})

    def finish(self, key, running_revision, status, summary, verification=None):
        with self._write() as db:
            active = db.execute("SELECT 1 FROM links WHERE id=? AND status='running' AND revision=?",
                                (key, running_revision)).fetchone()
            if not active:
                raise _conflict()
            self._finish(db, key, status, summary, verification or {})
            return self._public(db.execute('SELECT * FROM links WHERE id=?', (key,)).fetchone())

    def _finish(self, db, key, status, summary, verification):
        previous = _saved_product(db.execute('SELECT summary FROM links WHERE id=?', (key,)).fetchone())
        previous.update(summary)
        db.execute("""UPDATE links SET status=?,summary=?,verification=?,revision=revision+1,
                    updated=? WHERE id=?""",
                   (status, json.dumps(previous), json.dumps(verification), _now(), key))
        self._event(db, key, status, summary.get('error') or summary.get('message') or summary.get('nextAction') or '采集完成',
                    summary.get('errorCode', ''))
