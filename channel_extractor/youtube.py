from __future__ import annotations

from collections.abc import Sequence
import re
from urllib.parse import urlparse, urlunparse

from .models import ChannelCatalog, VideoMetadata


HANDLE_RE = re.compile(r"^@[\w.-]+$")
CHANNEL_ID_RE = re.compile(r"^UC[\w-]{10,}$")
YOUTUBE_HOSTS = {
    "youtube.com",
    "www.youtube.com",
    "m.youtube.com",
}


def normalize_channel_input(channel_input: str) -> str:
    raw = channel_input.strip()
    if not raw:
        raise ValueError("Please provide a YouTube channel URL, @handle, or channel ID.")

    if HANDLE_RE.fullmatch(raw):
        return f"https://www.youtube.com/{raw}/videos"

    if CHANNEL_ID_RE.fullmatch(raw):
        return f"https://www.youtube.com/channel/{raw}/videos"

    candidate = raw
    if not candidate.startswith(("http://", "https://")):
        candidate = f"https://www.youtube.com/{candidate.lstrip('/')}"

    parsed = urlparse(candidate)
    if parsed.netloc not in YOUTUBE_HOSTS:
        raise ValueError("Only YouTube channel URLs are supported.")

    path_parts = [part for part in parsed.path.split("/") if part]
    if not path_parts or path_parts[0] == "watch":
        raise ValueError("Expected a channel page, not a single video URL.")

    if path_parts[0].startswith("@"):
        base_path = f"/{path_parts[0]}"
    elif path_parts[0] in {"channel", "c", "user"} and len(path_parts) >= 2:
        base_path = f"/{path_parts[0]}/{path_parts[1]}"
    else:
        raise ValueError("Unsupported YouTube channel URL format.")

    return urlunparse(("https", "www.youtube.com", f"{base_path}/videos", "", "", ""))


class YtDlpChannelClient:
    def list_channel(self, channel_input: str, *, max_videos: int | None = None) -> ChannelCatalog:
        from yt_dlp import YoutubeDL

        normalized_url = normalize_channel_input(channel_input)
        options = {
            "quiet": True,
            "extract_flat": True,
            "skip_download": True,
            "ignoreerrors": True,
            "no_warnings": True,
        }
        with YoutubeDL(options) as downloader:
            info = downloader.extract_info(normalized_url, download=False)
            sanitized = downloader.sanitize_info(info)

        entries = self._normalize_entries(sanitized.get("entries") or [])
        if max_videos is not None:
            entries = entries[:max_videos]

        videos = [
            VideoMetadata(
                video_id=entry["video_id"],
                title=entry["title"],
                url=entry["url"],
                published_at=entry.get("published_at"),
                duration_seconds=entry.get("duration_seconds"),
                visibility=entry.get("visibility"),
                sequence=index,
                metadata=entry["metadata"],
            )
            for index, entry in enumerate(entries, start=1)
        ]
        if not videos:
            raise ValueError("No videos were found for this channel.")

        channel_title = sanitized.get("channel") or sanitized.get("title")
        channel_id = sanitized.get("channel_id")
        if not channel_id:
            channel_id = sanitized.get("id") if str(sanitized.get("id", "")).startswith("UC") else None
        if not channel_id and videos:
            channel_id = videos[0].metadata.get("channel_id")
        return ChannelCatalog(
            normalized_url=normalized_url,
            channel_title=channel_title,
            channel_id=channel_id,
            videos=videos,
        )

    @staticmethod
    def _normalize_entries(entries: Sequence[dict]) -> list[dict]:
        normalized: list[dict] = []
        for entry in entries:
            if not entry:
                continue
            video_id = entry.get("id")
            if not video_id:
                continue
            published_at = entry.get("upload_date")
            if isinstance(published_at, str) and re.fullmatch(r"\d{8}", published_at):
                published_at = f"{published_at[0:4]}-{published_at[4:6]}-{published_at[6:8]}"
            url = entry.get("webpage_url") or entry.get("url")
            if not url or not str(url).startswith("http"):
                url = f"https://www.youtube.com/watch?v={video_id}"
            normalized.append(
                {
                    "video_id": video_id,
                    "title": entry.get("title") or video_id,
                    "url": url,
                    "published_at": published_at,
                    "duration_seconds": entry.get("duration"),
                    "visibility": entry.get("availability"),
                    "metadata": entry,
                }
            )
        return normalized
