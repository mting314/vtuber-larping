import json
from pathlib import Path
from typing import Any

import pytest
from yt_dlp.utils import DownloadError, YoutubeDLError

import digest
from digest import Blocked, LlmChapter, LlmSummary, Retry, Skip, Stream

NOW = 1_800_000_000.0
VTT = """WEBVTT
Kind: captions
Language: en

00:00:01.000 --> 00:00:03.000 align:start position:0%
hello<00:00:01.500><c> everyone</c>

00:00:03.000 --> 00:00:05.000 align:start position:0%
hello everyone
welcome back

00:00:15.000 --> 00:00:18.000 align:start position:0%
so today I went to the bay

1:02:03.000 --> 1:02:05.000 align:start position:0%
bye bye
"""


def test_transcript_keeps_a_timestamp_on_every_line() -> None:
    assert digest.transcript(VTT).splitlines() == [
        "[0:00:01] hello everyone welcome back",
        "[0:00:15] so today I went to the bay",  # no name "fixing": the bay stays a bay
        "[1:02:03] bye bye",
    ]


def test_chapters_get_seconds_are_sorted_and_stay_inside_the_video() -> None:
    summary = LlmSummary(
        category="chatting",
        tldr=[],
        chapters=[
            LlmChapter(t="0:10:00", title="b", summary="", best=False),
            LlmChapter(t="05:30", title="a", summary="", best=True),
            LlmChapter(t="9:00:00", title="past the end", summary="", best=False),
            LlmChapter(t="soon", title="garbage", summary="", best=False),
        ],
    )
    chapters = digest.to_chapters(summary, duration=3600)
    assert [(c.t, c.title) for c in chapters] == [(330, "a"), (600, "b")]


def info(**over: Any) -> dict[str, Any]:
    return {
        "title": "【Zatsudan】hi",
        "channel_id": "UCgnfPPb9JI3e9A4cXHnWbyg",
        "channel": "Shiori Novella Ch.",
        "duration": 7200,
        "live_status": "was_live",
        "release_timestamp": NOW - 86400,
    } | over


def chatting(category: str = "chatting") -> LlmSummary:
    return LlmSummary(
        category=category,  # type: ignore[arg-type]
        tldr=["Shiori went to the hot springs."],
        chapters=[LlmChapter(t="0:05:22", title="Hot springs", summary="Story.", best=True)],
    )


@pytest.mark.parametrize(
    ("fetched", "summary", "expected"),
    [
        (DownloadError("Sign in to confirm you're not a bot"), None, Blocked),
        (DownloadError("Join this channel to get access to members-only content"), None, Skip("members only")),
        (DownloadError("This live event will begin in 3 hours"), None, Retry),
        (YoutubeDLError("HTTP Error 429: Too Many Requests"), None, Retry),
        ((info(live_status="is_live"), VTT), None, Retry("is_live")),
        ((info(duration=600), VTT), None, Skip("short")),
        ((info(), None), None, Retry("no captions yet")),
        ((info(release_timestamp=NOW - 10 * 86400), None), None, Skip("no captions")),
        ((info(), VTT), chatting("gaming"), Skip("gaming")),
    ],
)
def test_process_outcomes(monkeypatch: pytest.MonkeyPatch, fetched: Any, summary: Any, expected: Any) -> None:
    def fake_fetch(video_id: str) -> Any:
        if isinstance(fetched, Exception):
            raise fetched
        return fetched

    monkeypatch.setattr(digest, "fetch", fake_fetch)
    monkeypatch.setattr(digest, "summarize", lambda *a: summary)
    result = digest.process("vid", NOW)
    assert result == expected if not isinstance(expected, type) else isinstance(result, expected)


def test_process_retries_when_gemini_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*args: str) -> LlmSummary:
        raise ConnectionResetError("Connection reset by peer")

    monkeypatch.setattr(digest, "fetch", lambda v: (info(), VTT))
    monkeypatch.setattr(digest, "summarize", broken)
    assert isinstance(digest.process("vid", NOW), Retry)


def test_process_chatting_stream(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []

    def fake_summarize(vtuber: str, title: str, text: str) -> LlmSummary:
        seen.append(text)
        return chatting()

    monkeypatch.setattr(digest, "fetch", lambda v: (info(), VTT))
    monkeypatch.setattr(digest, "summarize", fake_summarize)
    stream = digest.process("vid", NOW)
    assert stream == Stream(
        id="vid",
        vtuber="Shiori Novella",  # roster name, not the channel's display name
        title="【Zatsudan】hi",
        date="2027-01-14",
        duration=7200,
        tldr=["Shiori went to the hot springs."],
        chapters=[digest.Chapter(t=322, title="Hot springs", summary="Story.", best=True)],
    )
    assert seen[0].startswith("[0:00:01] hello")


def test_main_skips_known_videos_keeps_progress_and_fails_when_blocked(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    Path("site").mkdir()
    Path("site/streams.json").write_text("[]")
    Path("skipped.json").write_text(json.dumps({"old": "gaming"}))
    stream = Stream(id="new", vtuber="Kobo", title="t", date="2026-12-01", duration=4000, tldr=[], chapters=[])
    outcomes: dict[str, digest.Result] = {
        "new": stream,
        "game": Skip("gaming"),
        "live": Retry("is_live"),
        "bot": Blocked("not a bot"),
    }
    calls: list[str] = []

    def fake_process(video_id: str, now: float) -> digest.Result:
        calls.append(video_id)
        return outcomes[video_id]

    monkeypatch.setattr(digest, "latest_uploads", lambda: ["old", "new", "game", "live", "bot", "new"])
    monkeypatch.setattr(digest, "process", fake_process)

    assert digest.main([]) == 1
    assert calls == ["new", "game", "live", "bot"]
    streams, skipped = digest.load()
    assert streams == [stream]
    assert skipped == {"old": "gaming", "game": "gaming"}


def test_published_data_is_consistent() -> None:
    """The real site data: valid, unique, chapters in order and inside each video."""
    streams = [Stream.model_validate(s) for s in json.loads(Path("site/streams.json").read_text())]
    skipped = json.loads(Path("skipped.json").read_text())
    ids = [s.id for s in streams]
    assert len(ids) == len(set(ids))
    assert not set(ids) & skipped.keys()
    assert [s.date for s in streams] == sorted((s.date for s in streams), reverse=True)
    for s in streams:
        assert s.vtuber in digest.CHANNELS.values(), s.id
        assert s.tldr, s.id
        assert s.chapters, s.id
        times = [c.t for c in s.chapters]
        assert times == sorted(times), s.id
        assert times[-1] <= s.duration, s.id
