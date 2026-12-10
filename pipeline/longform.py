"""롱폼 모음집: 완성 쇼츠가 8분 넘게 모이면 가로 1920x1080 모음집 하나 → 완성영상/<날짜>_compilation<번호>.mp4 (12-01).

    python 코드/longform.py            # 재료가 되면 하나 만들고 편 이름(slug)을 출력, 모자라면 아무것도 안 함
    python 코드/longform.py --force    # 모자라도 지금 있는 것으로(시험용)

롱폼은 중간 광고가 붙고 단가가 쇼츠보다 높음. 그냥 이어 붙이기만 하면 반복 콘텐츠로 볼 수 있어서 편마다 제목 카드를 넣고
설명란에 챕터(편 제목·시각)를 단다. 세로 영상은 가운데, 양옆은 같은 영상을 흐리게 깔아 빈칸이 안 보이게.
이미 쓴 편은 완성영상/_longform_used.json 에 적어 다음 모음집에 다시 안 씀. 설명·제목은 완성영상/<이름>.json(push.py 가 읽음).
"""
import datetime as dt
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile

from PIL import Image, ImageDraw, ImageFilter, ImageFont

CODE = pathlib.Path(__file__).resolve().parent
HERE = CODE.parent
OUT = HERE / "완성영상"
USED = OUT / "_longform_used.json"
MIN_SEC = 8 * 60 + 20        # 8분 넘어야 중간 광고(여유 20초)
CARD_SEC = 2.0
W, H, FPS = 1920, 1080, 30
FONT = str(pathlib.Path(os.environ["WINDIR"]) / "Fonts" / "arialbd.ttf")
EP_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})_(?!compilation)([a-z][a-z0-9_]*)$")


def dur(p):
    return float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(p)],
                                capture_output=True, text=True).stdout.strip() or 0)


def candidates():
    used = set(json.loads(USED.read_text(encoding="utf-8"))) if USED.exists() else set()
    eps = []
    for p in sorted(OUT.glob("*.mp4")):
        m = EP_RE.match(p.stem)
        if m and p.stem not in used:
            eps.append(p)
    return eps, used


def title_of(p):
    vj = HERE / "작업중" / EP_RE.match(p.stem).group(2) / "video.json"
    return json.loads(vj.read_text(encoding="utf-8")).get("title", p.stem) if vj.exists() else p.stem


def card(img_src, text, sub, dst):
    """흐린 첫 장면 위에 큰 글자 카드(PNG)."""
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", "0.5", "-i", str(img_src), "-frames:v", "1", str(dst)], check=True)
    im = Image.open(dst).convert("RGB")
    bg = im.resize((W, int(W * im.height / im.width))).crop((0, 0, W, H)).filter(ImageFilter.GaussianBlur(28))
    bg = Image.blend(bg, Image.new("RGB", (W, H), (0, 0, 0)), .45)
    d = ImageDraw.Draw(bg)
    f1, f2 = ImageFont.truetype(FONT, 84), ImageFont.truetype(FONT, 44)
    words, lines, cur = text.split(), [], ""
    for w in words:
        if d.textlength((cur + " " + w).strip(), font=f1) > W - 300:
            lines.append(cur)
            cur = w
        else:
            cur = (cur + " " + w).strip()
    lines.append(cur)
    y = H / 2 - len(lines) * 50
    d.text((W / 2, y - 70), sub, font=f2, fill=(255, 210, 120), anchor="mm", stroke_width=4, stroke_fill="black")
    for i, ln in enumerate(lines):
        d.text((W / 2, y + i * 100), ln, font=f1, fill="white", anchor="mm", stroke_width=6, stroke_fill="black")
    bg.save(dst)


def seg_card(png, dst):
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-loop", "1", "-t", str(CARD_SEC), "-i", str(png),
                    "-f", "lavfi", "-t", str(CARD_SEC), "-i", "anullsrc=r=48000:cl=stereo",
                    "-vf", f"fps={FPS},format=yuv420p,fade=in:0:8,fade=out:{int(CARD_SEC * FPS) - 8}:8",
                    "-c:v", "libx264", "-crf", "18", "-c:a", "aac", "-b:a", "192k", "-shortest", str(dst)], check=True)


def seg_episode(src, dst):
    """세로 영상을 가운데, 양옆은 같은 영상을 크게 흐리게."""
    vf = (f"[0:v]split[a][b];[a]scale={W}:-2,crop={W}:{H},boxblur=30:3,eq=brightness=-0.12[bg];"
          f"[b]scale=-2:{H}[fg];[bg][fg]overlay=(W-w)/2:0,fps={FPS},format=yuv420p[v]")
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(src), "-filter_complex", vf, "-map", "[v]", "-map", "0:a",
                    "-c:v", "libx264", "-crf", "18", "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2", str(dst)], check=True)


def mmss(s):
    s = int(s)
    return f"{s // 60}:{s % 60:02d}"


def build(force=False):
    eps, used = candidates()
    pick, total = [], 0.0
    for p in eps:
        pick.append(p)
        total += dur(p) + CARD_SEC
        if total >= MIN_SEC:
            break
    if total < MIN_SEC and not force:
        print(f"재료 모자람: {len(eps)}편 {mmss(total)} / {mmss(MIN_SEC)}", file=sys.stderr)
        return None
    if not pick:
        return None
    k = len(list(OUT.glob("*_compilation*.mp4"))) + 1
    slug = f"compilation{k}"
    stem = f"{dt.date.today()}_{slug}"
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="longform_"))
    try:
        segs, chapters, t = [], [], 0.0
        for i, p in enumerate(pick, 1):
            title = title_of(p)
            png = tmp / f"c{i}.png"
            card(p, title, f"Episode {i}", png)
            seg_card(png, tmp / f"c{i}.mp4")
            seg_episode(p, tmp / f"e{i}.mp4")
            segs += [tmp / f"c{i}.mp4", tmp / f"e{i}.mp4"]
            chapters.append(f"{mmss(t)} {title}")
            t += CARD_SEC + dur(tmp / f"e{i}.mp4")
        lst = tmp / "list.txt"
        lst.write_text("".join(f"file '{s.as_posix()}'\n" for s in segs), encoding="utf-8")
        out = OUT / f"{stem}.mp4"
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy",
                        "-movflags", "+faststart", str(out)], check=True)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    meta = {"slug": slug, "title": f"Mango vs Koda: {len(pick)} Episodes of Cat vs Husky Chaos (Compilation #{k})",
            "summary": f"모음집 {k}: {len(pick)}편", "tags": ["cat vs dog", "husky", "orange cat", "funny pets", "compilation"],
            "description": "Every Mango vs Koda episode in one place.\n\n" + "\n".join(chapters),
            "episodes": [p.stem for p in pick]}
    (OUT / f"{stem}.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    USED.write_text(json.dumps(sorted(used | {p.stem for p in pick}), ensure_ascii=False, indent=1), encoding="utf-8")
    print(slug)
    return slug


if __name__ == "__main__":
    sys.exit(0 if build("--force" in sys.argv) else 1)
