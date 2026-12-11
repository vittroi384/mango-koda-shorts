<p align="center"><img src="docs/images/logo.png" width="360" alt="Mango & Koda 로고"></p>

# Mango & Koda — AI 반려동물 쇼츠 자동 제작·승인·업로드 파이프라인

![Python](https://img.shields.io/badge/Python-3.11-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-hub-009688?logo=fastapi&logoColor=white)
![SQLite](https://img.shields.io/badge/SQLite-WAL-003B57?logo=sqlite&logoColor=white)
![ComfyUI](https://img.shields.io/badge/ComfyUI-local%20GPU%208GB-6E40C9)
![YouTube API](https://img.shields.io/badge/YouTube-Data%20%2B%20Analytics%20API-FF0000?logo=youtube&logoColor=white)
![ffmpeg](https://img.shields.io/badge/ffmpeg-audio%20%2F%20video-007808?logo=ffmpeg&logoColor=white)
![pytest](https://img.shields.io/badge/tests-99%20passed-0A9EDC?logo=pytest&logoColor=white)

고양이 Mango 와 허스키 Koda 가 나오는 영어 코미디 쇼츠를 **대본 → 장면 그림 → 대사 음성 → 영상 → 검사 → 합치기 → 승인 → 예약 업로드**까지 자동으로 만드는 파이프라인입니다.
영상 생성은 그래픽카드가 있는 PC(로컬 ComfyUI, 8GB), 승인·예약 업로드·분석은 서버(승인 허브)에서 나눠 맡습니다.

> **상태**: 파이프라인 전체 구현 완료, 영상 품질 검증 단계. 무인 실행으로 한 편(약 40초)을 60~80분에 끝까지 만듭니다. 승인 허브는 로컬 운영 중이며 서버 배포 전입니다.

> **공개판 안내**: 이 저장소는 비공개 작업 저장소에서 내보낸 공개판입니다.
> 승인 허브·업로드·합치기·API 수집 코드는 그대로 실었고, 생성 핵심(대본·검사 지시문, 이야기 규칙, 그림·영상 그래프 설정, 캐릭터 설정, 대본)은 뺐습니다.
> `pipeline/` 의 `writer.py`·`checker.py`·`gen.py`·`daily.py`·`dub.py`·`sfx_sync.py` 는 함수 윤곽만 있어 그대로는 실행되지 않습니다.
> 라이선스를 두지 않았습니다. 코드와 그림의 재사용·재배포는 허용하지 않습니다.

---

## 결과물

| 미리보기(첫 9초) | 한 편의 컷 14장 |
|---|---|
| ![미리보기](docs/images/preview.gif) | ![한 편의 컷 14장](docs/images/episode_frames.jpg) |

*12-11 새벽 자동 실행으로 만든 편 "The Squeak"(14컷, 약 44초). 사람이 컷을 고르거나 손본 곳이 없습니다. 대사 음성을 먼저 만들고 그 소리에 맞춰 영상을 뽑아 입 모양을 맞췄습니다.*

<img src="docs/images/reference.jpg" width="240" alt="기준 그림">

*편마다 처음 그리는 기준 그림. 뒤 컷의 그림은 이 그림을 참고로 넣어 캐릭터와 방을 유지합니다.*

| 홈(PC): 검수 대기·제작·다음 공개 | 재고 줄(폰) | 승인 화면(폰) |
|---|---|---|
| ![홈](docs/images/hub_produce_wide.jpg) | ![재고 줄](docs/images/hub_stock.jpg) | ![승인 화면](docs/images/hub_item_bar.jpg) |

*최근 편 5개를 넣어 띄운 시험 허브(가짜 업로더). 폰에서는 아래 탭, PC 에서는 왼쪽 메뉴로 바뀝니다.*

## 아키텍처

![시스템 구성도](docs/diagrams/01-system.png)

- **PC** — 연결 프로그램(`upload/pc_agent.py`)이 30초마다 허브의 제작 요청을 읽고 하루 실행(`pipeline/daily.py -n N`)을 켭니다. 대본 → 장면 그림 → 그림 검사 → 컷 영상 → 컷 검사 → 마무리 → 합치기 → 최종 검토 → 더빙까지 한 편씩 만들고, 끝난 편을 허브로 보냅니다.
- **승인 허브** — web(FastAPI 화면)과 worker(30초 루프)가 SQLite(WAL) 하나를 같이 씁니다. 받은 편은 사람이 폰에서 검수하고, 워커가 예약 업로드 · 자막 · 고정 댓글 · 조회수 · 인스타 릴스 · 틱톡 묶음을 처리합니다.
- **둘 사이** — 파일만 주고받습니다(제작 요청, PC 상태, 완성본, 되먹임). 허브는 PC 를 직접 부르지 않습니다.

| 문서 | 내용 |
|---|---|
| [구조 설명](docs/architecture.md) | 프로세스 · 배포, PC↔허브 파일, 화면 · 요청 목록, 상태 전이, 데이터 모델, 제작 단계, 되먹임, 외부 서비스, 알려진 틈 |
| [ERD](docs/diagrams/02-erd.png) | hub.db 13개 표와 관계 |
| [제작 흐름](docs/diagrams/03-pipeline.png) | 한 편이 만들어지는 단계, 검사 · 다시 하기 · 보류 · 이어 하기 |
| [화면 흐름도](docs/diagrams/04-screen-flow.png) | 허브 화면 H-00~H-08 과 버튼 |
| [상태 전이](docs/diagrams/05-states.png) | 편 상태 11가지, 업로드 다시 시도, 인스타 · 틱톡 상태 |

## 흐름도

```mermaid
sequenceDiagram
  actor U as 사람(폰)
  participant H as 승인 허브(web · worker)
  participant A as PC 연결 프로그램
  participant D as 하루 실행(PC)
  participant Y as YouTube
  participant I as Instagram
  U->>H: N편 만들기(POST /produce)
  H-->>A: produce/request.json
  A->>D: daily.py -n N (남은 램 12GB 이상, Docker 꺼짐)
  loop 30초마다
    A-->>H: pcstatus.json(진행 k/n · 단계)
  end
  D->>D: 대본 → 그림 → 검사 → 영상 → 검사 → 합치기 → 최종 검토
  D->>A: 완성 영상 mp4 + 메타 json
  A->>H: push.py(.part 로 보내고 이름 바꾸기)
  H->>H: ingest(sha256 · 미리보기 · dHash) → 대기
  H-->>U: ntfy "대기 N건"
  U->>H: 검수(올리기 / 줄에 넣기 / 거절 / 컷 다시 뽑기)
  H->>Y: videos.insert(예약: 비공개 + publishAt)
  Y-->>Y: 공개 시각에 공개
  H->>Y: 자막 · 고정 댓글 글
  H->>I: 공개 뒤 릴스(서명 링크)
  H-->>U: 틱톡 묶음 준비(사람이 올림)
  H-->>D: feedback/*.json(조회수 · 거절 사유) → 다음 대본
```

## 주요 특징

- **무인 실행 우선 설계** — 단계마다 시간 한도와 다시 시도, 그림 서버가 답이 없으면 프로세스 재시작, 한 편이 실패해도 다음 편으로 진행. 단계마다 상태를 파일에 남겨 끊긴 곳에서 이어 돕니다(임시 파일에 쓰고 바꿔치기).
- **LLM 출력 검증 루프** — 대본은 JSON 스키마로 형식을 강제하고, 규칙 검사에 떨어지면 사유를 붙여 다시 씁니다. 검사 호출이 실패하면 통과로 넘기지 않고 다시 묻습니다.
- **자동 품질 검사와 부분 재생성** — 장면 그림과 컷 영상(프레임 묶음)을 비전 모델로 판정하고, 떨어진 것만 지시문과 시드를 바꿔 다시 만듭니다.
- **8GB 그래픽카드에서 대형 영상 모델** — 양자화 모델을 쓰고, 글 인코딩과 영상 생성을 나눠 램에 모델이 하나만 올라가게 했습니다.
- **대사에 맞춘 입 모양** — 대사 음성을 먼저 만들고 말하는 컷은 그 소리를 영상 모델에 넣어 뽑습니다. 대사를 컷 길이에 맞춰 줄이지 않고, 대사가 길면 컷을 늘립니다.
- **점수 대신 맞대결 평가** — 두 판을 나란히 놓고 평가자 넷(편집, 시청자, 애니메이터, 작가)이 항목별로 나은 쪽을 고릅니다. 좌우를 바꿔 두 번 물어 두 번 다 같은 답일 때만 승으로 칩니다.
- **호출 비용 절감** — 검사 호출마다 붙던 기본 문맥 약 9만 토큰을 옵션으로 걷어내 약 1,700 토큰으로 줄였습니다.
- **승인 후 업로드** — 폰에서 확인·수정·수락, 재고 줄로 예약, 공개 3시간 전에 업로드해 간격을 바꿔도 API 호출이 없습니다.
- **수익화 규정 대응** — AI 합성 표시, 아동용 아님 표시, 유료 광고 포함 표시, 지난 편과의 겹침 검사.

## 무인 실행 결과 (2026-12-10)

| 항목 | 값 |
|---|---|
| 손대지 않고 끝까지 만든 편 | 4편 중 4편 |
| 한 편 제작 시간 | 58~77분 (컷 영상 47~57분) |
| 컷당 영상 생성 | 3~4분 |
| 램 부족으로 꺼졌다가 이어 돈 횟수 | 4번 (상태 파일에서 자동으로 이어 감) |
| 규칙을 처음부터 넣은 편의 컷 다시 뽑기 | 13컷 중 0컷 |

같은 날 규칙을 여러 개 더 넣은 2차 판을 만들어 1차와 맞대결했습니다. 판정 12개 중 1차 8, 2차 3, 갈림 1 로, 규칙을 늘린다고 나아지지 않는다는 것을 확인했습니다([0013](docs/adr/0013.md), [0008](docs/adr/0008.md)).

## 결정 기록

무엇을 왜 그렇게 정했는지는 [docs/adr](docs/adr/README.md) 에 결정 하나당 파일 하나로 적었습니다. 채택한 것과 해 보고 접은 것을 모두 담았습니다.

| 번호 | 결정 |
|---|---|
| [0004](docs/adr/0004.md) | 생성은 PC, 서버는 승인·업로드만 |
| [0007](docs/adr/0007.md) | 무인 실행에서는 실패하지 않는 것이 품질보다 먼저 |
| [0008](docs/adr/0008.md) | 실험은 한 번에 하나만, 기본값은 비교본을 보고 정함 |
| [0010](docs/adr/0010.md) | 영상 모델을 Wan 2.2 에서 LTX 2.5 방식으로 |
| [0013](docs/adr/0013.md) | 품질 평가는 점수 대신 맞대결로 |
| [0016](docs/adr/0016.md) | 해 보고 접은 것들 |

## 폴더 구성

| 폴더 | 내용 | 공개 범위 |
|---|---|---|
| `hub/` | 승인 허브: 웹(FastAPI + Jinja2), 워커(예약 업로드·통계·댓글), SQLite, 테스트 99개 | 전체 |
| `upload/` | PC 연결 프로그램, 완성본 보내기, OAuth 시험 | 전체 |
| `pipeline/` | 합치기(`build.py`), 목소리(`tts.py`), 모음집(`longform.py`), 지표 계산 | 전체 |
| `pipeline/` | 대본·검사·생성·하루 실행(`writer`, `checker`, `gen`, `daily`, `dub`, `sfx_sync`) | 윤곽만 |
| `research/` | YouTube Data API 수집(쿼터 기록 포함) | 일부 |
| `docs/` | 구조 설명(`architecture.md`), 구조 그림 5장(`diagrams/`) | 생성 쪽은 단계만 |
| `docs/adr/` | 결정 기록 16개 | 규칙 값은 뺌 |

## 보안·운영

| 항목 | 적용 내용 |
|---|---|
| 접근 제어 | 허브는 127.0.0.1 에만 바인딩, 외부는 터널 + 접근 제어(JWT 검증 `hub/auth.py`), CSRF·1회용 nonce 로 중복 제출 차단 |
| 비밀 관리 | OAuth 토큰·키는 프로젝트 밖 별도 폴더에 두고 코드·저장소에 넣지 않음 |
| PC↔서버 | 업로드 전용 SSH 키 + 문지기 스크립트(`hub/deploy/push-gate.sh`)로 받는 폴더 쓰기와 이름 바꾸기만 허용, `.part` 로 보내고 이름을 바꿔 반쯤 쓴 파일을 읽지 않음 |
| 입력 검증 | 제작 요청의 형태·개수·이름 형식을 PC 쪽에서 다시 검사, 허브로 들어오는 메타 파일 형식 검사 |
| 쿼터 | 업로드·통계·자막·댓글 호출을 묶음·주기 단위로 관리, 쿼터 초과 시 태평양 자정 뒤 재시도 |
| 알림 | 새 영상 도착, 업로드 완료, 재고 부족, PC 꺼짐, 주간 성과 |
| 비용 | 대본·검사·번역은 구독형 CLI, 생성은 로컬 GPU, 서버는 무료 등급 |

## 기술 스택

| 영역 | 선택 | 이유 |
|---|---|---|
| 장면 그림 | 이미지 편집 모델(참고 그림 여러 장) | 기준 그림을 참고로 넣어 캐릭터·방 일관성 유지 |
| 영상 | 본편 Wan 2.2 I2V(양자화) → 시험 채택 LTX 2.5 | 컷당 약 8분에서 3~4분으로, 대사 음성을 넣어 입 모양까지 |
| 대본·검사·번역 | Claude CLI + JSON 스키마 | 구조화 출력, 규칙 검사 재시도, 추가 비용 없음 |
| 목소리 | 본편 Chatterbox → 시험 중 Qwen3-TTS | 글로 목소리를 설계하고 줄마다 말투 지시를 붙임, CPU 로 줄당 7~30초 |
| 허브 | FastAPI + Jinja2 + SQLite(WAL), 워커 프로세스 분리 | 단일 서버로 충분, 웹과 워커가 같은 DB 를 안전하게 공유 |
| 소리·영상 처리 | ffmpeg, numpy | 음량 한도, 자막, 모음집 합치기 |

## 허브 테스트 실행

```powershell
python -m venv .venv
.venv\Scripts\pip install -r hub\requirements.txt pytest
.venv\Scripts\python -m pytest hub\tests -q     # 99 passed
```
