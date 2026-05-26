from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path


PACKAGE_DIR = Path(__file__).resolve().parent


def _env_int(name: str, default: int, *, minimum: int = 1) -> int:
    raw_value = os.getenv(name)
    if raw_value is None:
        return default
    try:
        return max(minimum, int(raw_value))
    except ValueError:
        return default


def _env_float(name: str, default: float, *, minimum: float = 0.0) -> float:
    raw_value = os.getenv(name)
    if raw_value is None:
        return default
    try:
        return max(minimum, float(raw_value))
    except ValueError:
        return default


@dataclass(frozen=True)
class Settings:
    root_dir: Path
    package_dir: Path
    data_dir: Path
    jobs_dir: Path
    db_path: Path
    templates_dir: Path
    static_dir: Path
    default_openai_api_key: str | None
    default_openai_model: str | None
    default_openai_base_url: str | None
    summary_chunk_chars: int = 8000
    summary_video_workers: int = 4
    transcript_retry_attempts: int = 2
    summary_retry_attempts: int = 2
    retry_backoff_seconds: float = 1.0
    request_block_abort_threshold: int = 3
    recent_jobs_limit: int = 12
    inline_jobs: bool = False

    @classmethod
    def from_env(
        cls,
        *,
        root_dir: Path | None = None,
        data_dir: Path | None = None,
        inline_jobs: bool = False,
    ) -> "Settings":
        resolved_root = root_dir or PACKAGE_DIR.parent
        resolved_data_dir = Path(
            os.getenv("CHANNEL_EXTRACTOR_DATA_DIR", str(data_dir or resolved_root / "data"))
        )
        return cls(
            root_dir=resolved_root,
            package_dir=PACKAGE_DIR,
            data_dir=resolved_data_dir,
            jobs_dir=resolved_data_dir / "jobs",
            db_path=resolved_data_dir / "app.db",
            templates_dir=PACKAGE_DIR / "templates",
            static_dir=PACKAGE_DIR / "static",
            default_openai_api_key=os.getenv("OPENAI_API_KEY"),
            default_openai_model=os.getenv("OPENAI_MODEL"),
            default_openai_base_url=os.getenv("OPENAI_BASE_URL"),
            summary_video_workers=_env_int("CHANNEL_EXTRACTOR_SUMMARY_VIDEO_WORKERS", 4),
            transcript_retry_attempts=_env_int("CHANNEL_EXTRACTOR_TRANSCRIPT_RETRY_ATTEMPTS", 2, minimum=0),
            summary_retry_attempts=_env_int("CHANNEL_EXTRACTOR_SUMMARY_RETRY_ATTEMPTS", 2, minimum=0),
            retry_backoff_seconds=_env_float("CHANNEL_EXTRACTOR_RETRY_BACKOFF_SECONDS", 1.0, minimum=0.0),
            inline_jobs=inline_jobs,
        )

    def ensure_runtime_dirs(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.jobs_dir.mkdir(parents=True, exist_ok=True)
