# kakaotalk-ax (내장 사본)

- 원본: https://github.com/HyunSeob/kakaotalk-ax
- 기준 커밋: `70c0944` (v0.9.0, 2026-11-07)
- 라이선스: MIT. `LICENSE`와 저작권 표시는 그대로 둔다.
- 용도: 본선 인터뷰용 로컬 도구. 카카오톡 Mac 앱을 손쉬운 사용(AX)으로 읽고 보낸다. 봇 서버에는 배포하지 않는다 (`.gcloudignore`의 `vendor/`).

## 원본에서 바꾼 것

1. 챗봇 대화방 입력창 인식 (2026-11-10)
   - 챗봇 방의 입력창 AXDescription은 "메시지 입력"이 아니라 "챗봇에게 메시지 입력"이다. 원본은 이 방을 대화방으로 인식하지 못해 읽기는 `chat_transcript_not_unique`, 열기는 `opened_window_not_observed`로 멈췄다.
   - `src/kakaotalk_native/` 아래 `ControlKakaoAX.swift`, `ReadKakaoAX.swift`(2곳), `SendKakao.swift`의 입력창 이름 목록에 "챗봇에게 메시지 입력"을 추가했다.
   - 확인: 구방만(예선 인물 챗봇) 방에서 메시지 52개 읽기, "." 전송과 봇 답장 수신.

## 알려진 한계 (원본 동작, 도우미 쪽에서 처리)

- 전송 확인은 "텍스트가 정확히 1개 늘었는가"로 판단한다. 봇이 3초 안에 답하면 2개가 늘어 `outcome_unknown`이 된다. 실제 전송 여부는 보낸 문구가 기준 시점 뒤에 나타났는지로 다시 확인한다.
- `sender` 값이 비어 있다. 상대(봇) 메시지 행에만 `AXButton "프로필"`이 있으므로 그걸로 구분한다.

## 원본 업데이트 받기

본선 2~3일 전에 원본 변경을 확인한다.

```bash
git clone https://github.com/HyunSeob/kakaotalk-ax /tmp/kax-upstream
git -C /tmp/kax-upstream diff 70c0944 HEAD --stat
```

받아들일 변경이 있으면 새 커밋 기준으로 다시 복사하고, 위 "바꾼 것"을 다시 적용한 뒤 기준 커밋을 고친다.

## 설치와 실행

```bash
python3 -m venv .venv-kax
.venv-kax/bin/pip install -e vendor/kakaotalk-ax
.venv-kax/bin/kax status
```

손쉬운 사용 권한이 필요하다. 대회가 끝나면 권한을 끈다.
