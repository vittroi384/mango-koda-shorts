"""YouTube 업로더. 진짜(google-api-python-client)와 가짜 두 가지.

가짜를 쓰는 경우: HUB_FAKE_UPLOAD=1. 토큰 파일이 없으면 화면 표시·통계는 가짜로 보이지만, 올리기는 '다시 인증 필요'로 멈춘다(12-07).
가짜 오류 흉내: HUB_FAKE_ERROR = transient | quota | upload_limit | auth | bad_request
"""
import json
import random
import string
import time

from . import config

SCOPES_HINT = ["https://www.googleapis.com/auth/youtube.upload", "https://www.googleapis.com/auth/youtube.readonly",
               "https://www.googleapis.com/auth/youtube.force-ssl",  # force-ssl: 고정 댓글·자막(12-01)
               "https://www.googleapis.com/auth/yt-analytics.readonly"]  # 구독/비구독 시청 비율(엔딩 구독 카드, 12-01)
ANALYTICS_SCOPE = "https://www.googleapis.com/auth/yt-analytics.readonly"
COMMENT_SCOPES = {"https://www.googleapis.com/auth/youtube.force-ssl", "https://www.googleapis.com/auth/youtube"}


READ_SCOPES = {"https://www.googleapis.com/auth/youtube.readonly", "https://www.googleapis.com/auth/youtube",
               "https://www.googleapis.com/auth/youtube.force-ssl"}  # 통계 조회가 되는 범위


class UploadError(Exception):
    """kind: transient | quota | upload_limit | auth | bad_request | no_scope(통계 조회 범위 없음)"""

    def __init__(self, kind, message, reset_session=False):
        super().__init__(message)
        self.kind = kind
        self.reset_session = reset_session


# ───────────────────────── 가짜 ─────────────────────────
class FakeUploader:
    mode = "fake"

    def __init__(self, s):
        self.s = s

    def refresh(self, channel):
        if self.s.fake_error == "auth":
            raise UploadError("auth", "invalid_grant: Token has been expired or revoked. (가짜)")

    def find_marker(self, channel, marker):
        return None

    def upload(self, channel, path, body, resumable_uri, on_progress, on_session):
        total = path.stat().st_size
        if not resumable_uri:
            on_session("fake://session/" + "".join(random.choices(string.ascii_lowercase, k=12)))
        steps = 10
        for i in range(1, steps + 1):
            time.sleep(self.s.fake_seconds / steps)
            on_progress(total * i // steps, total)
            if i == 4 and self.s.fake_error:
                e = self.s.fake_error
                if e == "transient":
                    raise UploadError("transient", "503 Service Unavailable (가짜)")
                if e == "quota":
                    raise UploadError("quota", "403 quotaExceeded (가짜)")
                if e == "upload_limit":
                    raise UploadError("upload_limit", "403 uploadLimitExceeded (가짜)")
                if e == "bad_request":
                    raise UploadError("bad_request", "400 invalidTitle: 제목에 쓸 수 없는 글자 (가짜)")
        return "FAKE" + "".join(random.choices(string.ascii_letters + string.digits, k=7))

    def check_processed(self, channel, video_id):
        return {"uploadStatus": "processed", "madeForKids": False}

    def post_comment(self, channel, video_id, text):
        if self.s.fake_stats == "no_scope":
            raise UploadError("no_scope", "가짜: 댓글 권한 없음")
        return "fakecomment_" + video_id

    def upload_caption(self, channel, video_id, lang, path, name=""):
        if self.s.fake_stats == "no_scope":
            raise UploadError("no_scope", "가짜: 자막 권한 없음")
        return f"fakecaption_{video_id}_{lang}"

    def audience(self, channel):
        """가짜: 구독자 수와 최근 28일 조회 중 비구독 비율."""
        if self.s.fake_stats == "no_scope":
            raise UploadError("no_scope", "가짜: 애널리틱스 권한 없음")
        return {"subs": 8200, "nonsub_pct": 87.0}

    def channel_id(self, channel):
        self.refresh(channel)
        return None

    def video_stats(self, channel, ids, stage_of=None):
        """그럴듯한 가짜 숫자. 같은 영상은 늘 같은 값, 72h(단계 1)가 24h 보다 큼."""
        if self.s.fake_stats == "no_scope":
            raise UploadError("no_scope", "토큰에 youtube.readonly 범위 없음 (가짜)")
        out = {}
        for vid in ids:
            r = random.Random(vid)
            views = r.randint(180, 9000)
            if (stage_of or {}).get(vid, 0) >= 1:
                views = int(views * r.uniform(1.6, 3.2))
            out[vid] = {"views": views, "likes": int(views * r.uniform(0.02, 0.06)),
                        "comments": int(views * r.uniform(0.001, 0.006))}
        return out


# ───────────────────────── 진짜 ─────────────────────────
def _classify_http(e):
    from googleapiclient.errors import HttpError

    assert isinstance(e, HttpError)
    status = e.resp.status
    reason = ""
    try:
        reason = json.loads(e.content)["error"]["errors"][0].get("reason", "")
    except Exception:
        pass
    msg = f"{status} {reason or ''} {getattr(e, 'reason', '')}".strip()
    if status in (500, 502, 503, 504):
        return UploadError("transient", msg)
    if status == 404:  # resumable 세션이 만료됨 → 처음부터
        return UploadError("transient", msg, reset_session=True)
    if status == 403 and reason == "quotaExceeded":
        return UploadError("quota", msg)
    if status == 403 and reason == "uploadLimitExceeded":
        return UploadError("upload_limit", msg)
    if status == 401:
        return UploadError("auth", msg)
    return UploadError("bad_request", msg)


class YouTubeUploader:
    mode = "real"

    def __init__(self, s):
        self.s = s
        self._yt = {}

    def _token(self, channel):
        return self.s.key_dir / f"token_{channel}.json"

    def _creds(self, channel):
        from google.oauth2.credentials import Credentials
        return Credentials.from_authorized_user_file(str(self._token(channel)))  # 범위는 토큰에 든 그대로

    def refresh(self, channel):
        from google.auth.exceptions import RefreshError
        from google.auth.transport.requests import Request
        from googleapiclient.discovery import build

        try:
            creds = self._creds(channel)
            creds.refresh(Request())
        except RefreshError as e:
            raise UploadError("auth", f"invalid_grant: {e}")
        except (OSError, ValueError) as e:
            raise UploadError("transient", f"토큰 갱신 중 오류: {e}")
        self._token(channel).write_text(creds.to_json(), encoding="utf-8")
        self._yt[channel] = build("youtube", "v3", credentials=creds, cache_discovery=False)

    def _api(self, channel):
        if channel not in self._yt:
            self.refresh(channel)
        return self._yt[channel]

    def find_marker(self, channel, marker):
        """'다 올라갔는데 응답을 못 받은' 경우 확인: 채널 업로드 목록 최근 50개 설명에서 표식 찾기."""
        from googleapiclient.errors import HttpError
        yt = self._api(channel)
        try:
            ch = yt.channels().list(part="contentDetails", mine=True).execute()
            pl = ch["items"][0]["contentDetails"]["relatedPlaylists"]["uploads"]
            res = yt.playlistItems().list(part="snippet", playlistId=pl, maxResults=50).execute()
        except (HttpError, KeyError, IndexError) as e:
            print(f"[uploader] 표식 확인 못 함(readonly 범위 없음 등): {e}")
            return None
        for it in res.get("items", []):
            if marker in it["snippet"].get("description", ""):
                return it["snippet"]["resourceId"]["videoId"]
        return None

    def upload(self, channel, path, body, resumable_uri, on_progress, on_session):
        from googleapiclient.errors import HttpError
        from googleapiclient.http import MediaFileUpload

        yt = self._api(channel)
        media = MediaFileUpload(str(path), mimetype="video/mp4", resumable=True, chunksize=8 * 1024 * 1024)
        req = yt.videos().insert(part="snippet,status,paidProductPlacementDetails", body=body, media_body=media)
        if resumable_uri:  # 이어 올리기: 세션 주소를 넣고 '오류 상태'로 두면 다음 요청이 진행 위치부터 물어본다
            req.resumable_uri = resumable_uri
            req._in_error_state = True
        last_uri, resp = resumable_uri, None
        try:
            while resp is None:
                status, resp = req.next_chunk(num_retries=0)
                if req.resumable_uri and req.resumable_uri != last_uri:
                    last_uri = req.resumable_uri
                    on_session(last_uri)
                if status:
                    on_progress(status.resumable_progress, status.total_size)
        except HttpError as e:
            raise _classify_http(e)
        except (OSError, TimeoutError) as e:
            raise UploadError("transient", f"네트워크: {e}")
        except Exception as e:  # httplib2 오류 등
            if type(e).__module__.startswith(("httplib2", "ssl", "socket")):
                raise UploadError("transient", f"네트워크: {e}")
            raise
        on_progress(path.stat().st_size, path.stat().st_size)
        return resp["id"]

    def check_processed(self, channel, video_id):
        try:
            res = self._api(channel).videos().list(part="status,processingDetails", id=video_id).execute()
            st = res["items"][0]["status"]
            return {"uploadStatus": st.get("uploadStatus"), "madeForKids": st.get("madeForKids")}
        except Exception as e:
            print(f"[uploader] 처리 상태 확인 실패: {e}")
            return None

    def post_comment(self, channel, video_id, text):
        """채널 이름으로 맨 위 댓글(commentThreads.insert, 50단위). 고정은 API 가 없어서 사람이 앱에서."""
        from googleapiclient.errors import HttpError

        scopes = set(self._creds(channel).scopes or [])
        if scopes and not scopes & COMMENT_SCOPES:
            raise UploadError("no_scope", "토큰에 youtube.force-ssl 범위 없음 → 1단계 auth 를 다시")
        body = {"snippet": {"videoId": video_id, "topLevelComment": {"snippet": {"textOriginal": text}}}}
        try:
            res = self._api(channel).commentThreads().insert(part="snippet", body=body).execute()
        except HttpError as e:
            err = _classify_http(e)
            if e.resp.status == 403 and "insufficient" in str(err).lower():
                raise UploadError("no_scope", str(err))
            raise err
        return res.get("id")

    def upload_caption(self, channel, video_id, lang, path, name=""):
        """대사 자막(SRT) 한 언어(captions.insert, 400단위). 비공개·예약 상태에서도 됨."""
        from googleapiclient.errors import HttpError
        from googleapiclient.http import MediaFileUpload

        scopes = set(self._creds(channel).scopes or [])
        if scopes and not scopes & COMMENT_SCOPES:
            raise UploadError("no_scope", "토큰에 youtube.force-ssl 범위 없음 → 1단계 auth 를 다시")
        body = {"snippet": {"videoId": video_id, "language": lang, "name": name, "isDraft": False}}
        try:
            res = self._api(channel).captions().insert(
                part="snippet", body=body, media_body=MediaFileUpload(str(path), mimetype="application/octet-stream")).execute()
        except HttpError as e:
            err = _classify_http(e)
            if e.resp.status == 403 and "insufficient" in str(err).lower():
                raise UploadError("no_scope", str(err))
            raise err
        return res.get("id")

    def audience(self, channel):
        """구독자 수(channels.list, 1단위) + 최근 28일 조회 중 비구독 비율(YouTube Analytics subscribedStatus)."""
        import datetime as _dt

        from googleapiclient.discovery import build

        res = self._api(channel).channels().list(part="statistics", mine=True).execute()
        subs = int(res["items"][0]["statistics"].get("subscriberCount", 0))
        scopes = set(self._creds(channel).scopes or [])
        if scopes and ANALYTICS_SCOPE not in scopes:
            return {"subs": subs, "nonsub_pct": None}
        yta = build("youtubeAnalytics", "v2", credentials=self._creds(channel), cache_discovery=False)
        end = _dt.date.today()
        rep = yta.reports().query(ids="channel==MINE", startDate=str(end - _dt.timedelta(days=28)), endDate=str(end),
                                  metrics="views", dimensions="subscribedStatus").execute()
        by = {r[0]: r[1] for r in rep.get("rows", [])}
        total = sum(by.values())
        return {"subs": subs, "nonsub_pct": round(100 * by.get("UNSUBSCRIBED", 0) / total, 1) if total else None}

    def channel_id(self, channel):
        self.refresh(channel)
        try:
            res = self._yt[channel].channels().list(part="id", mine=True).execute()
            return res["items"][0]["id"]
        except Exception:
            return None

    def video_stats(self, channel, ids, stage_of=None):
        """videos.list(part=statistics), id 는 최대 50개 → 1단위. 범위가 없으면 부르지 않고 no_scope."""
        from googleapiclient.errors import HttpError

        scopes = set(self._creds(channel).scopes or [])
        if scopes and not scopes & READ_SCOPES:
            raise UploadError("no_scope", "토큰에 youtube.readonly 범위 없음 → 1단계 auth 를 다시")
        try:
            res = self._api(channel).videos().list(part="statistics", id=",".join(ids[:50]), maxResults=50).execute()
        except HttpError as e:
            err = _classify_http(e)
            if e.resp.status == 403 and "insufficient" in str(err).lower():
                raise UploadError("no_scope", str(err))
            raise err
        out = {}
        for v in res.get("items", []):
            st = v.get("statistics", {})
            out[v["id"]] = {"views": int(st.get("viewCount", 0)), "likes": int(st.get("likeCount", 0)),
                            "comments": int(st.get("commentCount", 0))}
        return out


def token_exists(s, channel):
    return bool(s.key_dir and (s.key_dir / f"token_{channel}.json").exists())


def for_channel(channel, s=None, strict=False):
    """strict(실제로 올리거나 토큰을 점검할 때): 가짜를 켜지 않았는데 토큰 파일이 없으면 가짜로 넘어가지 않고 auth 오류.
    전엔 토큰이 없으면 조용히 가짜로 '올라감' 처리가 됐다(12-07)."""
    s = s or config.get()
    if s.fake_upload:
        return FakeUploader(s)
    if not token_exists(s, channel):
        if strict:
            raise UploadError("auth", "토큰 파일 없음 (가짜로 시험하려면 HUB_FAKE_UPLOAD=1)")
        return FakeUploader(s)
    return YouTubeUploader(s)
