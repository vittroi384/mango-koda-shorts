"""12-01 추가: 채널별 고정 값, 인스타 같이 올리기, 틱톡 묶음."""
import datetime as dt
import re

from hub import bundle, config, crosspost, db, media, times, worker
from hub.tests.conftest import add_item, form_tokens
from hub.tests.test_hub import accept, future_kst


def run_worker(hub):
    return worker.run_once(hub, "test")


def due_now(hub, item_id):
    hub.execute("UPDATE crossposts SET next_try_at=? WHERE item_id=?", (times.iso(times.now() - dt.timedelta(seconds=1)), item_id))


# ───────── 채널별 고정 값 ─────────
def test_body_per_channel(hub, videos):
    it = add_item(hub, videos["testsrc"], "2026-12-01_a")
    s = config.get()
    hub.execute("UPDATE items SET channel='ch1', description='hi' WHERE id=?", (it["id"],))
    b1 = worker.build_body(db.item(hub, it["id"]), None, s, None)
    assert b1["status"]["containsSyntheticMedia"] is True and b1["snippet"]["defaultLanguage"] == "en"
    assert s.ai_note in b1["snippet"]["description"]
    hub.execute("UPDATE items SET channel='ch2' WHERE id=?", (it["id"],))
    b2 = worker.build_body(db.item(hub, it["id"]), None, s, None)
    assert b2["status"]["containsSyntheticMedia"] is False and b2["snippet"]["defaultLanguage"] == "ko"
    assert s.ai_note not in b2["snippet"]["description"]


def test_only_config_channels_shown(hub):
    hub.execute("INSERT INTO channels(id,title) VALUES('ch9','옛 채널')")
    assert [c["id"] for c in db.channels(hub)] == ["ch1", "ch2"]


# ───────── 인스타 ─────────
def test_ig_flow_now(hub, client, videos):
    add_item(hub, videos["testsrc"], "2026-12-01_a")
    assert accept(client, "2026-12-01_a", "ch1", mode="now", ig="1").status_code == 303
    assert crosspost.get(hub, "2026-12-01_a")["state"] == "waiting"
    run_worker(hub)  # 유튜브(가짜) 업로드 → 인스타 ready → 같은 바퀴에서 컨테이너까지
    cp = crosspost.get(hub, "2026-12-01_a")
    assert cp["state"] == "processing" and cp["container_id"].startswith("FAKECT")
    due_now(hub, "2026-12-01_a")
    crosspost.run_due(hub)
    cp = crosspost.get(hub, "2026-12-01_a")
    assert cp["state"] == "done" and cp["remote_id"].startswith("FAKEIG")
    html = client.get("/item/2026-12-01_a").text
    assert "인스타 릴스" in html and "게시됨" in html


def test_ig_waits_for_schedule(hub, client, videos):
    add_item(hub, videos["testsrc"], "2026-12-01_a")
    accept(client, "2026-12-01_a", "ch1", at=future_kst(30, "19:00"), ig="1")
    run_worker(hub)
    cp = crosspost.get(hub, "2026-12-01_a")
    it = db.item(hub, "2026-12-01_a")
    assert it["state"] == "scheduled" and cp["state"] == "ready"
    assert cp["next_try_at"] == it["publish_at_utc"]  # 유튜브 공개 시각에 시작


def test_ig_off_or_wrong_channel(hub, client, videos):
    add_item(hub, videos["testsrc"], "2026-12-01_a")
    add_item(hub, videos["smpte"], "2026-12-01_b")
    accept(client, "2026-12-01_a", "ch1", mode="now")  # 체크 안 함
    accept(client, "2026-12-01_b", "ch2", mode="now", ig="1")  # 클립 채널은 인스타 꺼짐
    assert crosspost.get(hub, "2026-12-01_a") is None and crosspost.get(hub, "2026-12-01_b") is None


def test_ig_checkbox_rendered_only_for_ig_channel(client, hub, videos):
    add_item(hub, videos["testsrc"], "2026-12-01_a")
    html = client.get("/item/2026-12-01_a").text
    assert re.search(r'class="ig-check" data-for-ch="ch1"', html)
    assert 'class="ig-check" data-for-ch="ch2"' not in html


def test_ig_bad_request_then_retry(hub, client, videos, monkeypatch):
    add_item(hub, videos["testsrc"], "2026-12-01_a")
    accept(client, "2026-12-01_a", "ch1", mode="now", ig="1")
    monkeypatch.setenv("HUB_FAKE_IG_ERROR", "bad_request")
    config.reset()
    run_worker(hub)
    cp = crosspost.get(hub, "2026-12-01_a")
    assert cp["state"] == "failed" and "400" in cp["error"]
    assert db.item(hub, "2026-12-01_a")["state"] == "uploaded"  # 유튜브는 그대로 성공
    monkeypatch.delenv("HUB_FAKE_IG_ERROR")
    config.reset()
    csrf = re.search(r'name="csrf" value="([^"]+)"', client.get("/item/2026-12-01_a").text).group(1)
    r = client.post("/item/2026-12-01_a/ig", data={"csrf": csrf}, follow_redirects=False)
    assert r.status_code == 303 and "ig_retry" in r.headers["location"]
    run_worker(hub)
    assert crosspost.get(hub, "2026-12-01_a")["state"] == "processing"


def test_ig_transient_backoff_and_auth(hub, client, videos, monkeypatch):
    add_item(hub, videos["testsrc"], "2026-12-01_a")
    accept(client, "2026-12-01_a", "ch1", mode="now", ig="1")
    monkeypatch.setenv("HUB_FAKE_IG_ERROR", "transient")
    config.reset()
    run_worker(hub)
    cp = crosspost.get(hub, "2026-12-01_a")
    assert cp["state"] == "ready" and cp["attempts"] == 1 and times.parse(cp["next_try_at"]) > times.now()
    monkeypatch.setenv("HUB_FAKE_IG_ERROR", "auth")
    config.reset()
    due_now(hub, "2026-12-01_a")
    crosspost.run_due(hub)
    assert crosspost.get(hub, "2026-12-01_a")["state"] == "blocked_auth"
    assert crosspost.unblock_auth(hub, "ch1") == 1


def test_ig_container_error_retries(hub, client, videos, monkeypatch):
    add_item(hub, videos["testsrc"], "2026-12-01_a")
    accept(client, "2026-12-01_a", "ch1", mode="now", ig="1")
    monkeypatch.setenv("HUB_FAKE_IG_ERROR", "container_error")
    config.reset()
    run_worker(hub)
    due_now(hub, "2026-12-01_a")
    crosspost.run_due(hub)
    cp = crosspost.get(hub, "2026-12-01_a")
    assert cp["state"] == "ready" and cp["container_id"] is None and "ERROR" in cp["error"]


def test_reject_cancels_ig(hub, client, videos):
    add_item(hub, videos["testsrc"], "2026-12-01_a")
    crosspost.add(hub, "2026-12-01_a", "ch1")
    csrf, nonce = form_tokens(client, "2026-12-01_a")
    client.post("/item/2026-12-01_a", data={"csrf": csrf, "nonce": nonce, "action": "reject", "title": "x"})
    assert crosspost.get(hub, "2026-12-01_a")["state"] == "cancelled"


def test_pub_url_guard(hub, client, videos):
    add_item(hub, videos["testsrc"], "2026-12-01_a")
    crosspost.add(hub, "2026-12-01_a", "ch1")
    path = crosspost.public_url("2026-12-01_a").split("8090", 1)[1]
    assert client.get(path).status_code == 404  # waiting 이면 아직 안 열림
    hub.execute("UPDATE crossposts SET state='processing'")
    r = client.get(path)
    assert r.status_code == 200 and r.headers["content-type"] == "video/mp4" and "hub_sid" not in r.headers.get("set-cookie", "")
    assert client.get(path.replace(path.rsplit("/", 1)[1], "0" * 40 + ".mp4")).status_code == 404  # 서명 틀림
    exp = int((times.now() - dt.timedelta(minutes=1)).timestamp())
    assert client.get(f"/pub/2026-12-01_a/{exp}/{crosspost.sign('2026-12-01_a', exp)}.mp4").status_code == 404  # 지남
    far = int((times.now() + dt.timedelta(days=3)).timestamp())
    assert client.get(f"/pub/2026-12-01_a/{far}/{crosspost.sign('2026-12-01_a', far)}.mp4").status_code == 404  # 너무 먼 만료
    hub.execute("UPDATE crossposts SET state='done'")
    assert client.get(path).status_code == 404


def test_pub_skips_login_but_others_do_not(hub, client, videos, monkeypatch):
    add_item(hub, videos["testsrc"], "2026-12-01_a")
    crosspost.add(hub, "2026-12-01_a", "ch1")
    hub.execute("UPDATE crossposts SET state='processing'")
    path = crosspost.public_url("2026-12-01_a").split("8090", 1)[1]
    monkeypatch.delenv("HUB_DEV")
    config.reset()
    assert client.get(path).status_code == 200
    assert client.get("/").status_code == 403
    assert client.get("/media/2026-12-01_a/source.mp4").status_code == 403


def test_caption(hub, videos):
    it = add_item(hub, videos["testsrc"], "2026-12-01_a")
    hub.execute("UPDATE items SET title='Mango steals', description='desc\n\nps:0123abcd', tags_json='[\"funny cat\",\"shorts\",\"cat\"]' WHERE id=?", (it["id"],))
    cap = crosspost.caption(db.item(hub, it["id"]), config.get().channel_cfg("ch1"))
    assert cap.startswith("Mango steals\n\ndesc") and "ps:" not in cap
    assert "#funnycat" in cap and "#cat" in cap and "#shorts" not in cap and config.get().ai_note in cap


# ───────── 틱톡 묶음 ─────────
def uploaded(hub, src, item_id, hours_ago):
    add_item(hub, src, item_id)
    t = times.iso(times.now() - dt.timedelta(hours=hours_ago))
    hub.execute("UPDATE items SET state='uploaded', channel='ch1', uploaded_at=?, publish_at_utc=?, title=? WHERE id=?",
                (t, t, f"Title {item_id}", item_id))


def test_bundle_build_and_dismiss(hub, client, videos):
    s = config.get()
    s.bundle_min_seconds = 5
    uploaded(hub, videos["testsrc"], "2026-12-01_a", 5)
    assert bundle.run_due(hub) == []  # 1편뿐
    uploaded(hub, videos["smpte"], "2026-12-01_b", 4)
    made = bundle.run_due(hub)
    assert len(made) == 1
    b = hub.execute("SELECT * FROM bundles").fetchone()
    f = s.data_dir / b["folder"] / "bundle.mp4"
    assert f.exists() and abs(media.duration(f) - (3 + 3 - bundle.FADE)) < 0.4
    assert b["caption"].startswith("1. Title 2026-12-01_a\n2. Title 2026-12-01_b")
    assert bundle.candidates(hub, "ch1") == [] and bundle.run_due(hub) == []  # 같은 편은 다시 안 묶음
    page = client.get("/bundles").text
    assert "Title 2026-12-01_a" in page and "영상 받기" in page
    r = client.get(f"/bundle/{b['id']}/bundle.mp4?dl=1")
    assert r.status_code == 200 and "attachment" in r.headers["content-disposition"]
    assert "틱톡 묶음" in client.get("/item/2026-12-01_a").text
    csrf = re.search(r'name="csrf" value="([^"]+)"', page).group(1)
    client.post("/bundles", data={"csrf": csrf, "action": "dismissed", "id": b["id"]})
    assert not f.exists() and len(bundle.candidates(hub, "ch1")) == 2


def test_bundle_skips_channel_without_auto_and_short(hub, client, videos):
    s = config.get()
    s.bundle_min_seconds = 60
    uploaded(hub, videos["testsrc"], "2026-12-01_a", 5)
    uploaded(hub, videos["smpte"], "2026-12-01_b", 4)
    assert bundle.run_due(hub) == []  # 6초 < 60초
    hub.execute("UPDATE items SET channel='ch2'")
    s.bundle_min_seconds = 5
    assert bundle.run_due(hub) == []  # ch2 는 자동 안 함
    csrf = re.search(r'name="csrf" value="([^"]+)"', client.get("/bundles").text).group(1)
    r = client.post("/bundles", data={"csrf": csrf, "action": "build", "channel": "ch2"}, follow_redirects=False)
    assert "b_built" in r.headers["location"]  # 손으로 누르면 만듦


def test_bundle_posted(hub, client, videos):
    config.get().bundle_min_seconds = 5
    uploaded(hub, videos["testsrc"], "2026-12-01_a", 5)
    uploaded(hub, videos["smpte"], "2026-12-01_b", 4)
    bid = bundle.run_due(hub)[0]
    assert bundle.mark(hub, bid, "posted") and not bundle.mark(hub, bid, "posted")
    assert "최근 올린 묶음" in client.get("/bundles").text


def test_settings_page_shows_flags(client, hub):
    html = client.get("/settings").text
    assert "틱톡 묶음 자동" in html and "인스타 같이" in html and "토큰 없음" in html


def test_ig_no_token_does_not_fake_post(hub, client, videos, monkeypatch, tmp_path):
    """12-07: 인스타 토큰 파일이 없으면 가짜로 '게시됨'이 아니라 blocked_auth."""
    add_item(hub, videos["testsrc"], "2026-12-01_a")
    assert accept(client, "2026-12-01_a", "ch1", mode="now", ig="1").status_code == 303
    run_worker(hub)                                         # 유튜브는 가짜로 끝, 인스타 컨테이너까지
    hub.execute("UPDATE crossposts SET state='ready', container_id=NULL WHERE item_id='2026-12-01_a'")
    due_now(hub, "2026-12-01_a")
    monkeypatch.delenv("HUB_FAKE_UPLOAD")
    monkeypatch.setenv("IG_KEY_DIR", str(tmp_path / "no_keys"))
    config.reset()
    crosspost.run_due(hub)
    cp = crosspost.get(hub, "2026-12-01_a")
    assert cp["state"] == "blocked_auth" and not cp["remote_id"]


def test_ig_readded_after_cancel(hub):
    """12-10: 취소된 인스타 줄이 남아 있어도 다시 넣으면 대기로 돌아온다(전엔 cancelled 로 남아 조용히 안 올라감)."""
    crosspost.add(hub, "x1", "ch1")
    crosspost.cancel(hub, "x1")
    assert hub.execute("SELECT state FROM crossposts WHERE item_id='x1'").fetchone()[0] == "cancelled"
    crosspost.add(hub, "x1", "ch1")
    assert hub.execute("SELECT state FROM crossposts WHERE item_id='x1'").fetchone()[0] == "waiting"
    hub.execute("UPDATE crossposts SET state='done' WHERE item_id='x1'")
    crosspost.add(hub, "x1", "ch1")                          # 이미 올라간 줄은 건드리지 않음
    assert hub.execute("SELECT state FROM crossposts WHERE item_id='x1'").fetchone()[0] == "done"
