from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

from .models import TranscriptPayload


PREFERRED_LANGUAGE_PREFIXES = ("zh", "en")


class TranscriptClient(Protocol):
    def fetch_transcript(self, video_id: str) -> TranscriptPayload:
        raise NotImplementedError


def select_preferred_transcript(transcripts: list[Any]) -> Any:
    if not transcripts:
        raise ValueError("No transcripts are available.")

    for generated_flag in (False, True):
        same_type = [item for item in transcripts if bool(getattr(item, "is_generated", False)) == generated_flag]
        if not same_type:
            continue
        for prefix in PREFERRED_LANGUAGE_PREFIXES:
            for candidate in same_type:
                if str(getattr(candidate, "language_code", "")).lower().startswith(prefix):
                    return candidate
        return same_type[0]
    return transcripts[0]


class YouTubeTranscriptClient:
    def __init__(self, api: Any | None = None) -> None:
        if api is None:
            from youtube_transcript_api import YouTubeTranscriptApi

            api = YouTubeTranscriptApi()
        self.api = api

    def fetch_transcript(self, video_id: str) -> TranscriptPayload:
        transcript_list = self.api.list(video_id)
        transcript = select_preferred_transcript(list(transcript_list))
        fetched = transcript.fetch()
        if hasattr(fetched, "to_raw_data"):
            snippets = fetched.to_raw_data()
        else:
            snippets = list(fetched)
        return TranscriptPayload(
            video_id=video_id,
            language=getattr(transcript, "language", getattr(fetched, "language", "unknown")),
            language_code=getattr(transcript, "language_code", getattr(fetched, "language_code", "unknown")),
            is_generated=bool(getattr(transcript, "is_generated", False)),
            snippets=snippets,
        )


@dataclass(slots=True)
class TranscriptFailure:
    code: str
    message: str
    blocked: bool = False
    should_skip: bool = False


def classify_transcript_exception(exc: Exception) -> TranscriptFailure:
    exc_name = exc.__class__.__name__
    message = str(exc).strip() or exc_name
    lowered = f"{exc_name} {message}".lower()
    if exc_name in {"RequestBlocked", "IpBlocked"} or "requestblocked" in lowered or "ipblocked" in lowered:
        return TranscriptFailure("request_blocked", message, blocked=True)
    if exc_name in {"NoTranscriptFound", "TranscriptsDisabled"} or "transcript" in lowered and "disabled" in lowered:
        return TranscriptFailure("no_transcript", message, should_skip=True)
    if exc_name in {"AgeRestricted"} or "age" in lowered and "restrict" in lowered:
        return TranscriptFailure("age_restricted", message)
    if "cookie" in lowered or "login" in lowered or "authentication" in lowered:
        return TranscriptFailure("auth_required", message)
    if exc_name in {"VideoUnavailable"} or "video unavailable" in lowered:
        return TranscriptFailure("video_unavailable", message)
    return TranscriptFailure("transcript_error", message)
