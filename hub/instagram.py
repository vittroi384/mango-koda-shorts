"""인스타그램 릴스 게시 (Instagram API with Instagram Login, graph.instagram.com). 진짜와 가짜 두 가지.

순서: 컨테이너 만들기(video_url = 허브의 서명된 임시 주소) → 인스타가 영상을 받아 처리(status_code 가 FINISHED 될 때까지)
→ media_publish. 인스타 API 는 예약 게시가 없어서 유튜브 공개 시각이 되면 워커가 이 순서를 시작한다.

토큰 파일: <IG_KEY_DIR>/ig_<채널>.json  {"access_token", "ig_user_id", "username", "refreshed_at"}
  만들기: python upload/ig_token.py save --channel ch1   (자세한 건 docs/upload-step-instagram.md)
  장기 토큰은 60일. 워커가 7일마다 refresh_access_token 으로 늘린다(24시간 넘은 토큰만 갱신 가능).
"""
import datetime as dt
import json
import random
import string
import urllib.error
import urllib.parse
import urllib.request

from . import config, times

GRAPH = "https://graph.instagram.com"
VERSION = "v27.0"
REFRESH_EVERY = dt.timedelta(days=7)


class IGError(Exception):
    """kind: transient | auth | bad_request | limit"""

    def __init__(self, kind, message):
        super().__init__(message)
        self.kind = kind


def token_path(s, channel):
    return s.ig_key_dir / f"ig_{channel}.json" if s.ig_key_dir else None


def token_exists(s, channel):
    p = token_path(s, channel)
    return bool(p and p.exists())


# ───────────────────────── 가짜 ─────────────────────────
class FakeIG:
    mode = "fake"

    def __init__(self, s):
        self.s = s

    def _maybe_fail(self, step):
        e = self.s.fake_ig_error
        if e == "auth" and step == "refresh":
            raise IGError("auth", "Error validating access token (가짜)")
        if e == "transient" and step == "create":
            raise IGError("transient", "500 An unexpected error has occurred (가짜)")
        if e == "bad_request" and step == "create":
            raise IGError("bad_request", "400 The video file you selected is in a format that we don't support (가짜)")

    def refresh_if_due(self, channel):
        self._maybe_fail("refresh")

    def create_container(self, channel, video_url, caption, ai):
        self._maybe_fail("create")
        return "FAKECT" + "".join(random.choices(string.digits, k=8))

    def container_status(self, channel, container_id):
        return "ERROR" if self.s.fake_ig_error == "container_error" else "FINISHED"

    def publish(self, channel, container_id):
        return "FAKEIG" + "".join(random.choices(string.digits, k=8))


# ───────────────────────── 진짜 ─────────────────────────
class InstagramAPI:
    mode = "real"

    def __init__(self, s):
        self.s = s

    def _tok(self, channel):
        return json.loads(token_path(self.s, channel).read_text(encoding="utf-8"))

    def _save(self, channel, data):
        token_path(self.s, channel).write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")

    def _call(self, method, path, params):
        url = f"{GRAPH}/{path}"
        data = None
        if method == "GET":
            url += "?" + urllib.parse.urlencode(params)
        else:
            data = urllib.parse.urlencode(params).encode()
        req = urllib.request.Request(url, data=data, method=method)
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")[:400]
            try:
                err = json.loads(body).get("error", {})
            except ValueError:
                err = {}
            code = err.get("code")
            msg = f"{e.code} {err.get('message') or body}"
            if e.code >= 500 or code in (1, 2, -2):  # 일시 오류
                raise IGError("transient", msg)
            if code == 190 or e.code == 401:  # 토큰 만료·폐기
                raise IGError("auth", msg)
            if code in (4, 9, 17, 32, 613) or err.get("error_subcode") == 2207042:  # 호출 한도·게시 한도
                raise IGError("limit", msg)
            raise IGError("bad_request", msg)
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise IGError("transient", f"네트워크: {e}")

    def refresh_if_due(self, channel):
        t = self._tok(channel)
        last = times.parse(t.get("refreshed_at"))
        if last and times.now() - last < REFRESH_EVERY:
            return
        res = self._call("GET", "refresh_access_token", {"grant_type": "ig_refresh_token", "access_token": t["access_token"]})
        t.update(access_token=res["access_token"], refreshed_at=times.iso(times.now()),
                 expires_at=times.iso(times.now() + dt.timedelta(seconds=int(res.get("expires_in", 0)))))
        self._save(channel, t)

    def create_container(self, channel, video_url, caption, ai):
        t = self._tok(channel)
        p = {"media_type": "REELS", "video_url": video_url, "caption": caption, "share_to_feed": "true",
             "access_token": t["access_token"]}
        if ai:
            p["is_ai_generated"] = "true"
        return self._call("POST", f"{VERSION}/{t['ig_user_id']}/media", p)["id"]

    def container_status(self, channel, container_id):
        t = self._tok(channel)
        res = self._call("GET", f"{VERSION}/{container_id}", {"fields": "status_code,status", "access_token": t["access_token"]})
        return res.get("status_code") or "IN_PROGRESS"

    def publish(self, channel, container_id):
        t = self._tok(channel)
        return self._call("POST", f"{VERSION}/{t['ig_user_id']}/media_publish",
                          {"creation_id": container_id, "access_token": t["access_token"]})["id"]


def for_channel(channel, s=None, strict=False):
    """strict(실제로 게시할 때): 가짜를 켜지 않았는데 토큰 파일이 없으면 가짜로 넘어가지 않고 auth 오류(uploader.for_channel 과 같게)."""
    s = s or config.get()
    if s.fake_upload:
        return FakeIG(s)
    if not token_exists(s, channel):
        if strict:
            raise IGError("auth", "인스타 토큰 파일 없음 (가짜로 시험하려면 HUB_FAKE_UPLOAD=1)")
        return FakeIG(s)
    return InstagramAPI(s)
