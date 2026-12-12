# VTuber Digest

Short summaries of my VTubers' chatting streams, with chapter timestamps that jump the video to that moment.

**Site:** https://mting314.github.io/vtuber-larping/

## How it works

Every day a GitHub Action runs `digest.py`:

1. Reads each channel's RSS feed for new uploads.
2. Skips anything under 30 minutes, still live, or members-only.
3. Downloads the English auto-captions and sends the whole timestamped transcript to Gemini in one call.
4. Keeps the stream if Gemini calls it chatting; gaming and music streams are noted in `skipped.json` and never checked again.
5. Commits `site/streams.json` and redeploys the site.

`site/streams.json` is the whole database. `site/index.html` is the whole site.

## When the daily run fails

GitHub emails you. Almost always it's YouTube asking GitHub's servers to sign in, which means the cookies expired:

1. In a private browser window, sign in to YouTube (a spare account is safest), open youtube.com, and export cookies for youtube.com in Netscape format (e.g. the "Get cookies.txt LOCALLY" extension). Close the window without browsing further so the cookies don't rotate.
2. `gh secret set YT_COOKIES < cookies.txt`
3. Re-run: `gh workflow run daily.yml`

## Run it yourself

```sh
uv run digest.py                 # check every channel's latest uploads
uv run digest.py VIDEO_ID ...    # summarize specific videos (backfills)
uv run pytest                    # tests
```

Needs Google Cloud credentials for Vertex AI (`gcloud auth application-default login`). From a home connection YouTube doesn't need cookies.

To follow another VTuber, add their channel id to `CHANNELS` in `digest.py`.
