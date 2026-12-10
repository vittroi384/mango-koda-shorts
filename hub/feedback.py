"""거절 사유: 저장, 최근 30일 통계, 내보내기.

    python -m hub.feedback export      → <데이터 폴더>/feedback/rejections.json (형식은 README)
"""
import datetime as dt
import json
import sys

from . import config, db, times

# 코드 → 화면 글자. 순서가 화면 칩 순서.
REASONS = {"character": "캐릭터 깨짐", "scene": "장면 어색", "boring": "재미없음",
           "sound": "소리", "title": "제목", "other": "기타"}
MEMO_MAX = 200


def clean(reasons, memo):
    """폼 값 → (사유 코드 목록, 메모). 모르는 코드는 버림."""
    picked = [r for r in REASONS if r in set(reasons or [])]
    memo = " ".join((memo or "").replace("<", "").replace(">", "").split())[:MEMO_MAX]
    return picked, memo


def save(con, item_id, reasons, memo, who):
    con.execute("INSERT INTO rejections(item_id,reasons_json,memo,at,who) VALUES(?,?,?,?,?)",
                (item_id, json.dumps(reasons), memo, times.iso(times.now()), who))


def forget(con, item_id):
    """대기로 되돌리면 그 거절은 없던 일로."""
    con.execute("DELETE FROM rejections WHERE item_id=?", (item_id,))


def latest(con, item_ids):
    """item_id → 마지막 거절 행(사유 목록, 메모)."""
    out = {}
    for r in con.execute("SELECT item_id, reasons_json, memo, at FROM rejections ORDER BY at").fetchall():
        if r["item_id"] in item_ids:
            out[r["item_id"]] = {"reasons": json.loads(r["reasons_json"]), "memo": r["memo"], "at": r["at"]}
    return out


def summary(con, days=30, memos=8):
    """최근 days 일 사유별 건수와 최근 메모."""
    since = times.iso(times.now() - dt.timedelta(days=days))
    rows = con.execute("SELECT r.*, i.title FROM rejections r LEFT JOIN items i ON i.id=r.item_id"
                       " WHERE r.at>=? ORDER BY r.at DESC", (since,)).fetchall()
    counts = {k: 0 for k in REASONS}
    for r in rows:
        for k in json.loads(r["reasons_json"]):
            if k in counts:
                counts[k] += 1
    top = max(counts.values()) if rows else 0
    bars = [{"code": k, "label": REASONS[k], "n": n, "pct": round(100 * n / top) if top else 0} for k, n in counts.items()]
    notes = [{"item_id": r["item_id"], "title": r["title"], "memo": r["memo"], "at": r["at"],
              "reasons": [REASONS.get(k, k) for k in json.loads(r["reasons_json"])]}
             for r in rows if r["memo"]][:memos]
    return {"days": days, "total": len(rows), "bars": bars, "notes": notes}


def export(con=None):
    s = config.get()
    con = con or db.init()
    rows = con.execute("SELECT r.*, i.slug, i.title FROM rejections r LEFT JOIN items i ON i.id=r.item_id"
                       " ORDER BY r.at DESC").fetchall()
    data = {
        "exported_at": times.kst(times.now()).isoformat(),
        "reasons": REASONS,
        "items": [{"id": r["item_id"], "slug": r["slug"] or "", "title": r["title"] or "",
                   "reasons": json.loads(r["reasons_json"]), "memo": r["memo"] or "",
                   "rejected_at": times.kst(times.parse(r["at"])).isoformat()} for r in rows],
    }
    s.feedback.mkdir(parents=True, exist_ok=True)
    out = s.feedback / "rejections.json"
    tmp = out.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(out)  # 읽는 쪽이 반쯤 쓴 파일을 보지 않게
    return out, len(rows)


def main(argv):
    if argv[:1] != ["export"]:
        print(__doc__)
        return 2
    out, n = export()
    print(f"거절 {n}건 → {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
