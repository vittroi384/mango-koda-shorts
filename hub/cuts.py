"""컷 목록과 '이 컷만 다시' 요청.

컷 정보는 push.py 가 메타에 넣은 shots(번호·이름·시작·끝 초). 없으면 영상을 5초쯤씩 균등하게 나눈 구간으로 대신한다.
다시 뽑기 요청은 <데이터 폴더>/redo/<id>.json 으로 남기고, PC 의 upload/pull_redo.py 가 가져간다.
"""
import json

from . import config, media, times

MAX_EVEN = 8
REASON_MAX = 200


def for_item(it):
    """[{no, id, start, end, approx}] — approx=True 면 컷 정보가 없어 균등하게 나눈 구간."""
    dur = float(it["duration"] or 0)
    shots = json.loads(it["shots_json"] or "[]") if "shots_json" in it.keys() else []
    if shots:
        out = []
        for i, s in enumerate(shots):
            start, end = s.get("start"), s.get("end")
            out.append({"no": int(s.get("no", i + 1)), "id": s.get("id") or f"{i + 1:02d}",
                        "start": start, "end": end, "approx": start is None or end is None})
        if any(c["approx"] for c in out) and dur:  # 시간이 빠진 컷이 있으면 전체를 균등하게
            step = dur / len(out)
            for i, c in enumerate(out):
                c["start"], c["end"] = round(i * step, 2), round((i + 1) * step, 2)
        return out
    if not dur:
        return []
    n = max(1, min(MAX_EVEN, round(dur / 5)))
    step = dur / n
    return [{"no": i + 1, "id": f"{i + 1:02d}", "start": round(i * step, 2), "end": round((i + 1) * step, 2),
             "approx": True} for i in range(n)]


def thumb(it, no):
    """컷 가운데 장면 썸네일 경로(없으면 만듦). 못 만들면 None."""
    s = config.get()
    cut = next((c for c in for_item(it) if c["no"] == no), None)
    if not cut:
        return None
    folder = s.data_dir / it["folder"]
    dst = folder / "cuts" / f"{no}.jpg"
    if dst.is_file():
        return dst
    src = next((p for p in (folder / "preview.mp4", folder / "source.mp4") if p.is_file()), None)
    if not src:
        return None
    dst.parent.mkdir(exist_ok=True)
    try:
        media.make_thumb(src, dst, at=round((cut["start"] + cut["end"]) / 2, 2))
    except Exception as e:
        print(f"[cuts] 썸네일 실패 {it['id']} #{no}: {e}")
        return None
    return dst if dst.is_file() else None


def build_request(it, picked, reasons):
    """picked: 컷 번호 목록, reasons: 번호 → 사유. 파일에 쓸 내용."""
    by_no = {c["no"]: c for c in for_item(it)}
    now = times.now()
    cuts = []
    for no in sorted(set(picked)):
        c = by_no.get(no)
        if not c:
            continue
        reason = " ".join((reasons.get(no) or "").replace("<", "").replace(">", "").split())[:REASON_MAX]
        cuts.append({"no": no, "id": c["id"], "start": c["start"], "end": c["end"], "approx": c["approx"], "reason": reason})
    return {"request_id": f"{it['id']}@{now.strftime('%Y%m%dT%H%M%SZ')}", "id": it["id"], "slug": it["slug"] or "",
            "title": it["title"] or "", "cuts": cuts, "requested_at": times.kst(now).isoformat()}


def write_request(req):
    s = config.get()
    s.redo.mkdir(parents=True, exist_ok=True)
    out = s.redo / f"{req['id']}.json"
    tmp = out.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(req, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(out)
    return out


def drop_request(item_id):
    p = config.get().redo / f"{item_id}.json"
    if p.exists():
        p.unlink()
