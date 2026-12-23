import asyncio
import json
import time

import pytest

from saveit import config, media
from saveit.health import Health
from tests.conftest import paste


@pytest.fixture
def health(client, host):
    h = client.app.state.h
    h.db.run("DELETE FROM capabilities")
    h.probes = [{"name": "Control", "route": "direct.file", "control": True, "url": f"{host}/p1.jpg", "expect": "p"},
                {"name": "Video", "route": "direct.file", "url": f"{host}/sound.mp4", "expect": "v", "audio": True},
                {"name": "Story", "route": "instagram.story", "note": "needs a sample"}]
    for p in h.probes:
        h.db.run("INSERT INTO capabilities(name,status) VALUES(?,'untested')", p["name"])
    return h


def run(client, h, **kw):
    return client.portal.call(lambda: h.run(**kw))


def cap(h, n):
    return h.db.one("SELECT * FROM capabilities WHERE name=?", n)


def test_healthy_then_missing_sample(client, health):
    s = run(client, health, kind="daily", day="2026-01-01")
    assert s["results"] == {"Control": "ok", "Video": "ok"} and cap(health, "Video")["status"] == "download_verified"
    assert cap(health, "Story")["status"] == "untested"  # no sample is unknown coverage, not success or failure
    assert run(client, health, kind="daily", day="2026-01-01") is None  # catch-up can't double the day
    assert not list(config.FILES.iterdir()) and health.report()["stale"] is False


@pytest.mark.parametrize("bad,infra,status", [({"Video"}, False, "temporarily_degraded"), ({"Video", "Control"}, True, "download_verified"), ({"Control"}, False, "download_verified")])
def test_breakage_versus_outage(client, health, monkeypatch, bad, infra, status):
    run(client, health)
    real = health._probe

    async def probe(p):
        return ("provider_changed", None) if p["name"] in bad else await real(p)
    monkeypatch.setattr(health, "_probe", probe)
    monkeypatch.setattr(asyncio, "sleep", lambda s, _r=asyncio.sleep: _r(0))
    s = run(client, health)
    assert s["infrastructure_problem"] is infra and cap(health, "Video")["status"] == status
    monkeypatch.setattr(health, "_probe", real)
    run(client, health)
    assert cap(health, "Video")["status"] == "download_verified"


def test_wrong_media_is_caught(client, health, host):
    health.probes[1]["url"] = f"{host}/silent.mp4"  # right kind, but the sound is gone
    assert run(client, health)["results"]["Video"] == "invalid_media"


def test_stale_heartbeat(client, health):
    assert health.report()["stale"] is True
    run(client, health, kind="daily", day="2026-01-01")
    health.db.run("UPDATE runs SET finished=?", time.time() - 31 * 3600)
    assert health.report()["stale"] is True and client.get("/api/me").json()["stale"] is True


def test_breaker_needs_independent_failures_and_isolates(client, host, monkeypatch):
    w, real, calls = client.app.state.w, client.app.state.w.child, []

    async def child(req, *a, **k):
        if req["platform"] == "instagram":
            calls.append(req["url"])
            raise media.MediaError("provider_changed")
        return await real(req, *a, **k)
    monkeypatch.setattr(w, "child", child)
    for _ in range(4):
        paste(client, "https://www.instagram.com/reel/SAME/")
    assert not w.broken("instagram.reel")  # one person's one bad link proves nothing
    paste(client, "https://www.instagram.com/reel/B1/ https://www.instagram.com/reel/B2/")
    n = len(calls)
    b = paste(client, f"https://www.instagram.com/reel/B3/ {host}/p1.jpg")
    assert b["links"][0]["error"]["code"] == "circuit_open" and b["links"][1]["status"] == "resolved" and len(calls) == n
    w.db.run("UPDATE outcomes SET ts=ts-1000")
    assert not w.broken("instagram.reel")  # closes by itself for another try


def test_report_is_sanitised(client, health, host):
    paste(client, f"{host}/fake.mp4?secret=abc")
    r = client.get("/api/health", headers={"authorization": "Bearer maint-token"})
    assert r.status_code == 200 and "secret" not in r.text and host not in json.dumps(r.json()["failures_24h"])
    client.cookies.clear()
    assert client.get("/api/health", headers={"authorization": "Bearer wrong"}).status_code == 401


def test_probe_file_is_valid():
    from saveit import links
    probes = json.loads(config.PROBES.read_text())["probes"]
    assert len({p["name"] for p in probes}) == len(probes)
    for p in probes:
        if p.get("url"):
            assert links.classify(p["url"])
        else:
            assert p.get("note")
    assert Health
