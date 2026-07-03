import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone


SCHEMA = """
PRAGMA foreign_keys=ON;
CREATE TABLE IF NOT EXISTS farms (
  farm_id TEXT PRIMARY KEY,
  name TEXT NOT NULL UNIQUE,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS fields (
  field_id TEXT PRIMARY KEY,
  farm_id TEXT NOT NULL REFERENCES farms(farm_id),
  name TEXT NOT NULL,
  source_name TEXT NOT NULL,
  source_sha256 TEXT NOT NULL,
  geometry_json TEXT NOT NULL,
  geometry_sha256 TEXT NOT NULL,
  area_ha REAL NOT NULL,
  crs_original TEXT NOT NULL,
  imported_at TEXT NOT NULL,
  UNIQUE(farm_id, geometry_sha256)
);
CREATE TABLE IF NOT EXISTS scenes (
  scene_id TEXT PRIMARY KEY,
  provider TEXT NOT NULL,
  external_id TEXT NOT NULL,
  acquisition_time TEXT NOT NULL,
  processing_baseline TEXT,
  cloud_cover_catalog REAL,
  source_url TEXT NOT NULL,
  metadata_json TEXT NOT NULL,
  discovered_at TEXT NOT NULL,
  UNIQUE(provider, external_id)
);
CREATE TABLE IF NOT EXISTS jobs (
  job_id TEXT PRIMARY KEY,
  job_key TEXT NOT NULL UNIQUE,
  provider TEXT NOT NULL,
  state TEXT NOT NULL,
  parameters_json TEXT NOT NULL,
  requested_at TEXT NOT NULL,
  started_at TEXT,
  completed_at TEXT,
  error TEXT,
  result_json TEXT
);
CREATE TABLE IF NOT EXISTS job_scenes (
  job_id TEXT NOT NULL REFERENCES jobs(job_id),
  scene_id TEXT NOT NULL REFERENCES scenes(scene_id),
  state TEXT NOT NULL,
  error TEXT,
  PRIMARY KEY(job_id, scene_id)
);
CREATE TABLE IF NOT EXISTS assets (
  asset_id TEXT PRIMARY KEY,
  field_id TEXT NOT NULL REFERENCES fields(field_id),
  scene_id TEXT NOT NULL REFERENCES scenes(scene_id),
  index_name TEXT NOT NULL,
  path TEXT NOT NULL,
  sha256 TEXT NOT NULL,
  algorithm_version TEXT NOT NULL,
  provenance_json TEXT NOT NULL,
  created_at TEXT NOT NULL,
  UNIQUE(field_id, scene_id, index_name, algorithm_version)
);
CREATE TABLE IF NOT EXISTS field_stats (
  field_id TEXT NOT NULL REFERENCES fields(field_id),
  scene_id TEXT NOT NULL REFERENCES scenes(scene_id),
  index_name TEXT NOT NULL,
  mean REAL, median REAL, minimum REAL, maximum REAL,
  p10 REAL, p90 REAL, std REAL,
  valid_pixels INTEGER NOT NULL,
  total_pixels INTEGER NOT NULL,
  valid_percent REAL NOT NULL,
  cloud_percent REAL NOT NULL,
  algorithm_version TEXT NOT NULL DEFAULT 'legacy',
  PRIMARY KEY(field_id, scene_id, index_name)
);
CREATE TABLE IF NOT EXISTS alerts (
  alert_id TEXT PRIMARY KEY,
  rule_id TEXT NOT NULL,
  field_id TEXT NOT NULL REFERENCES fields(field_id),
  scene_id TEXT NOT NULL REFERENCES scenes(scene_id),
  index_name TEXT NOT NULL,
  severity TEXT NOT NULL,
  observed_value REAL NOT NULL,
  baseline_value REAL NOT NULL,
  deviation REAL NOT NULL,
  explanation TEXT NOT NULL,
  source_url TEXT NOT NULL,
  created_at TEXT NOT NULL,
  UNIQUE(rule_id, field_id, scene_id, index_name)
);
CREATE TABLE IF NOT EXISTS audit_log (
  audit_id INTEGER PRIMARY KEY AUTOINCREMENT,
  occurred_at TEXT NOT NULL,
  actor TEXT NOT NULL,
  action TEXT NOT NULL,
  entity_type TEXT NOT NULL,
  entity_id TEXT,
  details_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_stats_series ON field_stats(field_id, index_name, scene_id);
CREATE INDEX IF NOT EXISTS idx_scenes_time ON scenes(acquisition_time);
"""


def utc_now():
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


class MonitoringDatabase:
    def __init__(self, path):
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.initialize()

    def connect(self):
        connection = sqlite3.connect(str(self.path), timeout=30)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA busy_timeout=30000")
        return connection

    def initialize(self):
        with self._lock:
            connection = self.connect()
            try:
                connection.executescript(SCHEMA)
                columns = {row[1] for row in connection.execute("PRAGMA table_info(field_stats)").fetchall()}
                if "algorithm_version" not in columns:
                    connection.execute(
                        "ALTER TABLE field_stats ADD COLUMN algorithm_version TEXT NOT NULL DEFAULT 'legacy'"
                    )
                connection.commit()
            finally:
                connection.close()

    @contextmanager
    def transaction(self):
        with self._lock:
            connection = self.connect()
            try:
                connection.execute("BEGIN IMMEDIATE")
                yield connection
                connection.commit()
            except Exception:
                connection.rollback()
                raise
            finally:
                connection.close()

    def fetchone(self, sql, params=()):
        connection = self.connect()
        try:
            row = connection.execute(sql, params).fetchone()
            return dict(row) if row else None
        finally:
            connection.close()

    def fetchall(self, sql, params=()):
        connection = self.connect()
        try:
            return [dict(row) for row in connection.execute(sql, params).fetchall()]
        finally:
            connection.close()

    def audit(self, action, entity_type, entity_id=None, details=None, actor="system"):
        with self.transaction() as connection:
            connection.execute(
                "INSERT INTO audit_log(occurred_at,actor,action,entity_type,entity_id,details_json) "
                "VALUES(?,?,?,?,?,?)",
                (utc_now(), actor, action, entity_type, entity_id, json.dumps(details or {}, ensure_ascii=False)),
            )
