# 약 봉투 · 영양제 복약 관리 텔레그램 봇

한국 약국 약 봉투 사진 한 장을 보내면
- **PaddleOCR**로 성분/복용법을 읽고
- **식약처 공공 API**와 **GPT-4o-mini**로 성분 특성을 정리하고
- **텔레그램**에서 복약·식사 시간 알람, 부작용 체크인, 처방 이력까지 챙겨주는 개인용 봇.

영양제(건강기능식품)도 같은 흐름으로 등록 가능:
- `/supplement` → 다음에 보내는 사진을 영양제 라벨로 처리
- `/supplement add 비타민D` → 성분명만으로 즉시 등록
- 영양제는 종료일/재처방 알림 없이 "지속 섭취"로 관리 (기본 90일 윈도우 후 재등록)
- 식약처 API에 영양제 데이터는 없으므로 LLM 일반 지식만 사용 (신뢰도 더 낮음, 면책 고지 강화)

> ⚠️ 이 봇이 주는 정보는 참고용입니다. 실제 복약 판단은 반드시 약사·의사와 상담하세요.

---

## 구성 요소

| 영역 | 사용 기술 |
|---|---|
| **OCR** | PaddleOCR (로컬 실행, 이미지 원본 외부 전송 없음) |
| **LLM** | OpenAI GPT-4o-mini — OCR 텍스트 구조화 + 성분 요약 |
| **공공 API** | data.go.kr 식약처 의약품 허가정보 / DUR. `source` 필드로 신뢰도 표시 (📘 공공 / 🤖 LLM) |
| **스케줄러** | APScheduler (AsyncIO). 복약/식사/잔여분/주간 리포트 잡, DB 기반 재기동 복구 |
| **DB** | SQLite + SQLAlchemy 2.x |
| **봇** | python-telegram-bot v21. `/` 입력 시 커맨드 자동 노출 (`setMyCommands`) |

## 저장소 구조

```
src/
├── main.py              # 진입점
├── config.py            # .env 로딩
├── commands.py          # 텔레그램 커맨드 정의
├── disclaimer.py        # 면책 고지 텍스트
├── bot/                 # python-telegram-bot 앱·핸들러·메시지 템플릿
├── ocr/                 # PaddleOCR 래퍼
├── agents/              # LLM 기반 OCR 파싱 / 성분 정리 에이전트
├── publicapi/           # 식약처(MFDS) 공공 API 클라이언트
├── scheduler/           # APScheduler 잡 정의 / 레지스트리
└── db/                  # SQLAlchemy 모델 / 세션
tests/                   # 통합 테스트 (실제 API 키 필요)
data/                    # SQLite DB · OCR 모델 가중치 · 로그 (gitignored)
```

## 설치

```bash
python -m venv .venv

# Windows (PowerShell)
.\.venv\Scripts\Activate.ps1
# macOS / Linux / WSL
source .venv/bin/activate

pip install -r requirements.txt
cp .env.example .env       # Windows: copy .env.example .env
```

## 필요한 키

`.env`에 다음 값을 채워야 합니다 (`.env.example` 참고):

| 키 | 발급처 |
|---|---|
| `OPENAI_API_KEY` | https://platform.openai.com/ |
| `TELEGRAM_BOT_TOKEN` | 텔레그램 [@BotFather](https://t.me/BotFather) |
| `PUBLIC_DATA_API_KEY` | https://data.go.kr → "의약품 제품허가정보" / "DUR 품목정보" 활용신청 |
| `TELEGRAM_ALLOWED_CHAT_ID` | 최초 `/start` 실행 시 서버 콘솔에 찍히는 chat_id 확인 후 기입 (비워두면 모든 사용자 허용) |

> 🔒 `.env`는 `.gitignore`에 등록되어 있으니 절대 커밋하지 마세요.

## 실행

```bash
python -m src.main
```

최초 기동 시 PaddleOCR가 한국어 모델 가중치를 `./data/.paddleocr/`로 자동 다운로드합니다 (수백 MB, 1회).

장기 실행 예시 (Linux/WSL — tmux):
```bash
tmux new -s medbot
python -m src.main
# Ctrl+b d 로 detach, tmux attach -t medbot 으로 재접속
```

Windows에서는 `pythonw -m src.main`이나 작업 스케줄러를 사용하면 됩니다.

## 사용 흐름

1. 텔레그램에서 봇과 대화 시작 → `/start`
2. `/settime breakfast 07:30` 식으로 식사 시간 조정 (기본값: 08:00 / 12:30 / 18:30 / 22:30)
3. 약 봉투 사진 전송 → 요약 카드 수신 → `[등록]` 클릭
4. 복약 시간에 알람 → `[먹었어요]` / `[30분 뒤]` / `[건너뜀]`
5. `[먹었어요]` 선택 1시간 뒤 이상 증상 체크인 수신
6. 식사 10분 전 피해야 할 음식 안내 수신 (활성 처방 있을 때만)
7. 처방 종료 3일/1일/당일 아침 재처방 리마인드
8. `/today` `/list` `/history` `/report` 등으로 현황·이력·리포트 조회

## 커맨드

텔레그램 입력창에 `/`만 타이핑해도 전체 커맨드가 suggestion으로 뜹니다. `/help`로도 확인.

- `/start` — 초기 설정 + 면책 고지
- `/help` — 커맨드 목록
- `/settime <meal> <HH:MM>` — 식사/취침 시간 조정
- `/list` — 활성 처방/영양제 목록
- `/today` — 오늘 복약 스케줄
- `/history` — 최근 10건 처방 이력
- `/history_year <YYYY>` — 연도 필터
- `/cancel <id>` — 처방/영양제 취소
- `/report` — 주간 리포트
- `/sideeffect` — 부작용 수동 기록
- `/supplement` — 영양제 등록 (다음 사진을 영양제 라벨로 처리). 라벨에 있는 1정당 함량과 1일 권장 섭취량을 분리해 저장.
- `/supplement add <성분명> [1정함량] [1일권장량]` — 사진 없이 즉시 등록. 예: `/supplement add 비타민D 1000IU` / `/supplement add 마그네슘 200mg 400mg`
- `/disclaimer` — 면책 고지 다시 보기

## 데이터 & 프라이버시

- 이미지 원본은 로컬 임시 파일로만 처리 후 즉시 삭제.
- OCR로 뽑은 텍스트만 OpenAI API로 전송 (구조화/성분 정보 생성 목적).
- 복약·부작용 기록은 `./data/medicine.db`에 로컬 저장 — 외부 서버 전송 없음.

## 테스트

```bash
python -m tests.test_ocr_parse      # OPENAI_API_KEY 필요
python -m tests.test_mfds_client    # PUBLIC_DATA_API_KEY 필요
```

## 한계

- 성분 정보는 LLM + 공공 API 결과이며, 환각(hallucination) 가능성이 0은 아닙니다.
- DUR(병용금기) 경고는 데이터 저장만 해두며 활성 경고 로직은 추후 작업.
- 약 봉투 품질(조명, 구김, 각도)에 따라 OCR 정확도가 달라집니다. `PADDLE_OCR_MIN_CONFIDENCE` 미만이면 재촬영 안내가 뜹니다.
- 영양제는 식약처 API가 없으므로 LLM 일반 지식만 사용 — 정보 신뢰도가 처방약보다 낮습니다.

## 라이선스

개인 학습/실험용 프로젝트입니다. 의료·약학적 의사결정에 사용하지 마세요.
