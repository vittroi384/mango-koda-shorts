"""올린 뒤 참여 기능(12-01): 대사 자막(CC) 올리기 + 공개되면 참여 질문 댓글 달기.

- 자막: PC 가 메타 "captions" {언어: SRT} 로 보냄 → ingest 가 <편 폴더>/captions/<언어>.srt 로 저장 → 업로드 끝나면
  captions.insert(언어마다 400단위). 영상에 박지 않아서 시청자 언어에 맞는 자막이 뜸. 예약(비공개) 상태에서도 올릴 수 있음.
- 댓글: 메타 "pinned_comment" → 공개 시각이 지나면 commentThreads.insert(50단위)로 채널 이름 댓글 → ntfy "앱에서 고정".
  고정(pin)은 Data API 에 없어서 사람이 앱에서 길게 눌러 고정.
둘 다 토큰에 youtube.force-ssl 범위가 있어야 함(없으면 no_scope 로 표시하고 다시 안 함).
"""
import json

from . import config, db, notify, times, uploader

CAPTION_NAME = ""   # 트랙 이름(비우면 언어 이름만 보임)


def save_captions(con, item_id, folder, caps):
    """ingest 때: {언어: SRT 글} → 파일로, 언어 목록은 DB 에."""
    if not caps:
        return
    d = config.get().data_dir / folder / "captions"
    d.mkdir(parents=True, exist_ok=True)
    langs = []
    for lang, text in caps.items():
        if not (isinstance(lang, str) and lang.isalpha() and len(lang) <= 3 and isinstance(text, str) and text.strip()):
            continue
        (d / f"{lang}.srt").write_text(text, encoding="utf-8")
        langs.append(lang)
    if langs:
        con.execute("UPDATE items SET captions_json=? WHERE id=?", (json.dumps(sorted(langs)), item_id))


def public_at(it):
    if it["publish_mode"] == "schedule" and it["publish_at_utc"]:
        return times.parse(it["publish_at_utc"])
    return times.parse(it["uploaded_at"])


def run_due(con):
    s = config.get()
    done = []
    rows = con.execute("SELECT * FROM items WHERE state IN ('uploaded','scheduled') AND youtube_video_id IS NOT NULL"
                       " AND ((captions_json IS NOT NULL AND captions_state IS NULL)"
                       "  OR (COALESCE(pinned_comment,'') != '' AND comment_state IS NULL))").fetchall()
    for it in rows:
        up = uploader.for_channel(it["channel"], s)
        if it["captions_json"] and it["captions_state"] is None:
            state = "done"
            for lang in json.loads(it["captions_json"]):
                path = s.data_dir / it["folder"] / "captions" / f"{lang}.srt"
                if not path.exists():
                    continue
                try:
                    up.upload_caption(it["channel"], it["youtube_video_id"], lang, path, CAPTION_NAME)
                except uploader.UploadError as e:
                    state = "no_scope" if e.kind == "no_scope" else "failed"
                    db.audit(con, "worker", it["id"], "caption_error", {"lang": lang, "error": str(e)})
                    break
            con.execute("UPDATE items SET captions_state=? WHERE id=?", (state, it["id"]))
            done.append((it["id"], "captions", state))
        pub = public_at(it)
        if (it["pinned_comment"] or "").strip() and it["comment_state"] is None and pub and pub <= times.now():
            try:
                up.post_comment(it["channel"], it["youtube_video_id"], it["pinned_comment"].strip())
                state = "done"
                notify.send("질문 댓글 달았음 → 앱에서 고정", it["title"] or "", path=f"/item/{it['id']}")
            except uploader.UploadError as e:
                state = "no_scope" if e.kind == "no_scope" else "failed"
                db.audit(con, "worker", it["id"], "comment_error", {"error": str(e)})
            con.execute("UPDATE items SET comment_state=? WHERE id=?", (state, it["id"]))
            done.append((it["id"], "comment", state))
    return done
