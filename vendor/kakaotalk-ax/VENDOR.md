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

2. 말풍선 위치 `AXSide` (2026-11-11, `ReadKakaoAX.swift` `readRow`)
   - `sender`가 항상 비어 있고, `AXButton "프로필"`은 봇이 연달아 보낸 메시지 중 첫 행에만 붙는다. 그래서 프로필만으로는 봇 메시지를 다 못 고른다.
   - AXTextArea·AXImage 부분에 행 기준 왼쪽/오른쪽(`left`=상대, `right`=나)을 붙인다. 위치를 못 읽어도 읽기는 계속한다.
3. 최근 행만 읽기 `tailRows` (2026-11-11, `ReadKakaoAX.swift` `run`)
   - 읽기 요청에 `tailRows`를 주면 마지막 N행만 읽는다 (기본 1000). 구방만 기준 24행 0.9초, 60행 4초.
   - kakaotalk-ax의 Python API는 이 값을 넘기지 않는다. `interview/helper.py`가 네이티브 읽기 도우미를 직접 부른다.

4. 입력창 찾을 때 AXDescription 실패 허용 (2026-11-15, `ReadKakaoAX.swift` `controls`)
   - 전송 직후 수십 초 동안 방 안의 어떤 AXTextArea가 AXDescription에 `-25200`(failure)을 돌려줘 읽기 전체가 `accessibility_read_failed_AXDescription_-25200`으로 멈췄다. 그래서 `ask`의 전송 확인이 실패하고 방이 `sending`에 남았다.
   - 이 읽기를 `optional: true`로 바꿨다 (설명을 못 읽으면 입력창이 아닌 것으로 본다). 입력창이 정확히 1개인지 검사는 그대로다.
   - `interview/helper.py`도 일시적인 읽기 실패(`accessibility_read_failed`, `transcript_changed_during_read`)면 0.8초 쉬고 최대 4번 읽는다.

## 알려진 한계 (원본 동작, `interview/helper.py`에서 처리)

- 원본 전송 확인은 "텍스트가 정확히 1개 늘었는가"로 판단한다. 봇이 3초 안에 답하면 2개가 늘어 `outcome_unknown`이 된다. 도우미는 네이티브 전송을 직접 부르고, 보낸 문구가 내 쪽(right) 새 메시지로 나타났는지로 확인한다.
- 도우미는 마지막으로 읽은 메시지 몇 개(side|본문)로 위치를 찾는다. 같은 문답이 그대로 반복되면("." 테스트에 "대회 일정이 아닙니다" 답) 새 메시지를 못 알아보고 `sending`/`waiting`에 남는다. 본선 질문은 매번 달라 문제없고, 테스트 뒤에는 상태를 손으로 `idle`로 돌린다.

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
