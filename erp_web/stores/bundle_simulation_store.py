"""账号空间内的组合方案批量模拟核价记录存储。

独立 SQLite 文件（bundle-simulations.sqlite3），不修改 erp.sqlite3 schema、商品主档或草稿报价。
"""

from __future__ import annotations

from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
from typing import Any

MAX_SIMULATIONS_PER_DRAFT = 20


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


class BundleSimulationStore:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as conn, conn:
            conn.execute(
                """CREATE TABLE IF NOT EXISTS bundle_simulations (
                    simulation_id TEXT PRIMARY KEY,
                    draft_id TEXT NOT NULL,
                    product_id TEXT NOT NULL,
                    product_updated_at TEXT NOT NULL,
                    draft_updated_at TEXT NOT NULL,
                    environment_fingerprint TEXT NOT NULL,
                    configuration_fingerprint TEXT NOT NULL,
                    pricing_basis_fingerprint TEXT NOT NULL,
                    target_keys_json TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )"""
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_bundle_simulations_draft_created "
                "ON bundle_simulations(draft_id, created_at DESC)"
            )

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        return conn

    def save(
        self,
        *,
        simulation_id: str,
        draft_id: str,
        product_id: str,
        product_updated_at: str,
        draft_updated_at: str,
        environment_fingerprint: str,
        configuration_fingerprint: str,
        pricing_basis_fingerprint: str,
        target_keys: list[str],
        payload: dict[str, Any],
    ) -> str:
        created_at = str(payload.get("created_at") or _utc_now())
        encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        keys_json = json.dumps(list(target_keys), ensure_ascii=False)
        with closing(self._connect()) as conn, conn:
            conn.execute(
                """INSERT INTO bundle_simulations (
                    simulation_id, draft_id, product_id, product_updated_at, draft_updated_at,
                    environment_fingerprint, configuration_fingerprint, pricing_basis_fingerprint,
                    target_keys_json, payload_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    simulation_id,
                    draft_id,
                    product_id,
                    product_updated_at,
                    draft_updated_at,
                    environment_fingerprint,
                    configuration_fingerprint,
                    pricing_basis_fingerprint,
                    keys_json,
                    encoded,
                    created_at,
                ),
            )
            conn.execute(
                """DELETE FROM bundle_simulations
                WHERE draft_id = ? AND simulation_id NOT IN (
                    SELECT simulation_id FROM bundle_simulations
                    WHERE draft_id = ?
                    ORDER BY created_at DESC, rowid DESC
                    LIMIT ?
                )""",
                (draft_id, draft_id, MAX_SIMULATIONS_PER_DRAFT),
            )
        return created_at

    def get(self, draft_id: str, simulation_id: str = "") -> dict[str, Any] | None:
        with closing(self._connect()) as conn:
            if simulation_id:
                row = conn.execute(
                    "SELECT * FROM bundle_simulations WHERE draft_id = ? AND simulation_id = ?",
                    (draft_id, simulation_id),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT * FROM bundle_simulations WHERE draft_id = ? "
                    "ORDER BY created_at DESC, rowid DESC LIMIT 1",
                    (draft_id,),
                ).fetchone()
        if row is None:
            return None
        return self._row_to_record(row)

    def list_for_draft(self, draft_id: str, *, limit: int = 10) -> list[dict[str, Any]]:
        safe_limit = max(1, min(int(limit), MAX_SIMULATIONS_PER_DRAFT))
        with closing(self._connect()) as conn:
            rows = conn.execute(
                """SELECT simulation_id, draft_id, product_id, product_updated_at, draft_updated_at,
                target_keys_json, created_at
                FROM bundle_simulations
                WHERE draft_id = ?
                ORDER BY created_at DESC, rowid DESC
                LIMIT ?""",
                (draft_id, safe_limit),
            ).fetchall()
        return [
            {
                "simulation_id": str(row["simulation_id"]),
                "draft_id": str(row["draft_id"]),
                "product_id": str(row["product_id"]),
                "product_updated_at": str(row["product_updated_at"]),
                "draft_updated_at": str(row["draft_updated_at"]),
                "target_keys": json.loads(row["target_keys_json"]),
                "created_at": str(row["created_at"]),
            }
            for row in rows
        ]

    @staticmethod
    def _row_to_record(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "simulation_id": str(row["simulation_id"]),
            "draft_id": str(row["draft_id"]),
            "product_id": str(row["product_id"]),
            "product_updated_at": str(row["product_updated_at"]),
            "draft_updated_at": str(row["draft_updated_at"]),
            "environment_fingerprint": str(row["environment_fingerprint"]),
            "configuration_fingerprint": str(row["configuration_fingerprint"]),
            "pricing_basis_fingerprint": str(row["pricing_basis_fingerprint"]),
            "target_keys": json.loads(row["target_keys_json"]),
            "payload": json.loads(row["payload_json"]),
            "created_at": str(row["created_at"]),
        }


__all__ = ["BundleSimulationStore", "MAX_SIMULATIONS_PER_DRAFT"]
