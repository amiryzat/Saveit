"""Runs queued work: resolve links, transfer items, convert, expire. State lives in SQLite, so a restart resumes it."""
import asyncio
import hashlib
import hmac
import json
import os
import random
import re
import shutil
import sys
import time
import unicodedata
from pathlib import Path

from . import config, errors, media
from .db import AWAKE, DB
from .egress import Egress

ACTIVE = ("queued", "downloading", "converting")


class Cancelled(Exception):
    pass


class Worker:
    def __init__(self, db: DB, egress: Egress):
        self.db, self.egress, self.secret = db, egress, config.secret()
        self.tasks: dict[str, asyncio.Task] = {}   # link or item id -> running task
        self.live: dict[str, tuple] = {}           # item id -> (bytes, total); progress is not worth a disk write
        self.wake = asyncio.Event()
        self.convert_slot = asyncio.Semaphore(1)
        self.touched = time.time()

    # ---------- lifecycle ----------
    def recover(self):
        """After a crash or restart: finished files stay finished, interrupted work goes back in the queue."""
        self.db.run("UPDATE links SET status='queued' WHERE status='resolving'")
        self.db.run("UPDATE items SET status='failed', error='internal' WHERE status IN ('downloading','converting') AND attempts>=3")
        self.db.run("UPDATE items SET status='queued', stage=NULL WHERE status IN ('downloading','converting')")
        self.db.run("UPDATE runs SET finished=?, summary='{\"interrupted\": true}' WHERE finished IS NULL", time.time())
        config.FILES.mkdir(parents=True, exist_ok=True)
        keep = {r["id"] for r in self.db.all("SELECT id FROM items WHERE expires IS NOT NULL AND status<>'expired'")}
        for d in config.FILES.iterdir():
            if d.name not in keep:
                shutil.rmtree(d, ignore_errors=True)

    async def loop(self):
        swept = 0.0
        while True:
            try:
                self.dispatch()
                if time.time() - swept > 20:
                    swept = time.time()
                    self.sweep()
            except Exception as x:  # the loop must outlive any single bad row
                print(f"worker error type={type(x).__name__}", flush=True)
            self.wake.clear()
            try:
                await asyncio.wait_for(self.wake.wait(), 2)
            except TimeoutError:
                pass

    def dispatch(self):
        busy = [t for t in self.tasks]
        n_links = sum(1 for t in busy if t.startswith("l_"))
        for ln in self.db.all("SELECT * FROM links WHERE status='queued' ORDER BY rowid LIMIT 20"):
            if n_links >= config.ACTIVE_RESOLVES:
                break
            if ln["id"] not in self.tasks:
                n_links += 1
                self._spawn(ln["id"], self._resolve(ln))
        n_items = sum(1 for t in busy if t.startswith("i_"))
        for it in self.db.all("SELECT * FROM items WHERE status='queued' AND not_before<=? ORDER BY "
                              "(SELECT count(*) FROM items b WHERE b.user_id=items.user_id AND b.status IN ('downloading','converting')), queued_at, idx LIMIT 50", time.time()):
            if n_items >= config.ACTIVE_TRANSFERS:
                break
            if it["id"] not in self.tasks:
                n_items += 1
                self._spawn(it["id"], self._item(it))

    def _spawn(self, id_, coro):
        t = self.tasks[id_] = asyncio.create_task(coro)

        def done(t):
            self.tasks.pop(id_, None)
            self.live.pop(id_, None)
            if not t.cancelled() and t.exception():
                print(f"task error type={type(t.exception()).__name__}", flush=True)
                self.db.run(f"UPDATE {'links' if id_[0] == 'l' else 'items'} SET status='failed', error='internal' WHERE id=?", id_)
            self.wake.set()
        t.add_done_callback(done)

    async def stop(self, id_):
        if t := self.tasks.get(id_):
            t.cancel()
            await asyncio.wait([t], timeout=5)

    def idle(self):
        n = self.db.one("SELECT (SELECT count(*) FROM items WHERE status IN ('queued','downloading','converting') OR (expires IS NOT NULL AND status<>'expired')) + "
                        "(SELECT count(*) FROM links WHERE status IN ('queued','resolving')) n")["n"]
        return not self.tasks and not n

    # ---------- child process ----------
    async def child(self, req, budget, timeout, on=lambda m: None):
        """Run one extractor operation. Returns its result or raises MediaError(code).
        A connected account is used only after the source asks for one, so public links never touch it."""
        cookies = config.DATA / "cookies" / f"{req['platform']}.txt"
        try:
            return await self._child(req, budget, timeout, on)
        except media.MediaError as x:
            if x.code != "login_required" or not cookies.exists():
                raise
        try:
            return await self._child(req, budget, timeout, on, cookies)
        except media.MediaError as x:
            raise media.MediaError("connection_refused" if x.code in ("login_required", "provider_changed") else x.code) from None

    async def _child(self, req, budget, timeout, on, cookies=None):
        proxy, job, token = self.egress.open(budget)
        tmp = Path(req.get("outdir") or config.FILES)
        env = {"PATH": f"{Path(sys.executable).parent}:{os.environ.get('PATH', '')}", "LANG": "C.UTF-8", "HOME": str(tmp), "TMPDIR": str(tmp),
               "PYTHONPATH": str(Path(__file__).resolve().parent.parent), "PYTHONDONTWRITEBYTECODE": "1", "TEST_ALLOW": config.TEST_ALLOW, "SECURE_COOKIES": str(int(config.SECURE_COOKIES)), "DENO_DIR": str(config.DATA / "deno"), "DENO_NO_UPDATE_CHECK": "1"}
        req = {**req, "proxy": proxy, "max_items": config.MAX_ITEMS, "max_bytes": req.get("max_bytes") or config.MAX_FILE_BYTES, "max_duration": config.MAX_DURATION}
        if cookies:  # the child may rewrite its cookie file, so it gets a throwaway copy
            private = tmp / f".cookies-{token[:8]}"
            shutil.copy(cookies, private)
            private.chmod(0o600)
            req["cookies"] = str(private)
        p = await asyncio.create_subprocess_exec(sys.executable, "-m", "saveit.extract", stdin=-1, stdout=-1, stderr=asyncio.subprocess.DEVNULL,
                                                 env=env, start_new_session=True, limit=32 * config.MB)
        result = {}

        async def talk():
            p.stdin.write(json.dumps(req).encode() + b"\n")
            await p.stdin.drain()
            async for line in p.stdout:
                m = json.loads(line)
                result.update(m) if "ok" in m or "error" in m else on(m)
            await p.wait()

        try:
            await asyncio.wait_for(talk(), timeout)
        except TimeoutError:
            result = {"error": "timeout"}
        except (ConnectionError, ValueError):
            result = {"error": "internal"}
        finally:
            media.kill(p)
            self.egress.close(token)
            if req.get("cookies"):
                Path(req["cookies"]).unlink(missing_ok=True)
        if "ok" in result and job.verdict != "too_large":  # a cut-off transfer can look finished when the source hid its size
            return result["ok"]
        raise media.MediaError(job.verdict or result.get("error") or "internal")

    # ---------- links ----------
    def record(self, route, code, key):
        who = hmac.new(self.secret, key.encode(), hashlib.sha256).hexdigest()[:16]  # counts distinct links without storing them
        self.db.run("INSERT INTO outcomes VALUES(?,?,?,?)", time.time(), route, code, who)

    def broken(self, route):
        """Circuit breaker: three different links hit an extractor fault recently, with no success since."""
        now = time.time()
        ok = self.db.one("SELECT max(ts) t FROM outcomes WHERE route=? AND code='ok'", route)["t"] or 0
        r = self.db.one(f"SELECT count(DISTINCT who) n, max(ts) t FROM outcomes WHERE route=? AND ts>? AND code IN ({','.join('?' * len(errors.PROVIDER_FAULT))})",
                        route, max(ok, now - 1800), *errors.PROVIDER_FAULT)
        return r["n"] >= 3 and now - r["t"] < 900

    async def _resolve(self, ln):
        self.db.set("links", ln["id"], status="resolving", attempts=ln["attempts"] + 1)
        if self.broken(ln["route"]):
            return self.db.set("links", ln["id"], status="failed", error="circuit_open")
        req = {"op": "resolve", "url": ln["url"], "platform": ln["platform"], "shape": ln["shape"], "key": ln["key"]}
        try:
            for attempt in range(2):
                try:
                    r = await self.child(req, 60 * config.MB, config.RESOLVE_TIMEOUT)
                    break
                except media.MediaError as x:
                    if x.code not in errors.RETRYABLE or attempt:
                        raise
                    await asyncio.sleep(1.5 + random.random() * 2)
        except media.MediaError as x:
            self.record(ln["route"], x.code, ln["key"])
            return self.db.set("links", ln["id"], status="failed", error=x.code)
        route = f"{r['platform']}.{r['shape']}"
        self.record(route, "ok", r["key"])
        fields = dict(url=r["url"], platform=r["platform"], shape=r["shape"], key=r["key"], route=route, by_name=r["by"][:120], title=r["title"][:300])
        if self.db.one("SELECT 1 FROM links WHERE batch_id=? AND key=? AND id<>? AND status='resolved'", ln["batch_id"], r["key"], ln["id"]):
            return self.db.set("links", ln["id"], **fields, status="duplicate", error="duplicate")
        have = self.db.one("SELECT count(*) n FROM items WHERE batch_id=?", ln["batch_id"])["n"]
        if have + len(r["items"]) > config.MAX_ITEMS:
            return self.db.set("links", ln["id"], **fields, status="failed", error="too_many")
        self.db.run("DELETE FROM items WHERE link_id=?", ln["id"])
        for it in r["items"]:
            src = {"src": it.pop("src"), "id": it.pop("id"), "thumb": it.pop("thumb", None)}
            self.db.insert("items", id=new_id("i"), link_id=ln["id"], batch_id=ln["batch_id"], user_id=ln["user_id"], idx=it["index"],
                           kind=it["kind"], meta=json.dumps(it), src=json.dumps(src))
        self.db.set("links", ln["id"], **fields, status="resolved", error=None, resolved_at=time.time())

    # ---------- items ----------
    def _room(self, need):
        used = sum(f.stat().st_size for f in config.FILES.rglob("*") if f.is_file())
        return used + need <= config.MAX_STORE_BYTES and shutil.disk_usage(config.FILES).free > need + 200 * config.MB

    async def _item(self, it):
        d = config.FILES / it["id"]
        try:
            await self._transfer(it, d)
        except asyncio.CancelledError:
            if self.db.one("SELECT 1 FROM items WHERE id=?", it["id"]):
                self.db.set("items", it["id"], status="cancelled", stage=None)
            self._clear(d)
            raise
        except media.MediaError as x:
            if x.code in errors.RETRYABLE and it["attempts"] < 2:
                wait = 3 * 2 ** it["attempts"] + random.random() * 3
                return self.db.set("items", it["id"], status="queued", stage="retrying", not_before=time.time() + wait)
            if it["user_id"]:
                ln = self.db.one("SELECT route, key FROM links WHERE id=?", it["link_id"])
                if ln:
                    self.record(ln["route"], x.code, ln["key"])
            self._clear(d)
            self.db.set("items", it["id"], status="failed", error=x.code, stage=None)

    def _clear(self, d, keep=()):
        for f in d.glob("*") if d.exists() else ():
            if f.name not in ("thumb", "import", *keep):
                shutil.rmtree(f, ignore_errors=True) if f.is_dir() else f.unlink(missing_ok=True)

    async def _transfer(self, it, d):
        ln = self.db.one("SELECT * FROM links WHERE id=?", it["link_id"])
        meta, src = json.loads(it["meta"]), json.loads(it["src"])
        opt = next((o for o in meta["options"] if o["q"] == it["quality"]), None)
        if not opt:
            raise media.MediaError("quality_changed")
        self.db.set("items", it["id"], status="downloading", stage="downloading", error=None, attempts=it["attempts"] + 1)
        guest = (self.db.one("SELECT net FROM users WHERE id=?", it["user_id"]) or {}).get("net")
        cap = config.GUEST_FILE_BYTES if guest else config.MAX_FILE_BYTES
        if not self._room(opt.get("size") or 50 * config.MB):
            raise media.MediaError("storage_full")
        d.mkdir(parents=True, exist_ok=True)
        self._clear(d)

        def on(m):
            if "progress" in m:
                self.live[it["id"]] = (m["progress"], m.get("total") or opt.get("size"))
            elif "stage" in m:
                self.db.set("items", it["id"], stage=m["stage"])

        if ln["platform"] == "import":
            path = d / "src"
            os.link(d / "import", path)
        else:
            r = await self.child({"op": "download", "url": ln["url"], "platform": ln["platform"], "shape": ln["shape"], "key": ln["key"], "outdir": str(d),
                                  "item": {"id": src["id"], "kind": it["kind"], "src": src["src"]}, "quality": it["quality"], "convert": opt["convert"],
                                  "height": opt.get("height"), "size": opt.get("size"), "max_bytes": cap}, 2 * cap, config.TRANSFER_TIMEOUT, on)
            path = Path(r["path"]).resolve()
            if d.resolve() not in path.parents:
                raise media.MediaError("internal")
        self.db.set("items", it["id"], stage="checking")
        info = await media.inspect(path, it["kind"])
        if opt.get("audio") and not info.get("acodec"):
            raise media.MediaError("sound_lost")  # never hand over a silent copy of a video that has sound
        how = "original"
        if it["kind"] == "photo":
            ext = info["format"]
        elif it["quality"].startswith("compat"):
            self.live.pop(it["id"], None)
            self.db.set("items", it["id"], status="converting", stage="waiting")
            async with self.convert_slot:
                self.db.set("items", it["id"], stage="converting")
                out = d / "out.mp4"
                how = await media.compatible(path, out, info, lambda f: self.live.__setitem__(it["id"], (int(f * 1000), 1000)), None,
                                             not self.db.flag("pause_convert"))
            path, ext = out, "mp4"
            info = await media.inspect(path, "video")
        else:
            ext = info["ext"]
        final = d / f"file.{ext}"
        path.rename(final)
        self._clear(d, (final.name,))
        (d / "import").unlink(missing_ok=True)
        info["how"] = how
        self.db.use(it["user_id"], nbytes=info["size"])
        self.db.set("items", it["id"], status="ready", stage=None, path=str(final.relative_to(config.FILES)), info=json.dumps(info), done=info["size"],
                    total=info["size"], filename=filename(ln, it, ext), expires=time.time() + config.FILE_TTL)
        self.record(ln["route"], "ok", ln["key"])

    # ---------- expiry ----------
    def drop_item(self, id_, status):
        shutil.rmtree(config.FILES / id_, ignore_errors=True)
        self.db.set("items", id_, status=status, path=None, stage=None)

    def sweep(self):
        now = time.time()
        awake, self.metered = now - getattr(self, "metered", now - 30), now  # 30 s stands for the boot nobody measured
        self.db.use(AWAKE, items=round(max(0, min(awake, 120))))
        for r in self.db.all("SELECT id FROM items WHERE status IN ('ready','available','failed','cancelled') AND expires<=?", now):
            self.drop_item(r["id"], "expired")
        for b in self.db.all("SELECT id FROM batches WHERE created<? AND NOT EXISTS(SELECT 1 FROM items WHERE batch_id=batches.id AND status IN "
                             "('queued','downloading','converting','ready'))", now - config.HISTORY_TTL):
            self.delete_batch(b["id"])
        self.db.run("DELETE FROM sessions WHERE expires<?", now)
        self.db.run("DELETE FROM users WHERE net IS NOT NULL AND id NOT IN (SELECT user_id FROM sessions) AND id NOT IN (SELECT user_id FROM batches)")
        self.db.run("DELETE FROM usage WHERE day<? AND (user_id>0 OR day<?)", *(time.strftime("%Y-%m-%d", time.gmtime(now - n * 86400)) for n in (7, 40)))
        self.db.run("DELETE FROM outcomes WHERE ts<?", now - 7 * 86400)

    def delete_batch(self, id_):
        for r in self.db.all("SELECT id FROM items WHERE batch_id=?", id_):
            shutil.rmtree(config.FILES / r["id"], ignore_errors=True)
        self.db.run("DELETE FROM batches WHERE id=?", id_)


def new_id(prefix):
    return f"{prefix}_{os.urandom(12).hex()}"


def filename(ln, it, ext):
    def clean(s):
        s = unicodedata.normalize("NFKC", s or "")
        return re.sub(r"[^\w.-]+", "_", s).strip("._-")[:60]
    if ln["platform"] == "import":
        return f"{clean(Path(ln['title']).stem) or 'import'}.{ext}"
    ident = clean(ln["key"].split(":", 1)[-1].split("/")[-1].rsplit(".", 1)[0]) or "media"
    return "_".join(x for x in (clean(ln["by_name"]) or ln["platform"], ident, f"{it['idx']:02d}") if x) + f".{ext}"
