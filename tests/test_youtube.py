from types import SimpleNamespace

import pytest

from channel_extractor.transcripts import select_preferred_transcript
from channel_extractor.youtube import normalize_channel_input


def test_normalize_channel_input_variants() -> None:
    assert normalize_channel_input("@openai") == "https://www.youtube.com/@openai/videos"
    assert (
        normalize_channel_input("UCabcdefghijklmnopqrstuv")
        == "https://www.youtube.com/channel/UCabcdefghijklmnopqrstuv/videos"
    )
    assert (
        normalize_channel_input("https://www.youtube.com/@openai/featured")
        == "https://www.youtube.com/@openai/videos"
    )
    assert (
        normalize_channel_input("https://youtube.com/channel/UCabcdefghijklmnopqrstuv/live")
        == "https://www.youtube.com/channel/UCabcdefghijklmnopqrstuv/videos"
    )


def test_normalize_channel_input_rejects_single_video_url() -> None:
    with pytest.raises(ValueError):
        normalize_channel_input("https://www.youtube.com/watch?v=dQw4w9WgXcQ")


def test_select_preferred_transcript_prioritizes_manual_before_generated() -> None:
    manual_en = SimpleNamespace(language_code="en", is_generated=False)
    manual_fr = SimpleNamespace(language_code="fr", is_generated=False)
    generated_zh = SimpleNamespace(language_code="zh-Hans", is_generated=True)

    assert select_preferred_transcript([generated_zh, manual_fr, manual_en]) is manual_en
