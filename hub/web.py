"""승인 웹 (FastAPI + Jinja2). 127.0.0.1 에만 묶는다.

    python -m hub.web            (HUB_DEV=1 이면 127.0.0.1 요청 로그인 생략)
"""
import datetime as dt
import json
import shutil
import sqlite3
import threading
from urllib.parse import quote

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import auth, bundle, cal, config, crosspost, cuts, db, feedback, instagram, limits, produce, similar, stats, stock, times, uploader, worker

HERE = config.HUB_DIR
templates = Jinja2Templates(directory=str(HERE / "templates"))

STATE_LABEL = {"pending": "대기", "approved": "올릴 차례", "uploading": "올리는 중", "uploaded": "올라감",
               "scheduled": "예약됨", "failed": "실패", "blocked_auth": "인증 필요", "rejected": "거절",
               "duplicate": "중복", "redo": "다시 뽑기", "queued": "줄 대기"}
TABS = [("pending", "대기", ("pending", "duplicate")), ("scheduled", "예약됨", ("scheduled",)),
        ("uploaded", "올라감", ("uploaded",)), ("failed", "실패", ("failed", "blocked_auth")),
        ("rejected", "거절", ("rejected",)), ("redo", "다시 뽑기", ("redo",))]
IN_FLIGHT = ("approved", "uploading")
# 아래 메뉴 5개: (키, 이 메뉴로 치는 경로들)
NAV = [("review", ("/review", "/item/")), ("schedule", ("/schedule", "/stock", "/calendar")),
       ("history", ("/archive", "/bundles")), ("settings", ("/settings",)), ("home", ("/", "/produce"))]
OLD_TAB = {"pending": "/review", "scheduled": "/schedule", "uploaded": "/archive?f=uploaded",
           "failed": "/archive?f=failed", "rejected": "/archive?f=rejected", "redo": "/archive?f=redo"}
EDITABLE = ("pending", "failed", "blocked_auth")
MEDIA = {"preview.mp4": "video/mp4", "thumb.jpg": "image/jpeg", "source.mp4": "video/mp4"}
CSP = ("default-src 'self'; img-src 'self' data:; media-src 'self'; style-src 'self'; script-src 'self'; "
       "object-src 'none'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'")

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/static", StaticFiles(directory=str(HERE / "static")), name="static")


_local = threading.local()


def con():
    """스레드마다 연결 하나 (sqlite 연결은 스레드끼리 나눠 쓰면 안 됨)."""
    c = getattr(_local, "con", None)
    if c is None or getattr(_local, "db_path", None) != config.get().db_path:
        c = _local.con = db.init()
        _local.db_path = config.get().db_path
    return c


@app.middleware("http")
async def guard(request: Request, call_next):
    s = config.get()
    public = request.url.path == "/health" or request.url.path.startswith("/pub/")  # /pub 은 서명으로 따로 검사
    if not public:
        try:
            request.state.user = auth.who(request)
        except auth.Denied as e:
            return PlainTextResponse(f"403 접근 거부: {e}", status_code=403)
    resp = await call_next(request)
    resp.headers["Content-Security-Policy"] = CSP
    if request.url.path.startswith("/static/"):          # 브라우저가 예전 css·js 를 쓰지 않게: 매번 서버에 확인(304 가능)
        resp.headers["Cache-Control"] = "no-cache"
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["Referrer-Policy"] = "same-origin"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    if not public and not request.cookies.get(auth.COOKIE):
        resp.set_cookie(auth.COOKIE, request.state.sid, httponly=True, samesite="lax", secure=not s.dev, max_age=86400)
    return resp


@app.middleware("http")
async def session(request: Request, call_next):  # guard 보다 먼저 돈다(나중에 등록한 것이 바깥)
    request.state.sid = request.cookies.get(auth.COOKIE) or auth.new_sid()
    return await call_next(request)


# ───────────── 화면 공통 ─────────────
def ch_state(ch):
    s = config.get()
    if ch["status"] == "dead":
        return "dead", "다시 인증"
    mode = uploader.for_channel(ch["id"], s).mode
    last = times.parse(ch["last_refresh_ok_at"])
    if mode == "fake":  # 토큰 없음·가짜 업로더: 초록으로 보이면 안 됨
        return "fake", "가짜"
    if not last:
        return "warn", "미점검"
    age = times.now() - last
    if age <= dt.timedelta(hours=24):
        return "ok", "정상"
    return "warn", f"{int(age.total_seconds() // 3600)}시간 전 확인"


def today_count(c):
    today = times.kst(times.now()).date()
    return sum(1 for _, t in limits._slots(c) if times.kst(t).date() == today)


def top_status(c):
    """오른쪽 위 상태: PC 제작(쉬는 중·요청 대기·만드는 중), 가장 가까운 다음 공개."""
    st, req = produce.status(), produce.current()
    busy = produce.busy(st)
    waiting = bool(req and not req.get("cancel") and (not st or st.get("request_id") != req.get("id")))
    nxt = None
    for r in c.execute("SELECT id, title, channel, state, publish_mode, publish_at_utc FROM items"
                       " WHERE state IN ('queued','approved','uploading','scheduled') AND publish_at_utc IS NOT NULL"
                       " AND publish_at_utc > ? ORDER BY publish_at_utc LIMIT 1", (times.iso(times.now()),)).fetchall():
        nxt = r
    return {"pc": st, "req": req, "busy": busy, "waiting": waiting and not busy, "next": nxt}


def ctx(request, **kw):
    c = con()
    chans = db.channels(c)
    counts = {k: c.execute(f"SELECT COUNT(*) FROM items WHERE state IN ({','.join('?' * len(st))})", st).fetchone()[0]
              for k, _, st in TABS}
    path = request.url.path
    section = next((k for k, pre in NAV if any(path == x or (x != "/" and path.startswith(x)) for x in pre)), "home")
    base = dict(request=request, user=request.state.user, csrf=auth.csrf_token(request.state.sid), section=section,
                chans=chans, ch_state={ch["id"]: ch_state(ch) for ch in chans}, ch_by_id={ch["id"]: ch for ch in chans},
                today=today_count(c), cap=limits.caps(c)[0], counts=counts, tabs=TABS, label=STATE_LABEL,
                fmt=times.fmt_kst, dev=config.get().dev, flash=request.query_params.get("m"), topst=top_status(c))
    base.update(kw)
    return base


def render(request, name, status=200, **kw):
    return templates.TemplateResponse(request, name, ctx(request, **kw), status_code=status)


def mmss(sec):
    sec = int(round(sec or 0))
    return f"{sec // 60}:{sec % 60:02d}"


def num(x):
    return f"{x:,}" if isinstance(x, (int, float)) else "-"


templates.env.globals.update(mmss=mmss, quote=quote, num=num)
# 브라우저가 예전 app.css·app.js 를 붙잡고 있으면 새 화면이 깨져 보임(12-02) → 파일이 바뀌면 주소가 바뀌게
# static 안 모든 css·js 중 가장 최근 수정 시각(파일을 더해도 따로 손댈 필요 없음)
templates.env.globals["static_v"] = lambda: str(int(max(f.stat().st_mtime for f in (HERE / "static").iterdir()
                                                         if f.suffix in (".css", ".js"))))


def back(item_id, msg=None):
    return RedirectResponse(f"/item/{quote(item_id)}" + (f"?m={msg}" if msg else ""), status_code=303)


async def posted(request):
    form = dict(await request.form())
    auth.check_csrf(request, form)
    return form


@app.exception_handler(auth.Denied)
async def denied(request, exc):
    return PlainTextResponse(f"403 거부: {exc}", status_code=403)


# ───────────── 1. 대기 목록 ─────────────
@app.get("/health")
def health():
    return PlainTextResponse("ok")


def with_m(url, request):
    m = request.query_params.get("m")
    return url + (("&" if "?" in url else "?") + "m=" + quote(m) if m else "")


def review_rows(c):
    """검수 줄: 대기·중복, 목록과 같은 순서."""
    return c.execute("SELECT * FROM items WHERE state IN ('pending','duplicate') ORDER BY ingested_at DESC").fetchall()


def in_flight(c):
    return c.execute("SELECT i.*, j.bytes_sent, j.bytes_total FROM items i LEFT JOIN upload_jobs j ON j.item_id=i.id"
                     " WHERE i.state IN ('approved','uploading') ORDER BY i.decided_at").fetchall()


def upcoming(c, ch):
    """한 채널의 다가올 공개: 줄(queued) + 올릴 차례·올리는 중·예약됨·인증 필요. 시각 순, 한국 날짜로 묶음."""
    s = stock.summary(c, ch)
    kd = times.kst(times.now()).date()
    today0 = times.at_kst(kd, "00:00")
    rows = []
    for r in c.execute("SELECT * FROM items WHERE channel=? AND state IN ('approved','uploading','scheduled','blocked_auth')",
                       (ch["id"],)).fetchall():
        t = times.parse(r["publish_at_utc"] if r["publish_mode"] == "schedule" and r["publish_at_utc"] else r["decided_at"])
        if r["state"] == "scheduled" and (not t or t < today0):
            continue                                      # 지난 예약은 기록에서 봄
        rows.append({"it": r, "t": t, "queued": False})
    n = len(s["rows"])
    rows += [{"it": r, "t": times.parse(r["publish_at_utc"]), "queued": True, "first": i == 0, "last": i == n - 1}
             for i, r in enumerate(s["rows"])]
    far = times.now() + dt.timedelta(days=3650)
    rows.sort(key=lambda x: x["t"] or far)
    days = []
    for x in rows:
        d = times.kst(x["t"]).date() if x["t"] else None
        if not days or days[-1]["date"] != d:
            days.append({"date": d, "label": f"{d.month}/{d.day}" if d else "시각 미정",
                         "wd": cal.WEEKDAY[d.weekday()] if d else "", "today": d == kd,
                         "tomorrow": bool(d) and d == kd + dt.timedelta(days=1), "rows": []})
        days[-1]["rows"].append(x)
    return {"ch": ch, "s": s, "days": days, "n": len(rows), "next": rows[0] if rows else None}


def home_warnings(c, s):
    """홈 '확인할 것': 쿼터 멈춤, 토큰, 실패한 업로드, 재고 부족, 인스타 인증."""
    out = []
    paused = db.kv_get(c, "quota_paused_until")
    if paused and times.parse(paused) > times.now():
        out.append({"tone": "bad", "h": "쿼터 초과로 업로드 멈춤", "t": f"{times.fmt_kst(paused)}에 다시 시작"})
    for ch in db.channels(c):
        k, lab = ch_state(ch)
        if k == "dead":
            out.append({"tone": "bad", "h": f"{ch['title']} 토큰 만료", "t": "다시 인증해야 올라감", "href": "/settings", "go": "설정"})
        elif k == "warn":
            out.append({"tone": "warn", "h": f"{ch['title']} 토큰 확인 필요", "t": lab, "href": "/settings", "go": "설정"})
    nf = c.execute("SELECT COUNT(*) FROM items WHERE state IN ('failed','blocked_auth')").fetchone()[0]
    if nf:
        out.append({"tone": "bad", "h": f"업로드 실패 {nf}편", "t": "열어서 다시 시도", "href": "/archive?f=failed", "go": "보기"})
    for ch in db.channels(c):
        st = stock.summary(c, ch)
        if st["low"] and db.kv_get(c, f"stock_used_{ch['id']}") == "1":
            out.append({"tone": "warn", "h": f"{ch['title']} 재고 {st['count']}편" if st["count"] else f"{ch['title']} 줄 비었음",
                        "t": f"약 {st['days']:.1f}일치 남음" if st["count"] else "곧 올릴 영상이 없음. 만들거나 검수에서 줄에 넣기",
                        "href": "#make", "go": "만들기"})
    for cid, g in ig_info(s, c).items():
        if g.get("blocked"):
            out.append({"tone": "bad", "h": f"인스타 인증 막힘 {g['blocked']}건", "t": "토큰을 다시 넣은 뒤 다시 시작",
                        "href": "/settings", "go": "설정"})
        exp = times.parse(g.get("expires_at")) if g.get("expires_at") else None
        if exp and exp - times.now() < dt.timedelta(days=7):
            out.append({"tone": "warn", "h": "인스타 토큰 곧 만료", "t": f"{times.fmt_kst(exp)} 만료", "href": "/settings", "go": "설정"})
    return out


@app.get("/", response_class=HTMLResponse)
def index(request: Request, tab: str = ""):
    if tab:                                                   # 예전 탭 주소
        return RedirectResponse(with_m(OLD_TAB.get(tab, "/review"), request), status_code=303)
    c = con()
    s = config.get()
    rows = review_rows(c)
    head = rows[:3]
    st = produce.status()
    return render(request, "home.html", rows=head, n_review=len(rows),
                  sims={it["id"]: similar.top(c, it, 1) for it in head if it["state"] == "pending"},
                  warn_pct=similar.warn_pct(c), flight=in_flight(c), lanes=[upcoming(c, ch) for ch in db.channels(c)],
                  warns=home_warnings(c, s), perf=stats.channel_summary(c), pc=st, req=produce.current(),
                  busy=produce.busy(st), max_n=produce.MAX_N,
                  fake=any(uploader.for_channel(ch["id"], s).mode == "fake" for ch in db.channels(c)))


@app.get("/review", response_class=HTMLResponse)
def review(request: Request):
    c = con()
    rows = review_rows(c)
    return render(request, "review.html", rows=rows, flight=in_flight(c),
                  sims={it["id"]: similar.top(c, it, 1) for it in rows if it["state"] == "pending"}, warn_pct=similar.warn_pct(c))


@app.get("/review/done", response_class=HTMLResponse)
def review_done(request: Request):
    """연속 검수를 다 끝낸 뒤: 오늘 처리한 것 + 채널별 다음 공개 + (대기가 비었으면) 만들기."""
    c = con()
    since = times.iso(times.at_kst(times.kst(times.now()).date(), "00:00"))
    done = {a: n for a, n in c.execute("SELECT action, COUNT(DISTINCT item_id) FROM audit WHERE at>=? AND action IN"
                                       " ('accept','queue','reject','redo') GROUP BY action", (since,)).fetchall()}
    st = produce.status()
    return render(request, "done.html", done=done, n_review=len(review_rows(c)), lanes=[upcoming(c, ch) for ch in db.channels(c)],
                  pc=st, busy=produce.busy(st), req=produce.current())


@app.get("/review/next")
def review_next(request: Request, after: str = ""):
    """연속 검수: 방금 본 영상 다음(목록 순서) 대기 영상으로. 없으면 검수 목록."""
    c = con()
    rows = [r for r in review_rows(c) if r["id"] != after]
    cur = db.item(c, after) if after else None
    older = [r for r in rows if cur and (r["ingested_at"] or "") < (cur["ingested_at"] or "")]
    nxt = (older or rows or [None])[0]
    m = request.query_params.get("m", "")
    if not nxt:
        return RedirectResponse(f"/review/done?m={quote(m or 'done')}{'&last=' + quote(after) if after else ''}", status_code=303)
    q = ([f"m={quote(m)}"] if m else []) + ([f"last={quote(after)}"] if after and m else [])
    return RedirectResponse(f"/item/{quote(nxt['id'])}" + ("?" + "&".join(q) if q else ""), status_code=303)


# ───────────── 2·3. 영상 확인·수정, 진행·결과 ─────────────
def quick_times(c, item):
    now = times.now()
    floor = now + limits.MIN_LEAD
    kd = times.kst(now).date()
    tonight = times.at_kst(kd, "19:00")
    tomorrow = times.at_kst(kd + dt.timedelta(days=1), "08:00")
    per_ch = {}
    for ch in db.channels(c):
        t = times.at_kst(kd, ch["default_time"])
        if t < floor:
            t += dt.timedelta(days=1)
        per_ch[ch["id"]] = times.to_kst_local(t)
    return {"tonight": times.to_kst_local(tonight) if tonight >= floor else "",
            "tomorrow": times.to_kst_local(tomorrow), "per_channel": per_ch}


def _names(text, vocab):
    t = (text or "").lower()
    return {n for n in vocab if n and n in t}


def auto_rules(c):
    """설정 화면에서 정하는 '캐릭터 조합 → 채널' 규칙. kv auto_channel_rules = [{"cast": [...], "channel": "ch1"}]"""
    try:
        rows = json.loads(db.kv_get(c, "auto_channel_rules") or "[]")
    except (ValueError, TypeError):
        return []
    return [{"cast": sorted({str(x).strip().lower() for x in r.get("cast", []) if str(x).strip()}), "channel": r.get("channel")}
            for r in rows if isinstance(r, dict)]


def auto_channel(c, it):
    """채널 자동 선택(화면 기본값만, 저장은 사용자가 누를 때).
    1) 이미 정해진 채널(메타 channel_hint·임시 저장) 2) 출연(cast)과 채널 이름·소개·기본 설명·태그를 맞춰 봄:
       출연이 많이 겹치는 채널, 같으면 출연에 없는 캐릭터가 적은 채널 3) 마지막으로 올린(수락·줄) 채널 4) 첫 채널."""
    chans = db.channels(c)
    ids = {ch["id"] for ch in chans}
    if it["channel"] in ids:
        return it["channel"], "저장된 채널"
    cast = {x.strip().lower() for x in json.loads(it["cast_json"] or "[]") if isinstance(x, str) and x.strip()}
    rules = [r for r in auto_rules(c) if r["channel"] in ids and r["cast"]]
    exact = [r for r in rules if set(r["cast"]) == cast]
    part = sorted((r for r in rules if set(r["cast"]) <= cast), key=lambda r: -len(r["cast"]))
    for r in exact + part:                                  # 설정의 '캐릭터 조합 → 채널' 규칙이 먼저
        return r["channel"], "규칙: " + "+".join(r["cast"]) + (" (정확히)" if r in exact else " 포함")
    if cast:
        vocab = set(cast) | {"mango", "koda"}
        for r in c.execute("SELECT cast_json FROM items WHERE cast_json IS NOT NULL AND cast_json != '[]'").fetchall():
            try:
                vocab |= {x.strip().lower() for x in json.loads(r["cast_json"]) if isinstance(x, str)}
            except ValueError:
                pass
        best = None
        for ch in chans:
            names = _names(" ".join(str(ch[k] or "") for k in ("title", "pitch", "default_desc", "default_tags")), vocab)
            score = (len(names & cast), -len(names - cast))
            if score[0] and (best is None or score > best[0]):
                best = (score, ch["id"])
        if best:
            return best[1], "출연 " + ", ".join(sorted(cast)) + " 기준"
    row = c.execute("SELECT channel FROM items WHERE channel IS NOT NULL AND decided_at IS NOT NULL"
                    " AND state NOT IN ('rejected','redo','pending','duplicate') ORDER BY decided_at DESC LIMIT 1").fetchone()
    if row and row["channel"] in ids:
        return row["channel"], "마지막에 쓴 채널"
    return (chans[0]["id"], "첫 채널") if chans else ("", "")


def next_queue_slot(c, ch):
    """[줄에 넣기]를 누르면 받을 시각 미리 계산(stock.reschedule 과 같은 규칙, 읽기만)."""
    gap = dt.timedelta(hours=stock.interval(ch)) - dt.timedelta(minutes=1)
    taken = [t for cid, t in limits._slots(c) if cid == ch["id"]]
    slots = stock.grid_from(ch, times.now() + stock.FLOOR)
    t = None
    for _ in range(len(stock.queued(c, ch["id"])) + 1):
        t = next(slots)
        while any(abs(t - x) < gap for x in taken):
            t = next(slots)
    return t


def item_page(request, item_id, errors=None, form=None, suggestion=None, status=200):
    c = con()
    it = db.item(c, item_id)
    if not it:
        return render(request, "message.html", status=404, title="없는 영상", text="이 영상을 찾을 수 없음.")
    jb = db.job(c, item_id)
    f = dict(channel=it["channel"] or "", title=it["title"] or "", description=it["description"] or "",
             tags=", ".join(json.loads(it["tags_json"] or "[]")), mode=it["publish_mode"] or "schedule",
             pinned_comment=it["pinned_comment"] or "",
             publish_at=times.to_kst_local(times.parse(it["publish_at_utc"])))
    auto = None
    quick = quick_times(c, it)
    if not form and it["state"] in EDITABLE:              # 화면 기본값 채우기 → 보통은 버튼 하나로 끝
        cid, why = auto_channel(c, it)
        if cid and not f["channel"]:
            f["channel"], auto = cid, why
        ch = c.execute("SELECT * FROM channels WHERE id=?", (f["channel"],)).fetchone() if f["channel"] else None
        if ch:
            f["description"] = f["description"] or ch["default_desc"] or ""
            f["tags"] = f["tags"] or ch["default_tags"] or ""
        if not f["publish_at"] and f["channel"]:
            f["publish_at"] = quick["per_channel"].get(f["channel"], "")
    if form:
        f.update({k: form.get(k, f[k]) for k in f})
        f["near_ok"] = form.get("near_ok")
    picked = None
    if not form and it["state"] in EDITABLE and request.query_params.get("pick_ch"):  # 달력에서 고른 칸
        pch, pat = request.query_params.get("pick_ch"), request.query_params.get("pick_at", "")
        try:
            t = times.parse_kst_local(pat)
            if pch in {ch["id"] for ch in db.channels(c)}:
                f.update(channel=pch, mode="schedule", publish_at=times.to_kst_local(t))
                picked = t
        except ValueError:
            pass
    pct = int(100 * jb["bytes_sent"] / jb["bytes_total"]) if jb and jb["bytes_total"] else 0
    nonce = auth.new_nonce(c, item_id)
    ids = [r["id"] for r in review_rows(c)]
    pos = ids.index(item_id) if item_id in ids else None
    nav = {"n": len(ids), "pos": pos, "prev": ids[pos - 1] if pos else None,
           "next": ids[pos + 1] if pos is not None and pos + 1 < len(ids) else (ids[0] if pos is None and ids else None)}
    last = request.query_params.get("last")
    is_pending = it["state"] == "pending"
    return render(request, "item.html", status=status, it=it, jb=jb, f=f, errors=errors or [], pct=pct,
                  nonce=nonce, suggestion=suggestion, quick=quick, editable=it["state"] in EDITABLE, auto=auto,
                  qslot={ch["id"]: times.fmt_kst(next_queue_slot(c, ch)) for ch in db.channels(c)} if is_pending else {},
                  ch_json=json.dumps({ch["id"]: {"title": ch["title"], "desc": ch["default_desc"] or "",
                                                 "tags": ch["default_tags"] or ""} for ch in db.channels(c)},
                                     ensure_ascii=False),
                  picked=picked, reasons=feedback.REASONS,
                  sim=similar.top(c, it) if is_pending else [], warn_pct=similar.warn_pct(c),
                  cut_list=cuts.for_item(it), redo_nonce=auth.new_nonce(c, item_id) if is_pending else None,
                  redo=json.loads(it["redo_json"]) if it["redo_json"] else None,
                  rejection=feedback.latest(c, {item_id}).get(item_id),
                  st=stats.for_items(c, [item_id]).get(item_id, {}), st_next=stats.next_times(it),
                  st_hours=config.get().stats_hours, ig=crosspost.get(c, item_id), ig_label=crosspost.LABEL,
                  ch_cfg={ch["id"]: config.get().channel_cfg(ch["id"]) for ch in db.channels(c)},
                  in_bundle=bundle.bundled_in(c, item_id), nav=nav, last=db.item(c, last) if last else None)


@app.get("/item/{item_id}", response_class=HTMLResponse)
def item_get(request: Request, item_id: str):
    return item_page(request, item_id)


@app.get("/item/{item_id}/status.json")
def item_status(item_id: str):
    c = con()
    it, jb = db.item(c, item_id), db.job(c, item_id)
    if not it:
        return JSONResponse({"error": "없음"}, status_code=404)
    pct = int(100 * jb["bytes_sent"] / jb["bytes_total"]) if jb and jb["bytes_total"] else 0
    return JSONResponse({"state": it["state"], "label": STATE_LABEL[it["state"]], "pct": pct,
                         "error": it["error"], "video_id": it["youtube_video_id"]},
                        headers={"Cache-Control": "no-store"})


def clean(form, channel_ids):
    errs = []
    title = (form.get("title") or "").replace("<", "").replace(">", "").strip()
    if not title:
        errs.append("제목이 비었음")
    elif len(title) > 100:
        errs.append(f"제목이 100자를 넘음 ({len(title)}자)")
    desc = (form.get("description") or "").replace("<", "").replace(">", "").strip()
    if len(desc.encode("utf-8")) > 5000:
        errs.append(f"설명이 5,000바이트를 넘음 ({len(desc.encode('utf-8')):,}바이트)")
    tags, seen = [], set()
    for t in (form.get("tags") or "").split(","):
        t = t.replace("<", "").replace(">", "").strip()
        if t and t.lower() not in seen:
            seen.add(t.lower())
            tags.append(t)
    if sum(len(t) for t in tags) + max(len(tags) - 1, 0) > 500:
        errs.append("태그 합계가 500자를 넘음")
    channel = form.get("channel") or None
    if channel and channel not in channel_ids:
        errs.append("없는 채널")
    mode = "now" if form.get("mode") == "now" else "schedule"
    at = None
    if mode == "schedule" and form.get("publish_at"):
        try:
            at = times.parse_kst_local(form["publish_at"])
        except ValueError:
            errs.append("예약 시각 형식이 틀림")
    comment = (form.get("pinned_comment") or "").replace("<", "").replace(">", "").strip()[:500]
    return dict(title=title, description=desc, tags=tags, channel=channel, mode=mode, at=at, comment=comment), errs


def save_fields(c, item_id, v):
    c.execute("UPDATE items SET title=?, description=?, tags_json=?, channel=?, publish_mode=?, publish_at_utc=?, pinned_comment=?"
              " WHERE id=?", (v["title"], v["description"], json.dumps(v["tags"], ensure_ascii=False), v["channel"], v["mode"],
                              times.iso(v["at"]), v["comment"], item_id))


def fill_channel_defaults(c, v):
    if v["channel"]:
        ch = c.execute("SELECT * FROM channels WHERE id=?", (v["channel"],)).fetchone()
        if not v["description"]:
            v["description"] = ch["default_desc"] or ""
        if not v["tags"]:
            v["tags"] = [t.strip() for t in (ch["default_tags"] or "").split(",") if t.strip()]


def reject_item(c, it, reasons, memo, user):
    item_id = it["id"]
    move_folder(c, it, "archive/rejected")
    c.execute("DELETE FROM upload_jobs WHERE item_id=?", (item_id,))
    crosspost.cancel(c, item_id)
    c.execute("UPDATE items SET state='rejected', decided_at=? WHERE id=?", (times.iso(times.now()), item_id))
    if reasons:
        feedback.save(c, item_id, reasons, memo, user)
    db.audit(c, user, item_id, "reject", {"reasons": reasons, "memo": memo} if reasons else None)


def queue_item(c, it, v, user, ig):
    """대기 → 채널 줄 맨 뒤. 같은 파일이 이미 올라갔으면 None, 이미 처리됐으면 False."""
    item_id = it["id"]
    fill_channel_defaults(c, v)
    v["mode"], v["at"] = "schedule", None
    c.execute("BEGIN IMMEDIATE")
    if c.execute("SELECT 1 FROM uploads WHERE sha256=?", (it["sha256"],)).fetchone():
        c.execute("ROLLBACK")
        return None
    save_fields(c, item_id, v)
    ok = stock.add(c, item_id, v["channel"], user)
    if ok and ig and config.get().channel_cfg(v["channel"])["instagram"]:
        crosspost.add(c, item_id, v["channel"])
    c.execute("COMMIT")
    return ok


def restore_item(c, it, user):
    """거절·다시 뽑기 → 대기(보관함 '대기로 되돌리기'와 같음)."""
    move_folder(c, it, "pending")
    n = c.execute("UPDATE items SET state='pending', decided_at=NULL, redo_json=NULL WHERE id=? AND state=?",
                  (it["id"], it["state"])).rowcount
    if n:
        feedback.forget(c, it["id"])
        cuts.drop_request(it["id"])  # PC 가 이미 가져갔으면 거기 _redo.json 은 남음
        db.audit(c, user, it["id"], "restore", it["state"])
    return n


def flow(form, item_id, msg):
    """연속 검수 화면에서 보낸 폼(flow=1)이면 처리 뒤 다음 대기 영상으로."""
    return f"/review/next?after={quote(item_id)}&m={msg}" if form.get("flow") == "1" else None


@app.post("/item/{item_id}")
async def item_post(request: Request, item_id: str):
    c = con()
    form = await posted(request)
    user = request.state.user
    it = db.item(c, item_id)
    if not it:
        return item_page(request, item_id)
    if not auth.use_nonce(c, form.get("nonce"), item_id):
        return back(item_id, "already")  # 두 번 누름·뒤로 가기 재전송
    action = form.get("action", "")
    v, errs = clean(form, {ch["id"] for ch in db.channels(c)})

    if action == "reject":
        if it["state"] not in ("pending", "duplicate", "failed", "blocked_auth"):
            return back(item_id, "already")
        # 사유 칩은 화면(거절 시트)이 하나 이상 고르게 한다. 서버는 사유 없는 거절도 받는다(중복 거절, 예전 폼)
        reasons, memo = feedback.clean((await request.form()).getlist("reasons"), form.get("memo"))
        reject_item(c, it, reasons, memo, user)
        return RedirectResponse(flow(form, item_id, "rejected") or "/?m=rejected", status_code=303)

    if action in ("save", "use_suggestion"):
        if it["state"] not in EDITABLE:
            return back(item_id, "already")
        if action == "use_suggestion" and form.get("suggested_at"):
            try:
                v["mode"], v["at"] = "schedule", times.parse(form["suggested_at"])
            except ValueError:                               # 12-10: 깨진 값이면 500 대신 입력 오류로
                errs.append("추천 시각 형식이 올바르지 않습니다")
        if errs:
            return item_page(request, item_id, errs, form, status=422)
        fill_channel_defaults(c, v)
        save_fields(c, item_id, v)
        db.audit(c, user, item_id, "save", {"channel": v["channel"], "mode": v["mode"], "at": times.iso(v["at"])})
        return back(item_id, "saved")

    if action == "queue":                                   # 재고 줄 맨 뒤로: 시각은 stock.reschedule 이 매김
        if it["state"] != "pending":
            return back(item_id, "already")
        if not v["channel"]:
            errs.append("채널을 고르지 않았음")
        if it["near_dup_of"] and not form.get("near_ok"):
            errs.append("비슷한 영상 경고를 확인하고 체크해야 올릴 수 있음")
        if errs:
            return item_page(request, item_id, errs, form, status=422)
        ok = queue_item(c, it, v, user, form.get("ig") == "1")
        if ok is None:
            return item_page(request, item_id, ["같은 파일이 이미 다른 편으로 올라갔음"], form, status=409)
        if ok and flow(form, item_id, "queued"):
            return RedirectResponse(flow(form, item_id, "queued"), status_code=303)
        return RedirectResponse("/stock?m=queued" if ok else f"/item/{quote(item_id)}?m=already", status_code=303)

    if action in ("accept", "retry"):
        want = "pending" if action == "accept" else None
        if action == "accept" and it["state"] == "duplicate":
            return item_page(request, item_id, ["같은 파일이 이미 있어 올릴 수 없음"], form, status=409)
        if action == "accept" and it["state"] != "pending":
            return back(item_id, "already")
        if action == "retry" and it["state"] not in ("failed", "blocked_auth"):
            return back(item_id, "already")
        if not v["channel"]:
            errs.append("채널을 고르지 않았음")
        if v["mode"] == "schedule":
            if not v["at"]:
                errs.append("예약 시각을 넣지 않았음")
            else:
                bad = limits.check_time(v["at"])
                if bad:
                    errs.append(bad)
        if action == "accept" and it["near_dup_of"] and not form.get("near_ok"):
            errs.append("비슷한 영상 경고를 확인하고 체크해야 올릴 수 있음")
        if errs:
            return item_page(request, item_id, errs, form, status=422)
        fill_channel_defaults(c, v)
        slot = v["at"] if v["mode"] == "schedule" else times.now()
        c.execute("BEGIN IMMEDIATE")
        try:
            if c.execute("SELECT 1 FROM uploads WHERE sha256=?", (it["sha256"],)).fetchone():
                c.execute("ROLLBACK")
                return item_page(request, item_id, ["같은 파일이 이미 다른 편으로 올라갔음"], form, status=409)
            if action == "accept":
                probs = limits.problems(c, v["channel"], slot, exclude=item_id)
                if probs:
                    c.execute("ROLLBACK")
                    sug = limits.suggest(c, v["channel"], slot, exclude=item_id)
                    return item_page(request, item_id, probs, form, suggestion=sug, status=409)
            save_fields(c, item_id, v)
            n = c.execute("UPDATE items SET state='approved', decided_at=?, error=NULL WHERE id=? AND state=?",
                          (times.iso(times.now()), item_id, want or it["state"])).rowcount
            if n != 1:
                c.execute("ROLLBACK")
                return back(item_id, "already")
            if action == "accept":
                c.execute("INSERT INTO upload_jobs(item_id, channel, next_try_at, bytes_total) VALUES(?,?,?,?)",
                          (item_id, v["channel"], times.iso(times.now()), it["bytes"] or 0))
                if form.get("ig") == "1" and config.get().channel_cfg(v["channel"])["instagram"]:
                    crosspost.add(c, item_id, v["channel"])
            else:
                c.execute("UPDATE upload_jobs SET channel=?, attempts=0, next_try_at=?, last_error=NULL, locked_by=NULL,"
                          " locked_at=NULL WHERE item_id=?", (v["channel"], times.iso(times.now()), item_id))
            db.audit(c, user, item_id, action, {"channel": v["channel"], "at": times.iso(v["at"]), "mode": v["mode"]})
            stock.reschedule(c, v["channel"])                   # 손으로 정한 시각을 피해 줄을 다시 매김
            c.execute("COMMIT")
        except sqlite3.IntegrityError:  # upload_jobs.item_id UNIQUE
            c.execute("ROLLBACK")
            return back(item_id, "already")
        if action == "accept" and flow(form, item_id, "accepted"):
            return RedirectResponse(flow(form, item_id, "accepted"), status_code=303)
        return back(item_id, "accepted")

    return back(item_id)


@app.post("/undo/{item_id}")
async def undo(request: Request, item_id: str):
    """방금 한 결정 되돌리기: 이미 있는 상태 전이만 씀. 거절·다시 뽑기 → 대기(보관함 되돌리기), 줄 → 대기(줄에서 빼기).
    바로 올리기(올릴 차례)는 되돌리는 전이가 없어 안 됨."""
    c = con()
    await posted(request)
    it = db.item(c, item_id)
    if not it:
        return RedirectResponse("/review", status_code=303)
    ok = False
    if it["state"] in ("rejected", "redo"):
        ok = bool(restore_item(c, it, request.state.user))
    elif it["state"] == "queued":
        ok = stock.remove(c, item_id, request.state.user)
    return back(item_id, "undone" if ok else "already")


@app.post("/review/bulk")
async def review_bulk(request: Request):
    """검수 목록에서 여러 편을 한꺼번에: 줄에 넣기(채널은 자동값) 또는 거절(사유 없이).
    비슷한 영상 경고가 있는 편은 확인 체크가 필요해서 줄에 넣기에서 건너뜀."""
    c = con()
    form = await posted(request)
    ids = (await request.form()).getlist("ids")
    action, user = form.get("action"), request.state.user
    done = skipped = 0
    for item_id in ids[:50]:
        it = db.item(c, item_id)
        if not it:
            continue
        if action == "reject" and it["state"] in ("pending", "duplicate"):
            reject_item(c, it, [], "", user)
            done += 1
        elif action == "queue" and it["state"] == "pending" and not it["near_dup_of"]:
            cid, _ = auto_channel(c, it)
            ch = c.execute("SELECT * FROM channels WHERE id=?", (cid,)).fetchone() if cid else None
            if not ch:
                skipped += 1
                continue
            v = dict(title=it["title"] or it["id"], description=it["description"] or "",
                     tags=json.loads(it["tags_json"] or "[]"), channel=cid, mode="schedule", at=None,
                     comment=it["pinned_comment"] or "")
            if queue_item(c, it, v, user, bool(config.get().channel_cfg(cid)["instagram"])):
                done += 1
            else:
                skipped += 1
        else:
            skipped += 1
    return RedirectResponse(f"/review?m={'b_queue' if action == 'queue' else 'b_reject'}&n={done}&skip={skipped}", status_code=303)


@app.post("/item/{item_id}/draft")
async def item_draft(request: Request, item_id: str):
    """검수 화면 자동 임시 저장(입력하면 잠시 뒤). nonce 를 쓰지 않음: 같은 값을 여러 번 저장해도 결과가 같아서."""
    c = con()
    form = await posted(request)
    it = db.item(c, item_id)
    if not it or it["state"] not in EDITABLE:
        return JSONResponse({"ok": False, "error": "이미 처리된 영상"}, status_code=409)
    v, errs = clean(form, {ch["id"] for ch in db.channels(c)})
    if errs:
        return JSONResponse({"ok": False, "error": errs[0]}, status_code=422)
    save_fields(c, item_id, v)
    return JSONResponse({"ok": True, "at": times.fmt_kst(times.now(), False)}, headers={"Cache-Control": "no-store"})


@app.post("/item/{item_id}/redo")
async def item_redo(request: Request, item_id: str):
    """'이 컷만 다시': 고른 컷 번호와 사유를 redo/<id>.json 으로 남기고 상태를 redo 로 (대기에서 빠짐)."""
    c = con()
    form = await posted(request)
    it = db.item(c, item_id)
    if not it:
        return item_page(request, item_id)
    if not auth.use_nonce(c, form.get("nonce"), item_id) or it["state"] != "pending":
        return back(item_id, "already")
    fd = await request.form()
    picked = [int(x) for x in fd.getlist("cut") if x.isdigit()]
    reasons = {int(k[7:]): v for k, v in fd.items() if k.startswith("reason_") and k[7:].isdigit()}
    req = cuts.build_request(it, picked, reasons)
    if not req["cuts"]:
        return item_page(request, item_id, ["다시 뽑을 컷을 하나 이상 골라야 함"], status=422)
    n = c.execute("UPDATE items SET state='redo', decided_at=?, redo_json=? WHERE id=? AND state='pending'",
                  (times.iso(times.now()), json.dumps(req, ensure_ascii=False), item_id)).rowcount
    if n != 1:
        return back(item_id, "already")
    cuts.write_request(req)
    move_folder(c, db.item(c, item_id), "archive/redo")
    db.audit(c, request.state.user, item_id, "redo", {"cuts": [x["no"] for x in req["cuts"]]})
    return RedirectResponse(flow(form, item_id, "redo") or "/?m=redo", status_code=303)


def move_folder(c, it, dest_rel):
    s = config.get()
    src = s.data_dir / it["folder"]
    dst = s.data_dir / dest_rel / it["id"]
    if src.exists() and src != dst:
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dst))
    c.execute("UPDATE items SET folder=? WHERE id=?", (dst.relative_to(s.data_dir).as_posix(), it["id"]))


@app.post("/item/{item_id}/ig")
async def item_ig(request: Request, item_id: str):
    """인스타 실패·인증 막힘을 다시 시도."""
    c = con()
    await posted(request)
    n = crosspost.retry(c, item_id)
    if n:
        db.audit(c, request.state.user, item_id, "ig_retry")
    return back(item_id, "ig_retry" if n else "already")


@app.get("/pub/{item_id}/{exp}/{sig}.mp4")
def pub(item_id: str, exp: str, sig: str):
    """인스타가 영상을 가져가는 임시 주소(로그인 없음). 서명·만료·'지금 넘기는 중' 셋 다 맞아야 열림."""
    c = con()
    it = db.item(c, item_id)
    if not it or not crosspost.check_pub(c, item_id, exp, sig):
        return PlainTextResponse("없음", status_code=404)
    p = config.get().data_dir / it["folder"] / "source.mp4"
    if not p.is_file():
        return PlainTextResponse("없음", status_code=404)
    return FileResponse(p, media_type="video/mp4", headers={"Cache-Control": "no-store", "X-Robots-Tag": "noindex"})


@app.get("/media/{item_id}/{name}")
def media(item_id: str, name: str):
    it = db.item(con(), item_id)
    if not it or name not in MEDIA:
        return PlainTextResponse("없음", status_code=404)
    p = config.get().data_dir / it["folder"] / name
    if not p.is_file():
        return PlainTextResponse("없음", status_code=404)
    return FileResponse(p, media_type=MEDIA[name], headers={"Cache-Control": "private, no-store"})


@app.get("/media/{item_id}/cut/{no}.jpg")
def media_cut(item_id: str, no: int):
    it = db.item(con(), item_id)
    p = cuts.thumb(it, no) if it else None
    if not p:
        return PlainTextResponse("없음", status_code=404)
    return FileResponse(p, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=3600"})


# ───────────── 4. 보관함 ─────────────
HISTORY = [("all", "전체", ("uploaded", "scheduled", "failed", "blocked_auth", "rejected", "redo")),
           ("uploaded", "올라감", ("uploaded", "scheduled")), ("failed", "실패", ("failed", "blocked_auth")),
           ("rejected", "거절", ("rejected",)), ("redo", "다시 뽑기", ("redo",))]


def history_counts(c):
    return {k: c.execute(f"SELECT COUNT(*) FROM items WHERE state IN ({','.join('?' * len(st))})", st).fetchone()[0]
            for k, _, st in HISTORY}


@app.get("/archive", response_class=HTMLResponse)
def archive(request: Request, f: str = "all"):
    """기록: 올라감·실패·거절·다시 뽑기를 거르개 하나로, 성과·거절 사유 통계."""
    c = con()
    f = f if f in {k for k, _, _ in HISTORY} else "all"
    states = dict((k, st) for k, _, st in HISTORY)[f]
    rows = c.execute(f"SELECT * FROM items WHERE state IN ({','.join('?' * len(states))})"
                     " ORDER BY COALESCE(uploaded_at, decided_at, ingested_at) DESC", states).fetchall()
    qp = request.query_params
    fl = {"q": (qp.get("q") or "").strip()[:60], "ch": qp.get("ch") or "", "d1": qp.get("d1") or "", "d2": qp.get("d2") or "",
          "view": "table" if qp.get("view") == "table" else "list"}
    total = len(rows)

    def day(it):
        t = times.parse(it["uploaded_at"] or it["decided_at"] or it["ingested_at"])
        return str(times.kst(t).date()) if t else ""
    if fl["q"]:
        rows = [it for it in rows if fl["q"].lower() in (it["title"] or "").lower() or fl["q"].lower() in it["id"].lower()]
    if fl["ch"]:
        rows = [it for it in rows if it["channel"] == fl["ch"]]
    if fl["d1"]:
        rows = [it for it in rows if day(it) >= fl["d1"]]
    if fl["d2"]:
        rows = [it for it in rows if day(it) and day(it) <= fl["d2"]]
    rej = {it["id"] for it in rows if it["state"] == "rejected"}
    up = [it["id"] for it in rows if it["state"] in ("uploaded", "scheduled")]
    return render(request, "archive.html", f=f, fl=fl, total=total, filters=HISTORY, hcounts=history_counts(c), rows=rows,
                  ask=request.query_params.get("ask"), why=feedback.latest(c, rej), reasons=feedback.REASONS,
                  fb=feedback.summary(c), st=stats.for_items(c, up), perf=stats.channel_summary(c),
                  redo_req={it["id"]: json.loads(it["redo_json"] or "{}") for it in rows if it["state"] == "redo"},
                  n_bundles=bundle_ready(c))


def bundle_ready(c):
    return c.execute("SELECT COUNT(*) FROM bundles WHERE state='ready'").fetchone()[0]


@app.post("/archive/{item_id}")
async def archive_post(request: Request, item_id: str):
    c = con()
    form = await posted(request)
    it = db.item(c, item_id)
    if not it:
        return RedirectResponse("/archive", status_code=303)
    action = form.get("action")
    if action == "restore" and it["state"] in ("rejected", "redo"):
        restore_item(c, it, request.state.user)
        return RedirectResponse("/archive?m=restored", status_code=303)
    if action == "delete_original" and it["state"] in ("rejected", "uploaded", "scheduled", "redo"):
        if form.get("confirm") != "yes":
            return RedirectResponse(f"/archive?ask={quote(item_id)}#a-{quote(item_id)}", status_code=303)
        p = config.get().data_dir / it["folder"] / "source.mp4"
        if p.exists():
            p.unlink()
        c.execute("UPDATE items SET original_deleted=1 WHERE id=?", (item_id,))
        db.audit(c, request.state.user, item_id, "delete_original")
        return RedirectResponse("/archive?m=deleted", status_code=303)
    return RedirectResponse("/archive", status_code=303)


# ───────────── 5. 채널·설정 ─────────────
@app.get("/settings", response_class=HTMLResponse)
def settings(request: Request):
    c = con()
    cap, gap = limits.caps(c)
    paused = db.kv_get(c, "quota_paused_until")
    paused = paused if paused and times.parse(paused) > times.now() else None
    s = config.get()
    modes = {ch["id"]: uploader.for_channel(ch["id"], s).mode for ch in db.channels(c)}
    issued = {ch["id"]: worker._issued(s, ch["id"]) for ch in db.channels(c)}
    return render(request, "settings.html", rules=auto_rules(c), gcap=cap, gap=gap, paused=paused, modes=modes, issued=issued,
                  ch_cfg={ch["id"]: s.channel_cfg(ch["id"]) for ch in db.channels(c)}, ig=ig_info(s, c),
                  ntfy=bool(s.ntfy_topic), key_dir_found=bool(s.key_dir), warn_pct=similar.warn_pct(c))


def ig_info(s, c):
    """채널마다 인스타 토큰 상태(파일 있음·계정·마지막 갱신·만료)."""
    out = {}
    for ch in db.channels(c):
        if not s.channel_cfg(ch["id"])["instagram"]:
            continue
        p = instagram.token_path(s, ch["id"])
        d = {"mode": instagram.for_channel(ch["id"], s).mode, "found": bool(p and p.exists())}
        if d["found"]:
            try:
                t = json.loads(p.read_text(encoding="utf-8"))
                d.update(username=t.get("username"), refreshed_at=t.get("refreshed_at"), expires_at=t.get("expires_at"))
            except ValueError:
                d["broken"] = True
        d["blocked"] = c.execute("SELECT COUNT(*) FROM crossposts WHERE channel=? AND state='blocked_auth'",
                                 (ch["id"],)).fetchone()[0]
        out[ch["id"]] = d
    return out


@app.post("/settings")
async def settings_post(request: Request):
    c = con()
    form = await posted(request)
    action = form.get("action")
    if action == "global":
        try:
            cap, gap = int(form["global_daily_cap"]), float(form["min_gap_hours"])
            warn = int(form.get("repeat_warn_pct") or similar.warn_pct(c))
            if not (0 <= cap <= 20 and 0 <= gap <= 48 and 1 <= warn <= 100):
                raise ValueError
        except (KeyError, ValueError):
            return RedirectResponse("/settings?m=bad", status_code=303)
        db.kv_set(c, "global_daily_cap", cap)
        db.kv_set(c, "min_gap_hours", gap)
        db.kv_set(c, "repeat_warn_pct", warn)
        db.audit(c, request.state.user, None, "settings_global", {"cap": cap, "gap": gap, "repeat_warn_pct": warn})
    elif action == "channel":
        cid = form.get("id")
        try:
            cap = int(form["daily_cap"])
            hh, mm = map(int, form["default_time"].split(":"))
            if not (0 <= cap <= 10 and 0 <= hh < 24 and 0 <= mm < 60):
                raise ValueError
        except (KeyError, ValueError):
            return RedirectResponse("/settings?m=bad", status_code=303)
        desc = (form.get("default_desc") or "").replace("<", "").replace(">", "")[:4000]
        tags = (form.get("default_tags") or "").replace("<", "").replace(">", "")[:450]
        c.execute("UPDATE channels SET title=?, daily_cap=?, default_desc=?, default_tags=?, default_time=? WHERE id=?",
                  ((form.get("title") or cid)[:40], cap, desc, tags, f"{hh:02d}:{mm:02d}", cid))
        db.audit(c, request.state.user, None, "settings_channel", {"id": cid})
    elif action == "auto_rules":
        fd = await request.form()
        ids = {ch["id"] for ch in db.channels(c)}
        rules = []
        for k in sorted((k for k in fd.keys() if k.startswith("rule_cast_")), key=lambda k: int(k[10:]) if k[10:].isdigit() else 0):
            cast = sorted({x.strip().lower().replace("<", "").replace(">", "")[:30] for x in str(fd.get(k, "")).replace("+", ",").split(",") if x.strip()})
            ch = fd.get("rule_ch_" + k[10:])
            if cast and ch in ids:
                rules.append({"cast": cast[:8], "channel": ch})
        db.kv_set(c, "auto_channel_rules", json.dumps(rules[:30], ensure_ascii=False))
        db.audit(c, request.state.user, None, "settings_auto_rules", {"n": len(rules)})
    elif action == "ig_unblock":
        n = crosspost.unblock_auth(c, form.get("id"))
        db.audit(c, request.state.user, None, "ig_unblock", {"channel": form.get("id"), "items": n})
    elif action == "check_tokens":
        res = worker.check_tokens(c, who=request.state.user)
        db.audit(c, request.state.user, None, "check_tokens", {k: v[0] for k, v in res.items()})
    return RedirectResponse("/settings?m=saved", status_code=303)


# ───────────── 제작 (produce.py + PC upload/pc_agent.py) ─────────────
@app.get("/produce")
def produce_page(request: Request):
    """제작은 홈 '만들기' 칸으로 옮김."""
    return RedirectResponse(with_m("/", request) + "#make", status_code=303)


@app.post("/produce")
async def produce_post(request: Request):
    c = con()
    form = await posted(request)
    if form.get("action") == "cancel":
        produce.cancel(c, request.state.user)
        return RedirectResponse("/produce?m=p_cancel", status_code=303)
    try:
        rid = produce.request(c, form.get("n", 0), request.state.user)
    except (ValueError, TypeError):
        return RedirectResponse("/produce?m=bad", status_code=303)
    return RedirectResponse(f"/produce?m={'p_sent' if rid else 'p_busy'}", status_code=303)


# ───────────── 재고 줄 (stock.py) ─────────────
@app.get("/stock")
def stock_page(request: Request):
    return RedirectResponse(with_m("/schedule", request), status_code=303)


@app.get("/schedule", response_class=HTMLResponse)
def schedule(request: Request, view: str = "line", item: str = "", start: str = ""):
    """일정: 채널별 줄(재고 줄 + 예약) 하나로. view=week 는 7일 칸(규칙 보며 예약 시각 고르기)."""
    c = con()
    kw = {}
    if view == "week":
        it = db.item(c, item) if item else None
        pick = it if it and it["state"] in EDITABLE else None
        today = times.kst(times.now()).date()
        try:
            day = dt.date.fromisoformat(start) if start else today
        except ValueError:
            day = today
        kw = dict(cal=cal.build(c, day, exclude=pick["id"] if pick else None), pick=pick,
                  cur_ch=pick["channel"] if pick else None)
    return render(request, "schedule.html", view="week" if view == "week" else "line",
                  lanes=[upcoming(c, ch) for ch in db.channels(c)], intervals=stock.INTERVALS, et=stock.et_label,
                  ahead_h=int(stock.RELEASE_AHEAD.total_seconds() // 3600), low_h=stock.LOW_HOURS, **kw)


@app.post("/stock")
async def stock_post(request: Request):
    c = con()
    form = await posted(request)
    user, action = request.state.user, form.get("action", "")
    if action == "rule":
        try:
            stock.set_rule(c, form.get("channel"), int(form.get("hours", 0)), form.get("start", ""), user)
        except (ValueError, TypeError):
            return RedirectResponse("/stock?m=bad", status_code=303)
        return RedirectResponse("/stock?m=q_rule", status_code=303)
    item_id = form.get("id", "")
    if action in ("up", "down"):
        ok = stock.move(c, item_id, -1 if action == "up" else 1, user)
        return RedirectResponse(f"/stock?m={'q_moved' if ok else 'already'}", status_code=303)
    if action == "out":
        ok = stock.remove(c, item_id, user)
        return RedirectResponse(f"/stock?m={'q_out' if ok else 'already'}", status_code=303)
    return RedirectResponse("/stock?m=bad", status_code=303)


# ───────────── 7. 틱톡 묶음 ─────────────
@app.get("/bundles", response_class=HTMLResponse)
def bundles(request: Request):
    c = con()
    s = config.get()
    ready = c.execute("SELECT * FROM bundles WHERE state='ready' ORDER BY created_at DESC").fetchall()
    done = c.execute("SELECT * FROM bundles WHERE state='posted' ORDER BY posted_at DESC LIMIT 10").fetchall()
    ids = {i for b in list(ready) + list(done) for i in json.loads(b["items_json"])}
    titles = {r["id"]: r["title"] for r in c.execute(
        f"SELECT id, title FROM items WHERE id IN ({','.join('?' * len(ids))})", tuple(ids)).fetchall()} if ids else {}
    waiting = {}
    for ch in db.channels(c):
        rows = bundle.candidates(c, ch["id"])
        waiting[ch["id"]] = {"n": len(rows), "sec": sum(r["duration"] or 0 for r in rows),
                             "auto": s.channel_cfg(ch["id"])["tiktok_bundle"]}
    return render(request, "bundles.html", ready=ready, done=done, titles=titles, waiting=waiting,
                  min_sec=s.bundle_min_seconds, ch_cfg={ch["id"]: s.channel_cfg(ch["id"]) for ch in db.channels(c)},
                  loads=json.loads, filters=HISTORY, hcounts=history_counts(c), n_bundles=len(ready))


@app.post("/bundles")
async def bundles_post(request: Request):
    c = con()
    form = await posted(request)
    action, bid = form.get("action"), form.get("id", "")
    if action in ("posted", "dismissed"):
        ok = bundle.mark(c, bid, action)
        if ok:
            db.audit(c, request.state.user, None, f"bundle_{action}", bid)
        return RedirectResponse(f"/bundles?m={'b_' + action if ok else 'already'}", status_code=303)
    if action == "build":
        try:
            made = bundle.run_due(c, force_channel=form.get("channel"))
        except RuntimeError as e:
            print(f"[bundle] {e}")
            return RedirectResponse("/bundles?m=b_fail", status_code=303)
        if made:
            db.audit(c, request.state.user, None, "bundle_build", made)
        return RedirectResponse(f"/bundles?m={'b_built' if made else 'b_short'}", status_code=303)
    return RedirectResponse("/bundles", status_code=303)


@app.get("/bundle/{bundle_id}/{name}")
def bundle_file(bundle_id: str, name: str, dl: int = 0):
    b = con().execute("SELECT * FROM bundles WHERE id=?", (bundle_id,)).fetchone()
    types = {"bundle.mp4": "video/mp4", "thumb.jpg": "image/jpeg"}
    if not b or name not in types:
        return PlainTextResponse("없음", status_code=404)
    p = config.get().data_dir / b["folder"] / name
    if not p.is_file():
        return PlainTextResponse("없음", status_code=404)
    kw = {"filename": f"tiktok-{bundle_id}.mp4"} if dl and name == "bundle.mp4" else {}
    return FileResponse(p, media_type=types[name], headers={"Cache-Control": "private, no-store"}, **kw)


# ───────────── 6. 예약 달력 ─────────────
@app.get("/calendar")
def calendar(request: Request, item: str = "", start: str = ""):
    """예전 달력 주소 → 일정 주간 칸."""
    q = "".join(f"&{k}={quote(v)}" for k, v in (("item", item), ("start", start)) if v)
    return RedirectResponse(f"/schedule?view=week{q}", status_code=303)


def main():
    import uvicorn
    s = config.get()
    db.init()
    print(f"[web] http://{s.host}:{s.port}  데이터 {s.data_dir}  개발 모드={'켬' if s.dev else '끔'}")
    uvicorn.run(app, host=s.host, port=s.port, proxy_headers=False, log_level="info")


if __name__ == "__main__":
    main()
