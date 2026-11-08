# kakaobot

카카오디벨로퍼스 **카카오톡 봇 API**의 웹훅 에코봇입니다.
챗봇 관리자센터의 `userRequest.callbackUrl` 방식과는 다른 API입니다.

## 동작

- `GET /`: 상태 확인
- `POST /webhook`: 빈 `204`로 수신 확인 후 백그라운드에서 답장
- `op: 0`, `t: MESSAGE_CREATE` 이벤트의 `d.callbackToken`으로 콜백 API 호출
- `d.content`를 `echo: 원문` 형태로 답장 (최대 1,000자)
- 다른 이벤트와 콜백 토큰이 없는 이벤트는 수신 확인만 수행
- 로그에 봇 인증 토큰, 콜백 토큰, 사용자 메시지 본문을 출력하지 않음

## 환경 변수

`.env.example`은 참고용이며 자동으로 읽지 않습니다.

| 이름 | 설명 |
| --- | --- |
| `BOT_TOKEN` | 카카오디벨로퍼스에서 발급된 봇 인증 토큰. 답장에 필수 |
| `WEBHOOK_HEADER_NAME` | 선택 인증 헤더 이름. 기본값 `X-Webhook-Secret` |
| `WEBHOOK_HEADER_VALUE` | 선택 인증 헤더 값. 설정하면 일치하지 않는 요청은 401 |

인증 헤더를 사용하는 경우 카카오 웹훅 설정에도 같은 이름과 값을 등록합니다.
Cloud Run에서는 `BOT_TOKEN`을 Secret Manager의 보안 비밀로 연결하는 방법을 권장합니다.
토큰은 소스 코드에 넣지 않습니다.

## Cloud Run

이 구현은 응답 후 프로세스 안에서 실행하는 짧은 백그라운드 작업을 사용합니다.
Cloud Run에서는 **인스턴스 기반 과금 / CPU 항상 할당**이 필요합니다.
1초 수신 확인 제한을 고려해 테스트 중 최소 인스턴스 1개를 권장합니다.
이 설정은 유휴 시간에도 비용이 발생합니다.

`BOT_TOKEN`을 설정한 뒤 배포합니다:

```bash
gcloud run deploy kakaobot \
  --project kakaobot-513106 \
  --source . \
  --region asia-northeast3 \
  --no-cpu-throttling \
  --min 1 \
  --max 2 \
  --set-build-env-vars 'GOOGLE_ENTRYPOINT=uvicorn main:app --host 0.0.0.0 --port 8080'
```

최소 인스턴스는 1초 응답을 보장하지 않습니다. 실제 카카오 이벤트로 확인해야 합니다.
프로세스 종료 시 백그라운드 작업은 유실될 수 있고, 이벤트 중복 제거와 자동 재시도는
구현하지 않았습니다. 장시간 AI 작업이나 전달 보장이 필요하면 Cloud Tasks 등 외부 큐로
확장해야 합니다.

## 확인

카카오톡에서 봇에게 메시지를 보내고 Cloud Run 로그를 확인합니다.

```bash
gcloud run services logs read kakaobot \
  --project kakaobot-513106 \
  --region asia-northeast3 \
  --limit 50
```

수신 시 `Webhook received; has_callback_token=True`, 콜백 성공 시
`Kakao callback completed; status=200`이 출력됩니다.
