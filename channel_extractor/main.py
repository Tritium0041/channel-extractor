from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from .config import Settings
from .jobs import ActiveJobError, AppServices, ConfigurationError, JobNotFoundError, JobService, JobStateError, build_services
from .runtime_config import OpenAIConfig
from .schemas import CreateJobRequest, HandbookBuildStatus, JobDetailResponse, JobListItem, OpenAISettingsResponse, UpdateOpenAISettingsRequest


JOB_STATUS_LABELS = {
    "pending": "等待中",
    "resolving_channel": "解析频道",
    "enumerating_videos": "读取视频",
    "fetching_transcripts": "抓取字幕",
    "summarizing": "生成整理",
    "completed": "已完成",
    "partial": "部分完成",
    "interrupted": "已中断",
    "failed": "失败",
}

VIDEO_STATUS_LABELS = {
    "pending": "等待中",
    "running": "处理中",
    "done": "已整理",
    "transcript_done": "待整理",
    "transcript_failed": "字幕失败",
    "summary_failed": "整理失败",
    "skipped": "已跳过",
}

FIELD_STATUS_LABELS = {
    "pending": "等待",
    "running": "处理中",
    "done": "完成",
    "failed": "失败",
    "skipped": "跳过",
}

HANDBOOK_STATUS_LABELS = {
    "not_started": "未生成",
    "queued": "排队中",
    "running": "生成中",
    "completed": "已生成",
    "failed": "失败",
}


def _status_label(labels: dict[str, str], value: str | None) -> str:
    if not value:
        return "未知"
    return labels.get(value, value.replace("_", " "))


def serialize_openai_settings(config: OpenAIConfig) -> OpenAISettingsResponse:
    return OpenAISettingsResponse(
        configured=config.configured,
        missing_fields=config.missing_fields(),
        has_api_key=config.has_api_key,
        masked_api_key=config.masked_api_key,
        model=config.model,
        base_url=config.base_url,
        summary_workers=config.summary_workers,
    )


def create_app(
    *,
    settings: Settings | None = None,
    services: AppServices | None = None,
) -> FastAPI:
    resolved_settings = settings or Settings.from_env()
    resolved_services = services or build_services(resolved_settings)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        resolved_services.jobs.initialize()
        yield

    app = FastAPI(title="Patchouli Handbook", version="0.1.0", lifespan=lifespan)
    templates = Jinja2Templates(directory=str(resolved_settings.templates_dir))
    templates.env.filters["job_status_label"] = lambda value: _status_label(JOB_STATUS_LABELS, value)
    templates.env.filters["video_status_label"] = lambda value: _status_label(VIDEO_STATUS_LABELS, value)
    templates.env.filters["field_status_label"] = lambda value: _status_label(FIELD_STATUS_LABELS, value)
    templates.env.filters["handbook_status_label"] = lambda value: _status_label(HANDBOOK_STATUS_LABELS, value)

    app.state.services = resolved_services
    app.state.templates = templates
    app.mount("/static", StaticFiles(directory=str(resolved_settings.static_dir)), name="static")

    @app.get("/", response_class=HTMLResponse)
    async def index(request: Request) -> HTMLResponse:
        jobs = resolved_services.jobs.list_jobs()
        openai_settings = serialize_openai_settings(resolved_services.config.get_openai_config())
        return templates.TemplateResponse(
            request=request,
            name="index.html",
            context={
                "jobs": jobs,
                "openai_settings": openai_settings,
                "active_job_id": resolved_services.jobs.active_job_id(),
            },
        )

    @app.get("/jobs/{job_id}", response_class=HTMLResponse)
    async def job_page(request: Request, job_id: str) -> HTMLResponse:
        try:
            job = resolved_services.jobs.get_job_detail(job_id)
        except JobNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return templates.TemplateResponse(
            request=request,
            name="job_detail.html",
            context={"job": job},
        )

    @app.get("/api/jobs", response_model=list[JobListItem])
    async def list_jobs() -> list[JobListItem]:
        return resolved_services.jobs.list_jobs()

    @app.get("/api/settings/openai", response_model=OpenAISettingsResponse)
    async def get_openai_settings() -> OpenAISettingsResponse:
        return serialize_openai_settings(resolved_services.config.get_openai_config())

    @app.post("/api/settings/openai", response_model=OpenAISettingsResponse)
    async def update_openai_settings(payload: UpdateOpenAISettingsRequest) -> OpenAISettingsResponse:
        try:
            config = resolved_services.config.update_openai_config(
                api_key=payload.api_key,
                model=payload.model,
                base_url=payload.base_url,
                summary_workers=payload.summary_workers,
                update_api_key=payload.update_api_key,
                clear_api_key=payload.clear_api_key,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return serialize_openai_settings(config)

    @app.post("/api/jobs", response_model=JobDetailResponse, status_code=201)
    async def create_job(payload: CreateJobRequest) -> JobDetailResponse:
        try:
            return resolved_services.jobs.create_job(
                channel_input=payload.channel_input,
                max_videos=payload.max_videos,
            )
        except ConfigurationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except ActiveJobError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/jobs/{job_id}", response_model=JobDetailResponse)
    async def get_job(job_id: str) -> JobDetailResponse:
        try:
            return resolved_services.jobs.get_job_detail(job_id)
        except JobNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/jobs/{job_id}/resume", response_model=JobDetailResponse)
    async def resume_job(job_id: str) -> JobDetailResponse:
        try:
            return resolved_services.jobs.resume_job(job_id)
        except JobNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ConfigurationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except ActiveJobError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except JobStateError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.post("/api/jobs/{job_id}/retry-failures", response_model=JobDetailResponse)
    async def retry_failed_items(job_id: str) -> JobDetailResponse:
        try:
            return resolved_services.jobs.retry_failed_items(job_id)
        except JobNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ConfigurationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except ActiveJobError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except JobStateError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.post("/api/jobs/{job_id}/build-handbook", response_model=HandbookBuildStatus)
    async def build_job_handbook(job_id: str) -> HandbookBuildStatus:
        try:
            return resolved_services.jobs.build_handbook(job_id)
        except JobNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ConfigurationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except JobStateError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/jobs/{job_id}/distill-skill", response_model=HandbookBuildStatus)
    async def distill_job_skill(job_id: str) -> HandbookBuildStatus:
        return await build_job_handbook(job_id)

    @app.get("/api/jobs/{job_id}/export")
    async def export_job(job_id: str) -> FileResponse:
        try:
            archive_path = resolved_services.jobs.export_job_archive(job_id)
        except JobNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return FileResponse(
            path=Path(archive_path),
            media_type="application/zip",
            filename=Path(archive_path).name,
        )

    return app


app = create_app()
