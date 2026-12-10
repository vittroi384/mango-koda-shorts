"""incoming/ 의 완성 파일(<id>.mp4 + <id>.json, .part 아님)을 집어 pending/<id>/ 로 옮기고 DB에 넣는다.

    python -m hub.ingest        한 번 돌기 (워커도 30초마다 이것을 부른다)
"""
import json
import re
import shutil
import traceback

from . import config, db, engage, media, notify, times

ID_RE = re.compile(r"^[0-9A-Za-z][0-9A-Za-z_\-]{0,80}$")


def _unique_id(con, base):
    i, cand = 1, base
    while db.item(con, cand):
        i += 1
        cand = f"{base}-{i}"
    return cand


def _shots(meta):
    """push.py 가 보낸 컷 정보(번호·이름·시작·끝 초)만 골라 둔다. 없거나 모양이 틀리면 None."""
    def num(v):
        return round(float(v), 2) if isinstance(v, (int, float)) else None

    out = []
    try:
        for i, x in enumerate(meta.get("shots") or []):
            out.append({"no": int(x.get("no") or i + 1), "id": str(x.get("id") or "")[:60],
                        "start": num(x.get("start")), "end": num(x.get("end"))})
    except (AttributeError, TypeError, ValueError):
        return None
    return json.dumps(out, ensure_ascii=False) if out else None


def _bad(s, files, why):
    bad = s.incoming / "_bad"
    bad.mkdir(exist_ok=True)
    for f in files:
        if f.exists():
            shutil.move(str(f), str(bad / f.name))
    (bad / f"{files[0].stem}.why.txt").write_text(why, encoding="utf-8")
    print(f"[ingest] 보류(_bad): {files[0].name} — {why.splitlines()[0]}")


def ingest_one(con, s, meta_path):
    stem = meta_path.stem
    mp4 = s.incoming / f"{stem}.mp4"
    if not mp4.exists():
        return None  # 영상 이름 바꾸기가 아직 안 끝남 → 다음 번에
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except ValueError as e:
        _bad(s, [meta_path, mp4], f"메타 JSON 오류: {e}")
        return None
    if not isinstance(meta, dict):                           # 12-10: 목록·숫자 같은 JSON 이면 아래에서 죽어 워커가 30초마다 멈췄음
        _bad(s, [meta_path, mp4], "메타 JSON 오류: 객체가 아님")
        return None
    if not ID_RE.match(stem):
        _bad(s, [meta_path, mp4], f"이름 형식 오류: {stem}")
        return None
    sha = media.sha256(mp4)
    if meta.get("sha256") and meta["sha256"] != sha:
        _bad(s, [meta_path, mp4], f"sha256 불일치: 메타 {meta['sha256']} / 실제 {sha}")
        return None

    item_id = _unique_id(con, stem)
    folder = s.pending / item_id
    folder.mkdir(parents=True, exist_ok=True)
    src = folder / "source.mp4"
    try:
        shutil.move(str(mp4), str(src))
        shutil.move(str(meta_path), str(folder / "meta.json"))
        dur = media.duration(src)
        media.make_preview(src, folder / "preview.mp4")
        media.make_thumb(src, folder / "thumb.jpg", at=min(1.0, dur / 2))
        hashes = media.dhash_frames(src)
    except Exception:
        _bad(s, [src, folder / "meta.json"], traceback.format_exc())
        shutil.rmtree(folder, ignore_errors=True)
        return None

    state, dup_of = "pending", None
    r = con.execute("SELECT id FROM items WHERE sha256=? ORDER BY ingested_at LIMIT 1", (sha,)).fetchone()
    u = con.execute("SELECT item_id FROM uploads WHERE sha256=?", (sha,)).fetchone()
    if r or u:
        state, dup_of = "duplicate", (r["id"] if r else u["item_id"])

    near, near_d = None, None
    if state == "pending":  # 거절한 것까지 포함해 전부와 비교
        for o in con.execute("SELECT id, dhash_json FROM items WHERE dhash_json IS NOT NULL").fetchall():
            d = media.dhash_distance(hashes, json.loads(o["dhash_json"]))
            if d is not None and d <= s.near_dup_threshold and (near_d is None or d < near_d):
                near, near_d = o["id"], round(d, 1)

    con.execute(
        "INSERT INTO items(id,slug,title,description,tags_json,channel,state,sha256,dhash_json,duration,bytes,"
        "summary,trend,cast_json,folder,dup_of,near_dup_of,near_dup_dist,created_at,ingested_at,shots_json)"
        " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (item_id, meta.get("slug", ""), (meta.get("title") or item_id)[:100], meta.get("description", ""),
         json.dumps(meta.get("tags", []), ensure_ascii=False), meta.get("channel_hint"), state, sha,
         json.dumps(hashes), dur, src.stat().st_size, meta.get("summary", ""), meta.get("trend", ""),
         json.dumps(meta.get("cast", []), ensure_ascii=False), str(folder.relative_to(s.data_dir).as_posix()),
         dup_of, near, near_d, meta.get("created_at"), times.iso(times.now()), _shots(meta)))
    if meta.get("paid_promotion"):
        con.execute("UPDATE items SET paid_promo=1 WHERE id=?", (item_id,))
    if meta.get("pinned_comment"):
        con.execute("UPDATE items SET pinned_comment=? WHERE id=?", (str(meta["pinned_comment"])[:500], item_id))
    if isinstance(meta.get("captions"), dict):
        engage.save_captions(con, item_id, str(folder.relative_to(s.data_dir).as_posix()), meta["captions"])
    db.audit(con, "ingest", item_id, "ingest", {"state": state, "dup_of": dup_of, "near_dup_of": near, "dist": near_d})
    print(f"[ingest] {item_id}: {state}" + (f" (같은 파일: {dup_of})" if dup_of else "")
          + (f" (비슷: {near}, 거리 {near_d})" if near else ""))
    return item_id


def run_once(con=None):
    s = config.get()
    con = con or db.init()
    new = []
    for meta_path in sorted(s.incoming.glob("*.json")):  # .json.part 는 이 패턴에 안 걸림
        got = ingest_one(con, s, meta_path)
        if got and db.item(con, got)["state"] == "pending":
            new.append(got)
    if new:
        n = con.execute("SELECT COUNT(*) FROM items WHERE state='pending'").fetchone()[0]
        notify.send(f"대기 {n}건", f"새로 {len(new)}건 도착", path="/")
    return new


if __name__ == "__main__":
    print(run_once())
