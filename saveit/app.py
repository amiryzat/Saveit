"""HTTP API and the static app shell. Every route except login, share and the shell checks the session and the owner of the row."""
import asyncio
import hashlib
import hmac
import ipaddress
import json
import os
import secrets
import time
import zipfile
from contextlib import asynccontextmanager
from urllib.parse import parse_qs, quote

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from pydantic import BaseModel, Field

from . import config, errors, links
from .db import DB, OUT, today
from .egress import Egress
from .extract import sniff
from .health import Health
from .worker import Worker, new_id

COOKIE = "__Host-sid" if config.SECURE_COOKIES else "sid"
SESSION_S = 60 * 86400
GUEST_S = 7 * 86400
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; font-src 'self'; img-src 'self' blob: data:; connect-src 'self'; manifest-src 'self'; "
       "worker-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
SHELL = {"index.html", "app.js", "style.css", "sw.js", "manifest.webmanifest", "icon.svg", "icon-192.png", "icon-512.png", "icon-mask.png",
         "apple-touch-icon.png", "display.woff2"}


def hash_pw(pw, salt=None):
    salt = salt or secrets.token_bytes(16)
    return salt.hex() + ":" + hashlib.scrypt(pw.encode(), salt=salt, n=2**14, r=8, p=1).hex()


def check_pw(pw, stored):
    return hmac.compare_digest(hash_pw(pw, bytes.fromhex(stored.split(":")[0])), stored)


NOBODY = hash_pw(secrets.token_hex(8))


@asynccontextmanager
async def lifespan(app):
    os.umask(0o077)
    db, eg = DB(), Egress()
    await eg.start()
    if config.OWNER_PASSWORD:
        row = db.one("SELECT * FROM users WHERE admin=1")
        if not row:
            db.insert("users", name="owner", pw=hash_pw(config.OWNER_PASSWORD), admin=1, daily_items=config.DAILY_ITEMS, daily_bytes=config.DAILY_BYTES)
        elif not check_pw(config.OWNER_PASSWORD, row["pw"]):  # rotating the secret signs every owner device out
            db.set("users", row["id"], pw=hash_pw(config.OWNER_PASSWORD))
            db.run("DELETE FROM sessions WHERE user_id=?", row["id"])
    w = Worker(db, eg)
    w.recover()
    h = Health(w)
    app.state.db, app.state.w, app.state.h, app.state.fails, app.state.burst = db, w, h, {}, {}
    jobs = [asyncio.create_task(w.loop()), asyncio.create_task(h.watch())]
    yield
    for t in [*jobs, *w.tasks.values(), *([h.task] if h.task else [])]:
        t.cancel()
    # Interrupted items were marked cancelled by their own handlers. That was us, not the user: queue them again.
    ids = [i for i in w.tasks if i[0] == "i"]
    await asyncio.gather(*jobs, *w.tasks.values(), return_exceptions=True)
    for i in ids:
        db.run("UPDATE items SET status='queued', stage=NULL WHERE id=? AND status='cancelled'", i)
    db.c.close()


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


@app.middleware("http")
async def guard(req: Request, call_next):
    if req.url.path != "/healthz":
        app.state.w.touched = time.time()
    # A custom header can't be sent cross-site without CORS, which this app never grants.
    if req.method not in ("GET", "HEAD") and req.url.path != "/share" and req.headers.get("x-saveit") != "1" and "authorization" not in req.headers:
        return JSONResponse(errors.describe("internal"), 403)
    if req.method == "POST" and req.url.path != "/api/import" and int(req.headers.get("content-length") or (1 << 30 if "transfer-encoding" in req.headers else 0)) > 100_000:
        return JSONResponse(errors.describe("too_large"), 413)
    r = await call_next(req)
    if req.url.path.startswith("/f/") and r.status_code in (200, 206):
        app.state.db.run("INSERT INTO usage VALUES(?,?,0,?) ON CONFLICT DO UPDATE SET bytes=bytes+excluded.bytes", OUT, today(),
                         int(r.headers.get("content-length") or r.headers.get("x-size") or 0))
    r.headers.setdefault("Content-Security-Policy", CSP)
    r.headers.update({"Referrer-Policy": "no-referrer", "X-Content-Type-Options": "nosniff", "X-Robots-Tag": "noindex", "Cross-Origin-Resource-Policy": "same-origin",
                      "Permissions-Policy": "camera=(), microphone=(), geolocation=()"})
    if config.SECURE_COOKIES:
        r.headers["Strict-Transport-Security"] = "max-age=31536000"
    if req.url.path.startswith("/api/"):
        r.headers.setdefault("Cache-Control", "no-store")
    return r


def fail(code, status=400):
    raise HTTPException(status, errors.describe(code))


@app.exception_handler(HTTPException)
async def on_http(req, x):
    return JSONResponse(x.detail if isinstance(x.detail, dict) else {"code": "http", "title": str(x.detail), "hint": ""}, x.status_code)


# ---------- access ----------
def client_ip(req):
    return req.headers.get("fly-client-ip") or (req.client.host if req.client else "")


def network(req):
    """A keyed number standing for the visitor's network, so limits work without storing addresses."""
    try:
        ip = ipaddress.ip_address(client_ip(req))
        ip = ipaddress.ip_network((ip, 64), strict=False) if ip.version == 6 else ip
    except ValueError:
        ip = client_ip(req)
    return int.from_bytes(hmac.new(app.state.w.secret, f"net:{ip}".encode(), hashlib.sha256).digest()[:7]) + 2**40  # never collides with a user id


def visitor(req: Request, res: Response):
    """Whoever is signed in, or a new private guest. Called only when something is about to be created, so crawlers leave no rows."""
    try:
        return me(req)
    except HTTPException:
        if not config.OPEN_ACCESS:
            raise
    db, name, sid = app.state.db, "guest-" + secrets.token_hex(8), secrets.token_urlsafe(32)
    db.insert("users", name=name, pw="", admin=0, daily_items=config.GUEST_ITEMS, daily_bytes=config.GUEST_BYTES, net=network(req))
    u = db.one("SELECT * FROM users WHERE name=?", name)
    db.insert("sessions", token=hashlib.sha256(sid.encode()).hexdigest(), user_id=u["id"], expires=time.time() + GUEST_S)
    res.set_cookie(COOKIE, sid, max_age=GUEST_S, httponly=True, secure=config.SECURE_COOKIES, samesite="lax", path="/")
    return u


def me(req: Request):
    sid = req.cookies.get(COOKIE, "")
    u = sid and app.state.db.one("SELECT u.* FROM sessions s JOIN users u ON u.id=s.user_id WHERE s.token=? AND s.expires>? AND u.disabled=0",
                                 hashlib.sha256(sid.encode()).hexdigest(), time.time())
    if not u:
        raise HTTPException(401, {"code": "signed_out", "title": "Sign in to continue.", "hint": ""})
    return u


def admin_or_token(req: Request):
    sent = req.headers.get("authorization", "")
    if config.MAINT_TOKEN and hmac.compare_digest(sent.encode(), f"Bearer {config.MAINT_TOKEN}".encode()):
        return None
    u = me(req)
    if not u["admin"]:
        fail("private", 403)
    return u


class Login(BaseModel):
    name: str = Field("owner", max_length=60)
    password: str = Field(max_length=200)


@app.post("/api/login")
async def login(b: Login, req: Request):
    db, now = app.state.db, time.time()
    ip = client_ip(req)
    app.state.fails = {k: t for k, v in app.state.fails.items() if (t := [x for x in v if x > now - 900])}
    if len(app.state.fails.get(ip, [])) >= 8:  # per address only: a site-wide cap would let strangers lock the owner out
        raise HTTPException(429, {"code": "rate_limited", "title": "Too many tries.", "hint": "Wait 15 minutes."})
    u = db.one("SELECT * FROM users WHERE name=? AND disabled=0 AND net IS NULL", b.name.strip().lower())
    ok = await asyncio.to_thread(check_pw, b.password, u["pw"] if u else NOBODY)
    if not (u and ok):
        app.state.fails.setdefault(ip, []).append(now)
        raise HTTPException(401, {"code": "wrong_password", "title": "That didn't match.", "hint": "Check the name and password."})
    sid = secrets.token_urlsafe(32)
    db.insert("sessions", token=hashlib.sha256(sid.encode()).hexdigest(), user_id=u["id"], expires=now + SESSION_S)
    r = JSONResponse({"name": u["name"], "admin": bool(u["admin"])})
    r.set_cookie(COOKIE, sid, max_age=SESSION_S, httponly=True, secure=config.SECURE_COOKIES, samesite="lax", path="/")
    return r


@app.post("/api/logout")
async def logout(req: Request):
    app.state.db.run("DELETE FROM sessions WHERE token=?", hashlib.sha256(req.cookies.get(COOKIE, "").encode()).hexdigest())
    r = JSONResponse({})
    r.delete_cookie(COOKIE, path="/", secure=config.SECURE_COOKIES, httponly=True, samesite="lax")
    return r


@app.get("/api/me")
async def whoami(req: Request):
    try:
        u = me(req)
    except HTTPException:
        if not config.OPEN_ACCESS:
            raise
        u = {"id": 0, "name": "guest", "admin": 0, "net": 1, "daily_items": config.GUEST_ITEMS}
    used, r = app.state.db.used(u["id"]), app.state.h.report() if u["admin"] else {}
    return {"name": u["name"], "admin": bool(u["admin"]), "guest": bool(u["net"]), "ttl": config.FILE_TTL, "max_links": config.MAX_LINKS, "max_items": config.MAX_ITEMS,
            "max_bytes": config.GUEST_FILE_BYTES if u["net"] else config.MAX_FILE_BYTES, "used": used, "daily_items": u["daily_items"],
            "stale": bool(r.get("last_daily") and r["stale"])}


# ---------- batches ----------
class NewBatch(BaseModel):
    text: str = Field(max_length=20000)
    key: str = Field(min_length=8, max_length=64)


def own(table, id_, u):
    r = app.state.db.one(f"SELECT * FROM {table} WHERE id=? AND user_id=?", id_, u["id"])
    if not r:
        raise HTTPException(404, {"code": "gone", "title": "That isn't here any more.", "hint": ""})
    return r


def check_open(u, new=False):
    db = app.state.db
    if db.flag("pause_jobs"):
        fail("paused", 503)
    if db.over_budget():
        fail("month_quota", 429)
    used = db.used(u["id"])
    if used["items"] >= u["daily_items"] or used["bytes"] >= u["daily_bytes"]:
        fail("visitor_quota" if u["net"] else "quota", 429)
    if not u["net"]:
        return
    if db.used(OUT)["bytes"] >= config.DAILY_OUT_BYTES:
        fail("site_quota", 429)
    near, now = db.used(u["net"]), time.time()
    if near["items"] >= config.NET_ITEMS or near["bytes"] >= config.NET_BYTES:
        fail("visitor_quota", 429)
    if new:
        app.state.burst = {k: t for k, v in app.state.burst.items() if (t := [x for x in v if x > now - 600])}
        if len(app.state.burst.get(u["net"], [])) >= config.NET_BURST:
            fail("slow_down", 429)
        app.state.burst.setdefault(u["net"], []).append(now)


@app.post("/api/batches")
async def create(b: NewBatch, u=Depends(visitor)):
    db = app.state.db
    if old := db.one("SELECT id FROM batches WHERE user_id=? AND idem=?", u["id"], b.key):
        return view(old["id"])
    check_open(u, new=True)
    found = links.extract_urls(b.text)
    if not found:
        fail("bad_link")
    if len(found) > config.MAX_LINKS:
        raise HTTPException(400, {"code": "too_many", "title": f"That's {len(found)} links. The limit is {config.MAX_LINKS} at once.", "hint": "Split them into two batches."})
    bid, seen = new_id("b"), set()
    db.insert("batches", id=bid, user_id=u["id"], idem=b.key, created=time.time())
    for pos, url in enumerate(found):
        row = dict(id=new_id("l"), batch_id=bid, user_id=u["id"], pos=pos, url=url[:2000])
        try:
            if len(url) > 2000:
                raise links.BadLink("bad_link")
            ln = links.classify(url)
            row |= dict(url=ln.url, platform=ln.platform, shape=ln.shape, key=ln.key, route=ln.route)
            row |= dict(status="duplicate", error="duplicate") if ln.key in seen else dict(status="queued")
            seen.add(ln.key)
        except links.BadLink as x:
            row |= dict(status="failed", error=x.code)
        db.insert("links", **row)
    app.state.w.wake.set()
    return view(bid)


def view(bid):
    db, w = app.state.db, app.state.w
    b = db.one("SELECT * FROM batches WHERE id=?", bid)
    out = {"id": bid, "created": b["created"], "links": []}
    items = {}
    for it in db.all("SELECT * FROM items WHERE batch_id=? ORDER BY idx", bid):
        done, total = w.live.get(it["id"], (it["done"], it["total"]))
        src = json.loads(it["src"])
        items.setdefault(it["link_id"], []).append({
            "id": it["id"], "status": it["status"], "stage": it["stage"], "quality": it["quality"], "done": done, "total": total,
            "error": it["error"] and errors.describe(it["error"]), "info": it["info"] and json.loads(it["info"]), "filename": it["filename"],
            "expires": it["expires"], "thumb": bool(src.get("thumb")), **json.loads(it["meta"])})
    for ln in db.all("SELECT * FROM links WHERE batch_id=? ORDER BY pos", bid):
        out["links"].append({"id": ln["id"], "status": ln["status"], "platform": ln["platform"], "shape": ln["shape"], "by": ln["by_name"], "title": ln["title"], "url": ln["url"],
                             "error": ln["error"] and errors.describe(ln["error"]), "items": items.get(ln["id"], [])})
    return out


@app.get("/api/batches")
async def recent(req: Request):
    try:
        u = me(req)
    except HTTPException:
        if not config.OPEN_ACCESS:
            raise
        return []
    return [view(r["id"]) for r in app.state.db.all("SELECT id FROM batches WHERE user_id=? ORDER BY created DESC LIMIT 20", u["id"])]


@app.get("/api/batches/{bid}")
async def get_batch(bid: str, u=Depends(me)):
    own("batches", bid, u)
    return view(bid)


class Save(BaseModel):
    items: dict[str, str] = Field(max_length=100)


@app.post("/api/batches/{bid}/save")
async def save(bid: str, b: Save, u=Depends(me)):
    """Queue the chosen items. Finished or running items with the same quality are left alone, so retry is safe."""
    db, w = app.state.db, app.state.w
    own("batches", bid, u)
    check_open(u)
    todo = []
    for iid, q in b.items.items():
        it = own("items", iid, u)
        if it["batch_id"] != bid:
            fail("gone", 404)
        opt = next((o for o in json.loads(it["meta"])["options"] if o["q"] == q), None)
        if not opt:
            fail("quality_changed")
        if opt.get("size") and opt["size"] > (config.GUEST_FILE_BYTES if u["net"] else config.MAX_FILE_BYTES):
            fail("too_large")
        if q.startswith("compat") and opt["convert"] == "yes" and db.flag("pause_convert"):
            fail("convert_paused", 503)
        if it["status"] in ("ready", "queued", "downloading", "converting") and it["quality"] == q:
            continue
        todo.append((iid, q))
    if db.used(u["id"])["items"] + len(todo) > u["daily_items"]:
        fail("visitor_quota" if u["net"] else "quota", 429)
    for iid, q in todo:
        await w.stop(iid)
        db.set("items", iid, status="queued", quality=q, stage=None, error=None, attempts=0, not_before=0, done=0, total=None, path=None, info=None, queued_at=time.time())
    db.use(u["id"], items=len(todo))
    w.wake.set()
    return view(bid)


@app.post("/api/links/{lid}/retry")
async def retry_link(lid: str, u=Depends(me)):
    ln = own("links", lid, u)
    check_open(u, new=True)
    if ln["status"] == "failed" and ln["platform"] and ln["platform"] != "import":
        app.state.db.set("links", lid, status="queued", error=None)
        app.state.w.wake.set()
    return view(ln["batch_id"])


@app.post("/api/items/{iid}/cancel")
async def cancel(iid: str, u=Depends(me)):
    it = own("items", iid, u)
    await app.state.w.stop(iid)
    app.state.db.run("UPDATE items SET status='cancelled', stage=NULL WHERE id=? AND status IN ('queued','downloading','converting')", iid)
    return view(it["batch_id"])


@app.delete("/api/batches/{bid}")
async def delete(bid: str, u=Depends(me)):
    own("batches", bid, u)
    w = app.state.w
    for r in app.state.db.all("SELECT id FROM links WHERE batch_id=? UNION ALL SELECT id FROM items WHERE batch_id=?", bid, bid):
        await w.stop(r["id"])
    w.delete_batch(bid)
    return {}


# ---------- files ----------
def sign(what, exp):
    return hmac.new(app.state.w.secret, f"{what}.{exp}".encode(), hashlib.sha256).hexdigest()[:40]


@app.post("/api/batches/{bid}/links")
async def issue(bid: str, u=Depends(me)):
    """Short-lived download addresses for everything that is ready. The owner can ask again at any time."""
    own("batches", bid, u)
    exp = int(time.time()) + 600
    out = {r["id"]: f"/f/{r['id']}/{exp}/{sign(r['id'], exp)}" for r in app.state.db.all("SELECT id FROM items WHERE batch_id=? AND status='ready'", bid)}
    if len(out) > 1:
        out["zip"] = f"/f/{bid}/{exp}/{sign(bid, exp)}"
    return out


@app.get("/f/{what}/{exp}/{sig}")
async def fetch(what: str, exp: int, sig: str):
    if exp < time.time() or not hmac.compare_digest(sig, sign(what, exp)):
        raise HTTPException(403, {"code": "link_expired", "title": "This download link has expired.", "hint": "Go back to the app and tap Save again."})
    db = app.state.db
    head = {"Cache-Control": "private, no-store"}
    who = db.one(f"SELECT u.net FROM {'batches' if what.startswith('b_') else 'items'} t JOIN users u ON u.id=t.user_id WHERE t.id=?", what)
    if db.over_budget():
        fail("month_quota", 429)
    if who and who["net"] and db.used(OUT)["bytes"] >= config.DAILY_OUT_BYTES:
        fail("site_quota", 429)
    if what.startswith("b_"):
        rows = db.all("SELECT i.*, l.pos FROM items i JOIN links l ON l.id=i.link_id WHERE i.batch_id=? AND i.quality IS NOT NULL ORDER BY l.pos, i.idx", what)
        if not any(r["status"] == "ready" for r in rows):
            fail("gone", 404)
        return StreamingResponse(zip_stream(rows), media_type="application/zip", headers={
            **head, "Content-Disposition": 'attachment; filename="saveit.zip"', "X-Size": str(sum(r["done"] for r in rows if r["status"] == "ready"))})
    r = db.one("SELECT * FROM items WHERE id=? AND status='ready' AND expires>?", what, time.time())
    if not r:
        fail("gone", 404)
    path = config.FILES / r["path"]
    kinds = {"jpg": "image/jpeg", "png": "image/png", "gif": "image/gif", "webp": "image/webp", "heic": "image/heic", "avif": "image/avif",
             "mp4": "video/mp4", "mov": "video/quicktime", "webm": "video/webm", "mkv": "video/x-matroska"}
    return FileResponse(path, media_type=kinds[path.suffix[1:]], filename=r["filename"], headers=head)  # handles Range


def zip_stream(rows):
    """Write the archive as it is sent: no copy on disk, nothing large in memory. Media doesn't compress, so it is stored."""
    class Pipe:
        def __init__(self):
            self.buf, self.pos = [], 0

        def write(self, b):
            self.buf.append(bytes(b))
            self.pos += len(b)
            return len(b)

        def tell(self): return self.pos
        def flush(self): pass
        def seekable(self): return False

        def take(self):
            b, self.buf = b"".join(self.buf), []
            return b

    # ponytail: streamed zips can't resume a dropped download; single files can. Build on disk if large zips fail in practice.
    pipe, missing = Pipe(), []
    with zipfile.ZipFile(pipe, "w", zipfile.ZIP_STORED) as z:
        for n, r in enumerate(rows, 1):
            path = r["path"] and config.FILES / r["path"]
            if r["status"] != "ready" or not path.exists():
                missing.append(f"{n:02d}  {errors.describe(r['error'])['title'] if r['error'] else r['status']}")
                continue
            info = zipfile.ZipInfo(f"{n:02d}_{r['filename']}", time.gmtime()[:6])
            info.external_attr = 0o644 << 16
            with open(path, "rb") as f, z.open(info, "w", force_zip64=True) as out:
                while chunk := f.read(262144):
                    out.write(chunk)
                    yield pipe.take()
        if missing:
            z.writestr("MISSING.txt", "These items were chosen but are not in this archive:\n" + "\n".join(missing) + "\n")
    yield pipe.take()


@app.get("/api/items/{iid}/thumb")
async def thumb(iid: str, u=Depends(me)):
    it = own("items", iid, u)
    f = config.FILES / iid / "thumb"
    if not f.exists():
        url = json.loads(it["src"]).get("thumb")
        if not url:
            fail("gone", 404)
        proxy, _, token = app.state.w.egress.open(9 * config.MB)
        try:
            data = await asyncio.to_thread(small_get, url, proxy)
        finally:
            app.state.w.egress.close(token)
        if not data or sniff(data) != "photo":
            fail("gone", 404)
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(data)
    kind = {b"\x89PN": "image/png", b"GIF": "image/gif", b"RIF": "image/webp", b"\xff\xd8\xff": "image/jpeg"}.get(f.open("rb").read(3), "image/avif")
    return Response(f.read_bytes(), media_type=kind, headers={"Cache-Control": "private, max-age=3600"})


def small_get(url, proxy):
    import requests
    s = requests.Session()
    s.trust_env = False
    try:
        with s.get(url, proxies={"http": proxy, "https": proxy}, stream=True, timeout=(8, 15)) as r:
            return r.raw.read(8 * config.MB, decode_content=True) if r.status_code == 200 else None
    except (requests.RequestException, OSError):
        return None


@app.post("/api/import")
async def import_file(req: Request, u=Depends(visitor)):
    """A file the person already has, for conversion. Kept apart from link results."""
    check_open(u, new=True)
    top = config.GUEST_FILE_BYTES if u["net"] else config.MAX_FILE_BYTES
    db, name = app.state.db, req.query_params.get("name", "import")[:120]
    bid, lid, iid = new_id("b"), new_id("l"), new_id("i")
    size = int(req.headers.get("content-length") or 0)
    if size > top:
        fail("too_large", 413)
    if not app.state.w._room(size or 50 * config.MB):
        fail("storage_full", 507)
    d = config.FILES / iid
    d.mkdir(parents=True)
    done, head = 0, b""
    try:
        with open(d / "import", "wb") as f:
            async for chunk in req.stream():
                done += len(chunk)
                if done > top:
                    fail("too_large", 413)
                head = head or bytes(chunk[:512])
                f.write(chunk)
        if sniff(head) != "video":
            fail("invalid_media")
    except BaseException:
        import shutil
        shutil.rmtree(d, ignore_errors=True)
        raise
    now = time.time()
    meta = {"index": 1, "kind": "video", "size": done, "options": [{"q": "compat", "ext": "mp4", "convert": "maybe", "size": done, "audio": None, "height": None}]}
    db.insert("batches", id=bid, user_id=u["id"], idem=bid, created=now)
    db.insert("links", id=lid, batch_id=bid, user_id=u["id"], pos=0, url="", platform="import", shape="file", key=f"import:{iid}", route="import.file",
              status="resolved", title=name, by_name="", resolved_at=now)
    db.insert("items", id=iid, link_id=lid, batch_id=bid, user_id=u["id"], idx=1, kind="video", meta=json.dumps(meta), src=json.dumps({"id": iid, "src": {}}),
              expires=now + config.FILE_TTL)
    return view(bid)


# ---------- owner ----------
@app.get("/api/health")
async def health(_=Depends(admin_or_token)):
    return app.state.h.report()


@app.get("/api/status")
async def status(req: Request):
    if not config.OPEN_ACCESS:
        me(req)
    return [{k: c[k] for k in ("name", "status", "last_ok")} for c in app.state.h.report()["capabilities"]]


@app.post("/api/health/check", status_code=202)
async def check(daily: str | None = None, _=Depends(admin_or_token)):
    return {"started": app.state.h.start(kind="daily" if daily else "manual", day=daily)}


class Flags(BaseModel):
    pause_jobs: bool | None = None
    pause_convert: bool | None = None


@app.post("/api/health/flags")
async def flags(b: Flags, _=Depends(admin_or_token)):
    for k, v in b.model_dump(exclude_none=True).items():
        app.state.db.set_flag(k, v)
    return app.state.h.report()


# ---------- shell ----------
@app.get("/healthz")
async def healthz():
    app.state.db.one("SELECT 1")
    return {"ok": True, "release": config.VERSION}


@app.post("/share")
async def share(req: Request):
    """Android share target. The link moves into the fragment, which browsers never send to a server."""
    form = parse_qs((await req.body()).decode(errors="replace"))
    body = "\n".join(form[k][0] for k in ("url", "text", "title") if k in form)[:20000]
    return RedirectResponse("/#u=" + quote(body, safe=""), 303)


@app.get("/")
@app.get("/{name}")
async def shell(name: str = "index.html"):
    if name not in SHELL:
        raise HTTPException(404, {"code": "gone", "title": "Nothing here.", "hint": ""})
    return FileResponse(config.WEB / name, headers={"Cache-Control": "no-cache"},
                        media_type="application/manifest+json" if name.endswith("webmanifest") else None)
