"""YouTube 업로드 1단계 시험: 로그인 방식이 무인 실행에 쓸 만한지 확인한다.

    python upload/yt_upload_test.py auth   --channel ch1                  # 브라우저 로그인 → 토큰 저장
    python upload/yt_upload_test.py upload --channel ch1 --file videos/x.mp4   # 비공개 시험 업로드
    python upload/yt_upload_test.py check  --channel ch1                  # 토큰 갱신만 시험(8일차 점검)

비밀 파일은 프로젝트 밖 `_키/youtube_upload/` 에 둔다(위 폴더로 올라가며 찾음, 환경변수 YT_UPLOAD_DIR 우선).
  client_secret.json   구글 콘솔에서 받은 데스크톱 앱 OAuth 클라이언트
  token_<채널>.json     auth 가 만드는 채널별 토큰
필요 패키지: pip install google-api-python-client google-auth-oauthlib
"""
import argparse
import datetime as dt
import json
import os
import pathlib
import sys

# upload: 올리기 / readonly: 올린 뒤 조회수·좋아요·댓글(승인 허브 성과 보기)과 '올라갔는지' 표식 확인
SCOPES = ["https://www.googleapis.com/auth/youtube.upload", "https://www.googleapis.com/auth/youtube.readonly",
          "https://www.googleapis.com/auth/youtube.force-ssl",  # force-ssl: 고정 댓글·자막(12-01)
          "https://www.googleapis.com/auth/yt-analytics.readonly"]  # 구독/비구독 비율(엔딩 구독 카드)


def key_dir() -> pathlib.Path:
    if os.environ.get("YT_UPLOAD_DIR"):
        return pathlib.Path(os.environ["YT_UPLOAD_DIR"])
    for p in pathlib.Path(__file__).resolve().parents:
        d = p / "_키" / "youtube_upload"
        if d.is_dir():
            return d
    raise SystemExit("폴더를 못 찾음: _키/youtube_upload (또는 환경변수 YT_UPLOAD_DIR)")


def token_path(channel: str) -> pathlib.Path:
    return key_dir() / f"token_{channel}.json"


def load_creds(channel: str):
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    tp = token_path(channel)
    if not tp.exists():
        raise SystemExit(f"토큰 없음: {tp.name} → 먼저 auth --channel {channel}")
    creds = Credentials.from_authorized_user_file(str(tp), SCOPES)
    if not creds.valid:
        creds.refresh(Request())  # refresh token 이 죽었으면 여기서 RefreshError
        tp.write_text(creds.to_json(), encoding="utf-8")
    return creds


def cmd_auth(a):
    from google_auth_oauthlib.flow import InstalledAppFlow

    secret = key_dir() / "client_secret.json"
    if not secret.exists():
        raise SystemExit(f"없음: {secret} (구글 콘솔에서 받은 JSON 을 이 이름으로)")
    flow = InstalledAppFlow.from_client_secrets_file(str(secret), SCOPES)
    # prompt=consent: refresh token 을 확실히 받기. 같은 계정으로 반복 인증하지 말 것(계정당 토큰 100개 제한)
    creds = flow.run_local_server(port=0, prompt="consent", access_type="offline")
    if not creds.refresh_token:
        raise SystemExit("refresh token 을 못 받음 → 무인 실행 불가. 콘솔 설정 확인")
    tp = token_path(a.channel)
    tp.write_text(creds.to_json(), encoding="utf-8")
    stamp = key_dir() / f"token_{a.channel}.issued.txt"
    stamp.write_text(dt.datetime.now().isoformat(timespec="seconds"), encoding="utf-8")
    print(f"저장: {tp.name}  (브라우저에서 고른 채널이 이 토큰의 채널)")


def cmd_upload(a):
    from googleapiclient.discovery import build
    from googleapiclient.http import MediaFileUpload

    f = pathlib.Path(a.file)
    if not f.is_file():
        raise SystemExit(f"파일 없음: {f}")
    yt = build("youtube", "v3", credentials=load_creds(a.channel), cache_discovery=False)
    body = {
        "snippet": {
            "title": a.title or f"upload test {dt.date.today()}",
            "description": "pipeline upload test",
            "categoryId": "15",  # Pets & Animals
        },
        "status": {
            "privacyStatus": "private",
            "selfDeclaredMadeForKids": False,
            "containsSyntheticMedia": True,
        },
    }
    req = yt.videos().insert(
        part="snippet,status", body=body,
        media_body=MediaFileUpload(str(f), mimetype="video/mp4", resumable=True, chunksize=8 * 1024 * 1024),
    )
    res = None
    while res is None:
        status, res = req.next_chunk()
        if status:
            print(f"  {int(status.progress() * 100)}%")
    print(json.dumps({
        "videoId": res["id"],
        "channelId": res["snippet"]["channelId"],
        "privacy": res["status"]["privacyStatus"],
        "studio": f"https://studio.youtube.com/video/{res['id']}/edit",
    }, ensure_ascii=False, indent=2))


def cmd_check(a):
    from google.auth.transport.requests import Request

    creds = load_creds(a.channel)
    creds.refresh(Request())  # 만료 여부와 상관없이 강제로 한 번 갱신
    token_path(a.channel).write_text(creds.to_json(), encoding="utf-8")
    stamp = key_dir() / f"token_{a.channel}.issued.txt"
    issued = stamp.read_text(encoding="utf-8") if stamp.exists() else "?"
    print(f"갱신 성공: {a.channel} (처음 발급 {issued}, 지금 {dt.datetime.now():%Y-%m-%d %H:%M})")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("auth", "upload", "check"):
        p = sub.add_parser(name)
        p.add_argument("--channel", required=True, help="채널 별칭(ch1, ch2, ch3 등)")
        if name == "upload":
            p.add_argument("--file", required=True)
            p.add_argument("--title")
    a = ap.parse_args()
    try:
        {"auth": cmd_auth, "upload": cmd_upload, "check": cmd_check}[a.cmd](a)
    except ImportError:
        sys.exit("패키지 없음: pip install google-api-python-client google-auth-oauthlib")


if __name__ == "__main__":
    main()
