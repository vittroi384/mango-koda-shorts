"""YouTube Data API v3 로 쇼츠 동향 수집. 키는 _키/youtube_api_key.txt (환경변수 YT_API_KEY 가 있으면 그것).

    python research/yt_api.py niche   [--days 30]   → research/data/niche_<날짜>.csv
    python research/yt_api.py general [--days 7]    → research/data/general_<날짜>.csv
    python research/yt_api.py baseline              → 장르별 평범한 업로드 표본(기준선용, 할당량 1,400)
    python research/yt_api.py quota                 → 오늘 이 스크립트가 쓴 할당량(대략)

할당량(2026-06~ 묶음 분리): search.list 는 하루 100회 따로, 나머지(videos/channels 50개당 1)는 하루 10,000단위.
손으로 돌리는 명령(niche/general/baseline)은 검색 90회에서 멈춘다(radar 몫 10회 남김).
"""
import csv
import datetime as dt
import json
import os
import pathlib
import re
import sys
import time
import urllib.parse
import urllib.request

HERE = pathlib.Path(__file__).resolve().parent
DATA = HERE / "data"
def _key_file():
    """환경변수 YT_KEY_FILE, 없으면 위 폴더로 올라가며 '_키/youtube_api_key.txt' 를 찾는다(절대 경로 안 박음)."""
    if os.environ.get("YT_KEY_FILE"):
        return pathlib.Path(os.environ["YT_KEY_FILE"])
    for p in HERE.parents:
        f = p / "_키" / "youtube_api_key.txt"
        if f.exists():
            return f
    raise SystemExit("키 파일을 못 찾음: _키/youtube_api_key.txt 또는 환경변수 YT_KEY_FILE")


API = "https://www.googleapis.com/youtube/v3/"
USAGE = DATA / "quota_log.json"

# 우리 장르: 몇 명이면 이기나 / 군사·역사 대결 / 동물 vs 사람 / 전투 시뮬레이터
NICHE = {
    "how_many": ["how many would it take to beat", "how many people to beat", "how many soldiers to stop",
                 "how many men vs", "how many zombies"],
    "vs_battle": ["who would win battle", "army vs army", "1 tank vs", "1 vs 100 soldiers", "modern army vs ancient"],
    "history": ["roman legion vs", "spartans vs", "medieval knights vs", "samurai vs", "vikings vs"],
    "animal_human": ["gorilla vs humans", "animal vs human who would win", "how many men to beat a lion", "bear vs"],
    "simulator": ["UEBS 2", "ultimate epic battle simulator", "battle simulation", "totally accurate battle simulator"],
    "military": ["military comparison", "tank vs tank", "weapon comparison"],
}
# 일반 동향: 유튜브 카테고리별 최근 조회수 상위 짧은 영상
CATEGORIES = {"1": "Film & Animation", "2": "Autos", "10": "Music", "15": "Pets & Animals", "17": "Sports",
              "20": "Gaming", "22": "People & Blogs", "23": "Comedy", "24": "Entertainment", "25": "News",
              "26": "Howto & Style", "27": "Education", "28": "Science & Tech"}


def key():
    # 12-10: 키 파일은 실제로 쓸 때만 찾음(전엔 불러오는 순간 찾아서, 환경변수 YT_API_KEY 가 있어도 파일이 없으면 죽음)
    return os.environ.get("YT_API_KEY") or _key_file().read_text(encoding="utf-8").strip()


SEARCH_LIMIT = 100      # 하루 search.list 한도. 손으로 돌리는 명령은 main 에서 90 으로 낮춤


def _today():
    return dt.datetime.now(dt.timezone(dt.timedelta(hours=-8))).date().isoformat()   # 할당량은 태평양 시간 자정에 초기화


def _log():
    try:                                                   # 12-10: 쓰다 끊겨 깨진 기록이면 빈 기록으로(전엔 이후 호출이 전부 죽음)
        log = json.loads(USAGE.read_text()) if USAGE.exists() else {}
    except ValueError:
        log = {}
    for d, v in log.items():                               # 옛 형식(합계 숫자 하나)은 units 로 옮김
        if isinstance(v, int):
            log[d] = {"search": 0, "units": v}
    return log


def searches_today():
    return _log().get(_today(), {}).get("search", 0)


def spend(path, units):
    """search 는 횟수로, 나머지는 단위로 따로 센다(쿼터 묶음이 다름)."""
    DATA.mkdir(exist_ok=True)
    log = _log()
    day = log.setdefault(_today(), {"search": 0, "units": 0})
    if path == "search":
        day["search"] += 1
    else:
        day["units"] += units
    tmp = USAGE.with_suffix(".tmp")                        # 12-10: 임시 파일에 쓰고 바꿔치기(쓰는 도중 꺼져도 안 깨지게)
    tmp.write_text(json.dumps(log, indent=1))
    os.replace(tmp, USAGE)


def call(path, units, **params):
    if path == "search" and searches_today() >= SEARCH_LIMIT:
        raise SystemExit(f"오늘 검색 {searches_today()}회 — 한도 {SEARCH_LIMIT}회에 닿아 멈춤(태평양 자정에 초기화)")
    params["key"] = key()
    for t in range(4):                                     # 연결 끊김(10054 등)·5xx 만 다시 시도
        try:
            with urllib.request.urlopen(API + path + "?" + urllib.parse.urlencode(params), timeout=30) as r:
                spend(path, units)
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code < 500:                               # 403 쿼터 초과·400 등은 다시 보내도 같음 → 바로 멈춤
                body = e.read().decode("utf-8", "replace")[:300]
                raise SystemExit(f"YouTube API {e.code} ({path}): {body}")
            if t == 3:
                raise
            time.sleep(5 * (t + 1))
        except (urllib.error.URLError, OSError):           # 12-03 점검: 본문 읽는 중 끊김·시간 초과도 다시
            if t == 3:
                raise
            time.sleep(5 * (t + 1))


def search(q, days, category=None, n=50, region="US"):
    after = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    p = dict(part="snippet", type="video", order="viewCount", videoDuration="short", publishedAfter=after,
             regionCode=region, relevanceLanguage="en", maxResults=n)
    if q:
        p["q"] = q
    if category:
        p["videoCategoryId"] = category
    return [i["id"]["videoId"] for i in call("search", 100, **p).get("items", [])]


def search_baseline(q, min_age=7, max_age=21, n=50, region="US"):
    """평범한 업로드 표본: 올린 지 7~21일 된 짧은 영상을 최신순으로(조회수와 상관없이) → 상위 몇 %의 기준선용."""
    now = dt.datetime.now(dt.timezone.utc)
    f = lambda d: (now - dt.timedelta(days=d)).strftime("%Y-%m-%dT%H:%M:%SZ")
    p = dict(part="snippet", type="video", order="date", videoDuration="short", publishedAfter=f(max_age),
             publishedBefore=f(min_age), regionCode=region, relevanceLanguage="en", maxResults=n, q=q)
    return [i["id"]["videoId"] for i in call("search", 100, **p).get("items", [])]


# 기준선을 잴 장르(검색어 하나 = 할당량 100)
BASELINE = {
    "how_many_vs": "how many vs who would win", "battle_sim": "battle simulation", "history_battle": "history battle",
    "military": "military", "animal_vs": "animal vs", "ai_animation": "ai animation", "satisfying": "satisfying",
    "facts": "facts you didn't know", "gaming_gta6": "gta 6", "funny_pets": "funny dog", "minecraft": "minecraft",
    "kids_cartoon": "cartoon for kids", "diy": "diy hack", "comedy_skit": "comedy skit",
}


def run_baseline():
    seen = {}
    for g, q in BASELINE.items():
        for vid in search_baseline(q):
            seen.setdefault(vid, g)
    rows = []
    for r in details(list(seen)):
        r["group"] = seen[r["id"]]
        rows.append(r)
    rows = [r for r in rows if r["seconds"] and r["seconds"] <= 180]
    return save(rows, "baseline_7to21d")


def iso_seconds(d):
    m = re.fullmatch(r"P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", d or "")
    if not m:
        return None
    dd, h, mi, s = (int(x or 0) for x in m.groups())
    return dd * 86400 + h * 3600 + mi * 60 + s


def details(ids):
    out = []
    for i in range(0, len(ids), 50):
        r = call("videos", 1, part="snippet,statistics,contentDetails", id=",".join(ids[i:i + 50]))
        out += r.get("items", [])
    chans = list({v["snippet"]["channelId"] for v in out})
    subs = {}
    for i in range(0, len(chans), 50):
        r = call("channels", 1, part="statistics", id=",".join(chans[i:i + 50]))
        for c in r.get("items", []):
            subs[c["id"]] = int(c["statistics"].get("subscriberCount", 0) or 0)
    now = dt.datetime.now(dt.timezone.utc)
    rows = []
    for v in out:
        sn, st = v["snippet"], v["statistics"]
        pub = dt.datetime.fromisoformat(sn["publishedAt"].replace("Z", "+00:00"))
        age = max((now - pub).total_seconds() / 86400, .25)
        views = int(st.get("viewCount", 0) or 0)
        rows.append(dict(id=v["id"], title=sn["title"], channel=sn["channelTitle"], channel_id=sn["channelId"],
                         subs=subs.get(sn["channelId"]), published=pub.date().isoformat(), age_days=round(age, 1),
                         seconds=iso_seconds(v["contentDetails"].get("duration")), views=views,
                         views_per_day=int(views / age), likes=int(st.get("likeCount", 0) or 0),
                         comments=int(st.get("commentCount", 0) or 0), category=sn.get("categoryId"),
                         lang=sn.get("defaultAudioLanguage") or sn.get("defaultLanguage"),
                         tags="|".join(sn.get("tags", [])[:15]), url=f"https://www.youtube.com/shorts/{v['id']}"))
    return rows


def save(rows, name):
    DATA.mkdir(exist_ok=True)
    path = DATA / f"{name}_{dt.date.today()}.csv"
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    return path


def run_niche(days):
    seen, rows = {}, []
    for group, qs in NICHE.items():
        for q in qs:
            for vid in search(q, days):
                seen.setdefault(vid, (group, q))
    for r in details(list(seen)):
        r["group"], r["query"] = seen[r["id"]]
        rows.append(r)
    rows = [r for r in rows if r["seconds"] and r["seconds"] <= 180]
    rows.sort(key=lambda r: -r["views_per_day"])
    return save(rows, f"niche_{days}d")


def run_general(days):
    seen, rows = {}, []
    for cid, name in CATEGORIES.items():
        for vid in search(None, days, category=cid):
            seen.setdefault(vid, name)
    for r in details(list(seen)):
        r["group"] = seen[r["id"]]
        rows.append(r)
    rows = [r for r in rows if r["seconds"] and r["seconds"] <= 180]
    rows.sort(key=lambda r: -r["views_per_day"])
    return save(rows, f"general_{days}d")


if __name__ == "__main__":
    a = sys.argv[1:]
    days = int(a[a.index("--days") + 1]) if "--days" in a else None
    if a[0] in ("niche", "general", "baseline"):
        SEARCH_LIMIT = 90                                  # 손 조사는 radar 몫 10회를 남기고 멈춤
    if a[0] == "niche":
        print(run_niche(days or 30))
    elif a[0] == "general":
        print(run_general(days or 7))
    elif a[0] == "baseline":
        print(run_baseline())
    elif a[0] == "quota":
        print(USAGE.read_text() if USAGE.exists() else "{}")
