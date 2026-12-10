"""ntfy 알림. 주제(HUB_NTFY_TOPIC)가 비어 있으면 아무것도 안 한다.
내용은 개수·상태와 링크만 (영상 제목·파일은 안 넣음)."""
import json
import urllib.request

from . import config


def send(title, message="", path="/", priority=3):
    s = config.get()
    if not s.ntfy_topic:
        return False
    body = {"topic": s.ntfy_topic, "title": title, "message": message or title,
            "click": s.public_url + path, "priority": priority}
    req = urllib.request.Request(s.ntfy_server + "/", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"}, method="POST")
    try:
        urllib.request.urlopen(req, timeout=10).read()
        return True
    except Exception as e:  # 알림 실패가 업로드를 막으면 안 됨
        print(f"[notify] 실패: {e}")
        return False
