from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
import threading
import time
from typing import Any

from .config import Settings
from .db import ACTIVE_JOB_STATUSES, Database
from .handbook_builder import HandbookBlueprint, HandbookBuilder, render_category_markdown, render_entry_markdown, render_entry_skill_markdown, render_evidence_markdown, render_glossary_markdown, render_guide_markdown, render_index_markdown, render_manifest, render_source_index_markdown
from .models import TranscriptPayload, VideoSummaryDocument
from .runtime_config import OpenAIConfig, RuntimeConfigStore
from .schemas import HandbookBuildStatus, JobCounts, JobDetailResponse, JobErrorItem, JobListItem, StructuredSummary, VideoStatusItem
from .storage import JobStorage
from .summarizer import OpenAIChatGateway, OpenAISummarizer, render_summary_markdown
from .transcripts import TranscriptClient, TranscriptFailure, YouTubeTranscriptClient, classify_transcript_exception
from .utils import timestamp_now
from .youtube import YtDlpChannelClient, normalize_channel_input


TERMINAL_JOB_STATUSES = {"completed", "partial", "interrupted", "failed"}


class JobError(RuntimeError):
    pass


class JobNotFoundError(JobError):
    pass


class ActiveJobError(JobError):
    pass


class JobStateError(JobError):
    pass


class ConfigurationError(JobError):
    pass


class UnconfiguredSummarizer:
    def __init__(self, missing_fields: list[str]) -> None:
        self.missing_fields = missing_fields

    def summarize(self, transcript: TranscriptPayload, *, video_title: str, video_url: str) -> StructuredSummary:
        missing = ", ".join(self.missing_fields)
        raise ConfigurationError(f"Missing LLM configuration: {missing}")


class UnconfiguredHandbookBuilder:
    def __init__(self, missing_fields: list[str]) -> None:
        self.missing_fields = missing_fields

    def build(self, documents: list[VideoSummaryDocument], *, channel_title: str | None) -> Any:
        missing = ", ".join(self.missing_fields)
        raise ConfigurationError(f"Missing LLM configuration: {missing}")


@dataclass(slots=True)
class SummaryTaskResult:
    video_id: str
    title: str
    success: bool


@dataclass(slots=True)
class AppServices:
    settings: Settings
    db: Database
    storage: JobStorage
    config: RuntimeConfigStore
    jobs: "JobService"


def build_services(
    settings: Settings,
    *,
    channel_client: Any | None = None,
    transcript_client: TranscriptClient | None = None,
    summarizer: Any | None = None,
    handbook_builder: Any | None = None,
) -> AppServices:
    settings.ensure_runtime_dirs()
    db = Database(settings.db_path)
    storage = JobStorage(settings.jobs_dir)
    config_store = RuntimeConfigStore(settings=settings, db=db)
    if channel_client is None:
        channel_client = YtDlpChannelClient()
    if transcript_client is None:
        transcript_client = YouTubeTranscriptClient()
    jobs = JobService(
        settings=settings,
        db=db,
        storage=storage,
        config_store=config_store,
        channel_client=channel_client,
        transcript_client=transcript_client,
        summarizer=summarizer,
        handbook_builder=handbook_builder,
        inline_jobs=settings.inline_jobs,
    )
    return AppServices(settings=settings, db=db, storage=storage, config=config_store, jobs=jobs)


class JobService:
    def __init__(
        self,
        *,
        settings: Settings,
        db: Database,
        storage: JobStorage,
        config_store: RuntimeConfigStore,
        channel_client: Any,
        transcript_client: TranscriptClient,
        summarizer: Any,
        handbook_builder: Any,
        inline_jobs: bool = False,
    ) -> None:
        self.settings = settings
        self.db = db
        self.storage = storage
        self.config_store = config_store
        self.channel_client = channel_client
        self.transcript_client = transcript_client
        self.summarizer = summarizer
        self.handbook_builder = handbook_builder
        self.inline_jobs = inline_jobs
        self._active_job_id: str | None = None
        self._lock = threading.Lock()
        self._active_handbook_job_ids: set[str] = set()

    def initialize(self) -> None:
        self.db.initialize()
        self.db.mark_active_jobs_interrupted()
        self._mark_inflight_handbook_builds_failed()

    def create_job(self, *, channel_input: str, max_videos: int | None) -> JobDetailResponse:
        self._ensure_llm_configured()
        self._ensure_no_other_active_job()
        job_id = self.db.create_job(channel_input=channel_input, max_videos=max_videos)
        self.storage.ensure_job_dirs(job_id)
        self._start_job(job_id)
        return self.get_job_detail(job_id)

    def resume_job(self, job_id: str) -> JobDetailResponse:
        self._ensure_llm_configured()
        job = self.db.get_job(job_id)
        if not job:
            raise JobNotFoundError(f"Job {job_id} was not found.")
        if job["status"] not in {"partial", "interrupted"}:
            raise JobStateError("Only partial or interrupted jobs can be resumed.")
        self._ensure_no_other_active_job(job_id)
        self.db.update_job(
            job_id,
            status="pending",
            phase="pending",
            finished_at=None,
            error_message=None,
        )
        self._start_job(job_id)
        return self.get_job_detail(job_id)

    def retry_failed_items(self, job_id: str) -> JobDetailResponse:
        self._ensure_llm_configured()
        job = self.db.get_job(job_id)
        if not job:
            raise JobNotFoundError(f"Job {job_id} was not found.")
        if job["status"] in ACTIVE_JOB_STATUSES:
            raise JobStateError("Wait for the current extraction job to finish before retrying failures.")

        self._ensure_no_other_active_job(job_id)
        reset_count = self._reset_failed_video_states_for_retry(job_id)
        if reset_count == 0 and job["status"] != "failed":
            raise JobStateError("This job does not have any failed items to retry.")

        self.storage.ensure_job_dirs(job_id)
        self.db.update_job(
            job_id,
            status="pending",
            phase="pending",
            finished_at=None,
            error_message=None,
            current_video_id=None,
            current_video_title=None,
            export_path=None,
        )
        self._start_job(job_id)
        return self.get_job_detail(job_id)

    def list_jobs(self) -> list[JobListItem]:
        jobs = self.db.list_jobs(limit=self.settings.recent_jobs_limit)
        return [self._serialize_job_summary(job) for job in jobs]

    def get_job_detail(self, job_id: str) -> JobDetailResponse:
        job = self.db.get_job(job_id)
        if not job:
            raise JobNotFoundError(f"Job {job_id} was not found.")
        counts = self.db.job_counts(job_id)
        videos = [self._serialize_video(video) for video in self.db.list_videos(job_id)]
        errors = [JobErrorItem.model_validate(error) for error in self.db.list_job_errors(job_id)]
        export_path = job["export_path"]
        export_ready = bool(export_path and Path(export_path).exists())
        handbook_status = self._load_handbook_status(job_id)
        return JobDetailResponse(
            id=job["id"],
            channel_input=job["channel_input"],
            channel_title=job["channel_title"],
            normalized_channel_url=job["normalized_channel_url"],
            status=job["status"],
            phase=job["phase"],
            created_at=job["created_at"],
            updated_at=job["updated_at"],
            started_at=job["started_at"],
            finished_at=job["finished_at"],
            current_video_id=job["current_video_id"],
            current_video_title=job["current_video_title"],
            error_message=job["error_message"],
            total_videos=counts["total_videos"],
            counts=JobCounts.model_validate(counts),
            export_path=export_path,
            export_ready=export_ready,
            llm_configured=self.current_openai_config().configured,
            handbook=handbook_status,
            errors=errors,
            videos=videos,
        )

    def export_job_archive(self, job_id: str) -> Path:
        detail = self.get_job_detail(job_id)
        if detail.export_ready and detail.export_path:
            return Path(detail.export_path)
        archive_path = self._build_export(job_id)
        self.db.update_job(job_id, export_path=str(archive_path))
        return archive_path

    def build_handbook(self, job_id: str) -> HandbookBuildStatus:
        self._ensure_llm_configured()
        job = self._get_job_for_post_processing(job_id)
        documents = self._load_summary_documents(job_id)
        if not documents:
            raise JobStateError("This job does not have any summarized videos to build into a handbook.")
        with self._lock:
            if job_id in self._active_handbook_job_ids:
                return self._load_handbook_status(job_id)
            self._active_handbook_job_ids.add(job_id)

        status_payload = self._prepare_handbook_status_payload(
            job_id,
            source_videos=len(documents),
            status="running",
            error_message=None,
            preserve_existing_metadata=True,
        )
        self._write_handbook_status_manifest(job_id, status_payload)
        self.db.update_job(job_id, export_path=None)

        thread = threading.Thread(
            target=self._run_handbook_build,
            args=(job_id, documents, job["channel_title"]),
            daemon=True,
            name=f"handbook-builder-{job_id[:8]}",
        )
        thread.start()
        return HandbookBuildStatus.model_validate(status_payload)

    def distill_skill(self, job_id: str) -> HandbookBuildStatus:
        return self.build_handbook(job_id)

    def _write_handbook(
        self,
        job_id: str,
        *,
        blueprint: HandbookBlueprint,
        documents: list[VideoSummaryDocument],
    ) -> dict[str, Path]:
        output_dir = self.storage.handbook_root_dir(job_id)
        manifest_payload = render_manifest(blueprint, documents=documents)
        guide_path = self.storage.write_text(
            self.storage.handbook_guide_path(job_id),
            render_guide_markdown(blueprint),
        )
        index_path = self.storage.write_text(
            self.storage.handbook_index_path(job_id),
            render_index_markdown(blueprint),
        )
        glossary_path = self.storage.write_text(
            self.storage.handbook_glossary_path(job_id),
            render_glossary_markdown(blueprint),
        )
        source_index_path = self.storage.write_text(
            self.storage.handbook_source_index_path(job_id),
            render_source_index_markdown(blueprint, documents=documents),
        )
        entry_skill_path = self.storage.write_text(
            self.storage.handbook_entry_skill_path(job_id),
            render_entry_skill_markdown(blueprint),
        )

        categories = {category.category_slug: category for category in blueprint.categories}
        entries_by_slug = {entry.entry_slug: entry for entry in blueprint.entries}
        for category in blueprint.categories:
            category_entries = [
                entries_by_slug[entry_slug]
                for entry_slug in category.entry_slugs
                if entry_slug in entries_by_slug
            ]
            self.storage.write_text(
                self.storage.handbook_category_path(job_id, category.category_slug),
                render_category_markdown(category, entries=category_entries),
            )
        for entry in blueprint.entries:
            self.storage.write_text(
                self.storage.handbook_entry_path(job_id, entry.category_slug, entry.entry_slug),
                render_entry_markdown(
                    entry,
                    categories=categories,
                    entries_by_slug=entries_by_slug,
                ),
            )
        for document in documents:
            self.storage.write_text(
                self.storage.handbook_evidence_path(job_id, document.video_id),
                render_evidence_markdown(document),
            )

        return {
            "output_dir": output_dir,
            "guide_path": guide_path,
            "index_path": index_path,
            "glossary_path": glossary_path,
            "source_index_path": source_index_path,
            "entry_skill_path": entry_skill_path,
            "manifest_payload": manifest_payload,
        }

    def _run_handbook_build(
        self,
        job_id: str,
        documents: list[VideoSummaryDocument],
        channel_title: str | None,
    ) -> None:
        try:
            blueprint = self._runtime_handbook_builder().build(
                documents,
                channel_title=channel_title,
            )
            handbook_artifacts = self._write_handbook(job_id, blueprint=blueprint, documents=documents)
            completed_status = self._prepare_handbook_status_payload(
                job_id,
                source_videos=len(documents),
                status="completed",
                error_message=None,
                book_title=blueprint.book_title,
                book_slug=blueprint.book_slug,
                description=blueprint.description,
                category_count=len(blueprint.categories),
                entry_count=len(blueprint.entries),
            )
            manifest = dict(handbook_artifacts["manifest_payload"])
            manifest_status = {
                key: value
                for key, value in completed_status.items()
                if key
                not in {
                    "source_videos",
                    "guide_path",
                    "index_path",
                    "entry_skill_path",
                    "manifest_path",
                }
            }
            manifest.update(manifest_status)
            manifest["source_video_count"] = len(documents)
            self._write_handbook_status_manifest(job_id, manifest)
            self.db.update_job(job_id, export_path=None)
        except Exception as exc:
            self.db.add_job_error(job_id, "handbook_build_failed", str(exc))
            failed_status = self._prepare_handbook_status_payload(
                job_id,
                source_videos=len(documents),
                status="failed",
                error_message=str(exc),
                preserve_existing_metadata=True,
            )
            self._write_handbook_status_manifest(job_id, failed_status)
        finally:
            with self._lock:
                self._active_handbook_job_ids.discard(job_id)

    def _serialize_job_summary(self, job: dict[str, Any]) -> JobListItem:
        counts = self.db.job_counts(job["id"])
        return JobListItem(
            id=job["id"],
            channel_input=job["channel_input"],
            channel_title=job["channel_title"],
            normalized_channel_url=job["normalized_channel_url"],
            status=job["status"],
            phase=job["phase"],
            created_at=job["created_at"],
            updated_at=job["updated_at"],
            total_videos=counts["total_videos"],
            counts=JobCounts.model_validate(counts),
        )

    def _serialize_video(self, video: dict[str, Any]) -> VideoStatusItem:
        return VideoStatusItem(
            video_id=video["video_id"],
            title=video["title"],
            url=video["url"],
            published_at=video["published_at"],
            duration_seconds=video["duration_seconds"],
            visibility=video["visibility"],
            sequence=video["sequence"],
            status=self._video_status(video),
            transcript_status=video["transcript_status"],
            transcript_language=video["transcript_language"],
            transcript_is_generated=video["transcript_is_generated"],
            transcript_error_code=video["transcript_error_code"],
            transcript_error_message=video["transcript_error_message"],
            summary_status=video["summary_status"],
            summary_error_code=video["summary_error_code"],
            summary_error_message=video["summary_error_message"],
            raw_path=self._display_path(video["raw_path"]),
            clean_json_path=self._display_path(video["clean_json_path"]),
            clean_md_path=self._display_path(video["clean_md_path"]),
        )

    def _display_path(self, path: str | Path | None) -> str | None:
        if not path:
            return None
        resolved = Path(path)
        try:
            return str(resolved.relative_to(self.settings.data_dir))
        except ValueError:
            try:
                return str(resolved.relative_to(self.settings.base_dir))
            except ValueError:
                return resolved.name

    @staticmethod
    def _video_status(video: dict[str, Any]) -> str:
        if video["summary_status"] == "done":
            return "done"
        if video["summary_status"] == "failed":
            return "summary_failed"
        if video["transcript_status"] == "failed":
            return "transcript_failed"
        if video["transcript_status"] == "skipped":
            return "skipped"
        if video["transcript_status"] == "done":
            return "transcript_done"
        if video["transcript_status"] == "running" or video["summary_status"] == "running":
            return "running"
        return "pending"

    def _ensure_llm_configured(self) -> None:
        config = self.current_openai_config()
        if not config.configured:
            missing = ", ".join(config.missing_fields())
            raise ConfigurationError(f"Missing LLM configuration: {missing}")

    def current_openai_config(self) -> OpenAIConfig:
        return self.config_store.get_openai_config()

    def _runtime_summarizer(self) -> Any:
        if self.summarizer is not None:
            return self.summarizer
        config = self.current_openai_config()
        if not config.configured:
            return UnconfiguredSummarizer(config.missing_fields())
        gateway = OpenAIChatGateway(
            api_key=config.api_key or "",
            model=config.model or "",
            base_url=config.base_url,
        )
        return OpenAISummarizer(gateway, max_chars=self.settings.summary_chunk_chars)

    def _runtime_handbook_builder(self) -> Any:
        if self.handbook_builder is not None:
            return self.handbook_builder
        config = self.current_openai_config()
        if not config.configured:
            return UnconfiguredHandbookBuilder(config.missing_fields())
        gateway = OpenAIChatGateway(
            api_key=config.api_key or "",
            model=config.model or "",
            base_url=config.base_url,
        )
        return HandbookBuilder(gateway)

    def _summary_video_workers(self) -> int:
        return max(1, self.current_openai_config().summary_workers)

    def _should_retry_transcript_failure(self, failure: TranscriptFailure) -> bool:
        return failure.code in {"request_blocked", "transcript_error"}

    def _retry_delay_seconds(self, attempt_index: int) -> float:
        return max(0.0, self.settings.retry_backoff_seconds * attempt_index)

    def _fetch_transcript_with_retry(
        self,
        *,
        video_id: str,
    ) -> tuple[TranscriptPayload | None, TranscriptFailure | None]:
        max_retries = max(0, self.settings.transcript_retry_attempts)
        retries_used = 0

        while True:
            try:
                return self.transcript_client.fetch_transcript(video_id), None
            except Exception as exc:
                failure = classify_transcript_exception(exc)
                if not self._should_retry_transcript_failure(failure) or retries_used >= max_retries:
                    return None, failure
                retries_used += 1
                time.sleep(self._retry_delay_seconds(retries_used))

    def _summarize_with_retry(
        self,
        *,
        transcript_payload: TranscriptPayload,
        video_title: str,
        video_url: str,
    ) -> StructuredSummary:
        summarizer = self._runtime_summarizer()
        max_retries = max(0, self.settings.summary_retry_attempts)
        retries_used = 0

        while True:
            try:
                return summarizer.summarize(
                    transcript_payload,
                    video_title=video_title,
                    video_url=video_url,
                )
            except Exception:
                if retries_used >= max_retries:
                    raise
                retries_used += 1
                time.sleep(self._retry_delay_seconds(retries_used))

    def _reset_failed_video_states_for_retry(self, job_id: str) -> int:
        reset_count = 0
        for video in self.db.list_videos(job_id):
            if video["transcript_status"] in {"failed", "running"}:
                self.db.update_video(
                    job_id,
                    video["video_id"],
                    transcript_status="pending",
                    transcript_language=None,
                    transcript_is_generated=None,
                    raw_path=None,
                    transcript_error_code=None,
                    transcript_error_message=None,
                    summary_status="pending",
                    clean_json_path=None,
                    clean_md_path=None,
                    summary_error_code=None,
                    summary_error_message=None,
                )
                reset_count += 1
                continue

            if video["transcript_status"] == "done" and video["summary_status"] in {"failed", "running"}:
                self.db.update_video(
                    job_id,
                    video["video_id"],
                    summary_status="pending",
                    clean_json_path=None,
                    clean_md_path=None,
                    summary_error_code=None,
                    summary_error_message=None,
                )
                reset_count += 1
        return reset_count

    def _get_job_for_post_processing(self, job_id: str) -> dict[str, Any]:
        job = self.db.get_job(job_id)
        if not job:
            raise JobNotFoundError(f"Job {job_id} was not found.")
        if job["status"] in ACTIVE_JOB_STATUSES:
            raise JobStateError("Wait for the extraction job to finish before building the handbook.")
        return job

    def _load_summary_documents(self, job_id: str) -> list[VideoSummaryDocument]:
        documents: list[VideoSummaryDocument] = []
        for video in self.db.list_done_summary_videos(job_id):
            clean_json_path = video.get("clean_json_path")
            if not clean_json_path:
                continue
            summary_payload = self.storage.read_json(Path(clean_json_path))
            documents.append(
                VideoSummaryDocument(
                    video_id=video["video_id"],
                    title=video["title"],
                    url=video["url"],
                    published_at=video["published_at"],
                    sequence=video["sequence"],
                    summary=StructuredSummary.model_validate(summary_payload),
                )
            )
        return documents

    def _load_handbook_status(self, job_id: str) -> HandbookBuildStatus:
        manifest_path = self.storage.handbook_manifest_path(job_id)
        payload = self.storage.read_optional_json(manifest_path)
        if not payload:
            return HandbookBuildStatus()
        resolved_payload = dict(payload)
        source_videos = resolved_payload.get("source_videos")
        source_video_count = resolved_payload.get("source_video_count")
        resolved_payload["source_videos"] = len(source_videos) if isinstance(source_videos, list) else int(source_video_count or source_videos or 0)
        resolved_payload.setdefault("status", "completed")
        resolved_payload.setdefault("category_count", len(resolved_payload.get("categories", [])))
        resolved_payload.setdefault("entry_count", len(resolved_payload.get("entries", [])))
        resolved_payload["output_dir"] = self._display_path(self.storage.handbook_root_dir(job_id))
        resolved_payload["guide_path"] = self._display_path(self.storage.handbook_guide_path(job_id))
        resolved_payload["index_path"] = self._display_path(self.storage.handbook_index_path(job_id))
        resolved_payload["entry_skill_path"] = self._display_path(self.storage.handbook_entry_skill_path(job_id))
        resolved_payload["manifest_path"] = self._display_path(manifest_path)
        return HandbookBuildStatus.model_validate(resolved_payload)

    def _prepare_handbook_status_payload(
        self,
        job_id: str,
        *,
        source_videos: int,
        status: str,
        error_message: str | None,
        book_title: str | None = None,
        book_slug: str | None = None,
        description: str | None = None,
        category_count: int | None = None,
        entry_count: int | None = None,
        preserve_existing_metadata: bool = False,
    ) -> dict[str, Any]:
        existing = self._load_handbook_status(job_id) if preserve_existing_metadata else HandbookBuildStatus()
        manifest_path = self.storage.handbook_manifest_path(job_id)
        return {
            "status": status,
            "book_title": book_title if book_title is not None else existing.book_title,
            "book_slug": book_slug if book_slug is not None else existing.book_slug,
            "description": description if description is not None else existing.description,
            "category_count": category_count if category_count is not None else existing.category_count,
            "entry_count": entry_count if entry_count is not None else existing.entry_count,
            "source_videos": source_videos,
            "last_run_at": timestamp_now(),
            "error_message": error_message,
            "output_dir": self._display_path(self.storage.handbook_root_dir(job_id)),
            "guide_path": self._display_path(self.storage.handbook_guide_path(job_id)),
            "index_path": self._display_path(self.storage.handbook_index_path(job_id)),
            "entry_skill_path": self._display_path(self.storage.handbook_entry_skill_path(job_id)),
            "manifest_path": self._display_path(manifest_path),
        }

    def _write_handbook_status_manifest(self, job_id: str, payload: dict[str, Any]) -> Path:
        manifest_path = self.storage.handbook_manifest_path(job_id)
        resolved_payload = dict(payload)
        resolved_payload.setdefault("output_dir", "handbook")
        resolved_payload.setdefault("guide_path", "handbook/GUIDE.md")
        resolved_payload.setdefault("index_path", "handbook/INDEX.md")
        resolved_payload.setdefault("entry_skill_path", "handbook/entry_skill/SKILL.md")
        resolved_payload.setdefault("manifest_path", "handbook/manifest.json")
        self.storage.write_json(manifest_path, resolved_payload)
        return manifest_path

    def _mark_inflight_handbook_builds_failed(self) -> None:
        for manifest_path in self.storage.jobs_dir.glob("*/handbook/manifest.json"):
            payload = self.storage.read_optional_json(manifest_path)
            if not payload or payload.get("status") not in {"queued", "running"}:
                continue
            resolved_payload = dict(payload)
            resolved_payload["status"] = "failed"
            resolved_payload["error_message"] = (
                resolved_payload.get("error_message")
                or "Service restarted while the handbook build was running."
            )
            resolved_payload["last_run_at"] = timestamp_now()
            self.storage.write_json(manifest_path, resolved_payload)

    def _ensure_no_other_active_job(self, allowed_job_id: str | None = None) -> None:
        active_job_id = self.active_job_id()
        if active_job_id and active_job_id != allowed_job_id:
            raise ActiveJobError("Another job is already running. Wait for it to finish or resume later.")

    def active_job_id(self) -> str | None:
        with self._lock:
            if self._active_job_id:
                return self._active_job_id
        return self.db.active_job_id()

    def _start_job(self, job_id: str) -> None:
        with self._lock:
            if self._active_job_id and self._active_job_id != job_id:
                raise ActiveJobError("Another job is already running.")
            self._active_job_id = job_id
        if self.inline_jobs:
            self._run_job(job_id)
            return
        thread = threading.Thread(target=self._run_job, args=(job_id,), daemon=True)
        thread.start()

    def _run_job(self, job_id: str) -> None:
        try:
            self._execute_job(job_id)
        except Exception as exc:
            self.db.add_job_error(job_id, "job_failed", str(exc))
            self.db.update_job(
                job_id,
                status="failed",
                phase="failed",
                error_message=str(exc),
                current_video_id=None,
                current_video_title=None,
                finished_at=timestamp_now(),
            )
        finally:
            with self._lock:
                if self._active_job_id == job_id:
                    self._active_job_id = None

    def _execute_job(self, job_id: str) -> None:
        job = self.db.get_job(job_id)
        if not job:
            raise JobNotFoundError(f"Job {job_id} was not found.")

        if not job["started_at"]:
            self.db.update_job(job_id, started_at=timestamp_now())

        if self.db.video_count(job_id) == 0:
            self._resolve_and_enumerate(job_id, job)

        blocked_streak = self._fetch_missing_transcripts(job_id)
        if blocked_streak >= self.settings.request_block_abort_threshold:
            note = "Repeated transcript blocking detected. Resume the job later."
            self.db.add_job_error(job_id, "request_blocked_abort", note)
            self._finalize_job(job_id, forced_status="partial", error_message=note)
            return

        self._summarize_completed_transcripts(job_id)
        self._finalize_job(job_id)

    def _resolve_and_enumerate(self, job_id: str, job: dict[str, Any]) -> None:
        self.db.update_job(
            job_id,
            status="resolving_channel",
            phase="resolving_channel",
            current_video_id=None,
            current_video_title=None,
        )
        normalized_url = normalize_channel_input(job["channel_input"])
        self.db.update_job(job_id, normalized_channel_url=normalized_url)

        self.db.update_job(job_id, status="enumerating_videos", phase="enumerating_videos")
        catalog = self.channel_client.list_channel(normalized_url, max_videos=job["max_videos"])
        self.storage.ensure_job_dirs(job_id)
        self.storage.write_json(
            self.storage.channel_manifest_path(job_id),
            {
                "channel_input": job["channel_input"],
                **catalog.to_storage_dict(),
            },
        )
        self.storage.write_json(
            self.storage.videos_manifest_path(job_id),
            [video.to_storage_dict() for video in catalog.videos],
        )
        self.db.replace_videos(job_id, catalog.videos)
        self.db.update_job(
            job_id,
            normalized_channel_url=catalog.normalized_url,
            channel_id=catalog.channel_id,
            channel_title=catalog.channel_title,
            total_videos=len(catalog.videos),
        )

    def _fetch_missing_transcripts(self, job_id: str) -> int:
        blocked_streak = 0
        pending_videos = self.db.list_pending_transcript_videos(job_id)
        if not pending_videos:
            return blocked_streak

        self.db.update_job(job_id, status="fetching_transcripts", phase="fetching_transcripts")
        for video in pending_videos:
            self.db.update_job(
                job_id,
                status="fetching_transcripts",
                phase="fetching_transcripts",
                current_video_id=video["video_id"],
                current_video_title=video["title"],
            )
            self.db.update_video(
                job_id,
                video["video_id"],
                transcript_status="running",
                transcript_error_code=None,
                transcript_error_message=None,
            )
            transcript, failure = self._fetch_transcript_with_retry(video_id=video["video_id"])
            if failure is not None:
                status = "skipped" if failure.should_skip else "failed"
                self.db.update_video(
                    job_id,
                    video["video_id"],
                    transcript_status=status,
                    transcript_error_code=failure.code,
                    transcript_error_message=failure.message,
                    summary_status="pending",
                )
                self.db.add_job_error(
                    job_id,
                    failure.code,
                    failure.message,
                    video_id=video["video_id"],
                )
                blocked_streak = blocked_streak + 1 if failure.blocked else 0
                if blocked_streak >= self.settings.request_block_abort_threshold:
                    break
                continue

            assert transcript is not None
            blocked_streak = 0
            raw_path = self.storage.write_json(
                self.storage.raw_transcript_path(job_id, video["video_id"]),
                transcript.to_storage_dict(),
            )
            self.db.update_video(
                job_id,
                video["video_id"],
                transcript_status="done",
                transcript_language=transcript.language_code,
                transcript_is_generated=int(transcript.is_generated),
                raw_path=str(raw_path),
                transcript_error_code=None,
                transcript_error_message=None,
            )
        return blocked_streak

    def _summarize_completed_transcripts(self, job_id: str) -> None:
        pending_videos = self.db.list_pending_summary_videos(job_id)
        if not pending_videos:
            return

        workers = min(self._summary_video_workers(), len(pending_videos))
        self.db.update_job(job_id, status="summarizing", phase="summarizing")

        if workers == 1:
            for video in pending_videos:
                self.db.update_job(
                    job_id,
                    status="summarizing",
                    phase="summarizing",
                    current_video_id=video["video_id"],
                    current_video_title=video["title"],
                )
                self._summarize_single_video(job_id, video)
            return

        total = len(pending_videos)
        self.db.update_job(
            job_id,
            status="summarizing",
            phase="summarizing",
            current_video_id=None,
            current_video_title=f"Parallel summarizing 0/{total} videos",
        )
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="summary-worker") as executor:
            future_to_video = {
                executor.submit(self._summarize_single_video, job_id, video): video for video in pending_videos
            }
            completed = 0
            for future in as_completed(future_to_video):
                video = future_to_video[future]
                try:
                    result = future.result()
                except Exception as exc:
                    self.db.update_video(
                        job_id,
                        video["video_id"],
                        summary_status="failed",
                        summary_error_code="summary_failed",
                        summary_error_message=str(exc),
                    )
                    self.db.add_job_error(
                        job_id,
                        "summary_failed",
                        str(exc),
                        video_id=video["video_id"],
                    )
                    result = SummaryTaskResult(video_id=video["video_id"], title=video["title"], success=False)
                completed += 1
                status_label = "done" if result.success else "failed"
                self.db.update_job(
                    job_id,
                    status="summarizing",
                    phase="summarizing",
                    current_video_id=None,
                    current_video_title=f"Parallel summary progress {completed}/{total} | {result.title} {status_label}",
                )

    def _summarize_single_video(self, job_id: str, video: dict[str, Any]) -> SummaryTaskResult:
        self.db.update_video(
            job_id,
            video["video_id"],
            summary_status="running",
            summary_error_code=None,
            summary_error_message=None,
        )
        transcript_payload = TranscriptPayload.from_storage_dict(
            self.storage.read_json(Path(video["raw_path"]))
        )
        try:
            summary = self._summarize_with_retry(
                transcript_payload=transcript_payload,
                video_title=video["title"],
                video_url=video["url"],
            )
        except Exception as exc:
            self.db.update_video(
                job_id,
                video["video_id"],
                summary_status="failed",
                summary_error_code="summary_failed",
                summary_error_message=str(exc),
            )
            self.db.add_job_error(
                job_id,
                "summary_failed",
                str(exc),
                video_id=video["video_id"],
            )
            return SummaryTaskResult(video_id=video["video_id"], title=video["title"], success=False)

        json_path = self.storage.write_json(
            self.storage.clean_json_path(job_id, video["video_id"]),
            summary.model_dump(),
        )
        markdown_path = self.storage.write_text(
            self.storage.clean_markdown_path(job_id, video["video_id"]),
            render_summary_markdown(summary, video_title=video["title"]),
        )
        self.db.update_video(
            job_id,
            video["video_id"],
            summary_status="done",
            clean_json_path=str(json_path),
            clean_md_path=str(markdown_path),
            summary_error_code=None,
            summary_error_message=None,
        )
        return SummaryTaskResult(video_id=video["video_id"], title=video["title"], success=True)

    def _finalize_job(
        self,
        job_id: str,
        *,
        forced_status: str | None = None,
        error_message: str | None = None,
    ) -> None:
        detail = self.get_job_detail(job_id)
        status = forced_status
        if status is None:
            if detail.counts.transcript_failed or detail.counts.summary_failed:
                status = "partial"
            elif (
                detail.counts.transcript_done + detail.counts.transcript_skipped == detail.counts.total_videos
                and detail.counts.summary_done == detail.counts.transcript_done
            ):
                status = "completed"
            else:
                status = "partial"
        archive_path = self._build_export(job_id)
        self.db.update_job(
            job_id,
            status=status,
            phase=status,
            current_video_id=None,
            current_video_title=None,
            export_path=str(archive_path),
            error_message=error_message,
            finished_at=timestamp_now(),
        )

    def _build_export(self, job_id: str) -> Path:
        job = self.db.get_job(job_id)
        if not job:
            raise JobNotFoundError(f"Job {job_id} was not found.")
        videos = self.db.list_videos(job_id)
        raw_paths = [Path(video["raw_path"]) for video in videos if video["raw_path"]]
        clean_json_paths = [Path(video["clean_json_path"]) for video in videos if video["clean_json_path"]]
        clean_markdown_paths = [Path(video["clean_md_path"]) for video in videos if video["clean_md_path"]]
        archive_path = self.storage.build_export_zip(
            job_id,
            channel_title=job["channel_title"],
            raw_paths=raw_paths,
            clean_json_paths=clean_json_paths,
            clean_markdown_paths=clean_markdown_paths,
        )
        return archive_path
