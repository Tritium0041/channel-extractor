from __future__ import annotations

import threading
import time
from io import BytesIO
from pathlib import Path
from typing import Any
import zipfile

from fastapi.testclient import TestClient

from channel_extractor.config import Settings
from channel_extractor.handbook_builder import HandbookBlueprint
from channel_extractor.jobs import build_services
from channel_extractor.main import create_app
from channel_extractor.models import ChannelCatalog, TranscriptPayload, VideoMetadata
from channel_extractor.schemas import StructuredSummary
from channel_extractor.utils import timestamp_now


class NoTranscriptFound(Exception):
    pass


class FakeChannelClient:
    def __init__(self, videos: list[VideoMetadata]) -> None:
        self.videos = videos
        self.calls: list[dict[str, Any]] = []

    def list_channel(self, channel_input: str, *, max_videos: int | None = None) -> ChannelCatalog:
        self.calls.append({"channel_input": channel_input, "max_videos": max_videos})
        videos = self.videos[:max_videos] if max_videos else self.videos
        return ChannelCatalog(
            normalized_url="https://www.youtube.com/@demo/videos",
            channel_title="Demo Channel",
            channel_id="UCdemochannel1234567890",
            videos=videos,
        )


class FakeTranscriptClient:
    def __init__(self, outcomes: dict[str, TranscriptPayload | Exception | list[TranscriptPayload | Exception]]) -> None:
        self.outcomes = {
            video_id: list(outcome) if isinstance(outcome, (list, tuple)) else outcome
            for video_id, outcome in outcomes.items()
        }
        self.calls: list[str] = []

    def fetch_transcript(self, video_id: str) -> TranscriptPayload:
        self.calls.append(video_id)
        outcome = self.outcomes[video_id]
        if isinstance(outcome, list):
            current = outcome.pop(0) if len(outcome) > 1 else outcome[0]
        else:
            current = outcome
        outcome = current
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


class FakeSummarizer:
    def __init__(
        self,
        failures: set[str] | None = None,
        *,
        transient_failures: dict[str, int] | None = None,
    ) -> None:
        self.failures = failures or set()
        self.transient_failures = dict(transient_failures or {})
        self.calls: list[str] = []

    def summarize(self, transcript: TranscriptPayload, *, video_title: str, video_url: str) -> StructuredSummary:
        self.calls.append(transcript.video_id)
        if transcript.video_id in self.failures:
            raise RuntimeError("summary failed")
        remaining_failures = self.transient_failures.get(transcript.video_id, 0)
        if remaining_failures > 0:
            self.transient_failures[transcript.video_id] = remaining_failures - 1
            raise RuntimeError("summary failed")
        return StructuredSummary.model_validate(
            {
                "summary_zh": f"{video_title} 的中文总结",
                "key_points": ["要点 1", "要点 2"],
                "action_steps": ["步骤 1", "步骤 2"],
                "tools_or_resources": ["工具 1"],
                "notable_segments": [
                    {"timestamp": "00:00", "excerpt": "片段", "note": "说明"}
                ],
                "transcript_language": transcript.language_code,
                "source_video_url": video_url,
            }
        )


class BlockingSummarizer:
    def __init__(self, *, expected_calls: int) -> None:
        self.expected_calls = expected_calls
        self.started = 0
        self.active = 0
        self.max_active = 0
        self.lock = threading.Lock()
        self.ready = threading.Event()

    def summarize(self, transcript: TranscriptPayload, *, video_title: str, video_url: str) -> StructuredSummary:
        with self.lock:
            self.started += 1
            self.active += 1
            self.max_active = max(self.max_active, self.active)
            if self.started >= self.expected_calls:
                self.ready.set()
        self.ready.wait(timeout=1.0)
        time.sleep(0.05)
        with self.lock:
            self.active -= 1
        return StructuredSummary.model_validate(
            {
                "summary_zh": f"{video_title} 的中文总结",
                "key_points": ["要点 1"],
                "action_steps": ["步骤 1"],
                "tools_or_resources": ["工具 1"],
                "notable_segments": [
                    {"timestamp": "00:00", "excerpt": "片段", "note": "说明"}
                ],
                "transcript_language": transcript.language_code,
                "source_video_url": video_url,
            }
        )


class FakeHandbookBuilder:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def build(self, documents: list[Any], *, channel_title: str | None) -> HandbookBlueprint:
        self.calls.append(
            {
                "channel_title": channel_title,
                "video_ids": [document.video_id for document in documents],
            }
        )
        return HandbookBlueprint.model_validate(
            {
                "book_title": "Game Design Patchouli Handbook",
                "book_slug": "game-design-patchouli-handbook",
                "description": "在分析游戏设计相关任务时复用该频道的工作流与检查方法。",
                "audience": "需要复用游戏设计经验的 AI agent。",
                "routing_rules": [
                    "先读 INDEX.md，再锁定最相关的 category。",
                    "第一次只展开 1-2 个 entry。",
                    "证据不足时再读 evidence。",
                ],
                "glossary": [
                    {"term": "玩家体验", "definition": "频道反复使用的设计判断目标。"}
                ],
                "categories": [
                    {
                        "title": "Review Workflows",
                        "category_slug": "review-workflows",
                        "description": "适合做设计审阅的入口分类。",
                        "when_to_read": ["需要分析或审阅游戏设计方案时。"],
                        "core_terms": ["玩家体验", "设计目标"],
                        "entry_slugs": ["combat-balance-review", "goal-framing"],
                    }
                ],
                "entries": [
                    {
                        "title": "Combat Balance Review",
                        "entry_slug": "combat-balance-review",
                        "category_slug": "review-workflows",
                        "summary": "先抽取目标与限制，再对照设计原则进行审查。",
                        "use_when": ["需要审阅战斗系统与数值反馈时。"],
                        "do_this": ["先抽取目标与限制。", "再对照设计原则进行审查。"],
                        "checklist": ["是否明确玩家体验目标。", "是否给出可执行改进项。"],
                        "anti_patterns": ["不要直接跳到结论。"],
                        "read_next": ["goal-framing"],
                        "source_video_ids": ["video-1", "video-2"],
                    },
                    {
                        "title": "Goal Framing",
                        "entry_slug": "goal-framing",
                        "category_slug": "review-workflows",
                        "summary": "在评论设计前先统一目标、限制与评价标准。",
                        "use_when": ["需要先定义设计目标再展开分析时。"],
                        "do_this": ["识别目标玩家。", "列出成败标准。"],
                        "checklist": ["目标是否可验证。"],
                        "anti_patterns": ["不要混淆目标与方案。"],
                        "read_next": [],
                        "source_video_ids": ["video-2"],
                    },
                ],
            }
        )


class BlockingHandbookBuilder:
    def __init__(self) -> None:
        self.started = threading.Event()
        self.release = threading.Event()
        self.calls: list[dict[str, Any]] = []

    def build(self, documents: list[Any], *, channel_title: str | None) -> HandbookBlueprint:
        self.calls.append(
            {
                "channel_title": channel_title,
                "video_ids": [document.video_id for document in documents],
            }
        )
        self.started.set()
        self.release.wait(timeout=1.0)
        return FakeHandbookBuilder().build(documents, channel_title=channel_title)


def make_settings(
    tmp_path: Path,
    monkeypatch: Any,
    *,
    llm_configured: bool = True,
    summary_workers: int | None = None,
    transcript_retry_attempts: int | None = None,
    summary_retry_attempts: int | None = None,
    retry_backoff_seconds: float = 0.0,
) -> Settings:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_MODEL", raising=False)
    monkeypatch.delenv("CHANNEL_EXTRACTOR_SUMMARY_VIDEO_WORKERS", raising=False)
    monkeypatch.delenv("CHANNEL_EXTRACTOR_TRANSCRIPT_RETRY_ATTEMPTS", raising=False)
    monkeypatch.delenv("CHANNEL_EXTRACTOR_SUMMARY_RETRY_ATTEMPTS", raising=False)
    monkeypatch.delenv("CHANNEL_EXTRACTOR_RETRY_BACKOFF_SECONDS", raising=False)
    if llm_configured:
        monkeypatch.setenv("OPENAI_API_KEY", "test-key")
        monkeypatch.setenv("OPENAI_MODEL", "test-model")
    if summary_workers is not None:
        monkeypatch.setenv("CHANNEL_EXTRACTOR_SUMMARY_VIDEO_WORKERS", str(summary_workers))
    if transcript_retry_attempts is not None:
        monkeypatch.setenv("CHANNEL_EXTRACTOR_TRANSCRIPT_RETRY_ATTEMPTS", str(transcript_retry_attempts))
    if summary_retry_attempts is not None:
        monkeypatch.setenv("CHANNEL_EXTRACTOR_SUMMARY_RETRY_ATTEMPTS", str(summary_retry_attempts))
    monkeypatch.setenv("CHANNEL_EXTRACTOR_RETRY_BACKOFF_SECONDS", str(retry_backoff_seconds))
    return Settings.from_env(
        root_dir=tmp_path,
        data_dir=tmp_path / "data",
        inline_jobs=True,
    )


def sample_videos() -> list[VideoMetadata]:
    return [
        VideoMetadata(
            video_id="video-1",
            title="Video 1",
            url="https://www.youtube.com/watch?v=video-1",
            published_at="2026-05-20",
            duration_seconds=120,
            visibility="public",
            sequence=1,
            metadata={"id": "video-1"},
        ),
        VideoMetadata(
            video_id="video-2",
            title="Video 2",
            url="https://www.youtube.com/watch?v=video-2",
            published_at="2026-05-21",
            duration_seconds=150,
            visibility="public",
            sequence=2,
            metadata={"id": "video-2"},
        ),
    ]


def sample_transcript(video_id: str) -> TranscriptPayload:
    return TranscriptPayload(
        video_id=video_id,
        language="English",
        language_code="en",
        is_generated=False,
        snippets=[
            {"start": 0, "duration": 4, "text": "hello world"},
            {"start": 5, "duration": 4, "text": "next line"},
        ],
    )


def seed_completed_video(services: Any, job_id: str, video: VideoMetadata) -> None:
    raw_path = services.storage.write_json(
        services.storage.raw_transcript_path(job_id, video.video_id),
        sample_transcript(video.video_id).to_storage_dict(),
    )
    clean_json_path = services.storage.write_json(
        services.storage.clean_json_path(job_id, video.video_id),
        {
            "summary_zh": "旧总结",
            "key_points": ["旧要点"],
            "action_steps": ["旧步骤"],
            "tools_or_resources": ["旧工具"],
            "notable_segments": [
                {"timestamp": "00:00", "excerpt": "片段", "note": "说明"}
            ],
            "transcript_language": "en",
            "source_video_url": video.url,
        },
    )
    clean_md_path = services.storage.write_text(
        services.storage.clean_markdown_path(job_id, video.video_id),
        "# 旧总结",
    )
    services.db.upsert_video(
        job_id,
        {
            "video_id": video.video_id,
            "title": video.title,
            "url": video.url,
            "published_at": video.published_at,
            "duration_seconds": video.duration_seconds,
            "visibility": video.visibility,
            "sequence": video.sequence,
            "metadata_json": "{}",
            "transcript_status": "done",
            "transcript_language": "en",
            "transcript_is_generated": 0,
            "raw_path": str(raw_path),
            "transcript_error_code": None,
            "transcript_error_message": None,
            "summary_status": "done",
            "clean_json_path": str(clean_json_path),
            "clean_md_path": str(clean_md_path),
            "summary_error_code": None,
            "summary_error_message": None,
        },
    )


def wait_for_handbook_status(client: TestClient, job_id: str, expected_status: str, *, timeout_seconds: float = 1.5) -> dict[str, Any]:
    deadline = time.time() + timeout_seconds
    last_payload: dict[str, Any] | None = None
    while time.time() < deadline:
        response = client.get(f"/api/jobs/{job_id}")
        assert response.status_code == 200
        last_payload = response.json()
        if last_payload["handbook"]["status"] == expected_status:
            return last_payload
        time.sleep(0.02)
    raise AssertionError(f"Timed out waiting for handbook status {expected_status}; last payload: {last_payload}")


def test_api_completes_job_when_only_skipped_videos_remain(tmp_path: Path, monkeypatch: Any) -> None:
    settings = make_settings(tmp_path, monkeypatch)
    channel_client = FakeChannelClient(sample_videos())
    transcript_client = FakeTranscriptClient(
        {
            "video-1": sample_transcript("video-1"),
            "video-2": NoTranscriptFound("No transcript available"),
        }
    )
    summarizer = FakeSummarizer()
    services = build_services(
        settings,
        channel_client=channel_client,
        transcript_client=transcript_client,
        summarizer=summarizer,
    )
    app = create_app(settings=settings, services=services)

    with TestClient(app) as client:
        response = client.post(
            "/api/jobs",
            json={"channel_input": "https://www.youtube.com/@demo"},
        )
        assert response.status_code == 201
        payload = response.json()
        assert payload["status"] == "completed"
        assert payload["counts"]["transcript_done"] == 1
        assert payload["counts"]["transcript_skipped"] == 1
        assert payload["counts"]["summary_done"] == 1
        assert payload["videos"][0]["raw_path"] == "jobs/" + payload["id"] + "/raw/video-1.json"
        assert payload["videos"][0]["clean_json_path"] == "jobs/" + payload["id"] + "/clean/video-1.json"
        assert payload["videos"][0]["clean_md_path"] == "jobs/" + payload["id"] + "/clean/video-1.md"
        assert str(tmp_path) not in payload["videos"][0]["clean_md_path"]

        jobs_response = client.get("/api/jobs")
        assert jobs_response.status_code == 200
        assert len(jobs_response.json()) == 1

        export_response = client.get(f"/api/jobs/{payload['id']}/export")
        assert export_response.status_code == 200
        archive = zipfile.ZipFile(BytesIO(export_response.content))
        names = archive.namelist()
        assert any(name.endswith("/channel.json") for name in names)
        assert any(name.endswith("/videos.json") for name in names)
        assert any(name.endswith("/raw/video-1.json") for name in names)
        assert any(name.endswith("/clean/video-1.json") for name in names)
        assert any(name.endswith("/clean/video-1.md") for name in names)


def test_transcript_failures_are_retried_automatically(tmp_path: Path, monkeypatch: Any) -> None:
    settings = make_settings(tmp_path, monkeypatch, transcript_retry_attempts=1)
    transcript_client = FakeTranscriptClient(
        {
            "video-1": [RuntimeError("temporary transcript failure"), sample_transcript("video-1")],
        }
    )
    services = build_services(
        settings,
        channel_client=FakeChannelClient(sample_videos()),
        transcript_client=transcript_client,
        summarizer=FakeSummarizer(),
    )
    app = create_app(settings=settings, services=services)

    with TestClient(app) as client:
        response = client.post(
            "/api/jobs",
            json={"channel_input": "https://www.youtube.com/@demo", "max_videos": 1},
        )
        assert response.status_code == 201
        payload = response.json()
        assert payload["status"] == "completed"
        assert payload["counts"]["transcript_done"] == 1
        assert payload["counts"]["transcript_failed"] == 0
        assert transcript_client.calls == ["video-1", "video-1"]


def test_summary_failures_are_retried_automatically(tmp_path: Path, monkeypatch: Any) -> None:
    settings = make_settings(tmp_path, monkeypatch, summary_retry_attempts=1)
    summarizer = FakeSummarizer(transient_failures={"video-1": 1})
    services = build_services(
        settings,
        channel_client=FakeChannelClient(sample_videos()),
        transcript_client=FakeTranscriptClient({"video-1": sample_transcript("video-1")}),
        summarizer=summarizer,
    )
    app = create_app(settings=settings, services=services)

    with TestClient(app) as client:
        response = client.post(
            "/api/jobs",
            json={"channel_input": "https://www.youtube.com/@demo", "max_videos": 1},
        )
        assert response.status_code == 201
        payload = response.json()
        assert payload["status"] == "completed"
        assert payload["counts"]["summary_done"] == 1
        assert payload["counts"]["summary_failed"] == 0
        assert summarizer.calls == ["video-1", "video-1"]


def test_settings_api_persists_openai_config_and_enables_job_creation(tmp_path: Path, monkeypatch: Any) -> None:
    settings = make_settings(tmp_path, monkeypatch, llm_configured=False)
    services = build_services(
        settings,
        channel_client=FakeChannelClient(sample_videos()),
        transcript_client=FakeTranscriptClient({"video-1": sample_transcript("video-1")}),
        summarizer=FakeSummarizer(),
    )
    app = create_app(settings=settings, services=services)

    with TestClient(app) as client:
        initial = client.get("/api/settings/openai")
        assert initial.status_code == 200
        assert initial.json()["configured"] is False

        save_response = client.post(
            "/api/settings/openai",
            json={
                "api_key": "sk-test-key",
                "model": "gpt-4.1-mini",
                "base_url": "https://example.com/v1",
                "update_api_key": True,
                "clear_api_key": False,
            },
        )
        assert save_response.status_code == 200
        payload = save_response.json()
        assert payload["configured"] is True
        assert payload["has_api_key"] is True
        assert payload["masked_api_key"].startswith("sk-t")
        assert payload["model"] == "gpt-4.1-mini"
        assert payload["base_url"] == "https://example.com/v1"
        assert payload["summary_workers"] == 4

        job_response = client.post("/api/jobs", json={"channel_input": "https://www.youtube.com/@demo", "max_videos": 1})
        assert job_response.status_code == 201
        assert job_response.json()["counts"]["summary_done"] == 1


def test_settings_api_updates_summary_workers(tmp_path: Path, monkeypatch: Any) -> None:
    settings = make_settings(tmp_path, monkeypatch)
    services = build_services(
        settings,
        channel_client=FakeChannelClient(sample_videos()),
        transcript_client=FakeTranscriptClient({"video-1": sample_transcript("video-1")}),
        summarizer=FakeSummarizer(),
    )
    app = create_app(settings=settings, services=services)

    with TestClient(app) as client:
        response = client.post(
            "/api/settings/openai",
            json={
                "model": "gpt-4.1-mini",
                "base_url": None,
                "summary_workers": 3,
                "update_api_key": False,
                "clear_api_key": False,
            },
        )
        assert response.status_code == 200
        assert response.json()["summary_workers"] == 3


def test_index_template_uses_localized_status_labels(tmp_path: Path, monkeypatch: Any) -> None:
    settings = make_settings(tmp_path, monkeypatch)
    services = build_services(
        settings,
        channel_client=FakeChannelClient(sample_videos()),
        transcript_client=FakeTranscriptClient({"video-1": sample_transcript("video-1")}),
        summarizer=FakeSummarizer(),
    )
    app = create_app(settings=settings, services=services)

    with TestClient(app) as client:
        create_response = client.post(
            "/api/jobs",
            json={"channel_input": "https://www.youtube.com/@demo", "max_videos": 1},
        )
        assert create_response.status_code == 201

        response = client.get("/")
        assert response.status_code == 200
        assert 'data-status="completed">已完成</span>' in response.text
        assert ">completed</span>" not in response.text


def test_detail_template_uses_localized_status_labels(tmp_path: Path, monkeypatch: Any) -> None:
    settings = make_settings(tmp_path, monkeypatch)
    services = build_services(
        settings,
        channel_client=FakeChannelClient(sample_videos()),
        transcript_client=FakeTranscriptClient({"video-1": sample_transcript("video-1")}),
        summarizer=FakeSummarizer(),
        handbook_builder=FakeHandbookBuilder(),
    )
    app = create_app(settings=settings, services=services)

    with TestClient(app) as client:
        create_response = client.post(
            "/api/jobs",
            json={"channel_input": "https://www.youtube.com/@demo", "max_videos": 1},
        )
        assert create_response.status_code == 201
        job_id = create_response.json()["id"]

        response = client.get(f"/jobs/{job_id}")
        assert response.status_code == 200
        assert 'data-status="completed">已完成</span>' in response.text
        assert 'data-status="not_started">未生成</span>' in response.text
        assert "<td>已整理</td>" in response.text
        assert "<td>完成</td>" in response.text
        assert ">completed</span>" not in response.text


def test_detail_template_compacts_error_records(tmp_path: Path, monkeypatch: Any) -> None:
    settings = make_settings(tmp_path, monkeypatch)
    services = build_services(
        settings,
        channel_client=FakeChannelClient(sample_videos()),
        transcript_client=FakeTranscriptClient({"video-1": sample_transcript("video-1")}),
        summarizer=FakeSummarizer(),
    )
    app = create_app(settings=settings, services=services)

    with TestClient(app) as client:
        create_response = client.post(
            "/api/jobs",
            json={"channel_input": "https://www.youtube.com/@demo", "max_videos": 1},
        )
        assert create_response.status_code == 201
        job_id = create_response.json()["id"]
        services.db.add_job_error(job_id, "request_blocked", "Very long upstream transcript error. " * 20)

        response = client.get(f"/jobs/{job_id}")
        assert response.status_code == 200
        assert "1 条记录，列表内滚动查看。" in response.text
        assert 'class="error-message"' in response.text
        assert "<summary>查看完整错误</summary>" in response.text


def test_job_can_build_handbook(tmp_path: Path, monkeypatch: Any) -> None:
    settings = make_settings(tmp_path, monkeypatch)
    handbook_builder = FakeHandbookBuilder()
    services = build_services(
        settings,
        channel_client=FakeChannelClient(sample_videos()),
        transcript_client=FakeTranscriptClient(
            {
                "video-1": sample_transcript("video-1"),
                "video-2": sample_transcript("video-2"),
            }
        ),
        summarizer=FakeSummarizer(),
        handbook_builder=handbook_builder,
    )
    app = create_app(settings=settings, services=services)

    with TestClient(app) as client:
        job_response = client.post("/api/jobs", json={"channel_input": "https://www.youtube.com/@demo"})
        assert job_response.status_code == 201
        job_id = job_response.json()["id"]

        build_response = client.post(f"/api/jobs/{job_id}/build-handbook")
        assert build_response.status_code == 200
        payload = build_response.json()
        assert payload["status"] == "running"

        completed_payload = wait_for_handbook_status(client, job_id, "completed")
        assert completed_payload["handbook"]["book_slug"] == "game-design-patchouli-handbook"
        assert completed_payload["handbook"]["category_count"] == 1
        assert completed_payload["handbook"]["entry_count"] == 2
        assert completed_payload["handbook"]["output_dir"] == f"jobs/{job_id}/handbook"
        assert completed_payload["handbook"]["guide_path"] == f"jobs/{job_id}/handbook/GUIDE.md"
        assert completed_payload["handbook"]["index_path"] == f"jobs/{job_id}/handbook/INDEX.md"
        assert completed_payload["handbook"]["entry_skill_path"] == f"jobs/{job_id}/handbook/entry_skill/SKILL.md"
        assert services.storage.handbook_guide_path(job_id).exists()
        assert services.storage.handbook_index_path(job_id).exists()
        assert services.storage.handbook_entry_skill_path(job_id).exists()
        assert handbook_builder.calls[0]["video_ids"] == ["video-1", "video-2"]


def test_distill_skill_alias_builds_handbook(tmp_path: Path, monkeypatch: Any) -> None:
    settings = make_settings(tmp_path, monkeypatch)
    services = build_services(
        settings,
        channel_client=FakeChannelClient(sample_videos()),
        transcript_client=FakeTranscriptClient(
            {
                "video-1": sample_transcript("video-1"),
                "video-2": sample_transcript("video-2"),
            }
        ),
        summarizer=FakeSummarizer(),
        handbook_builder=FakeHandbookBuilder(),
    )
    app = create_app(settings=settings, services=services)

    with TestClient(app) as client:
        job_response = client.post("/api/jobs", json={"channel_input": "https://www.youtube.com/@demo"})
        assert job_response.status_code == 201
        job_id = job_response.json()["id"]

        alias_response = client.post(f"/api/jobs/{job_id}/distill-skill")
        assert alias_response.status_code == 200
        payload = alias_response.json()
        assert payload["status"] == "running"

        completed_payload = wait_for_handbook_status(client, job_id, "completed")
        assert completed_payload["handbook"]["book_title"] == "Game Design Patchouli Handbook"


def test_export_includes_handbook_artifacts(tmp_path: Path, monkeypatch: Any) -> None:
    settings = make_settings(tmp_path, monkeypatch)
    services = build_services(
        settings,
        channel_client=FakeChannelClient(sample_videos()),
        transcript_client=FakeTranscriptClient(
            {
                "video-1": sample_transcript("video-1"),
                "video-2": sample_transcript("video-2"),
            }
        ),
        summarizer=FakeSummarizer(),
        handbook_builder=FakeHandbookBuilder(),
    )
    app = create_app(settings=settings, services=services)

    with TestClient(app) as client:
        job_response = client.post("/api/jobs", json={"channel_input": "https://www.youtube.com/@demo"})
        assert job_response.status_code == 201
        job_id = job_response.json()["id"]

        assert client.post(f"/api/jobs/{job_id}/build-handbook").status_code == 200
        wait_for_handbook_status(client, job_id, "completed")

        export_response = client.get(f"/api/jobs/{job_id}/export")
        assert export_response.status_code == 200
        archive = zipfile.ZipFile(BytesIO(export_response.content))
        names = archive.namelist()
        assert not any("/notion/" in name for name in names)
        assert any(name.endswith("/handbook/manifest.json") for name in names)
        assert any(name.endswith("/handbook/GUIDE.md") for name in names)
        assert any(name.endswith("/handbook/INDEX.md") for name in names)
        assert any(name.endswith("/handbook/entry_skill/SKILL.md") for name in names)


def test_handbook_build_runs_async_and_returns_immediately(tmp_path: Path, monkeypatch: Any) -> None:
    settings = make_settings(tmp_path, monkeypatch)
    handbook_builder = BlockingHandbookBuilder()
    services = build_services(
        settings,
        channel_client=FakeChannelClient(sample_videos()),
        transcript_client=FakeTranscriptClient(
            {
                "video-1": sample_transcript("video-1"),
                "video-2": sample_transcript("video-2"),
            }
        ),
        summarizer=FakeSummarizer(),
        handbook_builder=handbook_builder,
    )
    app = create_app(settings=settings, services=services)

    with TestClient(app) as client:
        job_response = client.post("/api/jobs", json={"channel_input": "https://www.youtube.com/@demo"})
        assert job_response.status_code == 201
        job_id = job_response.json()["id"]

        started_at = time.time()
        build_response = client.post(f"/api/jobs/{job_id}/build-handbook")
        elapsed = time.time() - started_at
        assert build_response.status_code == 200
        assert elapsed < 0.3
        assert build_response.json()["status"] == "running"
        assert handbook_builder.started.wait(timeout=0.3) is True

        running_payload = client.get(f"/api/jobs/{job_id}").json()
        assert running_payload["handbook"]["status"] == "running"

        handbook_builder.release.set()
        completed_payload = wait_for_handbook_status(client, job_id, "completed")
        assert completed_payload["handbook"]["book_slug"] == "game-design-patchouli-handbook"


def test_job_summarization_runs_in_parallel_when_multiple_workers_enabled(tmp_path: Path, monkeypatch: Any) -> None:
    settings = make_settings(tmp_path, monkeypatch, summary_workers=2)
    channel_client = FakeChannelClient(sample_videos())
    transcript_client = FakeTranscriptClient(
        {
            "video-1": sample_transcript("video-1"),
            "video-2": sample_transcript("video-2"),
        }
    )
    summarizer = BlockingSummarizer(expected_calls=2)
    services = build_services(
        settings,
        channel_client=channel_client,
        transcript_client=transcript_client,
        summarizer=summarizer,
    )
    app = create_app(settings=settings, services=services)

    with TestClient(app) as client:
        response = client.post("/api/jobs", json={"channel_input": "https://www.youtube.com/@demo"})
        assert response.status_code == 201
        payload = response.json()
        assert payload["status"] == "completed"
        assert payload["counts"]["summary_done"] == 2
        assert summarizer.max_active >= 2


def test_resume_only_processes_remaining_videos(tmp_path: Path, monkeypatch: Any) -> None:
    settings = make_settings(tmp_path, monkeypatch)
    videos = sample_videos()
    channel_client = FakeChannelClient(videos)
    transcript_client = FakeTranscriptClient({"video-2": sample_transcript("video-2")})
    summarizer = FakeSummarizer()
    services = build_services(
        settings,
        channel_client=channel_client,
        transcript_client=transcript_client,
        summarizer=summarizer,
    )
    app = create_app(settings=settings, services=services)

    with TestClient(app) as client:
        job_id = services.db.create_job(channel_input="@demo", max_videos=None)
        services.storage.ensure_job_dirs(job_id)
        services.storage.write_json(
            services.storage.channel_manifest_path(job_id),
            {"channel_title": "Demo Channel"},
        )
        services.storage.write_json(
            services.storage.videos_manifest_path(job_id),
            [video.to_storage_dict() for video in videos],
        )
        services.db.update_job(
            job_id,
            status="interrupted",
            phase="interrupted",
            normalized_channel_url="https://www.youtube.com/@demo/videos",
            channel_title="Demo Channel",
            channel_id="UCdemochannel1234567890",
            total_videos=2,
            started_at=timestamp_now(),
            finished_at=timestamp_now(),
        )
        seed_completed_video(services, job_id, videos[0])
        services.db.upsert_video(
            job_id,
            {
                "video_id": videos[1].video_id,
                "title": videos[1].title,
                "url": videos[1].url,
                "published_at": videos[1].published_at,
                "duration_seconds": videos[1].duration_seconds,
                "visibility": videos[1].visibility,
                "sequence": videos[1].sequence,
                "metadata_json": "{}",
                "transcript_status": "pending",
                "transcript_language": None,
                "transcript_is_generated": None,
                "raw_path": None,
                "transcript_error_code": None,
                "transcript_error_message": None,
                "summary_status": "pending",
                "clean_json_path": None,
                "clean_md_path": None,
                "summary_error_code": None,
                "summary_error_message": None,
            },
        )

        response = client.post(f"/api/jobs/{job_id}/resume")
        assert response.status_code == 200
        payload = response.json()
        assert payload["status"] == "completed"
        assert payload["counts"]["summary_done"] == 2
        assert transcript_client.calls == ["video-2"]
        assert summarizer.calls == ["video-2"]


def test_retry_failures_only_reprocesses_failed_items(tmp_path: Path, monkeypatch: Any) -> None:
    settings = make_settings(
        tmp_path,
        monkeypatch,
        transcript_retry_attempts=0,
        summary_retry_attempts=0,
    )
    transcript_client = FakeTranscriptClient(
        {
            "video-1": sample_transcript("video-1"),
            "video-2": RuntimeError("temporary transcript failure"),
        }
    )
    summarizer = FakeSummarizer(failures={"video-1"})
    services = build_services(
        settings,
        channel_client=FakeChannelClient(sample_videos()),
        transcript_client=transcript_client,
        summarizer=summarizer,
    )
    app = create_app(settings=settings, services=services)

    with TestClient(app) as client:
        create_response = client.post("/api/jobs", json={"channel_input": "https://www.youtube.com/@demo"})
        assert create_response.status_code == 201
        initial_payload = create_response.json()
        assert initial_payload["status"] == "partial"
        assert initial_payload["counts"]["transcript_failed"] == 1
        assert initial_payload["counts"]["summary_failed"] == 1

        transcript_client.outcomes["video-2"] = sample_transcript("video-2")
        summarizer.failures.clear()

        retry_response = client.post(f"/api/jobs/{initial_payload['id']}/retry-failures")
        assert retry_response.status_code == 200
        payload = retry_response.json()
        assert payload["status"] == "completed"
        assert payload["counts"]["transcript_failed"] == 0
        assert payload["counts"]["summary_failed"] == 0
        assert payload["counts"]["summary_done"] == 2
        assert transcript_client.calls == ["video-1", "video-2", "video-2"]
        assert summarizer.calls[0] == "video-1"
        assert sorted(summarizer.calls[1:]) == ["video-1", "video-2"]


def test_retry_failures_rejects_jobs_without_failed_items(tmp_path: Path, monkeypatch: Any) -> None:
    settings = make_settings(tmp_path, monkeypatch)
    services = build_services(
        settings,
        channel_client=FakeChannelClient(sample_videos()),
        transcript_client=FakeTranscriptClient({"video-1": sample_transcript("video-1")}),
        summarizer=FakeSummarizer(),
    )
    app = create_app(settings=settings, services=services)

    with TestClient(app) as client:
        create_response = client.post(
            "/api/jobs",
            json={"channel_input": "https://www.youtube.com/@demo", "max_videos": 1},
        )
        assert create_response.status_code == 201
        job_id = create_response.json()["id"]

        retry_response = client.post(f"/api/jobs/{job_id}/retry-failures")
        assert retry_response.status_code == 409
        assert "failed items" in retry_response.json()["detail"]


def test_startup_marks_running_jobs_interrupted(tmp_path: Path, monkeypatch: Any) -> None:
    settings = make_settings(tmp_path, monkeypatch)
    services = build_services(
        settings,
        channel_client=FakeChannelClient(sample_videos()),
        transcript_client=FakeTranscriptClient({"video-1": sample_transcript("video-1")}),
        summarizer=FakeSummarizer(),
    )
    services.db.initialize()
    job_id = services.db.create_job(channel_input="@demo", max_videos=None)
    services.db.update_job(
        job_id,
        status="fetching_transcripts",
        phase="fetching_transcripts",
    )
    app = create_app(settings=settings, services=services)

    with TestClient(app) as client:
        response = client.get(f"/api/jobs/{job_id}")
        assert response.status_code == 200
        payload = response.json()
        assert payload["status"] == "interrupted"


def test_create_job_requires_llm_config(tmp_path: Path, monkeypatch: Any) -> None:
    settings = make_settings(tmp_path, monkeypatch, llm_configured=False)
    services = build_services(
        settings,
        channel_client=FakeChannelClient(sample_videos()),
        transcript_client=FakeTranscriptClient({"video-1": sample_transcript("video-1")}),
        summarizer=FakeSummarizer(),
    )
    app = create_app(settings=settings, services=services)

    with TestClient(app) as client:
        response = client.post("/api/jobs", json={"channel_input": "@demo"})
        assert response.status_code == 400
        assert "OPENAI_API_KEY" in response.json()["detail"]
