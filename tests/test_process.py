"""The app as a real process: killed without warning, and managed from the command line."""
import os
import subprocess
import sys
import time

import httpx

from tests.conftest import HITS, items, paste, wait


def start(data, port, **env):
    p = subprocess.Popen([sys.executable, "-m", "saveit"], env={**os.environ, "DATA_DIR": str(data), "PORT": str(port), **env})
    c = httpx.Client(base_url=f"http://127.0.0.1:{port}", headers={"x-saveit": "1"}, timeout=10)
    for _ in range(100):
        try:
            c.get("/healthz")
            return p, c
        except httpx.TransportError:
            time.sleep(0.1)
    raise AssertionError("did not start")


def free_port():
    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_kill_minus_nine_then_resume(tmp_path, host):
    port = free_port()
    p, c = start(tmp_path, port)
    c.post("/api/login", json={"password": "owner-pass"})
    b = paste(c, f"{host}/p1.jpg {host}/slow/sound.mp4")
    c.post(f"/api/batches/{b['id']}/save", json={"items": {i["id"]: "best" for i in items(b)}})
    wait(c, b["id"], lambda b: items(b)[0]["status"] == "ready" and items(b)[1]["done"] > 0)
    p.kill()
    p.wait()
    seen = HITS["/p1.jpg"]
    p, c2 = start(tmp_path, port)
    try:
        c2.cookies = c.cookies  # still signed in
        b = wait(c2, b["id"], lambda b: all(i["status"] == "ready" for i in items(b)))
        assert HITS["/p1.jpg"] == seen  # the finished file was not fetched again
        left = {f.parent.name for f in (tmp_path / "files").rglob("*") if f.is_file()}
        assert left == {i["id"] for i in items(b)}  # and nothing was orphaned
    finally:
        p.terminate()
        p.wait(10)


def test_invite_and_revoke(tmp_path):
    env = {**os.environ, "DATA_DIR": str(tmp_path)}

    def cli(*a):
        return subprocess.run([sys.executable, "-m", "saveit", *a], env=env, capture_output=True, text=True).stdout.strip()
    port = free_port()
    p, c = start(tmp_path, port)
    try:
        pw = cli("add", "Aina", "5").split(": ")[1]
        assert c.post("/api/login", json={"name": "aina", "password": pw}).json() == {"name": "aina", "admin": False}
        assert c.get("/api/me").json()["daily_items"] == 5
        assert cli("remove", "owner") == "no such person" and cli("remove", "aina") == "removed"
        assert c.get("/api/me").status_code == 401  # signed out at once
    finally:
        p.terminate()
        p.wait(10)
