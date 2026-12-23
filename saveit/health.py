"""Capability status from real downloads, plus the daily check. Reports carry codes and counts, never links people saved."""
import asyncio
import importlib.metadata as im
import json
import shutil
import time

from . import config, links, media
from .worker import Worker, new_id

# Code -> what a probe result means for the capability.
VERDICT = {"login_required": "requires_connection", "connection_refused": "requires_connection", "private": "requires_connection", "gone": "untested", "unavailable": "untested",
           "network": "unknown", "timeout": "unknown", "rate_limited": "unknown", "blocked_address": "unknown", "bot_check": "temporarily_degraded"}


def versions():
    v = {p: im.version(p) for p in ("yt-dlp", "gallery-dl", "curl-cffi")}
    return {"release": config.VERSION, **v}


class Health:
    def __init__(self, worker: Worker):
        self.w, self.db, self.lock = worker, worker.db, asyncio.Lock()
        self.probes = json.loads(config.PROBES.read_text())["probes"]
        self.task = None
        for p in self.probes:  # every row is visible from day one, honestly marked untested
            self.db.run("INSERT OR IGNORE INTO capabilities(name,status,detail) VALUES(?,?,?)", p["name"], p.get("status", "untested"), p.get("note"))
        marks = ",".join("?" * len(self.probes))
        self.db.run(f"DELETE FROM capabilities WHERE name NOT IN ({marks})", *[p["name"] for p in self.probes])

    async def _probe(self, p):
        """Resolve the sample, save one item for real, inspect the bytes, delete them."""
        ln = links.classify(p["url"])
        d = config.FILES / new_id("probe")
        d.mkdir(parents=True)
        try:
            base = {"platform": ln.platform, "shape": ln.shape, "key": ln.key, "url": ln.url, "outdir": str(d)}
            r = await self.w.child({**base, "op": "resolve"}, 60 * config.MB, config.RESOLVE_TIMEOUT)
            kinds = "".join(i["kind"][0] for i in r["items"])
            if p.get("expect") and kinds != p["expect"]:
                raise media.MediaError("item_changed")
            if p.get("id") and r["key"] != p["id"]:
                raise media.MediaError("item_changed")
            it = next((i for i in r["items"] if i["kind"] == "video"), r["items"][0])
            opts = [o for o in it["options"] if o["q"].startswith("compat")] or it["options"]
            o = min(opts, key=lambda o: o.get("height") or 9999)
            got = await self.w.child({**base, "op": "download", "url": r["url"], "platform": r["platform"], "shape": r["shape"], "item": it,
                                      "quality": o["q"], "convert": o["convert"], "height": o.get("height")}, 300 * config.MB, 180)
            from pathlib import Path
            info = await media.inspect(Path(got["path"]), it["kind"])
            if "audio" in p and it["kind"] == "video" and bool(info["acodec"]) != p["audio"] and not it.get("muted"):  # a rights mute is not a fault
                raise media.MediaError("invalid_media")
            return "ok", f"{len(r['items'])} item{'s' * (len(r['items']) > 1)}, checked {info['width']}×{info['height']} {info.get('vcodec') or info.get('format')}{', music muted by the source' if it.get('muted') else ''}"
        except media.MediaError as x:
            return x.code, None
        finally:
            shutil.rmtree(d, ignore_errors=True)

    async def run(self, kind="manual", day=None, only=None):
        """One run at a time. `day` makes the daily run idempotent, so a late catch-up can't double it."""
        if self.lock.locked():
            return None
        async with self.lock:
            if day and self.db.one("SELECT 1 FROM runs WHERE day=? AND finished IS NOT NULL AND summary NOT LIKE '%interrupted%'", day):
                return None
            rid = self.db.c.execute("INSERT INTO runs(day,kind,started) VALUES(?,?,?)", (day, kind, time.time())).lastrowid
            todo = [p for p in self.probes if p.get("url") and (not only or p["name"] in only or p.get("control"))]
            sem, res = asyncio.Semaphore(config.ACTIVE_TRANSFERS), {}

            async def go(p):
                async with sem:
                    code, detail = await self._probe(p)
                    if code in ("network", "timeout", "provider_changed", "invalid_media"):  # reproduce before believing
                        await asyncio.sleep(3)
                        code, detail = await self._probe(p)
                    res[p["name"]] = (code, detail)

            try:
                await asyncio.wait_for(asyncio.gather(*(go(p) for p in todo)), 900)
            except TimeoutError:
                pass
            # Blame the network only when nothing at all came through, the control included.
            infra = any(p.get("control") for p in todo) and not any(c == "ok" for c, _ in res.values())
            now = time.time()
            for name, (code, detail) in res.items():
                old = self.db.one("SELECT * FROM capabilities WHERE name=?", name)
                status = "download_verified" if code == "ok" else VERDICT.get(code, "temporarily_degraded")
                if status == "unknown" or (infra and code != "ok"):
                    status = old["status"]
                self.db.run("UPDATE capabilities SET status=?, checked=?, last_ok=?, code=?, detail=? WHERE name=?", status, now,
                            now if code == "ok" else old["last_ok"], code, detail or old["detail"], name)
            summary = {"infrastructure_problem": infra, "results": {n: c for n, (c, _) in sorted(res.items())}, "versions": versions(),
                       "missing": [p["name"] for p in todo if p["name"] not in res]}
            self.db.run("UPDATE runs SET finished=?, summary=? WHERE id=?", time.time(), json.dumps(summary), rid)
            return summary

    def start(self, **kw):
        if self.lock.locked():
            return False
        self.task = asyncio.create_task(self.run(**kw))
        return True

    async def watch(self):
        """Between daily checks: repeated independent failures on one route trigger one targeted recheck an hour."""
        last = {}
        while True:
            await asyncio.sleep(60)
            for r in self.db.all("SELECT DISTINCT route FROM outcomes WHERE ts>?", time.time() - 1800):
                names = [p["name"] for p in self.probes if p.get("route") == r["route"] and p.get("url")]
                if names and self.w.broken(r["route"]) and time.time() - last.get(r["route"], 0) > 3600:
                    last[r["route"]] = time.time()
                    self.start(kind="targeted", only=names)

    def report(self):
        last = self.db.one("SELECT * FROM runs WHERE finished IS NOT NULL ORDER BY id DESC LIMIT 1")
        daily = self.db.one("SELECT max(finished) t FROM runs WHERE kind='daily' AND finished IS NOT NULL AND summary NOT LIKE '%interrupted%'")["t"]
        return {
            "running": self.lock.locked(), "versions": versions(), "last_daily": daily,
            "stale": daily is None or time.time() - daily > config.STALE_AFTER,
            "last_run": last and {"kind": last["kind"], "day": last["day"], "started": last["started"], "finished": last["finished"], **json.loads(last["summary"])},
            "capabilities": self.db.all("SELECT * FROM capabilities ORDER BY rowid"),
            "failures_24h": self.db.all("SELECT route, code, count(*) n, count(DISTINCT who) links FROM outcomes WHERE code<>'ok' AND ts>? GROUP BY 1,2 ORDER BY n DESC", time.time() - 86400),
            "ok_24h": self.db.one("SELECT count(*) n FROM outcomes WHERE code='ok' AND ts>?", time.time() - 86400)["n"],
            "open_circuits": [r["route"] for r in self.db.all("SELECT DISTINCT route FROM outcomes WHERE ts>?", time.time() - 1800) if self.w.broken(r["route"])],
            "history": self.db.all("SELECT kind, day, started, finished, summary FROM runs WHERE finished IS NOT NULL ORDER BY id DESC LIMIT 14"),
            "cost": round(self.db.month_cost(), 2), "budget": config.FREE_BUDGET_USD,
            "paused": bool(self.db.flag("pause_jobs")), "convert_paused": bool(self.db.flag("pause_convert")),
        }
