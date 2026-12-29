from __future__ import annotations

import contextlib
import json
import sqlite3
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class CachedFingerprint:
    state_token: str
    sha256: str
    bytes_count: int


@dataclass(frozen=True)
class CachedMetadata:
    state_token: str
    payload: dict


class StateStore:
    def __init__(self, db_path: Path, *, busy_timeout_ms: int = 5000) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._busy_timeout_ms = max(1000, int(busy_timeout_ms))
        self._batch_depth = 0
        self._conn = sqlite3.connect(
            self.db_path,
            timeout=self._busy_timeout_ms / 1000.0,
        )
        self._conn.row_factory = sqlite3.Row
        self._configure_connection()
        self._initialize()

    def _configure_connection(self) -> None:
        self._conn.execute(f"PRAGMA busy_timeout = {self._busy_timeout_ms};")
        self._conn.execute("PRAGMA journal_mode = WAL;")
        self._conn.execute("PRAGMA synchronous = NORMAL;")
        self._conn.execute("PRAGMA foreign_keys = ON;")

    def _commit_if_needed(self) -> None:
        if self._batch_depth == 0:
            self._conn.commit()

    @contextlib.contextmanager
    def batch(self) -> Iterator[StateStore]:
        if self._batch_depth > 0:
            self._batch_depth += 1
            try:
                yield self
            finally:
                self._batch_depth -= 1
            return

        if self._conn.in_transaction:
            self._conn.commit()
        self._conn.execute("BEGIN IMMEDIATE")
        self._batch_depth = 1
        try:
            yield self
        except BaseException:
            self._batch_depth = 0
            if self._conn.in_transaction:
                self._conn.rollback()
            raise
        else:
            self._batch_depth = 0
            self._conn.commit()

    def _initialize(self) -> None:
        cursor = self._conn.cursor()
        cursor.executescript(
            """
            CREATE TABLE IF NOT EXISTS resource_cache (
                source_kind TEXT NOT NULL,
                resource_key TEXT NOT NULL,
                state_token TEXT NOT NULL,
                sha256 TEXT NOT NULL,
                bytes_count INTEGER NOT NULL,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (source_kind, resource_key)
            );

            CREATE TABLE IF NOT EXISTS path_bindings (
                resource_key TEXT PRIMARY KEY,
                relative_path TEXT NOT NULL,
                last_plan_id TEXT NOT NULL,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS plan_runs (
                plan_id TEXT PRIMARY KEY,
                plan_dir TEXT NOT NULL,
                summary_json TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                applied_at TEXT
            );

            CREATE TABLE IF NOT EXISTS apply_runs (
                plan_id TEXT PRIMARY KEY,
                receipt_path TEXT NOT NULL,
                summary_json TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS file_metadata_cache (
                cache_scope TEXT NOT NULL,
                resource_key TEXT NOT NULL,
                state_token TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (cache_scope, resource_key)
            );
            """
        )
        self._conn.commit()

    def get_cached_fingerprint(
        self,
        source_kind: str,
        resource_key: str,
        state_token: str,
    ) -> CachedFingerprint | None:
        row = self._conn.execute(
            """
            SELECT state_token, sha256, bytes_count
            FROM resource_cache
            WHERE source_kind = ? AND resource_key = ? AND state_token = ?
            """,
            (source_kind, resource_key, state_token),
        ).fetchone()
        if row is None:
            return None
        return CachedFingerprint(
            state_token=row["state_token"],
            sha256=row["sha256"],
            bytes_count=row["bytes_count"],
        )

    def upsert_cached_fingerprint(
        self,
        source_kind: str,
        resource_key: str,
        state_token: str,
        sha256: str,
        bytes_count: int,
    ) -> None:
        self._conn.execute(
            """
            INSERT INTO resource_cache (source_kind, resource_key, state_token, sha256, bytes_count)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(source_kind, resource_key)
            DO UPDATE SET
                state_token = excluded.state_token,
                sha256 = excluded.sha256,
                bytes_count = excluded.bytes_count,
                updated_at = CURRENT_TIMESTAMP
            """,
            (source_kind, resource_key, state_token, sha256, bytes_count),
        )
        self._commit_if_needed()

    def get_binding(self, resource_key: str) -> str | None:
        row = self._conn.execute(
            "SELECT relative_path FROM path_bindings WHERE resource_key = ?",
            (resource_key,),
        ).fetchone()
        return None if row is None else str(row["relative_path"])

    def list_bindings(self) -> dict[str, str]:
        rows = self._conn.execute("SELECT resource_key, relative_path FROM path_bindings").fetchall()
        return {str(row["resource_key"]): str(row["relative_path"]) for row in rows}

    def upsert_binding(self, resource_key: str, relative_path: str, plan_id: str) -> None:
        self._conn.execute(
            """
            INSERT INTO path_bindings (resource_key, relative_path, last_plan_id)
            VALUES (?, ?, ?)
            ON CONFLICT(resource_key)
            DO UPDATE SET
                relative_path = excluded.relative_path,
                last_plan_id = excluded.last_plan_id,
                updated_at = CURRENT_TIMESTAMP
            """,
            (resource_key, relative_path, plan_id),
        )
        self._commit_if_needed()

    def upsert_bindings(self, bindings: dict[str, str], plan_id: str) -> None:
        self._conn.executemany(
            """
            INSERT INTO path_bindings (resource_key, relative_path, last_plan_id)
            VALUES (?, ?, ?)
            ON CONFLICT(resource_key)
            DO UPDATE SET
                relative_path = excluded.relative_path,
                last_plan_id = excluded.last_plan_id,
                updated_at = CURRENT_TIMESTAMP
            """,
            [
                (resource_key, relative_path, plan_id)
                for resource_key, relative_path in sorted(bindings.items())
            ],
        )
        self._commit_if_needed()

    def record_plan(self, plan_id: str, plan_dir: str, summary_json: str) -> None:
        self._conn.execute(
            """
            INSERT INTO plan_runs (plan_id, plan_dir, summary_json)
            VALUES (?, ?, ?)
            ON CONFLICT(plan_id)
            DO UPDATE SET
                plan_dir = excluded.plan_dir,
                summary_json = excluded.summary_json
            """,
            (plan_id, plan_dir, summary_json),
        )
        self._commit_if_needed()

    def mark_plan_applied(self, plan_id: str) -> None:
        self._conn.execute(
            "UPDATE plan_runs SET applied_at = CURRENT_TIMESTAMP WHERE plan_id = ?",
            (plan_id,),
        )
        self._commit_if_needed()

    def record_apply(self, plan_id: str, receipt_path: str, summary_json: str) -> None:
        self._conn.execute(
            """
            INSERT INTO apply_runs (plan_id, receipt_path, summary_json)
            VALUES (?, ?, ?)
            ON CONFLICT(plan_id)
            DO UPDATE SET
                receipt_path = excluded.receipt_path,
                summary_json = excluded.summary_json,
                created_at = CURRENT_TIMESTAMP
            """,
            (plan_id, receipt_path, summary_json),
        )
        self._commit_if_needed()

    def plan_exists(self, plan_id: str) -> bool:
        row = self._conn.execute(
            "SELECT 1 FROM plan_runs WHERE plan_id = ?",
            (plan_id,),
        ).fetchone()
        return row is not None

    def get_cached_metadata(
        self,
        cache_scope: str,
        resource_key: str,
        state_token: str,
    ) -> CachedMetadata | None:
        row = self._conn.execute(
            """
            SELECT state_token, payload_json
            FROM file_metadata_cache
            WHERE cache_scope = ? AND resource_key = ? AND state_token = ?
            """,
            (cache_scope, resource_key, state_token),
        ).fetchone()
        if row is None:
            return None
        return CachedMetadata(
            state_token=row["state_token"],
            payload=json.loads(row["payload_json"]),
        )

    def upsert_cached_metadata(
        self,
        cache_scope: str,
        resource_key: str,
        state_token: str,
        payload: dict,
    ) -> None:
        self._conn.execute(
            """
            INSERT INTO file_metadata_cache (cache_scope, resource_key, state_token, payload_json)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(cache_scope, resource_key)
            DO UPDATE SET
                state_token = excluded.state_token,
                payload_json = excluded.payload_json,
                updated_at = CURRENT_TIMESTAMP
            """,
            (cache_scope, resource_key, state_token, json.dumps(payload, ensure_ascii=False)),
        )
        self._commit_if_needed()

    def close(self) -> None:
        self._conn.close()
