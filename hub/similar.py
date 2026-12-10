"""반복 콘텐츠 점수: 최근 10편(올라감·예약됨·대기, 그리고 올리는 중)과 얼마나 닮았나.

점수 = 제목+요약 단어 겹침(자카드)과 프레임 dHash 닮음의 평균. 한쪽이 비면 있는 쪽만.
- 단어: 영어는 단어(흔한 말 뺌), 한국어는 글자 2개씩 묶음(조사가 붙어도 겹치게)
- 프레임: 같은 초끼리 해밍 거리 평균 d(0~64) → 1 - d/32 (무작위 영상끼리가 대략 32라 0 근처)
경고만 한다. 수락은 막지 않는다.
"""
import json
import re

from . import db, media

RECENT = 10
STATES = ("uploaded", "scheduled", "pending", "approved", "uploading", "queued")
STOP = {"the", "a", "an", "and", "or", "of", "to", "in", "on", "for", "with", "his", "her", "is", "it", "at",
        "vs", "from", "by", "be", "gets", "get", "who", "what"}
WORD = re.compile(r"[a-z0-9]+|[가-힣]+")


def tokens(*texts):
    out = set()
    for t in texts:
        for w in WORD.findall((t or "").lower()):
            if w[0] >= "가":
                out.update(w[i:i + 2] for i in range(len(w) - 1))
            elif len(w) > 1 and w not in STOP:
                out.add(w)
    return out


def jaccard(a, b):
    return len(a & b) / len(a | b) if a and b else None


def frame_sim(ha, hb):
    d = media.dhash_distance(ha or [], hb or [])
    return None if d is None else max(0.0, 1 - d / 32)


def score(a, b):
    """두 items 행 → (점수 0~1, 단어, 프레임). 비교할 것이 없으면 점수 0."""
    t = jaccard(tokens(a["title"], a["summary"]), tokens(b["title"], b["summary"]))
    f = frame_sim(json.loads(a["dhash_json"] or "[]"), json.loads(b["dhash_json"] or "[]"))
    parts = [x for x in (t, f) if x is not None]
    return (sum(parts) / len(parts) if parts else 0.0), t, f


def recent(con, exclude=None):
    q = ",".join("?" * len(STATES))
    rows = con.execute(f"SELECT * FROM items WHERE state IN ({q}) AND id IS NOT ? ORDER BY ingested_at DESC LIMIT ?",
                       (*STATES, exclude, RECENT)).fetchall()
    return rows


def warn_pct(con):
    return int(db.kv_get(con, "repeat_warn_pct", 45))


def top(con, it, n=3):
    """가장 닮은 편 n개: [{id, title, pct, text_pct, frame_pct}] 높은 순."""
    out = []
    for o in recent(con, exclude=it["id"]):
        sc, t, f = score(it, o)
        out.append({"id": o["id"], "title": o["title"], "state": o["state"], "pct": round(100 * sc),
                    "text_pct": None if t is None else round(100 * t), "frame_pct": None if f is None else round(100 * f)})
    out.sort(key=lambda x: -x["pct"])
    return out[:n]
