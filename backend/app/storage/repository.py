"""SQLite persistence for generation jobs.

SQLite (WAL mode) is the durable source of truth for every job's status, so a
browser refresh or a backend restart never loses track of a generation. The
process holds a single connection; aiosqlite runs it on a dedicated thread so
queries never block the event loop.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import aiosqlite

from app.core.models import (
    ACTIVE_STATUSES,
    CreativeCopy,
    ErrorInfo,
    Generation,
    GenerationStatus,
    ProductContext,
    Stage,
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS generations (
    id                  TEXT PRIMARY KEY,
    idempotency_key     TEXT UNIQUE,
    request_fingerprint TEXT NOT NULL,
    status              TEXT NOT NULL,
    stage               TEXT NOT NULL,
    input_json          TEXT NOT NULL,
    attempts            INTEGER NOT NULL DEFAULT 0,
    manual_retries      INTEGER NOT NULL DEFAULT 0,
    error_json          TEXT,
    copy_json           TEXT,
    output_path         TEXT,
    metadata_json       TEXT NOT NULL DEFAULT '{}',
    created_at          TEXT NOT NULL,
    updated_at          TEXT NOT NULL,
    started_at          TEXT,
    completed_at        TEXT,
    next_retry_at       TEXT
);
CREATE INDEX IF NOT EXISTS idx_generations_status ON generations(status);
CREATE INDEX IF NOT EXISTS idx_generations_created ON generations(created_at);
-- Append-only history of status/stage transitions (timeline in the UI, evidence in tests).
CREATE TABLE IF NOT EXISTS generation_events (
    seq           INTEGER PRIMARY KEY AUTOINCREMENT,
    generation_id TEXT NOT NULL REFERENCES generations(id),
    at            TEXT NOT NULL,
    status        TEXT NOT NULL,
    stage         TEXT NOT NULL,
    message       TEXT
);
CREATE INDEX IF NOT EXISTS idx_events_generation ON generation_events(generation_id, seq);
"""

_JSON_FIELDS = {"input": "input_json", "error": "error_json", "copy": "copy_json", "metadata": "metadata_json"}
_PLAIN_FIELDS = {
    "status", "stage", "attempts", "manual_retries", "output_path",
    "started_at", "completed_at", "next_retry_at", "updated_at",
}


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _dt(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def _encode(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat()
    if hasattr(value, "value") and isinstance(value, (GenerationStatus, Stage)):
        return value.value
    return value


class GenerationRepository:
    def __init__(self, db_path: Path):
        self._db_path = db_path
        self._conn: aiosqlite.Connection | None = None
        # Serialise multi-statement write transactions (SELECT + UPDATE + INSERT event)
        # across concurrent workers sharing a single connection.
        self._write_lock = asyncio.Lock()

    async def open(self) -> None:
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = await aiosqlite.connect(self._db_path)
        self._conn.row_factory = aiosqlite.Row
        await self._conn.execute("PRAGMA journal_mode=WAL")
        await self._conn.execute("PRAGMA synchronous=NORMAL")
        await self._conn.executescript(_SCHEMA)
        await self._conn.commit()

    async def close(self) -> None:
        if self._conn is not None:
            await self._conn.close()
            self._conn = None

    @property
    def conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("Repository is not open")
        return self._conn

    # ------------------------------------------------------------------ reads
    @staticmethod
    def _row_to_model(row: aiosqlite.Row) -> Generation:
        return Generation(
            id=row["id"],
            idempotency_key=row["idempotency_key"],
            request_fingerprint=row["request_fingerprint"],
            status=GenerationStatus(row["status"]),
            stage=Stage(row["stage"]),
            input=ProductContext.model_validate_json(row["input_json"]),
            attempts=row["attempts"],
            manual_retries=row["manual_retries"],
            error=ErrorInfo.model_validate_json(row["error_json"]) if row["error_json"] else None,
            copy=CreativeCopy.model_validate_json(row["copy_json"]) if row["copy_json"] else None,
            output_path=row["output_path"],
            metadata=json.loads(row["metadata_json"] or "{}"),
            created_at=_dt(row["created_at"]),
            updated_at=_dt(row["updated_at"]),
            started_at=_dt(row["started_at"]),
            completed_at=_dt(row["completed_at"]),
            next_retry_at=_dt(row["next_retry_at"]),
        )

    async def get(self, generation_id: str) -> Generation | None:
        async with self.conn.execute("SELECT * FROM generations WHERE id = ?", (generation_id,)) as cur:
            row = await cur.fetchone()
        return self._row_to_model(row) if row else None

    async def get_by_idempotency_key(self, key: str) -> Generation | None:
        async with self.conn.execute(
            "SELECT * FROM generations WHERE idempotency_key = ?", (key,)
        ) as cur:
            row = await cur.fetchone()
        return self._row_to_model(row) if row else None

    async def count_active(self) -> int:
        placeholders = ",".join("?" * len(ACTIVE_STATUSES))
        async with self.conn.execute(
            f"SELECT COUNT(*) FROM generations WHERE status IN ({placeholders})",
            [s.value for s in ACTIVE_STATUSES],
        ) as cur:
            (count,) = await cur.fetchone()
        return int(count)

    async def count_by_status(self) -> dict[str, int]:
        async with self.conn.execute("SELECT status, COUNT(*) FROM generations GROUP BY status") as cur:
            rows = await cur.fetchall()
        counts = {s.value: 0 for s in GenerationStatus}
        counts.update({r[0]: int(r[1]) for r in rows})
        return counts

    async def list_recent(self, limit: int = 20) -> list[Generation]:
        async with self.conn.execute(
            "SELECT * FROM generations ORDER BY created_at DESC LIMIT ?", (limit,)
        ) as cur:
            rows = await cur.fetchall()
        return [self._row_to_model(r) for r in rows]

    async def list_active(self) -> list[Generation]:
        placeholders = ",".join("?" * len(ACTIVE_STATUSES))
        async with self.conn.execute(
            f"SELECT * FROM generations WHERE status IN ({placeholders}) ORDER BY created_at",
            [s.value for s in ACTIVE_STATUSES],
        ) as cur:
            rows = await cur.fetchall()
        return [self._row_to_model(r) for r in rows]

    # ----------------------------------------------------------------- writes
    async def insert(self, gen: Generation) -> None:
        async with self._write_lock:
            await self.conn.execute(
                """INSERT INTO generations (id, idempotency_key, request_fingerprint, status, stage,
                       input_json, attempts, manual_retries, metadata_json, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    gen.id,
                    gen.idempotency_key,
                    gen.request_fingerprint,
                    gen.status.value,
                    gen.stage.value,
                    gen.input.model_dump_json(),
                    gen.attempts,
                    gen.manual_retries,
                    json.dumps(gen.metadata),
                    gen.created_at.isoformat(),
                    gen.updated_at.isoformat(),
                ),
            )
            await self._insert_event(gen.id, gen.created_at, gen.status.value, gen.stage.value, None)
            await self.conn.commit()

    async def _insert_event(self, generation_id: str, at: datetime, status: str, stage: str, message: str | None):
        await self.conn.execute(
            "INSERT INTO generation_events (generation_id, at, status, stage, message) VALUES (?, ?, ?, ?, ?)",
            (generation_id, at.isoformat(), status, stage, message),
        )

    async def list_events(self, generation_id: str) -> list[dict[str, Any]]:
        async with self.conn.execute(
            "SELECT at, status, stage, message FROM generation_events WHERE generation_id = ? ORDER BY seq",
            (generation_id,),
        ) as cur:
            rows = await cur.fetchall()
        return [{"at": r["at"], "status": r["status"], "stage": r["stage"], "message": r["message"]} for r in rows]

    async def update(self, generation_id: str, **fields: Any) -> None:
        """Partial update. JSON fields accept pydantic models / dicts / None.

        A status or stage change also appends a row to generation_events.
        """
        if not fields:
            return
        fields.setdefault("updated_at", utcnow())
        assignments: list[str] = []
        values: list[Any] = []
        for name, value in fields.items():
            if name in _JSON_FIELDS:
                column = _JSON_FIELDS[name]
                if value is None:
                    encoded = None
                elif hasattr(value, "model_dump_json"):
                    encoded = value.model_dump_json()
                else:
                    encoded = json.dumps(value)
                assignments.append(f"{column} = ?")
                values.append(encoded)
            elif name in _PLAIN_FIELDS:
                assignments.append(f"{name} = ?")
                values.append(_encode(value))
            else:
                raise ValueError(f"Unknown generation field: {name}")

        async with self._write_lock:
            previous = None
            if "status" in fields or "stage" in fields:
                async with self.conn.execute(
                    "SELECT status, stage FROM generations WHERE id = ?", (generation_id,)
                ) as cur:
                    previous = await cur.fetchone()

            values.append(generation_id)
            await self.conn.execute(f"UPDATE generations SET {', '.join(assignments)} WHERE id = ?", values)

            if previous is not None:
                status = _encode(fields.get("status", previous["status"]))
                stage = _encode(fields.get("stage", previous["stage"]))
                if (status, stage) != (previous["status"], previous["stage"]):
                    error = fields.get("error")
                    message = error.message if error is not None and hasattr(error, "message") else None
                    await self._insert_event(generation_id, fields["updated_at"], status, stage, message)
            await self.conn.commit()

    async def merge_metadata(self, generation_id: str, patch: dict[str, Any]) -> dict[str, Any]:
        gen = await self.get(generation_id)
        if gen is None:
            raise KeyError(generation_id)
        merged = {**gen.metadata, **patch}
        await self.update(generation_id, metadata=merged)
        return merged
