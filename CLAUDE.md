# kakaobot

AI_TOP_100 [2026] 예선 제출용 AI 에이전트. 카카오톡 봇 API(웹훅)로 동작한다.

## 대회 맥락

- 예선: 2026-10-31(토) 10:00~15:00, 개인전. 마을 관계자 10명을 카톡으로 인터뷰해 지식을 발굴하고, **고객 문의를 처리하는 에이전트**를 만든다. 상세: `docs/대회-가이드.md`
- 심사: 운영진이 고객 역할로 시나리오 30개 내외를 보낸다. 채점은 획득 지식 수, 응답 속도 p95, 케이스당 말풍선 수, 말풍선당 글자 수, 응답 정확도(액션 API 조회·처리·이관 포함)이다. 정확도가 나머지의 가중치가 된다.
- **심사는 2026-11-01 자정까지 계속된다.** 그때까지 서버가 끊김 없이 응답해야 한다.
- 제출 후에는 문제 페이지 재접근, 재제출이 불가하다. 제출 이후 봇 동작 변경은 사용자가 명시적으로 요청할 때만 한다.
- 디브리프(강점, 설계, 구현 과정)를 따로 제출하므로 설계 결정과 근거를 남겨 둔다.

## 구조

- `main.py`: FastAPI 앱
- `routes.py`: `GET /` 상태 확인, `POST /webhook` 수신
- `kakao.py`: 메시지 콜백 API 호출 (표준 라이브러리 `urllib`)
- `media.py`: 메시지 속 링크(사진·PDF·음성 등)를 서버가 받아 판별해 Claude 블록이나 설명 글로 바꾼다. 테스트 `tests/test_media.py`
- `interview/helper.py`: 카톡 인터뷰 도우미 (읽기·전송·답 대기·질문 수 집계). `interview/dashboard.py`: 진행 현황 웹 화면 (127.0.0.1:8765). 데이터는 `interview/live/` (git 제외). 둘 다 `.venv-kax`로 실행.
- `vendor/kakaotalk-ax/`: 카카오톡 Mac 앱 AX 도구 사본 (본선 인터뷰용, 배포 제외). 출처·수정 내역은 `VENDOR.md`. 실행 환경은 `.venv-kax`.
- `docs/kakao-bot-api.md`: 카카오 봇 API 요약. **봇 API 관련 내용은 웹보다 이 파일을 먼저 본다.** 없는 내용은 공식 문서에서 찾고 이 파일에 보충한다.

흐름: 웹훅 수신 → 즉시 `204` → `BackgroundTasks`에서 응답 생성 → `/v1/bot/callback`으로 답장.
이 구조는 인스턴스 기반 과금(CPU 항상 할당)에서만 동작한다. 요청 기반으로 바꾸지 않는다.

에이전트 작업 시 아래처럼 나눈다 (아직 없으면 만든다).

- `prompts/agent.md`: 봇 시스템 프롬프트 (행동 규칙)
- `knowledge/*.md`: 봇이 근거로 쓰는 사실 데이터
- `interview/요구사항.md`: 인터뷰 원문 메모, 요구사항 번호(R1, R2…) 부여
- `tests.md`: 요구사항별 테스트 질문
- 로컬 CLI: 카카오 없이 에이전트 함수를 직접 호출해 대화 테스트

## 카카오 제약 (상세는 docs/kakao-bot-api.md)

- 웹훅은 1초 이내 2xx. 무거운 작업은 응답 뒤로 미룬다.
- 콜백 토큰은 수신 후 5분 만료. LLM 호출과 도구 실행이 그 안에 끝나야 한다.
- **심사 규칙이 API 한도보다 엄격하다**: SimpleText 말풍선 1개만 보낸다 (그 외 타입은 케이스 종료). 말풍선당 500자 초과는 평가 제외. 60초 무응답은 케이스 종료.
- 카톡에서 마크다운 표·헤더는 깨진다. 평문으로 쓴다.
- 사용자별 기억은 `botUserKey` 기준. 인스턴스 메모리에 둘 경우 `--max 1`을 유지한다.

## 모델

- 모델과 effort는 환경변수(`MODEL`, `EFFORT`)로 바꿀 수 있게 둔다.
- 후보: `claude-opus-5-5`, `claude-sonnet-5-5`, `claude-haiku-5-5`. `tests.md`를 통과하는 것 중 가장 빠른 걸 고른다 (p95가 채점된다).
- API 키는 `ANTHROPIC_API_KEY`, 액션 API 토큰은 `ACTION_API_TOKEN` 환경변수로 받는다.

## 보안

- `BOT_TOKEN`, `ANTHROPIC_API_KEY`, `ACTION_API_TOKEN`, 콜백 토큰, 사용자 메시지 본문을 로그에 남기지 않는다.
- 토큰은 소스 코드나 커밋에 넣지 않는다. `.env`는 배포에서 제외된다 (`.gcloudignore`).

## 로컬 실행

```bash
.venv/bin/uvicorn main:app --reload --port 8080
```

## GCP (Cloud Run)

- 프로젝트 `kakaobot-513106`, 리전 `asia-northeast3`, 서비스 `kakaobot`
- 과금: 인스턴스 기반 (`--no-cpu-throttling`). 1초 응답 제한 때문에 대회·심사 기간에는 최소 인스턴스 1.
- 결제 계정은 GCP 콘솔에서 확인. 크레딧 사용 중. ₩0 알림 예산만 있고 정지 상한은 없다.

배포 (빌드 약 1분):

```bash
gcloud run deploy kakaobot \
  --project kakaobot-513106 \
  --source . \
  --region asia-northeast3 \
  --no-cpu-throttling \
  --min-instances 1 \
  --max-instances 1 \
  --set-build-env-vars 'GOOGLE_ENTRYPOINT=uvicorn main:app --host 0.0.0.0 --port 8080'
```

환경변수만 바꿀 때 (재빌드 없음):

```bash
gcloud run services update kakaobot --region asia-northeast3 --update-env-vars MODEL=claude-sonnet-5-5
```

로그와 롤백:

```bash
gcloud run services logs read kakaobot --region asia-northeast3 --limit 50
gcloud run revisions list --service kakaobot --region asia-northeast3
gcloud run services update-traffic kakaobot --region asia-northeast3 --to-revisions=<리비전>=100
```

심사 종료 후 비용 끄기: `gcloud run services update kakaobot --region asia-northeast3 --min-instances 0`

## 작업 방식

- 반복은 로컬 CLI와 `tests.md`로 하고, 카톡 확인이 필요할 때만 배포한다.
- 배포 후에는 카톡에서 실제 메시지를 보내고 로그에 `Kakao callback completed; status=200`이 찍히는지 확인한다.
- 코드는 기존 스타일을 따른다: 작은 모듈, 표준 라이브러리 우선, 문서와 로그 설명은 한국어.
