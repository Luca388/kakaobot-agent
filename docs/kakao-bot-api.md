# 카카오톡 봇 API 레퍼런스 (요약)

카카오디벨로퍼스 **카카오톡 봇 API** 공식 문서(이해하기, REST API)를 이 프로젝트용으로 정리한 것입니다.
챗봇 관리자센터(오픈빌더)의 `userRequest.callbackUrl` 방식과는 다른 API입니다.
여기에 없는 내용(웹훅 페이로드 전체 필드, 게이트웨이 프로토콜, 에러 코드 표)은 공식 문서에서 확인합니다.

- 공식 문서: https://developers.kakao.com/docs/ko/bot/common
- 앱 관리: https://developers.kakao.com/console/app

---

## 핵심 제한 (먼저 볼 것)

| 항목 | 값 |
| --- | --- |
| 웹훅 수신 응답 | **1초 이내 2xx** |
| 콜백 토큰(`d.callbackToken`) 만료 | 수신 후 **5분** |
| 말풍선(`outputs`) 개수 | 1~3개 |
| 퀵리플라이 | 최대 10개 (채널채팅 전용) |
| SimpleText 길이 | 최대 1,000자, 500자 초과 시 "전체 보기"로 접힘 |
| 버튼 문구 | 최대 14자, 가로 2개 배열이면 8자 |
| 버튼 개수 | 가로 2개 / 세로 3개 |
| 멘션 | SimpleText만, 응답당 최대 15명, 채널채팅 미지원 |
| 명령어 | 최대 30개, 채널채팅은 퀵리플라이 사용 |
| 광고 메시지 | 금지 (위반 시 이용 제한) |

이 프로젝트는 웹훅에 `204`를 바로 돌려주고, 백그라운드에서 콜백 API로 답장합니다.
AI 응답 생성은 5분 안에 끝나야 합니다.

---

## 동작 흐름

1. 사용자가 채팅방에서 봇을 호출 (예: `@봇 안녕하세요`)
2. 카카오톡 서버가 봇으로 `DISPATCH` 이벤트 전달, 페이로드에 콜백 토큰 포함
3. 봇이 `SkillResponse` 생성
4. 봇이 **메시지 콜백 API** 호출 (봇 인증 토큰 + 콜백 토큰)
5. 채팅방에 응답 전달

콜백 토큰이 들어오는 이벤트: `MESSAGE_CREATE`, `ENTRANCE`, `CHAT_JOIN`, `AD_REWARD`

### 이벤트 수신 방식

| 구분 | 게이트웨이(웹소켓) | 웹훅(HTTP) |
| --- | --- | --- |
| 연결 주체 | 봇이 카카오 서버에 웹소켓 연결 | 카카오 서버가 봇에 HTTP POST |
| 봇이 제공 | 웹소켓 클라이언트 | 공개 HTTP 엔드포인트 |
| 이벤트 | `op=DISPATCH` 프레임 | `op=DISPATCH` JSON 본문 |
| 연결 유지 | HEARTBEAT 직접 처리, RESUME/IDENTIFY로 재연결 | 불필요 |
| 권장 환경 | 상시 실행 워커/데몬 | 서버리스 등 공개 URL |

페이로드 형식과 답장 방법은 두 방식이 같습니다. 이 프로젝트는 **웹훅** 사용.

### 토큰

- **봇 인증 토큰**: 모든 API의 `Authorization: KakaoAK ${BOT_TOKEN}`. 앱 관리 > [제품 설정] > [카카오톡 봇] > [봇]에서 확인.
- **콜백 토큰**: 콜백 API의 `X-Bot-Callback-Token`. 이벤트 `d.callbackToken`에서 추출, 5분 뒤 만료.

---

## 채팅방과 기능 지원

지원 채팅방: 채널채팅, 일반채팅, 오픈채팅, 팀채팅. **나와의채팅, 비밀채팅은 미지원.**

- 일반/오픈/팀채팅은 봇을 **초대**해야 호출 가능. 채널채팅은 입장 후 바로 호출 가능.
- 봇 생성 계정은 채팅방 ☰ > [챗봇 beta]에서 초대 가능.

| 기능 | 일반·오픈·팀채팅 | 채널채팅 |
| --- | --- | --- |
| 멘션 | O | X |
| 도움말 | O | X |
| 명령어 | O | X (퀵리플라이 사용) |
| 퀵리플라이 | X | O |
| Carousel | X | O |

### 플러그인(버튼 액션) 지원

| 액션 | 일반·오픈·팀채팅 | 채널채팅 |
| --- | --- | --- |
| `message` 메시지 발송 | O | O |
| `webLink` 웹 링크 | O | O |
| `share` 공유 | O | O |
| `invite` 봇 초대 | O | X |
| `mention` 봇 멘션 | O | X |
| `inviteMember` 멤버 초대 | O | X |
| `settings` 설정 | O | X |
| `guide` 도움말 | O | X |
| `phone` 통화 | X | O |
| `operator` 상담연결 | X | O |

---

## 쿼터

| API | 초당 | 일 |
| --- | --- | --- |
| 메시지 전송 | 200 | 1,000 |
| 메시지 콜백 | 200 | 18,000,000 |
| 명령어 조회/수정 | 20 | - |
| 도움말 조회/수정 | 20 | - |

메시지 전송 API(봇이 먼저 보내기)는 **일 1,000건**으로 빡빡합니다. 답장은 콜백 API를 씁니다.

---

## REST API

모든 요청 헤더: `Authorization: KakaoAK ${BOT_TOKEN}`, 본문이 있으면 `Content-Type: application/json`.

### 메시지 콜백 (답장)

`POST https://kapi.kakao.com/v1/bot/callback`

| 헤더 | 설명 |
| --- | --- |
| `X-Bot-Callback-Token` | 이벤트에서 받은 콜백 토큰 (필수, 5분 만료) |

본문: `{"skillResponse": SkillResponse}`

```bash
curl -X POST "https://kapi.kakao.com/v1/bot/callback" \
  -H "Authorization: KakaoAK ${BOT_TOKEN}" \
  -H "X-Bot-Callback-Token: ${BOT_CALLBACK_TOKEN}" \
  -H "Content-Type: application/json" \
  -d '{"skillResponse":{"version":"2.0","template":{"outputs":[{"simpleText":{"text":"처리가 완료되었습니다."}}]}}}'
```

응답: `{"totalCount": 1, "sendCount": 1, "errorCount": 0}`

### 메시지 전송 (봇이 먼저 보내기)

`POST https://kapi.kakao.com/v1/bot/send_message`

| 본문 필드 | 설명 |
| --- | --- |
| `botUserKey` | 채널채팅 대상 (채널 친구여야 함) |
| `botGroupKey` | 일반/오픈/팀채팅 대상 (봇이 초대돼 있어야 함) |
| `skillResponse` | 필수 |

`botUserKey`, `botGroupKey` 중 하나는 필수. 같은 사용자가 여러 방에서 중복 수신하지 않도록 사용자 기준으로 걸러서 보내는 것을 권장.
응답은 콜백과 동일.

### 명령어

- 조회: `GET https://kapi.kakao.com/v1/bot/commands` → `{"utterances": [{id, type: "TEXT", value, buttonName, description}]}`
- 전체 수정: `POST https://kapi.kakao.com/v1/bot/commands/update`
  - 본문 `{"utterances": [{"buttonName": "...", "description": "..." | null}]}`, 최대 30개
  - 응답은 조회와 동일

실패 응답 예:
```json
{"code": -870, "msg": "TalkBotCommonException", "extras": {"code": 10001, "message": "유효하지 않은 앱입니다."}}
```

### 도움말

- 조회: `GET https://kapi.kakao.com/v1/bot/guide` → `{contents, createdAt, updatedAt}`
- 수정: `POST https://kapi.kakao.com/v1/bot/guide/update`, 본문 `{"contents": "..."}`

---

## SkillResponse

```json
{
  "version": "2.0",
  "template": {
    "outputs": [ { "simpleText": { "text": "..." } } ],
    "quickReplies": [ { "label": "다음", "action": "message", "messageText": "다음" } ]
  },
  "extra": {}
}
```

| 필드 | 설명 |
| --- | --- |
| `version` | `"2.0"`만 지원 |
| `template.outputs` | 말풍선 컴포넌트 1~3개 |
| `template.quickReplies` | 최대 10개. `label`(필수), `action: "message"`(필수), `messageText`, `extra` |
| `extra` | 부가 정보. 멘션 정보(`extra.mentions`)를 넣는 곳 |

### 사용자 멘션 (SimpleText 전용)

`text`에 `{{#mentions.{key}}}`를 넣고 `extra.mentions.{key}`에 사용자 정보를 넣습니다. `key`는 임의 문자열.

```json
{
  "version": "2.0",
  "template": { "outputs": [ { "simpleText": { "text": "1위: {{#mentions.u1}}" } } ] },
  "extra": { "mentions": { "u1": { "type": "botUserKey", "id": "<botUserKey>" } } }
}
```

---

## 말풍선 컴포넌트

`outputs` 원소는 아래 키 중 하나를 가진 객체입니다.

### simpleText

| 필드 | 필수 | 제한 |
| --- | --- | --- |
| `text` | O | 최대 1,000자 (500자 넘으면 접힘) |

### simpleImage

| 필드 | 필수 | 제한 |
| --- | --- | --- |
| `imageUrl` | O | 카카오가 스크랩해서 전달 |
| `altText` | | 최대 50자 |

### textCard

| 필드 | 필수 | 제한 |
| --- | --- | --- |
| `title` | O | 50자 |
| `description` | O | 단일형: title 포함 400자, 캐러셀형: 128자 |
| `buttons` | O | 가로 2 / 세로 3 |
| `buttonLayout` | | `vertical` / `horizontal` |

### basicCard

| 필드 | 필수 | 제한 |
| --- | --- | --- |
| `title` | O | 50자 |
| `description` | O | 230자 |
| `thumbnail` | O | Thumbnail |
| `buttons` | O | 가로 2 / 세로 3 |
| `buttonLayout` | | |

### listCard

| 필드 | 필수 | 제한 |
| --- | --- | --- |
| `header` | O | ListItem (title만 적용) |
| `items` | O | 단일형 5개, 캐러셀형 4개 |
| `buttons` | O | 가로 2 / 세로 3 |
| `buttonLayout` | | |

ListItem: `title`(필수), `imageUrl`, `link`, `description`(items만), `action: "message"`, `messageText`, `extra`

### itemCard

| 필드 | 필수 | 제한 |
| --- | --- | --- |
| `itemList` | O | Item[], 단일형 10개, 캐러셀형 5개 |
| `title` | O | 단일형 200자·12줄, 캐러셀형 100자·12줄 |
| `description` | O | 위와 동일 |
| `head` | O | `{title}`, `profile`과 동시 사용 불가 |
| `imageTitle` | | `{title, description, imageUrl}`, 이미지는 우측 고정 |
| `itemListAlignment` | | `left` / `right` |
| `itemListSummary` | | `{title(6자), description(14자, 통화기호·숫자·콤마·소수점·공백만)}` |
| `thumbnail` | | 단일형 2:1(800x400) 또는 1:1(800x800), 캐러셀형 2:1만 |
| `profile` | | `head`와 동시 사용 불가 |
| `buttons` | O | `share` 시 일부 필드만 공유 |
| `buttonLayout` | | |

Item: `title`(6자), `description`(2줄). 캐러셀에서 head/imageTitle/thumbnail/profile은 모든 카드에 일괄 적용해야 함.

### commerceCard

| 필드 | 필수 | 제한 |
| --- | --- | --- |
| `price` | O | Integer |
| `currency` | O | `"won"` 고정 |
| `thumbnails` | O | 1개만 |
| `buttons` | O | |
| `title` | | 30자 |
| `description` | | 40자 |
| `discount`, `discountRate`, `discountedPrice` | | Integer |
| `profile` | | |
| `buttonLayout` | | |

### carousel (채널채팅 전용)

| 필드 | 필수 | 제한 |
| --- | --- | --- |
| `type` | O | `basicCard` / `commerceCard` / `listCard` / `itemCard` / `textCard` |
| `items` | O | 최대 10개 (listCard는 5개) |
| `header` | O* | `{title(2줄), description(3줄), thumbnail}`. textCard·listCard 캐러셀은 미지원 |

캐러셀 안 이미지는 모두 1:1 또는 2:1로 통일.

---

## 공통 객체

### Button

| 필드 | 필수 | 설명 |
| --- | --- | --- |
| `action` | O | `message`, `webLink`, `phone`, `share`, `operator`, `invite`, `mention`, `inviteMember`, `settings`, `guide` |
| `label` | O | 14자, 가로 2개면 8자 |
| `messageText` | action=message일 때 | 사용자 발화로 전송 |
| `webLinkUrl` | action=webLink일 때 | `botGroupKey`, `botUserKey`가 쿼리로 붙음 (PC 미로그인 시 botUserKey 없음, 채널채팅 제외) |
| `phoneNumber` | action=phone일 때 | PC 카카오톡에서는 미노출 |
| `extra` | | message 액션 시 서버로 추가 전달 |

### Thumbnail

| 필드 | 필수 | 설명 |
| --- | --- | --- |
| `imageUrl` | O | |
| `link` | | Link |
| `fixedRatio` | | `true`: 1:1 유지, `false`(기본): 2:1 가운데 크롭 |
| `altText` | | 50자 |

### Link

`{mobile, pc, web}`. PC는 pc → web, 모바일은 mobile → web 순으로 사용. 선택 시 `botGroupKey`, `botUserKey`가 쿼리로 붙음.

### Profile

`{nickname(필수), imageUrl(필수, 180x180 권장)}`

---

## 이 문서에 없는 것 (공식 문서에서 확인)

- 채팅방 이벤트 웹훅의 **페이로드 전체 필드** (사용자/방 식별자 필드명 등)
- 게이트웨이(웹소켓) 프로토콜: IDENTIFY, HEARTBEAT, RESUME
- 에러 코드 전체 표, FAQ
- 이벤트별 상세: `MESSAGE_CREATE`, `ENTRANCE`, `CHAT_JOIN`, `AD_REWARD`
