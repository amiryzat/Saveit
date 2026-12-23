import asyncio
import io
import json
import time
import zipfile

import pytest

from saveit import app as a
from saveit import config, media
from tests.conftest import HITS, ROOT, items, paste, save, wait


def grab(c, b, what=None):
    return c.get(c.post(f"/api/batches/{b['id']}/links").json()[what or items(b)[0]["id"]])


def test_file_from_paste_to_bytes_to_deletion(client, host):
    b = save(client, paste(client, f"look {host}/sound.mp4 !"))
    it = items(b)[0]
    assert it["status"] == "ready" and it["info"]["acodec"] == "aac"
    url = client.post(f"/api/batches/{b['id']}/links").json()[it["id"]]
    assert client.get(url).content == (ROOT / "sound.mp4").read_bytes()  # original bytes, untouched
    r = client.get(url, headers={"Range": "bytes=10-19"})
    assert r.status_code == 206 and len(r.content) == 10 and "attachment" in r.headers["content-disposition"]
    assert client.delete(f"/api/batches/{b['id']}").status_code == 200
    assert client.get(url).status_code == 404 and not list(config.FILES.iterdir())


@pytest.mark.parametrize("path,code", [("fake.mp4", "unsupported"), ("code/404", "gone"), ("code/429", "rate_limited"), ("code/401", "login_required"),
                                       ("to/private", "blocked_address"), ("to/loop", "network"), ("big.mp4", "too_large")])
def test_refusals_name_the_reason(client, host, path, code):
    b = paste(client, f"{host}/{path}")
    assert b["links"][0]["status"] == "failed" and b["links"][0]["error"]["code"] == code and b["links"][0]["error"]["title"]


@pytest.mark.parametrize("path,code", [("nolen/big.mp4", "too_large"), ("trunc.mp4", "invalid_media"), ("huge.png", "too_large")])
def test_bad_bytes_never_become_ready(client, host, path, code):
    b = save(client, paste(client, f"{host}/{path}"))
    assert items(b)[0]["error"]["code"] == code
    assert not any(f.is_file() for f in config.FILES.rglob("*"))


def test_redirect_and_transient_failure_recover(client, host):
    b = save(client, paste(client, f"{host}/to/file {host}/hls.m3u8"), "best")
    assert [i["status"] for i in items(b)] == ["ready", "ready"], b
    assert items(b)[1]["info"]["vcodec"] == "h264"


def test_transient_server_errors_are_retried(client, host):
    b = paste(client, f"{host}/flaky.mp4")
    if b["links"][0]["status"] == "failed":
        client.post(f"/api/links/{b['links'][0]['id']}/retry")
        b = wait(client, b["id"], lambda b: b["links"][0]["status"] == "resolved")
    assert items(save(client, b))[0]["status"] == "ready"


@pytest.fixture
def carousel(client, host, monkeypatch):
    """Stand-in for a provider's resolve step. Transfers, inspection, conversion and packaging stay real."""
    real, w = client.app.state.w.child, client.app.state.w

    def http(name):
        return {"via": "http", "urls": [f"{host}/{name}"]}

    def video(i, name):
        return {"id": name, "index": i, "kind": "video", "thumb": None, "src": http(name), "options": [{"q": "best", "convert": "no", "height": 360}, {"q": "compat", "convert": "maybe", "height": 360}]}

    def photo(i, name):
        return {"id": name, "index": i, "kind": "photo", "thumb": f"{host}/{name}", "src": http(name), "options": [{"q": "best", "convert": "no"}]}

    async def child(req, *args, **kw):
        if req["op"] == "resolve" and req["platform"] == "instagram":
            base = {"by": "someone", "title": "t", "id": "x", "url": req["url"], "platform": "instagram", "shape": req["shape"], "key": req["key"]}
            if req["shape"] == "story":
                raise media.MediaError("login_required")
            if req["shape"] == "reel":
                return {**base, "items": [video(1, "sound.mp4")]}
            return {**base, "items": [photo(1, "p1.jpg"), video(2, "clip.webm"), photo(3, "p2.jpg"), video(4, "silent.mp4"), photo(5, "p3.jpg")]}
        return await real(req, *args, **kw)
    monkeypatch.setattr(w, "child", child)


TEXT = ("https://www.instagram.com/reel/AAA/ https://www.instagram.com/p/BBB/ https://www.instagram.com/reel/AAA/?igsh=dup "
        "https://www.instagram.com/stories/who/123/")


def test_the_design_test(client, host, carousel):
    """Reel + five-item carousel + duplicate + dead Story. Drop one photo, save, come back, one ZIP."""
    b = paste(client, TEXT, key="same-key-1")
    assert [x["status"] for x in b["links"]] == ["resolved", "resolved", "duplicate", "failed"]
    assert [i["kind"] for i in b["links"][1]["items"]] == ["photo", "video", "photo", "video", "photo"]
    assert client.post("/api/batches", json={"text": TEXT, "key": "same-key-1"}).json()["id"] == b["id"]  # double tap, one batch
    pick = [i for i in items(b) if i["index"] != 3 or i["kind"] == "video"]
    body = {"items": {i["id"]: "compat" if i["kind"] == "video" else "best" for i in pick}}
    for _ in range(2):  # and a double tap on Save
        assert client.post(f"/api/batches/{b['id']}/save", json=body).status_code == 200
    b = wait(client, b["id"], lambda b: all(i["status"] == "ready" for i in items(b) if i["quality"]))
    assert len([i for i in items(b) if i["status"] == "ready"]) == 5
    hits = dict(HITS)
    assert hits["/sound.mp4"] == hits["/clip.webm"] == hits["/p1.jpg"] == 1 and "/p2.jpg" not in hits
    client.post(f"/api/links/{b['links'][3]['id']}/retry")
    client.post(f"/api/batches/{b['id']}/save", json=body)
    wait(client, b["id"], lambda b: b["links"][3]["status"] == "failed")
    assert HITS == hits  # retrying the Story repeated nothing
    z = zipfile.ZipFile(io.BytesIO(grab(client, b, "zip").content))
    assert z.testzip() is None and [n[:2] for n in z.namelist()] == ["01", "02", "03", "04", "05"]
    assert [n.rsplit(".")[-1] for n in z.namelist()] == ["mp4", "jpg", "mp4", "mp4", "jpg"]


def test_zip_lists_what_is_missing(client, host, carousel, monkeypatch):
    b = paste(client, "https://www.instagram.com/p/BBB/")
    client.app.state.db.set_flag("pause_convert", True)
    b = save(client, b, only=[i for i in items(b) if i["kind"] == "photo"])
    b2 = client.post(f"/api/batches/{b['id']}/save", json={"items": {items(b)[1]["id"]: "compat"}}).json()
    b = wait(client, b2["id"], lambda b: items(b)[1]["status"] == "failed")
    assert items(b)[1]["error"]["code"] == "convert_paused"
    z = zipfile.ZipFile(io.BytesIO(grab(client, b, "zip").content))
    assert "MISSING.txt" in z.namelist() and "paused" in z.read("MISSING.txt").decode()


def test_cancel_stops_the_transfer_and_cleans_up(client, host, monkeypatch):
    real, children = asyncio.create_subprocess_exec, []

    async def spy(*cmd, **k):
        children.append(await real(*cmd, **k))
        return children[-1]
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spy)
    b = paste(client, f"{host}/slow/sound.mp4")
    it = items(b)[0]
    client.post(f"/api/batches/{b['id']}/save", json={"items": {it["id"]: "best"}})
    wait(client, b["id"], lambda b: items(b)[0]["done"] > 0)
    client.post(f"/api/items/{it['id']}/cancel")
    b = client.get(f"/api/batches/{b['id']}").json()
    assert items(b)[0]["status"] == "cancelled" and not any(f.is_file() for f in config.FILES.rglob("*"))
    end = time.time() + 5
    while any(c.returncode is None for c in children) and time.time() < end:
        time.sleep(0.05)
    assert len(children) >= 2 and all(c.returncode is not None for c in children)  # resolve, then the cancelled download


def test_restart_resumes_without_repeating(client, host):
    from fastapi.testclient import TestClient
    b = paste(client, f"{host}/p1.jpg {host}/slow/sound.mp4")
    one, two = items(b)
    save(client, b, only=[one])
    client.post(f"/api/batches/{b['id']}/save", json={"items": {two["id"]: "best"}})
    wait(client, b["id"], lambda b: items(b)[1]["done"] > 0)
    client.__exit__(None, None, None)
    before = HITS["/p1.jpg"]
    with TestClient(a.app, headers={"x-saveit": "1"}, cookies=client.cookies) as again:
        b = wait(again, b["id"], lambda b: all(i["status"] == "ready" for i in items(b)))
    assert HITS["/p1.jpg"] == before
    client.__enter__()


def test_guests_and_other_people_see_nothing(client, host):
    from fastapi.testclient import TestClient
    b = save(client, paste(client, f"{host}/p1.jpg"))
    it = items(b)[0]["id"]
    db = client.app.state.db
    db.insert("users", name="friend", pw=a.hash_pw("friend-pass"), daily_items=1, daily_bytes=10**9)
    guest = TestClient(a.app, headers={"x-saveit": "1"})
    paths = [("GET", f"/api/batches/{b['id']}"), ("DELETE", f"/api/batches/{b['id']}"), ("POST", f"/api/batches/{b['id']}/links"), ("GET", f"/api/items/{it}/thumb"),
             ("POST", f"/api/items/{it}/cancel"), ("GET", "/api/batches"), ("GET", "/api/health"), ("POST", "/api/health/check")]
    assert all(guest.request(m, p).status_code == 401 for m, p in paths)
    assert guest.post("/api/batches", json={"text": f"{host}/p1.jpg", "key": "12345678"}).status_code == 401
    assert guest.post("/api/login", json={"name": "friend", "password": "friend-pass"}).status_code == 200
    assert [guest.request(m, p).status_code for m, p in paths] == [404, 404, 404, 404, 404, 200, 403, 403]
    assert guest.get("/api/batches").json() == []
    f = paste(guest, f"{host}/p1.jpg {host}/p2.jpg")  # and their own limit holds
    assert guest.post(f"/api/batches/{f['id']}/save", json={"items": {i["id"]: "best" for i in items(f)}}).json()["code"] == "quota"
    assert guest.post(f"/api/batches/{f['id']}/save", json={"items": {it: "best"}}).status_code == 404


def test_expiry_signatures_and_limits(client, host, monkeypatch):
    b = save(client, paste(client, f"{host}/p1.jpg"))
    url = client.post(f"/api/batches/{b['id']}/links").json()[items(b)[0]["id"]]
    _, _, what, exp, sig = url.split("/")
    assert client.get(f"/f/{what}/{exp}/{'0' * 40}").status_code == 403
    assert client.get(f"/f/{what}/{int(exp) + 999}/{sig}").status_code == 403
    old = int(time.time()) - 5
    assert client.get(f"/f/{what}/{old}/{a.sign(what, old)}").json()["code"] == "link_expired"
    client.app.state.db.run("UPDATE items SET expires=?", time.time() - 1)
    assert client.get(url).status_code == 404  # refused even before the sweeper runs
    client.app.state.w.sweep()
    assert items(client.get(f"/api/batches/{b['id']}").json())[0]["status"] == "expired" and not list(config.FILES.iterdir())
    r = client.post("/api/batches", json={"text": " ".join(f"{host}/{i}.jpg" for i in range(11)), "key": "12345678"})
    assert r.status_code == 400 and r.json()["code"] == "too_many"
    client.app.state.db.set_flag("pause_jobs", True)
    assert client.post("/api/batches", json={"text": f"{host}/p1.jpg", "key": "abcdefgh"}).json()["code"] == "paused"


def test_login_throttle_csrf_and_headers(client):
    from fastapi.testclient import TestClient
    c = TestClient(a.app)
    assert c.post("/api/login", json={"password": "x"}).status_code == 403  # missing the custom header
    c.headers["x-saveit"] = "1"
    codes = [c.post("/api/login", json={"password": "nope"}).status_code for _ in range(9)]
    assert codes == [401] * 8 + [429]
    for name in ("", *a.SHELL):
        assert c.get("/" + name).status_code == 200, name
    assert c.get("/..%2fpyproject.toml").status_code == 404 and c.get("/nope").status_code == 404
    r = c.get("/")
    assert "default-src 'none'" in r.headers["content-security-policy"] and r.headers["referrer-policy"] == "no-referrer"
    assert c.post("/api/login", content=b"x" * 200_000, headers={"content-type": "application/json"}).status_code == 413
    r = c.post("/share", data={"text": "Look https://www.instagram.com/reel/AAA/?a=1&b=2", "title": "T"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/#u=Look%20https%3A%2F%2Fwww.instagram.com") and "?" not in r.headers["location"]


def test_import_then_convert(client):
    b = client.post("/api/import?name=My clip.webm", content=(ROOT / "clip.webm").read_bytes()).json()
    b = save(client, b, "compat")
    it = items(b)[0]
    assert it["status"] == "ready" and it["info"]["how"] == "converted" and it["info"]["vcodec"] == "h264" and it["filename"] == "My_clip.mp4"
    assert client.post("/api/import?name=x.mp4", content=b"<html>" * 100).json()["code"] == "invalid_media"


def test_thumbnails_are_checked_images(client, host, carousel):
    b = paste(client, "https://www.instagram.com/p/BBB/")
    r = client.get(f"/api/items/{items(b)[0]['id']}/thumb")
    assert r.headers["content-type"] == "image/jpeg" and r.content[:3] == b"\xff\xd8\xff"
    assert "src" not in json.dumps(b) and host not in json.dumps(items(b))  # media addresses stay on the server


def test_connected_account_is_a_last_resort(client, monkeypatch):
    w, calls = client.app.state.w, []

    async def inner(req, budget, timeout, on, cookies=None):
        calls.append(bool(cookies))
        raise media.MediaError("provider_changed" if cookies else "login_required")
    monkeypatch.setattr(w, "_child", inner)
    story = "https://www.instagram.com/stories/who/123/"
    assert paste(client, story)["links"][0]["error"]["code"] == "login_required" and calls == [False]
    (config.DATA / "cookies").mkdir()
    (config.DATA / "cookies" / "instagram.txt").write_text("x")
    calls.clear()
    assert paste(client, story)["links"][0]["error"]["code"] == "connection_refused" and calls == [False, True]
    assert not w.broken("instagram.story")


def test_a_video_with_sound_is_never_saved_silent(client, host):
    b = paste(client, f"{host}/silent.mp4 {host}/sound.mp4")
    db = client.app.state.db
    for i in items(b):  # the source says both have sound
        meta = json.loads(db.one("SELECT meta FROM items WHERE id=?", i["id"])["meta"])
        for o in meta["options"]:
            o["audio"] = True
        db.set("items", i["id"], meta=json.dumps(meta))
    silent, sound = items(save(client, b))
    assert silent["status"] == "failed" and silent["error"]["code"] == "sound_lost"
    assert sound["status"] == "ready" and sound["info"]["acodec"] == "aac"
