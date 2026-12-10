"""허브 추가 기능(11-30): 거절 사유, 올린 뒤 성과, 반복 점수, 예약 달력, 이 컷만 다시, DB 마이그레이션."""
import datetime as dt
import importlib.util
import json
import os
import re
import sqlite3
import subprocess
import sys

import pytest

from hub import cal, config, cuts, db, feedback, media, similar, stats, times, uploader, worker
from hub.tests.conftest import add_item, form_tokens
from hub.tests.test_hub import accept, future_kst


def _load(name):
    spec = importlib.util.spec_from_file_location(name, config.PROJECT / "upload" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def reject(client, item_id, reasons=(), memo=""):
    csrf, nonce = form_tokens(client, item_id)
    data = {"csrf": csrf, "nonce": nonce, "action": "reject", "reasons": list(reasons), "memo": memo}
    return client.post(f"/item/{item_id}", data=data, follow_redirects=False)


# ───────── DB 마이그레이션 ─────────
OLD_ITEMS = """CREATE TABLE items(
  id TEXT PRIMARY KEY, slug TEXT, title TEXT, description TEXT, tags_json TEXT DEFAULT '[]',
  channel TEXT, publish_mode TEXT DEFAULT 'schedule', publish_at_utc TEXT,
  state TEXT NOT NULL, sha256 TEXT, dhash_json TEXT, duration REAL, bytes INTEGER,
  summary TEXT, trend TEXT, cast_json TEXT, folder TEXT,
  dup_of TEXT, near_dup_of TEXT, near_dup_dist REAL, edited_json TEXT DEFAULT '[]',
  created_at TEXT, ingested_at TEXT, decided_at TEXT, uploaded_at TEXT,
  youtube_video_id TEXT, error TEXT, original_deleted INTEGER DEFAULT 0)"""


def test_migration_keeps_old_data(tmp_path, monkeypatch):
    data = tmp_path / "old"
    data.mkdir()
    old = sqlite3.connect(data / "hub.db")
    old.execute(OLD_ITEMS)
    old.execute("CREATE TABLE kv(key TEXT PRIMARY KEY, value TEXT)")
    old.execute("INSERT INTO items(id,state,title) VALUES('2026-11-30_bed','pending','Bed')")
    old.execute("INSERT INTO kv VALUES('global_daily_cap','2')")
    old.commit()
    old.close()
    monkeypatch.setenv("HUB_DATA_DIR", str(data))
    config.reset()
    con = db.init()
    cols = {r["name"] for r in con.execute("PRAGMA table_info(items)")}
    assert {"shots_json", "redo_json"} <= cols
    assert db.item(con, "2026-11-30_bed")["title"] == "Bed"
    assert db.kv_get(con, "global_daily_cap") == "2"  # 기존 설정값 그대로
    assert db.kv_get(con, "repeat_warn_pct") == "45"
    for t in ("rejections", "video_stats"):
        assert con.execute("SELECT name FROM sqlite_master WHERE name=?", (t,)).fetchone()
    db.init()  # 두 번 돌려도 괜찮음
    con.close()
    config.reset()


# ───────── 1. 거절 사유 ─────────
def test_reject_reasons_saved_and_stats(client, hub, videos):
    add_item(hub, videos["testsrc"], "2026-12-01_a")
    add_item(hub, videos["mandel"], "2026-12-01_b")
    page = client.get("/item/2026-12-01_a").text
    assert 'id="reject-sheet"' in page and "캐릭터 깨짐" in page
    r = reject(client, "2026-12-01_a", ["character", "boring", "bogus"], "꼬리가 <두 개>")
    assert r.status_code == 303
    row = hub.execute("SELECT * FROM rejections WHERE item_id='2026-12-01_a'").fetchone()
    assert json.loads(row["reasons_json"]) == ["character", "boring"]  # 모르는 코드는 버림
    assert row["memo"] == "꼬리가 두 개"
    reject(client, "2026-12-01_b", ["boring"])
    sm = feedback.summary(hub)
    counts = {b["code"]: b["n"] for b in sm["bars"]}
    assert sm["total"] == 2 and counts["boring"] == 2 and counts["character"] == 1 and counts["sound"] == 0
    assert sm["notes"][0]["memo"] == "꼬리가 두 개"
    # 30일 지난 것은 통계에서 빠짐
    hub.execute("UPDATE rejections SET at=? WHERE item_id='2026-12-01_b'", (times.iso(times.now() - dt.timedelta(days=31)),))
    assert feedback.summary(hub)["total"] == 1
    html = client.get("/archive").text  # 12-02 화면 개편: 통계는 기록(/archive)으로 옮김, 설정에서는 뺌
    assert "거절 사유 통계" in html and "꼬리가 두 개" in html


def test_rejection_export_and_restore(client, hub, videos):
    add_item(hub, videos["testsrc"], "2026-12-01_a")
    reject(client, "2026-12-01_a", ["scene", "title"], "제목이 길다")
    out, n = feedback.export(hub)
    assert n == 1 and out == config.get().data_dir / "feedback" / "rejections.json"
    data = json.loads(out.read_text(encoding="utf-8"))
    it = data["items"][0]
    assert it["id"] == "2026-12-01_a" and it["slug"] == "a" and it["reasons"] == ["scene", "title"]
    assert it["memo"] == "제목이 길다" and it["rejected_at"].endswith("+09:00")
    assert data["reasons"]["scene"] == "장면 어색"
    # 명령줄
    env = dict(os.environ, PYTHONIOENCODING="utf-8")  # HUB_DATA_DIR 는 시험 폴더 그대로
    res = subprocess.run([sys.executable, "-m", "hub.feedback", "export"], cwd=config.PROJECT, env=env,
                         capture_output=True, text=True, encoding="utf-8")
    assert res.returncode == 0 and "1건" in res.stdout
    # 대기로 되돌리면 그 거절은 없던 일
    csrf = re.search(r'name="csrf" value="([^"]+)"', client.get("/archive").text).group(1)
    client.post("/archive/2026-12-01_a", data={"csrf": csrf, "action": "restore"})
    assert hub.execute("SELECT COUNT(*) FROM rejections").fetchone()[0] == 0


# ───────── 2. 올린 뒤 성과 ─────────
def uploaded(client, hub, videos, item_id="2026-12-01_a", src="testsrc", mode="now"):
    add_item(hub, videos[src], item_id)
    assert accept(client, item_id, mode=mode).status_code == 303
    worker.run_once(hub, "t")
    return db.item(hub, item_id)


def test_stats_fetched_at_24h_and_72h(client, hub, videos, monkeypatch):
    monkeypatch.setenv("HUB_STATS_HOURS", "0.01,0.02")  # 36초, 72초
    config.reset()
    it = uploaded(client, hub, videos)
    assert it["state"] == "uploaded"
    assert stats.due(hub) == []  # 아직 이름
    past = times.iso(times.now() - dt.timedelta(seconds=40))
    hub.execute("UPDATE items SET uploaded_at=? WHERE id=?", (past, it["id"]))
    worker.run_once(hub, "t")
    rows = stats.for_items(hub, [it["id"]])[it["id"]]
    assert rows["24h"]["status"] == "ok" and "72h" not in rows
    hub.execute("UPDATE items SET uploaded_at=? WHERE id=?", (times.iso(times.now() - dt.timedelta(seconds=80)), it["id"]))
    worker.run_once(hub, "t")
    rows = stats.for_items(hub, [it["id"]])[it["id"]]
    assert rows["72h"]["views"] > rows["24h"]["views"] > 0
    assert rows["72h"]["likes"] >= 0 and rows["72h"]["comments"] >= 0
    worker.run_once(hub, "t")  # 다 가져온 것은 다시 안 부름
    assert stats.due(hub) == []
    html = client.get(f"/item/{it['id']}").text
    assert "공개 뒤 성과" in html and f"{rows['72h']['views']:,}" in html
    card = client.get("/?tab=uploaded").text
    assert f"{rows['24h']['views']:,}" in card
    perf = stats.channel_summary(hub)["ch1"]
    assert perf["best"]["id"] == it["id"] and perf["avg"]["72h"][0] == rows["72h"]["views"]
    assert "채널별 성과" in client.get("/archive").text


def test_stats_base_is_publish_time_for_scheduled(client, hub, videos, monkeypatch):
    monkeypatch.setenv("HUB_STATS_HOURS", "0.01,0.02")
    config.reset()
    it = uploaded(client, hub, videos, mode="schedule")
    assert it["state"] == "scheduled"
    hub.execute("UPDATE items SET uploaded_at=? WHERE id=?", (times.iso(times.now() - dt.timedelta(hours=5)), it["id"]))
    assert stats.due(hub) == []  # 공개 전(비공개 예약)이라 아직


def test_stats_batches_of_50(hub, monkeypatch):
    calls = []

    def fake_stats(self, channel, ids, stage_of=None):
        calls.append(len(ids))
        return {v: {"views": 1, "likes": 0, "comments": 0} for v in ids}
    monkeypatch.setattr(uploader.FakeUploader, "video_stats", fake_stats)
    old = times.iso(times.now() - dt.timedelta(hours=30))
    for i in range(120):
        hub.execute("INSERT INTO items(id,state,channel,publish_mode,uploaded_at,youtube_video_id) VALUES(?,?,?,?,?,?)",
                    (f"x{i}", "uploaded", "ch1", "now", old, f"V{i}"))
    assert stats.run_due(hub) == 120
    assert calls == [50, 50, 20]


def test_stats_no_scope_fake(client, hub, videos, monkeypatch):
    it = uploaded(client, hub, videos)
    monkeypatch.setenv("HUB_FAKE_STATS", "no_scope")
    monkeypatch.setenv("HUB_STATS_HOURS", "0.01,0.02")
    config.reset()
    hub.execute("UPDATE items SET uploaded_at=? WHERE id=?", (times.iso(times.now() - dt.timedelta(minutes=5)), it["id"]))
    worker.run_once(hub, "t")
    assert stats.for_items(hub, [it["id"]])[it["id"]]["no_scope"]
    assert "통계 권한 없음" in client.get(f"/item/{it['id']}").text
    assert "통계 권한 없음" in client.get("/?tab=uploaded").text


def test_real_uploader_skips_without_readonly_scope(hub, tmp_path, monkeypatch):
    keys = tmp_path / "keys"
    keys.mkdir()
    (keys / "token_ch1.json").write_text(json.dumps({
        "token": "x", "refresh_token": "r", "client_id": "c", "client_secret": "s",
        "token_uri": "https://oauth2.googleapis.com/token",
        "scopes": ["https://www.googleapis.com/auth/youtube.upload"]}), encoding="utf-8")
    monkeypatch.setenv("YT_UPLOAD_DIR", str(keys))
    monkeypatch.delenv("HUB_FAKE_UPLOAD")
    config.reset()
    up = uploader.for_channel("ch1")
    assert up.mode == "real"
    with pytest.raises(uploader.UploadError) as e:  # 네트워크 부르기 전에 막힘
        up.video_stats("ch1", ["abc"])
    assert e.value.kind == "no_scope"


def test_oauth_scopes_include_readonly():
    src = (config.PROJECT / "upload" / "yt_upload_test.py").read_text(encoding="utf-8")
    assert "https://www.googleapis.com/auth/youtube.readonly" in src
    assert "https://www.googleapis.com/auth/youtube.upload" in src


# ───────── 3. 반복 콘텐츠 점수 ─────────
def test_similarity_scores(client, hub, videos, tmp_path):
    assert similar.jaccard(similar.tokens("Biscuit steals the bed"), similar.tokens("Biscuit steals the bone")) == 0.5
    assert {"침대", "대를"} <= similar.tokens("침대를")  # 한국어는 2글자씩
    add_item(hub, videos["testsrc"], "2026-12-01_a")
    re_enc = tmp_path / "re.mp4"  # 같은 그림 다시 인코딩
    subprocess.run([media.FFMPEG, "-y", "-v", "error", "-i", str(videos["testsrc"]), "-c:v", "libx264", "-crf", "35",
                    "-c:a", "copy", str(re_enc)], check=True)
    add_item(hub, re_enc, "2026-12-01_b")
    add_item(hub, videos["smpte"], "2026-12-01_c")
    hub.execute("UPDATE items SET title='Biscuit steals the big bed', summary='비스킷이 침대를 훔침' WHERE id IN ('2026-12-01_a','2026-12-01_b')")
    hub.execute("UPDATE items SET title='Moose bakes a cake', summary='무스가 케이크를 구움' WHERE id='2026-12-01_c'")
    top = similar.top(hub, db.item(hub, "2026-12-01_b"))
    assert [x["id"] for x in top][:2] == ["2026-12-01_a", "2026-12-01_c"]
    assert top[0]["pct"] >= 90 and top[1]["pct"] < 40 and len(top) == 2
    html = client.get("/item/2026-12-01_b").text
    assert "최근 편과 많이 닮음" in html and "simbox is-warn" in html
    assert "최근 10편과 닮은 정도" in client.get("/item/2026-12-01_c").text  # 기준 아래: 노란 경고 없음
    assert "닮음 " in client.get("/").text
    # 경고만, 수락은 그대로 (b 는 프레임이 같아 near-dup 확인 체크만 필요)
    assert accept(client, "2026-12-01_b", near_ok="1").status_code == 303


def test_similarity_only_recent_10_and_threshold_setting(client, hub):
    for i in range(12):
        hub.execute("INSERT INTO items(id,state,title,summary,ingested_at) VALUES(?,?,?,?,?)",
                    (f"e{i:02d}", "uploaded" if i % 2 else "scheduled", f"Episode {i}", "", f"2026-11-{i + 1:02d}"))
    hub.execute("INSERT INTO items(id,state,title,ingested_at) VALUES('r','rejected','x','2026-11-30')")
    hub.execute("INSERT INTO items(id,state,title,ingested_at) VALUES('new','pending','Episode new','2026-12-01')")
    ids = {r["id"] for r in similar.recent(hub, exclude="new")}
    assert len(ids) == 10 and "r" not in ids and "e00" not in ids and "e11" in ids
    csrf = re.search(r'name="csrf" value="([^"]+)"', client.get("/settings").text).group(1)
    client.post("/settings", data={"csrf": csrf, "action": "global", "global_daily_cap": "3", "min_gap_hours": "6",
                                   "repeat_warn_pct": "70"})
    assert similar.warn_pct(hub) == 70


# ───────── 4. 예약 달력 ─────────
def test_calendar_cells(client, hub, videos):
    hub.execute("UPDATE channels SET default_time='19:00', daily_cap=1 WHERE id='ch1'")  # 기본은 0(제한 없음)
    d1 = times.kst(times.now()).date() + dt.timedelta(days=1)
    d2 = d1 + dt.timedelta(days=1)
    hub.execute("INSERT INTO items(id,state,channel,publish_mode,publish_at_utc,title) VALUES('s1','scheduled','ch1','schedule',?,'Sched one')",
                (times.iso(times.at_kst(d1, "19:00")),))
    hub.execute("INSERT INTO items(id,state,channel,publish_mode,publish_at_utc,title) VALUES('s2','uploaded','ch2','schedule',?,'Up two')",
                (times.iso(times.at_kst(d2, "09:00")),))
    g = cal.build(hub, d1)
    c1 = g["days"][0]["cells"][0]
    assert c1["ch"]["id"] == "ch1" and c1["kind"] == "cap" and c1["placed"][0]["id"] == "s1"
    assert g["days"][1]["cells"][1]["placed"][0]["id"] == "s2"
    # 하루 상한을 풀면 다음 날 같은 시각은 간격 규칙만 남음
    hub.execute("UPDATE channels SET daily_cap=5 WHERE id='ch2'")
    hub.execute("UPDATE channels SET default_time='13:00' WHERE id='ch2'")
    assert cal.build(hub, d2)["days"][0]["cells"][1]["kind"] == "gap"
    assert cal.build(hub, d1)["days"][1]["cells"][0]["kind"] == "free"  # 12-01 채널 2개로: ch3 대신 ch1 의 다음 날
    past = cal.build(hub, times.kst(times.now()).date() - dt.timedelta(days=3))
    assert past["days"][0]["cells"][0]["kind"] == "past"
    html = client.get("/calendar").text
    assert "Sched one" in html and "채널 상한" in html and "slot-pick" not in html


def test_calendar_pick_fills_item_form(client, hub, videos):
    add_item(hub, videos["testsrc"], "2026-12-01_a")
    html = client.get("/item/2026-12-01_a").text
    assert "/calendar?item=2026-12-01_a" in html
    cal_html = client.get("/calendar?item=2026-12-01_a").text
    links = re.findall(r'href="(/item/2026-12-01_a\?pick_ch=[^"]+)"', cal_html)
    assert links, "빈 칸 링크"
    link = links[0].replace("&amp;", "&")
    ch = re.search(r"pick_ch=(\w+)", link).group(1)
    at = re.search(r"pick_at=([^&]+)", link).group(1).replace("%3A", ":")
    page = client.get(link).text
    assert "달력에서 고른 칸을 채움" in page
    assert re.search(rf'value="{ch}" checked', page) and f'value="{at}"' in page
    assert db.item(hub, "2026-12-01_a")["channel"] is None  # GET 은 저장하지 않음
    # 그대로 수락하면 통과
    assert accept(client, "2026-12-01_a", channel=ch, at=at).status_code == 303
    # 이미 수락된 것은 달력에서 고르기 불가
    assert "slot-pick" not in client.get("/calendar?item=2026-12-01_a").text


# ───────── 5. 이 컷만 다시 ─────────
SHOTS = [{"no": 1, "id": "01_hook", "start": 0.0, "end": 1.0}, {"no": 2, "id": "02_plan", "start": 1.0, "end": 2.0},
         {"no": 3, "id": "03_twist", "start": 2.0, "end": 3.0}]


def test_cut_list_from_meta_and_fallback(client, hub, videos):
    add_item(hub, videos["testsrc"], "2026-12-01_a")
    hub.execute("UPDATE items SET shots_json=? WHERE id='2026-12-01_a'", (json.dumps(SHOTS),))
    from hub.tests.conftest import drop
    from hub import ingest
    drop(videos["mandel"], "2026-12-01_m", shots=SHOTS)  # 메타로 들어온 컷 정보
    ingest.run_once(hub)
    assert json.loads(db.item(hub, "2026-12-01_m")["shots_json"])[1]["id"] == "02_plan"
    html = client.get("/item/2026-12-01_a").text
    assert "02_plan" in html and "컷 3개" in html
    r = client.get("/media/2026-12-01_a/cut/2.jpg")
    assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg" and r.content[:2] == b"\xff\xd8"
    assert client.get("/media/2026-12-01_a/cut/9.jpg").status_code == 404
    add_item(hub, videos["smpte"], "2026-12-01_b")  # 컷 정보 없음 → 균등
    c = cuts.for_item(db.item(hub, "2026-12-01_b"))
    assert c and all(x["approx"] for x in c) and c[-1]["end"] == pytest.approx(db.item(hub, "2026-12-01_b")["duration"])
    assert "등분한 구간" in client.get("/item/2026-12-01_b").text


def test_redo_request_flow(client, hub, videos):
    add_item(hub, videos["testsrc"], "2026-12-01_a")
    hub.execute("UPDATE items SET shots_json=? WHERE id='2026-12-01_a'", (json.dumps(SHOTS),))
    html = client.get("/item/2026-12-01_a").text
    csrf = re.search(r'name="csrf" value="([^"]+)"', html).group(1)
    nonce = re.search(r'action="/item/2026-12-01_a/redo".*?name="nonce" value="([^"]+)"', html, re.S).group(1)
    r = client.post("/item/2026-12-01_a/redo", data={"csrf": csrf, "nonce": nonce}, follow_redirects=False)
    assert r.status_code == 422 and db.item(hub, "2026-12-01_a")["state"] == "pending"  # 컷을 안 고름
    html = r.text
    nonce = re.search(r'action="/item/2026-12-01_a/redo".*?name="nonce" value="([^"]+)"', html, re.S).group(1)
    r = client.post("/item/2026-12-01_a/redo", follow_redirects=False, data={
        "csrf": csrf, "nonce": nonce, "cut": ["3", "1", "x"], "reason_1": "꼬리가 둘", "reason_3": "", "reason_2": "안 고름"})
    assert r.status_code == 303 and r.headers["location"].endswith("m=redo")
    it = db.item(hub, "2026-12-01_a")
    assert it["state"] == "redo" and it["folder"].startswith("archive/redo/")
    req = json.loads((config.get().data_dir / "redo" / "2026-12-01_a.json").read_text(encoding="utf-8"))
    assert req["slug"] == "a" and [c["no"] for c in req["cuts"]] == [1, 3]
    assert req["cuts"][0]["reason"] == "꼬리가 둘" and req["cuts"][0]["id"] == "01_hook"
    assert "2026-12-01_a" not in client.get("/").text  # 대기에서 빠짐
    assert "2026-12-01_a" in client.get("/?tab=redo").text
    assert "다시 뽑기 요청" in client.get("/archive").text and "다시 뽑기 요청" in client.get("/item/2026-12-01_a").text
    # 같은 nonce 재전송 → 무시
    r = client.post("/item/2026-12-01_a/redo", data={"csrf": csrf, "nonce": nonce, "cut": "1"}, follow_redirects=False)
    assert r.headers["location"].endswith("m=already")
    # 되돌리기 → 대기, 요청 파일 지움
    client.post("/archive/2026-12-01_a", data={"csrf": csrf, "action": "restore"})
    it = db.item(hub, "2026-12-01_a")
    assert it["state"] == "pending" and it["redo_json"] is None
    assert not (config.get().data_dir / "redo" / "2026-12-01_a.json").exists()


def test_push_meta_shot_times(tmp_path):
    push = _load("push")
    ep = tmp_path / "ep"
    for sid, n, fps in (("01_a", 80, None), ("02_b", 160, 32)):
        d = ep / "clips" / sid
        d.mkdir(parents=True)
        for k in range(n):
            (d / f"{k:04d}.png").write_bytes(b"")
        if fps:
            (d / "fps.txt").write_text(str(fps))
    shots = [{"id": "01_a"}, {"id": "02_b", "cut": [1, 4], "speed": 1.5}]
    got = push.shot_times(ep, shots)
    assert got == [{"no": 1, "id": "01_a", "start": 0.0, "end": 5.0}, {"no": 2, "id": "02_b", "start": 5.0, "end": 7.0}]
    assert all(c["start"] is None for c in push.shot_times(ep, shots + [{"id": "03_missing"}]))  # 하나라도 모르면 비움


def test_pull_redo_local(tmp_path, capsys):
    pull = _load("pull_redo")
    src, work = tmp_path / "redo", tmp_path / "work"
    src.mkdir()
    (work / "bed").mkdir(parents=True)
    req = {"request_id": "2026-11-30_bed@1", "id": "2026-11-30_bed", "slug": "bed", "cuts": [{"no": 2, "id": "02_ball", "reason": "공이 둘"}]}
    (src / "2026-11-30_bed.json").write_text(json.dumps(req, ensure_ascii=False), encoding="utf-8")
    (src / "2026-11-30_ghost.json").write_text(json.dumps(dict(req, slug="ghost", request_id="g@1")), encoding="utf-8")
    assert pull.main(["--local-dir", str(src), "--work-dir", str(work), "--dry-run"]) == [work / "bed" / "_redo.json"]
    assert not (work / "bed" / "_redo.json").exists()  # dry-run 은 안 씀
    done = pull.main(["--local-dir", str(src), "--work-dir", str(work)])
    out = json.loads((work / "bed" / "_redo.json").read_text(encoding="utf-8"))
    assert done and out["cuts"][0]["no"] == 2 and out["pulled_at"]
    assert not (work / "ghost").exists()  # 편 폴더가 없으면 만들지 않음
    assert pull.main(["--local-dir", str(src), "--work-dir", str(work)]) == []  # 같은 요청은 한 번만
    assert (src / "2026-11-30_bed.json").exists()  # 원본 요청은 그대로


def test_pull_redo_remote_dry_run(tmp_path, capsys, monkeypatch):
    pull = _load("pull_redo")
    monkeypatch.delenv("PUSH_HOST", raising=False)
    monkeypatch.setenv("PUSH_SSH_KEY", str(tmp_path / "nokey"))
    called = []
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: called.append(a))
    assert pull.main(["--dry-run", "--work-dir", str(tmp_path)]) == []
    out = capsys.readouterr().out
    assert "sftp -b" in out and "<PUSH_HOST>" in out and "-get pet-shorts-hub/data/redo/*.json" in out
    assert called == []  # 아무것도 실행 안 함
