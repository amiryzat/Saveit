"""Child process: one provider operation, then exit. Runs without app secrets, behind the egress proxy, under rlimits.

stdin: one JSON request. stdout: JSON lines ({"progress": ...}, then {"ok": ...} or {"error": code}).
"""
import copy
import json
import os
import resource
import subprocess
import sys
import time
from urllib.parse import urljoin, urlsplit

from . import errors, links

UA = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.5 Mobile/15E148 Safari/604.1"
H264, AAC = r"^(avc|h264)", r"^(mp4a|aac)"
# "Best" takes the highest-quality picture. AAC sound is preferred so the MP4 plays on phones.
BEST = "bv*+ba[acodec~='^(mp4a|aac)']/bv*+ba/b/bv*"
EXTRACTORS = {
    "instagram": ["Instagram", "instagram:story"], "tiktok": ["TikTok"], "youtube": ["Youtube"],
    "reddit": ["Reddit"], "vimeo": ["Vimeo"], "stream": ["generic"], "other": ["default", "-generic"],
}


class Fail(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def say(**kw):
    print(json.dumps(kw), flush=True)


# ---------- yt-dlp ----------
class _Log:
    """Keeps the last complaint: with photos allowed, yt-dlp only warns when a video is unavailable."""
    last = ""

    def debug(self, m): pass
    info = debug

    def warning(self, m):
        _Log.last = m
    error = warning


def _flag_mutes():
    """Instagram mutes licensed music by country and says so, but yt-dlp drops the reason. Keep it, so we can tell the person."""
    from yt_dlp.extractor.instagram import InstagramIE as I
    real = getattr(I, "_extract_product_media", None)
    if not real or getattr(real, "saveit", False):
        return

    def muted(o):
        if isinstance(o, dict):
            return o.get("should_mute_audio") is True or any(muted(v) for v in o.values())
        return isinstance(o, list) and any(muted(v) for v in o)

    def keep(self, media):
        out = real(self, media)
        if isinstance(media, dict) and media.get("has_audio") is False and muted(media):
            out["saveit_muted"] = True
        return out
    keep.saveit = True
    I._extract_product_media = keep


def ydl(req, **extra):
    import yt_dlp
    if req["platform"] == "instagram":
        _flag_mutes()
    opts = {
        "quiet": True, "logger": _Log(), "noprogress": True, "color": "never",
        "proxy": req["proxy"], "socket_timeout": 20, "retries": 3, "fragment_retries": 3, "extractor_retries": 1,
        "noplaylist": True, "playlist_items": f"1-{req['max_items'] + 1}", "ignore_no_formats_error": True,
        "allowed_extractors": EXTRACTORS[req["platform"]], "cachedir": False, "hls_prefer_native": True,
        "max_filesize": req["max_bytes"], "merge_output_format": "mp4", "format": BEST,
        "concurrent_fragment_downloads": 3, "overwrites": True, "updatetime": False, **extra,
    }
    if req.get("cookies"):
        opts["cookiefile"] = req["cookies"]
    return yt_dlp.YoutubeDL(opts)


def compat_format(height=None):
    h = f"[height<={height}]" if height else ""
    return f"bv*[vcodec~='{H264}']{h}+ba[acodec~='{AAC}']/b[vcodec~='{H264}']{h}/bv*[vcodec~='{H264}']{h}+ba/bv*[vcodec~='{H264}']{h}"


def _pick(y, fmt, formats):
    """Ask yt-dlp's own selector what it would download, so the preview can't disagree with the result."""
    ctx = {"formats": formats, "has_merged_format": any("none" not in (f.get("acodec"), f.get("vcodec")) for f in formats),
           "incomplete_formats": False}
    return next(iter(y.build_format_selector(fmt)(ctx)), None)


def _option(q, f, duration, convert):
    parts = f.get("requested_formats") or [f]
    v = next((p for p in parts if p.get("vcodec") != "none"), parts[0])
    a = [p.get("acodec") for p in parts if p.get("acodec") != "none"]
    size = 0
    for p in parts:
        size += p.get("filesize") or p.get("filesize_approx") or int((p.get("tbr") or 0) * 125 * (duration or 0))
    return {"q": q, "width": v.get("width"), "height": v.get("height"), "fps": v.get("fps"), "vcodec": v.get("vcodec"),
            "ext": "mp4", "audio": True if any(a) else (None if a else False), "size": size or None, "convert": convert,
            "hdr": (v.get("dynamic_range") or "SDR") != "SDR"}


def video_options(y, formats, duration):
    formats = [f for f in formats if f.get("vcodec") != "none" or f.get("acodec") != "none"]
    if not any(f.get("vcodec") != "none" for f in formats):
        return []
    best = _pick(y, BEST, formats)
    if not best:
        return []
    out = [_option("best", best, duration, "no")]
    compat = _pick(y, compat_format(), formats)
    if not compat:  # no H.264 offered: converting the best version is the only honest route
        # Unknown codec (Instagram's plain MP4s are H.264 but unlabelled): decide after inspecting the bytes.
        out.append(_option("compat", best, duration, "yes" if out[0]["vcodec"] else "maybe"))
        return out
    out.append(_option("compat", compat, duration, "no"))
    top = out[1]["height"] or 0
    for h in sorted({f["height"] for f in formats if f.get("height") and f["height"] < top and f["height"] >= 360}, reverse=True):
        o = _pick(y, compat_format(h), formats)
        if o and (o := _option(f"compat:{h}", o, duration, "no"))["height"] == h:
            out.append(o)
    return out[:6]


_DROP = ("automatic_captions", "subtitles", "heatmap", "comments", "description", "tags", "categories", "chapters",
         "thumbnails", "requested_formats", "requested_downloads", "requested_subtitles")


def _yt_items(req):
    from yt_dlp.utils import DownloadError
    with ydl(req) as y:
        try:
            raw = y.extract_info(req["url"], download=False, process=False)
            for _ in range(4):  # follow url/url_transparent hops
                if raw and raw.get("_type") in ("url", "url_transparent"):
                    if req["platform"] != "other" and raw.get("ie_key") not in (None, *EXTRACTORS[req["platform"]]):
                        raise Fail("unsupported")
                    raw = y.extract_info(raw["url"], download=False, process=False, ie_key=raw.get("ie_key"))
            if not raw:
                raise Fail("unavailable")
            if raw.get("is_live") or raw.get("live_status") in ("is_live", "is_upcoming"):
                raise Fail("live")
            entries = [e for e in raw["entries"]] if raw.get("_type") in ("playlist", "multi_video") else [raw]
            if len(entries) > req["max_items"]:
                raise Fail("too_many")
            items = []
            for e in entries:
                if not e:
                    continue
                if e.get("_type") in ("url", "url_transparent"):
                    e = y.extract_info(e["url"], download=False, process=False, ie_key=e.get("ie_key"))
                thumbs = [t["url"] for t in e.get("thumbnails") or [] if t.get("url")] or ([e["thumbnail"]] if e.get("thumbnail") else [])
                if not (e.get("formats") or e.get("url")):
                    # A photo. The raw list ends with the uncropped original; yt-dlp's own sorting would lose that.
                    if thumbs and req["platform"] == "instagram":
                        t = e["thumbnails"][-1]
                        items.append({"id": str(e["id"]), "kind": "photo", "thumb": thumbs[max(0, len(thumbs) - 4)], "width": t.get("width"),
                                      "height": t.get("height"), "src": {"via": "http", "urls": [t["url"]], "referer": "https://www.instagram.com/"}})
                    continue
                e.setdefault("title", "video")
                e = y.sanitize_info(y.process_ie_result(e, download=False))
                if e.get("is_live"):
                    raise Fail("live")
                formats = [f for f in e.get("formats") or [] if not f.get("has_drm") and f.get("ext") != "mhtml"]
                if not formats and e.get("formats"):
                    raise Fail("drm" if any(f.get("has_drm") for f in e["formats"]) else "unsupported")
                dur = e.get("duration")
                if dur and dur > req["max_duration"]:
                    raise Fail("too_long")
                e["formats"] = formats
                opts = video_options(y, formats, dur)
                if not opts:
                    continue
                items.append({"id": str(e["id"]), "kind": "video", "thumb": e.get("thumbnail") or (thumbs[-1] if thumbs else None),
                              "width": opts[0]["width"], "height": opts[0]["height"], "duration": dur, "options": opts,
                              **({"muted": True} if e.get("saveit_muted") else {}),
                              "src": {"via": "yt", "info": {k: v for k, v in e.items() if k not in _DROP and not k.startswith("_")}}})
        except DownloadError as x:
            raise Fail(errors.from_text(str(x))) from None
    if not items and _Log.last and req["platform"] in ("youtube", "vimeo", "reddit") and (c := errors.from_text(_Log.last)) != "provider_changed":
        raise Fail(c)
    by = raw.get("channel") or raw.get("uploader") or raw.get("uploader_id") or ""
    return {"by": by, "title": raw.get("title") or "", "id": str(raw.get("id") or ""), "items": items}


# ---------- gallery-dl (photos on TikTok; everything on X, in post order) ----------
def _gallery_items(req):
    cmd = [sys.executable, "-m", "gallery_dl", "--config-ignore", "-j", "--proxy", req["proxy"], "--http-timeout", "20", "--retries", "2",
           "-o", "extractor.tiktok.audio=false", "-o", "extractor.twitter.quoted=false", "-o", "extractor.twitter.retweets=false",
           "--range", f"1-{req['max_items'] + 1}"]
    if req.get("cookies"):
        cmd += ["--cookies", req["cookies"]]
    r = subprocess.run([*cmd, "--", req["url"]], capture_output=True, text=True, timeout=75)
    try:
        msgs = json.loads(r.stdout)
    except ValueError:
        raise Fail(errors.from_text(r.stderr[-600:])) from None
    items, by, title, rows = [], "", "", []
    for m in msgs:
        if m[0] == -1:
            raise Fail(errors.from_text(f"{m[1].get('error')} {m[1].get('message')}"))
        if m[0] == 2:
            d = m[1]
            if d.get("privateItem") or d.get("secret") or d.get("forFriend"):
                raise Fail("private")
            a = d.get("author") or d.get("user") or {}
            by, title = (a.get("uniqueId") or a.get("name") or "", d.get("desc") or d.get("content") or "") if isinstance(a, dict) else (str(a), "")
        elif m[0] == 3:
            rows.append(m[1:3])
    if not rows:
        raise Fail(errors.from_text(r.stderr[-600:]) if r.stderr.strip() else "unsupported")
    if len(rows) > req["max_items"]:
        raise Fail("too_many")
    for url, d in rows:
        if d.get("type") == "audio":
            continue
        video = d.get("type") in ("video", "animated_gif") or d.get("extension") == "mp4"
        ident = d.get("file_id") or urlsplit(url).path.rsplit("/", 1)[-1].split(".")[0]
        dur = float(d["duration"]) if d.get("duration") else None
        it = {"id": str(ident), "kind": "video" if video else "photo", "width": d.get("width"), "height": d.get("height"), "duration": dur,
              "thumb": None if video else url.replace("name=orig", "name=small"),
              "src": {"via": "http", "urls": [url], "referer": "https://www.tiktok.com/" if req["platform"] == "tiktok" else "https://x.com/"}}
        if video:
            o = {"width": d.get("width"), "height": d.get("height"), "fps": None, "vcodec": None, "ext": "mp4", "hdr": False,
                 "audio": False if d.get("type") == "animated_gif" else None, "size": int((d.get("bitrate") or 0) / 8 * (dur or 0)) or None}
            it["thumb"] = d.get("preview") or d.get("poster")
            it["options"] = [{"q": "best", **o, "convert": "no"}, {"q": "compat", **o, "convert": "maybe"}]
        items.append(it)
    return {"by": by, "title": title, "id": req["url"].rstrip("/").rsplit("/", 1)[-1], "items": items}


# ---------- plain HTTPS files ----------
def _get(req, url, referer=None, **kw):
    import requests
    s = requests.Session()
    s.trust_env = False  # no netrc, no ambient proxies
    s.max_redirects = 5
    h = {"User-Agent": UA, "Accept": "*/*", **({"Referer": referer} if referer else {})}
    try:
        r = s.get(url, headers=h, proxies={"http": req["proxy"], "https": req["proxy"]}, stream=True, timeout=(15, 45), **kw)
    except requests.RequestException as x:
        raise Fail(errors.from_text(str(x)) if errors.from_text(str(x)) in ("timeout", "blocked_address") else "network") from None
    if r.status_code >= 400:
        raise Fail({401: "login_required", 403: "unavailable", 404: "gone", 410: "gone", 429: "rate_limited"}.get(
            r.status_code, "network" if r.status_code >= 500 else "unavailable"))
    return r


def _direct_items(req):
    with _get(req, req["url"]) as r:
        ctype = r.headers.get("Content-Type", "").split(";")[0].strip().lower()
        size = int(r.headers.get("Content-Length") or 0) or None
        head = next(r.iter_content(512), b"")
        kind = sniff(head)
        if not kind:
            raise Fail("unsupported")
        if size and size > req["max_bytes"]:
            raise Fail("too_large")
    name = urlsplit(req["url"]).path.rsplit("/", 1)[-1]
    it = {"id": name[:80] or "file", "kind": kind, "thumb": req["url"] if kind == "photo" and (size or 0) < 8_000_000 else None,
          "size": size, "src": {"via": "http", "urls": [req["url"]]}}
    if kind == "video":
        o = {"width": None, "height": None, "fps": None, "vcodec": None, "ext": "mp4" if "webm" not in ctype else "webm", "audio": None, "size": size, "hdr": False}
        it["options"] = [{"q": "best", **o, "convert": "no"}, {"q": "compat", **o, "ext": "mp4", "convert": "maybe"}]
    return {"by": urlsplit(req["url"]).hostname, "title": name, "id": name, "items": [it]}


def sniff(b: bytes):
    """What the bytes are, whatever the server claims. HTML and error pages return None."""
    if b[:3] == b"\xff\xd8\xff" or b[:8] == b"\x89PNG\r\n\x1a\n" or b[:4] == b"GIF8" or (b[:4] == b"RIFF" and b[8:12] == b"WEBP"):
        return "photo"
    if b[4:8] == b"ftyp":
        return "photo" if b[8:12] in (b"heic", b"heix", b"mif1", b"msf1", b"avif", b"avis") else "video"
    if b[:4] == b"\x1a\x45\xdf\xa3" or b[4:8] in (b"moov", b"mdat", b"wide", b"free", b"skip"):
        return "video"
    return None


# ---------- operations ----------
def follow_short(req):
    """Resolve a share link hop by hop, stopping as soon as a hop names the exact item."""
    import requests
    url = req["url"]
    for _ in range(5):
        try:
            with requests.Session() as s:
                s.trust_env = False
                r = s.get(url, headers={"User-Agent": UA}, proxies={"http": req["proxy"], "https": req["proxy"]}, allow_redirects=False, timeout=20, stream=True)
                r.close()
        except requests.RequestException:
            raise Fail("network") from None
        if r.status_code not in (301, 302, 303, 307, 308):
            break
        url = urljoin(url, r.headers.get("Location", ""))
        if "/accounts/login" in url:
            raise Fail("login_required")
        try:
            ln = links.classify(url)
        except links.BadLink as x:
            raise Fail("gone" if urlsplit(url).path in ("", "/") else x.code) from None
        if ln.shape != "short":
            return ln
    raise Fail("gone" if r.status_code == 404 else "choose_item")


def resolve(req):
    ln = links.Link(req["url"], req["platform"], req["shape"], req["key"])
    if ln.shape == "short":
        ln = follow_short(req)
        req = {**req, "url": ln.url, "platform": ln.platform, "shape": ln.shape}
    p, res = ln.platform, None
    if p == "x" or (p == "tiktok" and ln.shape == "photo"):
        res = _gallery_items(req)
    elif p == "direct":
        res = _direct_items(req)
    elif p == "other":
        try:
            res = _yt_items(req)
        except Fail as x:
            if x.code not in ("unsupported", "provider_changed"):
                raise
        if not res or not res["items"]:
            res = _direct_items(req)
    else:
        res = _yt_items(req)
        if p == "tiktok" and not res["items"]:  # a slideshow shared as /video/
            res = _gallery_items(req)
    if not res["items"]:
        raise Fail("unsupported")
    for i, it in enumerate(res["items"], 1):
        it["index"] = i
        it.setdefault("options", [{"q": "best", "width": it.get("width"), "height": it.get("height"), "size": it.get("size"), "convert": "no"}])
    return {**res, "url": ln.url, "platform": p, "shape": ln.shape, "key": ln.key}


def _save_http(req, src):
    r = _get(req, src["urls"][0], src.get("referer"))
    total = int(r.headers.get("Content-Length") or 0)
    if total > req["max_bytes"]:
        raise Fail("too_large")
    path, done, last = os.path.join(req["outdir"], "src"), 0, 0.0
    enc = r.headers.get("Content-Encoding")
    try:
        with open(path, "wb") as f:
            for chunk in r.iter_content(262144):
                done += len(chunk)
                if done > req["max_bytes"]:
                    raise Fail("too_large")
                f.write(chunk)
                if time.monotonic() - last > 0.4:
                    last = time.monotonic()
                    say(progress=done, total=total or None)
    except OSError as x:  # requests' stream errors are OSErrors
        raise Fail(errors.from_text(str(x)) if "egress" in str(x) else "network") from None
    if total and not enc and done != total:
        raise Fail("network")
    return path


def _save_yt(req, src, q):
    from yt_dlp.utils import DownloadError
    fmt = BEST
    if q.startswith("compat") and req["convert"] == "no":
        fmt = compat_format(int(q.split(":")[1]) if ":" in q else None)
    seen, last = {}, [0.0]

    def hook(d):
        seen[d.get("filename")] = (d.get("downloaded_bytes") or 0, d.get("total_bytes") or d.get("total_bytes_estimate") or 0)
        if time.monotonic() - last[0] > 0.4:
            last[0] = time.monotonic()
            say(progress=sum(a for a, _ in seen.values()), total=max(req.get("size") or 0, int(sum(b for _, b in seen.values()))) or None)

    def pp(d):
        if d.get("status") == "started" and d.get("postprocessor") == "Merger":
            say(stage="merging")

    try:
        with ydl(req, format=fmt, ignore_no_formats_error=False, outtmpl=os.path.join(req["outdir"], "src.%(ext)s"),
                 progress_hooks=[hook], postprocessor_hooks=[pp]) as y:
            info = y.process_ie_result(copy.deepcopy(src["info"]), download=True)
            done = info.get("requested_downloads") or []
            if not done:
                raise Fail("too_large")  # yt-dlp skips quietly on max_filesize
            return done[0]["filepath"]
    except DownloadError as x:
        raise Fail(errors.from_text(str(x))) from None


def _save(req, item):
    src = item["src"]
    return _save_yt(req, src, req["quality"]) if src["via"] == "yt" else _save_http(req, src)


def download(req):
    item = req["item"]
    try:
        return {"path": _save(req, item)}
    except Fail as x:
        # Media links expire quickly. Refresh once, for the same item and the same quality only.
        if x.code not in ("unavailable", "gone", "provider_changed", "login_required", "network"):
            raise
        if req["platform"] in ("direct", "import"):
            raise
    say(stage="refreshing")
    fresh = next((i for i in resolve(req)["items"] if i["id"] == item["id"] and i["kind"] == item["kind"]), None)
    if not fresh:
        raise Fail("item_changed")
    opt = next((o for o in fresh["options"] if o["q"] == req["quality"]), None)
    if not opt or (req.get("height") and opt.get("height") and opt["height"] < req["height"]):
        raise Fail("quality_changed")
    return {"path": _save({**req, "convert": opt["convert"]}, fresh)}


def main():
    req = json.loads(sys.stdin.readline())
    resource.setrlimit(resource.RLIMIT_FSIZE, (req["max_bytes"], req["max_bytes"]))
    resource.setrlimit(resource.RLIMIT_CPU, (900, 900))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    import signal
    signal.signal(signal.SIGXFSZ, signal.SIG_IGN)  # surface as EFBIG instead of dying silently
    try:
        say(ok={"resolve": resolve, "download": download}[req["op"]](req))
    except Fail as x:
        say(error=x.code)
    except subprocess.TimeoutExpired:
        say(error="timeout")
    except Exception as x:  # noqa: BLE001 - the parent only ever gets a code; the type helps the repair job
        say(error=errors.from_text(str(x)), type=type(x).__name__)


if __name__ == "__main__":
    main()
