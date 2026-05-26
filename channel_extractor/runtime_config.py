from __future__ import annotations

from dataclasses import dataclass

from .config import Settings
from .db import Database


OPENAI_API_KEY_SETTING = "openai_api_key"
OPENAI_MODEL_SETTING = "openai_model"
OPENAI_BASE_URL_SETTING = "openai_base_url"
SUMMARY_VIDEO_WORKERS_SETTING = "summary_video_workers"


@dataclass(frozen=True)
class OpenAIConfig:
    api_key: str | None
    model: str | None
    base_url: str | None
    summary_workers: int

    def missing_fields(self) -> list[str]:
        missing: list[str] = []
        if not self.api_key:
            missing.append("OPENAI_API_KEY")
        if not self.model:
            missing.append("OPENAI_MODEL")
        return missing

    @property
    def configured(self) -> bool:
        return not self.missing_fields()

    @property
    def has_api_key(self) -> bool:
        return bool(self.api_key)

    @property
    def masked_api_key(self) -> str | None:
        if not self.api_key:
            return None
        if len(self.api_key) <= 8:
            return "*" * len(self.api_key)
        return f"{self.api_key[:4]}...{self.api_key[-4:]}"

class RuntimeConfigStore:
    def __init__(self, *, settings: Settings, db: Database) -> None:
        self.settings = settings
        self.db = db

    def get_openai_config(self) -> OpenAIConfig:
        overrides = self.db.get_app_settings(
            [
                OPENAI_API_KEY_SETTING,
                OPENAI_MODEL_SETTING,
                OPENAI_BASE_URL_SETTING,
                SUMMARY_VIDEO_WORKERS_SETTING,
            ]
        )
        return OpenAIConfig(
            api_key=overrides.get(OPENAI_API_KEY_SETTING, self.settings.default_openai_api_key),
            model=overrides.get(OPENAI_MODEL_SETTING, self.settings.default_openai_model),
            base_url=overrides.get(OPENAI_BASE_URL_SETTING, self.settings.default_openai_base_url),
            summary_workers=max(
                1,
                int(overrides.get(SUMMARY_VIDEO_WORKERS_SETTING, self.settings.summary_video_workers)),
            ),
        )

    def update_openai_config(
        self,
        *,
        model: str,
        base_url: str | None,
        summary_workers: int | None = None,
        api_key: str | None = None,
        update_api_key: bool = False,
        clear_api_key: bool = False,
    ) -> OpenAIConfig:
        normalized_model = model.strip()
        normalized_base_url = (base_url or "").strip() or None
        if not normalized_model:
            raise ValueError("Model is required.")
        if summary_workers is not None and summary_workers < 1:
            raise ValueError("Summary workers must be at least 1.")

        updates: dict[str, str | None] = {
            OPENAI_MODEL_SETTING: normalized_model,
            OPENAI_BASE_URL_SETTING: normalized_base_url,
        }
        if summary_workers is not None:
            updates[SUMMARY_VIDEO_WORKERS_SETTING] = str(summary_workers)
        if update_api_key:
            normalized_key = (api_key or "").strip()
            updates[OPENAI_API_KEY_SETTING] = None if clear_api_key or not normalized_key else normalized_key

        self.db.upsert_app_settings(updates)
        return self.get_openai_config()
