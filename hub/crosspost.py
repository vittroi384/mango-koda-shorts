"""유튜브에 올라간 편을 인스타 릴스에도 올린다(워커가 30초마다 run_due 를 부름).

    수락할 때 '인스타에도' 를 켜면 crossposts 에 waiting 한 줄
    → 유튜브 업로드 성공(worker.finish_ok) 때 ready, 시각 = 유튜브 공개 시각(바로 공개면 지금)
    → 때가 되면 컨테이너 만들기(processing) → 1분마다 처리 상태 확인 → FINISHED 면 게시(done)

인스타가 영상을 가져갈 주소는 /pub/<id>/<만료>/<서명>.mp4 (로그인 없이 열리는 유일한 경로, 서명·만료·상태 검사).
"""
import datetime as dt
import hashlib
import hmac
import json
import re

from . import config, db, instagram, notify, times

POLL = dt.timedelta(seconds=60)
URL_TTL = dt.timedelta(hours=2)
CONTAINER_TIMEOUT = dt.timedelta(minutes=30)
BACKOFF = [60, 300, 1800, 7200]
MAX_ATTEMPTS = 4
LABEL = {"waiting": "유튜브 기다림", "ready": "게시 대기", "processing": "인스타 처리 중", "done": "게시됨",
         "failed": "실패", "blocked_auth": "다시 인증 필요", "cancelled": "취소"}


# ───────────── 임시 공개 주소 ─────────────
def sign(item_id, exp):
    key = config.get().secret.encode()
    return hmac.new(key, f"ig:{item_id}:{exp}".encode(), hashlib.sha256).hexdigest()[:40]


def public_url(item_id):
    s = config.get()
    exp = int((times.now() + URL_TTL).timestamp())
    from urllib.parse import quote
    return f"{s.public_url}/pub/{quote(item_id)}/{exp}/{sign(item_id, exp)}.mp4"


def check_pub(con, item_id, exp, sig):
    """서명이 맞고, 안 지났고, 지금 인스타에 넘기는 중인 편만 True."""
    try:
        exp = int(exp)
    except ValueError:
        return False
    now = times.now().timestamp()
    if not (now < exp <= now + URL_TTL.total_seconds() + 60):
        return False
    if not hmac.compare_digest(sign(item_id, exp), sig or ""):
        return False
    r = con.execute("SELECT state FROM crossposts WHERE item_id=? AND platform='instagram'", (item_id,)).fetchone()
    return bool(r and r["state"] in ("ready", "processing"))


# ───────────── 글 ─────────────
MARKER_RE = re.compile(r"\n*ps:[0-9a-f]{8}\s*$")


def caption(it, ch_cfg):
    """제목 + 설명 + 해시태그(태그에서 최대 8개). 2,200자 안."""
    desc = MARKER_RE.sub("", (it["description"] or "").strip())
    tags = []
    for t in json.loads(it["tags_json"] or "[]"):
        h = re.sub(r"[^\w]", "", t.replace(" ", ""))
        if h and h.lower() != "shorts" and f"#{h}" not in tags:
            tags.append(f"#{h}")
    parts = [it["title"] or "", desc]
    if ch_cfg["ai_note"] and ch_cfg["ai_note"] not in desc:
        parts.append(ch_cfg["ai_note"])
    parts.append(" ".join(tags[:8] + ["#reels"]))
    return "\n\n".join(p for p in parts if p)[:2200]


# ───────────── 상태 바꾸기 ─────────────
def add(con, item_id, channel):
    # 12-10: 취소했다가 다시 넣으면 'cancelled' 줄이 남아 인스타가 조용히 안 올라갔다 → 취소된 줄은 다시 대기로
    con.execute("INSERT INTO crossposts(item_id,platform,channel,state,updated_at) VALUES(?,?,?,?,?) "
                "ON CONFLICT(item_id,platform) DO UPDATE SET state='waiting', channel=excluded.channel, attempts=0, "
                "next_try_at=NULL, container_id=NULL, container_at=NULL, error=NULL, updated_at=excluded.updated_at "
                "WHERE crossposts.state='cancelled'",
                (item_id, "instagram", channel, "waiting", times.iso(times.now())))


def cancel(con, item_id):
    con.execute("UPDATE crossposts SET state='cancelled', updated_at=? WHERE item_id=? AND state IN ('waiting','ready')",
                (times.iso(times.now()), item_id))


def youtube_done(con, item_id, publish_at):
    """유튜브 업로드 성공 → 인스타는 유튜브 공개 시각에."""
    when = max(publish_at or times.now(), times.now())
    con.execute("UPDATE crossposts SET state='ready', next_try_at=?, updated_at=? WHERE item_id=? AND state='waiting'",
                (times.iso(when), times.iso(times.now()), item_id))


def _set(con, item_id, **kw):
    kw["updated_at"] = times.iso(times.now())
    cols = ", ".join(f"{k}=?" for k in kw)
    con.execute(f"UPDATE crossposts SET {cols} WHERE item_id=? AND platform='instagram'", (*kw.values(), item_id))


def _fail(con, cp, err):
    item_id = cp["item_id"]
    if err.kind == "auth":
        _set(con, item_id, state="blocked_auth", error=str(err))
        notify.send("인스타 다시 인증 필요", "", path="/settings", priority=5)
        return
    n = cp["attempts"] + 1
    if err.kind == "bad_request" or n >= MAX_ATTEMPTS:
        _set(con, item_id, state="failed", attempts=n, error=str(err), container_id=None)
        notify.send("인스타 게시 실패 1건", "", path=f"/item/{item_id}", priority=4)
        return
    wait = dt.timedelta(hours=6) if err.kind == "limit" else dt.timedelta(seconds=BACKOFF[min(n - 1, len(BACKOFF) - 1)])
    _set(con, item_id, state="ready", attempts=n, error=f"{err} (다시: {times.fmt_kst(times.now() + wait)})",
         container_id=None, next_try_at=times.iso(times.now() + wait))


def step(con, cp):
    """한 줄을 한 단계만 진행."""
    s = config.get()
    item_id, channel = cp["item_id"], cp["channel"]
    it = db.item(con, item_id)
    try:
        ig = instagram.for_channel(channel, s, strict=True)   # 토큰 파일 없음: 가짜로 '게시됨' 처리하지 않고 blocked_auth
        if cp["state"] == "ready":
            if not it or it["original_deleted"] or not (s.data_dir / it["folder"] / "source.mp4").exists():
                _set(con, item_id, state="failed", error="원본 파일이 없음(지웠거나 옮겨짐)")
                return
            ig.refresh_if_due(channel)
            cid = ig.create_container(channel, public_url(item_id), caption(it, s.channel_cfg(channel)),
                                      s.channel_cfg(channel)["synthetic"])
            _set(con, item_id, state="processing", container_id=cid, container_at=times.iso(times.now()),
                 next_try_at=times.iso(times.now() + POLL), error=None)
            db.audit(con, "worker", item_id, "ig_container", cid)
        elif cp["state"] == "processing":
            st = ig.container_status(channel, cp["container_id"])
            if st == "FINISHED":
                mid = ig.publish(channel, cp["container_id"])
                _set(con, item_id, state="done", remote_id=mid, error=None)
                db.audit(con, "worker", item_id, "ig_published", mid)
                notify.send("인스타 게시 1건", "", path=f"/item/{item_id}")
            elif st in ("ERROR", "EXPIRED") or times.now() - times.parse(cp["container_at"]) > CONTAINER_TIMEOUT:
                _fail(con, cp, instagram.IGError("transient", f"인스타 처리 실패: {st}"))
            else:
                _set(con, item_id, next_try_at=times.iso(times.now() + POLL))
    except instagram.IGError as e:
        db.audit(con, "worker", item_id, f"ig_error_{e.kind}", str(e))
        _fail(con, cp, e)


def run_due(con, limit=5):
    rows = con.execute("SELECT * FROM crossposts WHERE platform='instagram' AND state IN ('ready','processing')"
                       " AND next_try_at<=? ORDER BY next_try_at LIMIT ?", (times.iso(times.now()), limit)).fetchall()
    for cp in rows:
        step(con, cp)
    return len(rows)


def retry(con, item_id):
    """실패·인증 막힘을 다시 ready 로(화면의 '인스타 다시 시도')."""
    return con.execute("UPDATE crossposts SET state='ready', attempts=0, error=NULL, container_id=NULL, next_try_at=?,"
                       " updated_at=? WHERE item_id=? AND state IN ('failed','blocked_auth')",
                       (times.iso(times.now()), times.iso(times.now()), item_id)).rowcount


def unblock_auth(con, channel):
    return con.execute("UPDATE crossposts SET state='ready', error=NULL, next_try_at=? WHERE channel=? AND state='blocked_auth'",
                       (times.iso(times.now()), channel)).rowcount


def get(con, item_id):
    return con.execute("SELECT * FROM crossposts WHERE item_id=? AND platform='instagram'", (item_id,)).fetchone()
