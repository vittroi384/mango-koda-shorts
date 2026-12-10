"""승인 허브의 '이 컷만 다시' 요청을 가져와 work/<편>/_redo.json 으로 떨어뜨린다.

    python upload/pull_redo.py                          서버에서 (sftp 로 redo/*.json 받기)
    python upload/pull_redo.py --dry-run                실행할 명령만 출력
    python upload/pull_redo.py --local-dir <hub_data/redo>   서버 대신 로컬 폴더에서 (시험용)
    python upload/pull_redo.py --local-dir <폴더> --work-dir <임시 폴더>   work 대신 다른 곳에 쓰기 (시험용)

요청 파일(허브가 만듦): {request_id, id, slug, title, cuts: [{no, id, start, end, approx, reason}], requested_at}
떨어뜨리는 파일: work/<slug>/_redo.json — 요청 내용 그대로 + pulled_at. 같은 request_id 가 이미 있으면 건너뜀.
work/<slug>/ 폴더가 없으면 만들지 않고 건너뜀.
읽기만 하므로 서버의 요청 파일은 지우지 않는다(업로드 전용 키는 지우기 권한이 없음).

이 파일을 daily.py·gen.py 가 읽게 하는 연결은 아직 없음 (hub/README.md '연결할 곳').

환경변수 (push.py 와 같음)
  PUSH_HOST, PUSH_PORT, PUSH_SSH_KEY
  PULL_REDO_REMOTE_DIR   서버 홈 기준 redo 폴더 (기본 pet-shorts-hub/data/redo)
"""
import argparse
import datetime as dt
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
PROJECT = HERE.parent.parent                              # 12-02 폴더 정리: 코드\upload → 프로젝트
SLUG = re.compile(r"^[A-Za-z0-9_\-]{1,80}$")


def find_key():
    sys.path.insert(0, str(HERE))
    from push import find_key as fk  # 키 찾는 방식은 push.py 와 같게
    return fk()


def fetch_remote(dest, dry):
    """sftp 배치로 서버 redo/*.json 을 dest 로 받는다."""
    host = os.environ.get("PUSH_HOST") or ("<PUSH_HOST>" if dry else None)
    if not host:
        raise SystemExit("PUSH_HOST 가 없음 (예: petshorts@서버주소)")
    key = find_key()
    if not key and not dry:
        raise SystemExit("키 없음: 환경변수 PUSH_SSH_KEY 또는 _키/pet-shorts/push_key")
    port = os.environ.get("PUSH_PORT", "22")
    rdir = os.environ.get("PULL_REDO_REMOTE_DIR", "pet-shorts-hub/data/redo").rstrip("/")
    batch = dest / "_batch.txt"
    batch.write_text(f"-get {rdir}/*.json {dest.as_posix()}/\n", encoding="utf-8")  # '-': 파일이 없어도 오류로 안 봄
    cmd = ["sftp", "-b", str(batch), "-i", str(key or "<PUSH_SSH_KEY>"), "-o", "BatchMode=yes",
           "-o", "ConnectTimeout=20", "-P", port, host]
    print("  " + " ".join(cmd))
    print(f"  (배치) {batch.read_text(encoding='utf-8').strip()}")
    if not dry:
        subprocess.run(cmd, check=True)
    batch.unlink()


def place(src_dir, work_dir, dry):
    """src_dir/*.json → work_dir/<slug>/_redo.json. (써진 것, 건너뛴 것) 목록."""
    done, skipped = [], []
    for f in sorted(src_dir.glob("*.json")):
        try:
            req = json.loads(f.read_text(encoding="utf-8"))
            slug, rid = req["slug"], req["request_id"]
        except (ValueError, KeyError) as e:
            skipped.append((f.name, f"형식 오류: {e}"))
            continue
        if not SLUG.match(slug or ""):
            skipped.append((f.name, f"편 이름 이상: {slug!r}"))
            continue
        ep = work_dir / slug
        if not ep.is_dir():
            skipped.append((f.name, f"편 폴더 없음: {ep}"))
            continue
        out = ep / "_redo.json"
        if out.exists():
            try:
                if json.loads(out.read_text(encoding="utf-8")).get("request_id") == rid:
                    skipped.append((f.name, "이미 받음"))
                    continue
            except ValueError:
                pass
        cuts = ", ".join(f"{c['no']:02d}" for c in req.get("cuts", []))
        print(f"  {req.get('id', f.stem)} → {out}  (컷 {cuts})")
        if not dry:
            req["pulled_at"] = dt.datetime.now().astimezone().isoformat(timespec="seconds")
            tmp = out.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(req, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, out)
        done.append(out)
    for name, why in skipped:
        print(f"  건너뜀 {name}: {why}")
    return done, skipped


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dry-run", action="store_true", help="명령·대상만 출력, 아무것도 안 씀")
    ap.add_argument("--local-dir", help="서버 대신 이 폴더의 redo 요청을 읽음(시험용)")
    ap.add_argument("--work-dir", help="work 대신 이 폴더에 떨어뜨림(시험용)")
    a = ap.parse_args(argv)
    work = pathlib.Path(a.work_dir) if a.work_dir else PROJECT / "작업중"
    if a.local_dir:
        src = pathlib.Path(a.local_dir)
        if not src.is_dir():
            raise SystemExit(f"폴더 없음: {src}")
        done, skipped = place(src, work, a.dry_run)
    else:
        tmp = pathlib.Path(tempfile.mkdtemp(prefix="redo_"))
        try:
            fetch_remote(tmp, a.dry_run)
            done, skipped = place(tmp, work, a.dry_run)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    print(f"끝: {len(done)}건{' (dry-run)' if a.dry_run else ''}, 건너뜀 {len(skipped)}건")
    return done


if __name__ == "__main__":
    main()
