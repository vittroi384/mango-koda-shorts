"""로그인(Cloudflare Access JWT), 세션 쿠키, CSRF, 1회용 폼 nonce."""
import datetime as dt
import hashlib
import hmac
import secrets
from urllib.parse import urlsplit

import jwt

from . import config, times

LOCAL = {"127.0.0.1", "::1", "localhost"}
_jwks = {}


class Denied(Exception):
    pass


def _jwks_client(team):
    if team not in _jwks:
        _jwks[team] = jwt.PyJWKClient(f"https://{team}/cdn-cgi/access/certs", cache_keys=True, lifespan=3600)
    return _jwks[team]


def verify_access_jwt(token, s):
    """Cloudflare Access 가 붙여 준 JWT를 팀 공개키로 확인하고 이메일을 돌려준다."""
    if not (s.cf_team and s.cf_aud and s.allowed_emails):
        raise Denied("Cloudflare Access 설정 없음 (HUB_CF_TEAM_DOMAIN, HUB_CF_AUD, HUB_ALLOWED_EMAILS)")
    try:
        key = _jwks_client(s.cf_team).get_signing_key_from_jwt(token).key
        claims = jwt.decode(token, key, algorithms=["RS256"], audience=s.cf_aud, issuer=f"https://{s.cf_team}")
    except Exception as e:
        raise Denied(f"JWT 확인 실패: {type(e).__name__}")
    email = (claims.get("email") or "").lower()
    if email not in s.allowed_emails:
        raise Denied("허용되지 않은 이메일")
    return email


def who(request):
    """요청한 사람. 개발 모드면 127.0.0.1 직접 요청만 통과(cloudflared 를 거친 요청은 Cf- 헤더가 있어 제외)."""
    s = config.get()
    h = request.headers
    client = request.client.host if request.client else ""
    if s.dev and client in LOCAL and not any(k.lower().startswith("cf-") for k in h.keys()):
        return "dev@local"
    token = h.get("cf-access-jwt-assertion")
    if not token:
        raise Denied("로그인 헤더 없음")
    return verify_access_jwt(token, s)


# 세션·CSRF ─ 세션 쿠키는 무작위 id, CSRF 토큰은 그 id 의 HMAC (서버에 저장 안 함)
COOKIE = "hub_sid"


def new_sid():
    return secrets.token_urlsafe(24)


def csrf_token(sid):
    return hmac.new(config.get().secret.encode(), f"csrf:{sid}".encode(), hashlib.sha256).hexdigest()


def check_csrf(request, form):
    sid = request.cookies.get(COOKIE, "")
    tok = form.get("csrf", "")
    if not sid or not tok or not hmac.compare_digest(tok, csrf_token(sid)):
        raise Denied("CSRF 토큰 불일치")
    origin = request.headers.get("origin") or request.headers.get("referer")
    if not origin:
        raise Denied("Origin 없음")
    o = urlsplit(origin)
    host = request.headers.get("host", "")
    allowed = {host, urlsplit(config.get().public_url).netloc}
    if o.netloc not in allowed:
        raise Denied(f"다른 곳에서 온 요청: {o.netloc}")


def new_nonce(con, item_id):
    n = secrets.token_urlsafe(16)
    con.execute("DELETE FROM nonces WHERE created_at<?", (times.iso(times.now() - dt.timedelta(days=2)),))
    con.execute("INSERT INTO nonces(nonce,item_id,created_at) VALUES(?,?,?)", (n, item_id, times.iso(times.now())))
    return n


def use_nonce(con, nonce, item_id):
    """한 번만 쓸 수 있다. 쓰였으면 False."""
    if not nonce:
        return False
    return con.execute("DELETE FROM nonces WHERE nonce=? AND item_id=?", (nonce, item_id)).rowcount == 1
