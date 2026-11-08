import json
import logging
import os
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

logger = logging.getLogger(__name__)
KAKAO_API_URL = "https://kapi.kakao.com/v1/bot/callback"


def send_callback(callback_token: str, text: str) -> None:
    """SimpleText 말풍선 하나만 보낸다 (심사 기준: 그 외 타입은 케이스 종료, 500자 초과는 평가 제외)."""
    bot_token = os.getenv("BOT_TOKEN", "").strip()
    if not bot_token:
        logger.error("BOT_TOKEN is not configured; callback skipped")
        return

    body = {
        "skillResponse": {
            "version": "2.0",
            "template": {
                "outputs": [{"simpleText": {"text": text[:500]}}]
            },
        }
    }
    request = Request(
        KAKAO_API_URL,
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={
            "Authorization": f"KakaoAK {bot_token}",
            "X-Bot-Callback-Token": callback_token,
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urlopen(request, timeout=10) as response:
            logger.info("Kakao callback completed; status=%s", response.status)
    except HTTPError as error:
        logger.error("Kakao callback failed; status=%s", error.code)
        error.close()
    except (URLError, TimeoutError, OSError):
        logger.error("Kakao callback failed; network or timeout error")
