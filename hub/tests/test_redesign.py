"""12-02 화면 개편: 메뉴 5개(홈·검수·일정·기록·설정), 연속 검수, 예전 주소 넘기기."""
import json
import re

from hub import db
from hub.tests.conftest import add_item, form_tokens
from hub.tests.test_hub import future_kst


def test_new_pages_render(client, hub, videos):
    add_item(hub, videos["testsrc"], "2026-12-01_a")
    for path in ("/", "/review", "/schedule", "/schedule?view=week", "/archive?f=uploaded", "/archive?f=failed",
                 "/archive?f=rejected", "/archive?f=redo", "/archive?f=nope", "/bundles", "/settings"):
        assert client.get(path).status_code == 200, path
    home = client.get("/").text
    assert "검수 대기" in home and "/review/next" in home and 'id="make"' in home
    assert "Test 2026-12-01_a" in client.get("/review").text


def test_old_urls_redirect(client, hub):
    for old, new in (("/?tab=pending", "/review"), ("/?tab=scheduled", "/schedule"), ("/?tab=uploaded", "/archive?f=uploaded"),
                     ("/?tab=redo", "/archive?f=redo"), ("/stock?m=q_rule", "/schedule?m=q_rule"),
                     ("/calendar?item=x&start=2026-12-01", "/schedule?view=week&item=x&start=2026-12-01"),
                     ("/produce?m=p_sent", "/?m=p_sent#make")):
        r = client.get(old, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == new, old


def test_continuous_review_goes_to_next(client, hub, videos):
    add_item(hub, videos["testsrc"], "2026-12-01_a")
    add_item(hub, videos["mandel"], "2026-12-01_b")
    hub.execute("UPDATE items SET ingested_at='2026-12-01T01:00:00+00:00' WHERE id='2026-12-01_a'")
    hub.execute("UPDATE items SET ingested_at='2026-12-01T02:00:00+00:00' WHERE id='2026-12-01_b'")
    page = client.get("/item/2026-12-01_b").text
    assert 'name="flow" value="1"' in page and "1 / 2" in page and "data-key" not in page and "<kbd" not in page
    csrf, nonce = form_tokens(client, "2026-12-01_b")
    r = client.post("/item/2026-12-01_b", follow_redirects=False, data={
        "csrf": csrf, "nonce": nonce, "action": "accept", "flow": "1", "channel": "ch1", "title": "Hello",
        "description": "", "tags": "cat", "mode": "schedule", "publish_at": future_kst(30, "19:00")})
    assert r.headers["location"] == "/review/next?after=2026-12-01_b&m=accepted"
    assert db.item(hub, "2026-12-01_b")["state"] == "approved"
    r = client.get(r.headers["location"], follow_redirects=False)
    assert r.headers["location"] == "/item/2026-12-01_a?m=accepted&last=2026-12-01_b"
    assert "방금 영상 보기" in client.get(r.headers["location"]).text
    # 마지막 편을 거절하면 검수 목록으로
    csrf, nonce = form_tokens(client, "2026-12-01_a")
    r = client.post("/item/2026-12-01_a", follow_redirects=False,
                    data={"csrf": csrf, "nonce": nonce, "action": "reject", "flow": "1", "reasons": "boring"})
    r = client.get(r.headers["location"], follow_redirects=False)
    assert r.headers["location"].startswith("/review/done?m=rejected")
    done = client.get(r.headers["location"]).text
    assert "다 했음" in done and "다음 공개" in done
    assert "검수할 영상이 없음" in client.get("/review").text


def test_queue_flow_and_schedule_timeline(client, hub, videos):
    add_item(hub, videos["testsrc"], "2026-12-01_q")
    csrf, nonce = form_tokens(client, "2026-12-01_q")
    r = client.post("/item/2026-12-01_q", follow_redirects=False, data={
        "csrf": csrf, "nonce": nonce, "action": "queue", "flow": "1", "channel": "ch1", "title": "Queued one",
        "description": "", "tags": "cat", "mode": "schedule", "publish_at": ""})
    assert r.headers["location"].startswith("/review/next?after=2026-12-01_q&m=queued")
    html = client.get("/schedule").text
    assert "Queued one" in html and 'value="out"' in html and "ET " in html


def test_defaults_auto_channel_and_rules(client, hub, videos):
    from hub.tests.conftest import drop
    from hub import ingest
    hub.execute("UPDATE channels SET pitch='Mango solo' WHERE id='ch1'")
    hub.execute("UPDATE channels SET pitch='Mango and Koda duo' WHERE id='ch2'")
    drop(videos["testsrc"], "2026-12-01_m", cast=["Mango"])
    drop(videos["mandel"], "2026-12-01_mk", cast=["mango", "koda"])
    drop(videos["smpte"], "2026-12-01_x", cast=["biscuit"])
    ingest.run_once(hub)
    page = client.get("/item/2026-12-01_m").text
    assert re.search(r'value="ch1" checked', page) and "자동" in page
    assert re.search(r'value="ch2" checked', client.get("/item/2026-12-01_mk").text)
    # 기본 공개 = 줄에 넣기, 버튼에 언제·어느 채널인지 적힘. 설명·태그는 채널 기본값
    assert 'value="queue" class="btn btn-go"' in page and "줄 다음 빈 시간" in page
    assert "Mango the ginger cat" in page
    assert db.item(hub, "2026-12-01_m")["channel"] is None  # 보기만 해서는 저장 안 함
    # 규칙 저장 → 우선 적용
    csrf = re.search(r'name="csrf" value="([^"]+)"', client.get("/settings").text).group(1)
    r = client.post("/settings", data={"csrf": csrf, "action": "auto_rules", "rule_cast_0": "Biscuit", "rule_ch_0": "ch2",
                                       "rule_cast_1": "", "rule_ch_1": "ch1", "rule_cast_2": "x", "rule_ch_2": "nope"},
                    follow_redirects=False)
    assert r.status_code == 303
    assert json.loads(db.kv_get(hub, "auto_channel_rules")) == [{"cast": ["biscuit"], "channel": "ch2"}]
    page = client.get("/item/2026-12-01_x").text
    assert re.search(r'value="ch2" checked', page) and "규칙: biscuit" in page
    assert 'value="biscuit"' in client.get("/settings").text


def test_static_no_cache_and_version(client, hub):
    r = client.get("/static/app.css")
    assert r.status_code == 200 and r.headers["cache-control"] == "no-cache"
    assert re.search(r'/static/app\.css\?v=\d+', client.get("/settings").text)


def _csrf(client, path="/review"):
    return re.search(r'name="csrf" value="([^"]+)"', client.get(path).text).group(1)


def test_undo_after_reject_and_queue(client, hub, videos):
    add_item(hub, videos["testsrc"], "2026-12-01_a")
    add_item(hub, videos["mandel"], "2026-12-01_b")
    csrf, nonce = form_tokens(client, "2026-12-01_a")
    client.post("/item/2026-12-01_a", data={"csrf": csrf, "nonce": nonce, "action": "reject", "flow": "1", "reasons": "boring"})
    assert db.item(hub, "2026-12-01_a")["state"] == "rejected"
    page = client.get("/item/2026-12-01_b?m=rejected&last=2026-12-01_a").text
    assert 'action="/undo/2026-12-01_a"' in page and "되돌리기" in page
    r = client.post("/undo/2026-12-01_a", data={"csrf": csrf}, follow_redirects=False)
    assert r.headers["location"] == "/item/2026-12-01_a?m=undone" and db.item(hub, "2026-12-01_a")["state"] == "pending"
    assert hub.execute("SELECT COUNT(*) FROM rejections").fetchone()[0] == 0
    csrf, nonce = form_tokens(client, "2026-12-01_b")
    client.post("/item/2026-12-01_b", data={"csrf": csrf, "nonce": nonce, "action": "queue", "channel": "ch1", "title": "T",
                                            "description": "", "tags": "", "mode": "schedule", "publish_at": ""})
    assert db.item(hub, "2026-12-01_b")["state"] == "queued"
    client.post("/undo/2026-12-01_b", data={"csrf": csrf})
    assert db.item(hub, "2026-12-01_b")["state"] == "pending"
    # 올리는 중·올린 것은 되돌리기 없음
    assert client.post("/undo/2026-12-01_b", data={"csrf": csrf}, follow_redirects=False).headers["location"].endswith("m=already")


def test_bulk_queue_and_reject(client, hub, videos):
    add_item(hub, videos["testsrc"], "2026-12-01_a")
    add_item(hub, videos["mandel"], "2026-12-01_b")
    add_item(hub, videos["smpte"], "2026-12-01_c")
    hub.execute("UPDATE items SET near_dup_of='2026-12-01_a' WHERE id='2026-12-01_c'")
    page = client.get("/review").text
    assert 'id="bulk-form"' in page and 'name="ids" value="2026-12-01_a"' in page and "data-preview=" in page
    csrf = _csrf(client)
    r = client.post("/review/bulk", data={"csrf": csrf, "action": "queue", "ids": ["2026-12-01_a", "2026-12-01_b", "2026-12-01_c"]},
                    follow_redirects=False)
    assert r.headers["location"] == "/review?m=b_queue&n=2&skip=1"  # 비슷한 영상은 건너뜀
    assert [db.item(hub, i)["state"] for i in ("2026-12-01_a", "2026-12-01_b", "2026-12-01_c")] == ["queued", "queued", "pending"]
    assert db.item(hub, "2026-12-01_a")["channel"] in ("ch1", "ch2")
    client.post("/review/bulk", data={"csrf": csrf, "action": "reject", "ids": ["2026-12-01_c"]})
    assert db.item(hub, "2026-12-01_c")["state"] == "rejected"


def test_draft_autosave(client, hub, videos):
    add_item(hub, videos["testsrc"], "2026-12-01_a")
    csrf = _csrf(client, "/item/2026-12-01_a")
    r = client.post("/item/2026-12-01_a/draft", data={"csrf": csrf, "title": "Draft title", "channel": "ch1", "mode": "schedule",
                                                       "publish_at": "", "description": "d", "tags": "a, b"})
    assert r.status_code == 200 and r.json()["ok"]
    it = db.item(hub, "2026-12-01_a")
    assert it["title"] == "Draft title" and it["state"] == "pending" and it["channel"] == "ch1"
    assert client.post("/item/2026-12-01_a/draft", data={"csrf": csrf, "title": ""}).status_code == 422
    assert client.post("/item/2026-12-01_a/draft", data={"title": "x"}).status_code == 403  # csrf 없음


def test_archive_search_and_table(client, hub, videos):
    add_item(hub, videos["testsrc"], "2026-12-01_a")
    add_item(hub, videos["mandel"], "2026-12-01_b")
    hub.execute("UPDATE items SET state='rejected', title='Banana trap', decided_at='2026-12-01T01:00:00+00:00' WHERE id='2026-12-01_a'")
    hub.execute("UPDATE items SET state='rejected', title='Cookie jar', decided_at='2026-12-01T01:00:00+00:00' WHERE id='2026-12-01_b'")
    html = client.get("/archive?q=banana").text
    assert "Banana trap" in html and "Cookie jar" not in html
    assert "Cookie jar" not in client.get("/archive?d1=2030-01-01").text
    t = client.get("/archive?view=table").text
    assert 'class="tbl"' in t and "Banana trap" in t and "Cookie jar" in t


def test_produce_cancel_visible(client, hub):
    from hub import produce
    produce.request(hub, 2, "t")
    html = client.get("/schedule").text
    assert "2편 요청 대기" in html and 'value="cancel"' in html
