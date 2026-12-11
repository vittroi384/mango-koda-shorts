# hub — 승인 후 자동 업로드

설계: `../docs/upload-approval-design.md`. PC가 완성본을 `incoming/`에 보내면 워커가 집어 대기 목록에 올리고, 폰에서 [수락]하면 워커가 YouTube에 올린다.

## 구성

| 파일 | 하는 일 |
|---|---|
| `web.py` | FastAPI + Jinja2 화면 6개(대기 목록, 영상 확인·수정, 진행·결과, 보관함, 채널·설정, 예약 달력 `/calendar`). `python -m hub.web` |
| `worker.py` | 30초마다 ingest → 하루 1번 토큰 점검(한국 9시 뒤) → 업로드 작업 하나씩 → 때가 된 통계 가져오기. `python -m hub.worker` |
| `feedback.py` | 거절 사유(칩 6개 + 메모) 저장, 최근 30일 통계, 내보내기 `python -m hub.feedback export` |
| `stats.py` | 공개 뒤 24h·72h 조회수·좋아요·댓글 (`videos.list part=statistics`, 채널마다 50개씩 1단위), 채널별 요약 |
| `similar.py` | 반복 콘텐츠 점수: 최근 10편과 제목+요약 단어 겹침(자카드) · 프레임 dHash 닮음의 평균 |
| `cal.py` | 예약 달력: 채널 × 7일, 칸 상태(빈 칸·채널 상한·전체 상한·간격·지남) |
| `cuts.py` | 컷 목록(메타 shots, 없으면 균등 구간), 컷 썸네일, '이 컷만 다시' 요청 파일 |
| `ingest.py` | `incoming/<id>.mp4` + `<id>.json`(.part 아님)만 집음. sha256 대조, ffprobe 길이, 720p 미리보기·썸네일, 1초마다 dHash, 중복·비슷한 영상 판정 |
| `uploader.py` | 진짜(google-api-python-client, resumable) / 가짜 업로더 |
| `limits.py` | 채널당·전체 하루 상한(0 = 제한 없음, 12-01 기본값 0), 같은 채널 간격, 예약 시각 검사, 다음 빈 시간 제안 |
| `auth.py` | Cloudflare Access JWT 확인, 세션 쿠키, CSRF, 1회용 nonce |
| `db.py` | SQLite(WAL) 표: items, upload_jobs, uploads, channels, token_checks, audit, nonces, kv |
| `notify.py` | ntfy (주제가 비면 끔, 개수·링크만) |
| `seed.py` | 시험 데이터: `완성영상/`의 mp4 5편 + 같은 파일 1편을 incoming 에 복사 |
| `hub_config.json` | 비밀 아닌 설정: 상한, 간격, 채널 3개(이름·기본 설명·태그·시각은 **임시값**) |
| `../upload/push.py` | PC → 서버: scp `.part` → ssh mv. `--dry-run`, `--local-dir`. 메타에 컷 정보 `shots` 포함 |
| `../upload/pull_redo.py` | 서버 → PC: '이 컷만 다시' 요청을 `work/<편>/_redo.json`으로. `--dry-run`, `--local-dir`, `--work-dir` |
| `deploy/` | systemd 유닛·cloudflared·환경변수·SSH 문지기 예시 (설치 안 함) |

## 로컬 실행 (Windows, `코드\` 폴더에서 — 12-02 폴더 정리로 hub 가 코드\ 안으로 옮겨짐)

```powershell
python -m venv hub\.venv; hub\.venv\Scripts\python -m pip install -r hub\requirements.txt
hub\.venv\Scripts\python -m hub.seed                       # 시험 영상 incoming 에 넣기
$env:HUB_DEV='1'; hub\.venv\Scripts\python -m hub.web       # http://127.0.0.1:8090
hub\.venv\Scripts\python -m hub.worker                      # 다른 창에서 (ingest + 가짜 업로드)
hub\.venv\Scripts\python -m pytest hub/tests -q             # 테스트
```

데이터는 기본 `hub_data/`(환경변수 `HUB_DATA_DIR`로 바꿈). 비밀 폴더(`_키/youtube_upload` 또는 `YT_UPLOAD_DIR`)에 `token_<채널>.json`이 없으면 그 채널은 자동으로 가짜 업로더.

가짜 업로더 시험용 환경변수:

| 변수 | 값 |
|---|---|
| `HUB_FAKE_UPLOAD=1` | 토큰이 있어도 가짜로 |
| `HUB_FAKE_ERROR` | `transient`(503) · `quota`(403 quotaExceeded) · `upload_limit`(403 uploadLimitExceeded) · `auth`(invalid_grant) · `bad_request`(400) |
| `HUB_FAKE_SECONDS` | 가짜 업로드 걸리는 시간(기본 6) |
| `HUB_POLL_SECONDS` | 워커 확인 주기(기본 30) |
| `HUB_STATS_HOURS` | 통계 가져올 때, 공개 뒤 몇 시간(기본 `24,72`). 시험은 `0.01,0.02`(36초·72초) |
| `HUB_FAKE_STATS=no_scope` | 통계 권한 없는 토큰 흉내("통계 권한 없음" 화면 확인용) |

나머지 환경변수는 `config.py` 맨 위 설명 참고. 반복 경고 기준(%)은 설정 화면 '전체 규칙'에서 바꿈(처음 값 `hub_config.json`의 `repeat_warn_pct`, 45).

## 추가 기능 (11-30)

- **거절 사유**: [거절]을 누르면 사유 시트(캐릭터 깨짐·장면 어색·재미없음·소리·제목·기타, 하나 이상 + 메모 한 줄). DB `rejections` 표. 보관함·설정에 최근 30일 사유별 건수와 최근 메모. 대기로 되돌리면 그 거절 기록은 지움. 서버는 사유 없는 거절도 받음(중복 거절, 화면 밖 요청) — 고르게 하는 건 화면
- **올린 뒤 성과**: 기준 시각은 공개 시각(바로 공개 = 올린 시각, 예약 = publishAt). 24h·72h에 한 번씩, 실패·권한 없음은 최대 6시간마다 다시, 공개 뒤 30일이 지나면 그만. DB `video_stats` 표. 토큰에 `youtube.readonly`가 없으면 부르지 않고 "통계 권한 없음"
- **반복 점수**: 승인 화면에 가장 닮은 3편과 %(제목·요약 %, 프레임 %). 기준 이상이면 노란 경고. 수락은 안 막음. 대기 카드에 "닮음 n%" 배지. 비교 대상: 올라감·예약됨·대기·올릴 차례·올리는 중 중 최근 들어온 10편
- **예약 달력** `/calendar`: 칸 = 채널 기본 시각. 승인 화면 [달력에서 고르기] → 빈 칸 [고르기] → 승인 화면에 채널·시각이 채워짐(저장은 수락·임시 저장 때). 폰(760px 미만)은 날짜별 세로 목록
- **이 컷만 다시**: 승인 화면 영상 아래 '컷 n개 · 이 컷만 다시'. 컷마다 [다시 뽑기] + 사유. 저장하면 상태 `redo`(대기에서 빠짐, 탭 '다시 뽑기'·보관함에서 되돌리기 가능), `<데이터>/redo/<id>.json` 생김
- DB 바뀐 점: 표 `rejections`, `video_stats`, `items.shots_json`, `items.redo_json`. `db.init()`이 예전 DB에 없는 열·표만 붙임(데이터 그대로)

### `feedback/rejections.json` (`python -m hub.feedback export`)

```json
{
  "exported_at": "2026-11-30T20:52:31+09:00",
  "reasons": {"character": "캐릭터 깨짐", "scene": "장면 어색", "boring": "재미없음", "sound": "소리", "title": "제목", "other": "기타"},
  "items": [
    {"id": "2026-11-27_sofa", "slug": "sofa", "title": "Biscuit vs the couch hog",
     "reasons": ["character", "boring"], "memo": "소파 위 Moose 다리가 다섯 개", "rejected_at": "2026-11-30T20:51:47+09:00"}
  ]
}
```
지금 거절 상태인 것 전부, 최근 것부터. 날짜는 한국 시간. 임시 파일에 쓴 뒤 바꿔치기라 읽는 쪽이 반쯤 쓴 파일을 보지 않음. writer·checker가 읽는 연결은 아직 없음.

### `redo/<id>.json` → `work/<편>/_redo.json`

```json
{"request_id": "2026-11-27_grow@20261130T115148Z", "id": "2026-11-27_grow", "slug": "grow", "title": "...",
 "cuts": [{"no": 2, "id": "02_fail", "start": 5.03, "end": 10.07, "approx": false, "reason": "손이 사람 손처럼 나옴"}],
 "requested_at": "2026-11-30T20:51:48+09:00"}
```
`no`는 video.json `shots` 순서(1부터), `id`는 shots[].id. `approx: true`면 컷 정보가 없어 균등하게 나눈 구간이라 `id`가 컷 이름이 아님. PC에서 `python upload/pull_redo.py`(서버) 또는 `--local-dir hub_data/redo`(로컬)로 가져오면 `_redo.json`에 `pulled_at`이 붙음. 같은 `request_id`는 한 번만, `work/<편>/`이 없으면 건너뜀, 서버 파일은 안 지움(업로드 키는 지우기 권한 없음).

**연결할 곳 (사용자 OK 뒤, 아직 안 만듦)**
- `daily.py`: 하루 시작 때 `pull_redo.py` 부르고, `_redo.json`이 있는 편을 새 편보다 먼저 처리
- `gen.py`: `_redo.json`의 `cuts[].id` 컷만 새 시드로 다시 생성 → `build.py` → `push.py`(새 id로 올라감) → 끝나면 `_redo.json`을 `_redo.done.json`으로
- `writer.py`·`checker.py`: `feedback/rejections.json`을 서버에서 받아(또는 `--local-dir`) 프롬프트 참고로 넣기 — 받아 오는 스크립트도 아직 없음
- 서버 `deploy/push-gate.sh`는 SFTP 읽기를 이미 허용하므로 pull 쪽 변경은 필요 없어 보이지만 서버에서 안 돌려 봄

## 추가 기능 (12-01): 채널 2개 · 인스타 같이 올리기 · 틱톡 묶음

- **채널 2개**: ch1 동물, ch2 클립. 채널 목록은 `hub_config.json`이 기준이고, 여기 없는 채널은 DB에 남아 있어도 화면·점검에서 숨김(지우지 않음). 예전 DB의 채널 이름은 설정 화면에서 바꿈(설정 파일 값은 처음 한 번만 들어감)
- **채널별 고정 값** (`hub_config.json` 채널마다): `language`(유튜브 언어), `synthetic`(AI 합성 표시·AI 안내 문구), `instagram`(같이 올리기 가능), `tiktok_bundle`(묶음 자동), `category_id`. 클립는 한국어·AI 끔·카테고리 24·인스타 끔·묶음 끔. 승인 화면 '고정 값'이 고른 채널에 맞게 바뀜
- **인스타 릴스** (`instagram.py`, `crosspost.py`): 수락 때 '인스타 릴스에도 올리기'(기본 켬) → 유튜브 성공 → **유튜브 공개 시각에** 컨테이너 만들기 → 1분마다 처리 상태 → 게시. 실패는 화면에 이유 + [인스타 다시 시도], 토큰 죽으면 `blocked_auth` + 설정 화면 [인스타 다시 시작]. 유튜브 업로드는 인스타 실패와 상관없음. DB 표 `crossposts`
  - 인스타가 영상을 가져가는 주소: `/pub/<id>/<만료>/<서명>.mp4` — 로그인 없이 열리는 유일한 경로. 서명(HUB_SECRET)·만료 2시간·그 편이 지금 인스타에 넘기는 중일 때만 열림. Cloudflare Access 에 `/pub/*` Bypass 필요
  - 토큰: `_키/instagram/ig_<채널>.json`, 넣는 법 `docs/upload-step-instagram.md`, `python upload/ig_token.py save --channel ch1`. 없으면 가짜 인스타
  - 가짜 오류 흉내: `HUB_FAKE_IG_ERROR=transient|auth|bad_request|container_error`
- **틱톡 묶음** (`bundle.py`, 화면 `/bundles`): 유튜브에 올라간 편 중 안 묶은 것을 오래된 순으로 모아 **62초 이상**(설정 `bundle_min_seconds`, 최대 4편) 되면 워커가 하나 만듦 → ntfy. 1080x1920 30fps, 편 사이 0.3초 겹쳐 넘기기. 화면에서 [영상 받기]·[캡션 복사] → 폰 틱톡 앱으로 올리고 [올렸음]. [버리기]는 파일을 지우고 편들을 다시 묶을 수 있게 풂. [지금 묶기]는 자동이 꺼진 채널도 됨. 틱톡 API 는 감사 전엔 비공개만 돼서 게시는 손으로. DB 표 `bundles`, `bundle_items`
  - 만들기가 실패하면 1시간 쉼(같은 실패 반복 방지). 서버(ARM)에서 65초 묶음 인코딩 시간은 안 재 봄(PC 약 30초)
- 테스트: `tests/test_xpost.py` 17개 (전체 64개)

## 서버 설치 순서 (문서만, 아직 실행 안 함 — 사용자 OK 뒤)

1. `petshorts` 전용 사용자, 폴더 `~/pet-shorts-hub/{app,data}`, `~/.config/petshorts`(700)
2. `apt install ffmpeg python3-venv`, `app/`에 `hub/` 복사, `python3 -m venv hub/.venv && hub/.venv/bin/pip install -r hub/requirements.txt`
3. `~/.config/petshorts/`에 `client_secret.json`, `token_<채널>.json`, `token_<채널>.issued.txt`, `hub_secret.txt` (파일 600). `deploy/hub.env.example` → `hub.env`로 채움
4. `deploy/petshorts-web.service`, `deploy/petshorts-uploader.service` → `/etc/systemd/system/`, `systemctl enable --now` 두 개
5. 확인: 서버 안에서 `curl 127.0.0.1:8090/health` → `ok`, 바깥에서 8090 안 열림, 헤더 없는 `curl 127.0.0.1:8090/` → 403
6. cloudflared 설치 → `deploy/cloudflared-config.yml.example` 대로 터널 + Access 정책 → `HUB_CF_AUD` 채우고 웹 재시작
7. 업로드 전용 SSH 키(PC `_키/pet-shorts/push_key`) → 서버 `authorized_keys`에 `restrict,command=".../deploy/push-gate.sh"`
8. PC에서 `python upload/push.py <id>` (환경변수 `PUSH_HOST`, `PUSH_SSH_KEY`)

서버에서 `HUB_DEV`는 절대 켜지 않는다. cloudflared를 거친 요청도 127.0.0.1에서 오기 때문(대신 `Cf-` 헤더가 있으면 개발 모드여도 우회 안 하게 해 둠).

## 확인 안 된 것

- 진짜 업로더 전체(토큰 없음, 실제 업로드 금지 상태에서 작성). 특히 재시작 뒤 resumable 이어 올리기는 googleapiclient 내부 속성(`_in_error_state`)을 씀
- `find_marker`와 통계 조회는 `youtube.readonly` 범위가 필요. `upload/yt_upload_test.py`가 11-30부터 upload + readonly 두 범위로 받음(1단계 인증 전이라 처음부터 두 범위). 진짜 `videos.list(statistics)` 호출은 안 해 봄(가짜만)
- `pull_redo.py` 원격 모드(sftp 배치 `-get`)는 `--dry-run`으로 명령만 확인
- `push-gate.sh`, systemd 유닛, cloudflared 설정은 서버에서 안 돌려 봄
- 진짜 인스타 API(토큰 없음). 메타 문서상 로컬 파일 이어 올리기(rupload)는 Facebook 로그인 방식 전용으로 적혀 있어 `video_url`(허브 임시 주소) 방식으로 짬. 개발 모드 앱으로 본인 계정 게시가 되는지는 실제로 해 봐야 앎
- 아이폰 사파리 실기 재생 (Range 206 응답은 테스트로 확인)

## 추가 기능 (12-01 늦게): 재고 줄 · 제작 페이지 · 하루 상한 없앰

- **하루 상한**: 0 = 제한 없음(기본 0). 설정 화면에서 숫자를 넣으면 다시 걸림. 같은 채널 간격(`min_gap_hours`)은 손으로 정한 예약에만 적용
- **재고 줄** (`stock.py`, 화면 `/stock`): 승인 화면 [줄에 넣기] → 상태 `queued`, 시각은 채널 **간격(3·6·12·24시간) + 시작 시각** 격자에 자동(기본 12시간·채널 기본 시각). 간격을 바꾸면 줄 전체를 다시 매김. 손으로 정한 예약 칸은 비켜 감. 줄 영상은 허브에만 있다가 **공개 3시간 전**에 `approved` + 업로드 작업(워커) → 유튜브 예약 업로드(미리 올리면 시각 바꿀 때마다 videos.update 50단위라서). 허브가 꺼져 시각이 지났으면 지난 시각으로 올리지 않고 다시 매김. ↑↓ 순서, [빼기]는 대기로(인스타 같이 올리기도 취소). 재고가 48시간치 밑이면 하루 한 번 ntfy. 화면에 미국 동부(ET) 시각도. DB: `items.queue_pos`, `channels.interval_hours`, `channels.anchor_time`
- **제작** (`produce.py`, 화면 `/produce`, PC `upload/pc_agent.py` + `PC연결켜기.bat`): [1·3·5·N편] → `<데이터>/produce/request.json` → PC 연결 프로그램이 30초마다 읽어 `daily.py -n N` 을 따로 실행(연결 프로그램이 꺼져도 계속). Docker(WSL)가 켜져 있거나 메모리 여유 12GB 밑이면 시작하지 않고 '기다림'으로 보고, 풀리면 시작. 진행(`work/_progress.json`, daily.py 가 씀)·메모리·Docker·ComfyUI 를 `incoming/pcstatus.json` 으로 보냄(.part → 이름 바꾸기, ingest 는 짝 mp4 가 없어 건너뜀) → 화면이 2분 안이면 '켜짐'. 한 편 끝날 때마다 `push.py` 로 대기 목록에 보냄. [멈추기]는 daily 프로세스 트리 종료 + ComfyUI `/interrupt`
  - 로컬(지금): 허브 `web`·`worker` 켜고 `PC연결켜기.bat --local-dir hub_data`. 서버: `PC연결켜기.bat`(push.py 환경변수, 요청 파일 위치 `PRODUCE_REMOTE_FILE` 기본 `pet-shorts-hub/data/produce/request.json`). **서버에서는 안 돌려 봄**
- 테스트 `tests/test_stock_produce.py` 20개 (격자, 줄 넣기·간격 바꾸기, 손 예약 비켜 가기, 순서·빼기, 3시간 전 내보내기→가짜 업로드 예약, 지난 시각 다시 매기기, 재고 알림, 화면, 제작 요청·바쁨·멈추기, 상태 파일 ingest 무시, 연결 프로그램 시작·보고·멈추기, Docker 기다림, 유료 광고 표시, 조회수·거절 사유 되먹임(30분에 한 번), 업로드 뒤 자막·공개 뒤 질문 댓글, 댓글 수정·권한 없음, 구독 카드용 채널 정보(하루 한 번), PC 꺼짐·재고 부족 알림, 월요일 주간 성과). 전체 99개 통과
- **유료 광고 표시** (12-01): 메타 `paid_promotion` → `items.paid_promo` → 업로드 본문 `paidProductPlacementDetails.hasPaidProductPlacement`(part 에 추가). 2026-11-16 부터 이 값의 기본이 false 가 아니라서 광고 아닌 편도 false 를 꼭 보냄. 승인 화면 '고정 값'에 표시
- **자막·질문 댓글** (`engage.py`, 12-01): 메타 `captions` {언어: SRT} → `<편 폴더>/captions/*.srt` → 업로드 끝나면 `captions.insert`(언어마다 400단위). 메타 `pinned_comment`(승인 화면에서 수정) → 공개 시각 지나면 `commentThreads.insert` + ntfy "앱에서 고정". 둘 다 `youtube.force-ssl` 범위 필요(없으면 `no_scope`). DB: `items.pinned_comment·comment_state·captions_json·captions_state`
- **서버 알림** (`alerts.py`, 12-01): PC 소식 12시간↑ + 줄 쓰는 채널 재고 이틀치 밑 → 하루 한 번 "PC가 꺼져 있는데 재고가 줄고 있음". 월요일 한국 9시 뒤 한 번 "지난주 성과"(올린 편 수, 조회수 1등·꼴등, 채널 구독자 변화)
