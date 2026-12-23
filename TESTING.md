# Testing evidence

Last updated 24 December 2026. "Live" means real links. Every row marked download verified passed both from the owner's Mac and from the production server in Singapore, except HLS, which ran from the Mac only.

**Sound from the production server:** present on Instagram, TikTok, YouTube and X samples. Three Instagram samples with licensed music come without sound because Instagram mutes that music for the server's country. Two of them have sound from Malaysia. The app says so on the item.

## Capabilities
| Feature | Accepted links | How | Status | Evidence or gap |
| --- | --- | --- | --- | --- |
| Instagram Reel | `/reel/`, `/reels/`, `/user/reel/` | yt-dlp, no login | download verified | 720×1280 H.264 with sound |
| Instagram photo | `/p/` | yt-dlp, no login | download verified | 1200×1200 original |
| Instagram video post | `/p/`, `/tv/` | yt-dlp, no login | download verified | 640×640 H.264 |
| Instagram carousel | `/p/` | yt-dlp, no login | download verified | 2 and 5 photos in order at 1440 wide, and 2 silent videos |
| Instagram mixed carousel | `/p/` | same code path | untested live | Order and originals covered by a test. Needs a real post |
| Instagram share link | `/share/` | redirect, then as above | download verified | Resolved to the right post |
| Instagram Story | `/stories/user/id` | needs an account | requires connection | Confirmed Instagram asks for a login |
| TikTok video | `/video/` | yt-dlp | download verified | H.264 and H.265 offered |
| TikTok slideshow | `/photo/`, or shared as `/video/` | gallery-dl | download verified | 2 and 6 photos in order |
| TikTok short link | `vm.`, `vt.`, `/t/` | redirect | untested live | Old samples are dead and correctly reported as gone |
| TikTok Story | as a video link | yt-dlp | untested | Needs a fresh sample |
| YouTube video | watch, youtu.be, live, embed | yt-dlp | download verified | 3840×2160 at 60 fps, 971 MB, in 38 s. Also 720p of a 10-minute film |
| YouTube Shorts | `/shorts/` | yt-dlp | download verified | 608×1080 |
| X video, photo, several items | `/status/`, `t.co` | gallery-dl | download verified | One post with a video and two photos, in order |
| Direct file | https image or video | direct | download verified | |
| HLS video | `.m3u8`, `.mpd` | yt-dlp | verified by hand | 8.5-minute public test stream. Too large for the daily check |
| Reddit, Vimeo | post and video links | yt-dlp | requires connection | Both asked for a login |

## Automated: 157 tests, about 50 seconds
`uv run pytest -q -n 4`. Real server, child processes and ffmpeg, against a local fixture host.

| Brief | Covered by |
| --- | --- |
| Section 2 design test: Reel, five-item carousel, duplicate, dead Story | `test_the_design_test`: right items, ordered ZIP, each file fetched exactly once, Story retry repeats nothing |
| Recovery: restart, `kill -9`, cancel, double submit, expired links | `test_process.py`, `test_flow.py` |
| Quality: silent, rotated, variable frame rate, Opus sound, VP8, HLS | `test_compatible`, `test_redirect_and_transient_failure_recover` |
| No silent quality change | `test_no_silent_quality_change` |
| Bad bytes: HTML as MP4, cut-off file, oversized, huge image | `test_bad_bytes_never_become_ready` |
| Internet safety: private ranges, redirects, rebinding, odd ports, guests, second account, limits, expiry | `test_units.py`, `test_flow.py` |
| Open access: private to each visitor, no owner controls, limits that survive clearing cookies, daily total | `test_open.py` |
| Maintenance: healthy, missing sample, outage, broken adapter, stale check, no Claude token | `test_health.py`, `test_release.py` |

## Browsers
| Browser | How | Result |
| --- | --- | --- |
| iPhone Safari and Brave (WebKit) | Playwright, iPhone 15 profile | pass |
| iPhone Chrome (WebKit, Chrome's identity) | Playwright | pass |
| Android Chrome | Playwright Chromium, Pixel 7 profile | pass |
| Android Brave | the real Brave engine on a Mac, Pixel 7 profile | pass |

Journeys: use without signing in, owner sign-in, share then sign in when closed, pick and drop, lock and return, download, share sheet hand-off, a browser that refuses the share sheet, clipboard refusal, offline, keyboard, control names.

**Not covered by emulation, please try once on real phones:** the iOS share sheet really saving to Photos, the Shortcut, Android's share list, and installing from Brave.

## Release rehearsal
`uv run python maint/rehearse.py`, real processes and live links: a good update was promoted, a broken Instagram adapter was stopped at the canary, the same break past the canary was rolled back in production, and production recovered.

## Not run
The GitHub part of `setup.sh`, the Daily workflow, the deploy job. They need the owner's GitHub login.

## Production image
Built by CI on GitHub on 24 December 2026. The suite passed inside it (browser tests skip there), and the container started, ran as the unprivileged user, let a guest in and kept the owner controls closed.
