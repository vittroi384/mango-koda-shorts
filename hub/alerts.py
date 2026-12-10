"""서버 쪽 알림 두 개(12-01): PC 꺼짐 + 재고 부족, 주간 성과 요약. 워커가 30초마다 부르지만 각각 하루·한 주에 한 번만 보냄.

1. PC 소식이 PC_SILENT 넘게 없는데(출근 때 안 켜 둠 등) 줄을 쓰는 채널 재고가 이틀치 밑 → 하루 한 번 알림
2. 월요일 한국 9시 뒤 한 번: 지난 7일 올린 편 수, 조회수 1등·꼴등, 채널 구독자 변화
"""
import datetime as dt
import json

from . import config, db, notify, produce, stock, times

PC_SILENT = dt.timedelta(hours=12)


def pc_offline(con, now=None):
    now = now or times.now()
    today = str(times.kst(now).date())
    if db.kv_get(con, "pc_offline_alert_day") == today:
        return False
    st = produce.status()
    last = st.get("at_dt") if st else None
    if last and now - last < PC_SILENT:
        return False
    low = [s for ch in db.channels(con) if db.kv_get(con, f"stock_used_{ch['id']}") == "1"
           for s in [stock.summary(con, ch)] if s["low"]]
    if not low:
        return False
    since = f"{int((now - last).total_seconds() // 3600)}시간째 소식 없음" if last else "연결 기록 없음"
    left = ", ".join(f"{s['channel']['title']} {s['count']}편(약 {s['days']:.1f}일치)" for s in low)
    notify.send("PC가 꺼져 있는데 재고가 줄고 있음", f"PC {since} · 재고 {left}", path="/produce", priority=4)
    db.kv_set(con, "pc_offline_alert_day", today)
    return True


def _views(r):
    return r["v72"] if r["v72"] is not None else r["v24"]


def weekly(con, now=None):
    now = now or times.now()
    k = times.kst(now)
    week = f"{k.isocalendar()[0]}-W{k.isocalendar()[1]:02d}"
    if k.weekday() != 0 or k.hour < 9 or db.kv_get(con, "weekly_report_week") == week:
        return None
    since = times.iso(now - dt.timedelta(days=7))
    rows = con.execute(
        "SELECT i.id, i.title, i.channel,"
        " (SELECT views FROM video_stats v WHERE v.item_id=i.id AND v.stage='24h' AND v.status='ok') AS v24,"
        " (SELECT views FROM video_stats v WHERE v.item_id=i.id AND v.stage='72h' AND v.status='ok') AS v72"
        " FROM items i WHERE i.state IN ('uploaded','scheduled') AND COALESCE(i.publish_at_utc, i.uploaded_at) >= ?"
        " AND COALESCE(i.publish_at_utc, i.uploaded_at) <= ?", (since, times.iso(now))).fetchall()
    seen = sorted([r for r in rows if _views(r) is not None], key=_views, reverse=True)
    lines = [f"올린 편 {len(rows)}개"]
    if seen:
        lines.append(f"1등 {seen[0]['title']} ({_views(seen[0]):,})")
        if len(seen) > 1:
            lines.append(f"꼴등 {seen[-1]['title']} ({_views(seen[-1]):,})")
    f = config.get().feedback / "channel.json"
    if f.exists():
        try:
            chans = json.loads(f.read_text(encoding="utf-8")).get("channels", {})
        except ValueError:
            chans = {}
        for cid, c in chans.items():
            if "subs" not in c:
                continue
            prev = db.kv_get(con, f"subs_week_{cid}")
            diff = f" ({c['subs'] - int(prev):+,})" if prev is not None else ""
            lines.append(f"{cid} 구독자 {c['subs']:,}{diff}")
            db.kv_set(con, f"subs_week_{cid}", c["subs"])
    notify.send("지난주 성과", " · ".join(lines), path="/")
    db.kv_set(con, "weekly_report_week", week)
    return lines


def run_due(con):
    pc_offline(con)
    weekly(con)
