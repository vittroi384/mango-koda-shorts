"""제작 요청: 웹 [N편 만들기] → <데이터>/produce/request.json → PC 연결 프로그램(upload/pc_agent.py)이 가져가 daily.py -n N.

서버 웹이 PC 를 직접 켤 수 없어서 '이 컷만 다시'(redo/)와 같은 파일 주고받기:
  허브 → PC  : produce/request.json  {id, n, cancel, created_at, who}   (PC 가 sftp 로 읽기만)
  PC → 허브  : incoming/pcstatus.json (push 와 같은 .part → 이름 바꾸기). ingest 는 짝 mp4 가 없어 건너뜀.
요청은 하나만(덮어씀). PC 는 처리한 id 를 기억해서 같은 요청을 두 번 돌리지 않는다.
"""
import datetime as dt
import json
import os

from . import config, db, times

STATUS_NAME = "pcstatus.json"
ONLINE = dt.timedelta(minutes=2)       # PC 상태가 이보다 오래되면 '꺼짐'
MAX_N = 20


def req_path():
    return config.get().produce / "request.json"


def _write(obj):
    p = req_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, p)                  # 읽는 쪽이 반쯤 쓴 파일을 보지 않게


def current():
    try:
        return json.loads(req_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def status():
    """PC 가 올린 상태. 없거나 깨졌으면 None. online: 최근 ONLINE 안에 보냈는지."""
    p = config.get().incoming / STATUS_NAME
    try:
        st = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    at = times.parse(st.get("at"))
    st["online"] = bool(at and times.now() - at < ONLINE)
    st["at_dt"] = at
    return st


def busy(st=None):
    st = st if st is not None else status()
    return bool(st and st.get("online") and st.get("running"))


def request(con, n, who):
    """N편 요청. PC 가 지금 만들고 있으면 거절(False)."""
    n = int(n)
    if not 1 <= n <= MAX_N:
        raise ValueError("편 수")
    if busy():
        return False
    rid = f"{times.kst(times.now()):%Y%m%d-%H%M%S}"
    _write({"id": rid, "n": n, "cancel": False, "created_at": times.iso(times.now()), "who": who})
    db.audit(con, who, None, "produce_request", {"id": rid, "n": n})
    return rid


def cancel(con, who):
    cur = current()
    if not cur:
        return False
    cur["cancel"] = True
    cur["cancel_at"] = times.iso(times.now())
    _write(cur)
    db.audit(con, who, None, "produce_cancel", {"id": cur.get("id")})
    return True
