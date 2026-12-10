"""하루 상한(채널당·전체, 0 = 제한 없음 — 12-01 사용자: 한도 빼기)과 같은 채널 간격, 예약 시각 검사, '다음 빈 시간' 제안.
하루는 한국 날짜 기준. 영상이 차지하는 시각 = 예약이면 publish_at, 바로 공개면 수락 시각."""
import datetime as dt

from . import db, times

ACTIVE = ("approved", "uploading", "uploaded", "scheduled", "blocked_auth")
MIN_LEAD = dt.timedelta(minutes=30)


def caps(con):
    return int(db.kv_get(con, "global_daily_cap", 0)), float(db.kv_get(con, "min_gap_hours", 6))


def _slots(con, exclude=None):
    rows = con.execute(
        f"SELECT id, channel, publish_mode, publish_at_utc, decided_at FROM items WHERE state IN ({','.join('?' * len(ACTIVE))})",
        ACTIVE).fetchall()
    out = []
    for r in rows:
        if r["id"] == exclude:
            continue
        t = times.parse(r["publish_at_utc"] if r["publish_mode"] == "schedule" and r["publish_at_utc"] else r["decided_at"])
        if t:
            out.append((r["channel"], t))
    return out


def problems(con, channel, t, exclude=None):
    """t(UTC)에 channel로 올리면 걸리는 규칙 목록. 빈 목록이면 통과."""
    return [msg for _, msg in problem_codes(con, channel, t, exclude)]


def problem_codes(con, channel, t, exclude=None):
    """problems 와 같고 (종류, 문장) 짝. 종류: cap(채널 상한) | gcap(전체 상한) | gap(같은 채널 간격). 달력이 씀."""
    ch = con.execute("SELECT * FROM channels WHERE id=?", (channel,)).fetchone()
    global_cap, gap_h = caps(con)
    day = times.kst(t).date()
    slots = _slots(con, exclude)
    same_day = [(c, x) for c, x in slots if times.kst(x).date() == day]
    out = []
    if ch and ch["daily_cap"] and sum(1 for c, _ in same_day if c == channel) >= ch["daily_cap"]:
        out.append(("cap", f"{ch['title']} 하루 상한 {ch['daily_cap']}편 도달 ({day.month}/{day.day})"))
    if global_cap and len(same_day) >= global_cap:
        out.append(("gcap", f"전체 하루 상한 {global_cap}편 도달 ({day.month}/{day.day})"))
    gap = dt.timedelta(hours=gap_h)
    near = [x for c, x in slots if c == channel and abs(x - t) < gap]
    if near:
        out.append(("gap", f"같은 채널 {gap_h:g}시간 간격 안 됨 ({times.fmt_kst(near[0])} 예약과 겹침)"))
    return out


def check_time(t, now=None):
    """예약 시각 자체 검사. 문제가 있으면 문장, 없으면 None."""
    now = now or times.now()
    if t < now + MIN_LEAD:
        return f"예약은 지금부터 30분 뒤({times.fmt_kst(now + MIN_LEAD)})보다 늦어야 함"
    if t > now + dt.timedelta(days=180):
        return "예약은 180일 안쪽이어야 함"
    return None


def suggest(con, channel, desired, exclude=None, days=21):
    """규칙에 맞는 가장 이른 시각. 후보: 원하는 시각, 겹친 예약 + 간격, 날마다 채널 기본 시각."""
    now = times.now()
    floor = now + MIN_LEAD + dt.timedelta(minutes=1)
    ch = con.execute("SELECT * FROM channels WHERE id=?", (channel,)).fetchone()
    _, gap_h = caps(con)
    cands = {max(desired, floor)}
    for c, x in _slots(con, exclude):
        if c == channel:
            cands.add(x + dt.timedelta(hours=gap_h))
    start = times.kst(max(desired, now)).date()
    for i in range(days):
        cands.add(times.at_kst(start + dt.timedelta(days=i), ch["default_time"] if ch else "19:00"))
    low = max(desired, floor)
    for t in sorted(c for c in cands if c >= low):
        if not problems(con, channel, t, exclude):
            return t
    return None
