"""설정. 경로·비밀값은 환경변수 우선, 없으면 hub_config.json, 그다음 프로젝트 기준 상대 기본값.

환경변수
  HUB_CONFIG          설정 파일 (기본 hub/hub_config.json)
  HUB_DATA_DIR        데이터 폴더: incoming/ pending/ archive/ hub.db (기본 <프로젝트>/hub_data)
  HUB_DEV=1           개발 모드: 127.0.0.1 요청은 로그인 검사 생략
  HUB_HOST, HUB_PORT  웹 주소 (기본 127.0.0.1:8090)
  HUB_SECRET          세션·CSRF 서명 키 (없으면 비밀 폴더의 hub_secret.txt, 그것도 없으면 실행마다 새로 만듦)
  HUB_PUBLIC_URL      알림에 넣을 주소 (예: https://hub.example.com)
  HUB_CF_TEAM_DOMAIN  Cloudflare Access 팀 도메인 (예: myteam.cloudflareaccess.com)
  HUB_CF_AUD          Access 애플리케이션 AUD 태그
  HUB_ALLOWED_EMAILS  허용 이메일, 쉼표로
  HUB_NTFY_TOPIC      ntfy 주제 (비면 알림 끔), HUB_NTFY_SERVER (기본 https://ntfy.sh)
  HUB_FAKE_UPLOAD=1   가짜 업로더 강제 (안 켜면 토큰 없는 채널은 올리기가 '다시 인증 필요'로 멈춤)
  HUB_FAKE_ERROR      가짜 업로더 오류 흉내: transient | quota | upload_limit | auth | bad_request
  HUB_FAKE_SECONDS    가짜 업로드 걸리는 시간 (기본 6)
  HUB_FAKE_STATS      가짜 통계 흉내: no_scope (통계 권한 없는 토큰처럼)
  HUB_STATS_HOURS     통계 가져올 때(공개 뒤 몇 시간), 쉼표로 2개 (기본 24,72). 시험할 땐 0.01,0.02 처럼 줄임
  YT_UPLOAD_DIR       비밀 폴더 (없으면 위 폴더로 올라가며 _키/youtube_upload)
  IG_KEY_DIR          인스타 토큰 폴더 (없으면 위 폴더로 올라가며 _키/instagram). 토큰이 없으면 가짜 인스타
  HUB_FAKE_IG_ERROR   가짜 인스타 오류 흉내: transient | auth | bad_request | container_error
"""
import json
import os
import pathlib
import secrets
from functools import lru_cache

HUB_DIR = pathlib.Path(__file__).resolve().parent
PROJECT = HUB_DIR.parent


def _env(name, default=None):
    v = os.environ.get(name)
    return v if v not in (None, "") else default


def key_dir():
    """upload/yt_upload_test.py 와 같은 방식. 없으면 None (그럼 가짜 업로더)."""
    if _env("YT_UPLOAD_DIR"):
        return pathlib.Path(_env("YT_UPLOAD_DIR"))
    for p in HUB_DIR.parents:
        d = p / "_키" / "youtube_upload"
        if d.is_dir():
            return d
    return None


def ig_key_dir():
    if _env("IG_KEY_DIR"):
        return pathlib.Path(_env("IG_KEY_DIR"))
    for p in HUB_DIR.parents:
        d = p / "_키" / "instagram"
        if d.is_dir():
            return d
    return None


class Settings:
    def __init__(self):
        cfg_path = pathlib.Path(_env("HUB_CONFIG", HUB_DIR / "hub_config.json"))
        self.file = json.loads(cfg_path.read_text(encoding="utf-8")) if cfg_path.exists() else {}
        f = self.file
        self.data_dir = pathlib.Path(_env("HUB_DATA_DIR", PROJECT / "hub_data")).resolve()
        self.dev = _env("HUB_DEV") == "1"
        self.host = _env("HUB_HOST", "127.0.0.1")
        self.port = int(_env("HUB_PORT", f.get("port", 8090)))
        self.public_url = _env("HUB_PUBLIC_URL", f.get("public_url", f"http://{self.host}:{self.port}")).rstrip("/")
        self.cf_team = _env("HUB_CF_TEAM_DOMAIN", f.get("cf_team_domain", ""))
        self.cf_aud = _env("HUB_CF_AUD", f.get("cf_aud", ""))
        emails = _env("HUB_ALLOWED_EMAILS")
        self.allowed_emails = {e.strip().lower() for e in (emails.split(",") if emails else f.get("allowed_emails", [])) if e.strip()}
        self.ntfy_topic = _env("HUB_NTFY_TOPIC", f.get("ntfy_topic", ""))
        self.ntfy_server = _env("HUB_NTFY_SERVER", f.get("ntfy_server", "https://ntfy.sh")).rstrip("/")
        self.global_daily_cap = int(f.get("global_daily_cap", 0))
        self.min_gap_hours = float(f.get("min_gap_hours", 6))
        self.near_dup_threshold = float(f.get("near_dup_threshold", 10))
        self.lock_timeout_min = int(f.get("lock_timeout_min", 10))
        self.poll_seconds = int(_env("HUB_POLL_SECONDS", f.get("poll_seconds", 30)))
        self.ai_note = f.get("ai_note", "This video was made with AI.")
        self.channels = f.get("channels", [])
        self.fake_upload = _env("HUB_FAKE_UPLOAD") == "1"
        self.fake_error = _env("HUB_FAKE_ERROR", "")
        self.fake_seconds = float(_env("HUB_FAKE_SECONDS", 6))
        self.fake_stats = _env("HUB_FAKE_STATS", "")
        self.stats_hours = [float(x) for x in _env("HUB_STATS_HOURS", "24,72").split(",")][:2]
        self.repeat_warn_pct = int(f.get("repeat_warn_pct", 45))
        self.key_dir = key_dir()
        self.ig_key_dir = ig_key_dir()
        self.fake_ig_error = _env("HUB_FAKE_IG_ERROR", "")
        self.bundle_min_seconds = float(f.get("bundle_min_seconds", 62))
        self.bundle_max_items = int(f.get("bundle_max_items", 4))
        self.secret = self._secret()

    def channel_cfg(self, cid):
        """설정 파일의 채널 고정 값(언어·AI 표시·인스타·틱톡 묶음). 없는 채널이면 동물 채널 기본값."""
        c = next((c for c in self.channels if c["id"] == cid), {})
        return {"language": c.get("language", "en"), "synthetic": c.get("synthetic", True),
                "instagram": c.get("instagram", False), "tiktok_bundle": c.get("tiktok_bundle", False),
                "ai_note": self.ai_note if c.get("synthetic", True) else ""}

    def _secret(self):
        if _env("HUB_SECRET"):
            return _env("HUB_SECRET")
        if self.key_dir and (self.key_dir / "hub_secret.txt").exists():
            return (self.key_dir / "hub_secret.txt").read_text(encoding="utf-8").strip()
        return secrets.token_hex(32)  # 개발용: 재시작하면 세션이 새로 시작될 뿐

    # 폴더
    @property
    def incoming(self): return self.data_dir / "incoming"
    @property
    def pending(self): return self.data_dir / "pending"
    @property
    def archive(self): return self.data_dir / "archive"
    @property
    def db_path(self): return self.data_dir / "hub.db"
    @property
    def feedback(self): return self.data_dir / "feedback"
    @property
    def redo(self): return self.data_dir / "redo"
    @property
    def bundles(self): return self.data_dir / "bundles"
    @property
    def produce(self): return self.data_dir / "produce"   # 제작 요청 파일(PC 가 읽음)

    def ensure_dirs(self):
        for d in (self.incoming, self.pending, self.archive / "uploaded", self.archive / "rejected",
                  self.archive / "redo", self.redo, self.feedback, self.bundles, self.produce):
            d.mkdir(parents=True, exist_ok=True)


@lru_cache(maxsize=1)
def get():
    return Settings()


def reset():
    """테스트용: 환경변수를 바꾼 뒤 다시 읽기."""
    get.cache_clear()
