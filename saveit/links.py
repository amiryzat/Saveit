"""Recognise links. Pure string work: nothing here touches the network."""
import re
from dataclasses import dataclass
from urllib.parse import parse_qs, urlsplit, urlunsplit

from . import config

PLATFORMS = ("instagram", "tiktok", "youtube", "x", "reddit", "vimeo", "direct", "stream", "other")
_URL = re.compile(
    r"https?://[^\s<>\"'“”‘’«»]+"
    r"|(?<![\w@./-])(?:[a-z0-9-]+\.)*(?:instagram\.com|instagr\.am|tiktok\.com|youtube\.com|youtu\.be|twitter\.com|x\.com|t\.co"
    r"|vimeo\.com|reddit\.com|redd\.it)/[^\s<>\"'“”‘’«»]+", re.I)
_MEDIA = re.compile(r"\.(jpe?g|png|webp|gif|avif|heic|mp4|m4v|mov|webm|mkv)$", re.I)
_ID = r"[A-Za-z0-9_-]+"


class BadLink(ValueError):
    """Carries an error code from errors.py."""
    def __init__(self, code):
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Link:
    url: str        # what we fetch
    platform: str
    shape: str      # post | reel | story | video | photo | shorts | short (needs a redirect) | file | vod | page
    key: str        # identity used for de-duplication

    @property
    def route(self):
        return f"{self.platform}.{self.shape}"


def extract_urls(text: str) -> list[str]:
    """Links in the order they appear, from pasted text or a share message."""
    out = []
    for m in _URL.finditer(text or ""):
        u = m.group(0).rstrip(".,;:!?…]}>*")
        while u.endswith(")") and u.count("(") < u.count(")"):
            u = u[:-1]
        out.append(u if "://" in u else "https://" + u)
    return out


def _host(h, *domains):
    return any(h == d or h.endswith("." + d) for d in domains)


def classify(raw: str) -> Link:
    try:
        p = urlsplit(raw.strip())
        host, port = (p.hostname or "").lower().rstrip("."), p.port
    except ValueError:
        raise BadLink("bad_link") from None
    if config.TEST_ALLOW and p.netloc == config.TEST_ALLOW:  # local fixtures; always empty in production
        kind = ("stream", "vod") if p.path.endswith((".m3u8", ".mpd")) else ("direct", "file")
        return Link(raw, *kind, f"{kind[0]}:{raw}")
    if p.scheme.lower() not in ("http", "https") or not host or p.username or p.password or port not in (None, 80, 443):
        raise BadLink("bad_link")
    path, q = p.path, parse_qs(p.query)

    def link(url, plat, shape, ident):
        return Link(url, plat, shape, f"{plat}:{ident}")

    if _host(host, "instagram.com", "instagr.am"):
        if m := re.match(rf"/share/(?:(?:p|reel|reels|v|s)/)?({_ID})", path):
            return link(urlunsplit(("https", "www.instagram.com", path, "", "")), "instagram", "short", "share/" + m[1])
        if m := re.match(rf"/stories/highlights/({_ID})", path):
            raise BadLink("highlight")
        if m := re.match(r"/stories/([\w.]+)/(\d+)", path):
            return link(f"https://www.instagram.com/stories/{m[1]}/{m[2]}/", "instagram", "story", f"story/{m[2]}")
        if m := re.match(rf"(?:/[\w.]+)?/(p|reels?|tv)/({_ID})", path):
            reel = m[1].startswith("reel")
            return link(f"https://www.instagram.com/{'reel' if reel else 'p'}/{m[2]}/", "instagram", "reel" if reel else "post", m[2])
        raise BadLink("choose_item")

    if _host(host, "tiktok.com", "tiktokv.com"):
        if m := re.match(r"/(?:@[\w.-]*|share)/(video|photo)/(\d+)", path) or re.match(r"/(v)/(\d+)", path):
            kind = "photo" if m[1] == "photo" else "video"
            user = re.match(r"/(@[\w.-]*)", path)
            return link(f"https://www.tiktok.com/{user[1] if user else '@'}/{kind}/{m[2]}", "tiktok", kind, m[2])
        if host.split(".")[0] in ("vm", "vt") or path.startswith("/t/"):
            return link(urlunsplit(("https", host, path, "", "")), "tiktok", "short", host + path.rstrip("/"))
        raise BadLink("choose_item")

    if _host(host, "youtube.com", "youtu.be", "youtube-nocookie.com"):
        vid, shape = None, "video"
        if _host(host, "youtu.be"):
            vid = path.strip("/").split("/")[0]
        elif m := re.match(rf"/(shorts|live|embed|v)/({_ID})", path):
            vid, shape = m[2], "shorts" if m[1] == "shorts" else "video"
        elif path.rstrip("/") == "/watch":
            vid = q.get("v", [""])[0]
        if vid and re.fullmatch(r"[\w-]{11}", vid):
            return link(f"https://www.youtube.com/watch?v={vid}", "youtube", shape, vid)  # playlist context dropped on purpose
        raise BadLink("choose_item")

    if _host(host, "t.co"):
        return link(urlunsplit(("https", host, path, "", "")), "x", "short", "t.co" + path)
    if _host(host, "x.com", "twitter.com"):
        if m := re.match(r"/(?:i/web|i|\w+)/status(?:es)?/(\d+)", path):
            return link(f"https://x.com/i/web/status/{m[1]}", "x", "post", m[1])
        raise BadLink("choose_item")

    if _host(host, "redd.it") and not _host(host, "i.redd.it", "v.redd.it", "preview.redd.it"):
        return link(f"https://www.reddit.com/comments/{path.strip('/')}/", "reddit", "post", path.strip("/"))
    if _host(host, "reddit.com"):
        if m := re.search(r"/comments/(\w+)", path):
            return link(f"https://www.reddit.com{path}", "reddit", "post", m[1])
        if re.match(r"/r/\w+/s/\w+", path):
            return link(f"https://www.reddit.com{path}", "reddit", "short", path)
        raise BadLink("choose_item")

    if _host(host, "vimeo.com") and (m := re.match(r"/(?:video/|channels/\w+/)?(\d+)(?:/(\w+))?", path)):
        return link(f"https://vimeo.com/{m[1]}" + (f"/{m[2]}" if m[2] else ""), "vimeo", "video", m[1])

    if p.scheme.lower() != "https":
        raise BadLink("needs_https")
    url = urlunsplit(("https", p.netloc.lower(), path, p.query, ""))
    if re.search(r"\.(m3u8|mpd)$", path, re.I):
        return link(url, "stream", "vod", url)
    if _MEDIA.search(path) or _host(host, "i.redd.it"):
        return link(url, "direct", "file", url)
    return link(url, "other", "page", url)
