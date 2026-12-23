"""Rehearse a release on this machine with real processes and live checks: a good build, a broken adapter, and a rollback.

  uv run python maint/rehearse.py        (about a minute; needs the internet)
"""
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

import release

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="saveit-rehearsal-"))
WANT = ("Direct file", "Instagram photo", "TikTok photo slideshow")


def image(name, breaks=False):
    """A copy of the app. The broken one imitates a provider change: Instagram's reply no longer has the media field."""
    d = TMP / name
    for x in ("saveit", "web"):
        shutil.copytree(ROOT / x, d / x, ignore=shutil.ignore_patterns("__pycache__"))
    probes = json.loads((ROOT / "maint" / "probes.json").read_text())["probes"]
    (d / "maint").mkdir()
    (d / "maint" / "probes.json").write_text(json.dumps({"probes": [p for p in probes if p["name"] in WANT]}))
    if breaks:
        f = d / "saveit" / "extract.py"
        src = f.read_text()
        assert 'thumbs = [t["url"]' in src
        f.write_text(src.replace('thumbs = [t["url"]', 'thumbs = [t["renamed_by_instagram"]'))
    return str(d)


class Local:
    def __init__(self, name, img):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        self.name, self.now, self.p = name, None, None
        self.deploy(img)

    def image(self): return self.now

    def deploy(self, img):
        self.stop()
        env = {"PATH": os.environ["PATH"], "HOME": str(TMP), "DATA_DIR": str(TMP / f"data-{self.name}"), "SECURE_COOKIES": "0", "PORT": str(self.port), "MAINT_TOKEN": "rehearsal", "RELEASE": Path(img).name}
        self.p, self.now = subprocess.Popen([sys.executable, "-m", "saveit"], cwd=img, env=env), img
        for _ in range(60):
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/healthz", timeout=2) as r:
                    assert json.load(r)["release"] == Path(img).name
                    return
            except OSError:
                time.sleep(0.2)
        raise RuntimeError("did not start")

    def check(self): return release.run_check(f"http://127.0.0.1:{self.port}", "rehearsal", limit=90)["last_run"]

    def stop(self):
        if self.p:
            self.p.terminate()
            self.p.wait(15)


def main():
    v1, v2, bad = image("v1"), image("v2"), image("v3-broken", breaks=True)
    prod, canary = Local("prod", v1), Local("canary", v1)
    try:
        def step(title, want, r):
            print(f"{'PASS' if r['result'] == want and prod.now == r['image'] else 'FAIL'}  {title}: {r['result']}, production runs {Path(prod.now).name}\n      {'; '.join(r['why'])}", flush=True)
            return r["result"] == want
        quiet = {"log": lambda *_: None}
        ok = step("healthy update", "promoted", release.ship(prod, canary, lambda: v2, **quiet))
        ok &= step("broken adapter is stopped at the canary", "reject", release.ship(prod, canary, lambda: bad, **quiet))

        class Blind:  # the canary misses it, so production has to catch it
            def deploy(self, _): pass
            def check(self): return {"results": {n: "ok" for n in WANT}, "infrastructure_problem": False}
        r = release.ship(prod, Blind(), lambda: bad, **quiet)
        ok &= step("broken adapter reaches production", "rolled_back", r) and r["recovered"]
        print("PASS  production recovered" if r.get("recovered") else "FAIL  production did not recover")
        return 0 if ok else 1
    finally:
        prod.stop()
        canary.stop()
        shutil.rmtree(TMP, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
