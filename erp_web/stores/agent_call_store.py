"""原生 Deferred、传输收件箱与工具副作用回执的 SQLite 边界。

这里只保存原生请求/结果，不保存下一步工具、Agent 状态或模型事件副本。
"""

from __future__ import annotations

import dataclasses
import json
import logging
import re
import sqlite3
from collections.abc import Callable
from uuid import uuid4
from typing import Any, Sequence

from pydantic import TypeAdapter
from pydantic_ai import DeferredToolRequests, DeferredToolResults
from pydantic_ai.messages import ModelMessage, ModelMessagesTypeAdapter
from pydantic_ai.usage import RunUsage

from erp_web.db import ErpDatabase, utc_now
from erp_web.schemas.ai_work import BusinessWriteReceipt
from erp_web.stores.message_history_blob import pack_message_history
from erp_web.stores.pydantic_message_store import (
    canonical_model_messages_json,
    PydanticMessageStoreError,
)
from erp_web.schemas.chat_conversations import reply_prefix
from erp_web.stores.ai_chat_turn_claim_store import AiChatTurnAlreadyAcceptedError

_REQUESTS = TypeAdapter(DeferredToolRequests)
_RESULTS = TypeAdapter(DeferredToolResults)
_USAGE = TypeAdapter(RunUsage)
_FACT_ID_TOKEN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{3,}")
_logger = logging.getLogger(__name__)


def _page_context_draft_ids(page_context: Any) -> list[str]:
    if not isinstance(page_context, dict):
        return []
    draft_id = str(page_context.get("draft_id") or "").strip()
    if draft_id:
        return [draft_id]
    selected = page_context.get("selected_draft_ids")
    if isinstance(selected, list):
        return [str(item).strip() for item in selected if str(item or "").strip()]
    return []


class UserInputNotPending(ValueError):
    """该范围内没有对应的未回答问题。"""


def desktop_launch_failure_output(
    conversation_id: str,
    call_id: str,
    meta: dict[str, Any],
    *,
    reason: str = "",
) -> dict[str, Any]:
    base_reason = str(meta.get("desktop_reason") or "").strip()
    prefix = str(reason or "").strip()
    if prefix and base_reason and base_reason not in prefix:
        message = f"{prefix}{base_reason}" if prefix.endswith(("。", "！", "!", ".", "；", ";")) else f"{prefix} {base_reason}"
    else:
        message = prefix or base_reason or "未能启动或连接到桌面端，请从桌面端发起。"
    code = str(meta.get("desktop_error_code") or "DESKTOP_UNAVAILABLE")
    error: dict[str, Any] = {"code": code, "message": message}
    handoff_request = meta.get("desktop_handoff_request")
    if code == "IMAGE_DESKTOP_REQUIRED" and handoff_request is not None:
        error["details"] = {
            "desktop_image_action": {
                "conversation_id": conversation_id,
                "tool_call_id": call_id,
            },
            "request": handoff_request,
        }
    return {"ok": False, "error": error}


class AgentCallStore:
    def __init__(self, db: ErpDatabase, *, on_change: Callable[[str], None] | None = None) -> None:
        self.db = db
        self._on_change = on_change

    def notify_changed(self, conversation_id: str) -> None:
        """通知已提交状态变化，不传递或复制消息正文。"""
        if self._on_change is not None:
            try:
                self._on_change(conversation_id)
            except Exception:
                # 通知仅用于唤醒观察者，不把已提交的历史误报为运行失败。
                _logger.warning("对话变更通知失败：%s", conversation_id, exc_info=True)

    def current_turn_receipts(self, conversation_id: str) -> list[dict[str, Any]]:
        """按真实输入时间读取本轮业务回执，不存储重试计数或执行计划。"""
        with self.db._connect() as conn:
            rows = conn.execute(
                """SELECT tool_call_id,tool_name,arguments_json,output_json,status FROM ai_tool_receipts
                WHERE conversation_id=? AND updated_at >= COALESCE(
                    (SELECT MAX(created_at) FROM ai_chat_inbox WHERE conversation_id=? AND status IN ('applied','received')), '')
                ORDER BY updated_at""", (conversation_id, conversation_id),
            ).fetchall()
        return [{"tool_call_id": row["tool_call_id"], "tool_name": row["tool_name"], "status": row["status"],
                 "arguments": json.loads(row["arguments_json"]),
                 "output": json.loads(row["output_json"] or "null")} for row in rows]

    def completed_tool_receipts(
        self, conversation_id: str, tool_name: str,
    ) -> list[dict[str, Any]]:
        """读取同会话已完成的工具回执，供领域层核对创建对象的来源。"""
        with self.db._connect() as conn:
            rows = conn.execute(
                """SELECT arguments_json,output_json FROM ai_tool_receipts
                WHERE conversation_id=? AND tool_name=? AND status='completed'
                AND output_json IS NOT NULL ORDER BY rowid""",
                (conversation_id, tool_name),
            ).fetchall()
        return [{"arguments": json.loads(row["arguments_json"]),
                 "output": json.loads(row["output_json"])} for row in rows]

    def script_write_receipts(self, conversation_id: str) -> dict[str, list[BusinessWriteReceipt]]:
        """按官方 CodeMode 子调用 ID 归属汇总已落盘写回执，失败脚本也可展示成功部分。"""
        with self.db._connect() as conn:
            rows = conn.execute(
                """SELECT tool_call_id,tool_name,output_json FROM ai_tool_receipts
                WHERE conversation_id=? AND status='completed' AND output_json IS NOT NULL
                AND instr(tool_call_id, '__') > 0 ORDER BY updated_at, rowid""",
                (conversation_id,),
            ).fetchall()
        grouped: dict[str, list[BusinessWriteReceipt]] = {}
        for row in rows:
            parent_id, _, sequence = row["tool_call_id"].rpartition("__")
            output = json.loads(row["output_json"])
            if not sequence.isdigit() or not isinstance(output, dict):
                continue
            grouped.setdefault(parent_id, []).append({
                "tool_call_id": row["tool_call_id"], "tool_name": row["tool_name"], "output": output,
            })
        return grouped

    def pending(
        self, conversation_id: str
    ) -> tuple[DeferredToolRequests, DeferredToolResults, RunUsage] | None:
        with self.db._connect() as conn:
            row = conn.execute(
                "SELECT * FROM ai_deferred_requests WHERE conversation_id=?",
                (conversation_id,),
            ).fetchone()
        if row is None:
            return None
        return (
            _REQUESTS.validate_json(row["requests_json"]),
            _RESULTS.validate_json(row["results_json"]),
            _USAGE.validate_json(row["usage_json"]),
        )

    def commit(
        self,
        conversation_id: str,
        messages: Sequence[ModelMessage],
        *,
        expected_version: int,
        requests: DeferredToolRequests | None = None,
        usage: RunUsage | None = None,
        consumed_sequences: Sequence[int] = (),
        replace_deferred: bool = True,
    ) -> int:
        encoded = pack_message_history(canonical_model_messages_json(messages, stored=False))
        now = utc_now()
        with self.db._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT history_version FROM pydantic_message_histories WHERE conversation_id=?",
                (conversation_id,),
            ).fetchone()
            version = int(row[0]) if row else 0
            if version != expected_version:
                raise PydanticMessageStoreError(
                    "PYDANTIC_HISTORY_CONFLICT",
                    "对话历史版本已改变，拒绝覆盖其他写入。",
                )
            conn.execute(
                """INSERT INTO pydantic_message_histories
                (conversation_id,messages_json,history_version,created_at,updated_at) VALUES(?,?,?,?,?)
                ON CONFLICT(conversation_id) DO UPDATE SET messages_json=excluded.messages_json,
                history_version=excluded.history_version,updated_at=excluded.updated_at""",
                (conversation_id, encoded, version + 1, now, now),
            )
            if replace_deferred:
                conn.execute(
                    "DELETE FROM ai_deferred_requests WHERE conversation_id=?",
                    (conversation_id,),
                )
            if requests is not None:
                conn.execute(
                    "INSERT INTO ai_deferred_requests VALUES(?,?,?,?,?)",
                    (
                        conversation_id,
                        _REQUESTS.dump_json(requests),
                        _RESULTS.dump_json(DeferredToolResults()),
                        _USAGE.dump_json(usage or RunUsage()),
                        now,
                    ),
                )
                for call in requests.calls:
                    if call.tool_name == "request_user_input":
                        continue
                    call_meta = requests.metadata.get(call.tool_call_id, {})
                    initial_status = "waiting_desktop" if call_meta.get("desktop_launch") else "queued"
                    conn.execute(
                        """INSERT INTO ai_tool_receipts
                        (conversation_id,tool_call_id,tool_name,arguments_json,execution_json,status,updated_at)
                        VALUES(?,?,?,?,?,?,?) ON CONFLICT(conversation_id,tool_call_id) DO NOTHING""",
                        (
                            conversation_id,
                            call.tool_call_id,
                            call.tool_name,
                            json.dumps(call.args_as_dict(), ensure_ascii=False),
                            json.dumps(call_meta, ensure_ascii=False),
                            initial_status,
                            now,
                        ),
                    )
            for sequence in consumed_sequences:
                conn.execute(
                    "UPDATE ai_chat_inbox SET status='applied' WHERE sequence=? AND conversation_id=?",
                    (sequence, conversation_id),
                )
            conn.commit()
        self.notify_changed(conversation_id)
        return version + 1

    def record_results(
        self, conversation_id: str, results: DeferredToolResults
    ) -> None:
        with self.db._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT requests_json,results_json FROM ai_deferred_requests WHERE conversation_id=?",
                (conversation_id,),
            ).fetchone()
            if row is None:
                raise ValueError("没有待恢复的原生工具请求。")
            requests = _REQUESTS.validate_json(row[0])
            # 原生校验拒绝不存在的 ID 和错误种类，不能由客户端添加调用。
            requests.build_results(calls=results.calls, approvals=results.approvals)
            saved = _RESULTS.validate_json(row[1])
            for name in ("calls", "approvals", "metadata"):
                target = getattr(saved, name)
                for key, value in getattr(results, name).items():
                    if key in target and target[key] != value:
                        raise ValueError("该工具结果已提交，不能覆盖。")
                    target[key] = value
            conn.execute(
                "UPDATE ai_deferred_requests SET results_json=? WHERE conversation_id=?",
                (_RESULTS.dump_json(saved), conversation_id),
            )
            conn.commit()

    def ready(self, conversation_id: str) -> bool:
        pending = self.pending(conversation_id)
        if pending is None:
            return False
        requests, results, _ = pending
        return {c.tool_call_id for c in requests.calls} <= results.calls.keys() and {
            c.tool_call_id for c in requests.approvals
        } <= results.approvals.keys()

    def receive(
        self,
        conversation_id: str,
        message_id: str,
        messages: Sequence[ModelMessage],
        *,
        draft_ids: Sequence[str] = (),
    ) -> int:
        with self.db._connect() as conn:
            with conn:
                cursor = conn.execute(
                    "INSERT INTO ai_chat_inbox(conversation_id,message_id,messages_json,target_draft_ids,created_at) VALUES(?,?,?,?,?)",
                    (
                        conversation_id,
                        message_id,
                        ModelMessagesTypeAdapter.dump_json(list(messages)),
                        json.dumps(list(draft_ids)),
                        utc_now(),
                    ),
                )
                return int(cursor.lastrowid)

    def accept_input(
        self,
        conversation_id: str,
        message_id: str,
        messages: Sequence[ModelMessage],
        *,
        draft_ids=(),
        queued: bool = False,
        answer_to: str | None = None,
        profile_id: str,
        actor_id: str,
        tenant_id: str,
    ) -> None:
        """身份领取与原生输入同事务落盘，不留下只有领取记录的孤立回合。"""
        draft_ids = draft_ids or self.selected_drafts(conversation_id)
        try:
            with self.db._connect() as conn, conn:
                conn.execute("BEGIN IMMEDIATE")
                inbox_messages = list(messages)
                if answer_to is not None:
                    question_text = self._answer_question(conn, conversation_id, answer_to, message_id, inbox_messages)
                    if inbox_messages:
                        answer_meta = {
                            **(inbox_messages[-1].metadata or {}),
                            "answer_to": answer_to,
                            **({"answer_to_question": question_text} if question_text else {}),
                        }
                        inbox_messages[-1] = dataclasses.replace(inbox_messages[-1], metadata=answer_meta)
                encoded = ModelMessagesTypeAdapter.dump_json(inbox_messages)
                conn.execute(
                    """INSERT INTO ai_chat_turn_claims
                    (claim_id,conversation_id,client_message_id,profile_id,actor_id,tenant_id,status,claimed_at)
                    VALUES(?,?,?,?,?,?,'claimed',?)""",
                    (
                        f"claim_{uuid4().hex}",
                        conversation_id,
                        message_id,
                        profile_id,
                        actor_id,
                        tenant_id,
                        utc_now(),
                    ),
                )
                conn.execute(
                    "INSERT INTO ai_chat_inbox(conversation_id,message_id,messages_json,target_draft_ids,created_at,status) VALUES(?,?,?,?,?,?)",
                    (
                        conversation_id,
                        message_id,
                        encoded,
                        json.dumps(list(draft_ids)),
                        utc_now(), "answer" if answer_to is not None else "queued" if queued else "received",
                    ),
                )
        except sqlite3.IntegrityError:
            raise AiChatTurnAlreadyAcceptedError("本轮消息已经被接收。") from None

    def start_manual_action(
        self, conversation_id: str, message: ModelMessage, scope: dict[str, Any], *,
        profile_id: str, actor_id: str, tenant_id: str,
    ) -> None:
        """领取页面操作并保存真实用户输入。已接收的操作不会进入模型投递队列。"""
        encoded = canonical_model_messages_json([message], stored=False)
        history_blob = pack_message_history(encoded)
        now = utc_now()
        try:
            with self.db._connect() as conn, conn:
                conn.execute("BEGIN IMMEDIATE")
                if conn.execute("SELECT 1 FROM ai_chat_turn_claims WHERE conversation_id=?",
                                (conversation_id,)).fetchone():
                    raise AiChatTurnAlreadyAcceptedError("该对话已接收输入。")
                conn.execute(
                    """INSERT INTO pydantic_message_histories
                    (conversation_id,messages_json,history_version,created_at,updated_at) VALUES(?,?,1,?,?)""",
                    (conversation_id, history_blob, now, now),
                )
                conn.execute(
                    """INSERT INTO ai_chat_turn_claims
                    (claim_id,conversation_id,client_message_id,profile_id,actor_id,tenant_id,status,claimed_at)
                    VALUES(?,?,?,?,?,?,'claimed',?)""",
                    (f"claim_{uuid4().hex}", conversation_id, conversation_id, profile_id, actor_id, tenant_id, now),
                )
                draft_ids = [scope["draft_id"]] if scope.get("draft_id") else []
                conn.execute(
                    """INSERT INTO ai_chat_inbox
                    (conversation_id,message_id,messages_json,target_draft_ids,created_at,status)
                    VALUES(?,?,?,?,?,'applied')""",
                    (conversation_id, conversation_id, encoded, json.dumps(draft_ids), now),
                )
                conn.execute(
                    """INSERT INTO ai_tool_receipts
                    (conversation_id,tool_call_id,tool_name,arguments_json,status,updated_at)
                    VALUES(?,?,'manual_ai_action',?,'executing',?)""",
                    (conversation_id, conversation_id, json.dumps(scope, ensure_ascii=False), now),
                )
        except sqlite3.IntegrityError:
            raise AiChatTurnAlreadyAcceptedError("该对话已接收输入。") from None
        self.notify_changed(conversation_id)

    def update_manual_progress(self, conversation_id: str, progress: dict[str, Any]) -> None:
        """只更新进行中的页面操作，终态仍由 finish_manual_action 提交。"""
        now = utc_now()
        with self.db._connect() as conn, conn:
            changed = conn.execute(
                """UPDATE ai_tool_receipts SET output_json=?,updated_at=?
                WHERE conversation_id=? AND tool_call_id=? AND tool_name='manual_ai_action' AND status='executing'""",
                (json.dumps(progress, ensure_ascii=False), now, conversation_id, conversation_id),
            ).rowcount
            if not changed:
                return
            conn.execute(
                """UPDATE pydantic_message_histories SET history_version=history_version+1,updated_at=?
                WHERE conversation_id=?""", (now, conversation_id),
            )
        self.notify_changed(conversation_id)

    def finish_manual_action(self, conversation_id: str, receipt: dict[str, Any]) -> None:
        """在同一事务提交回执和普通对话版本，重新打开时可读到完整状态。"""
        state = receipt["state"]
        terminal = (
            "cancelled" if state == "cancelled" else
            "failed" if state in ("failed", "unknown") else "completed"
        )
        now = utc_now()
        with self.db._connect() as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            changed = conn.execute(
                """UPDATE ai_tool_receipts SET status='completed',output_json=?,updated_at=?
                WHERE conversation_id=? AND tool_call_id=? AND tool_name='manual_ai_action' AND status='executing'""",
                (json.dumps(receipt, ensure_ascii=False), now, conversation_id, conversation_id),
            ).rowcount
            if not changed:
                return
            conn.execute(
                """UPDATE ai_chat_turn_claims SET status=?,finished_at=?
                WHERE conversation_id=? AND client_message_id=? AND status='claimed'""",
                (terminal, now, conversation_id, conversation_id),
            )
            conn.execute(
                """UPDATE pydantic_message_histories SET history_version=history_version+1,updated_at=?
                WHERE conversation_id=?""",
                (now, conversation_id),
            )

    @staticmethod
    def _answer_question(conn, conversation_id, call_id, message_id, messages) -> str:
        from erp_web.services.chat_images import prompt_summary

        row = conn.execute(
            "SELECT requests_json,results_json FROM ai_deferred_requests WHERE conversation_id=?", (conversation_id,),
        ).fetchone()
        if row:
            requests = _REQUESTS.validate_json(row[0])
            results = _RESULTS.validate_json(row[1])
            matched = next(
                (call for call in requests.calls if call.tool_call_id == call_id and call.tool_name == "request_user_input"),
                None,
            )
            if call_id not in results.calls and matched is not None:
                # 将真实答复与原问题配对，多项倒序回答时模型仍能区分。
                results.calls[call_id] = {"user_message_id": message_id, "answer": prompt_summary(messages)}
                conn.execute("UPDATE ai_deferred_requests SET results_json=? WHERE conversation_id=?",
                             (_RESULTS.dump_json(results), conversation_id))
                args = matched.args_as_dict()
                return "\n".join(
                    part for part in (str(args.get("title") or "").strip(), str(args.get("question") or "").strip()) if part
                )
        raise UserInputNotPending("这项提问已处理或已失效，请查看当前待办。")

    def cancel_pending_work(self, conversation_id: str, *, preserve_queue: bool = False) -> None:
        """撤下未执行的领域任务和恢复请求；已发出的操作继续保留真实回执。"""
        with self.db._connect() as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            self._cancel_work(conn, conversation_id, preserve_queue=preserve_queue)
        self.notify_changed(conversation_id)

    @staticmethod
    def _cancel_work(conn, conversation_id: str, *, preserve_queue: bool):
        output = json.dumps({"ok": False, "error": {
            "code": "OPERATION_CANCELLED", "message": "用户已停止，本次工具未执行。",
        }}, ensure_ascii=False)
        conn.execute(
            "UPDATE ai_tool_receipts SET status='completed',output_json=?,updated_at=? WHERE conversation_id=? AND status IN ('queued','waiting_desktop')",
            (output, utc_now(), conversation_id),
        )
        conn.execute("DELETE FROM ai_deferred_requests WHERE conversation_id=?", (conversation_id,))
        conn.execute("UPDATE ai_chat_inbox SET status='failed' WHERE conversation_id=? AND status IN ('received','answer')", (conversation_id,))
        if not preserve_queue:
            conn.execute("UPDATE ai_chat_inbox SET status='failed' WHERE conversation_id=? AND status IN ('queued','routing','replacement')",
                         (conversation_id,))
        conn.execute(
            """UPDATE ai_chat_turn_claims SET status='cancelled',finished_at=? WHERE conversation_id=? AND status='claimed'
            AND client_message_id NOT IN (SELECT message_id FROM ai_chat_inbox WHERE conversation_id=?
            AND status IN ('queued','routing','replacement'))""",
            (utc_now(), conversation_id, conversation_id),
        )

    def release_queue(self, conversation_id):
        """只在前一轮及其 Deferred 结束后投递普通排队项。"""
        with self.db._connect() as conn, conn:
            conn.execute("""UPDATE ai_chat_inbox SET status='received' WHERE sequence=(
                SELECT MIN(sequence) FROM ai_chat_inbox WHERE conversation_id=? AND status='queued')
                AND NOT EXISTS (SELECT 1 FROM ai_chat_inbox WHERE conversation_id=? AND status='received')""",
                (conversation_id, conversation_id))

    def release_replacement(self, conversation_id):
        with self.db._connect() as conn, conn:
            return conn.execute("UPDATE ai_chat_inbox SET status='received' WHERE conversation_id=? AND status='replacement'",
                                (conversation_id,)).rowcount

    def cancel_input(self, conversation_id: str, message_id: str, *, profile_id: str, actor_id: str, tenant_id: str) -> None:
        """取消先于发送请求到达时，使用现有幂等领取记录阻止该消息迟到后启动。"""
        with self.db._connect() as conn, conn:
            conn.execute(
                """INSERT INTO ai_chat_turn_claims
                (claim_id,conversation_id,client_message_id,profile_id,actor_id,tenant_id,status,claimed_at,finished_at)
                VALUES(?,?,?,?,?,?,'cancelled',?,?) ON CONFLICT(conversation_id,client_message_id) DO NOTHING""",
                (f"claim_{uuid4().hex}", conversation_id, message_id, profile_id, actor_id, tenant_id, utc_now(), utc_now()),
            )

    def fail_unconsumed(self, conversation_id: str) -> None:
        with self.db._connect() as conn, conn:
            conn.execute(
                "UPDATE ai_chat_inbox SET status='failed' WHERE conversation_id=? AND status IN ('received','answer')",
                (conversation_id,),
            )

    def mark_unknown(self, conversation_id: str, call_id: str) -> None:
        self.finish(
            conversation_id,
            call_id,
            {
                "ok": False,
                "error": {
                    "code": "TOOL_OUTCOME_UNKNOWN",
                    "message": "执行未取得可靠回执；操作可能已经生效，请先查询业务或平台状态。",
                    "retryable": False,
                    "details": {"outcome_unknown": True},
                },
            },
        )

    def change_queued_input(self, conversation_id, message_id, *, action, deferred_wait=False):
        """与原生领取竞争同一条记录；删除保留幂等身份并清除输入内容。"""
        with self.db._connect() as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM ai_chat_inbox WHERE conversation_id=? AND message_id=?",
                               (conversation_id, message_id)).fetchone()
            if row is None or (row["status"] != "queued" and not (deferred_wait and row["status"] == "received")):
                return None
            if action == "delete":
                conn.execute("UPDATE ai_chat_inbox SET status='removed',messages_json=?,target_draft_ids='[]' WHERE sequence=?",
                             (b"[]", row["sequence"]))
                conn.execute("UPDATE ai_chat_turn_claims SET status='cancelled',finished_at=? WHERE conversation_id=? AND client_message_id=?",
                             (utc_now(), conversation_id, message_id))
            else:
                conn.execute("UPDATE ai_chat_inbox SET status='routing' WHERE sequence=?", (row["sequence"],))
            return dict(row)

    def restore_queued_input(self, sequence: int) -> bool:
        with self.db._connect() as conn, conn:
            return bool(conn.execute("UPDATE ai_chat_inbox SET status='queued' WHERE sequence=? AND status='routing'",
                                     (sequence,)).rowcount)

    def active_input_id(self, conversation_id: str) -> str | None:
        with self.db._connect() as conn:
            row = conn.execute("""SELECT i.message_id FROM ai_chat_inbox i JOIN ai_chat_turn_claims c
                ON c.conversation_id=i.conversation_id AND c.client_message_id=i.message_id
                WHERE i.conversation_id=? AND i.status IN ('applied','received') AND c.status='claimed'
                ORDER BY sequence DESC LIMIT 1""", (conversation_id,)).fetchone()
        return row[0] if row else None

    def parallel_runs(self, root_id: str) -> list[str]:
        with self.db._connect() as conn:
            return [row[0] for row in conn.execute(
                """SELECT conversation_id FROM ai_chat_turn_claims WHERE conversation_id GLOB ?
                GROUP BY conversation_id ORDER BY MIN(claimed_at), conversation_id""", (reply_prefix(root_id) + "*",),
            )]

    def dispatch_queued_input(self, row, target, messages, obsolete_scopes):
        """消息交接与撤下旧审批/未执行的任务在同一事务内完成。"""
        origin, message_id = row["conversation_id"], row["message_id"]
        same_scope = target == origin
        target_status = "replacement" if obsolete_scopes else "received"
        with self.db._connect() as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            moved = conn.execute("UPDATE ai_chat_inbox SET status=? WHERE sequence=? AND status='routing'",
                                 (target_status if same_scope else "parallel", row["sequence"])).rowcount
            if not moved:
                return False
            if not same_scope:
                conn.execute("""INSERT INTO ai_chat_turn_claims
                    (claim_id,conversation_id,client_message_id,profile_id,actor_id,tenant_id,status,claimed_at)
                    SELECT ?,?,client_message_id,profile_id,actor_id,tenant_id,'claimed',claimed_at
                    FROM ai_chat_turn_claims WHERE conversation_id=? AND client_message_id=?""",
                    (f"claim_{uuid4().hex}", target, origin, message_id))
                conn.execute("""INSERT INTO ai_chat_inbox(conversation_id,message_id,messages_json,target_draft_ids,created_at,status)
                    VALUES(?,?,?,?,?,?)""", (target, message_id, ModelMessagesTypeAdapter.dump_json(messages),
                                             row["target_draft_ids"], row["created_at"], target_status))
                conn.execute("""UPDATE ai_chat_turn_claims SET status='completed',finished_at=?
                    WHERE conversation_id=? AND client_message_id=?""", (utc_now(), origin, message_id))
            for scope in obsolete_scopes:
                self._cancel_work(conn, scope, preserve_queue=True)
            return True

    def inbox(self, conversation_id: str, *, include_queued: bool = False, include_answers: bool = False) -> list[dict[str, Any]]:
        with self.db._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM ai_chat_inbox WHERE conversation_id=? AND (status='received' OR (? AND status='answer') OR (? AND status IN ('queued','routing','replacement'))) ORDER BY sequence",
                (conversation_id, include_answers, include_queued),
            ).fetchall()
        return [dict(row) for row in rows]

    def input_desktop_connection(self, conversation_id: str, message_id: str) -> str:
        """只从该对话的私有收件记录恢复来源，历史和展示只引用消息 ID。"""
        with self.db._connect() as conn:
            row = conn.execute(
                "SELECT messages_json FROM ai_chat_inbox WHERE conversation_id=? AND message_id=?",
                (conversation_id, message_id),
            ).fetchone()
        if not row:
            return ""
        messages = ModelMessagesTypeAdapter.validate_json(row["messages_json"])
        return str((messages[-1].metadata or {}).get("desktop_connection") or "") if messages else ""

    def user_facts(self, conversation_id: str) -> list[dict[str, Any]]:
        from erp_web.services.chat_images import prompt_summary

        with self.db._connect() as conn:
            rows = conn.execute(
                "SELECT message_id,messages_json,target_draft_ids,status FROM ai_chat_inbox WHERE conversation_id=? AND status NOT IN ('removed','queued','routing','parallel','replacement') ORDER BY sequence DESC LIMIT 50",
                (conversation_id,),
            ).fetchall()
        # 按时间顺序还原实体范围：普通消息携带的 page_context 草稿及回答 request_user_input 卡片时
        # 继承当前活动页面草稿范围（不改写显式授权 selected_drafts），避免用户点击卡片选项后被来源校验误拒。
        active_page_drafts: list[str] = []
        prior_user_tokens: set[str] = set()
        facts: list[dict[str, Any]] = []
        for row in reversed(rows):
            decoded = ModelMessagesTypeAdapter.validate_json(row["messages_json"])
            meta = (decoded[-1].metadata or {}) if decoded else {}
            text = prompt_summary(decoded)[:4000]
            explicit = list(json.loads(row["target_draft_ids"]))
            page_drafts = _page_context_draft_ids(meta.get("page_context"))
            is_answer = bool(meta.get("answer_to")) or row["status"] == "answer"
            if not is_answer:
                active_page_drafts = list(page_drafts)
                draft_ids = list(dict.fromkeys([*explicit, *page_drafts]))
            else:
                inherited = page_drafts or active_page_drafts
                question_text = str(meta.get("answer_to_question") or "")
                # 仅接受前序真实用户消息中也出现过的草稿标识，防止模型在提问文案中注入未授权草稿。
                question_mentioned = [
                    tok for tok in _FACT_ID_TOKEN_RE.findall(question_text) if tok in prior_user_tokens
                ]
                draft_ids = list(dict.fromkeys([*explicit, *inherited, *question_mentioned]))
            prior_user_tokens.update(_FACT_ID_TOKEN_RE.findall(text))
            facts.append({
                "message_id": row["message_id"],
                "draft_ids": draft_ids,
                "text": text,
            })
        return facts

    def selected_drafts(self, conversation_id: str) -> tuple[str, ...]:
        with self.db._connect() as conn:
            row = conn.execute(
                "SELECT target_draft_ids FROM ai_chat_inbox WHERE conversation_id=? AND status NOT IN ('removed','queued','parallel','routing','replacement') AND target_draft_ids!='[]' ORDER BY sequence DESC LIMIT 1",
                (conversation_id,),
            ).fetchone()
        return tuple(json.loads(row[0])) if row else ()

    def receipt(self, conversation_id: str, call_id: str) -> dict[str, Any] | None:
        with self.db._connect() as conn:
            row = conn.execute(
                "SELECT * FROM ai_tool_receipts WHERE conversation_id=? AND tool_call_id=?",
                (conversation_id, call_id),
            ).fetchone()
        return dict(row) if row else None

    def unresolved_outcome(
        self, conversation_id: str, tool_name: str, arguments: dict[str, Any]
    ) -> dict[str, Any] | None:
        """新 call_id 也不能绕过同一操作尚未对账的未知回执。"""
        with self.db._connect() as conn:
            rows = conn.execute(
                "SELECT arguments_json,output_json,status FROM ai_tool_receipts WHERE conversation_id=? AND tool_name=? AND (output_json IS NOT NULL OR status='executing')",
                (conversation_id, tool_name),
            ).fetchall()
        for row in rows:
            if json.loads(row["arguments_json"]) != arguments:
                continue
            if row["status"] == "executing":
                return {"ok": False, "error": {
                    "code": "TOOL_OUTCOME_UNKNOWN",
                    "message": "相同操作仍在执行或等待回执，本次未重复提交。",
                    "details": {"outcome_unknown": True},
                }}
            output = json.loads(row["output_json"])
            if (
                json.loads(row["arguments_json"]) == arguments
                and isinstance(output, dict)
                and output.get("error", {}).get("details", {}).get("outcome_unknown")
            ):
                return output
        return None

    def touch_job(self, conversation_id: str, call_id: str) -> None:
        with self.db._connect() as conn, conn:
            conn.execute(
                "UPDATE ai_tool_receipts SET updated_at=? WHERE conversation_id=? AND tool_call_id=?",
                (utc_now(), conversation_id, call_id),
            )

    def begin_write(
        self,
        conversation_id: str,
        call_id: str,
        tool_name: str,
        arguments: dict[str, Any],
        *, execution_metadata: dict[str, Any] | None = None,
    ) -> bool:
        with self.db._connect() as conn:
            with conn:
                cursor = conn.execute(
                    """INSERT INTO ai_tool_receipts(conversation_id,tool_call_id,tool_name,arguments_json,execution_json,status,updated_at)
                    VALUES(?,?,?,?,?,'executing',?) ON CONFLICT(conversation_id,tool_call_id) DO NOTHING""",
                    (
                        conversation_id,
                        call_id,
                        tool_name,
                        json.dumps(arguments, ensure_ascii=False),
                        json.dumps(execution_metadata or {}, ensure_ascii=False),
                        utc_now(),
                    ),
                )
                return bool(cursor.rowcount)

    def claim_job(self, conversation_id: str, call_id: str) -> bool:
        with self.db._connect() as conn:
            with conn:
                return bool(
                    conn.execute(
                        "UPDATE ai_tool_receipts SET status='executing',updated_at=? WHERE conversation_id=? AND tool_call_id=? AND status='queued'",
                        (utc_now(), conversation_id, call_id),
                    ).rowcount
                )

    def finish(
        self, conversation_id: str, call_id: str, output: Any, *, job: bool = False
    ) -> None:
        with self.db._connect() as conn:
            with conn:
                conn.execute(
                    "UPDATE ai_tool_receipts SET status=?,output_json=?,job_json=?,updated_at=? WHERE conversation_id=? AND tool_call_id=?",
                    (
                        "waiting_job" if job else "completed",
                        json.dumps(output, ensure_ascii=False),
                        json.dumps(output, ensure_ascii=False) if job else None,
                        utc_now(),
                        conversation_id,
                        call_id,
                    ),
                )

    def work(self) -> list[dict[str, Any]]:
        with self.db._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM ai_tool_receipts WHERE status IN ('queued','waiting_job') ORDER BY updated_at LIMIT 100"
            ).fetchall()
        return [dict(row) for row in rows]

    def waiting_desktop(self) -> list[dict[str, Any]]:
        with self.db._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM ai_tool_receipts WHERE status='waiting_desktop' ORDER BY updated_at LIMIT 100"
            ).fetchall()
        return [dict(row) for row in rows]

    def bind_desktop_calls(
        self,
        conversation_id: str,
        call_ids: Sequence[str] | None = None,
        *,
        connection_id: str = "",
        session_hash: str = "",
        delegated: bool = False,
    ) -> int:
        """为等待桌面的 Deferred 调用绑定可用桌面连接并释放进入执行队列。"""
        now = utc_now()
        requested = {str(cid) for cid in call_ids if str(cid or "").strip()} if call_ids else None
        updated = 0
        with self.db._connect() as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            rows = conn.execute(
                "SELECT tool_call_id,execution_json FROM ai_tool_receipts WHERE conversation_id=? AND status='waiting_desktop'",
                (conversation_id,),
            ).fetchall()
            for row in rows:
                call_id = str(row["tool_call_id"])
                if requested is not None and call_id not in requested:
                    continue
                meta = json.loads(row["execution_json"] or "{}")
                meta["desktop_connection"] = "" if delegated else str(connection_id or "")
                meta["desktop_session_hash"] = "" if delegated else str(session_hash or "")
                meta["desktop_delegated"] = bool(delegated)
                meta["desktop_bound_at"] = now
                changed = conn.execute(
                    "UPDATE ai_tool_receipts SET status='queued',execution_json=?,updated_at=? WHERE conversation_id=? AND tool_call_id=? AND status='waiting_desktop'",
                    (json.dumps(meta, ensure_ascii=False), now, conversation_id, call_id),
                ).rowcount
                updated += int(changed or 0)
        if updated:
            self.notify_changed(conversation_id)
        return updated

    def fail_desktop_calls(
        self,
        conversation_id: str,
        call_ids: Sequence[str] | None = None,
        *,
        reason: str = "",
    ) -> int:
        """启动或连接桌面端失败/超时/取消时，将等待桌面的调用结算为明确失败以回传给 AI。"""
        now = utc_now()
        requested = {str(cid) for cid in call_ids if str(cid or "").strip()} if call_ids else None
        updated = 0
        with self.db._connect() as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            rows = conn.execute(
                "SELECT tool_call_id,execution_json FROM ai_tool_receipts WHERE conversation_id=? AND status='waiting_desktop'",
                (conversation_id,),
            ).fetchall()
            for row in rows:
                call_id = str(row["tool_call_id"])
                if requested is not None and call_id not in requested:
                    continue
                meta = json.loads(row["execution_json"] or "{}")
                output = desktop_launch_failure_output(conversation_id, call_id, meta, reason=reason)
                changed = conn.execute(
                    "UPDATE ai_tool_receipts SET status='completed',output_json=?,updated_at=? WHERE conversation_id=? AND tool_call_id=? AND status='waiting_desktop'",
                    (json.dumps(output, ensure_ascii=False), now, conversation_id, call_id),
                ).rowcount
                updated += int(changed or 0)
        if updated:
            self.notify_changed(conversation_id)
        return updated

    def conversations(self) -> list[str]:
        with self.db._connect() as conn:
            rows = conn.execute(
                "SELECT conversation_id FROM ai_deferred_requests UNION SELECT conversation_id FROM ai_chat_inbox WHERE status='received'"
            ).fetchall()
        return [str(row[0]) for row in rows]

    def mark_interrupted_writes(self) -> int:
        """进程重启后不盲目重发；未知副作用保留调用与参数供领域对账。"""
        output = json.dumps(
            {
                "ok": False,
                "error": {
                    "code": "TOOL_OUTCOME_UNKNOWN",
                    "message": "进程在工具执行期间退出；操作可能已经完成，须先查询业务或平台回执。",
                    "retryable": False,
                    "details": {"outcome_unknown": True},
                },
            },
            ensure_ascii=False,
        )
        with self.db._connect() as conn:
            with conn:
                conn.execute("UPDATE ai_chat_inbox SET status='queued' WHERE status='routing'")
                conn.execute("UPDATE ai_chat_inbox SET status='received' WHERE status='replacement'")
                conn.execute("""UPDATE ai_chat_inbox SET status='received' WHERE sequence IN (
                    SELECT MIN(sequence) FROM ai_chat_inbox WHERE status='queued' GROUP BY conversation_id)
                    AND conversation_id NOT IN (SELECT conversation_id FROM ai_deferred_requests)
                    AND conversation_id NOT IN (SELECT conversation_id FROM ai_chat_inbox WHERE status='received')""")
                conn.execute(
                    """UPDATE ai_chat_turn_claims SET status='failed',error_code='TOOL_OUTCOME_UNKNOWN',finished_at=?
                    WHERE status='claimed' AND conversation_id IN (SELECT conversation_id FROM ai_tool_receipts WHERE status='executing')
                    AND conversation_id NOT IN (SELECT conversation_id FROM ai_deferred_requests)
                    AND NOT EXISTS (SELECT 1 FROM ai_chat_inbox i WHERE i.conversation_id=ai_chat_turn_claims.conversation_id
                        AND i.message_id=ai_chat_turn_claims.client_message_id AND i.status IN ('received','queued'))""",
                    (utc_now(),),
                )
                return conn.execute(
                    "UPDATE ai_tool_receipts SET status='completed',output_json=?,updated_at=? WHERE status='executing'",
                    (output, utc_now()),
                ).rowcount
