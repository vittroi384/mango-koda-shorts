"""인스타 토큰 넣기·확인 (승인 허브의 인스타 같이 올리기용).

    python upload/ig_token.py save    --channel ch1   # 메타 앱 대시보드에서 만든 토큰을 붙여 넣기 → 계정 확인 → 저장
    python upload/ig_token.py check   --channel ch1   # 토큰이 살아 있는지(계정 이름 다시 읽기)
    python upload/ig_token.py refresh --channel ch1   # 60일 연장(토큰이 24시간 넘었을 때만 됨)

토큰은 프로젝트 밖 `_키/instagram/ig_<채널>.json` 에 둔다(위 폴더로 올라가며 찾음, 환경변수 IG_KEY_DIR 우선).
기본 라이브러리만 씀. 절차는 docs/upload-step-instagram.md.
"""
import argparse
import datetime as dt
import getpass
import json
import os
import pathlib
import sys
import urllib.error
import urllib.parse
import urllib.request

GRAPH = "https://graph.instagram.com"
VERSION = "v27.0"


def key_dir():
    if os.environ.get("IG_KEY_DIR"):
        return pathlib.Path(os.environ["IG_KEY_DIR"])
    for p in pathlib.Path(__file__).resolve().parents:
        if (p / "_키").is_dir():
            d = p / "_키" / "instagram"
            d.mkdir(exist_ok=True)
            return d
    raise SystemExit("폴더를 못 찾음: _키 (또는 환경변수 IG_KEY_DIR)")


def get(path, **params):
    url = f"{GRAPH}/{path}?" + urllib.parse.urlencode(params)
    try:
        with urllib.request.urlopen(url, timeout=30) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        raise SystemExit(f"인스타 API {e.code}: {e.read().decode('utf-8', 'replace')[:300]}")


def now():
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()


def cmd_save(a):
    tok = getpass.getpass("토큰 붙여 넣기(화면에 안 보임): ").strip()
    if not tok:
        raise SystemExit("빈 토큰")
    me = get(f"{VERSION}/me", fields="user_id,username,account_type", access_token=tok)
    if me.get("account_type") not in (None, "BUSINESS", "MEDIA_CREATOR"):
        print(f"주의: 계정 종류 {me.get('account_type')} → 프로페셔널(비즈니스·크리에이터) 계정이어야 게시됨")
    data = {"access_token": tok, "ig_user_id": str(me.get("user_id") or me["id"]), "username": me.get("username"),
            "refreshed_at": now()}
    p = key_dir() / f"ig_{a.channel}.json"
    p.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"저장: {p.name}  (@{data['username']}, id {data['ig_user_id']})")


def load(channel):
    p = key_dir() / f"ig_{channel}.json"
    if not p.exists():
        raise SystemExit(f"없음: {p.name} → 먼저 save --channel {channel}")
    return p, json.loads(p.read_text(encoding="utf-8"))


def cmd_check(a):
    _, t = load(a.channel)
    me = get(f"{VERSION}/me", fields="user_id,username", access_token=t["access_token"])
    print(f"살아 있음: @{me.get('username')} (마지막 갱신 {t.get('refreshed_at')}, 만료 {t.get('expires_at', '?')})")


def cmd_refresh(a):
    p, t = load(a.channel)
    res = get("refresh_access_token", grant_type="ig_refresh_token", access_token=t["access_token"])
    exp = dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=int(res.get("expires_in", 0)))
    t.update(access_token=res["access_token"], refreshed_at=now(), expires_at=exp.replace(microsecond=0).isoformat())
    p.write_text(json.dumps(t, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"연장함: 만료 {t['expires_at']}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("save", "check", "refresh"):
        sub.add_parser(name).add_argument("--channel", required=True)
    a = ap.parse_args()
    {"save": cmd_save, "check": cmd_check, "refresh": cmd_refresh}[a.cmd](a)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
