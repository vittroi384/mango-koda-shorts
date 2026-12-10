"""시험 데이터: 완성영상/ 의 mp4 몇 개를 upload/push.py 의 로컬 모드로 incoming/ 에 넣는다(원본은 읽기만).

    python -m hub.seed                 기본 5편 + 같은 파일 1편(duplicate 시험)
    python -m hub.seed 2026-11-30_bed  고른 것만
그다음 python -m hub.ingest (또는 워커)가 집는다.
"""
import importlib.util
import sys

from . import config

DEFAULT = ["2026-11-30_bed", "2026-11-27_cookie", "2026-11-30_gift_box_heist",
           "2026-11-30_gift_box_heist_sfx", "2026-11-27_banana"]
DUP = ("2026-11-27_cookie", "2026-11-27_cookie_copy")  # 같은 파일을 다른 id로


def _push():
    spec = importlib.util.spec_from_file_location("push", config.PROJECT / "upload" / "push.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def main(argv):
    s = config.get()
    s.ensure_dirs()
    push = _push()
    names = argv or DEFAULT
    for n in names:
        if not (config.PROJECT.parent / "완성영상" / f"{n}.mp4").exists():
            print(f"건너뜀(없음): {n}")
            continue
        push.main([n, "--local-dir", str(s.incoming)])
    if not argv:
        push.main([DUP[0], "--local-dir", str(s.incoming), "--id", DUP[1]])
    print(f"incoming: {s.incoming}")


if __name__ == "__main__":
    main(sys.argv[1:])
