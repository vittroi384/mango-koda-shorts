#!/bin/sh
# 업로드 전용 SSH 키 문지기 (예시, 서버에서 시험 안 함).
# authorized_keys:  restrict,command="/home/petshorts/pet-shorts-hub/app/hub/deploy/push-gate.sh" ssh-ed25519 AAAA... push
# 허용: (1) scp 가 쓰는 SFTP (incoming 에만 쓰기 권장: 아래 sftp-server 경로 확인)  (2) incoming/<id>.{mp4,json}.part → 이름 바꾸기
set -eu
DIR="pet-shorts-hub/incoming"
CMD="${SSH_ORIGINAL_COMMAND:-}"
ID='[0-9A-Za-z][0-9A-Za-z_-]*'

if [ -z "$CMD" ] || [ "$CMD" = "internal-sftp" ] || echo "$CMD" | grep -qE '/sftp-server$'; then
  # 시작 폴더는 홈(push.py 가 홈 기준 상대 경로를 씀). 홈 밖 쓰기는 사용자 권한으로 막을 것(petshorts 전용 사용자)
  exec /usr/lib/openssh/sftp-server -d "$HOME" -P remove,rmdir,symlink,hardlink,posix-rename,setstat,fsetstat
fi
if echo "$CMD" | grep -qE "^mv $DIR/$ID\.(mp4|json)\.part $DIR/$ID\.(mp4|json)$"; then
  set -- $CMD
  src="$2"; dst="$3"
  [ "${src%.part}" = "$dst" ] || { echo "이름 불일치" >&2; exit 1; }
  exec mv -- "$HOME/$src" "$HOME/$dst"
fi
echo "허용되지 않은 명령" >&2
exit 1
