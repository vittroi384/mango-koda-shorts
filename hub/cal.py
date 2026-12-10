"""예약 달력: 채널 × 7일. 칸 = 그 채널 그날 기본 시각.

칸 상태: free(비어 있음) | cap(채널 하루 상한) | gcap(전체 하루 상한) | gap(같은 채널 간격) | past(지남·30분 안)
이미 잡힌 영상(올릴 차례·올리는 중·예약됨·올라감·인증 필요)은 칸 안에 시각과 함께 보인다.
"""
import datetime as dt

from . import db, limits, times

WEEKDAY = "월화수목금토일"
DAYS = 7


def _placed(con):
    """(채널, 한국 날짜) → [영상] — limits 가 자리를 차지한다고 보는 것과 같은 기준."""
    q = ",".join("?" * len(limits.ACTIVE))
    out = {}
    for r in con.execute(f"SELECT * FROM items WHERE state IN ({q})", limits.ACTIVE):
        t = times.parse(r["publish_at_utc"] if r["publish_mode"] == "schedule" and r["publish_at_utc"] else r["decided_at"])
        if t:
            out.setdefault((r["channel"], times.kst(t).date()), []).append({"id": r["id"], "title": r["title"],
                                                                            "state": r["state"], "t": t})
    for v in out.values():
        v.sort(key=lambda x: x["t"])
    return out


def build(con, start, exclude=None):
    """start: 한국 날짜. exclude: 지금 고르는 영상(자기 자리는 빼고 검사)."""
    now = times.now()
    today = times.kst(now).date()
    chans = db.channels(con)
    placed = _placed(con)
    days = []
    for i in range(DAYS):
        d = start + dt.timedelta(days=i)
        cells = []
        for ch in chans:
            t = times.at_kst(d, ch["default_time"])
            if t < now + limits.MIN_LEAD:
                kind, why = "past", "지남"
            else:
                probs = limits.problem_codes(con, ch["id"], t, exclude=exclude)
                kind, why = (probs[0] if probs else ("free", ""))
            cells.append({"ch": ch, "t": t, "local": times.to_kst_local(t), "hhmm": ch["default_time"], "kind": kind,
                          "why": why, "placed": [x for x in placed.get((ch["id"], d), []) if x["id"] != exclude]})
        days.append({"date": d, "label": f"{d.month}/{d.day}", "wd": WEEKDAY[d.weekday()], "today": d == today,
                     "weekend": d.weekday() >= 5, "cells": cells})
    return {"days": days, "chans": chans, "start": start, "prev": start - dt.timedelta(days=DAYS),
            "next": start + dt.timedelta(days=DAYS), "today": today, "gap_h": limits.caps(con)[1]}
