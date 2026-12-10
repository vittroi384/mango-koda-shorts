"""재고 줄: 승인 화면 [줄에 넣기] → 채널 간격(3·6·12·24시간)·시작 시각 격자에 자동 배치 → 공개 RELEASE_AHEAD 전에 업로드 작업으로.

줄에 있는 영상(state 'queued')은 허브에만 있다. 유튜브에 미리 예약 업로드하지 않는 이유: 간격을 바꿀 때마다
videos.update(50단위) 를 부르지 않고 허브 안에서 시각만 다시 매기면 되게. 공개 3시간 전에 'approved' + 업로드 작업이 되고,
그때부터는 지금까지의 예약 업로드와 같다(워커가 publishAt 으로 올림).

12-01 사용자: "스톡을 해놓고 6시간 버튼 누르면 6시간마다, 12시간 누르면 12시간마다".
"""
import datetime as dt
from zoneinfo import ZoneInfo

from . import crosspost, db, limits, notify, times

INTERVALS = (3, 6, 12, 24)
DEFAULT_INTERVAL = 12
RELEASE_AHEAD = dt.timedelta(hours=3)   # 공개 몇 시간 전에 업로드 작업으로 내보낼지(업로드·처리 여유)
FLOOR = dt.timedelta(hours=1)           # 다시 매길 때 가장 이른 칸: 지금 + 1시간
LOW_HOURS = 48                          # 재고가 이만큼(시간) 밑이면 알림
ET = ZoneInfo("America/New_York")


def interval(ch):
    return float(ch["interval_hours"] or DEFAULT_INTERVAL)


def anchor(ch):
    return ch["anchor_time"] or ch["default_time"] or "19:00"


def grid_from(ch, after):
    """after 이상인 격자 칸들(시작 시각 기준 interval 간격)을 차례로 내는 생성기."""
    step = dt.timedelta(hours=interval(ch))
    t = times.at_kst(times.kst(after).date() - dt.timedelta(days=1), anchor(ch))
    while t < after:
        t += step
    while True:
        yield t
        t += step


def queued(con, channel):
    return con.execute("SELECT * FROM items WHERE state='queued' AND channel=? ORDER BY queue_pos, ingested_at",
                       (channel,)).fetchall()


def reschedule(con, channel):
    """줄 영상들에 시각을 다시 매긴다: 지금+1시간 뒤 격자 칸부터, 줄 아닌 예약(손으로 정한 것)과 간격 안에 겹치는 칸은 건너뜀."""
    ch = con.execute("SELECT * FROM channels WHERE id=?", (channel,)).fetchone()
    rows = queued(con, channel)
    if not ch or not rows:
        return []
    gap = dt.timedelta(hours=interval(ch)) - dt.timedelta(minutes=1)
    taken = [t for c, t in limits._slots(con) if c == channel]          # _slots 는 queued 를 안 셈(아래 ACTIVE)
    out, slots = [], grid_from(ch, times.now() + FLOOR)
    for r in rows:
        t = next(slots)
        while any(abs(t - x) < gap for x in taken):
            t = next(slots)
        con.execute("UPDATE items SET publish_mode='schedule', publish_at_utc=? WHERE id=?", (times.iso(t), r["id"]))
        out.append((r["id"], t))
    return out


def add(con, item_id, channel, who):
    """대기 → 줄 맨 뒤. 호출하는 쪽이 제목·채널 등을 먼저 저장."""
    pos = con.execute("SELECT COALESCE(MAX(queue_pos), 0) + 1 FROM items WHERE channel=?", (channel,)).fetchone()[0]
    n = con.execute("UPDATE items SET state='queued', channel=?, queue_pos=?, decided_at=?, error=NULL WHERE id=? AND state='pending'",
                    (channel, pos, times.iso(times.now()), item_id)).rowcount
    if n == 1:
        reschedule(con, channel)
        db.kv_set(con, f"stock_used_{channel}", "1")
        db.audit(con, who, item_id, "queue", {"channel": channel})
    return n == 1


def remove(con, item_id, who):
    """줄에서 빼서 대기로(시각 지움)."""
    it = db.item(con, item_id)
    if not it or it["state"] != "queued":
        return False
    con.execute("UPDATE items SET state='pending', queue_pos=NULL, publish_at_utc=NULL WHERE id=?", (item_id,))
    crosspost.cancel(con, item_id)
    reschedule(con, it["channel"])
    db.audit(con, who, item_id, "unqueue")
    return True


def move(con, item_id, delta, who):
    """줄 안에서 앞(-1)·뒤(+1)로 한 칸."""
    it = db.item(con, item_id)
    if not it or it["state"] != "queued":
        return False
    rows = queued(con, it["channel"])
    ids = [r["id"] for r in rows]
    i = ids.index(item_id)
    j = i + delta
    if not 0 <= j < len(ids):
        return False
    ids[i], ids[j] = ids[j], ids[i]
    for k, x in enumerate(ids, 1):
        con.execute("UPDATE items SET queue_pos=? WHERE id=?", (k, x))
    reschedule(con, it["channel"])
    db.audit(con, who, item_id, "queue_move", {"delta": delta})
    return True


def set_rule(con, channel, hours, start, who):
    """간격·시작 시각 바꾸기 → 줄 다시 매기기."""
    if hours not in INTERVALS:
        raise ValueError("간격")
    h, m = map(int, start.split(":"))
    if not (0 <= h < 24 and 0 <= m < 60):
        raise ValueError("시각")
    con.execute("UPDATE channels SET interval_hours=?, anchor_time=? WHERE id=?", (hours, f"{h:02d}:{m:02d}", channel))
    reschedule(con, channel)
    db.audit(con, who, None, "stock_rule", {"channel": channel, "hours": hours, "start": f"{h:02d}:{m:02d}"})


def release_due(con):
    """공개 RELEASE_AHEAD 안으로 들어온 줄 영상 → 'approved' + 업로드 작업. 시각이 이미 지났으면(허브가 꺼져 있었음) 먼저 다시 매김."""
    now = times.now()
    out = []
    for ch in db.channels(con):
        rows = queued(con, ch["id"])
        if rows and any(times.parse(r["publish_at_utc"]) is None or times.parse(r["publish_at_utc"]) < now + limits.MIN_LEAD
                        for r in rows):
            reschedule(con, ch["id"])
            rows = queued(con, ch["id"])
        for r in rows:
            if times.parse(r["publish_at_utc"]) > now + RELEASE_AHEAD:
                break                                               # 줄은 시각 순이라 뒤는 볼 필요 없음
            con.execute("BEGIN IMMEDIATE")
            try:
                if con.execute("SELECT 1 FROM uploads WHERE sha256=?", (r["sha256"],)).fetchone():
                    con.execute("UPDATE items SET state='duplicate', queue_pos=NULL WHERE id=?", (r["id"],))
                    con.execute("COMMIT")
                    continue
                n = con.execute("UPDATE items SET state='approved', queue_pos=NULL WHERE id=? AND state='queued'",
                                (r["id"],)).rowcount
                if n == 1:
                    con.execute("INSERT OR IGNORE INTO upload_jobs(item_id, channel, next_try_at, bytes_total) VALUES(?,?,?,?)",
                                (r["id"], ch["id"], times.iso(now), r["bytes"] or 0))
                    db.audit(con, "worker", r["id"], "queue_release", {"at": r["publish_at_utc"]})
                    out.append(r["id"])
                con.execute("COMMIT")
            except Exception:
                con.execute("ROLLBACK")
                raise
    return out


def summary(con, ch):
    rows = queued(con, ch["id"])
    hrs = interval(ch)
    last = times.parse(rows[-1]["publish_at_utc"]) if rows else None
    covered = (last - times.now()).total_seconds() / 3600 + hrs if last else 0.0   # 마지막 영상 다음 칸까지
    return {"channel": ch, "rows": rows, "count": len(rows), "interval": hrs, "anchor": anchor(ch),
            "days": max(covered, 0) / 24, "last": last, "next": times.parse(rows[0]["publish_at_utc"]) if rows else None,
            "low": covered < LOW_HOURS}


def low_alert(con):
    """줄을 쓰는 채널의 재고가 LOW_HOURS 밑이면 하루 한 번 알림."""
    today = str(times.kst(times.now()).date())
    sent = []
    for ch in db.channels(con):
        if db.kv_get(con, f"stock_used_{ch['id']}") != "1":
            continue
        s = summary(con, ch)
        if s["low"] and db.kv_get(con, f"stock_low_{ch['id']}") != today:
            db.kv_set(con, f"stock_low_{ch['id']}", today)
            notify.send(f"{ch['title']} 재고 {s['count']}편 (약 {s['days']:.1f}일치)", "제작 페이지에서 더 만들기", path="/produce", priority=4)
            sent.append(ch["id"])
    return sent


def run_due(con):
    """워커가 30초마다."""
    released = release_due(con)
    low_alert(con)
    return released


def et_label(t):
    """미국 동부 시각(서머타임 반영) '12/1 05:00'. t 는 datetime 또는 DB 문자열."""
    t = times.parse(t) if isinstance(t, str) else t
    if not t:
        return ""
    e = t.astimezone(ET)
    return f"{e.month}/{e.day} {e:%H:%M}"
