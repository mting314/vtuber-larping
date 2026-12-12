"""VTuber Digest: summarize new chatting streams into site/streams.json.

`uv run digest.py` checks every channel's latest uploads (run daily by GitHub Actions).
`uv run digest.py VIDEO_ID ...` processes specific videos (backfills).
"""

import json
import os
import re
import sys
import time
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, assert_never

from google import genai
from google.genai import types
from pydantic import BaseModel
from yt_dlp import YoutubeDL
from yt_dlp.utils import YoutubeDLError

CHANNELS = {
    "UCgnfPPb9JI3e9A4cXHnWbyg": "Shiori Novella",
    "UCjLEmnpCNeisMxy134KPwWw": "Kobo Kanaeru",
    "UC_sFNM0z0MWm9A6WlKPuMMg": "Nerissa Ravencroft",
    "UCTvHWSfBZgtxE4sILOaurIQ": "Vestia Zeta",
    "UCoSrY_IQQVpmIRZ9Xf-y93g": "Gawr Gura",
    "UCt9H_RpQzhxzlyBxFqrdHqA": "FUWAMOCO",
    "UC733wqgq7RmafDY7qEACsBg": "Ironmouse",  # her Twitch VODs channel
}
STREAMS = Path("site/streams.json")
SKIPPED = Path("skipped.json")  # videos already looked at and ignored, with the reason
MODEL = "gemini-3-flash-preview"
MIN_SECONDS = 30 * 60  # shorter uploads are clips, shorts and songs, not streams
RETRY_DAYS = 3  # captions show up within hours; after this, stop waiting
YDL_OPTS: dict[str, Any] = {"quiet": True, "no_warnings": True, "cookiefile": os.environ.get("YT_COOKIES")}

PROMPT = """You're writing a digest of a VTuber livestream for fans who didn't watch it.
Streamer: {vtuber}
Title: {title}

Return:
- category: "chatting" if it's mostly talking (zatsudan, Q&A, announcements, drawing or reading while talking), \
"gaming" if it's mostly playing a game, "music" for karaoke, concerts or singing.
- tldr: 3-5 short sentences with what a fan would most want to know.
- chapters: the whole stream in order, a new chapter whenever the topic changes (usually every 5-20 minutes). \
t is the H:MM:SS where it starts, copied from the transcript line where the topic begins. \
title is 2-6 words, summary is 1-3 sentences. Set best=true on the 3-6 moments most worth jumping to.

Call the streamer by name. Skip the waiting screen and intro music. \
Auto-captions misspell names; use the spellings fans use.

Transcript:
"""


class Chapter(BaseModel):
    t: int  # seconds from the start of the video
    title: str
    summary: str
    best: bool


class Stream(BaseModel):
    id: str  # YouTube video id
    vtuber: str
    title: str
    date: str  # YYYY-MM-DD
    duration: int  # seconds
    tldr: list[str]
    chapters: list[Chapter]


class LlmChapter(BaseModel):
    t: str  # H:MM:SS
    title: str
    summary: str
    best: bool


class LlmSummary(BaseModel):
    category: Literal["chatting", "gaming", "music"]
    tldr: list[str]
    chapters: list[LlmChapter]


@dataclass(frozen=True)
class Skip:
    """Never look at this video again."""

    reason: str


@dataclass(frozen=True)
class Retry:
    """Look again next run (still live, captions not ready, API hiccup)."""

    reason: str


@dataclass(frozen=True)
class Blocked:
    """YouTube wants us to sign in: the cookies need refreshing."""

    reason: str


Result = Stream | Skip | Retry | Blocked


def latest_uploads() -> list[str]:
    """The 15 newest upload ids of every channel, from YouTube's RSS feeds."""
    ids: list[str] = []
    for channel_id in CHANNELS:
        url = f"https://www.youtube.com/feeds/videos.xml?channel_id={channel_id}"
        with urllib.request.urlopen(url, timeout=30) as r:
            root = ET.fromstring(r.read())
        ids += [e.text for e in root.iter("{http://www.youtube.com/xml/schemas/2015}videoId") if e.text]
    return ids


def fetch(video_id: str) -> tuple[dict[str, Any], str | None]:
    """Video metadata plus its English captions as WebVTT (None if YouTube has none yet)."""
    with YoutubeDL(YDL_OPTS) as ydl:
        info: dict[str, Any] = ydl.extract_info(f"https://www.youtube.com/watch?v={video_id}", download=False)
        tracks = {**(info.get("automatic_captions") or {}), **(info.get("subtitles") or {})}
        for lang in ("en-orig", "en"):
            vtt = next((f["url"] for f in tracks.get(lang, []) if f.get("ext") == "vtt"), None)
            if vtt:
                return info, ydl.urlopen(vtt).read().decode()
    return info, None


def hms(seconds: int) -> str:
    return f"{seconds // 3600}:{seconds % 3600 // 60:02d}:{seconds % 60:02d}"


def seconds(t: str) -> int | None:
    """'1:02:03' or '02:03' -> seconds."""
    if not re.fullmatch(r"\d+(:\d{1,2}){1,2}", t.strip()):
        return None
    total = 0
    for part in t.strip().split(":"):
        total = total * 60 + int(part)
    return total


def transcript(vtt: str) -> str:
    """WebVTT -> one '[H:MM:SS] text' line per ~10s, so the model can cite exact times."""
    lines: list[str] = []
    buf: list[str] = []
    seen: set[str] = set()
    t = 0
    line_t: int | None = None
    for raw in vtt.splitlines():
        if m := re.match(r"(\d+:)?(\d{2}):(\d{2})\.\d{3} -->", raw):
            t = int((m[1] or "0:")[:-1]) * 3600 + int(m[2]) * 60 + int(m[3])
            continue
        text = re.sub(r"<[^>]+>", "", raw).strip()
        if not text or text in seen or raw.startswith(("WEBVTT", "Kind:", "Language:")):
            continue
        seen.add(text)  # auto-captions repeat each line in the next cue
        if line_t is None or t - line_t >= 10:
            if buf and line_t is not None:
                lines.append(f"[{hms(line_t)}] {' '.join(buf)}")
            line_t, buf = t, []
        buf.append(text)
    if buf and line_t is not None:
        lines.append(f"[{hms(line_t)}] {' '.join(buf)}")
    return "\n".join(lines)


def summarize(vtuber: str, title: str, text: str) -> LlmSummary:
    client = genai.Client(vertexai=True, project="vtuber-digest-503801", location="global")
    response = client.models.generate_content(
        model=MODEL,
        contents=PROMPT.format(vtuber=vtuber, title=title) + text,
        config=types.GenerateContentConfig(response_mime_type="application/json", response_schema=LlmSummary),
    )
    return LlmSummary.model_validate_json(response.text or "")


def to_chapters(summary: LlmSummary, duration: int) -> list[Chapter]:
    chapters = []
    for c in summary.chapters:
        t = seconds(c.t)
        if t is not None and t <= duration:
            chapters.append(Chapter(t=t, title=c.title, summary=c.summary, best=c.best))
    return sorted(chapters, key=lambda c: c.t)


def process(video_id: str, now: float) -> Result:
    try:
        info, vtt = fetch(video_id)
    except YoutubeDLError as e:  # extraction or network errors, e.g. HTTP 429
        msg = str(e)
        if "not a bot" in msg:
            return Blocked(msg)
        if "members" in msg.lower():
            return Skip("members only")
        return Retry(msg)  # upcoming, rate limited, network

    if info.get("live_status") in ("is_live", "is_upcoming", "post_live"):
        return Retry(str(info["live_status"]))
    duration = int(info.get("duration") or 0)
    if duration < MIN_SECONDS:
        return Skip("short")
    published = info.get("release_timestamp") or info.get("timestamp") or now
    if vtt is None:
        old = now - published > RETRY_DAYS * 86400
        return Skip("no captions") if old else Retry("no captions yet")

    vtuber = CHANNELS.get(info.get("channel_id", ""), info.get("channel", ""))
    try:
        summary = summarize(vtuber, info["title"], transcript(vtt))
    except Exception as e:  # noqa: BLE001 - any API, network or parsing failure: try again next run
        return Retry(f"gemini: {e}")
    if summary.category != "chatting":
        return Skip(summary.category)
    return Stream(
        id=video_id,
        vtuber=vtuber,
        title=info["title"],
        date=datetime.fromtimestamp(published, UTC).date().isoformat(),
        duration=duration,
        tldr=summary.tldr,
        chapters=to_chapters(summary, duration),
    )


def load() -> tuple[list[Stream], dict[str, str]]:
    streams = [Stream.model_validate(s) for s in json.loads(STREAMS.read_text())]
    return streams, json.loads(SKIPPED.read_text())


def save(streams: list[Stream], skipped: dict[str, str]) -> None:
    streams = sorted(streams, key=lambda s: (s.date, s.id), reverse=True)
    STREAMS.write_text(json.dumps([s.model_dump() for s in streams], indent=1, ensure_ascii=False) + "\n")
    SKIPPED.write_text(json.dumps(dict(sorted(skipped.items())), indent=1, ensure_ascii=False) + "\n")


def main(ids: list[str]) -> int:
    streams, skipped = load()
    known = {s.id for s in streams} | skipped.keys()
    blocked = False
    for video_id in dict.fromkeys(ids or latest_uploads()):
        if video_id in known:
            continue
        result = process(video_id, time.time())
        match result:
            case Stream():
                streams.append(result)
                print(f"+ {video_id} {result.vtuber}: {result.title}")
            case Skip(reason):
                skipped[video_id] = reason
                print(f"- {video_id} skipped: {reason}")
            case Retry(reason):
                print(f"~ {video_id} later: {reason[:200]}")
            case Blocked(reason):
                blocked = True
                print(f"! {video_id} blocked: {reason[:200]}")
            case _:
                assert_never(result)
        save(streams, skipped)  # keep progress even if a later video crashes
    if blocked:
        # "::error::" shows up on the GitHub run page and in the failure email
        print("::error::YouTube is asking us to sign in. Refresh the YT_COOKIES secret (see README).")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
