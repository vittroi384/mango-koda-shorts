# Mango & Koda 구조

AI 동물 쇼츠를 만드는 쪽과 올리는 쪽으로 나뉜다. PC(RTX 5060 8GB, 램 31GB)는 대본 · 그림 · 영상 · 소리 · 합치기를 모두 하고, 승인 허브(FastAPI + Jinja2 + SQLite)는 사람 검수, 유튜브 예약 업로드, 인스타 릴스, 틱톡 묶음, 조회수 되먹임을 맡는다. 둘은 파일만 주고받는다([ADR 0004](adr/0004.md)). 지금은 허브 · 워커 · PC 연결 프로그램 셋 다 같은 PC 에서 로컬 모드로 돌고, 실제 유튜브 · 인스타 호출은 아직 하지 않았다(가짜 업로더로 시험).

> **공개판 문서**: 허브(`hub/`)와 업로드(`upload/`)는 코드 전체가 있어 값까지 적었다. 생성 쪽(`pipeline/` 의 writer · checker · gen · daily · dub · sfx_sync)은 윤곽만 공개라 단계와 흐름만 적고, 모델 설정 · 지시문 · 이야기 규칙 · 기준 값은 뺐다.

| 그림 | 내용 |
|---|---|
| [01 시스템 구성도](diagrams/01-system.png) | 사람(폰) → 승인 허브(web · worker · hub.db) → 외부 서비스, 허브 ↔ 주고받는 파일 ↔ PC(연결 프로그램 · 하루 실행 · GPU 잠금 · ComfyUI · claude -p · TTS · 유행 수집), 저장 위치 |
| [02 ERD](diagrams/02-erd.png) | hub.db 13개 표, 키와 논리 관계(외래 키 선언 없음) |
| [03 제작 흐름](diagrams/03-pipeline.png) | 한 편이 만들어지는 단계, 검사와 다시 하기, 보류, 이어 하기 |
| [04 화면 흐름도](diagrams/04-screen-flow.png) | 허브 화면 H-00~H-08 과 오가는 버튼, 검수 흐름 |
| [05 상태 전이](diagrams/05-states.png) | 편 상태 11가지와 바뀌는 조건, 업로드 다시 시도, 인스타 · 틱톡 묶음 상태 |

## 프로세스와 배포

```
지금 (PC 한 대)
  ├ python -m hub.web      HUB_DEV=1 · uvicorn 127.0.0.1:8090
  ├ python -m hub.worker   30초마다 run_once (--once 는 시험용)
  └ python upload/pc_agent.py --local-dir hub_data   30초마다
pc_agent → pipeline/daily.py -n N   분리 실행(연결 프로그램이 꺼져도 계속)
  ├ ComfyUI 127.0.0.1:8188   장면 그림 · 컷 영상 · 업스케일 · 프레임 보간
  ├ claude -p              대본 · 검사 · 번역 · 효과음 시각 (JSON 스키마 응답)
  ├ TTS                    캐릭터 목소리, CPU
  └ ffmpeg                 합치기 · 더빙 · 긴 영상
```

**worker.run_once 순서**: ingest → 토큰 점검(하루 한 번, 09:00 KST 뒤) → stock.run_due(줄 대기 → 올릴 차례, 재고 부족 알림) → 업로드 작업 가져가서 처리 → 조회수 → 자막 · 댓글 → 인스타 → 틱톡 묶음 → 되먹임 내보내기 → 알림. cron 이나 스케줄러 라이브러리는 없고, 주기 작업은 kv 에 적은 시각으로 막는다.

**허브 접근**
- `/health` 와 `/pub/*` 만 공개, 나머지는 Cloudflare Access JWT(JWKS 로 확인). 로컬은 HUB_DEV=1 로 127.0.0.1 만 통과.
- CSRF 토큰 = hub_sid 쿠키의 HMAC. 편 상세의 판정 폼마다 한 번 쓰는 nonce 를 붙여, 같은 폼을 두 번 보내면 거절한다.
- HUB_FAKE_* 환경 변수로 가짜 업로더 · 가짜 인스타를 켠다. 토큰이 없으면 화면은 가짜로 돌고, 워커는 인증 필요(blocked_auth)로 처리한다.

**계획**: 허브를 GPU 없는 무료 등급 서버로 옮기고 Cloudflare Tunnel + Access 뒤에 둔다. PC 는 생성만 계속한다. 영상 품질이 안정될 때까지 미뤘다. `hub/deploy/` 의 systemd 서비스 둘, push-gate.sh, cloudflared 설정은 예시이고 설치 · 시험하지 않았다.

## PC ↔ 허브 파일

| 방향 | 파일 | 로컬 모드(지금) | 원격 모드(설계만, 시험 안 함) |
|---|---|---|---|
| 허브 → PC | `produce/request.json` {id(KST yyyymmdd-HHMMSS), n 1~20, cancel, created_at, who} | 연결 프로그램이 직접 읽음 | sftp 로 받음 |
| PC → 허브 | `incoming/pcstatus.json` (30초마다: 남은 램, Docker, ComfyUI, 진행 k/n · 편 · 단계, 로그 끝부분, 기다리는 이유) | `.part` 에 쓰고 os.replace | scp `.part` → ssh mv |
| PC → 허브 | `incoming/<id>.mp4` + `<id>.json` | 복사 뒤 이름 바꿈 | `upload/push.py`: mp4.part → json.part → mv mp4 → mv json |
| 허브 → PC | `feedback/performance.json` · `rejections.json` · `channel.json` | 허브 데이터 폴더에서 바로 읽음 | 30분마다 performance · rejections 만 sftp |
| 허브 → PC | `redo/<id>.json` (컷 다시 뽑기) | — | `upload/pull_redo.py` 를 손으로 실행 |

- ingest 는 mp4 짝이 있는 json 만 받고 `.part` 는 무시한다. 깨진 파일은 `incoming/_bad` 로 옮긴다.
- 메타 json: id, slug, title, summary, trend, sha256, bytes, duration, cast, created_at, shots, description, tags, paid_promotion, pinned_comment, captions{언어: SRT}, channel_hint.
- 원격 SSH 는 올리기 전용 키를 쓴다. 서버 authorized_keys 에 `restrict,command=push-gate.sh` 를 걸어 sftp-server 와 `incoming/<id>.(mp4|json).part` → 같은 이름 mv 만 허용한다.

## 허브 화면 (GET)

| 주소 | 화면 | 보이는 것 |
|---|---|---|
| `/` | 홈 | 검수 N편 시작(없으면 3편 만들기), 짧은 대기 목록, 올리는 중, 다음 공개, 확인할 것(토큰 · 실패 · 제작), PC 제작 #make(램 · ComfyUI · Docker · 기다리는 이유 · 진행 k/n · 편 · 단계 · 로그 끝), 최근 성과. 20초마다 새로고침 |
| `/review` | 검수 목록 | 대기 · 중복, 최신순. 체크해서 한꺼번에(최대 50편) 줄에 넣기 · 거절 |
| `/review/next?after=` | (이동) | 목록 순서대로 다음 대기 편 → `/item/{id}`, 없으면 `/review/done` |
| `/review/done` | 검수 끝 | 오늘 판정 수, 남은 N편 이어서, 3편 더 만들기 |
| `/item/{id}` | 편 상세 | 영상(720p 미리보기) · 원본, 제목 · 설명 · 태그 · 고정 댓글 고치기(입력이 멈추고 1.2초 뒤 임시 저장), 고정 값, 중복 · 비슷한 편 경고, 채널 · 시각, 인스타 체크, 컷 그림 목록, 진행 · 인스타 상태, 묶음 소속 |
| `/item/{id}/status.json` | JSON | 상태가 바뀌면 화면을 새로고침(app.js) |
| `/schedule?view=line\|week` | 일정 | 줄 보기: 채널마다 한 줄(줄 대기 · 올릴 차례 · 올리는 중 · 예약됨 · 인증 필요, KST 날짜별), 간격 규칙, 재고 부족. 주 보기: 7일 칸(빈 칸 · 채널 한도 · 전체 한도 · 간격 · 지난 칸) |
| `/archive?f=&q=&ch=&d1=&d2=` | 기록 | 목록 · 표, 걸러 보기(전체 · 올라감 · 실패 · 거절 · 다시 뽑기 · 묶음), 검색, 채널별 성과, 거절 사유 통계 |
| `/bundles` | 틱톡 묶음 | 올릴 묶음, 채널별 재료, 최근 올린 묶음 10개 |
| `/settings` | 설정 | 하루 한도 · 최소 간격, 채널 자동 선택 규칙, 채널 카드(토큰 상태 · 간격 · 기본 설명 · 태그 · 인스타 막힘 수), 토큰 다시 확인 |

옛 주소는 옮겨 준다: `/produce` → `/#make`, `/stock` → `/schedule`, `/calendar` → `/schedule?view=week`. 파일 주소는 `/media/{id}/preview.mp4|thumb.jpg|source.mp4`, `/media/{id}/cut/{no}.jpg`, `/bundle/{id}/bundle.mp4|thumb.jpg`. 공개 주소는 `/pub/{id}/{exp}/{sig}.mp4`(인스타가 가져갈 서명 링크, 2시간)와 `/health`.

## 허브 요청 (POST)

| 주소 · 동작 | 하는 일 |
|---|---|
| `/item/{id}` save · use_suggestion | 고친 값 저장. 틀리면 422 로 다시 보여 줌 |
| `/item/{id}` queue (줄에 넣기) | 대기 → 줄 대기(stock.add), 인스타 선택. 같은 sha 가 이미 올라갔으면 409. 검수 흐름이면 다음 편으로 |
| `/item/{id}` accept (올리기 · 바로 공개) | 대기 → 올릴 차례 + 업로드 작업(인스타 체크면 crossposts 도), stock.reschedule. 시각은 지금+30분 ~ 180일. 채널 하루 한도 · 전체 한도 · 같은 채널 간격에 걸리면 409 와 함께 고칠 시각 제안 |
| `/item/{id}` retry (다시 올리기) | 실패 · 인증 필요 → 올릴 차례, 업로드 작업 초기화 |
| `/item/{id}` reject (거절) | → 거절. 사유 칩(캐릭터 깨짐 · 장면 어색 · 재미없음 · 소리 · 제목 · 기타)과 메모를 rejections 에 |
| `/item/{id}/draft` | 임시 저장(nonce 없음), JSON 으로 답함 |
| `/item/{id}/redo` | 고른 컷 다시 뽑기: 대기 → 다시 뽑기, `redo/<id>.json`, 폴더는 archive/redo |
| `/item/{id}/ig` | 인스타 다시 시도(crosspost.retry) |
| `/undo/{id}` | 되돌리기: 거절 · 다시 뽑기 · 줄 대기 → 대기, 검수 목록으로 |
| `/review/bulk` | 최대 50편 줄에 넣기(채널 자동, 비슷한 편 건너뜀) 또는 거절(사유 없음) |
| `/produce` | n편 만들기 요청(request.json) 또는 cancel. PC 가 일하는 중이면(2분 안의 상태가 실행 중) 거절 |
| `/stock` | rule(3 · 6 · 12 · 24시간 + 시작 시각, 시각 격자 다시 매김) · up · down · out(줄 대기 → 대기) |
| `/archive/{id}` | restore(→ 대기) · delete_original(두 번 묻고 표시만) |
| `/bundles` | posted · dismissed · build(지금 묶기) |
| `/settings` | global · channel · auto_rules · ig_unblock · check_tokens(웹 프로세스 안에서 바로 실행) |

채널 자동 선택(한꺼번에 줄에 넣기, 편 상세 기본값): 저장된 채널 → 설정 규칙 → 출연 캐릭터 이름 → 마지막에 쓴 채널 → 첫 채널.

## 상태 전이 (items.state)

상태 11가지: pending 대기 · queued 줄 대기 · approved 올릴 차례 · uploading 올리는 중 · scheduled 예약됨 · uploaded 올라감 · failed 실패 · blocked_auth 인증 필요 · rejected 거절 · duplicate 중복 · redo 다시 뽑기. 고칠 수 있는 상태는 pending · failed · blocked_auth.

| 전 | 후 | 누가 | 조건 |
|---|---|---|---|
| (새로) | pending | worker ingest | mp4 짝이 있는 json, 맞는 id, sha256 일치. dHash 거리 10 이하는 near_dup_of 표시만 |
| (새로) | duplicate | ingest | sha256 이 items 나 uploads 에 이미 있음 |
| pending | queued | 줄에 넣기 · 한꺼번에 줄에 넣기 | 채널 정해짐, 비슷한 편 확인(한꺼번에는 건너뜀), uploads 에 sha 없음 |
| queued | pending | 되돌리기 · 일정에서 빼기 | 인스타 예약도 취소 |
| queued | approved + 업로드 작업 | worker stock.release_due | 공개 3시간 전. 칸이 없거나 30분 안이면 시각 격자를 다시 매긴 뒤 |
| queued | duplicate | release_due | 그 사이 같은 sha 가 올라감 |
| pending | approved + 업로드 작업 | 올리기 · 바로 공개 | 한도 · 간격 통과, 중복 아님 |
| failed · blocked_auth | approved | 다시 올리기 | 업로드 작업 초기화 |
| approved | uploading | worker claim | 다음 시도 시각이 지남, 잠금 없음, 쿼터 멈춤 · 채널 멈춤 아님 |
| uploading | uploading | claim(이어받기) | 잠금이 10분 넘음(워커가 죽었던 경우) |
| uploading | scheduled | finish_ok | 공개 시각 있음: 비공개 + publishAt |
| uploading | uploaded | finish_ok | 바로 공개 |
| uploading | approved | finish_err 일시 오류 | 6번째 전까지 30초 → 2분 → 10분 → 1시간 → 6시간 뒤 |
| uploading | approved | 쿼터 · 업로드 한도 | 쿼터: 모든 채널을 태평양 자정 + 10분까지 멈춤. 업로드 한도: 그 채널만 |
| uploading | failed | finish_err | 6번째 일시 오류, 잘못된 요청 |
| uploading | blocked_auth | process · finish_err | 토큰 없음(엄격 모드), 인증 오류 → 채널 status dead |
| blocked_auth | approved | 토큰 점검 | 토큰 새로 고침 성공(매일 09:00 KST 뒤, 설정 버튼) |
| pending · duplicate · failed · blocked_auth | rejected | 거절 | failed · blocked_auth 는 업로드 작업을 지움 |
| pending · duplicate | rejected | 한꺼번에 거절 | 사유 없음 |
| pending | redo | 컷 다시 뽑기 | 컷 하나 이상 |
| rejected · redo | pending | 되돌리기 · 기록에서 복원 | 폴더 되돌림, 거절 기록 지움 |

- 업로드를 시작할 때 공개까지 5분이 안 남았으면 공개 시각을 지금 + 15분으로 미루고 audit 에 publish_at_pushed 를 남긴다.
- 다시 시도할 때는 채널 업로드 목록에서 표시 `ps:` + sha1(id) 앞 8자를 먼저 찾아 두 번 올리지 않는다.
- 끝 상태는 uploaded 와 scheduled. 유튜브가 공개해도 scheduled → uploaded 로 바꾸는 코드는 없고, 지난 예약은 일정 줄에서만 빠진다. 올릴 차례(approved)를 되돌리거나 취소하는 화면도 없다.
- 폴더는 `pending/<id>` → `archive/uploaded|rejected|redo` 로 옮기고, 복원하면 다시 `pending/` 으로. delete_original 은 표시(original_deleted=1)만 한다.

**다른 상태**
- crossposts.state(인스타): waiting(줄에 넣기 · 올리기 때 체크) → ready(유튜브 업로드 끝, 다음 시도 = 공개 시각) → processing(서명 링크로 컨테이너) → done(FINISHED 확인 뒤 게시). 인증 오류는 blocked_auth(설정 '인스타 다시 시작' → ready), 잘못된 요청 · 4번째 실패는 failed('인스타 다시 시도' → ready). 컨테이너 ERROR · EXPIRED · 30분 넘김은 일시 오류로 보고, 요청 제한은 6시간 뒤, 그 밖은 60초 → 5분 → 30분 → 2시간 뒤 다시. 원본이 지워졌으면 failed. 줄에서 빠지면 waiting · ready → cancelled, 다시 넣으면 waiting.
- bundles.state(틱톡): 묶이지 않은 올라간 편이 62초 이상 모이면 최대 4편으로 ready(0.3초 겹쳐 넘기기, 1080x1920 30fps, 캡션) → posted(올렸음) · dismissed(버리기: 파일을 지우고 편을 풀어 줌). 만들기에 실패하면 1시간 멈춤(kv bundle_paused_until).
- channels.status: unknown → ok · dead. items.captions_state · comment_state: 비어 있음 → done · no_scope · failed. video_stats.status(편 · 24h/72h): ok · no_scope · error · missing, 30일 지나면 포기.

## 데이터 모델 (hub.db)

허브 데이터 폴더의 `hub.db`. SQLite WAL · busy_timeout 15초 · 쓰기는 BEGIN IMMEDIATE 로, web 과 worker 가 같이 쓴다. 스키마는 `hub/db.py` 한 곳에 있고 뒤에 더한 열은 ALTER 로 붙인다. 외래 키는 선언하지 않았다(foreign_keys=ON 이지만 걸린 제약 없음). 관계는 코드에서만 지킨다.

| 표 | 내용 | 키 | 쓰는 곳 |
|---|---|---|---|
| items | 편 한 개: 제목 · 설명 · 태그 · 채널 · 공개 방식 · 시각 · state · sha256 · dHash · 길이 · 크기 · 출연 · 폴더 · 중복 표시 · 컷 · 다시 뽑기 · 줄 순서 · 유료 광고 · 고정 댓글 · 자막 | PK id, 인덱스 state · sha256 | ingest, web, stock, worker, engage |
| upload_jobs | 업로드 작업: 시도 수 · 다음 시도 · 이어 올리기 주소 · 보낸 바이트 · 잠금 | PK id, UNIQUE item_id | web, stock, worker |
| uploads | 이미 올라간 sha256 목록(지우지 않음) | UNIQUE sha256 | worker |
| channels | 채널: 토큰 파일 · 상태 · 멈춤 · 하루 한도 · 기본 설명 · 태그 · 분류 · 기본 시각 · 간격 · 시작 시각 | PK id | db(hub_config.json 에서 채움), web, stock, worker |
| token_checks | 토큰 점검 기록 | 없음 | worker |
| audit | 누가 · 언제 · 무엇을 | 없음 | db.audit(web · worker · stock · crosspost · engage · ingest · produce · bundle) |
| nonces | 판정 폼에 한 번 쓰는 값 | PK nonce | auth |
| kv | 설정 · 주기 작업 시각 | PK key | db, worker, stats, web, stock, bundle, alerts |
| rejections | 거절 사유 · 메모 | PK id, 인덱스 at | feedback |
| video_stats | 24h · 72h 조회 · 좋아요 · 댓글 | PK (item_id, stage) | stats |
| crossposts | 인스타 게시: 상태 · 시도 · 컨테이너 · 원격 id | PK (item_id, platform) | crosspost |
| bundles | 틱톡 묶음: 편 목록 · 길이 · 캡션 · 상태 | PK id | bundle |
| bundle_items | 편 → 묶음(한 편은 한 묶음에만) | PK item_id | bundle |

- 관계: channels 1 — N items · upload_jobs · uploads · crossposts · bundles · token_checks. items 하나에 upload_jobs · uploads · bundle_items 는 0~1, rejections · audit · nonces 는 여럿, video_stats 는 0~2, crossposts 는 플랫폼마다 0~1. items.dup_of · near_dup_of 는 items.id 를 가리킨다. bundles.items_json 은 bundle_items 와 같은 목록을 한 번 더 들고 있다.
- kv 키: global_daily_cap · min_gap_hours · repeat_warn_pct(처음 채움), quota_paused_until · token_check_day · feedback_export_at(worker), audience_day(stats), auto_channel_rules(web), stock_used_<ch> · stock_low_<ch>(stock), bundle_paused_until(bundle), pc_offline_alert_day · weekly_report_week · subs_week_<ch>(alerts).
- 선언만 있고 쓰는 코드가 없는 열: items.edited_json, channels.token_issued_at.
- 허브 데이터 폴더: incoming, pending/<id>(source.mp4 · meta.json · 미리보기 · 썸네일), archive/{uploaded, rejected, redo}, redo, feedback, bundles, produce.

## 제작 흐름 (pipeline/daily.py, 윤곽)

| # | 단계 | 하는 일 | 검사 · 다시 하기 |
|---|---|---|---|
| 0 | 준비 | GPU 잠금, ComfyUI 가 떠 있는지 확인하고 없으면 켬 | — |
| 1 | 편 고르기 | 오늘 못 끝낸 편이 있으면 이어서, 아니면 유행 수집(YouTube Data API) → 대본 | 대본이 안 나오면 멈춤 |
| 2 | 대본 | 언어 모델(claude -p)이 JSON 스키마로 대본 · 장면 설계를 씀, 지난 편 기록 · 조회수 · 거절 사유 참고 | 규칙 검사에 떨어지면 사유를 붙여 다시, 비평 뒤 고쳐 씀 |
| 3 | 장면 그림 | 이미지 편집 모델에 캐릭터 기준 그림 · 장소 배경을 참고로 넣음, 클로즈업은 업스케일 | 시간 한도 |
| 4 | 그림 검사 | 언어 모델 비전이 모아 본 그림을 판정 | 떨어진 그림만 다시, 끝까지 떨어지면 영상 전에 보류 |
| 5 | 글 인코딩 | 영상용 글 인코딩, 말하는 컷은 대사 음성을 먼저 만듦 | 시간 한도 |
| 6 | 컷 영상 | 영상 모델(Wan 2.2 I2V, 양자화), 말하는 컷은 대사 음성을 넣는 입 모양 영상 모델 | 시간 한도, 그림 서버 다시 켜기, 램 감시 |
| 7 | 컷 검사 | 컷마다 프레임 묶음을 판정 | 떨어진 컷만 다시, 심각하면 보류 |
| 8 | 마무리 | 업스케일 → 1080x1920 → 프레임 보간 | 시간 한도 |
| 9 | 효과음 시각 | 컷 프레임을 보고 효과음 시각을 정함 | 실패하면 대본의 시각 그대로 |
| 10 | 합치기 | `build.py`(ffmpeg): 1080x1920 30fps, 자막, 효과음, 음악, 대사가 길면 최대 1.35배까지 빠르게, loudnorm −14 LUFS / −1.5 dBTP, 구독 끝 카드 | — |
| 11 | 최종 검토 | 이야기 · 도입을 평가 | 낮으면 고칠 컷만 다시 → 다시 합치기, 그래도 낮으면 보류 |
| 12 | 더빙 | 좋은 편마다 대사를 언어별로 현지화하고 같은 목소리로 소리 트랙(유튜브 Studio 에 손으로 추가) | — |
| 13 | N편 끝 | `longform.py`: 쇼츠가 충분히 모이면 가로 1920x1080 모음집 → 알림 | — |

- 단계마다 시간 한도와 다시 시도가 있고, 시간을 넘기거나 램이 모자라면 ComfyUI 를 다시 켠다. 한 번 실행 안에서 못 끝낸 편은 다시 하지 않고 새 편으로 넘어간다.
- 단계를 끝낼 때마다 상태 파일(진행 k/n · 편 · 단계, 편마다 검사 결과 · 완료 · 보류 표시)을 남겨 끊긴 곳에서 이어 돈다. 연결 프로그램은 진행 파일을 읽어 허브에 보고한다.
- 보류된 편은 허브로 보내지 않는다.
- 다음 방식(LTX 2.5 두 단계 영상, 컷 길이를 대사에 맞춤)은 별도 시험 실행기에서 시험 중이고 허브와는 아직 이어지지 않았다([ADR 0010](adr/0010.md)). 시험 실행기는 공개판에 없다.

## 제작 요청에서 공개까지

1. 요청: POST /produce n. PC 가 일하는 중이면 거절하고, 아니면 `produce/request.json` 을 원자적으로 쓴다.
2. 연결 프로그램이 30초마다 읽는다. 새 id 면 Docker/WSL(com.docker.backend.exe · vmmem · vmmemwsl)이 돌거나 남은 램이 12GB 미만일 때 기다리는 이유만 보고하고, 아니면 daily.py -n N 을 분리 실행한다.
3. 매 회 pcstatus.json 을 보내고, 홈 #make 가 20초마다 새로고침해 보여 준다.
4. daily.py 가 편을 만든다.
5. 실행 중과 끝날 때 끝난 편을 찾아 push.py(로컬 · 원격 둘 다)로 보낸다.
6. ingest: id · sha 확인 → `pending/<id>/` 로 옮김 → 720p 미리보기 · 썸네일 · dHash → pending 또는 duplicate, ntfy "대기 N건".
7. 검수: 편 상세에서 고치고 올리기(시각) → 올릴 차례 + 업로드 작업. 또는 줄에 넣기 → 채널 격자(3 · 6 · 12 · 24시간 간격)에 시각 → 공개 3시간 전에 올릴 차례.
8. 업로드: 가져감 → 올리는 중 → 토큰 새로 고침 → (다시 시도면 표시부터 찾음) → videos.insert 이어 올리기(8MB 조각). 예약은 비공개 + publishAt, 바로 공개는 public. containsSyntheticMedia 는 채널 설정, selfDeclaredMadeForKids 는 false, hasPaidProductPlacement 는 편 값.
9. finish_ok: 폴더 archive/uploaded, scheduled · uploaded + uploads 한 줄, 인스타는 공개 시각에 ready, ntfy. engage 가 자막 SRT 를 올린다(captions.insert).
10. 유튜브가 publishAt 에 공개한다. 허브 상태는 scheduled 그대로.
11. 공개 뒤 engage 가 고정 댓글 글을 올리고(commentThreads.insert) ntfy "앱에서 고정"을 보내면 사람이 앱에서 고정한다. crosspost 는 서명 링크로 인스타 컨테이너를 만들고 60초마다 확인한 뒤 게시한다.
12. 올라간 편이 62초 이상 모이면 틱톡 묶음 + 캡션 + ntfy. 사람이 /bundles 에서 받아 틱톡 앱에 올리고 '올렸음'을 누른다.
13. N편을 다 하면 모음집 + ntfy, 연결 프로그램이 last_result 를 적는다.

멈추기는 POST /produce cancel → request.json cancel=true → 연결 프로그램이 daily 프로세스 묶음을 taskkill /T 로 끄고 ComfyUI /interrupt 를 부른다.

## 되먹임

| 신호 | 모으는 곳 | 저장 | 내보내기(worker) | PC 까지 | 쓰는 곳 |
|---|---|---|---|---|---|
| 조회 · 좋아요 · 댓글 | 공개 24h · 72h 뒤 stats(videos.list 50개씩) | video_stats | feedback/performance.json, 30분마다 | 원격: 30분마다 sftp. 로컬: 그 자리에서 | 대본: 잘된 편 · 안된 편 참고 |
| 거절 사유 · 메모 | 편 상세 거절 | rejections | feedback/rejections.json | 같음 | 대본: 최근 거절 사유 참고 |
| 구독자 · 비구독자(28일) | 하루 한 번 Analytics API | — | feedback/channel.json | 로컬만(원격은 안 가져옴) | build.py 구독 끝 카드 |
| 컷 다시 뽑기 | /item/{id}/redo | items.redo_json · redo/<id>.json | — | pull_redo.py 를 손으로 | 아직 읽는 곳 없음 |
| 주간 요약 | 월요일 09:00 KST 뒤 alerts | kv | ntfy | 폰 | 사람 |

## 주기 작업

모두 worker 루프 안에서 kv 시각으로 막는다.

- 토큰 점검: 하루 한 번 09:00 KST 뒤(설정 버튼은 웹 프로세스에서 바로)
- 줄 대기 풀기: 매 회, 공개 3시간 전
- 조회수: 공개 24h · 72h 뒤
- 자막 · 고정 댓글: 업로드 뒤 · 공개 뒤
- 인스타: 공개 시각부터
- 틱톡 묶음: 62초 이상 모이면
- 되먹임 내보내기: 30분마다, channel.json 은 하루 한 번
- 시청자 데이터 · 재고 부족 알림 · PC 끊김 알림: 하루 한 번
- 주간 보고: 월요일 09:00 KST 뒤

## 외부 서비스

| 서비스 | 코드 | 호출 | 상태 |
|---|---|---|---|
| YouTube Data API v3 (OAuth) | hub/uploader.py | videos.insert 이어 올리기(8MB 조각), channels.list · playlistItems.list(표시 찾기), videos.list(통계), commentThreads.insert, captions.insert | 작성만, 실제 호출 안 함(가짜로 대체) |
| YouTube Analytics API v2 | hub/uploader.py · stats.py | reports.query 28일 구독 여부 | 작성만 |
| OAuth 범위 | — | youtube.upload · youtube.readonly · youtube.force-ssl · yt-analytics.readonly | 토큰은 upload/yt_upload_test.py auth 로 만듦 |
| YouTube Data API (API 키) | research/ | 유행 수집: 검색, 쿼터 기록 | PC 에서 하루 실행이 부름 |
| Instagram Graph API (Instagram 로그인) | hub/instagram.py · crosspost.py | graph.instagram.com v27.0 REELS 컨테이너(video_url = 허브 서명 링크, is_ai_generated) → 상태 확인 → 게시, 토큰은 7일마다 새로 고침 | 작성, 실제 토큰 없음(가짜로 대체) |
| TikTok | hub/bundle.py | 없음 | 심사를 안 받은 앱은 비공개 게시만 돼서 묶음 영상 + 캡션만 만들고 사람이 올림 |
| ntfy | hub/notify.py | HUB_NTFY_SERVER(기본 ntfy.sh)/토픽 POST | 토픽은 환경 변수에서만 |
| Cloudflare Access | hub/auth.py | JWKS 로 JWT 확인 | 코드만, 터널은 예시 설정 |
| 사람 손 | — | 유튜브 앱에서 댓글 고정, Studio 에 더빙 트랙 추가, 틱톡 묶음 올리기 | — |

채널(`hub/hub_config.json`): ch1 동물(영어, 19:00, AI 영상 표시, 인스타 · 틱톡 묶음 켬), ch2 클립(한국어, 21:00, AI 아님, 인스타 · 틱톡 없음, PC 제작 흐름 없음).

## 알려진 틈

1. 컷 다시 뽑기 고리가 이어지지 않았다. 허브는 `redo/<id>.json` 을 쓰지만 pull_redo.py 는 손으로만 돌고, PC 에서 그 파일을 읽는 곳이 아직 없다.
2. 원격 모드는 channel.json 을 가져오지 않아서 구독 끝 카드는 로컬에서만 데이터가 있다.
3. 원격 받는 폴더가 다르다. push.py 와 push-gate 가 쓰는 받는 폴더와 예시 서비스의 데이터 폴더 아래 `incoming` 이 같은 곳이 아니어서, 서버에 설치할 때 맞춰야 한다.
4. scheduled 가 uploaded 로 바뀌지 않는다.
5. ADR 0004 는 유행 수집과 긴 영상을 서버에 두지만, 지금은 PC 의 하루 실행이 돌린다.
6. 안 쓰는 열: items.edited_json, channels.token_issued_at.
