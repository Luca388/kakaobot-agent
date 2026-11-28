# kakaobot

카카오톡 봇 API(웹훅)로 동작하는 고객 상담 AI 에이전트입니다.
**AI TOP 100 2026** 대회(개인전)에 출전하려고 만들었고, 예선을 통과해 본선에 진출했습니다.

> 공개 범위: 대회 주최 측이 제공한 문제 자료(상황 문서, 이미지, 지식 원문), 액션 API 명세, 테스트 케이스, 대회용 프롬프트는 이 저장소와 커밋 이력에서 제외했습니다.
> `docs/action-openapi.json`, `prompts/agent.md`, `knowledge/`는 실행과 테스트를 위해 새로 만든 **예시 파일**입니다.

## 주요 기능

- **웹훅 비동기 응답**: 카카오의 1초 응답 제한 때문에 웹훅에는 즉시 `204`를 주고, 백그라운드에서 Claude가 답을 만든 뒤 콜백 API로 보냅니다.
- **도구 자동 생성**: OpenAPI 명세(`docs/action-openapi.json`)를 읽어 주문 조회, 환불 접수, 이관 같은 도구를 자동으로 만듭니다 (`tools.py`). 429·5xx 재시도, 로그의 식별자 가림을 포함합니다.
- **첨부 처리**: 메시지 속 사진·PDF·음성 링크를 서버가 직접 받아 형식을 판별합니다. 이미지와 PDF는 Claude 입력 블록으로, 음성은 Google Speech-to-Text로 받아써서 넘깁니다. 내부망 주소 요청은 막습니다 (`media.py`).
- **지식 모드 두 가지**: 지식 파일을 모두 프롬프트에 넣는 inline 모드와, 핵심 파일만 넣고 나머지는 BM25 검색 도구로 읽는 hybrid 모드 (`knowledge.py`).
- **장애 대비**: 주 모델이 시간 초과·과부하면 대체 모델로 재시도하고, 미디어가 거부되면 글로 바꿔 다시 보냅니다 (`agent.py`).
- **대화 기록 마스킹**: 전화번호·이메일·주민번호·카드번호를 가리고 사용자 키는 해시로 남깁니다 (`transcript.py`).
- **셀프 채점**: 시나리오 파일을 병렬로 돌려 응답 시간 p95, 글자 수, 호출한 도구, PASS/FAIL을 표로 냅니다 (`bench.py`).
- **카톡 인터뷰 도우미**: 대회에서 인물 챗봇을 인터뷰할 때 쓴 로컬 도구. macOS 손쉬운 사용(AX) API로 카카오톡을 조작하고 질문 수를 집계합니다 (`interview/`, `vendor/kakaotalk-ax`, MIT).

## 구조

```
카카오톡 ─▶ POST /webhook (routes.py) ─▶ 즉시 204
                       │
                       └─ BackgroundTasks
                            ├ media.py      첨부 판별·음성 받아쓰기
                            ├ agent.py      Claude 호출 + 도구 루프
                            │   ├ tools.py      액션 API 도구 (OpenAPI → 자동 생성)
                            │   └ knowledge.py  지식 inline / 검색
                            ├ transcript.py 마스킹된 대화 기록
                            └ kakao.py      /v1/bot/callback 으로 답장
```

## 기술

Python 3.10+, FastAPI, Anthropic Claude API, Google Cloud Run, Google Speech-to-Text, 카카오톡 봇 API, Swift(macOS AX)

## 실행

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt

# 테스트 (API 키 없이 동작, 네트워크 호출은 모의 객체)
.venv/bin/python -m unittest tests/test_media.py tests/test_bot_v2.py tests/test_knowledge.py tests/test_bench.py

# 카카오 없이 로컬에서 대화
export ANTHROPIC_API_KEY=...
.venv/bin/python chat.py

# 웹훅 서버
export BOT_TOKEN=...   # 카카오디벨로퍼스 봇 인증 토큰
.venv/bin/uvicorn main:app --port 8080
```

환경 변수 목록은 `.env.example`에 있습니다 (자동으로 읽지 않음). Cloud Run 배포는 인스턴스 기반 과금(`--no-cpu-throttling`)이 필요합니다. 응답 뒤에 백그라운드 작업을 돌리기 때문입니다.

## 개발 기록

`CLAUDE.md`는 대회 준비 중 쓴 작업 메모입니다. 여기에 나오는 `docs/대회-가이드.md`, `docs/본선-*.md`, `check_domain.py` 같은 파일은 대회 자료가 섞여 있어 공개하지 않았습니다.
