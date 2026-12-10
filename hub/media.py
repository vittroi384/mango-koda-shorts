"""ffmpeg/ffprobe 작업과 지문(sha256, 1초마다 프레임 dHash)."""
import hashlib
import json
import os
import subprocess

FFMPEG = os.environ.get("HUB_FFMPEG", "ffmpeg")
FFPROBE = os.environ.get("HUB_FFPROBE", "ffprobe")


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _run(args, **kw):
    return subprocess.run(args, check=True, capture_output=True, **kw)


def duration(path):
    out = _run([FFPROBE, "-v", "error", "-show_entries", "format=duration", "-of", "json", str(path)]).stdout
    return round(float(json.loads(out)["format"]["duration"]), 2)


def make_preview(src, dst):
    """폰용 720p(세로 영상이면 폭 720) H.264 + faststart. 아이폰 사파리 재생용."""
    _run([FFMPEG, "-y", "-v", "error", "-i", str(src),
          "-vf", "scale='min(720,iw)':-2", "-c:v", "libx264", "-preset", "veryfast", "-crf", "28",
          "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart", str(dst)])


def make_thumb(src, dst, at=1.0):
    _run([FFMPEG, "-y", "-v", "error", "-ss", str(at), "-i", str(src), "-frames:v", "1",
          "-vf", "scale=360:-2", "-q:v", "4", str(dst)])


def dhash_frames(src):
    """1초마다 1장, 9x8 회색으로 줄여 가로 이웃 비교 → 64비트. 16진 문자열 목록."""
    raw = _run([FFMPEG, "-v", "error", "-i", str(src), "-vf", "fps=1,scale=9:8:flags=area,format=gray",
                "-f", "rawvideo", "-"]).stdout
    out = []
    for i in range(0, len(raw) - 71, 72):
        px = raw[i:i + 72]
        bits = 0
        for y in range(8):
            row = px[y * 9:(y + 1) * 9]
            for x in range(8):
                bits = (bits << 1) | (1 if row[x] > row[x + 1] else 0)
        out.append(f"{bits:016x}")
    return out


def dhash_distance(a, b):
    """같은 위치(초)끼리 해밍 거리 평균. 겹치는 프레임이 없으면 None."""
    n = min(len(a), len(b))
    if n == 0:
        return None
    return sum(bin(int(a[i], 16) ^ int(b[i], 16)).count("1") for i in range(n)) / n
