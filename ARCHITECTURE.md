# Architecture

```
Phone ──HTTPS──> one container on Fly.io (Singapore)
                 ├─ saveit/app.py      API, sign-in, signed downloads, static web app
                 ├─ saveit/worker.py   queue, leases by process, retries, expiry
                 ├─ saveit/health.py   live checks, capability status, breaker
                 ├─ saveit/egress.py   loopback proxy, the only way out ──> internet
                 ├─ child: saveit.extract (yt-dlp, gallery-dl)  one per operation
                 ├─ child: ffmpeg, ffprobe  local files only
                 └─ /data volume       saveit.db, files/, optional cookies/
GitHub Actions ── daily check, candidate test, canary, promote, roll back, optional Claude repair
```

## Life of a link
1. `links.classify` turns text into platform, shape and a stable key. Nothing is fetched until the person submits.
2. The worker starts a child that follows short links hop by hop, resolves the post and returns ordered items with real options.
3. The person picks. Each item is queued on its own. A child downloads it using the media link already resolved. If that link has expired, it refreshes once and accepts only the same item at the same quality or better.
4. `media.inspect` checks the bytes: file signature, ffprobe, sampled decoding. Compatible MP4 is a rename if the original already qualifies, a repackage if only the container is wrong, a conversion only when needed.
5. Files are served through links signed for ten minutes, with range support. ZIPs are streamed. Everything is deleted at expiry.

## States
Links: queued, resolving, resolved, duplicate, failed. Items: available, queued, downloading, converting, ready, failed, cancelled, expired. On restart, interrupted work is queued again and finished files stay.

## Security boundaries
- **Egress:** the proxy resolves names, refuses any name with a non-public answer, connects to the address it checked, allows only ports 80 and 443, needs a per-job token and enforces a byte budget. This covers redirects, segments, thumbnails and subprocesses.
- **Children:** no app secrets in their environment, file size, CPU and time limits, own process group so cancelling kills everything.
- **Visitors:** opening the page creates nothing. The first paste creates an anonymous guest: a random cookie good for 7 days and a keyed hash of the network, never the address itself. Guests are limited per visitor, per network (an IPv6 /64 counts as one) and by a daily total for the whole site, and are deleted once their files are gone.
- **Owner:** scrypt passwords, hashed session tokens, `__Host-` cookies, a custom header against cross-site requests, every row checked against its owner, strict content policy.
- **Privacy:** no access log. Shared links travel in the URL fragment or a POST body. Telemetry keeps only route, code, time and a keyed hash used to count distinct links.

**Known limit:** the proxy is enforced by configuration of the tools. A compromised extractor could open its own socket from inside the container. The container is unprivileged and holds little, but a kernel-level rule would be stronger (ROADMAP.md).

## Adding a provider
Add its link shapes to `links.py` and `look()` in `web/app.js`, its extractor names to `EXTRACTORS` in `extract.py`, a probe to `maint/probes.json`, and cases to `tests/test_units.py`. The interface needs nothing else.
