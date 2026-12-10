import datetime as dt
import json

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from hub import auth, config, db, ingest, limits, times, worker
from hub.tests.conftest import add_item, drop, form_tokens


def future_kst(hours=24, hhmm=None):
    t = times.now() + dt.timedelta(hours=hours)
    if hhmm:
        t = times.at_kst(times.kst(t).date(), hhmm)
    return times.to_kst_local(t)


def accept(client, item_id, channel="ch1", at=None, mode="schedule", **extra):
    csrf, nonce = form_tokens(client, item_id)
    data = {"csrf": csrf, "nonce": nonce, "action": "accept", "channel": channel, "title": "Hello",
            "description": "", "tags": "cat", "mode": mode, "publish_at": at or future_kst(30, "19:00")}
    data.update(extra)
    return client.post(f"/item/{item_id}", data=data, follow_redirects=False)


# ───────── ingest ─────────
def test_part_files_ignored(hub, videos):
    drop(videos["testsrc"], "2026-12-01_a", part=True)
    assert ingest.run_once(hub) == []
    assert hub.execute("SELECT COUNT(*) FROM items").fetchone()[0] == 0
    s = config.get()
    (s.incoming / "2026-12-01_a.mp4.part").rename(s.incoming / "2026-12-01_a.mp4")
    assert ingest.run_once(hub) == []  # json 이 아직 .part → 안 집음
    (s.incoming / "2026-12-01_a.json.part").rename(s.incoming / "2026-12-01_a.json")
    assert ingest.run_once(hub) == ["2026-12-01_a"]
    it = db.item(hub, "2026-12-01_a")
    assert it["state"] == "pending" and it["duration"] > 2
    folder = s.data_dir / it["folder"]
    assert (folder / "preview.mp4").exists() and (folder / "thumb.jpg").exists()
    assert len(json.loads(it["dhash_json"])) >= 3


def test_same_sha256_is_duplicate(hub, videos):
    add_item(hub, videos["testsrc"], "2026-12-01_a")
    b = add_item(hub, videos["testsrc"], "2026-12-01_b")
    assert b["state"] == "duplicate" and b["dup_of"] == "2026-12-01_a"


def test_sha256_mismatch_goes_to_bad(hub, videos):
    drop(videos["testsrc"], "2026-12-01_a", sha256="0" * 64)
    ingest.run_once(hub)
    assert db.item(hub, "2026-12-01_a") is None
    assert (config.get().incoming / "_bad" / "2026-12-01_a.mp4").exists()


def test_near_duplicate_warning(hub, videos, tmp_path):
    import subprocess
    from hub import media
    add_item(hub, videos["testsrc"], "2026-12-01_a")
    re_enc = tmp_path / "re.mp4"  # 다시 인코딩한 같은 영상 → sha 다름, 프레임은 같음
    subprocess.run([media.FFMPEG, "-y", "-v", "error", "-i", str(videos["testsrc"]), "-c:v", "libx264", "-crf", "35",
                    "-c:a", "copy", str(re_enc)], check=True)
    b = add_item(hub, re_enc, "2026-12-01_b")
    assert b["state"] == "pending" and b["near_dup_of"] == "2026-12-01_a"
    c = add_item(hub, videos["mandel"], "2026-12-01_c")
    assert c["near_dup_of"] is None


# ───────── 수락 멱등 ─────────
def test_accept_twice_makes_one_job(client, hub, videos):
    add_item(hub, videos["testsrc"], "2026-12-01_a")
    csrf, nonce = form_tokens(client, "2026-12-01_a")
    _, nonce_tab2 = form_tokens(client, "2026-12-01_a")  # 탭 두 개에 같은 화면
    data = {"csrf": csrf, "nonce": nonce, "action": "accept", "channel": "ch1", "title": "Hi", "tags": "",
            "mode": "schedule", "publish_at": future_kst(30, "19:00")}
    r1 = client.post("/item/2026-12-01_a", data=data, follow_redirects=False)
    r2 = client.post("/item/2026-12-01_a", data=data, follow_redirects=False)  # 같은 nonce 재전송
    assert r1.status_code == 303 and r1.headers["location"].endswith("m=accepted")
    assert r2.headers["location"].endswith("m=already")
    r3 = client.post("/item/2026-12-01_a", data=dict(data, nonce=nonce_tab2), follow_redirects=False)
    assert r3.headers["location"].endswith("m=already")  # 다른 탭의 새 nonce 여도 state 가 pending 이 아님
    assert hub.execute("SELECT COUNT(*) FROM upload_jobs").fetchone()[0] == 1
    assert db.item(hub, "2026-12-01_a")["state"] == "approved"


def test_accept_concurrent_makes_one_job(client, hub, videos):
    from concurrent.futures import ThreadPoolExecutor
    add_item(hub, videos["testsrc"], "2026-12-01_a")
    toks = [form_tokens(client, "2026-12-01_a") for _ in range(6)]
    at = future_kst(30, "19:00")

    def go(t):
        return client.post("/item/2026-12-01_a", follow_redirects=False, data={
            "csrf": t[0], "nonce": t[1], "action": "accept", "channel": "ch1", "title": "Hi", "mode": "schedule",
            "publish_at": at}).headers.get("location", "")
    with ThreadPoolExecutor(6) as ex:
        locs = list(ex.map(go, toks))
    assert sum(x.endswith("m=accepted") for x in locs) == 1
    assert hub.execute("SELECT COUNT(*) FROM upload_jobs").fetchone()[0] == 1


def test_db_unique_guards(hub):
    import sqlite3
    hub.execute("INSERT INTO upload_jobs(item_id, channel) VALUES('x','ch1')")
    with pytest.raises(sqlite3.IntegrityError):
        hub.execute("INSERT INTO upload_jobs(item_id, channel) VALUES('x','ch2')")
    hub.execute("INSERT INTO uploads(sha256, item_id) VALUES('s','x')")
    with pytest.raises(sqlite3.IntegrityError):
        hub.execute("INSERT INTO uploads(sha256, item_id) VALUES('s','y')")


def test_duplicate_cannot_be_accepted(client, hub, videos):
    add_item(hub, videos["testsrc"], "2026-12-01_a")
    add_item(hub, videos["testsrc"], "2026-12-01_b")
    r = accept(client, "2026-12-01_b")
    assert r.status_code == 409
    assert hub.execute("SELECT COUNT(*) FROM upload_jobs").fetchone()[0] == 0


# ───────── 상한·예약 시각 ─────────
def test_cap_exceeded_offers_next_slot(client, hub, videos):
    hub.execute("UPDATE channels SET daily_cap=1 WHERE id='ch1'")  # 기본은 0(제한 없음), 상한 검사는 직접 걸어서
    add_item(hub, videos["testsrc"], "2026-12-01_a")
    add_item(hub, videos["mandel"], "2026-12-01_b")
    at = future_kst(30, "19:00")
    assert accept(client, "2026-12-01_a", "ch1", at).status_code == 303
    r = accept(client, "2026-12-01_b", "ch1", at)  # 같은 채널 같은 날 → 상한 1편
    assert r.status_code == 409
    assert "하루 상한" in r.text and "다음 빈 시간" in r.text
    sug = limits.suggest(hub, "ch1", times.parse_kst_local(at), exclude="2026-12-01_b")
    assert times.kst(sug).date() > times.kst(times.parse_kst_local(at)).date()
    assert db.item(hub, "2026-12-01_b")["state"] == "pending"
    # 다른 채널이지만 6시간 안 → 간격 규칙은 같은 채널만이라 통과
    assert accept(client, "2026-12-01_b", "ch2", at).status_code == 303


def test_zero_cap_means_unlimited(client, hub, videos):
    hub.execute("UPDATE channels SET daily_cap=0 WHERE id='ch1'")
    db.kv_set(hub, "global_daily_cap", 0)
    db.kv_set(hub, "min_gap_hours", 0)
    add_item(hub, videos["testsrc"], "2026-12-01_a")
    add_item(hub, videos["mandel"], "2026-12-01_b")
    at = future_kst(30, "19:00")
    assert accept(client, "2026-12-01_a", "ch1", at).status_code == 303
    assert accept(client, "2026-12-01_b", "ch1", at).status_code == 303  # 같은 채널 같은 날도 통과


def test_global_cap(client, hub, videos):
    db.kv_set(hub, "global_daily_cap", 1)
    add_item(hub, videos["testsrc"], "2026-12-01_a")
    add_item(hub, videos["mandel"], "2026-12-01_b")
    at = future_kst(30, "09:00")
    assert accept(client, "2026-12-01_a", "ch1", at).status_code == 303
    r = accept(client, "2026-12-01_b", "ch2", future_kst(30, "21:00"))
    assert r.status_code == 409 and "전체 하루 상한" in r.text


def test_gap_rule(hub):
    hub.execute("INSERT INTO items(id,state,channel,publish_mode,publish_at_utc) VALUES('x','scheduled','ch1','schedule',?)",
                (times.iso(times.at_kst(dt.date(2027, 1, 5), "08:00")),))
    db.kv_set(hub, "global_daily_cap", 9)
    hub.execute("UPDATE channels SET daily_cap=5 WHERE id='ch1'")
    p = limits.problems(hub, "ch1", times.at_kst(dt.date(2027, 1, 5), "12:00"))
    assert any("간격" in x for x in p)
    assert limits.problems(hub, "ch1", times.at_kst(dt.date(2027, 1, 5), "14:00")) == []


def test_schedule_time_checks(client, hub, videos):
    # 한국 시간 입력 → UTC 저장
    assert times.parse_kst_local("2026-12-01T19:00") == dt.datetime(2026, 12, 1, 10, 0, tzinfo=dt.timezone.utc)
    add_item(hub, videos["testsrc"], "2026-12-01_a")
    soon = times.to_kst_local(times.now() + dt.timedelta(minutes=10))
    r = accept(client, "2026-12-01_a", at=soon)
    assert r.status_code == 422 and "30분" in r.text
    r = accept(client, "2026-12-01_a", at="not-a-date")
    assert r.status_code == 422
    r = accept(client, "2026-12-01_a", at=future_kst(30, "19:00"))
    assert r.status_code == 303
    it = db.item(hub, "2026-12-01_a")
    assert it["publish_at_utc"].endswith("+00:00") and times.fmt_kst(it["publish_at_utc"]).endswith("19:00")


def test_title_over_100_blocked(client, hub, videos):
    add_item(hub, videos["testsrc"], "2026-12-01_a")
    r = accept(client, "2026-12-01_a", title="x" * 101)
    assert r.status_code == 422 and "100자" in r.text


# ───────── 보안 ─────────
def test_post_without_csrf_rejected(client, hub, videos):
    add_item(hub, videos["testsrc"], "2026-12-01_a")
    _, nonce = form_tokens(client, "2026-12-01_a")
    r = client.post("/item/2026-12-01_a", data={"nonce": nonce, "action": "reject"}, follow_redirects=False)
    assert r.status_code == 403
    csrf, nonce = form_tokens(client, "2026-12-01_a")
    r = client.post("/item/2026-12-01_a", data={"csrf": csrf, "nonce": nonce, "action": "reject"},
                    headers={"Origin": "https://evil.example"}, follow_redirects=False)
    assert r.status_code == 403
    assert db.item(hub, "2026-12-01_a")["state"] == "pending"


def test_no_jwt_403_outside_dev(hub, monkeypatch):
    from fastapi.testclient import TestClient
    from hub.web import app
    monkeypatch.delenv("HUB_DEV")
    config.reset()
    c = TestClient(app, base_url="http://127.0.0.1:8090", client=("127.0.0.1", 50000))
    assert c.get("/").status_code == 403
    assert c.get("/health").status_code == 200
    # 개발 모드여도 cloudflared 를 거친 요청(Cf- 헤더)은 우회 안 됨
    monkeypatch.setenv("HUB_DEV", "1")
    config.reset()
    assert c.get("/", headers={"Cf-Connecting-Ip": "1.2.3.4"}).status_code == 403
    # 개발 모드여도 127.0.0.1 이 아니면 우회 안 됨
    c2 = TestClient(app, base_url="http://127.0.0.1:8090", client=("10.0.0.5", 50000))
    assert c2.get("/").status_code == 403


def test_valid_access_jwt(hub, monkeypatch):
    from fastapi.testclient import TestClient
    from hub.web import app
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    monkeypatch.delenv("HUB_DEV")
    monkeypatch.setenv("HUB_CF_TEAM_DOMAIN", "team.cloudflareaccess.com")
    monkeypatch.setenv("HUB_CF_AUD", "aud123")
    monkeypatch.setenv("HUB_ALLOWED_EMAILS", "me@example.com")
    config.reset()

    class K:
        def get_signing_key_from_jwt(self, token):
            return type("S", (), {"key": key.public_key()})()
    monkeypatch.setattr(auth, "_jwks_client", lambda team: K())
    now = int(times.now().timestamp())

    def tok(email, aud="aud123"):
        return jwt.encode({"email": email, "aud": aud, "iss": "https://team.cloudflareaccess.com",
                           "iat": now, "exp": now + 600}, key, algorithm="RS256")
    c = TestClient(app, base_url="http://127.0.0.1:8090", client=("127.0.0.1", 50000))
    assert c.get("/", headers={"Cf-Access-Jwt-Assertion": tok("me@example.com")}).status_code == 200
    assert c.get("/", headers={"Cf-Access-Jwt-Assertion": tok("other@example.com")}).status_code == 403
    assert c.get("/", headers={"Cf-Access-Jwt-Assertion": tok("me@example.com", "wrong")}).status_code == 403


def test_security_headers(client, hub):
    r = client.get("/")
    assert r.status_code == 200
    assert "default-src 'self'" in r.headers["content-security-policy"]
    assert r.headers["x-frame-options"] == "DENY"
    assert r.headers["referrer-policy"] == "same-origin"


def test_range_request_206(client, hub, videos):
    add_item(hub, videos["testsrc"], "2026-12-01_a")
    r = client.get("/media/2026-12-01_a/preview.mp4", headers={"Range": "bytes=0-1"})  # 사파리가 처음 보내는 요청
    assert r.status_code == 206
    assert r.headers["content-range"].startswith("bytes 0-1/")
    assert len(r.content) == 2 and r.headers["accept-ranges"] == "bytes"
    r = client.get("/media/2026-12-01_a/preview.mp4", headers={"Range": "bytes=100-"})
    assert r.status_code == 206
    assert client.get("/media/2026-12-01_a/../hub.db").status_code == 404


# ───────── 가짜 업로더 ─────────
def approve(client, hub, videos, item_id="2026-12-01_a", src="testsrc"):
    add_item(hub, videos[src], item_id)
    assert accept(client, item_id).status_code == 303


def test_fake_upload_success(client, hub, videos):
    approve(client, hub, videos)
    assert worker.run_once(hub, "t") == 1
    it = db.item(hub, "2026-12-01_a")
    assert it["state"] == "scheduled" and it["youtube_video_id"].startswith("FAKE")
    assert it["folder"].startswith("archive/uploaded/")
    assert (config.get().data_dir / it["folder"] / "preview.mp4").exists()
    assert hub.execute("SELECT COUNT(*) FROM uploads WHERE sha256=?", (it["sha256"],)).fetchone()[0] == 1
    jb = db.job(hub, "2026-12-01_a")
    assert jb["bytes_sent"] == jb["bytes_total"] > 0 and jb["resumable_uri"].startswith("fake://")
    assert worker.run_once(hub, "t") == 0  # 다시 안 올림


def test_body_rules():
    s = config.get()
    it = {"id": "x", "title": "T", "description": "d", "tags_json": '["a"]'}
    b = worker.build_body(it, {"category_id": "15"}, s, times.now() + dt.timedelta(days=1))
    assert b["status"]["privacyStatus"] == "private" and b["status"]["publishAt"].endswith("Z")
    assert b["status"]["containsSyntheticMedia"] is True and b["status"]["selfDeclaredMadeForKids"] is False
    assert worker.marker("x") in b["snippet"]["description"] and s.ai_note in b["snippet"]["description"]
    assert worker.build_body(it, None, s, None)["status"]["privacyStatus"] == "public"


@pytest.mark.parametrize("kind", ["transient", "quota", "auth", "bad_request", "upload_limit"])
def test_fake_upload_errors(client, hub, videos, monkeypatch, kind):
    approve(client, hub, videos)
    monkeypatch.setenv("HUB_FAKE_ERROR", kind)
    config.reset()
    worker.run_once(hub, "t")
    it, jb = db.item(hub, "2026-12-01_a"), db.job(hub, "2026-12-01_a")
    now = times.now()
    assert jb["locked_by"] is None
    if kind == "transient":
        assert it["state"] == "approved" and jb["attempts"] == 1
        assert times.parse(jb["next_try_at"]) > now + dt.timedelta(seconds=20)
        assert jb["resumable_uri"]  # 이어 올리기용 세션 주소 남음
        hub.execute("UPDATE upload_jobs SET attempts=5, next_try_at=? WHERE item_id=?", (times.iso(now), it["id"]))
        worker.run_once(hub, "t")
        assert db.item(hub, it["id"])["state"] == "failed"  # 6번째 실패 → failed
    elif kind == "quota":
        assert it["state"] == "approved" and jb["attempts"] == 0
        nxt = times.parse(jb["next_try_at"])
        assert nxt.astimezone(times.PT).hour == 0 and nxt.astimezone(times.PT).minute == 10
        assert db.kv_get(hub, "quota_paused_until") == jb["next_try_at"]
    elif kind == "upload_limit":
        assert it["state"] == "approved"
        assert hub.execute("SELECT paused_until FROM channels WHERE id='ch1'").fetchone()[0] == jb["next_try_at"]
        assert db.kv_get(hub, "quota_paused_until") is None
    elif kind == "auth":
        assert it["state"] == "blocked_auth"
        assert hub.execute("SELECT status FROM channels WHERE id='ch1'").fetchone()[0] == "dead"
        monkeypatch.setenv("HUB_FAKE_ERROR", "")
        config.reset()
        worker.check_tokens(hub)  # 다시 인증되면 approved 로 돌아감
        assert db.item(hub, it["id"])["state"] == "approved"
    elif kind == "bad_request":
        assert it["state"] == "failed" and "400" in it["error"]
        assert jb["attempts"] == 0
        assert worker.run_once(hub, "t") == 0  # 다시 안 함


def test_stale_lock_is_retaken(client, hub, videos):
    approve(client, hub, videos)
    old = times.iso(times.now() - dt.timedelta(minutes=30))
    hub.execute("UPDATE upload_jobs SET locked_by='dead', locked_at=? WHERE item_id='2026-12-01_a'", (old,))
    hub.execute("UPDATE items SET state='uploading' WHERE id='2026-12-01_a'")
    assert worker.run_once(hub, "t") == 1
    assert db.item(hub, "2026-12-01_a")["state"] == "scheduled"


def test_fresh_lock_is_not_retaken(client, hub, videos):
    approve(client, hub, videos)
    hub.execute("UPDATE upload_jobs SET locked_by='other', locked_at=? WHERE item_id='2026-12-01_a'", (times.iso(times.now()),))
    hub.execute("UPDATE items SET state='uploading' WHERE id='2026-12-01_a'")
    assert worker.run_once(hub, "t") == 0


def test_reject_and_restore(client, hub, videos):
    add_item(hub, videos["testsrc"], "2026-12-01_a")
    csrf, nonce = form_tokens(client, "2026-12-01_a")
    client.post("/item/2026-12-01_a", data={"csrf": csrf, "nonce": nonce, "action": "reject"})
    it = db.item(hub, "2026-12-01_a")
    assert it["state"] == "rejected" and it["folder"].startswith("archive/rejected")
    client.post("/archive/2026-12-01_a", data={"csrf": csrf, "action": "restore"})
    it = db.item(hub, "2026-12-01_a")
    assert it["state"] == "pending" and it["folder"].startswith("pending/")
    assert hub.execute("SELECT COUNT(*) FROM audit WHERE item_id='2026-12-01_a' AND action IN ('reject','restore')").fetchone()[0] == 2


def test_pages_render(client, hub, videos):
    add_item(hub, videos["testsrc"], "2026-12-01_a")
    for path in ("/", "/?tab=scheduled", "/?tab=failed", "/archive", "/settings", "/item/2026-12-01_a"):
        assert client.get(path).status_code == 200, path
    assert client.get("/item/nope").status_code == 404


def test_no_token_does_not_fake_upload(client, hub, videos, monkeypatch, tmp_path):
    """12-07: 가짜를 켜지 않았는데 토큰 파일이 없으면 '올라감'이 아니라 blocked_auth, 토큰 점검도 풀어 주지 않음."""
    approve(client, hub, videos)
    monkeypatch.delenv("HUB_FAKE_UPLOAD")
    monkeypatch.setenv("YT_UPLOAD_DIR", str(tmp_path / "no_keys"))
    config.reset()
    worker.run_once(hub, "t")
    it = db.item(hub, "2026-12-01_a")
    assert it["state"] == "blocked_auth" and not it["youtube_video_id"]
    assert it["folder"].startswith("pending/")
    assert hub.execute("SELECT COUNT(*) FROM uploads").fetchone()[0] == 0
    assert worker.check_tokens(hub)["ch1"] == (False, "토큰 파일 없음")
    assert db.item(hub, "2026-12-01_a")["state"] == "blocked_auth"
