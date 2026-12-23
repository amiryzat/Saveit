"""The journeys people take, in emulated iPhone Safari and Android Chrome. Emulation only: real devices are listed in TESTING.md."""
import os
import subprocess
import sys
import time
import urllib.request
from urllib.parse import quote

import pytest

from tests.conftest import ROOT

pw = pytest.importorskip("playwright.sync_api")
CHROME_IOS = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) CriOS/143.0.0.0 Mobile/15E148 Safari/604.1"
BRAVE = "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser"
# On iPhone, Safari, Chrome and Brave all run on WebKit; Brave sends Safari's identity, Chrome its own.
PHONES = {"iphone": ("webkit", "iPhone 15", {}, None), "iphone-chrome": ("webkit", "iPhone 15", {"user_agent": CHROME_IOS}, None),
          "android": ("chromium", "Pixel 7", {}, None), "android-brave": ("chromium", "Pixel 7", {}, BRAVE)}


@pytest.fixture(scope="module")
def site(tmp_path_factory):
    yield from serve(tmp_path_factory, OPEN_ACCESS="0")


@pytest.fixture(scope="module")
def open_site(tmp_path_factory):
    yield from serve(tmp_path_factory, OPEN_ACCESS="1")


def serve(tmp_path_factory, **extra):
    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    env = {**os.environ, "DATA_DIR": str(tmp_path_factory.mktemp("site")), "PORT": str(port), **extra}
    p = subprocess.Popen([sys.executable, "-m", "saveit"], env=env)
    for _ in range(80):
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=1)
            break
        except OSError:
            time.sleep(0.1)
    yield f"http://localhost:{port}"
    p.terminate()
    p.wait(10)


@pytest.fixture(params=PHONES)
def phone(request):
    engine, device, extra, binary = PHONES[request.param]
    if binary and not os.path.exists(binary):
        pytest.skip("the real Brave is not installed here")
    with pw.sync_playwright() as p:
        try:
            b = getattr(p, engine).launch(executable_path=binary)
        except pw.Error as x:
            pytest.skip(f"{engine} is not installed: {str(x)[:60]}")
        c = b.new_context(**{**p.devices[device], **extra}, accept_downloads=True)
        c.set_default_timeout(12000)
        g = c.new_page()
        g.problems = []
        g.on("pageerror", lambda e: g.problems.append(str(e)))
        yield g
        assert g.problems == []
        b.close()


def enter(g, site, fragment=""):
    g.goto(site + "/" + fragment)
    g.get_by_label("Password").fill("owner-pass")
    g.get_by_role("button", name="Sign in").click()
    g.locator("#links").wait_for()


def test_shared_link_survives_sign_in_and_leaves_no_trace(phone, site, host):
    text = f"Watch this! {host}/sound.mp4"
    enter(phone, site, "#u=" + quote(text, safe=""))
    assert phone.locator("#links").input_value() == text
    assert phone.evaluate("location.href") == site + "/" and phone.evaluate("history.length") <= 3
    assert phone.locator(".found li").inner_text().startswith("File") or "Web page" in phone.locator(".found li").inner_text()


def test_pick_save_reload_and_download(phone, site, host):
    enter(phone, site)
    phone.locator("#links").fill(f"{host}/p1.jpg\n{host}/p2.jpg\n{host}/slow/sound.mp4\n{host}/p1.jpg\n{host}/code/404")
    phone.get_by_role("button", name="Show media from 5 links").click()
    phone.locator("[aria-busy]").first.wait_for(state="detached")
    phone.get_by_text("Already in this batch").wait_for()
    phone.get_by_text("This has expired or been removed.").wait_for()
    frames = phone.locator(".pick")
    assert frames.count() == 3 and frames.nth(1).get_attribute("aria-pressed") == "true"
    frames.nth(1).click()
    assert frames.nth(1).get_attribute("aria-pressed") == "false"
    phone.get_by_role("button", name="Get 2 items").click()
    phone.get_by_text("You can leave. This keeps going.").wait_for()
    phone.reload()  # the phone was locked, or the tab was dropped
    phone.get_by_text("2 files ready").wait_for()
    assert phone.evaluate("document.documentElement.scrollWidth <= innerWidth")
    phone.evaluate("Object.defineProperty(navigator, 'canShare', {value: undefined})")
    with phone.expect_download() as d:
        phone.get_by_role("button", name="Save photo 1").first.click()
    assert open(d.value.path(), "rb").read() == (ROOT / "p1.jpg").read_bytes()
    phone.on("dialog", lambda x: x.accept())
    phone.get_by_role("button", name="Delete").click()
    phone.locator("#links").wait_for()


def test_clipboard_refusal_and_offline(phone, site):
    enter(phone, site)
    phone.evaluate("() => { if (navigator.clipboard) navigator.clipboard.readText = () => Promise.reject(new Error('denied')); }")
    phone.get_by_role("button", name="Paste").click()
    phone.get_by_text("Couldn't read the clipboard").wait_for()
    assert phone.evaluate("document.activeElement.id") == "links"
    phone.locator("#links").fill("https://www.instagram.com/nasa/")
    phone.get_by_text("Needs a link to one post").wait_for()
    phone.context.set_offline(True)
    phone.get_by_role("button", name="Show media").click()
    phone.get_by_text("You're offline.").wait_for()
    phone.context.set_offline(False)
    phone.get_by_role("button", name="Show media").click()
    phone.get_by_text("This link points to an account or list, not one post.").wait_for()


def test_iphone_share_sheet_gets_real_files(phone, site, host):
    """Stub only the system sheet, which emulators don't have, and check what would be handed to it."""
    enter(phone, site)
    if "iPhone" not in phone.evaluate("navigator.userAgent"):
        pytest.skip("iPhone only")
    phone.evaluate("""() => { let tries = 0; navigator.canShare = () => true; navigator.share = async (d) => {
      if (!tries++) throw new DOMException('gesture expired', 'NotAllowedError'); window.shared = d.files.map((f) => [f.name, f.type, f.size]); }; }""")
    phone.locator("#links").fill(f"{host}/p1.jpg {host}/sound.mp4")
    phone.get_by_role("button", name="Show media from 2 links").click()
    phone.get_by_role("button", name="Get 2 items").click()
    phone.get_by_role("button", name="Save all to Photos").click()
    phone.get_by_role("button", name="Tap to finish").first.wait_for()
    phone.locator('[data-k="all"]').click()
    phone.get_by_role("button", name="Save all to Photos").wait_for()
    got = phone.evaluate("window.shared")
    assert [x[1] for x in got] == ["image/jpeg", "video/mp4"] and got[1][2] == (ROOT / "sound.mp4").stat().st_size


def test_a_browser_that_refuses_the_share_sheet_still_saves(phone, site, host):
    enter(phone, site)
    if "iPhone" not in phone.evaluate("navigator.userAgent"):
        pytest.skip("iPhone only")
    phone.evaluate("() => { navigator.canShare = () => true; navigator.share = async () => { throw new DOMException('no', 'NotAllowedError'); }; }")
    phone.locator("#links").fill(f"{host}/p1.jpg")
    phone.get_by_role("button", name="Show media").click()
    phone.get_by_role("button", name="Get 1 item").click()
    phone.locator('[data-k="all"]').click()
    phone.get_by_role("button", name="Tap to finish").wait_for()
    with phone.expect_download() as d:
        phone.locator('[data-k="all"]').click()
    assert open(d.value.path(), "rb").read() == (ROOT / "p1.jpg").read_bytes()


def test_keyboard_and_names(phone, site, host):
    enter(phone, site)
    phone.locator("#links").fill(f"{host}/sound.mp4")
    phone.get_by_role("button", name="Show media").click()
    pick = phone.locator(".pick")
    pick.wait_for()
    pick.focus()
    phone.keyboard.press("Space")
    assert pick.get_attribute("aria-pressed") == "false" and pick.get_attribute("aria-label").startswith("Video 1")
    phone.get_by_role("button", name="Pick all").click()
    assert phone.get_by_label("Quality for video 1").is_visible() and phone.get_by_role("radio", name="Compatible MP4").count() == 1
    unnamed = phone.evaluate("[...document.querySelectorAll('button,a,select,input,textarea')].filter(e => !(e.ariaLabel || e.textContent.trim() || e.labels?.length)).length")
    assert unnamed == 0


def test_no_sign_in_when_open(phone, open_site, host):
    phone.goto(open_site + "/#u=" + quote(f"{host}/p1.jpg", safe=""))
    phone.get_by_role("button", name="Show media").click()
    phone.get_by_role("button", name="Get 1 item").click()
    phone.get_by_text("1 file ready, ").wait_for()
    phone.reload()
    phone.get_by_text("1 file ready, ").wait_for()
    phone.goto(open_site + "/#status")
    phone.get_by_role("button", name="Owner sign in").click()
    phone.get_by_label("Password").fill("owner-pass")
    phone.get_by_role("button", name="Sign in").click()
    phone.get_by_text("Pause new jobs").wait_for()
