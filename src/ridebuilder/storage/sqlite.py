"""SQLite persistence for POIs, route runs, candidates, artifacts, and cache entries."""

from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import cast

from pydantic import BaseModel, ConfigDict

from ridebuilder.models import POI, RideTemplate, RouteCandidate

_SCHEMA_VERSION = 1


class RunStatus(StrEnum):
    RUNNING = "running"
    COMPLETE = "complete"
    FAILED = "failed"


class RunRecord(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    provider: str
    status: RunStatus
    template: RideTemplate
    created_at: datetime
    completed_at: datetime | None = None
    error: str | None = None


class ArtifactRecord(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    run_id: str
    kind: str
    path: str
    created_at: datetime


class SQLiteStore:
    """Small durable store with automatic schema initialization."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._connection = sqlite3.connect(self.path, timeout=30)
        self._connection.row_factory = sqlite3.Row
        self._connection.execute("PRAGMA foreign_keys = ON")
        self._connection.execute("PRAGMA journal_mode = WAL")
        self._initialize()

    def _initialize(self) -> None:
        current_version = int(self._connection.execute("PRAGMA user_version").fetchone()[0])
        if current_version > _SCHEMA_VERSION:
            raise RuntimeError(
                f"database schema {current_version} is newer than supported {_SCHEMA_VERSION}"
            )
        with self._connection:
            self._connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS pois (
                    id TEXT PRIMARY KEY,
                    payload_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS runs (
                    id TEXT PRIMARY KEY,
                    provider TEXT NOT NULL,
                    status TEXT NOT NULL,
                    template_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    completed_at TEXT,
                    error TEXT
                );

                CREATE TABLE IF NOT EXISTS candidates (
                    run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
                    candidate_id TEXT NOT NULL,
                    rank INTEGER NOT NULL,
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (run_id, candidate_id),
                    UNIQUE (run_id, rank)
                );

                CREATE TABLE IF NOT EXISTS artifacts (
                    run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
                    kind TEXT NOT NULL,
                    path TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (run_id, kind, path)
                );

                CREATE TABLE IF NOT EXISTS cache_entries (
                    namespace TEXT NOT NULL,
                    cache_key TEXT NOT NULL,
                    value_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    PRIMARY KEY (namespace, cache_key)
                );

                CREATE INDEX IF NOT EXISTS cache_expiry_idx ON cache_entries(expires_at);
                """
            )
            self._connection.execute(f"PRAGMA user_version = {_SCHEMA_VERSION}")

    def upsert_pois(self, pois: list[POI]) -> None:
        now = _now().isoformat()
        rows = [(poi.id, poi.model_dump_json(), now) for poi in pois]
        with self._connection:
            self._connection.executemany(
                """
                INSERT INTO pois (id, payload_json, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    payload_json = excluded.payload_json,
                    updated_at = excluded.updated_at
                """,
                rows,
            )

    def list_pois(self, *, active_only: bool = False) -> list[POI]:
        rows = self._connection.execute("SELECT payload_json FROM pois ORDER BY id").fetchall()
        pois = [POI.model_validate_json(row["payload_json"]) for row in rows]
        return [poi for poi in pois if poi.active] if active_only else pois

    def create_run(self, template: RideTemplate, provider: str) -> RunRecord:
        now = _now()
        run_id = f"run-{uuid.uuid4().hex}"
        with self._connection:
            self._connection.execute(
                """
                INSERT INTO runs (id, provider, status, template_json, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    provider,
                    RunStatus.RUNNING.value,
                    template.model_dump_json(),
                    now.isoformat(),
                ),
            )
        return RunRecord(
            id=run_id,
            provider=provider,
            status=RunStatus.RUNNING,
            template=template,
            created_at=now,
        )

    def complete_run(self, run_id: str, candidates: list[RouteCandidate]) -> None:
        if not candidates:
            raise ValueError("a completed run requires at least one candidate")
        now = _now().isoformat()
        with self._connection:
            updated = self._connection.execute(
                """
                UPDATE runs
                SET status = ?, completed_at = ?, error = NULL
                WHERE id = ? AND status = ?
                """,
                (RunStatus.COMPLETE.value, now, run_id, RunStatus.RUNNING.value),
            )
            if updated.rowcount != 1:
                raise ValueError(f"run is missing or not running: {run_id}")
            self._connection.executemany(
                """
                INSERT INTO candidates
                    (run_id, candidate_id, rank, payload_json, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                [
                    (run_id, candidate.id, rank, candidate.model_dump_json(), now)
                    for rank, candidate in enumerate(candidates, start=1)
                ],
            )

    def fail_run(self, run_id: str, error: str) -> None:
        with self._connection:
            updated = self._connection.execute(
                """
                UPDATE runs
                SET status = ?, completed_at = ?, error = ?
                WHERE id = ? AND status = ?
                """,
                (
                    RunStatus.FAILED.value,
                    _now().isoformat(),
                    error[:2000],
                    run_id,
                    RunStatus.RUNNING.value,
                ),
            )
            if updated.rowcount != 1:
                raise ValueError(f"run is missing or not running: {run_id}")

    def get_run(self, run_id: str) -> RunRecord | None:
        row = self._connection.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
        return _run_record(row) if row is not None else None

    def list_runs(self, *, limit: int = 20) -> list[RunRecord]:
        if limit < 1:
            raise ValueError("run limit must be positive")
        rows = self._connection.execute(
            "SELECT * FROM runs ORDER BY created_at DESC LIMIT ?", (limit,)
        ).fetchall()
        return [_run_record(row) for row in rows]

    def load_candidates(self, run_id: str) -> list[RouteCandidate]:
        rows = self._connection.execute(
            "SELECT payload_json FROM candidates WHERE run_id = ? ORDER BY rank", (run_id,)
        ).fetchall()
        return [RouteCandidate.model_validate_json(row["payload_json"]) for row in rows]

    def add_artifact(self, run_id: str, kind: str, path: Path) -> ArtifactRecord:
        if not kind.strip():
            raise ValueError("artifact kind must not be empty")
        created_at = _now()
        normalized_path = str(Path(path).resolve())
        try:
            with self._connection:
                self._connection.execute(
                    """
                    INSERT INTO artifacts (run_id, kind, path, created_at)
                    VALUES (?, ?, ?, ?)
                    """,
                    (run_id, kind, normalized_path, created_at.isoformat()),
                )
        except sqlite3.IntegrityError as exc:
            raise ValueError(f"could not record artifact for run {run_id}") from exc
        return ArtifactRecord(
            run_id=run_id, kind=kind, path=normalized_path, created_at=created_at
        )

    def list_artifacts(self, run_id: str) -> list[ArtifactRecord]:
        rows = self._connection.execute(
            "SELECT * FROM artifacts WHERE run_id = ? ORDER BY kind, path", (run_id,)
        ).fetchall()
        return [
            ArtifactRecord(
                run_id=row["run_id"],
                kind=row["kind"],
                path=row["path"],
                created_at=datetime.fromisoformat(row["created_at"]),
            )
            for row in rows
        ]

    def get_cache(self, namespace: str, key: str) -> object | None:
        row = self._connection.execute(
            """
            SELECT value_json, expires_at
            FROM cache_entries
            WHERE namespace = ? AND cache_key = ?
            """,
            (namespace, key),
        ).fetchone()
        if row is None:
            return None
        if datetime.fromisoformat(row["expires_at"]) <= _now():
            with self._connection:
                self._connection.execute(
                    "DELETE FROM cache_entries WHERE namespace = ? AND cache_key = ?",
                    (namespace, key),
                )
            return None
        return cast(object, json.loads(row["value_json"]))

    def set_cache(
        self, namespace: str, key: str, value: object, *, ttl_seconds: float
    ) -> None:
        if not namespace or not key:
            raise ValueError("cache namespace and key must not be empty")
        if ttl_seconds <= 0:
            raise ValueError("cache TTL must be positive")
        created_at = _now()
        expires_at = created_at + timedelta(seconds=ttl_seconds)
        serialized = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        with self._connection:
            self._connection.execute(
                """
                INSERT INTO cache_entries
                    (namespace, cache_key, value_json, created_at, expires_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(namespace, cache_key) DO UPDATE SET
                    value_json = excluded.value_json,
                    created_at = excluded.created_at,
                    expires_at = excluded.expires_at
                """,
                (
                    namespace,
                    key,
                    serialized,
                    created_at.isoformat(),
                    expires_at.isoformat(),
                ),
            )

    def purge_expired_cache(self) -> int:
        with self._connection:
            cursor = self._connection.execute(
                "DELETE FROM cache_entries WHERE expires_at <= ?", (_now().isoformat(),)
            )
        return cursor.rowcount

    def close(self) -> None:
        self._connection.close()

    def __enter__(self) -> SQLiteStore:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()


def _run_record(row: sqlite3.Row) -> RunRecord:
    completed_at = row["completed_at"]
    return RunRecord(
        id=row["id"],
        provider=row["provider"],
        status=RunStatus(row["status"]),
        template=RideTemplate.model_validate_json(row["template_json"]),
        created_at=datetime.fromisoformat(row["created_at"]),
        completed_at=datetime.fromisoformat(completed_at) if completed_at else None,
        error=row["error"],
    )


def _now() -> datetime:
    return datetime.now(UTC)
