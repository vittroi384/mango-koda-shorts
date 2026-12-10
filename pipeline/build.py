"""편 하나 합치기: 장면 영상(16fps 480x848) → 1080x1920 30fps, 위쪽 자막, 합성 효과음 → 완성영상/<날짜>_<편>.mp4 (작업 파일은 work/<편>/)

    python 코드/build.py vacuum

장면 옵션(video.json shots[]): cut [시작, 끝](원본 초), speed(빠르게 >1), zoom [처음, 끝](1=원본, 1.2=20% 당김),
sfx [[장면 안 초, 이름, 크기]] — 이름은 합성음(squeak, boing, bonk, rise, whoosh) 또는 assets/sfx/kenney 파일 이름 앞부분.
"""
import datetime
import json
import os
import pathlib
import re
import subprocess
import sys
import wave

import numpy as np
from PIL import Image, ImageDraw, ImageFont

import tts

CODE = pathlib.Path(__file__).resolve().parent         # 코드\ (12-01 코드 파일을 한 폴더로)
HERE = CODE.parent                                       # 프로젝트 폴더(work·characters·assets…)
W, H, FPS, SR = 1080, 1920, 30, 48000
FONT = ImageFont.truetype(str(pathlib.Path(os.environ["WINDIR"]) / "Fonts" / "arialbd.ttf"), 66)
rng = np.random.default_rng(3)


def caption(im, s):
    d = ImageDraw.Draw(im)
    words, lines, cur = s.split(), [], ""
    for w in words:
        if d.textlength((cur + " " + w).strip(), font=FONT) > W - 140:
            lines.append(cur)
            cur = w
        else:
            cur = (cur + " " + w).strip()
    lines.append(cur)
    for i, ln in enumerate(lines):
        d.text((W / 2, 250 + i * 82), ln, font=FONT, fill="white", stroke_width=7, stroke_fill="black", anchor="mm")


def synth(name):
    """짧은 합성 효과음."""
    if name == "squeak":                                   # 삑삑이 장난감: 높게 떨리는 짧은 소리
        k = int(.18 * SR); tt = np.arange(k) / SR
        f = 1500 + 700 * np.sin(2 * np.pi * 9 * tt) + 900 * tt / .18
        return np.sign(np.sin(2 * np.pi * np.cumsum(f) / SR)) * np.hanning(k) * .25
    if name == "rise":                                     # 부풀어 오르는 소리: 길게 올라가는 음
        k = int(1.6 * SR); tt = np.arange(k) / SR
        f = np.linspace(120, 700, k) + 15 * np.sin(2 * np.pi * 7 * tt)
        return np.sin(2 * np.pi * np.cumsum(f) / SR) * np.minimum(1, tt * 4) * .3
    if name == "whoosh":                                   # 휙: 걸러진 잡음
        k = int(.35 * SR)
        w = np.convolve(rng.standard_normal(k), np.ones(30) / 30, "same")
        return w * np.hanning(k) * .6
    if name == "boing":
        k = int(.35 * SR)
        f = np.linspace(300, 900, k)
        return np.sin(2 * np.pi * np.cumsum(f) / SR) * np.exp(-np.arange(k) / SR / .15) * .25
    if name == "bonk":
        k = int(.25 * SR)
        return np.sin(2 * np.pi * np.linspace(160, 70, k) * np.arange(k) / SR) * np.exp(-np.arange(k) / SR / .05) * .5
    f = sorted(p for ext in ("ogg", "wav", "mp3") for p in (HERE / "재료" / "assets" / "sfx").rglob(f"{name}*.{ext}")
               if re.fullmatch(re.escape(name) + r"([_\-]?\d+)?", p.stem))     # 12-03 점검: 이름 뒤는 번호만
    if not f:
        raise SystemExit(f"효과음 없음: {name}")
    raw = subprocess.run(["ffmpeg", "-loglevel", "error", "-i", str(f[int(rng.integers(len(f)))]), "-ac", "1", "-ar", str(SR),
                          "-f", "f32le", "-"], capture_output=True, check=True).stdout
    s = np.frombuffer(raw, "<f4").astype(float)
    return s / max(np.abs(s).max(), 1e-6) * .5             # 파일마다 크기가 제각각(최대 1.6): 합성음 크기(.25~.5)에 맞춤


def sfx(total, events, hits=(), music=None, voices=(), loop=False, cuts=()):
    """방 소리 + 청소기 윙윙(장면별 크기) + 툭/깡총 + 장면별 효과음(hits: (초, 이름, 크기)) + 대사(voices: (초, 소리, 끝 초))."""
    n = int(total * SR)
    t = np.arange(n) / SR
    hum = (np.sin(2 * np.pi * 118 * t) * .5 + np.sin(2 * np.pi * 236 * t) * .25) * .05
    hiss = rng.standard_normal(n) * .02
    hiss = np.convolve(hiss, np.ones(12) / 12, "same")
    vac = (hum + hiss) * np.interp(t, *zip(*events.get("vac_gain", [[0, 0], [1, 0]])))
    out = vac.copy()                                       # 예전 '방 소리' 잡음은 뺌: 효과음이 없으면 아래 정규화가 잡음을 키워 치지직거렸음
    cuts = list(cuts) + [at for at, name, _ in hits if name == "music_cut"]   # 펀치 직전 음악 뚝(12-02)
    hits = [h for h in hits if h[1] != "music_cut"]
    hits = list(hits) + [(at, "bonk", 1) for at in events.get("bonk", [])] + [(at, "boing", 1) for at in events.get("boing", [])]
    duck = np.ones(n)
    for at, name, gain in hits:
        s = synth(name)[:int(2.5 * SR)] * gain               # 긴 소리(헐떡임 10초 등)는 2.5초로 자르고
        f = min(len(s), int(.15 * SR))
        s[len(s) - f:] *= np.linspace(1, 0, f)               # 끝을 부드럽게
        a = int(at * SR)
        if a < n:
            out[a:a + len(s)] += s[:n - a]
            duck[max(a - int(.05 * SR), 0):a + len(s)] = .35  # 효과음 나는 동안 배경음악을 줄인다
    talk, said = np.ones(n), np.zeros(n)
    for at, s, end in voices:                                # 대사: 컷이 끝나면 자르고(끝 50ms 페이드), 나오는 동안 효과음·음악을 줄인다
        a, b = int(at * SR), min(int(end * SR), n)
        s = s[:max(b - a, 0)].copy()
        f = min(len(s), int(.05 * SR))
        if f:
            s[len(s) - f:] *= np.linspace(1, 0, f)
        talk[max(a - int(.1 * SR), 0):a + len(s)] = .4
        said[a:a + len(s)] += s
    if voices:
        out = out * np.convolve(talk, np.ones(int(.1 * SR)) / int(.1 * SR), "same") + said
        duck = np.minimum(duck, talk)
    if music:
        raw = subprocess.run(["ffmpeg", "-loglevel", "error", "-i", str(music), "-ac", "1", "-ar", str(SR), "-t", str(total + 1),
                              "-f", "f32le", "-"], capture_output=True, check=True).stdout
        m = np.frombuffer(raw, "<f4").astype(float)[:n]
        m = np.pad(m, (0, n - len(m)))
        duck = np.convolve(duck, np.ones(int(.12 * SR)) / int(.12 * SR), "same")   # 줄였다 올리는 걸 부드럽게
        fade = np.ones(n) if loop else np.minimum(1, np.minimum(t / .3, (total - t) / 1.0)).clip(0)   # 반복 편은 끝이 처음으로 이어지게 페이드 없음
        for at in cuts:                                      # 끊긴 뒤 1.3초 조용 → 0.6초에 걸쳐 다시 올림
            a, b, c = int(at * SR), int((at + 1.3) * SR), int((at + 1.9) * SR)
            fade[a:b] = 0
            fade[b:c] *= np.linspace(0, 1, len(fade[b:c]))
        out += m / max(np.abs(m).max(), 1e-6) * .13 * duck * fade
    peak = np.abs(out).max()
    if peak > .8:                                          # 너무 클 때만 줄인다(작은 소리를 끌어올리지 않음)
        out = out / peak * .8
    return np.repeat(out[:, None], 2, 1)


ENDCARD_SEC = 1.0
BIG = ImageFont.truetype(str(pathlib.Path(os.environ["WINDIR"]) / "Fonts" / "arialbd.ttf"), 92)


def endcard_pct(ep):
    """엔딩 구독 카드를 붙일지: 허브가 하루 한 번 써 두는 feedback/channel.json 의 구독자 수가 기준 이상이면 비구독 비율(%)."""
    cfg = json.loads((CODE / "config.json").read_text(encoding="utf-8")).get("endcard") or {}
    if ep.get("loop") or not cfg:                            # 반복 엔딩 편은 끝이 처음으로 이어져야 해서 안 붙임
        return None
    for d in (HERE / "작업중" / "_feedback", CODE / "hub_data" / "feedback"):
        f = d / "channel.json"
        if f.exists():
            try:
                ch = json.loads(f.read_text(encoding="utf-8"))["channels"].get(cfg.get("hub_channel", "ch1"), {})
            except (ValueError, KeyError):
                return None
            if (ch.get("subs") or 0) >= cfg.get("min_subs", 7000) and ch.get("nonsub_pct"):
                return ch["nonsub_pct"]
            return None
    return None


def endcard_frame(last, pct, k):
    """마지막 장면을 어둡게 멈추고 '87% of you aren't subscribed' + SUBSCRIBE 버튼(처음 6프레임은 튀어나오듯)."""
    im = Image.blend(last, Image.new("RGB", last.size, (0, 0, 0)), .45)
    d = ImageDraw.Draw(im)
    s = min(1.0, .6 + .4 * k / 6)
    f = ImageFont.truetype(BIG.path, int(92 * s))
    d.text((W / 2, H * .42), f"{pct:.0f}% of you", font=f, fill="white", anchor="mm", stroke_width=8, stroke_fill="black")
    d.text((W / 2, H * .42 + 110 * s), "aren't subscribed yet", font=ImageFont.truetype(BIG.path, int(64 * s)), fill="white",
           anchor="mm", stroke_width=6, stroke_fill="black")
    bw, bh = int(520 * s), int(130 * s)
    x0, y0 = W / 2 - bw / 2, H * .62
    d.rounded_rectangle((x0, y0, x0 + bw, y0 + bh), radius=int(28 * s), fill=(230, 33, 23))
    d.text((W / 2, y0 + bh / 2), "SUBSCRIBE", font=ImageFont.truetype(BIG.path, int(70 * s)), fill="white", anchor="mm")
    return im


def srt_time(sec):
    ms = int(round(sec * 1000))
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


def write_srt(path, cues):
    """cues: [(시작 초, 끝 초, 글)] → SRT. 유튜브 CC 로 올림(화면에 박지 않음, 12-01)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(f"{i}\n{srt_time(a)} --> {srt_time(b)}\n{t}\n\n" for i, (a, b, t) in enumerate(cues, 1)),
                    encoding="utf-8")


CFG = json.loads((CODE / "config.json").read_text(encoding="utf-8"))


def mean_rgb(im):
    return np.asarray(im.convert("RGB").resize((64, 114)), np.float32).reshape(-1, 3).mean(0)


def place_tones(ep, ep_dir):
    """장소마다 컷 가운데 프레임의 평균 색 → 그 장소의 기준 톤."""
    acc = {}
    for s in ep["shots"]:
        fr = sorted((ep_dir / "clips" / s["id"]).glob("*.png"))
        if fr:
            acc.setdefault(s.get("place"), []).append(mean_rgb(Image.open(fr[len(fr) // 2])))
    return {k: np.mean(v, 0) for k, v in acc.items()}


def color_gain(im, target, strength=.6):
    """이 컷 평균 색을 기준 톤 쪽으로 채널별 곱셈(절반 조금 넘게만, 지나치면 색이 죽음)."""
    if target is None:
        return None
    g = 1 + (target / np.maximum(mean_rgb(im), 1) - 1) * strength
    return np.clip(g, .85, 1.15).astype(np.float32)


def main(ep_name, lang=None):
    """lang 을 주면(es·pt·de·fr·ja…) 영상은 다시 안 만들고, 그 언어 대사로 바꾼 소리 트랙만 → 완성영상/<같은 이름>.<lang>.m4a
    (유튜브 스튜디오 '오디오 트랙'에 올리는 다국어 음성, 12-01). 대사는 video.json "dubs"[lang] (dub.py 가 씀)."""
    global rng
    rng = np.random.default_rng(3)                           # 12-03 점검: 언어마다 같은 효과음·잡음(한 프로세스에서 여러 언어)
    ep_dir = HERE / "작업중" / ep_name
    ep = json.loads((ep_dir / "video.json").read_text(encoding="utf-8"))
    out_v = ep_dir / f"{ep_name}_video.mp4"
    dub = iter(ep["dubs"][lang]) if lang else None
    ff = None if lang else subprocess.Popen(["ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24",
                                             "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-",
                                             # 12-04: 색 표준을 BT.709 로 바꾸고 표시(전엔 지정 없이 BT.601 변환 + 표시 없음 → 재생기마다 주황·초록이 달라질 수 있었음)
                                             "-vf", "scale=out_color_matrix=bt709:out_range=tv,format=yuv420p,setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709:range=tv"
                                             + (f",noise=alls={int(CFG['grain'])}:allf=t" if CFG.get("grain") else ""),
                                             "-c:v", "libx264", "-crf", "17", "-colorspace", "bt709", "-color_primaries", "bt709",
                                             "-color_trc", "bt709", "-color_range", "tv",
                                             "-pix_fmt", "yuv420p", str(out_v)], stdin=subprocess.PIPE)
    tone = {} if lang or not CFG.get("color_match") else place_tones(ep, ep_dir)
    t = 0.0
    hits, voices, talk_wav = [], [], {}
    caps = ep.get("captions", {})
    for s in ep["shots"]:
        files = sorted((ep_dir / "clips" / s["id"]).glob("*.png"))
        if not files:                                        # 12-03 점검: 빈 컷을 빼고 '완성'하지 않게
            raise SystemExit(f"컷 프레임 없음: {s['id']}")
        src = files if lang else [Image.open(f).convert("RGB") for f in files]   # 소리만이면 프레임 수만 필요
        fps_file = ep_dir / "clips" / s["id"] / "fps.txt"       # 업스케일·보간한 컷은 32fps
        src_fps = int(fps_file.read_text()) if fps_file.exists() else 16
        L = len(src) / src_fps
        a, b = s.get("cut", [max(L - s["use"], 0), L] if s.get("use") else [0, L])   # use: 끝 쪽 N초만(12-02 리듬)
        if s.get("make") == "zoom":                         # 정지 그림 한 장을 use 초 동안
            a, b = 0, s.get("use", 2.5)
        talk_f = ep_dir / "clips" / s["id"] / "talk.txt"     # 입모양 컷(InfiniteTalk): 컷 전체 + 영상 만들 때 쓴 음성 그대로
        lead = float(talk_f.read_text()) if talk_f.exists() else None   # 다국어도 컷 길이는 영상과 같게(12-03 점검)
        if lead is not None:
            a, b = 0, L
        sp = s.get("speed", 1.0)
        z0, z1 = s.get("zoom", [1, 1.1] if s.get("make") == "zoom" else [1, 1])   # 확대 컷은 천천히 당기기(12-02)
        n_out = int((b - a) / sp * FPS)
        # 12-04: 보간한 32fps 컷을 30fps 로 '가까운 프레임 고르기' 하면 1초에 2장이 빠져 주기적으로 끊김
        # → 원본 프레임을 한 장씩 그대로(6% 느리게, 끝은 그대로 맞춤). sfx_sync.used_frames 가 같은 구간을 봄
        one2one = FPS < src_fps <= FPS * 1.1 and lead is None and s.get("make") != "zoom"
        step = sp / (src_fps if one2one else FPS)
        if one2one:
            a = max(b - n_out * step, 0)
        gain = None
        if not lang and CFG.get("color_match") and src:      # 컷마다 색 톤을 같은 장소 평균에 맞춤(12-02, 설정 color_match)
            gain = color_gain(src[len(src) // 2], tone.get(s.get("place")))
        for k in range(0 if lang else n_out):
            im = src[min(round((a + k * step) * src_fps) if one2one else int((a + k * step) * src_fps), len(src) - 1)]
            if gain is not None:
                im = Image.fromarray(np.clip(np.asarray(im, np.float32) * gain, 0, 255).astype(np.uint8))
            z = z0 + (z1 - z0) * k / max(n_out - 1, 1)        # 천천히 당기기(펀치 인)
            if z != 1:
                w, h = im.size
                cw, ch = w / z, h / z
                im = im.crop((int((w - cw) / 2), int((h - ch) / 2), int((w + cw) / 2), int((h + ch) / 2)))
            im = im.resize((W, H), Image.LANCZOS)
            cap = caps.get(s["id"], ep.get("caption"))
            if cap:
                caption(im, cap)
            ff.stdin.write(im.tobytes())
        hits += [(t + at, name, gain) for at, name, gain in s.get("sfx", [])]
        for at, who, text in s.get("lines", []):             # [[컷 안 초, 캐릭터 id, 대사]] → 목소리는 아래에서 한꺼번에
            if lead is not None:
                if not lang:                                 # 입과 맞춘 영어 음성은 영어판만
                    talk_wav[len(voices)] = ep_dir / "talk" / f"{s['id']}.wav"
                at = lead
            voices.append((t + at, (who, next(dub) if lang else text), t + n_out / FPS, t))
        t += n_out / FPS
    pct = endcard_pct(ep)
    if pct is not None:                                      # 구독자 7천 넘으면 끝에 1초 구독 카드(소리 트랙도 같은 길이)
        if ff:
            for k in range(int(ENDCARD_SEC * FPS)):
                ff.stdin.write(endcard_frame(im, pct, k).tobytes())
        hits.append((t + .05, "boing", .7))
        t += ENDCARD_SEC
    if ff:
        ff.stdin.close()
        if ff.wait():                                        # 12-03 점검: 인코딩 실패를 '완성'으로 넘기지 않게
            raise SystemExit("영상 인코딩 실패")
    tracks = sorted((HERE / "재료" / "assets" / "music").glob("*.mp3"))
    pick = ep.get("music")                                   # video.json 에 "music": "<파일 이름>" 또는 "none"
    music = None if pick == "none" or not tracks else         next((m for m in tracks if m.stem == pick), tracks[sum(map(ord, ep_name)) % len(tracks)])
    if voices:
        texts = [v[1][1] for v in voices]
        said = tts.say_many([v[1] for v in voices], SR, lang=lang or "en")
        # 앞뒤 무음을 자르고, 컷(5초)에 안 들어가면 최대 1.35배까지 빠르게(다른 언어는 영어보다 길어짐, 12-01)
        said = [tts.fit(x, end - start - .15, SR) for (_, _, end, start), x in zip(voices, said)]
        for i, ((_, line, end, start), x) in enumerate(zip(voices, said)):   # 그래도 넘치면(모델이 말을 지어냄) 2번 다시 읽어 짧은 것
            room = end - start - .15
            if i in talk_wav:
                continue
            for take in (1, 2):
                if len(said[i]) <= room * SR:
                    break
                y = tts.fit(tts.say_many([line], SR, lang=lang or "en", take=take)[0], room, SR)
                if len(y) < len(said[i]):
                    said[i] = y
        for i, f in talk_wav.items():                         # 입모양 컷: 입과 맞춘 음성(앞 lead 무음은 빼고 at 에 놓음)
            with wave.open(str(f)) as w:
                y = np.frombuffer(w.readframes(w.getnframes()), "<i2").astype(float) / 32767
            said[i] = y[int((voices[i][0] - voices[i][3]) * SR):]
        # 컷 끝을 넘는 대사는 시작을 앞당긴다(컷 시작보다 앞으로는 안 감). 그래도 길면 sfx() 에서 컷 끝에 잘림
        voices = [(at if i in talk_wav else max(min(at, end - len(x) / SR - .1), start), x, end)   # 12-03 점검: 입모양 음성은 그대로
                  for i, ((at, _, end, start), x) in enumerate(zip(voices, said))]
        write_srt(ep_dir / "captions" / f"{lang or 'en'}.srt",       # 대사 자막(언어마다)
                  [(at, min(at + len(x) / SR, end), txt) for (at, x, end), txt in zip(voices, texts)])
    a = sfx(t, ep.get("sound", {}), hits, music, voices, loop=bool(ep.get("loop")))
    print("music", music.stem if music else "없음")
    wav = ep_dir / f"{ep_name}_audio{'_' + lang if lang else ''}.wav"
    with wave.open(str(wav), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes((a * 32767).astype("<i2").tobytes())
    if lang:                                                 # 영상과 같은 이름 + .<언어>.m4a
        vids = sorted(p for p in (HERE / "완성영상").glob(f"*_{ep_name}.mp4")
                      if re.fullmatch(r"\d{4}-\d\d-\d\d_" + re.escape(ep_name), p.stem))   # 12-03 점검: 접미사만 같은 다른 편 제외
        stem = vids[-1].stem if vids else f"{datetime.date.today()}_{ep_name}"
        out = HERE / "완성영상" / f"{stem}.{lang}.m4a"
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(wav), "-af", "loudnorm=I=-14:TP=-1.5",
                        "-ar", str(SR), "-c:a", "aac", "-b:a", "192k", str(out)], check=True)      # 12-03 점검: loudnorm 이 192k 로 올림 → 48k
        print(f"done {lang} {t:.1f}s -> {out}")
        return out
    out = HERE / "완성영상" / f"{datetime.date.today()}_{ep_name}.mp4"
    out.parent.mkdir(exist_ok=True)
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(out_v), "-i", str(wav), "-c:v", "copy",
                    "-af", "loudnorm=I=-14:TP=-1.5", "-ar", str(SR), "-c:a", "aac", "-b:a", "192k", "-shortest",
                    "-movflags", "+faststart", str(out)], check=True)
    print(f"done {t:.1f}s -> {out}")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else None)
