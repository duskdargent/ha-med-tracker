"""SQLite storage. One file, no server, easy to back up (copy data/meds.db)."""
import os
import sqlite3
from contextlib import contextmanager

SCHEMA = """
CREATE TABLE IF NOT EXISTS groups(
  id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, time TEXT, sort INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS meds(
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, generic_name TEXT DEFAULT '',
  strength TEXT DEFAULT '', form TEXT DEFAULT '', purpose TEXT DEFAULT '',
  kind TEXT DEFAULT 'rx', notes TEXT DEFAULT '', status TEXT DEFAULT 'active',
  is_temporary INTEGER DEFAULT 0, as_needed INTEGER DEFAULT 0,
  start_date TEXT, end_date TEXT, low_days INTEGER DEFAULT 7,
  refill_qty REAL DEFAULT 30, completed_at TEXT, created_at TEXT, track_stock INTEGER DEFAULT 1);
CREATE TABLE IF NOT EXISTS slots(
  id INTEGER PRIMARY KEY,
  med_id INTEGER NOT NULL REFERENCES meds(id) ON DELETE CASCADE,
  time TEXT, qty REAL DEFAULT 1, days TEXT DEFAULT '0,1,2,3,4,5,6',
  group_id INTEGER REFERENCES groups(id) ON DELETE SET NULL);
CREATE TABLE IF NOT EXISTS rules(
  id INTEGER PRIMARY KEY,
  med_id INTEGER NOT NULL REFERENCES meds(id) ON DELETE CASCADE,
  anchor_med_id INTEGER NOT NULL REFERENCES meds(id) ON DELETE CASCADE,
  min_minutes INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS doses(
  id INTEGER PRIMARY KEY,
  med_id INTEGER NOT NULL REFERENCES meds(id) ON DELETE CASCADE,
  slot_id INTEGER, due_date TEXT, taken_at TEXT, qty REAL, status TEXT,
  override INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS stock_events(
  id INTEGER PRIMARY KEY,
  med_id INTEGER NOT NULL REFERENCES meds(id) ON DELETE CASCADE,
  at TEXT, delta REAL, kind TEXT, note TEXT DEFAULT '', dose_id INTEGER);
CREATE TABLE IF NOT EXISTS med_photos(
  med_id INTEGER PRIMARY KEY REFERENCES meds(id) ON DELETE CASCADE,
  image BLOB NOT NULL, tag TEXT NOT NULL, added_on TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS notif_log(key TEXT PRIMARY KEY, sent_at TEXT);
CREATE TABLE IF NOT EXISTS snoozes(
  id INTEGER PRIMARY KEY, target TEXT, until TEXT, fired INTEGER DEFAULT 0);
"""


def db_path():
    return os.environ.get("MED_DB", "data/meds.db")


def _migrate(c):
    """Add columns that databases from older versions lack. Existing meds keep their old behavior."""
    have = {r[1] for r in c.execute("PRAGMA table_info(meds)")}
    if "track_stock" not in have:
        c.execute("ALTER TABLE meds ADD COLUMN track_stock INTEGER DEFAULT 1")


def init_db():
    p = db_path()
    os.makedirs(os.path.dirname(p) or ".", exist_ok=True)
    c = sqlite3.connect(p)
    c.executescript(SCHEMA)
    _migrate(c)
    c.commit()
    c.close()


@contextmanager
def db():
    c = sqlite3.connect(db_path(), timeout=10)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys=ON")
    try:
        yield c
        c.commit()
    except Exception:
        c.rollback()
        raise
    finally:
        c.close()


REQUIRED_TABLES = {"groups", "meds", "slots", "rules", "doses", "stock_events"}


def export_to(dest_path):
    """Write a consistent copy of the live database to dest_path (safe while the app is running)."""
    src = sqlite3.connect(db_path(), timeout=10)
    out = sqlite3.connect(dest_path)
    try:
        src.backup(out)
    finally:
        out.close()
        src.close()


def restore_from(src_path):
    """Replace the live database with the one at src_path. Returns counts for a confirmation message.
    The file is checked first, and the current database is copied to <db>.before-restore beforehand."""
    try:
        chk = sqlite3.connect(f"file:{src_path}?mode=ro", uri=True)
        tables = {r[0] for r in chk.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        ok = chk.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        chk.close()
    except sqlite3.DatabaseError:
        raise ValueError("That file is not a Med Tracker backup.")
    if not ok or not REQUIRED_TABLES <= tables:
        raise ValueError("That file is not a Med Tracker backup.")
    init_db()
    export_to(db_path() + ".before-restore")
    src = sqlite3.connect(src_path)
    dst = sqlite3.connect(db_path(), timeout=10)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    init_db()   # add any tables a backup from an older version lacks
    with db() as c:
        return {"meds": c.execute("SELECT COUNT(*) FROM meds").fetchone()[0],
                "doses": c.execute("SELECT COUNT(*) FROM doses").fetchone()[0],
                "groups": c.execute("SELECT COUNT(*) FROM groups").fetchone()[0]}
