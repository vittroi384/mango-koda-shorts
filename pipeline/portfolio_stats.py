"""포트폴리오 운영 지표: 허브 DB·편별 기록·에피소드 로그에서 숫자를 계산해 docs/metrics.json·docs/metrics.md 로 (12-01).

    python 코드/portfolio_stats.py            # 실제 데이터로
    python 코드/portfolio_stats.py --dummy    # 아직 운영 숫자가 없을 때 구조 확인용 예시 값(파일·표에 '예시 값' 표시)

실제 모드는 있는 데이터만 채우고, 없는 칸은 비워 둔다(지어내지 않음). README·노션의 '운영 지표' 표는 metrics.md 를 그대로 붙인다.
데이터 출처:
- 허브 DB(hub_data/hub.db 또는 서버에서 받은 사본 --db): 올린 편 수, 24h·72h 조회수, 업로드 성공률
- work/<편>/_summary.md: 한 편 제작 시간, 검사에서 다시 뽑은 횟수, 끝내 실패
- work/<편>/_check_*.json: 자동 검사 첫 통과율
- scripts/episodes_log.json: 편 수, 엔딩 분포, 코다 승률, 대사 편 비율
"""
import argparse
import datetime as dt
import json
import pathlib
import re
import sqlite3
import statistics

CODE = pathlib.Path(__file__).resolve().parent
HERE = CODE.parent
OUT = CODE / "docs"


def from_hub(db):
    if not db.exists():
        return {}
    con = sqlite3.connect(str(db))
    con.row_factory = sqlite3.Row
    q = lambda sql, *a: con.execute(sql, a).fetchall()
    real = "COALESCE(youtube_video_id,'') NOT LIKE 'FAKE%'"          # 가짜 업로더 시험 데이터는 빼기
    up = q(f"SELECT COUNT(*) n FROM items WHERE state IN ('uploaded','scheduled') AND {real}")[0]["n"]
    failed = q("SELECT COUNT(*) n FROM items WHERE state IN ('failed','blocked_auth')")[0]["n"] if up else 0
    v = {st: [r["views"] for r in q(f"SELECT v.views FROM video_stats v JOIN items i ON i.id=v.item_id"
                                     f" WHERE v.stage=? AND v.status='ok' AND {real}", st)] for st in ("24h", "72h")}
    out = {"uploaded": up, "upload_success_pct": round(100 * up / (up + failed), 1) if up + failed else None}
    for st, xs in v.items():
        if xs:
            out[f"views_{st}_median"] = int(statistics.median(xs))
            out[f"views_{st}_max"] = max(xs)
    return out


def from_summaries():
    mins, rerolls, fails = [], [], 0
    for f in (HERE / "작업중").glob("*/_summary.md"):
        t = f.read_text(encoding="utf-8")
        m = re.search(r"걸린 시간: (\d+)분", t)
        if m:
            mins.append(int(m.group(1)))
        rerolls.append(len(re.findall(r"검사 (?:shots|clips) \d+회: (?!모두 통과)", t)))
        fails += bool(re.search(r"- 결과: 미완성", t))
    if not mins:
        return {}
    return {"episodes_built": len(mins), "minutes_per_episode_median": int(statistics.median(mins)),
            "rerolls_per_episode_avg": round(sum(rerolls) / len(rerolls), 1), "unfinished": fails}


def from_checks():
    total = ok = 0
    for f in (HERE / "작업중").glob("*/_check_*.json"):
        try:
            rs = json.loads(f.read_text(encoding="utf-8")).get("results", [])
        except ValueError:
            continue
        total += len(rs)
        ok += sum(1 for r in rs if r.get("ok"))
    return {"check_pass_pct": round(100 * ok / total, 1), "check_items": total} if total else {}


def from_log():
    f = CODE / "대본" / "episodes_log.json"
    if not f.exists():
        return {}
    log = json.loads(f.read_text(encoding="utf-8"))
    known = [e for e in log if e.get("ending")]
    ends = {}
    for e in known:
        ends[e["ending"]] = ends.get(e["ending"], 0) + 1
    last10 = log[-10:]
    return {"scripts": len(log), "spoken_pct": round(100 * sum(e.get("spoken") for e in log) / len(log), 1) if log else None,
            "koda_wins_last10": sum("koda" in (e.get("winner") or "") for e in last10), "endings": ends}


def dummy():
    """구조 확인용 예시 값. 실제 운영 숫자가 아님."""
    return {"uploaded": 30, "upload_success_pct": 100.0, "views_24h_median": 1200, "views_24h_max": 48000,
            "views_72h_median": 2600, "views_72h_max": 152000, "episodes_built": 32, "minutes_per_episode_median": 78,
            "rerolls_per_episode_avg": 1.4, "unfinished": 2, "check_pass_pct": 86.5, "check_items": 384, "scripts": 34,
            "spoken_pct": 33.3, "koda_wins_last10": 2, "subs": 1250,
            "endings": {"backfire": 9, "soft_moment": 5, "deadpan_reveal": 6, "truce": 5, "both_lose": 4, "accidental_win": 3, "magic": 2}}


ROWS = [  # (키, 이름, 단위)
    ("uploaded", "올린 편", "편"), ("upload_success_pct", "업로드 성공률", "%"), ("views_24h_median", "24시간 조회수 중앙값", ""),
    ("views_72h_median", "72시간 조회수 중앙값", ""), ("views_72h_max", "72시간 최고 조회수", ""), ("subs", "구독자", "명"),
    ("episodes_built", "자동 제작 편", "편"), ("minutes_per_episode_median", "한 편 제작 시간(중앙값)", "분"),
    ("rerolls_per_episode_avg", "검사 후 다시 뽑기(편당 평균)", "회"), ("check_pass_pct", "자동 검사 첫 통과율", "%"),
    ("unfinished", "끝내 실패한 편", "편"), ("scripts", "자동 작성 대본", "편"), ("spoken_pct", "대사 편 비율", "%"),
    ("koda_wins_last10", "최근 10편 코다 승리", "편"),
]


def to_md(m):
    head = "> **예시 값(더미)** — 실제 운영 숫자가 아님. 구조 확인용.\n\n" if m.get("dummy") else f"> {m['at']} 기준 실제 값.\n\n"
    lines = [head + "| 지표 | 값 |", "|---|---|"]
    for k, name, unit in ROWS:
        if m.get(k) is not None:
            val = f"{m[k]:,}" if isinstance(m[k], int) else f"{m[k]}"
            lines.append(f"| {name} | {val}{unit} |")
    if m.get("endings"):
        lines.append(f"| 엔딩 분포 | {', '.join(f'{k} {v}' for k, v in sorted(m['endings'].items(), key=lambda x: -x[1]))} |")
    return "\n".join(lines) + "\n"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dummy", action="store_true")
    ap.add_argument("--db", default=str(CODE / "hub_data" / "hub.db"))
    a = ap.parse_args()
    if a.dummy:
        m = {**dummy(), "dummy": True}
    else:
        m = {**from_hub(pathlib.Path(a.db)), **from_summaries(), **from_checks(), **from_log(), "dummy": False}
        ch = CODE / "hub_data" / "feedback" / "channel.json"
        if ch.exists():
            subs = [c.get("subs") for c in json.loads(ch.read_text(encoding="utf-8")).get("channels", {}).values() if c.get("subs")]
            if subs:
                m["subs"] = max(subs)
    m["at"] = str(dt.date.today())
    OUT.mkdir(exist_ok=True)
    (OUT / "metrics.json").write_text(json.dumps(m, ensure_ascii=False, indent=1), encoding="utf-8")
    md = to_md(m)
    (OUT / "metrics.md").write_text(md, encoding="utf-8")
    print(md)


if __name__ == "__main__":
    main()
