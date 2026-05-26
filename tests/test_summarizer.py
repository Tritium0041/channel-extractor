from __future__ import annotations

from dataclasses import dataclass

from channel_extractor.models import TranscriptPayload
from channel_extractor.summarizer import OpenAISummarizer, chunk_lines, transcript_lines


@dataclass
class FakeGateway:
    responses: list[str]

    def __post_init__(self) -> None:
        self.calls: list[list[dict[str, str]]] = []

    def complete(self, messages: list[dict[str, str]], *, json_mode: bool) -> str:
        assert json_mode is True
        self.calls.append(messages)
        return self.responses.pop(0)


def test_chunk_lines_respects_max_chars() -> None:
    payload = TranscriptPayload(
        video_id="video-1",
        language="English",
        language_code="en",
        is_generated=False,
        snippets=[
            {"start": 0, "text": "a" * 60},
            {"start": 8, "text": "b" * 60},
            {"start": 16, "text": "c" * 60},
        ],
    )

    chunks = chunk_lines(transcript_lines(payload), max_chars=90)

    assert len(chunks) == 3
    assert all(len(chunk) <= 90 for chunk in chunks)


def test_summarizer_repairs_invalid_json() -> None:
    gateway = FakeGateway(
        responses=[
            '{"summary_zh": "broken"',
            """
            {
              "summary_zh": "总结",
              "key_points": ["要点 1"],
              "action_steps": ["步骤 1"],
              "tools_or_resources": ["工具 1"],
              "notable_segments": [
                {"timestamp": "00:00", "excerpt": "片段", "note": "说明"}
              ],
              "transcript_language": "en",
              "source_video_url": "https://www.youtube.com/watch?v=video-1"
            }
            """,
        ]
    )
    summarizer = OpenAISummarizer(gateway, max_chars=8000)
    payload = TranscriptPayload(
        video_id="video-1",
        language="English",
        language_code="en",
        is_generated=False,
        snippets=[{"start": 0, "text": "one line"}],
    )

    summary = summarizer.summarize(
        payload,
        video_title="Video 1",
        video_url="https://www.youtube.com/watch?v=video-1",
    )

    assert summary.summary_zh == "总结"
    assert len(gateway.calls) == 2
