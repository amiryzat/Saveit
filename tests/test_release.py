import datetime as dt
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "maint"))
import release  # noqa: E402

OK = {"results": {"Control": "ok", "Reel": "ok", "Story": "login_required"}, "infrastructure_problem": False}


def res(**kw):
    return {"results": {**OK["results"], **kw}, "infrastructure_problem": False}


@pytest.mark.parametrize("before,after,fix,verdict", [
    (OK, OK, [], "promote"), (OK, res(Reel="provider_changed"), [], "reject"), (OK, res(Reel="network"), [], "inconclusive"),
    (OK, {"results": {"Control": "ok"}, "infrastructure_problem": False}, [], "inconclusive"), (OK, {"results": {}, "infrastructure_problem": False}, [], "inconclusive"),
    (OK, {**res(Reel="provider_changed"), "infrastructure_problem": True}, [], "inconclusive"), (res(Reel="provider_changed"), OK, ["Reel"], "promote"),
    (res(Reel="provider_changed"), res(Reel="provider_changed"), ["Reel"], "no_fix"), (res(Reel="provider_changed"), res(Reel="network"), ["Reel"], "no_fix"),
    (res(Reel="provider_changed"), {"results": {"Control": "invalid_media", "Reel": "ok"}, "infrastructure_problem": False}, ["Reel"], "reject")])
def test_decide(before, after, fix, verdict):
    assert release.decide(before, after, fix)[0] == verdict


class Host:
    def __init__(self, good=OK, bad_images=(), crash=()):
        self.now, self.good, self.bad, self.crash, self.log = "old", good, bad_images, crash, []

    def image(self): return self.now

    def deploy(self, i):
        self.log.append(i)
        if i in self.crash:
            raise RuntimeError("boot loop")
        self.now = i

    def check(self): return res(Reel="provider_changed") if self.now in self.bad else self.good


@pytest.mark.parametrize("prod,canary,result,image,touched", [
    (Host(), Host(), "promoted", "new", ["new"]), (Host(), Host(bad_images=["new"]), "reject", "old", []),
    (Host(bad_images=["new"]), Host(), "rolled_back", "old", ["new", "old"]), (Host(crash=["new"]), Host(), "rolled_back", "old", ["new", "old"]),
    (Host(good={**OK, "infrastructure_problem": True}), Host(), "inconclusive", "old", [])])
def test_ship(prod, canary, result, image, touched):
    r = release.ship(prod, canary, lambda: "new", log=lambda *_: None)
    assert (r["result"], r["image"], prod.now, prod.log) == (result, image, image, touched)
    assert result != "rolled_back" or r["recovered"]


def test_choose_version():
    now = dt.datetime(2026, 1, 10, tzinfo=dt.UTC)
    f = lambda d, y=False: [{"upload_time_iso_8601": f"2026-01-{d:02d}T00:00:00Z", "yanked": y}]  # noqa: E731
    rel = {"2026.1.1": f(1), "2026.1.5": f(5), "2026.1.7": f(7, True), "2026.1.9.dev1": f(9), "2026.1.9": f(9)}
    assert release.choose(rel, "2026.1.1", [], now, 2) == "2026.1.5"          # too new, yanked and dev builds are skipped
    assert release.choose(rel, "2026.1.1", [], now, 0) == "2026.1.9"
    assert release.choose(rel, "2026.1.1", ["2026.1.5"], now, 2) is None      # quarantined
    assert release.choose(rel, "2026.1.9", [], now, 0) is None                # never backwards


def test_quarantine_is_remembered_only_for_harm(tmp_path, monkeypatch):
    monkeypatch.setattr(release, "STATE", tmp_path / "state.json")
    for result in ("promoted", "no_fix", "inconclusive"):
        release.remember({"result": result}, {"yt-dlp": ["1", "2"]})
    assert release.state()["quarantine"] == {}
    release.remember({"result": "rolled_back"}, {"yt-dlp": ["1", "2"]})
    assert release.state()["quarantine"] == {"yt-dlp": ["2"]} and len(release.state()["history"]) == 4


def test_ai_repair_stays_optional_and_unprivileged():
    daily = Path(".github/workflows/daily.yml").read_text()
    repair, rest = daily[daily.index("  repair:"):], daily[:daily.index("  repair:")]
    assert "vars.CLAUDE_REPAIR == 'true'" in repair and "CLAUDE" not in rest
    assert not any(s in repair for s in ("FLY_API_TOKEN", "MAINT_TOKEN", "OWNER_PASSWORD", "environment:"))
    candidate = rest[rest.index("  candidate:"):rest.index("  update:")]
    assert "secrets." not in candidate and "contents: write" not in candidate
