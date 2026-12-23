"""Open access: no sign-in, private to each visitor, and bounded."""
import pytest
from fastapi.testclient import TestClient

from saveit import app as a
from saveit import config
from saveit.db import OUT
from tests.conftest import items, paste, save


@pytest.fixture
def visit(client, monkeypatch):
    monkeypatch.setattr(config, "OPEN_ACCESS", True)
    return lambda ip="203.0.113.1": TestClient(a.app, headers={"x-saveit": "1", "fly-client-ip": ip})


def test_anyone_can_save_and_only_they_can_see_it(client, visit, host):
    one, two = visit(), visit()
    assert one.get("/api/me").json()["guest"] is True and one.get("/api/batches").json() == [] and one.get("/api/status").status_code == 200
    assert client.app.state.db.one("SELECT count(*) n FROM users")["n"] == 1  # just looking creates nothing
    b = save(one, paste(one, f"{host}/p1.jpg"))
    assert items(b)[0]["status"] == "ready"
    link = one.post(f"/api/batches/{b['id']}/links").json()[items(b)[0]["id"]]
    assert one.get(link).status_code == 200
    assert client.app.state.db.used(OUT)["bytes"] == items(b)[0]["info"]["size"]
    paste(two, f"{host}/p2.jpg")
    for other in (two, client):  # not even the owner reads a visitor's files
        assert other.get(f"/api/batches/{b['id']}").status_code == 404 and other.delete(f"/api/batches/{b['id']}").status_code == 404
    assert len(one.get("/api/batches").json()) == 1


def test_visitors_get_no_owner_controls(visit, host):
    g = visit()
    assert g.get("/api/health").status_code == 401
    paste(g, f"{host}/p1.jpg")
    assert [g.get("/api/health").status_code, g.post("/api/health/check").status_code, g.post("/api/health/flags", json={"pause_jobs": True}).status_code] == [403] * 3
    name = g.get("/api/me").json()["name"]
    assert visit("203.0.113.9").post("/api/login", json={"name": name, "password": ""}).status_code == 401


def test_limits_survive_clearing_cookies(client, visit, host, monkeypatch):
    monkeypatch.setattr(config, "NET_ITEMS", 2)
    for _ in range(2):
        g = visit()
        save(g, paste(g, f"{host}/p1.jpg"))
    new = {"text": f"{host}/p1.jpg", "key": "12345678"}
    assert visit().post("/api/batches", json=new).json()["code"] == "visitor_quota"
    assert visit("203.0.113.2").post("/api/batches", json=new).status_code == 200  # someone else is unaffected
    monkeypatch.setattr(config, "NET_BURST", 1)
    v6 = [visit(f"2001:db8:1:2::{i}").post("/api/batches", json=new) for i in range(2)]
    assert v6[1].json()["code"] == "slow_down"  # one home network, many IPv6 addresses


def test_daily_total_caps_the_bill_but_not_the_owner(client, visit, host, monkeypatch):
    g = visit()
    b, mine = save(g, paste(g, f"{host}/p1.jpg")), save(client, paste(client, f"{host}/p1.jpg"))
    url, my_url = (c.post(f"/api/batches/{x['id']}/links").json()[items(x)[0]["id"]] for c, x in ((g, b), (client, mine)))
    monkeypatch.setattr(config, "DAILY_OUT_BYTES", 1)
    assert g.get(url).status_code == 200
    assert g.get(url).json()["code"] == "site_quota"
    assert g.post("/api/batches", json={"text": f"{host}/p1.jpg", "key": "87654321"}).json()["code"] == "site_quota"
    assert client.get(my_url).status_code == 200


def test_visitor_file_limit(visit, host, monkeypatch):
    monkeypatch.setattr(config, "GUEST_FILE_BYTES", 50_000)
    g = visit()
    b = paste(g, f"{host}/sound.mp4 {host}/nolen/sound.mp4")
    r = g.post(f"/api/batches/{b['id']}/save", json={"items": {items(b)[0]["id"]: "best"}})
    assert r.json()["code"] == "too_large"
    assert items(save(g, b, only=[items(b)[1]]))[1]["error"]["code"] == "too_large"  # size hidden by the source


def test_old_visitors_are_forgotten(client, visit, host):
    paste(visit(), f"{host}/p1.jpg")
    db = client.app.state.db
    db.run("UPDATE sessions SET expires=1 WHERE user_id>1")
    client.app.state.w.sweep()
    assert db.one("SELECT count(*) n FROM users")["n"] == 2  # their batch is still within its day
    db.run("UPDATE batches SET created=1")
    for _ in range(2):
        client.app.state.w.sweep()
    assert db.one("SELECT count(*) n FROM users")["n"] == 1


def test_the_month_stops_before_it_costs_money(client, visit, host, monkeypatch):
    from saveit.db import AWAKE, today
    db, g = client.app.state.db, visit()
    b = save(g, paste(g, f"{host}/p1.jpg"))
    url = g.post(f"/api/batches/{b['id']}/links").json()[items(b)[0]["id"]]
    monkeypatch.setattr(config, "FREE_BUDGET_USD", 4.0)
    before = db.month_cost()
    assert config.COST_BASE < before < 1.3 and g.get(url).status_code == 200
    db.use(AWAKE, items=100 * 3600)
    db.use(OUT, nbytes=20 * 10**9)
    assert db.month_cost() - before == pytest.approx(100 * config.COST_HOUR + 20 * config.COST_GB, abs=0.01) and not db.over_budget()
    db.use(AWAKE, items=100 * 3600)
    for c in (g, client):  # the owner too: the bill doesn't care who used it
        assert c.post("/api/batches", json={"text": f"{host}/p1.jpg", "key": "abcdefgh"}).json()["code"] == "month_quota"
    assert g.get(url).json()["code"] == "month_quota"
    client.app.state.w.sweep()  # tidying must not forget this month
    assert db.over_budget()
    db.run("UPDATE usage SET day='2020-01-31' WHERE day=?", today())
    assert not db.over_budget()  # a new month starts clean
