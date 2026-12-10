"""Chatterbox 대사 만들기(.venv_tts 안에서 실행, tts.py 가 부른다). stdin: [{"ref","exaggeration","text","out","lang"}] → 줄마다 wav.

lang 이 없거나 en 이면 영어 모델, 그 밖(es·pt·de·fr·ja 등 23개)은 다국어 모델(12-01 다국어 음성 트랙). 모델은 필요한 것만 한 번 올린다.
"""
import json
import os
import sys

import torchaudio as ta

jobs = json.load(sys.stdin)
models = {}


def model(lang):
    key = "en" if lang in (None, "en") else "mtl"
    if key not in models:
        if key == "en":
            from chatterbox.tts import ChatterboxTTS
            models[key] = ChatterboxTTS.from_pretrained(device="cpu")       # 0.5B, CPU 로 줄당 수십 초. 그래픽은 ComfyUI 몫
        else:
            from chatterbox.mtl_tts import ChatterboxMultilingualTTS
            models[key] = ChatterboxMultilingualTTS.from_pretrained(device="cpu")
    return models[key]


for j in jobs:
    lang = j.get("lang") or "en"
    m = model(lang)
    ex = j["exaggeration"]
    kw = dict(audio_prompt_path=j["ref"], exaggeration=ex, cfg_weight=0.4 if ex > 0.6 else 0.5)
    if lang != "en":
        kw["language_id"] = lang
    w = m.generate(j["text"], **kw)
    part = j["out"][:-4] + ".part.wav"                       # 12-10: 임시 이름에 쓰고 바꿔치기(쓰다 꺼지면 반쪽 파일이 캐시로 남아 계속 쓰였음)
    ta.save(part, w, m.sr)
    os.replace(part, j["out"])
    print("line", j["out"], flush=True)
