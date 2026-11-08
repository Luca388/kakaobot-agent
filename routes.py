import logging
import os
import secrets

from fastapi import APIRouter, BackgroundTasks, HTTPException, Request, Response

import agent
from kakao import send_callback

router = APIRouter()
logger = logging.getLogger(__name__)


def _user_key(data: dict) -> str:
    for name in ("botUserKey", "userKey", "botGroupKey"):
        value = data.get(name)
        if isinstance(value, str) and value:
            return value
    for name in ("user", "from", "author", "sender"):
        value = data.get(name)
        if isinstance(value, dict):
            for key in ("botUserKey", "userKey", "id"):
                if isinstance(value.get(key), str) and value[key]:
                    return value[key]
    return "unknown"


def respond(callback_token: str, user_key: str, content: str) -> None:
    send_callback(callback_token, agent.reply(user_key, content))


@router.get("/")
async def health():
    return {"status": "ok"}


@router.post("/webhook", status_code=204)
async def webhook(payload: dict, request: Request, background_tasks: BackgroundTasks):
    header_value = os.getenv("WEBHOOK_HEADER_VALUE", "")
    if header_value:
        header_name = os.getenv("WEBHOOK_HEADER_NAME") or "X-Webhook-Secret"
        received_value = request.headers.get(header_name, "")
        if not secrets.compare_digest(received_value.encode(), header_value.encode()):
            raise HTTPException(status_code=401, detail="Invalid webhook header")

    data = payload.get("d")
    has_callback_token = isinstance(data, dict) and bool(data.get("callbackToken"))
    logger.info("Webhook received; has_callback_token=%s", has_callback_token)
    if isinstance(data, dict):
        # 사용자 키 필드 이름 확인용: 값은 남기지 않고 필드 이름만 남긴다
        fields = {k: sorted(v.keys()) if isinstance(v, dict) else type(v).__name__ for k, v in data.items()}
        logger.info("Webhook fields; t=%s d=%s", payload.get("t"), fields)

    if payload.get("op") == 0 and payload.get("t") == "MESSAGE_CREATE":
        if isinstance(data, dict):
            callback_token = data.get("callbackToken")
            content = data.get("content", "")
            if isinstance(callback_token, str) and callback_token:
                if isinstance(content, str):
                    user_key = _user_key(data)
                    if user_key == "unknown":
                        logger.warning("사용자 키를 찾지 못함; 대화 기록이 공유된다")
                    message_type = str(data.get("type") or "")
                    if message_type and message_type.lower() != "text":
                        logger.info("Non-text message; type=%s", message_type)
                        if content.startswith("http"):
                            kind = "audio" if any(k in message_type.lower() for k in ("audio", "voice")) else "image"
                            content = f"{kind}: {content}"
                    if not content.strip():
                        # 빈 본문을 그대로 넘기면 모델 API가 거부해 안내 문구만 나간다
                        content = "(내용 없는 메시지)"
                    background_tasks.add_task(respond, callback_token, user_key, content)
            else:
                logger.warning("MESSAGE_CREATE missing callbackToken; reply skipped")

    return Response(status_code=204)
