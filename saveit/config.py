"""Every knob in one place. Override any of them with an environment variable of the same name."""
import os
import secrets
from pathlib import Path


def _i(name, default):
    return int(os.environ.get(name, default))


DATA = Path(os.environ.get("DATA_DIR", "data")).resolve()
FILES = DATA / "files"
WEB = Path(__file__).resolve().parent.parent / "web"
PROBES = Path(os.environ.get("PROBES_FILE", Path(__file__).resolve().parent.parent / "maint" / "probes.json"))
MB = 1024 * 1024

PORT = _i("PORT", 8080)
HOST = os.environ.get("HOST", "127.0.0.1")
SECURE_COOKIES = os.environ.get("SECURE_COOKIES", "1") == "1"
VERSION = os.environ.get("RELEASE") or os.environ.get("FLY_IMAGE_REF", "dev").rsplit(":", 1)[-1][:40]

MAX_LINKS = _i("MAX_LINKS", 10)
MAX_ITEMS = _i("MAX_ITEMS", 30)
MAX_FILE_BYTES = _i("MAX_FILE_MB", 1024) * MB
MAX_STORE_BYTES = _i("MAX_STORE_MB", 3500) * MB
MAX_DURATION = _i("MAX_DURATION_S", 2 * 3600)
MAX_PIXELS = _i("MAX_PIXELS", 8192 * 8192)
DAILY_ITEMS = _i("DAILY_ITEMS", 200)
DAILY_BYTES = _i("DAILY_MB", 10240) * MB

# Anyone can use the app without signing in. 0 goes back to invited people only.
OPEN_ACCESS = os.environ.get("OPEN_ACCESS", "1") == "1"
GUEST_FILE_BYTES = _i("GUEST_FILE_MB", 500) * MB
GUEST_ITEMS = _i("GUEST_ITEMS", 40)            # per visitor, per day
GUEST_BYTES = _i("GUEST_MB", 1500) * MB
NET_ITEMS = _i("NET_ITEMS", 200)               # per network, per day: phone carriers put many people behind one address
NET_BYTES = _i("NET_MB", 4000) * MB
NET_BURST = _i("NET_BURST", 15)                # new batches per network in ten minutes
DAILY_OUT_BYTES = _i("DAILY_OUT_MB", 10240) * MB  # everything visitors download in a day: this is what caps the bill
ACTIVE_RESOLVES = _i("ACTIVE_RESOLVES", 2)
ACTIVE_TRANSFERS = _i("ACTIVE_TRANSFERS", 2)
FILE_TTL = _i("FILE_TTL_S", 3600)
HISTORY_TTL = _i("HISTORY_TTL_S", 24 * 3600)
LINK_TTL = _i("LINK_TTL_S", 600)
RESOLVE_TIMEOUT = _i("RESOLVE_TIMEOUT_S", 90)
TRANSFER_TIMEOUT = _i("TRANSFER_TIMEOUT_S", 1800)
CONVERT_TIMEOUT = _i("CONVERT_TIMEOUT_S", 3600)
# Keeps the month inside the host's free allowance: an estimate of the bill, and new work stops when it reaches the budget. 0 = off.
FREE_BUDGET_USD = float(os.environ.get("FREE_BUDGET_USD", 0))
COST_BASE = float(os.environ.get("COST_BASE_USD", 1.2))    # a month of volume and stopped-machine storage
COST_HOUR = float(os.environ.get("COST_HOUR_USD", 0.0145))  # awake, shared-cpu-2x 1 GB in Singapore, rounded up
COST_GB = float(os.environ.get("COST_GB_USD", 0.045))       # sent to visitors, rounded up
IDLE_EXIT_MIN = _i("IDLE_EXIT_MIN", 0)  # 0 = never; Fly restarts the machine on the next request
STALE_AFTER = _i("STALE_AFTER_S", 30 * 3600)

OWNER_PASSWORD = os.environ.get("OWNER_PASSWORD", "")
MAINT_TOKEN = os.environ.get("MAINT_TOKEN", "")
# Fixture host:port allowed through the egress guard. Tests only; refused when cookies are secure (production).
TEST_ALLOW = "" if SECURE_COOKIES else os.environ.get("TEST_ALLOW", "")


def secret() -> bytes:
    """Signing key: from the environment, or generated once and kept on the private volume."""
    if v := os.environ.get("SAVEIT_SECRET"):
        return v.encode()
    f = DATA / "secret"
    if not f.exists():
        DATA.mkdir(parents=True, exist_ok=True)
        fd = os.open(f, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.write(fd, secrets.token_hex(32).encode())
        os.close(fd)
    return f.read_bytes()
