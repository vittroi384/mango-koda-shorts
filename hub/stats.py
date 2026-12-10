"""올린 뒤 성과: 공개 뒤 24시간·72시간에 조회수·좋아요·댓글을 가져와 둔다 (워커가 매 바퀴 부름).

- 기준 시각은 '공개 시각': 바로 공개면 올린 시각, 예약이면 publishAt (비공개 동안은 숫자가 0이라서).
- videos.list(part=statistics)를 채널마다 영상 50개씩 묶어 1번(1단위)씩 부른다.
- 토큰에 youtube.readonly 범위가 없으면 status='no_scope' 로 남기고 화면에 '통계 권한 없음'.
- 실패·권한 없음은 min(6시간, 첫 단계 시간)마다 다시 시도, 공개 뒤 30일이 지나면 그만.
"""
import datetime as dt

from . import config, db, times, uploader

STAGES = ("24h", "72h")
BATCH = 50
GIVE_UP = dt.timedelta(days=30)


def base_time(it):
    up = times.parse(it["uploaded_at"])
    if it["publish_mode"] == "schedule" and it["publish_at_utc"]:
        return max(up, times.parse(it["publish_at_utc"])) if up else times.parse(it["publish_at_utc"])
    return up


def due(con, now=None):
    """[(item row, stage, 단계 번호)] 지금 가져올 것."""
    s = config.get()
    now = now or times.now()
    retry = dt.timedelta(hours=min(6, s.stats_hours[0]))
    have = {(r["item_id"], r["stage"]): r for r in con.execute("SELECT * FROM video_stats")}
    out = []
    for it in con.execute("SELECT * FROM items WHERE state IN ('uploaded','scheduled') AND youtube_video_id IS NOT NULL"):
        base = base_time(it)
        if not base or now > base + GIVE_UP:
            continue
        for i, (stage, h) in enumerate(zip(STAGES, s.stats_hours)):
            if now < base + dt.timedelta(hours=h):
                continue
            r = have.get((it["id"], stage))
            if r is None or (r["status"] != "ok" and times.parse(r["fetched_at"]) <= now - retry):
                out.append((it, stage, i))
    return out


def _put(con, item_id, stage, status, nums=None, detail=None):
    nums = nums or {}
    con.execute("INSERT INTO video_stats(item_id,stage,status,views,likes,comments,fetched_at,detail) VALUES(?,?,?,?,?,?,?,?)"
                " ON CONFLICT(item_id,stage) DO UPDATE SET status=excluded.status, views=excluded.views,"
                " likes=excluded.likes, comments=excluded.comments, fetched_at=excluded.fetched_at, detail=excluded.detail",
                (item_id, stage, status, nums.get("views"), nums.get("likes"), nums.get("comments"),
                 times.iso(times.now()), detail))


def run_due(con):
    """가져올 것이 있으면 가져와 저장. 가져온 (영상, 단계) 수를 돌려준다."""
    s = config.get()
    todo = due(con)
    by_ch = {}
    for it, stage, i in todo:
        by_ch.setdefault(it["channel"], []).append((it, stage, i))
    n = 0
    for channel, rows in by_ch.items():
        up = uploader.for_channel(channel, s)
        ids = list(dict.fromkeys(it["youtube_video_id"] for it, _, _ in rows))
        stage_of = {it["youtube_video_id"]: i for it, _, i in rows}
        got, err = {}, None
        for k in range(0, len(ids), BATCH):
            try:
                got.update(up.video_stats(channel, ids[k:k + BATCH], stage_of))
            except uploader.UploadError as e:
                err = e
                break
        for it, stage, _ in rows:
            vid = it["youtube_video_id"]
            if vid in got:
                _put(con, it["id"], stage, "ok", got[vid])
                n += 1
            elif err is not None:
                _put(con, it["id"], stage, "no_scope" if err.kind == "no_scope" else "error", detail=str(err))
            else:  # 응답에 없음: 지워졌거나 아직 처리 전
                _put(con, it["id"], stage, "missing", detail="응답에 영상 없음")
        if err is not None:
            print(f"[stats] {channel}: {err.kind} — {err}")
    if n:
        print(f"[stats] {n}건 저장")
    return n


def for_items(con, item_ids):
    """item_id → {'24h': row, '72h': row, 'no_scope': bool}."""
    out = {}
    if not item_ids:
        return out
    q = ",".join("?" * len(item_ids))
    for r in con.execute(f"SELECT * FROM video_stats WHERE item_id IN ({q})", list(item_ids)):
        d = out.setdefault(r["item_id"], {"no_scope": False})
        d[r["stage"]] = r
        if r["status"] == "no_scope":
            d["no_scope"] = True
    return out


def next_times(it):
    """화면용: 단계마다 가져올 시각(UTC)."""
    base = base_time(it)
    return {st: base + dt.timedelta(hours=h) for st, h in zip(STAGES, config.get().stats_hours)} if base else {}


def channel_summary(con):
    """채널마다: 편 수, 24h·72h 평균 조회수, 최고 편(가장 최근 숫자 기준)."""
    rows = con.execute("SELECT i.id, i.title, i.channel, v.stage, v.views FROM video_stats v JOIN items i ON i.id=v.item_id"
                       " WHERE v.status='ok'").fetchall()
    per = {}
    for r in rows:
        c = per.setdefault(r["channel"], {"v": {st: [] for st in STAGES}, "last": {}})
        c["v"][r["stage"]].append(r["views"] or 0)
        prev = c["last"].get(r["id"])
        if prev is None or STAGES.index(r["stage"]) > prev[0]:
            c["last"][r["id"]] = (STAGES.index(r["stage"]), r["views"] or 0, r["title"])
    out = {}
    for ch in db.channels(con):
        c = per.get(ch["id"])
        if not c:
            out[ch["id"]] = None
            continue
        best_id, best = max(c["last"].items(), key=lambda kv: kv[1][1])
        out[ch["id"]] = {
            "n": len(c["last"]),
            "avg": {st: (round(sum(v) / len(v)) if v else None, len(v)) for st, v in c["v"].items()},
            "best": {"id": best_id, "title": best[2], "views": best[1], "stage": STAGES[best[0]]},
        }
    return out


def export(con):
    """대본 되먹이기용: 올라간 편의 24h·72h 조회수 → <데이터>/feedback/performance.json (writer.py 가 읽음, 12-01)."""
    import json
    rows = con.execute("SELECT i.id, i.slug, i.title, i.summary, i.publish_at_utc, i.uploaded_at, v.stage, v.views, v.likes, v.comments"
                       " FROM video_stats v JOIN items i ON i.id=v.item_id WHERE v.status='ok'").fetchall()
    per = {}
    for r in rows:
        d = per.setdefault(r["id"], {"id": r["id"], "slug": r["slug"] or "", "title": r["title"] or "", "summary": r["summary"] or "",
                                    "published": r["publish_at_utc"] or r["uploaded_at"]})
        d[f"views_{r['stage']}"] = r["views"]
        d[f"likes_{r['stage']}"] = r["likes"]
        d[f"comments_{r['stage']}"] = r["comments"]
    s = config.get()
    s.feedback.mkdir(parents=True, exist_ok=True)
    out = s.feedback / "performance.json"
    tmp = out.with_suffix(".json.tmp")
    tmp.write_text(json.dumps({"exported_at": times.iso(times.now()), "items": list(per.values())}, ensure_ascii=False, indent=1),
                   encoding="utf-8")
    tmp.replace(out)
    return out, len(per)


def export_audience(con):
    """채널마다 구독자 수·비구독 시청 비율 → feedback/channel.json (PC 의 build.py 가 엔딩 구독 카드에 씀). 하루 한 번."""
    import json

    today = str(times.kst(times.now()).date())
    if db.kv_get(con, "audience_day") == today:
        return None
    s = config.get()
    out = {}
    for ch in db.channels(con):
        try:
            out[ch["id"]] = uploader.for_channel(ch["id"], s).audience(ch["id"])
        except Exception as e:                            # 권한 없음·네트워크 → 그 채널만 빼고
            out[ch["id"]] = {"error": str(e)[:200]}
    s.feedback.mkdir(parents=True, exist_ok=True)
    f = s.feedback / "channel.json"
    tmp = f.with_suffix(".json.tmp")
    tmp.write_text(json.dumps({"at": times.iso(times.now()), "channels": out}, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(f)
    db.kv_set(con, "audience_day", today)
    return out
