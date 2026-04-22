from __future__ import annotations

import json
import os
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def default_snapshot_db_path() -> Path:
    explicit = os.getenv("QGIS_MCP_SNAPSHOT_DB")
    if explicit:
        return Path(explicit).expanduser()
    return Path(__file__).resolve().parents[1] / "runtime" / "preview" / "snapshots.sqlite3"


class SnapshotStore:
    def __init__(self, db_path: str | Path | None = None):
        self.db_path = Path(db_path).expanduser() if db_path else default_snapshot_db_path()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._initialize()

    def close(self):
        with self._lock:
            self._conn.close()

    def save_qgis_bootstrap(self, payload: dict[str, Any]) -> dict[str, str]:
        return self._insert_payload("qgis_bootstrap_snapshots", payload)

    def get_latest_qgis_bootstrap(self) -> dict[str, Any] | None:
        return self._fetch_latest_payload("qgis_bootstrap_snapshots")

    def save_business_plan(self, payload: dict[str, Any]) -> dict[str, str]:
        return self._insert_payload("business_plan_snapshots", payload)

    def get_latest_business_plan(self) -> dict[str, Any] | None:
        return self._fetch_latest_payload("business_plan_snapshots")

    def save_qgis_snapshot(
        self,
        request_payload: dict[str, Any],
        payload: dict[str, Any],
        png_bytes: bytes,
    ) -> dict[str, str]:
        snapshot_id = uuid.uuid4().hex
        created_at = self._utc_now()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO qgis_preview_snapshots (
                    snapshot_id,
                    created_at,
                    request_json,
                    payload_json,
                    png_blob
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (
                    snapshot_id,
                    created_at,
                    self._to_json(request_payload),
                    self._to_json(payload),
                    sqlite3.Binary(png_bytes),
                ),
            )
            self._conn.commit()
        return {"snapshot_id": snapshot_id, "created_at": created_at}

    def get_qgis_snapshot(self, snapshot_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                """
                SELECT snapshot_id, created_at, request_json, payload_json, png_blob
                FROM qgis_preview_snapshots
                WHERE snapshot_id = ?
                """,
                (snapshot_id,),
            ).fetchone()
        return self._preview_row_to_record(row)

    def get_latest_qgis_snapshot(self) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                """
                SELECT snapshot_id, created_at, request_json, payload_json, png_blob
                FROM qgis_preview_snapshots
                ORDER BY created_at DESC, rowid DESC
                LIMIT 1
                """
            ).fetchone()
        return self._preview_row_to_record(row)

    def get_latest_qgis_snapshot_meta(self) -> dict[str, str] | None:
        return self._fetch_latest_meta("qgis_preview_snapshots")

    def get_latest_business_plan_meta(self) -> dict[str, str] | None:
        return self._fetch_latest_meta("business_plan_snapshots")

    def _initialize(self):
        with self._lock:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS qgis_bootstrap_snapshots (
                    snapshot_id TEXT PRIMARY KEY,
                    created_at TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_qgis_bootstrap_created_at
                    ON qgis_bootstrap_snapshots (created_at DESC);

                CREATE TABLE IF NOT EXISTS qgis_preview_snapshots (
                    snapshot_id TEXT PRIMARY KEY,
                    created_at TEXT NOT NULL,
                    request_json TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    png_blob BLOB NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_qgis_preview_created_at
                    ON qgis_preview_snapshots (created_at DESC);

                CREATE TABLE IF NOT EXISTS business_plan_snapshots (
                    snapshot_id TEXT PRIMARY KEY,
                    created_at TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_business_plan_created_at
                    ON business_plan_snapshots (created_at DESC);
                """
            )
            self._conn.commit()

    def _insert_payload(self, table_name: str, payload: dict[str, Any]) -> dict[str, str]:
        snapshot_id = uuid.uuid4().hex
        created_at = self._utc_now()
        with self._lock:
            self._conn.execute(
                "INSERT INTO {0} (snapshot_id, created_at, payload_json) VALUES (?, ?, ?)".format(table_name),
                (snapshot_id, created_at, self._to_json(payload)),
            )
            self._conn.commit()
        return {"snapshot_id": snapshot_id, "created_at": created_at}

    def _fetch_latest_payload(self, table_name: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT snapshot_id, created_at, payload_json FROM {0} ORDER BY created_at DESC, rowid DESC LIMIT 1".format(
                    table_name
                )
            ).fetchone()
        if row is None:
            return None
        return {
            "snapshot_id": row["snapshot_id"],
            "created_at": row["created_at"],
            "payload": json.loads(row["payload_json"]),
        }

    def _fetch_latest_meta(self, table_name: str) -> dict[str, str] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT snapshot_id, created_at FROM {0} ORDER BY created_at DESC, rowid DESC LIMIT 1".format(
                    table_name
                )
            ).fetchone()
        if row is None:
            return None
        return {
            "snapshot_id": row["snapshot_id"],
            "created_at": row["created_at"],
        }

    def _preview_row_to_record(self, row: sqlite3.Row | None) -> dict[str, Any] | None:
        if row is None:
            return None
        return {
            "snapshot_id": row["snapshot_id"],
            "created_at": row["created_at"],
            "request": json.loads(row["request_json"]),
            "payload": json.loads(row["payload_json"]),
            "png_bytes": bytes(row["png_blob"]),
        }

    def _to_json(self, payload: dict[str, Any]) -> str:
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))

    def _utc_now(self) -> str:
        return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


__all__ = ["SnapshotStore", "default_snapshot_db_path"]
