"""Real server, real ffmpeg, real child processes, local fixture host. No internet."""
import fcntl
import http.server
import os
import subprocess
import tempfile
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(tempfile.gettempdir()) / f"saveit-fixtures-{os.getuid()}"
HITS: dict[str, int] = {}


def ff(name, *args):
    f = ROOT / name
    if not f.exists():
        tmp = ROOT / f"{os.getpid()}-{name}"
        subprocess.run(["ffmpeg", "-v", "error", "-y", *args, str(tmp)], check=True)
        tmp.rename(f)
    return f


def build():
    ROOT.mkdir(exist_ok=True)
    with open(ROOT / ".lock", "w") as lock:  # parallel test workers share one set of fixtures
        fcntl.flock(lock, fcntl.LOCK_EX)
        _build()


def _build():
    pic = ["-f", "lavfi", "-i", "testsrc2=s=640x360:r=30:d=3"]
    tone = ["-f", "lavfi", "-i", "sine=f=440:d=3"]
    x264 = ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p"]
    good = ff("sound.mp4", *pic, *tone, *x264, "-c:a", "aac", "-movflags", "+faststart")
    ff("silent.mp4", *pic, *x264)
    ff("clip.webm", *pic, *tone, "-c:v", "libvpx", "-deadline", "realtime", "-cpu-used", "8", "-c:a", "libopus")
    ff("rotated.mp4", "-display_rotation", "90", "-i", str(good), "-c", "copy")
    ff("opus.mp4", "-i", str(good), "-c:v", "copy", "-c:a", "libopus")
    ff("vfr.mp4", *pic, "-vf", "select='not(mod(n,3))+lt(n,30)'", "-fps_mode", "vfr", *x264)
    for i in range(1, 6):
        ff(f"p{i}.jpg", "-f", "lavfi", "-i", f"color=c={['red', 'green', 'blue', 'gold', 'cyan'][i - 1]}:s=400x{300 + i * 10}", "-frames:v", "1")
    ff("huge.png", "-f", "lavfi", "-i", "color=c=red:s=9000x9000", "-frames:v", "1")
    if not (ROOT / "hls.m3u8").exists():
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(good), "-c", "copy", "-hls_time", "1", "-hls_playlist_type", "vod",
                        "-hls_segment_filename", str(ROOT / "seg%d.ts"), str(ROOT / "hls.m3u8")], check=True)
    for name, data in {"fake.mp4": b"<!doctype html><title>Log in</title>" + b" " * 5000, "trunc.mp4": good.read_bytes()[:60000],
                       "big.mp4": good.read_bytes() + b"\0" * 6_000_000}.items():
        (ROOT / name).write_bytes(data)


class Fixture(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a): pass

    def do_GET(self):
        path = self.path.split("?")[0]
        HITS[path] = HITS.get(path, 0) + 1
        if path.startswith("/to/"):
            self.send_response(302)
            self.send_header("Location", {"private": "http://169.254.169.254/latest/meta-data/", "file": "/sound.mp4", "loop": "/to/loop"}[path[4:]])
            self.end_headers()
            return
        slow, nolen = path.startswith("/slow/"), path.startswith("/nolen/")
        name = path.rsplit("/", 1)[-1]
        if path == "/flaky.mp4":
            if HITS[path] <= 3:
                self.send_error(503)
                return
            name = "sound.mp4"
        f = ROOT / name
        if path.startswith("/code/") or not f.exists():
            self.send_error(int(name) if name.isdigit() else 404)
            return
        data = f.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", "video/mp4")
        if not nolen:
            self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        try:
            if slow:
                for i in range(0, len(data), max(1, len(data) // 60)):
                    self.wfile.write(data[i:i + max(1, len(data) // 60)])
                    time.sleep(0.15)
            else:
                self.wfile.write(data)
        except OSError:
            pass


class Srv(http.server.ThreadingHTTPServer):
    daemon_threads = True


def _boot():
    build()
    s = Srv(("127.0.0.1", 0), Fixture)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    os.environ.update(TEST_ALLOW=f"127.0.0.1:{s.server_port}", SECURE_COOKIES="0", OWNER_PASSWORD="owner-pass", MAINT_TOKEN="maint-token",
                      DATA_DIR=tempfile.mkdtemp(prefix="saveit-test-"), MAX_FILE_MB="5", MAX_LINKS="10", OPEN_ACCESS="0")
    return f"http://127.0.0.1:{s.server_port}"


HOST = _boot()


@pytest.fixture
def host():
    HITS.clear()
    return HOST


@pytest.fixture
def client(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from saveit import app as a
    from saveit import config
    monkeypatch.setattr(config, "DATA", tmp_path)
    monkeypatch.setattr(config, "FILES", tmp_path / "files")
    with TestClient(a.app, headers={"x-saveit": "1"}) as c:
        assert c.post("/api/login", json={"password": "owner-pass"}).status_code == 200
        yield c


def wait(c, bid, until, seconds=25):
    end = time.time() + seconds
    while time.time() < end:
        b = c.get(f"/api/batches/{bid}").json()
        if until(b):
            return b
        time.sleep(0.05)
    raise AssertionError(f"timed out: {b}")


def items(b):
    return [i for ln in b["links"] for i in ln["items"]]


def paste(c, text, key=None):
    r = c.post("/api/batches", json={"text": text, "key": key or os.urandom(8).hex()})
    assert r.status_code == 200, r.text
    return wait(c, r.json()["id"], lambda b: all(x["status"] not in ("queued", "resolving") for x in b["links"]))


def save(c, b, q="best", only=None):
    r = c.post(f"/api/batches/{b['id']}/save", json={"items": {i["id"]: q for i in only or items(b)}})
    assert r.status_code == 200, r.text
    return wait(c, b["id"], lambda b: not any(i["status"] in ("queued", "downloading", "converting") for i in items(b)))
