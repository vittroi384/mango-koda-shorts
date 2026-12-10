"""PC 연결 프로그램: 승인 허브 '제작' 페이지의 요청을 가져와 daily.py -n N 을 돌리고, 진행 상황과 완성본을 허브로 보낸다.

    PC연결켜기.bat                                        서버 허브와 연결 (PUSH_HOST 등 push.py 와 같은 환경변수)
    python 코드/upload/pc_agent.py --local-dir 코드/hub_data          PC 안의 로컬 허브와 연결 (지금·시험용, 프로젝트 폴더에서)
    python 코드/upload/pc_agent.py --local-dir 코드/hub_data --once   한 바퀴만

30초마다:
  1. 요청 읽기   허브 <데이터>/produce/request.json  {id, n, cancel}   (서버면 sftp 로 받기만)
  2. 새 요청이면 메모리·Docker 확인 → 되면 daily.py -n N 을 따로(이 프로그램이 꺼져도 계속) 실행
     Docker 가 켜져 있거나 메모리가 MIN_FREE_GB 밑이면 시작하지 않고 '기다림' 으로 보고(요청은 그대로 → 끄면 시작)
  3. cancel 이면 돌던 daily 를 프로세스 트리째 끄고 ComfyUI 에 /interrupt
  4. work/_progress.json(daily.py 가 씀)의 완성 편 → push.py 로 허브 incoming/ 에 (한 번만)
  5. 상태 → 허브 incoming/pcstatus.json (.part → 이름 바꾸기)
기억: work/_agent_state.json (처리한 요청 id, 돌리는 pid, 보낸 편). 이 프로그램은 Claude Code 밖에서 켤 것(PC연결켜기.bat).
"""
import argparse
import ctypes
import datetime as dt
import json
import os
import pathlib
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request

HERE = pathlib.Path(__file__).resolve().parent
PROJECT = HERE.parent.parent                              # 12-02 폴더 정리: 코드\upload → 프로젝트
STATE = PROJECT / "작업중" / "_agent_state.json"
PROGRESS = PROJECT / "작업중" / "_progress.json"
POLL = 30
MAX_N = 20                  # 한 번에 만드는 편 수 상한(허브 hub/produce.py 의 MAX_N 과 같은 값)
MIN_FREE_GB = 12.0          # 사진·영상 모델이 쓰는 만큼(11-30: Docker 4.5GB 켜면 영상 단계가 1GB 밑으로)
STATUS_NAME = "pcstatus.json"
DETACHED = 0x00000008 | 0x00000200   # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP


# ───────── PC 상태 ─────────
def ram_free_gb():
    class MS(ctypes.Structure):
        _fields_ = [("len", ctypes.c_ulong), ("load", ctypes.c_ulong), ("total", ctypes.c_ulonglong),
                    ("avail", ctypes.c_ulonglong), ("pt", ctypes.c_ulonglong), ("pa", ctypes.c_ulonglong),
                    ("vt", ctypes.c_ulonglong), ("va", ctypes.c_ulonglong), ("ve", ctypes.c_ulonglong)]
    m = MS()
    m.len = ctypes.sizeof(MS)
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
    return m.avail / 2 ** 30


def running_names():
    out = subprocess.run(["tasklist", "/fo", "csv", "/nh"], capture_output=True, text=True, errors="replace").stdout
    return {l.split('","')[0].strip('"').lower() for l in out.splitlines() if l}


def pid_alive(pid):
    if not pid:
        return False
    out = subprocess.run(["tasklist", "/fi", f"PID eq {pid}", "/fo", "csv", "/nh"], capture_output=True, text=True,
                         errors="replace").stdout
    return f'"{pid}"' in out


def comfy_alive():
    try:
        urllib.request.urlopen("http://127.0.0.1:8188/system_stats", timeout=5)
        return True
    except Exception:
        return False


# ───────── 허브와 주고받기 ─────────
class Local:
    """PC 안의 허브 데이터 폴더(hub_data)."""
    def __init__(self, d):
        self.d = pathlib.Path(d)

    def read_request(self):
        try:
            return json.loads((self.d / "produce" / "request.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def put_status(self, st):
        inc = self.d / "incoming"
        inc.mkdir(parents=True, exist_ok=True)
        part = inc / (STATUS_NAME + ".part")
        part.write_text(json.dumps(st, ensure_ascii=False), encoding="utf-8")
        os.replace(part, inc / STATUS_NAME)

    def push_args(self):
        return ["--local-dir", str(self.d / "incoming")]

    def fetch_feedback(self):
        pass                                              # 로컬 허브면 writer.py 가 hub_data/feedback 을 바로 읽음


class Remote:
    """서버 허브: push.py 와 같은 키·주소. 요청은 sftp 로 받기, 상태는 scp .part + ssh mv(문지기가 허용하는 모양)."""
    def __init__(self):
        sys.path.insert(0, str(HERE))
        from push import find_key
        self.host = os.environ.get("PUSH_HOST")
        if not self.host:
            raise SystemExit("PUSH_HOST 가 없음 (예: petshorts@서버주소). 로컬 허브면 --local-dir hub_data")
        self.key = find_key()
        if not self.key:
            raise SystemExit("키 없음: 환경변수 PUSH_SSH_KEY 또는 _키/pet-shorts/push_key")
        self.port = os.environ.get("PUSH_PORT", "22")
        self.inc = os.environ.get("PUSH_REMOTE_DIR", "pet-shorts-hub/incoming").rstrip("/")
        self.req = os.environ.get("PRODUCE_REMOTE_FILE", "pet-shorts-hub/data/produce/request.json")
        self.opts = ["-i", str(self.key), "-o", "BatchMode=yes", "-o", "ConnectTimeout=20"]

    def read_request(self):
        tmp = pathlib.Path(tempfile.mkdtemp(prefix="agent_"))
        try:
            batch = tmp / "b.txt"
            batch.write_text(f"-get {self.req} {(tmp / 'r.json').as_posix()}\n", encoding="utf-8")
            subprocess.run(["sftp", "-b", str(batch), *self.opts, "-P", self.port, self.host], capture_output=True, timeout=60)
            return json.loads((tmp / "r.json").read_text(encoding="utf-8")) if (tmp / "r.json").exists() else None
        except (OSError, ValueError, subprocess.TimeoutExpired):
            return None
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def put_status(self, st):
        tmp = pathlib.Path(tempfile.mkdtemp(prefix="agent_"))
        try:
            f = tmp / STATUS_NAME
            f.write_text(json.dumps(st, ensure_ascii=False), encoding="utf-8")
            subprocess.run(["scp", *self.opts, "-P", self.port, str(f), f"{self.host}:{self.inc}/{STATUS_NAME}.part"],
                           check=True, capture_output=True, timeout=60)
            subprocess.run(["ssh", *self.opts, "-p", self.port, self.host,
                            f"mv {self.inc}/{STATUS_NAME}.part {self.inc}/{STATUS_NAME}"], check=True, capture_output=True, timeout=60)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def push_args(self):
        return []

    def fetch_feedback(self):
        """허브가 30분마다 써 두는 조회수·거절 사유(feedback/*.json) → work/_feedback/ (writer.py 가 다음 대본에 참고)."""
        dest = PROJECT / "작업중" / "_feedback"
        dest.mkdir(parents=True, exist_ok=True)
        rdir = os.environ.get("FEEDBACK_REMOTE_DIR", "pet-shorts-hub/data/feedback").rstrip("/")
        tmp = pathlib.Path(tempfile.mkdtemp(prefix="agent_"))
        try:
            batch = tmp / "b.txt"
            batch.write_text(f"-get {rdir}/performance.json {dest.as_posix()}/\n-get {rdir}/rejections.json {dest.as_posix()}/\n",
                             encoding="utf-8")
            subprocess.run(["sftp", "-b", str(batch), *self.opts, "-P", self.port, self.host], capture_output=True, timeout=60)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


# ───────── 한 바퀴 ─────────
def load_state():
    try:
        return json.loads(STATE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"handled": None, "running": None, "pushed": [], "last_result": None}


def save_state(st):
    STATE.parent.mkdir(exist_ok=True)
    tmp = STATE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, STATE)


def read_progress():
    try:
        return json.loads(PROGRESS.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def start_daily(n, req_id):
    PROGRESS.unlink(missing_ok=True)                     # 지난 실행 진행 표시가 섞이지 않게
    log = PROJECT / "작업중" / f"_daily_{dt.datetime.now():%Y-%m-%d_%H%M%S}_{req_id}.log"
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    with open(log, "wb") as f:
        p = subprocess.Popen([sys.executable, "-u", str(PROJECT / "코드" / "daily.py"), "-n", str(n)], cwd=PROJECT, stdout=f, stderr=subprocess.STDOUT,
                             stdin=subprocess.DEVNULL, env=env, creationflags=DETACHED)
    return p.pid, log


def stop_daily(pid):
    subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
    try:                                                  # ComfyUI 가 돌리던 그림 하나도 멈춤
        urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:8188/interrupt", data=b""), timeout=10)
    except Exception:
        pass


def push_done(hub, state, done):
    """완성 편을 허브로(편마다 한 번). 완성영상/<날짜>_<편>.mp4 중 가장 최근 것."""
    for slug in done:
        if slug in state["pushed"]:
            continue
        files = sorted(f for f in (PROJECT / "완성영상").glob(f"*_{slug}.mp4")     # 12-10: 날짜_<편> 만(bed 가 dog_bed 를 잡지 않게)
                       if re.fullmatch(r"\d{4}-\d{2}-\d{2}_" + re.escape(slug), f.stem))
        if not files:
            continue
        r = subprocess.run([sys.executable, str(HERE / "push.py"), files[-1].stem, *hub.push_args()], cwd=PROJECT,
                           capture_output=True, text=True, encoding="utf-8", errors="replace",
                           env={**os.environ, "PYTHONIOENCODING": "utf-8"})
        if r.returncode == 0:
            state["pushed"].append(slug)
            print(f"[agent] 보냄: {files[-1].name}", flush=True)
        else:
            print(f"[agent] 보내기 실패 {slug}: {r.stderr.strip()[-300:]}", flush=True)


def once(hub, state):
    last = state.get("feedback_at")
    if not last or (dt.datetime.now() - dt.datetime.fromisoformat(last)).total_seconds() > 1800:
        try:
            hub.fetch_feedback()
        except Exception as e:                           # 못 받아도 제작은 계속
            print(f"[agent] 피드백 받기 실패: {e!r}", flush=True)
        state["feedback_at"] = dt.datetime.now().isoformat(timespec="seconds")
    req = hub.read_request()
    # 12-10: 요청 모양 검사(번호는 파일 이름에 들어가고 편 수는 그대로 실행됨). 이상하면 처리한 것으로 적고 넘어감
    if req is not None and not (isinstance(req, dict) and re.fullmatch(r"[0-9A-Za-z_-]{1,40}", str(req.get("id", "")))
                                and (req.get("cancel") or (str(req.get("n", "")).isdigit() and 1 <= int(req["n"]) <= MAX_N))):
        bad = str(req.get("id", ""))[:40] if isinstance(req, dict) else ""
        if bad != state.get("handled"):
            print(f"[agent] 이상한 요청이라 건너뜀: {str(req)[:120]}", flush=True)
            state["handled"] = bad
        req = None
    run = state.get("running")
    alive = bool(run and pid_alive(run["pid"]))
    names = running_names()
    docker = "com.docker.backend.exe" in names or "vmmemwsl" in names or "vmmem" in names
    free = ram_free_gb()
    waiting = None
    prog = read_progress()

    if run and not alive:                                 # daily 가 끝남(완성·실패·멈춤)
        done, failed = prog.get("done", []), prog.get("failed", [])
        state["last_result"] = (f"{'멈춤' if run.get('cancelled') else '끝'}: {len(done)}편 완성"
                                + (f", 미완성 {', '.join(failed)}" if failed else "") + f" ({dt.datetime.now():%m/%d %H:%M})")
        push_done(hub, state, done)
        state["running"], run = None, None

    if run and alive:
        push_done(hub, state, prog.get("done", []))      # 연속 중에도 한 편 끝날 때마다 바로 보냄
        if req and req.get("cancel") and req.get("id") == run["id"] and not run.get("cancelled"):
            stop_daily(run["pid"])
            run["cancelled"] = True
            print(f"[agent] 멈춤 요청 → pid {run['pid']} 끔", flush=True)
    elif req and req.get("id") != state.get("handled") and not req.get("cancel"):
        if docker:
            waiting = "Docker(WSL)가 켜져 있어 기다리는 중. 끄면 30초 안에 시작"
        elif free < MIN_FREE_GB:
            waiting = f"메모리 여유 {free:.1f}GB라 기다리는 중 ({MIN_FREE_GB:g}GB 넘으면 시작)"
        else:
            pid, log = start_daily(int(req["n"]), req["id"])
            state["handled"] = req["id"]
            state["running"] = run = {"id": req["id"], "pid": pid, "n": int(req["n"]), "log": str(log),
                                      "started": dt.datetime.now().isoformat(timespec="seconds")}
            alive, prog = True, {}
            print(f"[agent] 시작: {req['n']}편 (요청 {req['id']}, pid {pid}, 로그 {log.name})", flush=True)
    elif req and req.get("cancel") and req.get("id") != state.get("handled"):
        state["handled"] = req["id"]                      # 시작 전에 취소된 요청

    save_state(state)
    st = {"at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "host": socket.gethostname(),
          "ram_free_gb": round(free, 1), "docker": docker, "comfy": comfy_alive(),
          "running": bool(run and alive), "request_id": state.get("handled"), "waiting_reason": waiting,
          "last_result": state.get("last_result")}
    if run and alive:
        st.update(k=prog.get("k"), n=prog.get("n", run["n"]), slug=prog.get("slug"), step=prog.get("step"),
                  done=prog.get("done", []), log_tail=prog.get("tail", []))
    hub.put_status(st)
    return st


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--local-dir", help="로컬 허브 데이터 폴더(hub_data)")
    ap.add_argument("--once", action="store_true")
    a = ap.parse_args(argv)
    hub = Local(PROJECT / a.local_dir if not os.path.isabs(a.local_dir) else a.local_dir) if a.local_dir else Remote()
    print(f"[agent] 시작: {'로컬 ' + str(hub.d) if a.local_dir else '서버 ' + hub.host}, {POLL}초마다", flush=True)
    while True:
        state = load_state()
        try:
            st = once(hub, state)
            if a.once:
                print(json.dumps(st, ensure_ascii=False, indent=1))
        except Exception as e:                            # 한 바퀴 실패해도 계속(네트워크 끊김 등)
            print(f"[agent] 오류: {e!r}", flush=True)
            if a.once:
                raise
        if a.once:
            return 0
        time.sleep(POLL)


if __name__ == "__main__":
    sys.exit(main())
