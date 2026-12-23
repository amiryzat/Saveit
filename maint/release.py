"""Prove a release on the canary, promote it, and put the old one back if production gets worse.

  python maint/release.py check                 daily check on production, writes report.json
  python maint/release.py bump [--now]          move yt-dlp and gallery-dl forward in uv.lock, if there is anything to move
  python maint/release.py ship [--reason TEXT]  build, canary, promote, verify, roll back if needed
"""
import datetime as dt
import json
import os
import re
import subprocess
import sys
import time
import tomllib
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STATE = ROOT / "maint" / "state.json"
APPROVED = ("yt-dlp", "gallery-dl")   # the only packages that may move without a person
MIN_AGE_DAYS = 2                       # let a bad upstream release be noticed first; waived when something is broken
UNSURE = {"network", "timeout", "rate_limited", "missing"}


def decide(before: dict, after: dict, must_fix=()) -> tuple[str, list[str]]:
    """Compare probe codes. Returns (promote | reject | no_fix | inconclusive, why). Silence is never treated as success."""
    if after.get("infrastructure_problem"):
        return "inconclusive", ["the control download failed, so the network is at fault"]
    was, now = before["results"], after["results"]
    if not now:
        return "inconclusive", ["no probe ran"]
    worse = {n: now.get(n, "missing") for n, c in was.items() if c == "ok" and now.get(n, "missing") != "ok"}
    broken = [f"{n}: {c}" for n, c in sorted(worse.items()) if c not in UNSURE]
    unsure = [f"{n}: {c}" for n, c in sorted(worse.items()) if c in UNSURE]
    still = [f"{n} is still broken: {now.get(n, 'missing')}" for n in must_fix if now.get(n) != "ok"]
    if broken:
        return "reject", broken
    if unsure:
        return "inconclusive", unsure
    if must_fix and len(still) == len(must_fix):
        return "no_fix", still  # harmless, but a rushed repair has to repair something
    return "promote", [f"{sum(c == 'ok' for c in now.values())} checks passed"]


def ship(prod, canary, build, log=print, must_fix=()) -> dict:
    """The whole release. `prod` and `canary` offer image(), deploy(image) and check(); build() returns a new image."""
    before, previous = prod.check(), prod.image()
    if before.get("infrastructure_problem"):
        return {"result": "inconclusive", "why": ["production can't reach the internet"], "image": previous}
    image = build()
    canary.deploy(image)
    verdict, why = decide(before, canary.check(), must_fix)
    log(f"canary: {verdict} ({'; '.join(why)})")
    if verdict != "promote":
        return {"result": verdict, "why": why, "image": previous, "candidate": image}  # production was never touched
    try:
        prod.deploy(image)
        verdict, why = decide(before, prod.check(), must_fix)
    except (RuntimeError, OSError) as x:
        verdict, why = "reject", [f"production did not come up: {x}"]
    log(f"production: {verdict} ({'; '.join(why)})")
    if verdict == "promote":
        return {"result": "promoted", "why": why, "image": image, "previous": previous}
    prod.deploy(previous)
    back, _ = decide(before, prod.check())
    log(f"rolled back to {previous}: {back}")
    return {"result": "rolled_back", "why": why, "image": previous, "candidate": image, "recovered": back == "promote"}


# ---------- a deployed app ----------
def call(url, token, path, method="GET", timeout=60):
    req = urllib.request.Request(url.rstrip("/") + path, method=method, headers={"Authorization": f"Bearer {token}"}, data=b"" if method == "POST" else None)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def run_check(url, token, daily=None, limit=1000):
    """Start a check and wait for its result. A stopped machine wakes on the first request, so early errors are retried."""
    end = time.time() + limit
    while True:
        try:
            before = call(url, token, "/api/health")["last_run"]
            started = call(url, token, "/api/health/check" + (f"?daily={daily}" if daily else ""), "POST")["started"]
            break
        except urllib.error.HTTPError as x:
            if x.code in (401, 403):
                raise RuntimeError("MAINT_TOKEN was refused") from None
            if time.time() > end:
                raise
        except OSError:
            if time.time() > end:
                raise
        time.sleep(3)
    seen = before and before["finished"]
    while time.time() < end:
        r = call(url, token, "/api/health")
        if not r["running"]:
            done = r["last_run"]
            if done and (done["finished"] != seen or (daily and done.get("day") == daily) or not started):
                return r
        time.sleep(3)
    raise RuntimeError("the check did not finish in time")


class Fly:
    def __init__(self, config, url, token):
        self.config, self.url, self.token = config, url, token
        self.app = tomllib.loads((ROOT / config).read_text())["app"]

    def fly(self, *args):
        p = subprocess.run(["flyctl", *args], cwd=ROOT, capture_output=True, text=True, timeout=1200)
        if p.returncode:
            raise RuntimeError(f"flyctl {args[0]} failed: {p.stderr.strip()[-400:]}")
        return p.stdout

    def image(self):
        cfg = json.loads(self.fly("machine", "list", "-a", self.app, "--json"))
        return cfg[0]["config"]["image"] if cfg else None

    def deploy(self, image):
        self.fly("deploy", "-c", self.config, "-a", self.app, "--image", image, "--ha=false", "--yes")

    def check(self):
        return run_check(self.url, self.token)["last_run"]

    def build(self):
        label = "r" + dt.datetime.now(dt.UTC).strftime("%Y%m%d%H%M%S")
        self.fly("deploy", "-c", self.config, "-a", self.app, "--remote-only", "--build-only", "--push", "--build-target", "app", "--image-label", label)
        return f"registry.fly.io/{self.app}:{label}"


# ---------- upstream versions ----------
def state():
    return json.loads(STATE.read_text()) if STATE.exists() else {"quarantine": {}, "history": []}


def locked():
    lock = tomllib.loads((ROOT / "uv.lock").read_text())
    return {p["name"]: p["version"] for p in lock["package"] if p["name"] in APPROVED}


def vkey(v):
    return tuple(int(x) for x in re.findall(r"\d+", v))


def choose(releases: dict, current: str, bad, now: dt.datetime, min_age: float):
    """Newest stable release that is newer than ours, old enough, not yanked and not quarantined."""
    ok = []
    for v, files in releases.items():
        if not re.fullmatch(r"[\d.]+", v) or v in bad or not files or any(f.get("yanked") for f in files) or vkey(v) <= vkey(current):
            continue
        born = max(dt.datetime.fromisoformat(f["upload_time_iso_8601"].replace("Z", "+00:00")) for f in files)
        if now - born >= dt.timedelta(days=min_age):
            ok.append(v)
    return max(ok, key=vkey, default=None)


def bump(now=False):
    moved, bad = {}, state()["quarantine"]
    for name, cur in locked().items():
        with urllib.request.urlopen(f"https://pypi.org/pypi/{name}/json", timeout=30) as r:
            new = choose(json.load(r)["releases"], cur, bad.get(name, []), dt.datetime.now(dt.UTC), 0 if now else MIN_AGE_DAYS)
        if new:
            moved[name] = [cur, new]
    if moved:  # uv records the artifact hashes, and every install after this checks them
        subprocess.run(["uv", "lock", *[a for n, (_, v) in moved.items() for a in ("--upgrade-package", f"{n}=={v}")]], cwd=ROOT, check=True)
    return moved


def remember(result, moved):
    s = state()
    if result["result"] in ("reject", "rolled_back"):
        for n, (_, new) in moved.items():
            s["quarantine"].setdefault(n, []).append(new)
    s["history"] = ([{"at": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"), "moved": moved, **result}] + s["history"])[:30]
    STATE.write_text(json.dumps(s, indent=1) + "\n")


def output(**kw):
    if f := os.environ.get("GITHUB_OUTPUT"):
        with open(f, "a") as o:
            o.writelines(f"{k}={v}\n" for k, v in kw.items())
    print(json.dumps(kw))


def main():
    cmd, args = (sys.argv[1:2] or [""])[0], sys.argv[2:]
    env = os.environ.get
    if cmd == "check":
        r = run_check(env("SAVEIT_URL"), env("MAINT_TOKEN"), daily=dt.datetime.now(dt.UTC).date().isoformat())
        broken = [c["name"] for c in r["capabilities"] if c["status"] == "temporarily_degraded"]
        Path("report.json").write_text(json.dumps({"broken": broken, "last_run": r["last_run"], "capabilities": r["capabilities"]}, indent=1))  # public artifact: nothing about what people saved
        output(broken=json.dumps(broken), infra=str(bool(r["last_run"]["infrastructure_problem"])).lower())
    elif cmd == "bump":
        moved = bump("--now" in args)
        Path("moved.json").write_text(json.dumps(moved))
        output(moved=str(bool(moved)).lower(), summary=", ".join(f"{n} {a} to {b}" for n, (a, b) in moved.items()))
    elif cmd == "ship":
        prod, canary = Fly("fly.toml", env("SAVEIT_URL"), env("MAINT_TOKEN")), Fly("fly.staging.toml", env("CANARY_URL"), env("MAINT_TOKEN"))
        fix = json.loads(env("MUST_FIX") or "[]")
        r = ship(prod, canary, canary.build, must_fix=fix)
        moved = json.loads(Path("moved.json").read_text()) if Path("moved.json").exists() else {}
        remember(r, moved)
        output(result=r["result"], why="; ".join(r["why"]))
        sys.exit(0 if r["result"] == "promoted" else 1)
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()
