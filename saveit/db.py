"""SQLite is the database and the durable queue. One process owns it, so there is nothing to lock."""
import json
import sqlite3
import time

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, name TEXT UNIQUE NOT NULL, pw TEXT NOT NULL, admin INTEGER NOT NULL DEFAULT 0,
  daily_items INTEGER NOT NULL, daily_bytes INTEGER NOT NULL, disabled INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS sessions(token TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users ON DELETE CASCADE, expires REAL NOT NULL);
CREATE TABLE IF NOT EXISTS batches(id TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users ON DELETE CASCADE, idem TEXT NOT NULL,
  created REAL NOT NULL, UNIQUE(user_id, idem));
CREATE TABLE IF NOT EXISTS links(id TEXT PRIMARY KEY, batch_id TEXT NOT NULL REFERENCES batches ON DELETE CASCADE, user_id INTEGER NOT NULL,
  pos INTEGER NOT NULL, url TEXT NOT NULL, platform TEXT, shape TEXT, key TEXT, route TEXT, status TEXT NOT NULL, error TEXT,
  by_name TEXT, title TEXT, attempts INTEGER NOT NULL DEFAULT 0, resolved_at REAL);
CREATE TABLE IF NOT EXISTS items(id TEXT PRIMARY KEY, link_id TEXT NOT NULL REFERENCES links ON DELETE CASCADE, batch_id TEXT NOT NULL,
  user_id INTEGER NOT NULL, idx INTEGER NOT NULL, kind TEXT NOT NULL, meta TEXT NOT NULL, src TEXT NOT NULL, quality TEXT,
  status TEXT NOT NULL DEFAULT 'available', stage TEXT, done INTEGER NOT NULL DEFAULT 0, total INTEGER, error TEXT, attempts INTEGER NOT NULL DEFAULT 0,
  not_before REAL NOT NULL DEFAULT 0, path TEXT, filename TEXT, info TEXT, queued_at REAL, expires REAL);
CREATE INDEX IF NOT EXISTS items_status ON items(status, queued_at);
CREATE INDEX IF NOT EXISTS items_batch ON items(batch_id);
CREATE INDEX IF NOT EXISTS links_status ON links(status);
CREATE TABLE IF NOT EXISTS usage(user_id INTEGER, day TEXT, items INTEGER NOT NULL DEFAULT 0, bytes INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(user_id, day));
CREATE TABLE IF NOT EXISTS outcomes(ts REAL NOT NULL, route TEXT NOT NULL, code TEXT NOT NULL, who TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS capabilities(name TEXT PRIMARY KEY, status TEXT NOT NULL, checked REAL, last_ok REAL, code TEXT, detail TEXT);
CREATE TABLE IF NOT EXISTS runs(id INTEGER PRIMARY KEY, day TEXT, kind TEXT NOT NULL, started REAL NOT NULL, finished REAL, summary TEXT);
CREATE TABLE IF NOT EXISTS settings(k TEXT PRIMARY KEY, v TEXT NOT NULL);
"""


class DB:
    def __init__(self, path=None):
        path = path or config.DATA / "saveit.db"
        path.parent.mkdir(parents=True, exist_ok=True)
        self.c = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
        self.c.row_factory = sqlite3.Row
        for p in ("journal_mode=WAL", "synchronous=NORMAL", "foreign_keys=ON", "secure_delete=ON"):
            self.c.execute(f"PRAGMA {p}")
        self.c.executescript(SCHEMA)
        if "net" not in {r["name"] for r in self.c.execute("PRAGMA table_info(users)")}:
            self.c.execute("ALTER TABLE users ADD COLUMN net INTEGER")  # guests only: keyed hash of their network
         # additive changes only: older releases must still open this file after a rollback

    def all(self, sql, *a):
        return [dict(r) for r in self.c.execute(sql, a)]

    def one(self, sql, *a):
        r = self.c.execute(sql, a).fetchone()
        return dict(r) if r else None

    def run(self, sql, *a):
        return self.c.execute(sql, a).rowcount

    def set(self, table, id_, **kw):
        self.c.execute(f"UPDATE {table} SET {','.join(k + '=?' for k in kw)} WHERE id=?", (*kw.values(), id_))

    def insert(self, table, **kw):
        self.c.execute(f"INSERT INTO {table}({','.join(kw)}) VALUES({','.join('?' * len(kw))})", tuple(kw.values()))

    def flag(self, k, default=None):
        r = self.one("SELECT v FROM settings WHERE k=?", k)
        return json.loads(r["v"]) if r else default

    def set_flag(self, k, v):
        self.run("INSERT INTO settings VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", k, json.dumps(v))

    def use(self, user_id, items=0, nbytes=0):
        net = (self.one("SELECT net FROM users WHERE id=?", user_id) or {}).get("net")
        for who in (user_id, net) if net else (user_id,):
            self.run("INSERT INTO usage VALUES(?,?,?,?) ON CONFLICT DO UPDATE SET items=items+excluded.items, bytes=bytes+excluded.bytes",
                     who, today(), items, nbytes)

    def used(self, user_id):
        return self.one("SELECT items, bytes FROM usage WHERE user_id=? AND day=?", user_id, today()) or {"items": 0, "bytes": 0}

    def month_cost(self):
        """Roughly what this month costs so far, in dollars."""
        def total(who, col):
            return self.one(f"SELECT coalesce(sum({col}),0) n FROM usage WHERE user_id=? AND day LIKE ?", who, today()[:7] + "%")["n"]
        return config.COST_BASE + total(AWAKE, "items") / 3600 * config.COST_HOUR + total(OUT, "bytes") / 1e9 * config.COST_GB

    def over_budget(self):
        return bool(config.FREE_BUDGET_USD) and self.month_cost() >= config.FREE_BUDGET_USD


OUT = -1    # usage row that counts everything sent to visitors
AWAKE = -2  # usage row whose items are seconds the server was awake


def today():
    return time.strftime("%Y-%m-%d", time.gmtime())
