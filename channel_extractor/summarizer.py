from __future__ import annotations

from collections.abc import Sequence
import json
from typing import Protocol

from pydantic import ValidationError

from .models import TranscriptPayload
from .schemas import StructuredSummary
from .utils import format_seconds


class ChatGateway(Protocol):
    def complete(self, messages: Sequence[dict[str, str]], *, json_mode: bool) -> str:
        raise NotImplementedError


def transcript_lines(payload: TranscriptPayload) -> list[str]:
    lines: list[str] = []
    for item in payload.snippets:
        text = str(item.get("text", "")).strip()
        if not text:
            continue
        timestamp = format_seconds(item.get("start", 0))
        lines.append(f"[{timestamp}] {text}")
    return lines


def chunk_lines(lines: Sequence[str], *, max_chars: int) -> list[str]:
    chunks: list[str] = []
    current: list[str] = []
    current_size = 0
    for line in lines:
        additional = len(line) + (1 if current else 0)
        if current and current_size + additional > max_chars:
            chunks.append("\n".join(current))
            current = [line]
            current_size = len(line)
            continue
        current.append(line)
        current_size += additional
    if current:
        chunks.append("\n".join(current))
    return chunks


class OpenAIChatGateway:
    def __init__(self, *, api_key: str, model: str, base_url: str | None = None) -> None:
        from openai import OpenAI

        self.client = OpenAI(api_key=api_key, base_url=base_url)
        self.model = model

    def complete(self, messages: Sequence[dict[str, str]], *, json_mode: bool) -> str:
        from openai import BadRequestError

        request_kwargs = {
            "model": self.model,
            "messages": list(messages),
            "temperature": 0.2,
        }
        if json_mode:
            request_kwargs["response_format"] = {"type": "json_object"}
        try:
            response = self.client.chat.completions.create(**request_kwargs)
        except BadRequestError:
            if json_mode:
                response = self.client.chat.completions.create(
                    model=self.model,
                    messages=list(messages),
                    temperature=0.2,
                )
            else:
                raise
        content = response.choices[0].message.content
        if isinstance(content, list):
            return "".join(
                part.text for part in content if getattr(part, "type", None) == "text"
            )
        return content or ""


class OpenAISummarizer:
    def __init__(self, gateway: ChatGateway, *, max_chars: int = 8000) -> None:
        self.gateway = gateway
        self.max_chars = max_chars

    def summarize(
        self,
        transcript: TranscriptPayload,
        *,
        video_title: str,
        video_url: str,
    ) -> StructuredSummary:
        lines = transcript_lines(transcript)
        if not lines:
            raise ValueError("Transcript is empty after normalization.")

        chunks = chunk_lines(lines, max_chars=self.max_chars)
        if len(chunks) == 1:
            summary = self._summarize_chunk(
                chunks[0],
                transcript_language=transcript.language_code,
                video_title=video_title,
                video_url=video_url,
            )
            return summary

        chunk_summaries = []
        for index, chunk in enumerate(chunks, start=1):
            partial = self._summarize_chunk(
                chunk,
                transcript_language=transcript.language_code,
                video_title=f"{video_title} (chunk {index}/{len(chunks)})",
                video_url=video_url,
            )
            chunk_summaries.append(partial.model_dump())

        return self._aggregate_chunk_summaries(
            chunk_summaries,
            transcript_language=transcript.language_code,
            video_title=video_title,
            video_url=video_url,
        )

    def _summarize_chunk(
        self,
        transcript_text: str,
        *,
        transcript_language: str,
        video_title: str,
        video_url: str,
    ) -> StructuredSummary:
        messages = [
            {
                "role": "system",
                "content": (
                    "你是一个负责整理 YouTube 频道知识库的编辑。"
                    "请只输出 JSON，不要附带解释。"
                ),
            },
            {
                "role": "user",
                "content": (
                    "请把下面的 YouTube 文稿整理成结构化中文 JSON。"
                    "字段必须严格包含：summary_zh, key_points, action_steps, "
                    "tools_or_resources, notable_segments, transcript_language, source_video_url。\n\n"
                    f"video_title: {video_title}\n"
                    f"source_video_url: {video_url}\n"
                    f"transcript_language: {transcript_language}\n"
                    "notable_segments 里的每一项都必须包含 timestamp, excerpt, note。\n\n"
                    "文稿如下：\n"
                    f"{transcript_text}"
                ),
            },
        ]
        return self._complete_structured_summary(messages)

    def _aggregate_chunk_summaries(
        self,
        chunk_summaries: list[dict],
        *,
        transcript_language: str,
        video_title: str,
        video_url: str,
    ) -> StructuredSummary:
        messages = [
            {
                "role": "system",
                "content": (
                    "你是一个负责合并多段 YouTube 文稿摘要的编辑。"
                    "请只输出最终 JSON，不要输出解释。"
                ),
            },
            {
                "role": "user",
                "content": (
                    "请把这些分块摘要汇总为单一结果，字段保持严格一致："
                    "summary_zh, key_points, action_steps, tools_or_resources, notable_segments, "
                    "transcript_language, source_video_url。\n\n"
                    f"video_title: {video_title}\n"
                    f"source_video_url: {video_url}\n"
                    f"transcript_language: {transcript_language}\n"
                    "分块摘要如下：\n"
                    f"{json.dumps(chunk_summaries, ensure_ascii=False, indent=2)}"
                ),
            },
        ]
        return self._complete_structured_summary(messages)

    def _complete_structured_summary(self, messages: Sequence[dict[str, str]]) -> StructuredSummary:
        raw_text = self.gateway.complete(messages, json_mode=True)
        try:
            payload = json.loads(raw_text)
            return StructuredSummary.model_validate(payload)
        except (json.JSONDecodeError, ValidationError) as exc:
            repair_messages = [
                {
                    "role": "system",
                    "content": "你是一个 JSON 修复器。请只输出合法 JSON。",
                },
                {
                    "role": "user",
                    "content": (
                        "请把下面内容修复成符合指定字段的 JSON。"
                        "字段必须包含 summary_zh, key_points, action_steps, tools_or_resources, "
                        "notable_segments, transcript_language, source_video_url。"
                        "notable_segments 中每一项都必须包含 timestamp, excerpt, note。\n\n"
                        f"validation_error: {exc}\n"
                        f"broken_payload:\n{raw_text}"
                    ),
                },
            ]
            repaired_text = self.gateway.complete(repair_messages, json_mode=True)
            payload = json.loads(repaired_text)
            return StructuredSummary.model_validate(payload)


def render_summary_markdown(summary: StructuredSummary, *, video_title: str) -> str:
    lines = [
        f"# {video_title}",
        "",
        "## 中文摘要",
        summary.summary_zh,
        "",
        "## 关键要点",
    ]
    lines.extend(f"- {item}" for item in summary.key_points)
    lines.extend(["", "## 操作步骤"])
    lines.extend(f"1. {item}" for item in summary.action_steps)
    lines.extend(["", "## 工具与资源"])
    if summary.tools_or_resources:
        lines.extend(f"- {item}" for item in summary.tools_or_resources)
    else:
        lines.append("- 无")
    lines.extend(["", "## 关键片段"])
    if summary.notable_segments:
        for item in summary.notable_segments:
            lines.append(f"- {item.timestamp} | {item.excerpt} | {item.note}")
    else:
        lines.append("- 无")
    lines.extend(
        [
            "",
            "## 元数据",
            f"- transcript_language: {summary.transcript_language}",
            f"- source_video_url: {summary.source_video_url}",
        ]
    )
    return "\n".join(lines)
