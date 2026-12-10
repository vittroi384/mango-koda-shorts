"""SQLite (WAL). 웹과 워커 두 프로세스가 같은 파일을 쓴다."""
import json
import sqlite3

from . import config, times

SCHEMA = """
CREATE TABLE IF NOT EXISTS items(
  id TEXT PRIMARY KEY, slug TEXT, title TEXT, description TEXT, tags_json TEXT DEFAULT '[]',
  channel TEXT, publish_mode TEXT DEFAULT 'schedule', publish_at_utc TEXT,
  state TEXT NOT NULL, sha256 TEXT, dhash_json TEXT, duration REAL, bytes INTEGER,
  summary TEXT, trend TEXT, cast_json TEXT, folder TEXT,
  dup_of TEXT, near_dup_of TEXT, near_dup_dist REAL, edited_json TEXT DEFAULT '[]',
  created_at TEXT, ingested_at TEXT, decided_at TEXT, uploaded_at TEXT,
  youtube_video_id TEXT, error TEXT, original_deleted INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS items_state ON items(state);
CREATE INDEX IF NOT EXISTS items_sha ON items(sha256);
CREATE TABLE IF NOT EXISTS upload_jobs(
  id INTEGER PRIMARY KEY, item_id TEXT UNIQUE NOT NULL, channel TEXT, attempts INTEGER DEFAULT 0,
  next_try_at TEXT, resumable_uri TEXT, bytes_sent INTEGER DEFAULT 0, bytes_total INTEGER DEFAULT 0,
  last_error TEXT, locked_by TEXT, locked_at TEXT
);
CREATE TABLE IF NOT EXISTS uploads(
  sha256 TEXT UNIQUE NOT NULL, item_id TEXT, channel TEXT, youtube_video_id TEXT, uploaded_at TEXT
);
CREATE TABLE IF NOT EXISTS channels(
  id TEXT PRIMARY KEY, title TEXT, pitch TEXT, token_file TEXT, token_issued_at TEXT,
  last_refresh_ok_at TEXT, last_check_at TEXT, status TEXT DEFAULT 'unknown', paused_until TEXT,
  daily_cap INTEGER DEFAULT 1, default_desc TEXT, default_tags TEXT, category_id TEXT DEFAULT '15',
  default_time TEXT DEFAULT '19:00'
);
CREATE TABLE IF NOT EXISTS token_checks(at TEXT, channel TEXT, ok INTEGER, detail TEXT);
CREATE TABLE IF NOT EXISTS audit(at TEXT, who TEXT, item_id TEXT, action TEXT, detail TEXT);
CREATE TABLE IF NOT EXISTS nonces(nonce TEXT PRIMARY KEY, item_id TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS kv(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS rejections(
  id INTEGER PRIMARY KEY, item_id TEXT NOT NULL, reasons_json TEXT NOT NULL, memo TEXT, at TEXT, who TEXT
);
CREATE INDEX IF NOT EXISTS rejections_at ON rejections(at);
CREATE TABLE IF NOT EXISTS video_stats(
  item_id TEXT NOT NULL, stage TEXT NOT NULL, status TEXT NOT NULL, views INTEGER, likes INTEGER, comments INTEGER,
  fetched_at TEXT, detail TEXT, PRIMARY KEY(item_id, stage)
);
-- 유튜브 말고 다른 곳에 같이 올리기(지금은 인스타 릴스). 유튜브가 끝나야 ready 가 된다.
-- state: waiting(유튜브 기다림) → ready → processing(컨테이너 만듦, 인스타 처리 중) → done | failed | blocked_auth | cancelled
CREATE TABLE IF NOT EXISTS crossposts(
  item_id TEXT NOT NULL, platform TEXT NOT NULL, channel TEXT, state TEXT NOT NULL, attempts INTEGER DEFAULT 0,
  next_try_at TEXT, container_id TEXT, container_at TEXT, remote_id TEXT, error TEXT, updated_at TEXT,
  PRIMARY KEY(item_id, platform)
);
-- 틱톡용 묶음(올라간 편 2~4개를 이어 1분 넘게). state: ready → posted | dismissed
CREATE TABLE IF NOT EXISTS bundles(
  id TEXT PRIMARY KEY, channel TEXT, items_json TEXT NOT NULL, duration REAL, caption TEXT,
  state TEXT NOT NULL, created_at TEXT, posted_at TEXT, folder TEXT
);
CREATE TABLE IF NOT EXISTS bundle_items(item_id TEXT PRIMARY KEY, bundle_id TEXT NOT NULL);
"""

# 예전 DB 에 없는 열. init() 이 없으면 붙인다(데이터는 그대로).
COLUMNS = {"items": [("shots_json", "TEXT"), ("redo_json", "TEXT"), ("queue_pos", "REAL"),
                     ("paid_promo", "INTEGER DEFAULT 0"),  # 광고 편: 유튜브 '유료 광고 포함'(12-01)
                     ("pinned_comment", "TEXT"), ("comment_state", "TEXT"),       # 참여 질문 댓글(engage.py)
                     ("captions_json", "TEXT"), ("captions_state", "TEXT")],      # 대사 자막 CC(engage.py)
           "channels": [("interval_hours", "REAL"), ("anchor_time", "TEXT")]}  # 재고 줄(stock.py, 12-01)

STATES = ("pending", "approved", "uploading", "uploaded", "scheduled", "failed",
          "blocked_auth", "rejected", "duplicate", "redo", "queued")  # queued: 재고 줄(공개 3시간 전에 approved 로)


def connect(path=None):
    s = config.get()
    con = sqlite3.connect(str(path or s.db_path), timeout=15, isolation_level=None)  # autocommit, 트랜잭션은 직접
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA busy_timeout=15000")
    con.execute("PRAGMA foreign_keys=ON")
    return con


def init():
    s = config.get()
    s.ensure_dirs()
    con = connect()
    con.executescript(SCHEMA)
    migrate(con)
    for c in s.channels:  # 설정 파일의 채널은 처음 한 번만 넣는다(이후 수정은 설정 화면에서)
        con.execute(
            "INSERT OR IGNORE INTO channels(id,title,pitch,token_file,daily_cap,default_desc,default_tags,category_id,default_time)"
            " VALUES(?,?,?,?,?,?,?,?,?)",
            (c["id"], c["title"], c.get("pitch", ""), f"token_{c['id']}.json", c.get("daily_cap", 1),
             c.get("default_desc", ""), ", ".join(c.get("default_tags", [])), c.get("category_id", "15"),
             c.get("default_time", "19:00")))
    for k, v in (("global_daily_cap", s.global_daily_cap), ("min_gap_hours", s.min_gap_hours),
                 ("repeat_warn_pct", s.repeat_warn_pct)):
        con.execute("INSERT OR IGNORE INTO kv(key,value) VALUES(?,?)", (k, str(v)))
    return con


def migrate(con):
    for table, cols in COLUMNS.items():
        have = {r["name"] for r in con.execute(f"PRAGMA table_info({table})")}
        for name, typ in cols:
            if name not in have:
                con.execute(f"ALTER TABLE {table} ADD COLUMN {name} {typ}")


def kv_get(con, key, default=None):
    r = con.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
    return r["value"] if r else default


def kv_set(con, key, value):
    con.execute("INSERT INTO kv(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, str(value)))


def audit(con, who, item_id, action, detail=None):
    con.execute("INSERT INTO audit(at,who,item_id,action,detail) VALUES(?,?,?,?,?)",
                (times.iso(times.now()), who, item_id, action,
                 json.dumps(detail, ensure_ascii=False) if isinstance(detail, (dict, list)) else detail))


def item(con, item_id):
    return con.execute("SELECT * FROM items WHERE id=?", (item_id,)).fetchone()


def job(con, item_id):
    return con.execute("SELECT * FROM upload_jobs WHERE item_id=?", (item_id,)).fetchone()


def channels(con):
    """설정 파일에 있는 채널만(빠진 채널은 DB에 남아도 화면·점검에서 숨김)."""
    ids = [c["id"] for c in config.get().channels]
    rows = con.execute("SELECT * FROM channels ORDER BY id").fetchall()
    return [r for r in rows if r["id"] in ids] if ids else rows
