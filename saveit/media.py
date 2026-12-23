"""Inspect and convert local files. ffmpeg never gets network access here."""
import asyncio
import json
import os
import signal
from pathlib import Path

from . import config
from .extract import sniff

LOCAL = ["-protocol_whitelist", "file,pipe"]


class MediaError(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


async def run(cmd, timeout, on_line=None, track=None):
    p = await asyncio.create_subprocess_exec(*cmd, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
                                             stderr=asyncio.subprocess.PIPE, start_new_session=True)
    if track:
        track(p)
    out = []

    async def read():
        async for line in p.stdout:
            on_line(line.decode(errors="replace").strip()) if on_line else out.append(line)

    try:
        _, err, _ = await asyncio.wait_for(asyncio.gather(read(), p.stderr.read(), p.wait()), timeout)
    except BaseException:
        kill(p)
        raise
    return p.returncode, b"".join(out), err.decode(errors="replace")


def kill(p):
    if p.returncode is None:
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


async def inspect(path: Path, kind: str) -> dict:
    """Facts about the bytes, or MediaError. Decodes samples: a header that parses isn't proof that it plays."""
    with open(path, "rb") as f:
        head = f.read(512)
    if sniff(head) != kind:
        raise MediaError("invalid_media")
    code, out, _ = await run(["ffprobe", "-v", "error", *LOCAL, "-show_streams", "-show_format", "-of", "json", str(path)], 60)
    try:
        d = json.loads(out)
    except ValueError:
        d = {}
    streams = d.get("streams") or []
    v = next((s for s in streams if s["codec_type"] == "video" and not s.get("disposition", {}).get("attached_pic")), None)
    a = next((s for s in streams if s["codec_type"] == "audio"), None)
    if code or not v or not v.get("width"):
        raise MediaError("invalid_media")
    if v["width"] * v["height"] > config.MAX_PIXELS:
        raise MediaError("too_large")
    rot = next((int(abs(s["rotation"])) % 180 for s in v.get("side_data_list", []) if "rotation" in s), 0)
    w, h = (v["height"], v["width"]) if rot == 90 else (v["width"], v["height"])
    info = {"width": w, "height": h, "size": path.stat().st_size}
    if kind == "photo":
        info["format"] = {b"\xff\xd8\xff": "jpg", b"\x89PN": "png", b"GIF": "gif", b"RIF": "webp"}.get(head[:3], "avif" if head[8:11] == b"avi" else "heic")
        return info
    dur = float(d["format"].get("duration") or v.get("duration") or 0)
    if dur > config.MAX_DURATION:
        raise MediaError("too_long")
    num, _, den = (v.get("avg_frame_rate") or "0/1").partition("/")
    info |= {"duration": round(dur, 2), "fps": round(int(num) / int(den), 2) if int(den or 1) else None, "vcodec": v["codec_name"],
             "acodec": a and a["codec_name"], "pix_fmt": v.get("pix_fmt"), "container": d["format"]["format_name"],
             "ext": "mov" if head[8:10] == b"qt" else "mp4" if "mp4" in d["format"]["format_name"] else "webm" if head[:4] == b"\x1a\x45\xdf\xa3" and b"webm" in head else "mkv",
             "hdr": v.get("color_transfer") in ("smpte2084", "arib-std-b67")}
    if a and v.get("duration") and a.get("duration"):
        info["av_gap"] = round(abs(float(v["duration"]) - float(a["duration"])), 2)
    for at in {0, max(0, int(dur / 2) - 1), max(0, int(dur) - 3)}:
        code, _, err = await run(["ffmpeg", "-nostdin", "-v", "error", "-xerror", *LOCAL, "-ss", str(at), "-i", str(path), "-t", "1.5", "-f", "null", "-"], 180)
        if code:
            raise MediaError("invalid_media")
    return info


def is_compatible(i: dict) -> bool:
    return i["vcodec"] == "h264" and i.get("pix_fmt") in ("yuv420p", "yuvj420p") and i["acodec"] in ("aac", None) and "mp4" in i["container"]


def fast_start(path: Path) -> bool:
    """True when the index comes before the media, so playback can begin before the whole file arrives."""
    with open(path, "rb") as f:
        while len(h := f.read(8)) == 8:
            size, name = int.from_bytes(h[:4]), h[4:]
            if name in (b"moov", b"mdat"):
                return name == b"moov"
            if size == 1:
                size = int.from_bytes(f.read(8)) - 8
            if size < 8:
                return False
            f.seek(size - 8, 1)
    return False


async def compatible(src: Path, dst: Path, info: dict, progress, track, allow_transcode=True) -> str:
    """Make an H.264/AAC MP4 with the least damage. Returns original | repackaged | converted."""
    if is_compatible(info) and fast_start(src):
        src.rename(dst)
        return "original"
    copy_v = info["vcodec"] == "h264" and info.get("pix_fmt") in ("yuv420p", "yuvj420p")
    copy_a = info["acodec"] == "aac"
    if not copy_v and not allow_transcode:
        raise MediaError("convert_paused")
    # ponytail: HDR is converted without tone mapping, so colours can look flat; add zscale+tonemap if HDR sources matter.
    v = ["-c:v", "copy"] if copy_v else ["-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p", "-threads", "2",
                                          "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2", "-fps_mode", "passthrough"]
    a = ["-an"] if not info["acodec"] else ["-c:a", "copy"] if copy_a else ["-c:a", "aac", "-b:a", "192k"]

    def line(s):
        if s.startswith("out_time_us=") and s[12:].isdigit() and info["duration"]:
            progress(min(1, int(s[12:]) / 1e6 / info["duration"]))

    code, _, err = await run(["ffmpeg", "-nostdin", "-v", "error", "-y", *LOCAL, "-i", str(src), "-map", "0:v:0", "-map", "0:a:0?", *v, *a,
                              "-map_metadata", "-1", "-movflags", "+faststart", "-fs", str(config.MAX_FILE_BYTES), "-progress", "pipe:1", "-f", "mp4", str(dst)],
                             config.CONVERT_TIMEOUT, line, track)
    if code:
        raise MediaError("convert_failed")
    out = await inspect(dst, "video")
    if info["duration"] and abs(out["duration"] - info["duration"]) > max(1, info["duration"] * 0.02):
        raise MediaError("convert_failed")  # truncated output, for example at the size cap
    if info["acodec"] and not out["acodec"]:
        raise MediaError("sound_lost")
    return "repackaged" if copy_v else "converted"
