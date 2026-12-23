# Saveit

Media saver for phones, open to anyone without an account. One Python process (FastAPI, SQLite, ffmpeg) serves the API and a no-build web app. Read PROGRESS.md for the current state and DECISIONS.md before changing a design choice. `Universal_Downloader_Claude_Master_Prompt.md` is the product spec.

## Commands
- Run: `uv run --env-file .env python -m saveit`
- Test: `uv run pytest -q -n 4` (no internet needed). Main scenario: `tests/test_flow.py -k design`
- Browser tests need `uv run playwright install webkit chromium` once
- Rehearse a release and rollback with live links: `uv run python maint/rehearse.py`
- Live check of every platform: start the app, then `curl -XPOST -H "Authorization: Bearer $MAINT_TOKEN" localhost:8080/api/health/check`

## Where things are
- `saveit/links.py` recognises links (no network). `web/app.js` `look()` is the as-you-type copy; keep them in step.
- `saveit/extract.py` is a child process: resolve or download one thing, then exit. All provider code lives here.
- `saveit/egress.py` is the only way to the internet. `saveit/media.py` inspects and converts. `saveit/worker.py` is the queue. `saveit/health.py` runs the live checks in `maint/probes.json`.
- `maint/release.py` is canary, promote, verify, roll back. `.github/workflows/daily.yml` runs it.

## Rules
- Never open a network connection outside the egress proxy, and never give ffmpeg a URL.
- Every failure is a code in `errors.py` with words a person can act on. `PROVIDER_FAULT` codes trip the breaker and start repairs, so nothing about one person's link, account or network belongs there.
- Instagram photos: use the last entry of the *unprocessed* thumbnail list. yt-dlp's own sorting picks a crop.
- A video whose source has sound must never be saved silent (`sound_lost`). Instagram mutes licensed music by country: report it (`muted`), never work around it.
- Preview options come from yt-dlp's selector (`_pick`), so what is shown is what is saved. Never lower quality silently.
- Database changes are additive only, because a rollback runs old code on the new file.
- Media addresses, cookies and links people save never appear in logs, reports, issues or prompts.
- The repository is public. Commit with the owner's GitHub no-reply address, never a personal one.
- Visitors are guests (`users.net` is set). Anything that costs money or creates rows must go through `check_open` or `visitor`.
- Never get around logins, human checks, DRM, private accounts or rate limits.
- Update PROGRESS.md and TESTING.md when behaviour or evidence changes. Mark nothing as working without a live run.
