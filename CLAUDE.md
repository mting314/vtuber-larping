# VTuber Digest

A personal page of summaries for one person's favorite VTubers' chatting streams. The point is that it
keeps itself current every day with no babysitting, and that clicking a timestamp lands on the moment.

- `digest.py` is the whole pipeline; `site/streams.json` is the whole database; `site/index.html` is the whole site.
  Keep it that way: no backend, no second copy of the data.
- Chatting streams only. The category comes from Gemini, not from title keywords.
- Timestamps must come from the transcript: every line sent to Gemini carries its `[H:MM:SS]`.
- GitHub's servers are bot-blocked by YouTube; the daily run needs the `YT_COOKIES` secret. Home connections don't.
- Check before committing: `uv run ruff check . && uv run ruff format --check . && uv run mypy digest.py tests && uv run pytest`
