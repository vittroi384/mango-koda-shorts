"""시간 도우미. DB에는 UTC ISO 문자열('2026-12-01T10:00:00+00:00'), 화면은 한국 시간."""
import datetime as dt
from zoneinfo import ZoneInfo

UTC = dt.timezone.utc
KST = ZoneInfo("Asia/Seoul")
PT = ZoneInfo("America/Los_Angeles")  # 유튜브 쿼터가 초기화되는 기준


def now():
    return dt.datetime.now(UTC).replace(microsecond=0)


def iso(t):
    return t.astimezone(UTC).isoformat() if t else None


def parse(s):
    return dt.datetime.fromisoformat(s) if s else None


def kst(t):
    return t.astimezone(KST)


def fmt_kst(s, with_date=True):
    """'12/1 19:00' 형식."""
    t = parse(s) if isinstance(s, str) else s
    if not t:
        return ""
    k = kst(t)
    return f"{k.month}/{k.day} {k:%H:%M}" if with_date else f"{k:%H:%M}"


def parse_kst_local(value):
    """<input type=datetime-local> 값('2026-12-01T19:00')을 한국 시간으로 읽어 UTC로."""
    t = dt.datetime.fromisoformat(value)
    if t.tzinfo is None:
        t = t.replace(tzinfo=KST)
    return t.astimezone(UTC)


def to_kst_local(t):
    return kst(t).strftime("%Y-%m-%dT%H:%M") if t else ""


def at_kst(day, hhmm):
    """한국 날짜 day(date)의 hh:mm 을 UTC로."""
    h, m = map(int, hhmm.split(":"))
    return dt.datetime(day.year, day.month, day.day, h, m, tzinfo=KST).astimezone(UTC)


def next_pt_midnight_plus(t, minutes=10):
    p = t.astimezone(PT)
    nxt = dt.datetime(p.year, p.month, p.day, tzinfo=PT) + dt.timedelta(days=1, minutes=minutes)
    return nxt.astimezone(UTC)
