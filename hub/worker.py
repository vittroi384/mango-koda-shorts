"""업로드 워커. 웹과 따로 도는 프로세스.

    python -m hub.worker           30초마다: ingest → 하루 1번 토큰 점검 → 업로드 작업 하나씩 → 때가 된 통계 가져오기
    python -m hub.worker --once    한 바퀴만 (시험용)
"""
import argparse
import datetime as dt
import hashlib
import json
import os
import shutil
import socket
import time

from . import alerts, bundle, config, crosspost, db, engage, feedback, ingest, notify, stats, stock, times, uploader

BACKOFF = [30, 120, 600, 3600, 21600]  # 30초 → 2분 → 10분 → 1시간 → 6시간
MAX_ATTEMPTS = 6


def marker(item_id):
    return "ps:" + hashlib.sha1(item_id.encode()).hexdigest()[:8]


def build_body(it, ch, s, publish_at):
    tags = [t for t in json.loads(it["tags_json"] or "[]") if t]
    cc = s.channel_cfg(it["channel"] if "channel" in it.keys() else None)  # 채널마다 언어·AI 표시가 다름(클립는 AI 아님, 한국어)
    desc = (it["description"] or "").rstrip()
    if cc["ai_note"] and cc["ai_note"] not in desc:
        desc = (desc + "\n\n" + cc["ai_note"]).strip()
    desc += "\n\n" + marker(it["id"])
    status = {"selfDeclaredMadeForKids": False, "containsSyntheticMedia": cc["synthetic"]}
    if publish_at:
        status.update(privacyStatus="private", publishAt=publish_at.strftime("%Y-%m-%dT%H:%M:%SZ"))
    else:
        status["privacyStatus"] = "public"
    # 2026-11-16 부터 hasPaidProductPlacement 기본값이 false 가 아님 → 광고 아닌 편도 false 를 꼭 보냄
    paid = bool(it["paid_promo"]) if "paid_promo" in it.keys() else False
    return {
        "snippet": {"title": it["title"], "description": desc, "tags": tags,
                    "categoryId": (ch["category_id"] if ch else "15") or "15",
                    "defaultLanguage": cc["language"], "defaultAudioLanguage": cc["language"]},
        "status": status,
        "paidProductPlacementDetails": {"hasPaidProductPlacement": paid},
    }


def _ch_title(con, channel):
    r = con.execute("SELECT title FROM channels WHERE id=?", (channel,)).fetchone()
    return r["title"] if r else channel


def claim(con, worker_id):
    s = config.get()
    now = times.now()
    stale = times.iso(now - dt.timedelta(minutes=s.lock_timeout_min))
    paused = db.kv_get(con, "quota_paused_until")
    if paused and times.parse(paused) > now:
        return None
    con.execute("BEGIN IMMEDIATE")
    try:
        r = con.execute(
            "SELECT j.id AS job_id, j.item_id FROM upload_jobs j JOIN items i ON i.id=j.item_id"
            " LEFT JOIN channels c ON c.id=j.channel"
            " WHERE ((i.state='approved' AND j.next_try_at<=? AND (j.locked_at IS NULL OR j.locked_at<?))"
            "     OR (i.state='uploading' AND j.locked_at<?))"  # 워커가 죽어 잠금이 오래된 것
            "   AND (c.paused_until IS NULL OR c.paused_until<=?)"
            " ORDER BY j.next_try_at LIMIT 1",
            (times.iso(now), stale, stale, times.iso(now))).fetchone()
        if not r:
            con.execute("COMMIT")
            return None
        con.execute("UPDATE upload_jobs SET locked_by=?, locked_at=? WHERE id=?", (worker_id, times.iso(now), r["job_id"]))
        con.execute("UPDATE items SET state='uploading' WHERE id=?", (r["item_id"],))
        con.execute("COMMIT")
        return r["item_id"]
    except Exception:
        con.execute("ROLLBACK")
        raise


def process(con, item_id, worker_id):
    s = config.get()
    it, jb = db.item(con, item_id), db.job(con, item_id)
    channel = jb["channel"]
    ch = con.execute("SELECT * FROM channels WHERE id=?", (channel,)).fetchone()
    try:
        up = uploader.for_channel(channel, s, strict=True)
    except uploader.UploadError as e:                      # 토큰 파일 없음: 가짜로 올리지 않고 '다시 인증 필요'로 멈춤
        finish_err(con, item_id, channel, e)
        return
    path = s.data_dir / it["folder"] / "source.mp4"
    print(f"[worker] {item_id} → {channel} ({up.mode}), 시도 {jb['attempts'] + 1}")
    try:
        up.refresh(channel)  # 업로드 전 항상 갱신부터
        con.execute("UPDATE channels SET last_refresh_ok_at=?, status='ok' WHERE id=?", (times.iso(times.now()), channel))

        publish_at = times.parse(it["publish_at_utc"]) if it["publish_mode"] == "schedule" else None
        if publish_at and publish_at < times.now() + dt.timedelta(minutes=5):
            new = times.now() + dt.timedelta(minutes=15)
            db.audit(con, "worker", item_id, "publish_at_pushed", {"from": it["publish_at_utc"], "to": times.iso(new)})
            con.execute("UPDATE items SET publish_at_utc=? WHERE id=?", (times.iso(new), item_id))
            publish_at = new

        vid = up.find_marker(channel, marker(item_id)) if jb["attempts"] > 0 else None
        if vid:
            db.audit(con, "worker", item_id, "found_by_marker", vid)
        else:
            def on_progress(sent, total):
                con.execute("UPDATE upload_jobs SET bytes_sent=?, bytes_total=?, locked_at=? WHERE item_id=?",
                            (sent, total, times.iso(times.now()), item_id))  # 진행 중엔 잠금 시각도 갱신

            def on_session(uri):
                con.execute("UPDATE upload_jobs SET resumable_uri=? WHERE item_id=?", (uri, item_id))

            vid = up.upload(channel, path, build_body(db.item(con, item_id), ch, s, publish_at),
                            jb["resumable_uri"], on_progress, on_session)
        finish_ok(con, item_id, channel, vid, publish_at, up)
    except uploader.UploadError as e:
        finish_err(con, item_id, channel, e)
    except Exception as e:  # 예상 못 한 오류도 일시 오류로 다뤄 재시도 횟수 안에서 끝나게
        finish_err(con, item_id, channel, uploader.UploadError("transient", f"{type(e).__name__}: {e}"))


def finish_ok(con, item_id, channel, vid, publish_at, up):
    s = config.get()
    it = db.item(con, item_id)
    src = s.data_dir / it["folder"]
    dst = s.archive / "uploaded" / item_id
    if src.exists() and src != dst:
        shutil.move(str(src), str(dst))
    now = times.iso(times.now())
    con.execute("BEGIN IMMEDIATE")
    con.execute("UPDATE items SET state=?, youtube_video_id=?, uploaded_at=?, error=NULL, folder=? WHERE id=?",
                ("scheduled" if publish_at else "uploaded", vid, now, dst.relative_to(s.data_dir).as_posix(), item_id))
    con.execute("INSERT OR IGNORE INTO uploads(sha256,item_id,channel,youtube_video_id,uploaded_at) VALUES(?,?,?,?,?)",
                (it["sha256"], item_id, channel, vid, now))
    con.execute("UPDATE upload_jobs SET locked_by=NULL, locked_at=NULL, last_error=NULL, bytes_sent=bytes_total WHERE item_id=?", (item_id,))
    db.audit(con, "worker", item_id, "uploaded", {"video_id": vid, "channel": channel})
    crosspost.youtube_done(con, item_id, publish_at)
    con.execute("COMMIT")
    print(f"[worker] {item_id}: 완료 {vid}")
    notify.send("업로드 1건 완료", _ch_title(con, channel), path=f"/item/{item_id}")
    st = up.check_processed(channel, vid)
    if st and (st.get("uploadStatus") in ("rejected", "failed") or st.get("madeForKids")):
        db.audit(con, "worker", item_id, "processing_warning", st)
        notify.send("업로드 뒤 확인 필요 1건", "", path=f"/item/{item_id}", priority=4)


def finish_err(con, item_id, channel, e):
    now = times.now()
    jb = db.job(con, item_id)
    title = _ch_title(con, channel)
    unlock = "UPDATE upload_jobs SET locked_by=NULL, locked_at=NULL, last_error=? WHERE item_id=?"
    con.execute(unlock, (str(e), item_id))
    db.audit(con, "worker", item_id, f"error_{e.kind}", str(e))
    print(f"[worker] {item_id}: {e.kind} — {e}")
    if e.kind == "transient":
        n = jb["attempts"] + 1
        if e.reset_session:
            con.execute("UPDATE upload_jobs SET resumable_uri=NULL, bytes_sent=0 WHERE item_id=?", (item_id,))
        if n >= MAX_ATTEMPTS:
            con.execute("UPDATE upload_jobs SET attempts=? WHERE item_id=?", (n, item_id))
            con.execute("UPDATE items SET state='failed', error=? WHERE id=?", (f"재시도 {n}번 실패: {e}", item_id))
            notify.send("업로드 실패 1건", "", path=f"/item/{item_id}", priority=4)
        else:
            nxt = now + dt.timedelta(seconds=BACKOFF[min(n - 1, len(BACKOFF) - 1)])
            con.execute("UPDATE upload_jobs SET attempts=?, next_try_at=? WHERE item_id=?", (n, times.iso(nxt), item_id))
            con.execute("UPDATE items SET state='approved', error=? WHERE id=?", (f"일시 오류, {times.fmt_kst(nxt)}에 다시: {e}", item_id))
    elif e.kind in ("quota", "upload_limit"):
        nxt = times.next_pt_midnight_plus(now)
        if e.kind == "quota":  # 프로젝트 쿼터: 모든 채널 멈춤
            db.kv_set(con, "quota_paused_until", times.iso(nxt))
            msg = f"프로젝트 쿼터 초과, {times.fmt_kst(nxt)}에 다시"
            notify.send("쿼터 초과: 업로드 멈춤", "", path="/settings", priority=4)
        else:  # 채널 하루 업로드 한도: 그 채널만
            con.execute("UPDATE channels SET paused_until=? WHERE id=?", (times.iso(nxt), channel))
            msg = f"{title} 하루 업로드 한도, {times.fmt_kst(nxt)}에 다시"
            notify.send(f"{title} 업로드 한도 도달", "", path="/settings", priority=4)
        con.execute("UPDATE upload_jobs SET next_try_at=? WHERE item_id=?", (times.iso(nxt), item_id))
        con.execute("UPDATE items SET state='approved', error=? WHERE id=?", (msg, item_id))
    elif e.kind == "auth":
        con.execute("UPDATE channels SET status='dead' WHERE id=?", (channel,))
        con.execute("UPDATE items SET state='blocked_auth', error=? WHERE id=?", (f"{title} 다시 인증 필요: {e}", item_id))
        notify.send(f"{title} 다시 인증 필요", "", path="/settings", priority=5)
    else:  # bad_request: 다시 안 함, 이유를 화면에 그대로
        con.execute("UPDATE items SET state='failed', error=? WHERE id=?", (str(e), item_id))
        notify.send("업로드 실패 1건", "", path=f"/item/{item_id}", priority=4)


def check_tokens(con, who="worker"):
    """채널마다 refresh + 채널 id 확인. 성공하면 그 채널의 blocked_auth 작업을 approved 로 돌린다."""
    s = config.get()
    now = times.now()
    out = {}
    for ch in db.channels(con):
        if not s.fake_upload and not uploader.token_exists(s, ch["id"]):   # 토큰 없는 채널: 점검 통과로 치지 않음(막힌 작업을 풀지 않게)
            con.execute("INSERT INTO token_checks(at,channel,ok,detail) VALUES(?,?,?,?)", (times.iso(now), ch["id"], 0, "토큰 파일 없음"))
            out[ch["id"]] = (False, "토큰 파일 없음")
            continue
        up = uploader.for_channel(ch["id"], s)
        ok, detail = True, up.mode
        try:
            cid = up.channel_id(ch["id"])
            expect = next((c.get("youtube_channel_id") for c in s.channels if c["id"] == ch["id"]), None)
            if expect and cid and cid != expect:
                ok, detail = False, f"다른 채널 토큰: {cid}"
        except uploader.UploadError as e:
            ok, detail = False, str(e)
        con.execute("INSERT INTO token_checks(at,channel,ok,detail) VALUES(?,?,?,?)", (times.iso(now), ch["id"], int(ok), detail))
        if ok:
            con.execute("UPDATE channels SET status='ok', last_refresh_ok_at=?, last_check_at=? WHERE id=?",
                        (times.iso(now), times.iso(now), ch["id"]))
            n = con.execute("UPDATE items SET state='approved', error=NULL WHERE channel=? AND state='blocked_auth'", (ch["id"],)).rowcount
            if n:
                con.execute("UPDATE upload_jobs SET next_try_at=? WHERE channel=? AND item_id IN (SELECT id FROM items WHERE state='approved')",
                            (times.iso(now), ch["id"]))
                db.audit(con, who, None, "unblock_auth", {"channel": ch["id"], "items": n})
        else:
            con.execute("UPDATE channels SET status='dead', last_check_at=? WHERE id=?", (times.iso(now), ch["id"]))
            notify.send(f"{ch['title']} 토큰 점검 실패", "", path="/settings", priority=5)
        issued = _issued(s, ch["id"])
        if issued:
            day = (times.kst(now).date() - issued).days
            if day in (6, 7, 8, 14):  # 7일 만료 여부 확인용
                notify.send(f"{ch['title']} 토큰 {day}일차 갱신 {'성공' if ok else '실패'}", "", path="/settings")
        out[ch["id"]] = (ok, detail)
    return out


def _issued(s, channel):
    f = s.key_dir / f"token_{channel}.issued.txt" if s.key_dir else None
    if f and f.exists():
        try:
            return dt.datetime.fromisoformat(f.read_text(encoding="utf-8").strip()).date()
        except ValueError:
            return None
    return None


def daily_token_check(con):
    k = times.kst(times.now())
    if k.hour >= 9 and db.kv_get(con, "token_check_day") != str(k.date()):
        db.kv_set(con, "token_check_day", str(k.date()))
        check_tokens(con)


def export_feedback(con):
    """30분마다 거절 사유·조회수를 feedback/ 에 써 둠 → PC 의 writer.py 가 다음 대본에 참고(12-01)."""
    last = times.parse(db.kv_get(con, "feedback_export_at"))
    if last and times.now() - last < dt.timedelta(minutes=30):
        return
    feedback.export(con)
    stats.export(con)
    stats.export_audience(con)                              # 하루 한 번 구독자·비구독 비율(엔딩 구독 카드)
    db.kv_set(con, "feedback_export_at", times.iso(times.now()))


def run_once(con, worker_id):
    ingest.run_once(con)
    daily_token_check(con)
    try:
        stock.run_due(con)                                  # 공개 3시간 안으로 들어온 줄 영상 → 업로드 작업
    except Exception as e:
        print(f"[stock] 오류: {e!r}")
    done = 0
    while True:
        item_id = claim(con, worker_id)
        if not item_id:
            break
        process(con, item_id, worker_id)
        done += 1
    for name, fn in (("stats", stats.run_due), ("engage", engage.run_due), ("instagram", crosspost.run_due), ("bundle", bundle.run_due),
                     ("feedback_export", export_feedback), ("alerts", alerts.run_due)):
        try:
            fn(con)
        except Exception as e:  # 통계·인스타·묶음 실패가 유튜브 업로드를 막으면 안 됨
            print(f"[{name}] 오류: {e!r}")
    return done


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true")
    a = ap.parse_args()
    s = config.get()
    con = db.init()
    wid = f"{socket.gethostname()}:{os.getpid()}"
    print(f"[worker] 시작 {wid}, 데이터 {s.data_dir}, 업로더 기본={'가짜' if s.fake_upload or not s.key_dir else '토큰 있으면 진짜'}")
    while True:
        try:
            run_once(con, wid)
        except Exception as e:  # 한 바퀴 실패해도 워커는 계속
            print(f"[worker] 오류: {e!r}")
            if a.once:
                raise
        if a.once:
            return
        time.sleep(s.poll_seconds)


if __name__ == "__main__":
    main()
