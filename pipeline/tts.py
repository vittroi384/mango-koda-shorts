"""대사 목소리: Chatterbox(MIT, .venv_tts, CPU) → 캐릭터별 목소리 복제·감정 과장 → 48kHz 모노 numpy.

    python 코드/tts.py mango "I can do this, can you?"   # 시험: work/_voice_test/try_<이름>.wav

캐릭터 json 의 "voice": {"ref": 기준 목소리 wav, "exaggeration": 감정 과장, "pitch": 음 높이 비율, "speed": 말 빠르기 비율}.
12-01 사용자 선택: Kokoro 목소리를 복제한 Chatterbox + 감정 과장(비교 샘플 5번). 같은 대사는 work/_tts_cache 에서 다시 씀.
"""
import hashlib
import json
import pathlib
import subprocess
import sys

import numpy as np

CODE = pathlib.Path(__file__).resolve().parent         # 코드\ (12-01 코드 파일을 한 폴더로)
HERE = CODE.parent                                       # 프로젝트 폴더(work·characters·assets…)
VENV_PY = CODE / ".venv_tts" / "Scripts" / "python.exe"
CACHE = HERE / "작업중" / "_tts_cache"


def say_many(lines, sr=48000, lang="en", take=0):
    """lines: [(캐릭터 id, 대사)] → [numpy] (모델은 한 번만 올린다). lang: es·pt·de·fr·ja 등이면 다국어 모델(같은 목소리 복제)."""
    CACHE.mkdir(parents=True, exist_ok=True)
    jobs, files = [], []
    for who, text in lines:
        v = json.loads((HERE / "재료" / "characters" / f"{who}.json").read_text(encoding="utf-8"))["voice"]
        key = hashlib.sha1(json.dumps([v, text] + ([lang] if lang != "en" else []) + ([take] if take else [])).encode()).hexdigest()[:16]
        out = CACHE / f"{who}_{key}.wav"
        files.append((out, v.get("pitch", 1.0), v.get("speed", 1.0)))
        if not out.exists():
            # 12-02 폴더 정리로 assets 가 재료\ 안으로(json 은 캐시 이름 때문에 그대로)
            jobs.append({"ref": str(HERE / "재료" / v["ref"]), "exaggeration": v.get("exaggeration", .5), "text": text, "out": str(out),
                         "lang": lang})
    if jobs:
        r = subprocess.run([str(VENV_PY), str(CODE / "tts_cb.py")], input=json.dumps(jobs), text=True,
                           cwd=HERE, capture_output=True, encoding="utf-8", errors="replace")
        if r.returncode:                                     # 12-03 점검: 실패 원인이 보이게
            raise RuntimeError(f"tts_cb 실패: {(r.stderr or r.stdout)[-1500:]}")
    res = []
    for out, p, sp in files:                                # 음 높이(pitch)와 말 빠르기(speed)를 따로: Mango 낮고 느리게, Koda 높고 빠르게
        af = f"asetrate=24000*{p},aresample={sr},atempo={sp / p:.3f}"
        raw = subprocess.run(["ffmpeg", "-loglevel", "error", "-i", str(out), "-af", af, "-ac", "1", "-ar", str(sr),
                              "-f", "f32le", "-"], capture_output=True, check=True).stdout
        s = np.frombuffer(raw, "<f4").astype(float)
        res.append(s / max(np.abs(s).max(), 1e-6) * .7)
    return res


def fit(x, sec, sr=48000, max_speed=1.35):
    """앞뒤 무음(최대값의 2% 밑) 자르기 → 그래도 sec 보다 길면 음 높이는 그대로 두고 최대 max_speed 배 빠르게."""
    loud = np.flatnonzero(np.abs(x) > np.abs(x).max() * .02) if len(x) else []
    if len(loud):
        x = x[max(loud[0] - int(.03 * sr), 0):loud[-1] + int(.08 * sr)]
    # 문장 안의 긴 쉼(0.35초 넘음)은 0.2초로: 다국어 모델이 가끔 중간에 길게 멈춤(스페인어 짧은 문장이 8초)
    f = int(.02 * sr)
    if len(x) > f * 20:
        rms = np.sqrt(np.convolve(x ** 2, np.ones(f) / f, "same"))
        quiet = rms < rms.max() * .03
        keep, i = np.ones(len(x), bool), 0
        while i < len(x):
            if quiet[i]:
                j = i
                while j < len(x) and quiet[j]:
                    j += 1
                if j - i > .35 * sr:
                    keep[i + int(.1 * sr):j - int(.1 * sr)] = False
                i = j
            else:
                i += 1
        x = x[keep]
    if sec <= 0 or len(x) <= sec * sr:
        return x
    speed = min(len(x) / (sec * sr), max_speed)
    raw = subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "f32le", "-ar", str(sr), "-ac", "1", "-i", "-",
                          "-af", f"atempo={speed:.3f}", "-f", "f32le", "-"],
                         input=x.astype("<f4").tobytes(), capture_output=True, check=True).stdout
    return np.frombuffer(raw, "<f4").astype(float)


if __name__ == "__main__":
    import wave
    s = say_many([(sys.argv[1], sys.argv[2])])[0]
    out = HERE / "작업중" / "_voice_test" / f"try_{sys.argv[1]}.wav"
    out.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(out), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(48000)
        w.writeframes((s * 32767).astype("<i2").tobytes())
    print(out, f"{len(s) / 48000:.1f}s")
