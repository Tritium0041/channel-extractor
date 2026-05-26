from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .schemas import StructuredSummary
from .utils import format_seconds


@dataclass(slots=True)
class VideoMetadata:
    video_id: str
    title: str
    url: str
    published_at: str | None
    duration_seconds: int | None
    visibility: str | None
    sequence: int
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_storage_dict(self) -> dict[str, Any]:
        return {
            "video_id": self.video_id,
            "title": self.title,
            "url": self.url,
            "published_at": self.published_at,
            "duration_seconds": self.duration_seconds,
            "duration_label": format_seconds(self.duration_seconds),
            "visibility": self.visibility,
            "sequence": self.sequence,
            "metadata": self.metadata,
        }


@dataclass(slots=True)
class ChannelCatalog:
    normalized_url: str
    channel_title: str | None
    channel_id: str | None
    videos: list[VideoMetadata]

    def to_storage_dict(self) -> dict[str, Any]:
        return {
            "normalized_url": self.normalized_url,
            "channel_title": self.channel_title,
            "channel_id": self.channel_id,
            "total_videos": len(self.videos),
        }


@dataclass(slots=True)
class TranscriptPayload:
    video_id: str
    language: str
    language_code: str
    is_generated: bool
    snippets: list[dict[str, Any]]

    def to_storage_dict(self) -> dict[str, Any]:
        return {
            "video_id": self.video_id,
            "language": self.language,
            "language_code": self.language_code,
            "is_generated": self.is_generated,
            "snippets": self.snippets,
        }

    @classmethod
    def from_storage_dict(cls, payload: dict[str, Any]) -> "TranscriptPayload":
        return cls(
            video_id=payload["video_id"],
            language=payload["language"],
            language_code=payload["language_code"],
            is_generated=bool(payload["is_generated"]),
            snippets=list(payload["snippets"]),
        )


@dataclass(slots=True)
class VideoSummaryDocument:
    video_id: str
    title: str
    url: str
    published_at: str | None
    sequence: int
    summary: StructuredSummary
