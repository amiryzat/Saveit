import asyncio

import pytest

from saveit import errors, links, media
from saveit.egress import Egress, is_public

CASES = {
    "https://www.instagram.com/p/CUbHfhpswxt/?igsh=abc&img_index=3": ("instagram.post", "instagram:CUbHfhpswxt"),
    "https://instagram.com/reel/CDUMkliABpa": ("instagram.reel", "instagram:CDUMkliABpa"),
    "https://www.instagram.com/someone/reel/CDUMkliABpa/": ("instagram.reel", "instagram:CDUMkliABpa"),
    "https://www.instagram.com/stories/nasa/3570766765028588805/": ("instagram.story", "instagram:story/3570766765028588805"),
    "https://www.instagram.com/share/reel/BARSSL4rTu": ("instagram.short", "instagram:share/BARSSL4rTu"),
    "https://www.tiktok.com/@a.b/video/7047596209028074758?is_from_webapp=1": ("tiktok.video", "tiktok:7047596209028074758"),
    "https://www.tiktok.com/@a/photo/7553302113757990166": ("tiktok.photo", "tiktok:7553302113757990166"),
    "https://vm.tiktok.com/ZGdhVtER2/": ("tiktok.short", "tiktok:vm.tiktok.com/ZGdhVtER2"),
    "https://www.tiktok.com/t/ZTabc/": ("tiktok.short", "tiktok:www.tiktok.com/t/ZTabc"),
    "https://youtu.be/aqz-KE-bpKQ?t=30": ("youtube.video", "youtube:aqz-KE-bpKQ"),
    "https://www.youtube.com/watch?v=aqz-KE-bpKQ&list=PLabc&index=4": ("youtube.video", "youtube:aqz-KE-bpKQ"),
    "https://youtube.com/shorts/BGQWPY4IigY?feature=share": ("youtube.shorts", "youtube:BGQWPY4IigY"),
    "https://twitter.com/a/status/719944021058060289/photo/2": ("x.post", "x:719944021058060289"),
    "https://t.co/abc": ("x.short", "x:t.co/abc"),
    "https://www.reddit.com/r/videos/comments/6rrwyj/title/": ("reddit.post", "reddit:6rrwyj"),
    "https://vimeo.com/76979871": ("vimeo.video", "vimeo:76979871"),
    "https://cdn.example.com/a/b.MP4?sig=1": ("direct.file", "direct:https://cdn.example.com/a/b.MP4?sig=1"),
    "https://cdn.example.com/v/master.m3u8": ("stream.vod", "stream:https://cdn.example.com/v/master.m3u8"),
}


@pytest.mark.parametrize("url", CASES)
def test_classify(url):
    ln = links.classify(url)
    assert (ln.route, ln.key) == CASES[url]
    assert links.classify(ln.url).key == ln.key  # canonical form is stable


@pytest.mark.parametrize("url,code", [
    ("https://www.instagram.com/nasa/", "choose_item"), ("https://www.instagram.com/stories/nasa/", "choose_item"),
    ("https://www.instagram.com/stories/highlights/18090946048123978/", "highlight"), ("https://www.tiktok.com/@nasa", "choose_item"),
    ("https://www.youtube.com/playlist?list=PLabc", "choose_item"), ("https://www.youtube.com/@nasa", "choose_item"), ("https://x.com/nasa", "choose_item"),
    ("http://example.com/a.mp4", "needs_https"), ("file:///etc/passwd", "bad_link"), ("https://user:pw@example.com/a.mp4", "bad_link"),
    ("https://example.com:8443/a.mp4", "bad_link"), ("https://instagram.com.evil.test/p/abc/", None), ("https://[bad/a.mp4", "bad_link")])
def test_refused_links(url, code):
    if code is None:
        assert links.classify(url).platform == "other"  # a lookalike host is never treated as Instagram
        return
    with pytest.raises(links.BadLink) as x:
        links.classify(url)
    assert x.value.code == code


def test_extract_from_share_text():
    t = 'Check this out! https://www.instagram.com/reel/CDUMkliABpa/?igsh=x. And (https://youtu.be/aqz-KE-bpKQ), also\ntiktok.com/@a/video/123456 "https://en.wikipedia.org/wiki/A_(b)" mail@x.com/no'
    assert links.extract_urls(t) == ["https://www.instagram.com/reel/CDUMkliABpa/?igsh=x", "https://youtu.be/aqz-KE-bpKQ", "https://tiktok.com/@a/video/123456", "https://en.wikipedia.org/wiki/A_(b)"]
    assert links.extract_urls("no links here") == []


@pytest.mark.parametrize("ip,ok", [
    ("8.8.8.8", True), ("2606:4700::1111", True), ("127.0.0.1", False), ("10.1.2.3", False), ("192.168.1.1", False), ("172.16.0.1", False), ("169.254.169.254", False),
    ("100.64.0.1", False), ("0.0.0.0", False), ("224.0.0.1", False), ("::1", False), ("fe80::1", False), ("fd00:ec2::254", False), ("fdaa::3", False),
    ("::ffff:127.0.0.1", False), ("::ffff:169.254.169.254", False), ("64:ff9b::7f00:1", False), ("2002:7f00:1::", False), ("240.0.0.1", False)])
def test_is_public(ip, ok):
    assert is_public(ip) is ok


def test_egress_blocks_rebinding_ports_and_strangers(monkeypatch):
    async def go():
        eg = Egress()
        await eg.start()
        _, job, token = eg.open(10_000)
        import base64
        auth = "Proxy-Authorization: Basic " + base64.b64encode(f"job:{token}".encode()).decode() + "\r\n"

        async def ask(target, auth=auth):
            r, w = await asyncio.open_connection("127.0.0.1", eg.port)
            w.write(f"CONNECT {target} HTTP/1.1\r\n{auth}\r\n".encode())
            line = await r.readline()
            w.close()
            return line.decode()

        real = asyncio.get_running_loop().getaddrinfo

        async def fake(host, port, **k):  # a name with one public and one private answer
            return [(0, 0, 0, "", ("93.184.216.34", port)), (0, 0, 0, "", ("10.0.0.5", port))] if host == "rebind.test" else await real(host, port, **k)
        monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", fake)
        for t in ("127.0.0.1:443", "[::1]:443", "169.254.169.254:80", "rebind.test:443", "0x7f000001:443", "2130706433:443", "8.8.8.8:22"):
            assert "403" in await ask(t), t
        assert job.verdict == "blocked_address"
        assert "407" in await ask("8.8.8.8:443", "")
        eg.close(token)
        assert "407" in await ask("8.8.8.8:443")
    asyncio.run(go())


@pytest.mark.parametrize("msg,code", [
    ("ERROR: [Instagram] x: Instagram sent an empty media response. Check if this post is accessible in your browser without being logged-in", "unavailable"),
    ("ERROR: [instagram:story] 3: You need to log in to access this content. Use --cookies-from-browser", "login_required"),
    ("HTTP Error 429: Too Many Requests", "rate_limited"), ("Sign in to confirm you’re not a bot. Use --cookies", "bot_check"), ("This video is private", "private"),
    ("HTTP Error 404: Not Found", "gone"), ("This video is unavailable", "unavailable"), ("Read timed out.", "timeout"),
    ("Unable to extract sigi state; please report this issue on https://github.com/yt-dlp after login", "provider_changed"), ("KeyError('itemInfo')", "provider_changed")])
def test_error_codes(msg, code):
    assert errors.from_text(msg) == code
    assert code in errors.MESSAGES


def test_every_code_has_words():
    import re
    from pathlib import Path
    used = set()
    for f in Path("saveit").glob("*.py"):
        used |= set(re.findall(r'(?:Fail|MediaError|BadLink|fail)\("(\w+)"', f.read_text()))
    assert used <= set(errors.MESSAGES), used - set(errors.MESSAGES)


def test_no_silent_quality_change():
    from saveit.extract import video_options, ydl
    y = ydl({"platform": "youtube", "proxy": "", "max_items": 5, "max_bytes": 10**9})
    base = {"url": "https://x.test/a", "protocol": "https"}
    f = [{**base, "format_id": "a", "ext": "m4a", "vcodec": "none", "acodec": "mp4a.40.2"}, {**base, "format_id": "o", "ext": "webm", "vcodec": "none", "acodec": "opus"},
         {**base, "format_id": "h7", "ext": "mp4", "vcodec": "avc1.4d", "acodec": "none", "height": 720}, {**base, "format_id": "h10", "ext": "mp4", "vcodec": "avc1.64", "acodec": "none", "height": 1080},
         {**base, "format_id": "v4", "ext": "webm", "vcodec": "vp9", "acodec": "none", "height": 2160}]
    o = {x["q"]: x for x in video_options(y, f, 10)}
    assert list(o) == ["best", "compat", "compat:720"]
    assert (o["best"]["height"], o["compat"]["height"], o["compat:720"]["height"]) == (2160, 1080, 720)
    assert all(x["audio"] for x in o.values()) and all(x["convert"] == "no" for x in o.values())
    only_vp9 = video_options(y, [f[1], f[4]], 10)
    assert [(x["q"], x["convert"]) for x in only_vp9] == [("best", "no"), ("compat", "yes")]
    assert video_options(y, [f[3]], 10)[0]["audio"] is False
    assert all(x["audio"] for x in video_options(y, [f[1], f[2], f[3]], 10))  # only Opus sound on offer: keep it, never drop it


def _convert(name, **kw):
    import shutil
    import tempfile
    from pathlib import Path

    from tests.conftest import ROOT

    async def go():
        d = Path(tempfile.mkdtemp())
        shutil.copy(ROOT / name, d / "src")
        i = await media.inspect(d / "src", "video")
        seen = []
        how = await media.compatible(d / "src", d / "out.mp4", i, seen.append, None, **kw)
        return i, how, await media.inspect(d / "out.mp4", "video"), media.fast_start(d / "out.mp4")
    return asyncio.run(go())


@pytest.mark.parametrize("name,how", [("sound.mp4", "original"), ("silent.mp4", "repackaged"), ("clip.webm", "converted"), ("rotated.mp4", "repackaged"), ("opus.mp4", "repackaged"), ("vfr.mp4", "repackaged")])
def test_compatible(name, how):
    before, got, after, fast = _convert(name)
    assert got == how and fast and media.is_compatible(after)
    assert (before["width"], before["height"]) == (after["width"], after["height"])
    assert bool(before["acodec"]) == bool(after["acodec"])
    assert abs(before["duration"] - after["duration"]) < 0.2
    if name == "rotated.mp4":
        assert (after["width"], after["height"]) == (360, 640)


def test_conversion_kill_switch():
    with pytest.raises(media.MediaError, match="convert_paused"):
        _convert("clip.webm", allow_transcode=False)


def test_mixed_carousel_keeps_order_and_takes_the_uncropped_photo(monkeypatch):
    import yt_dlp

    from saveit import extract

    def photo(i):  # shape of Instagram's logged-out reply: no sizes, crops first, original last
        return {"id": f"P{i}", "formats": [], "thumbnails": [{"url": f"https://c.test/z{i}_s150x150.jpg", "width": None}, {"url": f"https://c.test/z{i}_s1080.jpg"}, {"url": f"https://c.test/a{i}_full.jpg"}]}
    video = {"id": "V2", "thumbnails": [], "formats": [{"format_id": "1", "url": "https://c.test/v.mp4", "ext": "mp4", "vcodec": "avc1.4d", "acodec": "mp4a.40.2", "height": 1280, "width": 720}]}
    post = {"_type": "playlist", "id": "X", "channel": "me", "entries": [photo(1), video, photo(3)]}
    monkeypatch.setattr(yt_dlp.YoutubeDL, "extract_info", lambda self, *a, **k: post)
    r = extract._yt_items({"platform": "instagram", "url": "https://www.instagram.com/p/X/", "proxy": "", "max_items": 30, "max_bytes": 10**9, "max_duration": 7200})
    assert [(i["id"], i["kind"]) for i in r["items"]] == [("P1", "photo"), ("V2", "video"), ("P3", "photo")]
    assert r["items"][0]["src"]["urls"] == ["https://c.test/a1_full.jpg"] and r["items"][1]["options"][1]["height"] == 1280


def test_a_rights_mute_is_reported_but_a_silent_video_is_not(monkeypatch):
    from yt_dlp.extractor.instagram import InstagramIE

    from saveit import extract
    monkeypatch.setattr(InstagramIE, "_extract_product_media", InstagramIE._extract_product_media)  # restore afterwards
    extract._flag_mutes()
    extract._flag_mutes()  # wrapping twice must be harmless
    ie = InstagramIE()
    v = {"code": "A", "pk": "1", "video_versions": [{"url": "https://c.test/v.mp4"}], "video_duration": 3}
    song = {"clips_metadata": {"music_info": {"music_consumption_info": {"should_mute_audio": True}}}}
    assert ie._extract_product_media({**v, "has_audio": False, **song}).get("saveit_muted") is True
    assert "saveit_muted" not in ie._extract_product_media({**v, "has_audio": False})
    assert "saveit_muted" not in ie._extract_product_media({**v, "has_audio": True, **song})
