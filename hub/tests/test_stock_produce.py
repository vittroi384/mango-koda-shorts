"""재고 줄(stock.py)·제작 요청(produce.py)·PC 연결 프로그램(upload/pc_agent.py) — 12-01."""
import datetime as dt
import json
import pathlib
import re
import sys

from hub.tests.conftest import add_item, form_tokens

from hub import config, db, produce, stock, times, worker


def queue(client, item_id, channel="ch1", **extra):
    csrf, nonce = form_tokens(client, item_id)
    data = {"csrf": csrf, "nonce": nonce, "action": "queue", "channel": channel, "title": f"T {item_id}",
            "description": "", "tags": "cat", "mode": "schedule", "publish_at": ""}
    data.update(extra)
    return client.post(f"/item/{item_id}", data=data, follow_redirects=False)


def page_csrf(client, path):
    return re.search(r'name="csrf" value="([^"]+)"', client.get(path).text).group(1)


def kst_hm(s):
    return f"{times.kst(times.parse(s)):%H:%M}"


def test_grid_follows_interval_and_start(hub):
    hub.execute("UPDATE channels SET interval_hours=12, anchor_time='19:00' WHERE id='ch1'")
    ch = hub.execute("SELECT * FROM channels WHERE id='ch1'").fetchone()
    g = stock.grid_from(ch, times.now())
    slots = [next(g) for _ in range(4)]
    assert {f"{times.kst(t):%H:%M}" for t in slots} == {"07:00", "19:00"}
    assert all(b - a == dt.timedelta(hours=12) for a, b in zip(slots, slots[1:]))


def test_queue_button_spaces_by_interval_and_rule_change_retimes(client, hub, videos):
    hub.execute("UPDATE channels SET interval_hours=12, anchor_time='19:00' WHERE id='ch1'")
    for i, k in enumerate(("testsrc", "mandel", "smpte")):
        add_item(hub, videos[k], f"2026-12-01_q{i}")
        r = queue(client, f"2026-12-01_q{i}")
        assert r.status_code == 303 and r.headers["location"].startswith("/stock")
    rows = stock.queued(hub, "ch1")
    assert [r["state"] for r in rows] == ["queued"] * 3
    ts = [times.parse(r["publish_at_utc"]) for r in rows]
    assert ts[0] >= times.now() + stock.FLOOR
    assert all(b - a == dt.timedelta(hours=12) for a, b in zip(ts, ts[1:]))
    assert {kst_hm(r["publish_at_utc"]) for r in rows} <= {"07:00", "19:00"}
    # 6시간 버튼 → 줄 전체 다시
    csrf = page_csrf(client, "/stock")
    r = client.post("/stock", data={"csrf": csrf, "action": "rule", "channel": "ch1", "hours": "6", "start": "09:30"},
                    follow_redirects=False)
    assert r.headers["location"] == "/stock?m=q_rule"
    ts = [times.parse(r["publish_at_utc"]) for r in stock.queued(hub, "ch1")]
    assert all(b - a == dt.timedelta(hours=6) for a, b in zip(ts, ts[1:]))
    assert {f"{times.kst(t):%H:%M}" for t in ts} <= {"03:30", "09:30", "15:30", "21:30"}
    assert stock.summary(hub, hub.execute("SELECT * FROM channels WHERE id='ch1'").fetchone())["count"] == 3
    # 잘못된 간격은 거부
    r = client.post("/stock", data={"csrf": csrf, "action": "rule", "channel": "ch1", "hours": "5", "start": "09:30"},
                    follow_redirects=False)
    assert r.headers["location"] == "/stock?m=bad"


def test_queue_needs_channel(client, hub, videos):
    add_item(hub, videos["testsrc"], "2026-12-01_nc")
    r = queue(client, "2026-12-01_nc", channel="")
    assert r.status_code == 422 and "채널을 고르지 않았음" in r.text
    assert db.item(hub, "2026-12-01_nc")["state"] == "pending"


def test_queue_skips_manual_slot(client, hub, videos):
    from hub.tests.test_hub import accept
    hub.execute("UPDATE channels SET interval_hours=12, anchor_time='19:00' WHERE id='ch1'")
    db.kv_set(hub, "min_gap_hours", 0)
    add_item(hub, videos["testsrc"], "2026-12-01_q0")
    queue(client, "2026-12-01_q0")
    first = db.item(hub, "2026-12-01_q0")["publish_at_utc"]
    add_item(hub, videos["mandel"], "2026-12-01_m")
    assert accept(client, "2026-12-01_m", "ch1", times.to_kst_local(times.parse(first))).status_code == 303  # 같은 칸을 손으로
    moved = db.item(hub, "2026-12-01_q0")["publish_at_utc"]
    assert times.parse(moved) - times.parse(first) == dt.timedelta(hours=12)   # 줄이 다음 칸으로 비켜 감


def test_move_and_remove(client, hub, videos):
    for i, k in enumerate(("testsrc", "mandel")):
        add_item(hub, videos[k], f"2026-12-01_q{i}")
        queue(client, f"2026-12-01_q{i}")
    assert [r["id"] for r in stock.queued(hub, "ch1")] == ["2026-12-01_q0", "2026-12-01_q1"]
    first_slot = stock.queued(hub, "ch1")[0]["publish_at_utc"]
    csrf = page_csrf(client, "/stock")
    client.post("/stock", data={"csrf": csrf, "action": "down", "id": "2026-12-01_q0"})
    rows = stock.queued(hub, "ch1")
    assert [r["id"] for r in rows] == ["2026-12-01_q1", "2026-12-01_q0"] and rows[0]["publish_at_utc"] == first_slot
    client.post("/stock", data={"csrf": csrf, "action": "out", "id": "2026-12-01_q1"})
    it = db.item(hub, "2026-12-01_q1")
    assert it["state"] == "pending" and it["publish_at_utc"] is None
    assert [r["id"] for r in stock.queued(hub, "ch1")] == ["2026-12-01_q0"]


def test_release_then_worker_uploads_scheduled(client, hub, videos):
    add_item(hub, videos["testsrc"], "2026-12-01_q0")
    queue(client, "2026-12-01_q0")
    assert stock.release_due(hub) == []                         # 아직 3시간 밖
    at = times.now() + dt.timedelta(hours=2)                    # 공개 2시간 전으로 당김
    hub.execute("UPDATE items SET publish_at_utc=? WHERE id='2026-12-01_q0'", (times.iso(at),))
    assert stock.release_due(hub) == ["2026-12-01_q0"]
    it = db.item(hub, "2026-12-01_q0")
    assert it["state"] == "approved" and db.job(hub, "2026-12-01_q0")
    worker.run_once(hub, "t")
    it = db.item(hub, "2026-12-01_q0")
    assert it["state"] == "scheduled" and it["publish_at_utc"] == times.iso(at)


def test_overdue_queue_is_retimed_not_uploaded_late(client, hub, videos):
    add_item(hub, videos["testsrc"], "2026-12-01_q0")
    queue(client, "2026-12-01_q0")
    hub.execute("UPDATE items SET publish_at_utc=? WHERE id='2026-12-01_q0'", (times.iso(times.now() - dt.timedelta(hours=1)),))
    stock.release_due(hub)                                      # 허브가 꺼져 있었음 → 지난 시각으로 올리지 않고 다시 매김
    it = db.item(hub, "2026-12-01_q0")
    assert it["state"] == "queued" and times.parse(it["publish_at_utc"]) >= times.now() + stock.FLOOR - dt.timedelta(seconds=5)


def test_low_stock_alert_once_a_day(client, hub, videos, monkeypatch):
    sent = []
    monkeypatch.setattr(stock.notify, "send", lambda title, *a, **k: sent.append(title))
    assert stock.low_alert(hub) == []                           # 줄을 안 쓰는 채널은 조용
    add_item(hub, videos["testsrc"], "2026-12-01_q0")
    queue(client, "2026-12-01_q0")                              # 1편 × 12시간 < 48시간
    assert stock.low_alert(hub) == ["ch1"] and stock.low_alert(hub) == []
    stock_msgs = [t for t in sent if "재고" in t]
    assert len(stock_msgs) == 1 and "재고 1편" in stock_msgs[0]


def test_stock_and_produce_pages_render(client, hub, videos):
    add_item(hub, videos["testsrc"], "2026-12-01_q0")
    queue(client, "2026-12-01_q0")
    html = client.get("/stock").text
    assert "T 2026-12-01_q0" in html and "ET " in html and "12시간" in html
    html = client.get("/produce").text
    assert "연결 프로그램 소식 없음" in html and "3편" in html


def test_produce_request_cancel_and_busy(client, hub):
    csrf = page_csrf(client, "/produce")
    r = client.post("/produce", data={"csrf": csrf, "n": "3"}, follow_redirects=False)
    assert r.headers["location"] == "/produce?m=p_sent"
    req = produce.current()
    assert req["n"] == 3 and req["cancel"] is False
    assert client.post("/produce", data={"csrf": csrf, "n": "99"}, follow_redirects=False).headers["location"] == "/produce?m=bad"
    # PC 가 돌리는 중이라고 보고하면 새 요청은 거절
    st = {"at": times.iso(times.now()), "running": True, "request_id": req["id"], "k": 1, "n": 3, "slug": "x", "step": "영상 02",
          "done": [], "ram_free_gb": 20, "docker": False, "comfy": True}
    (config.get().incoming / produce.STATUS_NAME).write_text(json.dumps(st), encoding="utf-8")
    assert client.post("/produce", data={"csrf": csrf, "n": "1"}, follow_redirects=False).headers["location"] == "/produce?m=p_busy"
    html = client.get("/produce").text
    assert "1/3편째" in html and "멈추기" in html
    client.post("/produce", data={"csrf": csrf, "action": "cancel"})
    assert produce.current()["cancel"] is True
    # 오래된 상태 = 꺼짐 → 바쁘지 않음
    st["at"] = times.iso(times.now() - dt.timedelta(minutes=10))
    (config.get().incoming / produce.STATUS_NAME).write_text(json.dumps(st), encoding="utf-8")
    assert produce.status()["online"] is False and not produce.busy()


def test_status_file_is_not_ingested(hub):
    from hub import ingest
    (config.get().incoming / produce.STATUS_NAME).write_text(json.dumps({"at": times.iso(times.now())}), encoding="utf-8")
    assert ingest.run_once(hub) == []
    assert (config.get().incoming / produce.STATUS_NAME).exists()


# ───────── PC 연결 프로그램 ─────────
def load_agent(tmp_path, monkeypatch):
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "upload"))
    import pc_agent
    monkeypatch.setattr(pc_agent, "STATE", tmp_path / "_agent_state.json")
    monkeypatch.setattr(pc_agent, "PROGRESS", tmp_path / "_progress.json")
    monkeypatch.setattr(pc_agent, "comfy_alive", lambda: True)
    monkeypatch.setattr(pc_agent, "ram_free_gb", lambda: 20.0)
    monkeypatch.setattr(pc_agent, "running_names", lambda: set())
    calls = {"start": [], "stop": [], "push": []}
    monkeypatch.setattr(pc_agent, "start_daily", lambda n, rid: (calls["start"].append(n), (4321, tmp_path / "x.log"))[1])
    monkeypatch.setattr(pc_agent, "stop_daily", lambda pid: calls["stop"].append(pid))
    monkeypatch.setattr(pc_agent, "push_done", lambda hub, state, done: calls["push"].append(list(done)))
    return pc_agent, calls


def test_agent_starts_reports_and_cancels(hub, client, tmp_path, monkeypatch):
    agent, calls = load_agent(tmp_path, monkeypatch)
    local = agent.Local(config.get().data_dir)
    alive = {"v": True}
    monkeypatch.setattr(agent, "pid_alive", lambda pid: alive["v"])
    st = agent.once(local, agent.load_state())                  # 요청 없음
    assert calls["start"] == [] and st["running"] is False
    csrf = page_csrf(client, "/produce")
    client.post("/produce", data={"csrf": csrf, "n": "2"})
    rid = produce.current()["id"]
    st = agent.once(local, agent.load_state())
    assert calls["start"] == [2] and st["running"] is True and st["request_id"] == rid
    assert produce.status()["online"] and produce.busy()        # 허브가 상태 파일을 읽음
    agent.once(local, agent.load_state())
    assert calls["start"] == [2]                                # 같은 요청은 한 번만
    (tmp_path / "_progress.json").write_text(json.dumps({"k": 2, "n": 2, "slug": "b", "step": "영상 03", "done": ["a"]}), encoding="utf-8")
    st = agent.once(local, agent.load_state())
    assert st["k"] == 2 and st["done"] == ["a"] and calls["push"][-1] == ["a"]
    client.post("/produce", data={"csrf": csrf, "action": "cancel"})
    agent.once(local, agent.load_state())
    assert calls["stop"] == [4321]
    alive["v"] = False                                          # daily 가 꺼짐
    st = agent.once(local, agent.load_state())
    assert st["running"] is False and st["last_result"].startswith("멈춤")


def test_agent_waits_while_docker_runs(hub, client, tmp_path, monkeypatch):
    agent, calls = load_agent(tmp_path, monkeypatch)
    monkeypatch.setattr(agent, "running_names", lambda: {"com.docker.backend.exe"})
    monkeypatch.setattr(agent, "pid_alive", lambda pid: False)
    csrf = page_csrf(client, "/produce")
    client.post("/produce", data={"csrf": csrf, "n": "1"})
    st = agent.once(agent.Local(config.get().data_dir), agent.load_state())
    assert calls["start"] == [] and "Docker" in st["waiting_reason"]
    assert "Docker" in client.get("/produce").text
    monkeypatch.setattr(agent, "running_names", lambda: set())  # Docker 끔 → 시작
    st = agent.once(agent.Local(config.get().data_dir), agent.load_state())
    assert calls["start"] == [1]


# ───────── 광고 편: 유튜브 '유료 광고 포함' (12-01) ─────────
def test_paid_promotion_flag_ingest_and_body(hub, videos):
    from hub.tests.conftest import drop
    from hub import ingest
    s = config.get()
    drop(videos["testsrc"], "2026-12-01_ad", paid_promotion=True, description="#ad Sponsored by X.")
    drop(videos["mandel"], "2026-12-01_plain")
    ingest.run_once(hub)
    ad, plain = db.item(hub, "2026-12-01_ad"), db.item(hub, "2026-12-01_plain")
    assert ad["paid_promo"] == 1 and plain["paid_promo"] == 0
    assert worker.build_body(ad, None, s, None)["paidProductPlacementDetails"] == {"hasPaidProductPlacement": True}
    # 11-16 부터 기본값이 false 가 아님 → 광고 아닌 편도 false 를 꼭 보냄
    assert worker.build_body(plain, None, s, None)["paidProductPlacementDetails"] == {"hasPaidProductPlacement": False}


# ───────── 조회수·거절 사유 되먹이기 (12-01) ─────────
def test_feedback_export_every_30_min(hub, videos):
    add_item(hub, videos["testsrc"], "2026-12-01_p")
    hub.execute("INSERT INTO video_stats(item_id,stage,status,views,likes,comments,fetched_at) VALUES('2026-12-01_p','24h','ok',120,5,1,?)",
                (times.iso(times.now()),))
    hub.execute("INSERT INTO video_stats(item_id,stage,status,views,likes,comments,fetched_at) VALUES('2026-12-01_p','72h','ok',900,30,4,?)",
                (times.iso(times.now()),))
    worker.export_feedback(hub)
    perf = json.loads((config.get().feedback / "performance.json").read_text(encoding="utf-8"))
    it = perf["items"][0]
    assert it["slug"] == "p" and it["views_24h"] == 120 and it["views_72h"] == 900
    assert (config.get().feedback / "rejections.json").exists()
    (config.get().feedback / "performance.json").unlink()
    worker.export_feedback(hub)                                 # 30분 안에는 다시 안 씀
    assert not (config.get().feedback / "performance.json").exists()


# ───────── 자막(CC)·참여 질문 댓글 (12-01) ─────────
SRT = "1\n00:00:00,300 --> 00:00:03,000\nSkill issue, bestie.\n\n"


def test_captions_and_comment_after_upload(client, hub, videos, monkeypatch):
    from hub.tests.conftest import drop
    from hub.tests.test_hub import accept
    from hub import engage, ingest
    sent = []
    monkeypatch.setattr(engage.notify, "send", lambda title, *a, **k: sent.append(title))
    drop(videos["testsrc"], "2026-12-01_c", pinned_comment="Team Mango or Team Koda?",
         captions={"en": SRT, "es": SRT.replace("bestie", "amigo"), "../x": "bad"})
    ingest.run_once(hub)
    it = db.item(hub, "2026-12-01_c")
    assert json.loads(it["captions_json"]) == ["en", "es"] and it["pinned_comment"] == "Team Mango or Team Koda?"
    assert (config.get().data_dir / it["folder"] / "captions" / "es.srt").read_text(encoding="utf-8").count("amigo") == 1
    # 예약 업로드: 자막은 바로, 댓글은 공개 시각이 지나야
    assert accept(client, "2026-12-01_c", "ch1", pinned_comment="Team Mango or Team Koda?").status_code == 303
    worker.run_once(hub, "t")
    it = db.item(hub, "2026-12-01_c")
    assert it["state"] == "scheduled" and it["captions_state"] == "done" and it["comment_state"] is None
    assert (config.get().data_dir / it["folder"] / "captions" / "en.srt").exists()      # 보관 폴더로 같이 옮겨짐
    hub.execute("UPDATE items SET publish_at_utc=? WHERE id=?", (times.iso(times.now() - dt.timedelta(minutes=1)), it["id"]))
    worker.run_once(hub, "t")
    assert db.item(hub, "2026-12-01_c")["comment_state"] == "done"
    assert any("고정" in t for t in sent)
    worker.run_once(hub, "t")                                   # 다시 안 닮
    assert sum("고정" in t for t in sent) == 1


def test_comment_edit_and_no_scope(client, hub, videos, monkeypatch):
    from hub.tests.test_hub import accept
    from hub import engage
    monkeypatch.setattr(engage.notify, "send", lambda *a, **k: None)
    add_item(hub, videos["testsrc"], "2026-12-01_n")
    assert accept(client, "2026-12-01_n", "ch1", mode="now", pinned_comment="Guess who wins?").status_code == 303
    assert db.item(hub, "2026-12-01_n")["pinned_comment"] == "Guess who wins?"
    monkeypatch.setenv("HUB_FAKE_STATS", "no_scope")
    config.reset()
    worker.run_once(hub, "t")
    assert db.item(hub, "2026-12-01_n")["comment_state"] == "no_scope"


# ───────── 엔딩 구독 카드용 채널 정보 (12-01) ─────────
def test_audience_export_once_a_day(hub):
    from hub import stats
    out = stats.export_audience(hub)
    data = json.loads((config.get().feedback / "channel.json").read_text(encoding="utf-8"))
    assert data["channels"]["ch1"] == {"subs": 8200, "nonsub_pct": 87.0} and out["ch1"]["subs"] == 8200
    assert stats.export_audience(hub) is None                   # 같은 날은 다시 안 부름


# ───────── 서버 알림: PC 꺼짐 + 재고 부족, 주간 요약 (12-01) ─────────
def test_pc_offline_alert_when_stock_low(client, hub, videos, monkeypatch):
    from hub import alerts
    sent = []
    monkeypatch.setattr(alerts.notify, "send", lambda title, msg="", **k: sent.append((title, msg)))
    add_item(hub, videos["testsrc"], "2026-12-01_q0")
    queue(client, "2026-12-01_q0")                              # 재고 1편 = 이틀치 밑
    f = config.get().incoming / produce.STATUS_NAME
    f.write_text(json.dumps({"at": times.iso(times.now() - dt.timedelta(hours=2))}), encoding="utf-8")
    assert alerts.pc_offline(hub) is False                      # PC 소식 2시간 전 → 조용
    f.write_text(json.dumps({"at": times.iso(times.now() - dt.timedelta(hours=13))}), encoding="utf-8")
    assert alerts.pc_offline(hub) is True and "13시간째" in sent[-1][1]
    assert alerts.pc_offline(hub) is False                      # 하루 한 번


def test_weekly_report_monday_once(client, hub, videos, monkeypatch):
    from hub import alerts
    from hub.tests.test_hub import accept
    sent = []
    monkeypatch.setattr(alerts.notify, "send", lambda title, msg="", **k: sent.append(msg))
    db.kv_set(hub, "min_gap_hours", 0)                          # 같은 채널 두 편을 바로 올리려고
    for i, k in enumerate(("testsrc", "mandel")):
        add_item(hub, videos[k], f"2026-12-01_w{i}")
        assert accept(client, f"2026-12-01_w{i}", "ch1", mode="now", title=f"W{i}").status_code == 303
    worker.run_once(hub, "t")
    hub.execute("INSERT INTO video_stats(item_id,stage,status,views) VALUES('2026-12-01_w0','24h','ok',500)")
    hub.execute("INSERT INTO video_stats(item_id,stage,status,views) VALUES('2026-12-01_w1','72h','ok',9000)")
    (config.get().feedback / "channel.json").write_text(json.dumps({"channels": {"ch1": {"subs": 120}}}), encoding="utf-8")
    now = times.now()
    monday = now + dt.timedelta(days=(7 - times.kst(now).weekday()) % 7)
    monday = times.at_kst(times.kst(monday).date(), "10:00")
    if monday < now:
        monday += dt.timedelta(days=7)
    assert alerts.weekly(hub, monday - dt.timedelta(days=1)) is None      # 일요일엔 안 보냄
    hub.execute("UPDATE items SET uploaded_at=? WHERE id LIKE '2026-12-01_w%'", (times.iso(monday - dt.timedelta(days=2)),))
    lines = alerts.weekly(hub, monday)
    assert lines and "올린 편 2개" in lines[0] and "W1" in lines[1] and "W0" in lines[2] and "ch1 구독자 120" in lines[3]
    assert alerts.weekly(hub, monday + dt.timedelta(hours=3)) is None     # 같은 주는 한 번
