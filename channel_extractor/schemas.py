from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class CreateJobRequest(BaseModel):
    channel_input: str = Field(..., min_length=1, max_length=500)
    max_videos: int | None = Field(default=None, ge=1, le=500)


class UpdateOpenAISettingsRequest(BaseModel):
    api_key: str | None = Field(default=None, max_length=500)
    model: str = Field(..., min_length=1, max_length=200)
    base_url: str | None = Field(default=None, max_length=500)
    summary_workers: int | None = Field(default=None, ge=1, le=32)
    update_api_key: bool = False
    clear_api_key: bool = False


class OpenAISettingsResponse(BaseModel):
    configured: bool
    missing_fields: list[str]
    has_api_key: bool
    masked_api_key: str | None = None
    model: str | None = None
    base_url: str | None = None
    summary_workers: int


class NotableSegment(BaseModel):
    timestamp: str = Field(..., min_length=1)
    excerpt: str = Field(..., min_length=1)
    note: str = Field(..., min_length=1)


class StructuredSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    summary_zh: str = Field(..., min_length=1)
    key_points: list[str]
    action_steps: list[str]
    tools_or_resources: list[str]
    notable_segments: list[NotableSegment]
    transcript_language: str = Field(..., min_length=1)
    source_video_url: str = Field(..., min_length=1)


class JobCounts(BaseModel):
    total_videos: int
    transcript_done: int
    transcript_skipped: int
    transcript_failed: int
    summary_done: int
    summary_failed: int


class JobErrorItem(BaseModel):
    code: str
    message: str
    video_id: str | None = None
    created_at: str


class VideoStatusItem(BaseModel):
    video_id: str
    title: str
    url: str
    published_at: str | None = None
    duration_seconds: int | None = None
    visibility: str | None = None
    sequence: int
    status: str
    transcript_status: str
    transcript_language: str | None = None
    transcript_is_generated: bool | None = None
    transcript_error_code: str | None = None
    transcript_error_message: str | None = None
    summary_status: str
    summary_error_code: str | None = None
    summary_error_message: str | None = None
    raw_path: str | None = None
    clean_json_path: str | None = None
    clean_md_path: str | None = None


class HandbookBuildStatus(BaseModel):
    status: str = "not_started"
    book_title: str | None = None
    book_slug: str | None = None
    description: str | None = None
    category_count: int = 0
    entry_count: int = 0
    source_videos: int = 0
    last_run_at: str | None = None
    error_message: str | None = None
    output_dir: str | None = None
    guide_path: str | None = None
    index_path: str | None = None
    entry_skill_path: str | None = None
    manifest_path: str | None = None


class JobListItem(BaseModel):
    id: str
    channel_input: str
    channel_title: str | None = None
    normalized_channel_url: str | None = None
    status: str
    phase: str
    created_at: str
    updated_at: str
    total_videos: int
    counts: JobCounts


class JobDetailResponse(JobListItem):
    started_at: str | None = None
    finished_at: str | None = None
    current_video_id: str | None = None
    current_video_title: str | None = None
    error_message: str | None = None
    export_path: str | None = None
    export_ready: bool
    llm_configured: bool
    handbook: HandbookBuildStatus = Field(default_factory=HandbookBuildStatus)
    errors: list[JobErrorItem]
    videos: list[VideoStatusItem]
