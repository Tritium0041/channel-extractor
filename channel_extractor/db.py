from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any, Iterable
from uuid import uuid4

from .models import VideoMetadata
from .utils import timestamp_now


ACTIVE_JOB_STATUSES = {
    "pending",
    "resolving_channel",
    "enumerating_videos",
    "fetching_transcripts",
    "summarizing",
}


class Database:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path

    def initialize(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS jobs (
                    id TEXT PRIMARY KEY,
                    channel_input TEXT NOT NULL,
                    max_videos INTEGER,
                    normalized_channel_url TEXT,
                    channel_id TEXT,
                    channel_title TEXT,
                    status TEXT NOT NULL,
                    phase TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    started_at TEXT,
                    finished_at TEXT,
                    current_video_id TEXT,
                    current_video_title TEXT,
                    total_videos INTEGER NOT NULL DEFAULT 0,
                    export_path TEXT,
                    error_message TEXT
                );

                CREATE TABLE IF NOT EXISTS videos (
                    job_id TEXT NOT NULL,
                    video_id TEXT NOT NULL,
                    title TEXT NOT NULL,
                    url TEXT NOT NULL,
                    published_at TEXT,
                    duration_seconds INTEGER,
                    visibility TEXT,
                    sequence INTEGER NOT NULL,
                    metadata_json TEXT NOT NULL,
                    transcript_status TEXT NOT NULL DEFAULT 'pending',
                    transcript_language TEXT,
                    transcript_is_generated INTEGER,
                    raw_path TEXT,
                    transcript_error_code TEXT,
                    transcript_error_message TEXT,
                    summary_status TEXT NOT NULL DEFAULT 'pending',
                    clean_json_path TEXT,
                    clean_md_path TEXT,
                    summary_error_code TEXT,
                    summary_error_message TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (job_id, video_id),
                    FOREIGN KEY (job_id) REFERENCES jobs(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS job_errors (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    job_id TEXT NOT NULL,
                    video_id TEXT,
                    code TEXT NOT NULL,
                    message TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY (job_id) REFERENCES jobs(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS app_settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);
                CREATE INDEX IF NOT EXISTS idx_videos_job_sequence ON videos(job_id, sequence);
                CREATE INDEX IF NOT EXISTS idx_job_errors_job_id ON job_errors(job_id, id);
                """
            )

    def connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.db_path, check_same_thread=False)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON;")
        return connection

    def create_job(self, channel_input: str, max_videos: int | None) -> str:
        job_id = uuid4().hex
        now = timestamp_now()
        with self.connect() as connection:
            connection.execute(
                """
                INSERT INTO jobs (
                    id, channel_input, max_videos, status, phase, created_at, updated_at, total_videos
                ) VALUES (?, ?, ?, 'pending', 'pending', ?, ?, 0)
                """,
                (job_id, channel_input, max_videos, now, now),
            )
        return job_id

    def get_app_settings(self, keys: Iterable[str] | None = None) -> dict[str, str]:
        query = "SELECT key, value FROM app_settings"
        params: tuple[Any, ...] = ()
        if keys is not None:
            resolved_keys = tuple(keys)
            if not resolved_keys:
                return {}
            placeholders = ",".join("?" for _ in resolved_keys)
            query += f" WHERE key IN ({placeholders})"
            params = resolved_keys
        with self.connect() as connection:
            rows = connection.execute(query, params).fetchall()
        return {row["key"]: row["value"] for row in rows}

    def upsert_app_settings(self, values: dict[str, str | None]) -> None:
        if not values:
            return
        now = timestamp_now()
        with self.connect() as connection:
            for key, value in values.items():
                if value is None:
                    connection.execute("DELETE FROM app_settings WHERE key = ?", (key,))
                    continue
                connection.execute(
                    """
                    INSERT INTO app_settings (key, value, updated_at)
                    VALUES (?, ?, ?)
                    ON CONFLICT(key) DO UPDATE SET
                        value = excluded.value,
                        updated_at = excluded.updated_at
                    """,
                    (key, value, now),
                )

    def update_job(self, job_id: str, **fields: Any) -> None:
        if not fields:
            return
        payload = {
            key: (str(value) if isinstance(value, Path) else value)
            for key, value in fields.items()
        }
        payload["updated_at"] = timestamp_now()
        assignments = ", ".join(f"{column} = ?" for column in payload)
        values = list(payload.values()) + [job_id]
        with self.connect() as connection:
            connection.execute(
                f"UPDATE jobs SET {assignments} WHERE id = ?",
                values,
            )

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        with self.connect() as connection:
            row = connection.execute(
                "SELECT * FROM jobs WHERE id = ?",
                (job_id,),
            ).fetchone()
        return dict(row) if row else None

    def list_jobs(self, *, limit: int) -> list[dict[str, Any]]:
        with self.connect() as connection:
            rows = connection.execute(
                """
                SELECT * FROM jobs
                ORDER BY created_at DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [dict(row) for row in rows]

    def active_job_id(self) -> str | None:
        with self.connect() as connection:
            row = connection.execute(
                """
                SELECT id FROM jobs
                WHERE status IN ({placeholders})
                ORDER BY created_at DESC
                LIMIT 1
                """.format(placeholders=",".join("?" for _ in ACTIVE_JOB_STATUSES)),
                tuple(ACTIVE_JOB_STATUSES),
            ).fetchone()
        return row["id"] if row else None

    def mark_active_jobs_interrupted(self) -> int:
        now = timestamp_now()
        placeholders = ",".join("?" for _ in ACTIVE_JOB_STATUSES)
        with self.connect() as connection:
            cursor = connection.execute(
                f"""
                UPDATE jobs
                SET status = 'interrupted',
                    phase = 'interrupted',
                    error_message = COALESCE(error_message, 'Service restarted while the job was running.'),
                    finished_at = ?,
                    updated_at = ?,
                    current_video_id = NULL,
                    current_video_title = NULL
                WHERE status IN ({placeholders})
                """,
                (now, now, *ACTIVE_JOB_STATUSES),
            )
            return cursor.rowcount

    def replace_videos(self, job_id: str, videos: Iterable[VideoMetadata]) -> None:
        now = timestamp_now()
        with self.connect() as connection:
            connection.execute("DELETE FROM videos WHERE job_id = ?", (job_id,))
            for video in videos:
                connection.execute(
                    """
                    INSERT INTO videos (
                        job_id,
                        video_id,
                        title,
                        url,
                        published_at,
                        duration_seconds,
                        visibility,
                        sequence,
                        metadata_json,
                        created_at,
                        updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        job_id,
                        video.video_id,
                        video.title,
                        video.url,
                        video.published_at,
                        video.duration_seconds,
                        video.visibility,
                        video.sequence,
                        json.dumps(video.metadata, ensure_ascii=False),
                        now,
                        now,
                    ),
                )

    def list_videos(self, job_id: str) -> list[dict[str, Any]]:
        with self.connect() as connection:
            rows = connection.execute(
                """
                SELECT * FROM videos
                WHERE job_id = ?
                ORDER BY sequence ASC
                """,
                (job_id,),
            ).fetchall()
        return [self._row_to_video_dict(row) for row in rows]

    def list_pending_transcript_videos(self, job_id: str) -> list[dict[str, Any]]:
        with self.connect() as connection:
            rows = connection.execute(
                """
                SELECT * FROM videos
                WHERE job_id = ?
                  AND transcript_status IN ('pending', 'running')
                ORDER BY sequence ASC
                """,
                (job_id,),
            ).fetchall()
        return [self._row_to_video_dict(row) for row in rows]

    def list_pending_summary_videos(self, job_id: str) -> list[dict[str, Any]]:
        with self.connect() as connection:
            rows = connection.execute(
                """
                SELECT * FROM videos
                WHERE job_id = ?
                  AND transcript_status = 'done'
                  AND summary_status IN ('pending', 'running')
                ORDER BY sequence ASC
                """,
                (job_id,),
            ).fetchall()
        return [self._row_to_video_dict(row) for row in rows]

    def list_done_summary_videos(self, job_id: str) -> list[dict[str, Any]]:
        with self.connect() as connection:
            rows = connection.execute(
                """
                SELECT * FROM videos
                WHERE job_id = ?
                  AND summary_status = 'done'
                ORDER BY sequence ASC
                """,
                (job_id,),
            ).fetchall()
        return [self._row_to_video_dict(row) for row in rows]

    def update_video(self, job_id: str, video_id: str, **fields: Any) -> None:
        if not fields:
            return
        payload = {
            key: (str(value) if isinstance(value, Path) else value)
            for key, value in fields.items()
        }
        payload["updated_at"] = timestamp_now()
        assignments = ", ".join(f"{column} = ?" for column in payload)
        values = list(payload.values()) + [job_id, video_id]
        with self.connect() as connection:
            connection.execute(
                f"UPDATE videos SET {assignments} WHERE job_id = ? AND video_id = ?",
                values,
            )

    def upsert_video(self, job_id: str, payload: dict[str, Any]) -> None:
        fields = (
            "job_id",
            "video_id",
            "title",
            "url",
            "published_at",
            "duration_seconds",
            "visibility",
            "sequence",
            "metadata_json",
            "transcript_status",
            "transcript_language",
            "transcript_is_generated",
            "raw_path",
            "transcript_error_code",
            "transcript_error_message",
            "summary_status",
            "clean_json_path",
            "clean_md_path",
            "summary_error_code",
            "summary_error_message",
            "created_at",
            "updated_at",
        )
        now = timestamp_now()
        record = {
            "job_id": job_id,
            "created_at": payload.get("created_at", now),
            "updated_at": now,
            **payload,
        }
        values = [record.get(field) for field in fields]
        placeholders = ", ".join("?" for _ in fields)
        assignments = ", ".join(f"{field}=excluded.{field}" for field in fields[2:])
        with self.connect() as connection:
            connection.execute(
                f"""
                INSERT INTO videos ({", ".join(fields)})
                VALUES ({placeholders})
                ON CONFLICT(job_id, video_id) DO UPDATE SET
                    {assignments}
                """,
                values,
            )

    def add_job_error(self, job_id: str, code: str, message: str, *, video_id: str | None = None) -> None:
        with self.connect() as connection:
            connection.execute(
                """
                INSERT INTO job_errors (job_id, video_id, code, message, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (job_id, video_id, code, message, timestamp_now()),
            )

    def list_job_errors(self, job_id: str) -> list[dict[str, Any]]:
        with self.connect() as connection:
            rows = connection.execute(
                """
                SELECT code, message, video_id, created_at
                FROM job_errors
                WHERE job_id = ?
                ORDER BY id DESC
                """,
                (job_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def video_count(self, job_id: str) -> int:
        with self.connect() as connection:
            row = connection.execute(
                "SELECT COUNT(*) AS count FROM videos WHERE job_id = ?",
                (job_id,),
            ).fetchone()
        return int(row["count"]) if row else 0

    def job_counts(self, job_id: str) -> dict[str, int]:
        with self.connect() as connection:
            row = connection.execute(
                """
                SELECT
                    COUNT(*) AS total_videos,
                    COALESCE(SUM(CASE WHEN transcript_status = 'done' THEN 1 ELSE 0 END), 0) AS transcript_done,
                    COALESCE(SUM(CASE WHEN transcript_status = 'skipped' THEN 1 ELSE 0 END), 0) AS transcript_skipped,
                    COALESCE(SUM(CASE WHEN transcript_status = 'failed' THEN 1 ELSE 0 END), 0) AS transcript_failed,
                    COALESCE(SUM(CASE WHEN summary_status = 'done' THEN 1 ELSE 0 END), 0) AS summary_done,
                    COALESCE(SUM(CASE WHEN summary_status = 'failed' THEN 1 ELSE 0 END), 0) AS summary_failed
                FROM videos
                WHERE job_id = ?
                """,
                (job_id,),
            ).fetchone()
        return {key: int(row[key]) for key in row.keys()} if row else {
            "total_videos": 0,
            "transcript_done": 0,
            "transcript_skipped": 0,
            "transcript_failed": 0,
            "summary_done": 0,
            "summary_failed": 0,
        }

    @staticmethod
    def _row_to_video_dict(row: sqlite3.Row) -> dict[str, Any]:
        payload = dict(row)
        payload["metadata"] = json.loads(payload.pop("metadata_json"))
        payload["transcript_is_generated"] = (
            None if payload["transcript_is_generated"] is None else bool(payload["transcript_is_generated"])
        )
        return payload
