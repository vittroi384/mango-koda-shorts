import json
import pathlib
import re
import shutil
import subprocess
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))  # pet-shorts/ (hub 패키지)

from hub import config, db, ingest, media  # noqa: E402


def make_video(path, kind="testsrc", seconds=3):
    src = {"testsrc": "testsrc=size=180x320:rate=10", "mandel": "testsrc2=size=180x320:rate=10",
           "smpte": "smptebars=size=180x320:rate=10"}[kind]
    subprocess.run([media.FFMPEG, "-y", "-v", "error", "-f", "lavfi", "-i", f"{src}:duration={seconds}",
                    "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}", "-shortest",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(path)], check=True)
    return path


@pytest.fixture(scope="session")
def videos(tmp_path_factory):
    d = tmp_path_factory.mktemp("src")
    return {k: make_video(d / f"{k}.mp4", k) for k in ("testsrc", "mandel", "smpte")}


@pytest.fixture
def hub(tmp_path, monkeypatch):
    monkeypatch.setenv("HUB_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("HUB_DEV", "1")
    monkeypatch.setenv("HUB_FAKE_UPLOAD", "1")
    monkeypatch.setenv("HUB_FAKE_SECONDS", "0")
    monkeypatch.setenv("HUB_SECRET", "test-secret")
    for k in ("HUB_NTFY_TOPIC", "HUB_FAKE_ERROR", "HUB_CF_TEAM_DOMAIN", "HUB_CF_AUD", "HUB_ALLOWED_EMAILS"):
        monkeypatch.delenv(k, raising=False)
    config.reset()
    con = db.init()
    yield con
    con.close()
    config.reset()


def drop(src, item_id, part=False, **meta):
    """push.py 처럼 incoming 에 넣기. part=True 면 .part 상태로 둔다."""
    s = config.get()
    sfx = ".part" if part else ""
    shutil.copyfile(src, s.incoming / f"{item_id}.mp4{sfx}")
    m = {"id": item_id, "slug": item_id.split("_", 1)[-1], "title": f"Test {item_id}", "sha256": media.sha256(src)}
    m.update(meta)
    (s.incoming / f"{item_id}.json{sfx}").write_text(json.dumps(m), encoding="utf-8")


def add_item(con, src, item_id):
    drop(src, item_id)
    ingest.run_once(con)
    return db.item(con, item_id)


@pytest.fixture
def client(hub):
    from fastapi.testclient import TestClient
    from hub.web import app
    c = TestClient(app, base_url="http://127.0.0.1:8090", client=("127.0.0.1", 50000))
    c.headers["Origin"] = "http://127.0.0.1:8090"
    return c


def form_tokens(client, item_id):
    html = client.get(f"/item/{item_id}").text
    csrf = re.search(r'name="csrf" value="([^"]+)"', html).group(1)
    nonce = re.search(r'name="nonce" value="([^"]+)"', html).group(1)
    return csrf, nonce
