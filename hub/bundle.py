"""틱톡용 묶음: 유튜브에 올라간 편 2~4개를 이어 1분 넘는 영상 하나로.

틱톡 API 는 감사(audit) 전엔 비공개 게시만 되므로 게시는 사람이 폰에서 한다.
허브는 묶음 파일·캡션을 만들어 두고 알림을 보낸다 → /bundles 에서 받아 틱톡 앱으로 올리고 '올렸음'.

    python -m hub.bundle            채널마다 재료가 되면 묶음 하나씩 만들기 (워커도 부름)
"""
import datetime as dt
import json
import re
import shutil
import subprocess

from . import config, db, media, notify, times

FADE = 0.3  # 편 사이 겹쳐 넘기기(초)


def candidates(con, channel):
    """아직 안 묶은, 유튜브에 올라간 편(원본 있는 것)을 오래된 순으로."""
    s = config.get()
    rows = con.execute(
        "SELECT * FROM items WHERE channel=? AND state IN ('uploaded','scheduled') AND original_deleted=0"
        " AND id NOT IN (SELECT item_id FROM bundle_items) ORDER BY COALESCE(publish_at_utc, uploaded_at)", (channel,)).fetchall()
    return [r for r in rows if (s.data_dir / r["folder"] / "source.mp4").exists()]


def pick(rows, min_total, max_items):
    """앞에서부터 모아 min_total 초를 넘기면 그 묶음. 2편 이상. 모자라면 None."""
    out, total = [], 0.0
    for r in rows[:max_items]:
        out.append(r)
        total += (r["duration"] or 0) - (FADE if out[:-1] else 0)
        if len(out) >= 2 and total >= min_total:
            return out
    return None


def _has_audio(path):
    out = media._run([media.FFPROBE, "-v", "error", "-select_streams", "a", "-show_entries", "stream=index",
                      "-of", "csv=p=0", str(path)]).stdout
    return bool(out.strip())


def render(paths, durations, dst):
    """1080x1920 30fps 로 맞추고 편 사이를 FADE 초 겹쳐 잇는다(영상 xfade, 소리 acrossfade)."""
    args = [media.FFMPEG, "-y", "-v", "error"]
    for p in paths:
        args += ["-i", str(p)]
    f = []
    for i, (p, d) in enumerate(zip(paths, durations)):
        f.append(f"[{i}:v]scale=1080:1920:force_original_aspect_ratio=decrease,pad=1080:1920:(ow-iw)/2:(oh-ih)/2,"
                 f"setsar=1,fps=30,format=yuv420p,trim=duration={d},setpts=PTS-STARTPTS[v{i}]")
        if _has_audio(p):
            f.append(f"[{i}:a]aformat=sample_rates=48000:channel_layouts=stereo,atrim=duration={d},asetpts=PTS-STARTPTS[a{i}]")
        else:
            f.append(f"anullsrc=r=48000:cl=stereo,atrim=duration={d}[a{i}]")
    v, a, offset = "v0", "a0", 0.0
    for i in range(1, len(paths)):
        offset += durations[i - 1] - FADE
        f.append(f"[{v}][v{i}]xfade=transition=fade:duration={FADE}:offset={offset:.3f}[vx{i}]")
        f.append(f"[{a}][a{i}]acrossfade=d={FADE}[ax{i}]")
        v, a = f"vx{i}", f"ax{i}"
    args += ["-filter_complex", ";".join(f), "-map", f"[{v}]", "-map", f"[{a}]",
             "-c:v", "libx264", "-preset", "medium", "-crf", "20", "-c:a", "aac", "-b:a", "192k",
             "-movflags", "+faststart", str(dst)]
    media._run(args)


def make_caption(items):
    tags = []
    for it in items:
        for t in json.loads(it["tags_json"] or "[]"):
            h = re.sub(r"[^\w]", "", t.replace(" ", ""))
            if h and h.lower() != "shorts" and f"#{h}" not in tags:
                tags.append(f"#{h}")
    lines = [f"{n}. {it['title']}" for n, it in enumerate(items, 1)]
    out = "\n".join(lines) + "\n\n" + " ".join(tags[:6] + ["#fyp"])
    return out[:2200]


def build(con, channel, items):
    s = config.get()
    bid = f"{times.kst(times.now()):%Y%m%d-%H%M%S}-{channel}"
    folder = s.bundles / bid
    folder.mkdir(parents=True, exist_ok=True)
    paths = [s.data_dir / it["folder"] / "source.mp4" for it in items]
    durs = [float(it["duration"] or media.duration(p)) for it, p in zip(items, paths)]
    try:
        render(paths, durs, folder / "bundle.mp4")
        media.make_thumb(folder / "bundle.mp4", folder / "thumb.jpg", at=1.0)
        dur = media.duration(folder / "bundle.mp4")
    except subprocess.CalledProcessError as e:
        shutil.rmtree(folder, ignore_errors=True)
        raise RuntimeError(f"ffmpeg 실패: {e.stderr.decode('utf-8', 'replace')[-400:]}")
    cap = make_caption(items)
    con.execute("BEGIN IMMEDIATE")
    try:
        con.execute("INSERT INTO bundles(id,channel,items_json,duration,caption,state,created_at,folder) VALUES(?,?,?,?,?,?,?,?)",
                    (bid, channel, json.dumps([it["id"] for it in items]), dur, cap, "ready", times.iso(times.now()),
                     folder.relative_to(s.data_dir).as_posix()))
        for it in items:
            con.execute("INSERT INTO bundle_items(item_id,bundle_id) VALUES(?,?)", (it["id"], bid))
        db.audit(con, "worker", None, "bundle_built", {"id": bid, "items": [it["id"] for it in items], "sec": dur})
        con.execute("COMMIT")
    except Exception:
        con.execute("ROLLBACK")
        shutil.rmtree(folder, ignore_errors=True)
        raise
    return bid


def run_due(con, force_channel=None):
    """재료가 되는 채널마다 묶음 하나. force_channel 이면 그 채널만, 설정의 tiktok_bundle 과 상관없이."""
    s = config.get()
    made = []
    paused = db.kv_get(con, "bundle_paused_until")
    if not force_channel and paused and times.parse(paused) > times.now():
        return made  # 지난번 만들기가 실패함 → 1시간 쉼(30초마다 같은 실패 반복 방지)
    for ch in db.channels(con):
        if force_channel and ch["id"] != force_channel:
            continue
        if not force_channel and not s.channel_cfg(ch["id"])["tiktok_bundle"]:
            continue
        items = pick(candidates(con, ch["id"]), s.bundle_min_seconds, s.bundle_max_items)
        if items:
            try:
                made.append(build(con, ch["id"], items))
            except RuntimeError:
                if not force_channel:
                    db.kv_set(con, "bundle_paused_until", times.iso(times.now() + dt.timedelta(hours=1)))
                    notify.send("틱톡 묶음 만들기 실패", "", path="/bundles", priority=4)
                raise
    if made and not force_channel:
        notify.send(f"틱톡 묶음 {len(made)}개 준비됨", "", path="/bundles")
    return made


def mark(con, bundle_id, action):
    """posted: 올렸음 / dismissed: 버림(편들은 다시 묶을 수 있게 풀어 줌)."""
    b = con.execute("SELECT * FROM bundles WHERE id=?", (bundle_id,)).fetchone()
    if not b or b["state"] != "ready":
        return False
    if action == "posted":
        con.execute("UPDATE bundles SET state='posted', posted_at=? WHERE id=? AND state='ready'", (times.iso(times.now()), bundle_id))
    elif action == "dismissed":
        con.execute("BEGIN IMMEDIATE")
        con.execute("UPDATE bundles SET state='dismissed' WHERE id=?", (bundle_id,))
        con.execute("DELETE FROM bundle_items WHERE bundle_id=?", (bundle_id,))
        con.execute("COMMIT")
        shutil.rmtree(config.get().data_dir / b["folder"], ignore_errors=True)
    else:
        return False
    return True


def bundled_in(con, item_id):
    r = con.execute("SELECT bundle_id FROM bundle_items WHERE item_id=?", (item_id,)).fetchone()
    return r["bundle_id"] if r else None


if __name__ == "__main__":
    print(run_due(db.init()))
