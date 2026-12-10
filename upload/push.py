"""완성본을 승인 서버 incoming/ 으로 보낸다. `.part` 로 보내고 다 가면 이름을 바꿔 '도착 완료'를 알린다.

    python upload/push.py 2026-11-30_bed                     서버로 (scp .part → ssh mv)
    python upload/push.py 2026-11-30_bed --dry-run           실행할 명령만 출력
    python upload/push.py videos/x.mp4 --local-dir <폴더>     서버 대신 로컬 폴더로 (시험용)

보내는 것: <id>.mp4, <id>.json (메타: id, slug, title, summary, trend, sha256, bytes, duration, cast, channel_hint, created_at,
          shots=[{no, id, start, end}] 컷 정보 — 승인 화면 '이 컷만 다시'용)
순서: mp4.part → json.part → mp4 이름 바꾸기 → json 이름 바꾸기. 서버는 json 이 있어야 집는다.

환경변수 (경로·주소는 코드에 안 박음)
  PUSH_HOST         user@host (예: petshorts@서버주소)
  PUSH_PORT         기본 22
  PUSH_SSH_KEY      업로드 전용 키 (없으면 위 폴더로 올라가며 _키/pet-shorts/push_key)
  PUSH_REMOTE_DIR   서버 홈 기준 incoming 폴더 (기본 pet-shorts-hub/incoming)
"""
import argparse
import datetime as dt
import hashlib
import json
import os
import pathlib
import re
import shlex
import shutil
import subprocess
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
PROJECT = HERE.parent.parent                              # 12-02 폴더 정리: 코드\upload → 프로젝트


def find_key():
    if os.environ.get("PUSH_SSH_KEY"):
        return pathlib.Path(os.environ["PUSH_SSH_KEY"])
    for p in HERE.parents:
        f = p / "_키" / "pet-shorts" / "push_key"
        if f.exists():
            return f
    return None


def resolve(target):
    """'2026-11-30_bed' 또는 mp4 경로 → (id, mp4 경로)."""
    p = pathlib.Path(target)
    if p.suffix.lower() == ".mp4":
        return p.stem, p
    return target, PROJECT / "완성영상" / f"{target}.mp4"


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def probe_duration(path):
    try:
        out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "json", str(path)],
                             check=True, capture_output=True).stdout
        return round(float(json.loads(out)["format"]["duration"]), 2)
    except (OSError, subprocess.CalledProcessError, KeyError, ValueError):
        return None


def shot_times(ep_dir, shots, out_fps=30):
    """컷마다 {no, id, start, end}(완성본 기준 초). build.py 와 같은 계산: 장면 PNG 수/fps → cut·speed → 30fps 프레임.
    한 컷이라도 길이를 모르면(장면 PNG 없음) 시작·끝을 모두 비운다 → 승인 화면이 균등하게 나눠 보여 줌."""
    out, t, known = [], 0.0, True
    for i, s in enumerate(shots):
        folder = ep_dir / "clips" / s["id"]
        n = len(list(folder.glob("*.png"))) if folder.is_dir() else 0
        fps_file = folder / "fps.txt"
        src_fps = int(fps_file.read_text().strip()) if fps_file.exists() else 16
        a, b = s.get("cut", [0, n / src_fps if n else None])
        start = round(t, 2)
        if b is None:
            known = False
        else:
            t += int((b - a) / s.get("speed", 1.0) * out_fps) / out_fps
        out.append({"no": i + 1, "id": s["id"], "start": start, "end": round(t, 2)})
    if not known:
        for c in out:
            c["start"] = c["end"] = None
    return out


def build_meta(item_id, mp4, channel_hint=None, id_override=None):
    item_id = id_override or item_id
    m = re.match(r"^\d{4}-\d{2}-\d{2}_(.+)$", mp4.stem)
    slug = m.group(1) if m else mp4.stem
    vj = PROJECT / "작업중" / slug / "video.json"
    side = mp4.with_suffix(".json")                    # 롱폼 모음집은 완성영상/<이름>.json 에 제목·설명(코드/longform.py)
    v = json.loads(vj.read_text(encoding="utf-8")) if vj.exists() else (
        json.loads(side.read_text(encoding="utf-8")) if side.exists() else {})
    cast = []
    for c in [v.get("character")] + [c for s in v.get("shots", []) for c in s.get("cast", [])]:
        if c and c not in cast:
            cast.append(c)
    meta = {
        "id": item_id, "slug": slug, "title": v.get("title") or slug.replace("_", " ").title(),
        "summary": v.get("summary", ""), "trend": v.get("trend", ""),
        "sha256": sha256(mp4), "bytes": mp4.stat().st_size, "duration": probe_duration(mp4), "cast": cast,
        "created_at": dt.datetime.fromtimestamp(mp4.stat().st_mtime).astimezone().isoformat(timespec="seconds"),
    }
    if v.get("shots"):
        meta["shots"] = shot_times(vj.parent, v["shots"])
    for k in ("description", "tags"):  # writer 에 필드가 생기면 그대로 넘김 (10단계)
        if k in v:
            meta[k] = v[k]
    meta["paid_promotion"] = bool(v.get("paid_promotion"))   # 광고 편이면 유튜브 '유료 광고 포함'(12-01)
    if v.get("pinned_comment"):
        meta["pinned_comment"] = v["pinned_comment"]          # 허브가 공개 뒤 댓글로 닮(고정은 앱에서)
    caps = sorted((PROJECT / "작업중" / slug / "captions").glob("*.srt"))
    if caps:                                                 # 대사 자막(CC): 언어 → SRT 글
        meta["captions"] = {c.stem: c.read_text(encoding="utf-8") for c in caps}
    if channel_hint or v.get("channel_hint"):
        meta["channel_hint"] = channel_hint or v.get("channel_hint")
    return meta


def push_local(item_id, mp4, meta, dest, dry):
    dest = pathlib.Path(dest)
    steps = [("copy", mp4, dest / f"{item_id}.mp4.part"), ("write", None, dest / f"{item_id}.json.part"),
             ("rename", dest / f"{item_id}.mp4.part", dest / f"{item_id}.mp4"),
             ("rename", dest / f"{item_id}.json.part", dest / f"{item_id}.json")]
    for kind, a, b in steps:
        print(f"  {kind:6} {a.name if a else '(메타)'} → {b}")
        if dry:
            continue
        dest.mkdir(parents=True, exist_ok=True)
        if kind == "copy":
            shutil.copyfile(a, b)
        elif kind == "write":
            b.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        else:
            os.replace(a, b)


def push_remote(item_id, mp4, meta, dry):
    host = os.environ.get("PUSH_HOST") or ("<PUSH_HOST>" if dry else None)
    if not host:
        raise SystemExit("PUSH_HOST 가 없음 (예: petshorts@서버주소)")
    key = find_key()
    if not key and not dry:
        raise SystemExit("키 없음: 환경변수 PUSH_SSH_KEY 또는 _키/pet-shorts/push_key")
    port = os.environ.get("PUSH_PORT", "22")
    rdir = os.environ.get("PUSH_REMOTE_DIR", "pet-shorts-hub/incoming").rstrip("/")
    ssh_opts = ["-i", str(key or "<PUSH_SSH_KEY>"), "-o", "BatchMode=yes", "-o", "ConnectTimeout=20"]
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="push_"))
    meta_file = tmp / f"{item_id}.json"
    meta_file.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    cmds = [
        ["scp", *ssh_opts, "-P", port, str(mp4), f"{host}:{rdir}/{item_id}.mp4.part"],
        ["scp", *ssh_opts, "-P", port, str(meta_file), f"{host}:{rdir}/{item_id}.json.part"],
        ["ssh", *ssh_opts, "-p", port, host, f"mv {rdir}/{item_id}.mp4.part {rdir}/{item_id}.mp4"],
        ["ssh", *ssh_opts, "-p", port, host, f"mv {rdir}/{item_id}.json.part {rdir}/{item_id}.json"],
    ]
    try:
        for c in cmds:
            print("  " + " ".join(shlex.quote(x) for x in c))
            if not dry:
                subprocess.run(c, check=True)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    if not dry:  # 다음 daily 실행 때 '아직 안 보낸 것'을 고르는 기록
        rec = PROJECT / "작업중" / meta["slug"] / "_pushed.json"
        if rec.parent.exists():
            rec.write_text(json.dumps({"id": item_id, "sha256": meta["sha256"], "host": host,
                                       "at": dt.datetime.now().isoformat(timespec="seconds")}, ensure_ascii=False), encoding="utf-8")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("target", help="<날짜>_<편> 또는 mp4 경로")
    ap.add_argument("--dry-run", action="store_true", help="명령만 출력")
    ap.add_argument("--local-dir", help="서버 대신 이 폴더로 복사(시험용)")
    ap.add_argument("--channel-hint")
    ap.add_argument("--id", help="보낼 id 바꾸기(시험용)")
    a = ap.parse_args(argv)
    item_id, mp4 = resolve(a.target)
    item_id = a.id or item_id
    if not re.fullmatch(r"[0-9A-Za-z][0-9A-Za-z_\-]{0,80}", item_id):
        raise SystemExit(f"id 형식 오류: {item_id}")
    if not mp4.is_file():
        raise SystemExit(f"영상 없음: {mp4}")
    meta = build_meta(item_id, mp4, a.channel_hint, a.id)
    print(f"{item_id}: {meta['bytes'] / 1048576:.1f}MB, {meta['duration']}초, sha256 {meta['sha256'][:12]}…")
    if a.local_dir:
        push_local(item_id, mp4, meta, a.local_dir, a.dry_run)
    else:
        push_remote(item_id, mp4, meta, a.dry_run)
    print("끝 (dry-run)" if a.dry_run else "끝")
    return meta


if __name__ == "__main__":
    sys.exit(0 if main() else 1)
