"""대화 기록 (마스킹). 심사 뒤 무엇을 묻고 어떻게 답했는지 되짚기 위한 기록이다.

예선에는 이 기록이 없어서 심사 대화를 분석할 수 없었다 (docs/본선-준비.md).

- 일반 로그에는 지금처럼 본문을 남기지 않는다. 본문은 이 기록에만, 마스킹해서 남긴다.
- 마스킹: 전화번호, 이메일, 주민등록번호, 카드번호. 주문번호 같은 업무 번호는 남긴다 (되짚는 데 필요).
  이름·주소는 가리지 않는다 (패턴으로 구분할 수 없다).
- 사용자 키는 해시 앞 10자리만 남긴다 (같은 사람의 대화를 묶는 용도).
- Cloud Run(K_SERVICE가 있을 때): 표준 출력에 JSON 한 줄 → Cloud Logging의 jsonPayload.kind="transcript".
  보기: gcloud logging read 'jsonPayload.kind="transcript"' --limit 50 --format=json
- 로컬: logs/transcript.jsonl (git 제외).
- 환경변수 TRANSCRIPT=0이면 남기지 않는다.
"""

import hashlib
import json
import logging
import os
import re
import sys
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

logger = logging.getLogger(__name__)
KST = timezone(timedelta(hours=9))
LOCAL_PATH = Path(__file__).parent / "logs" / "transcript.jsonl"
MAX_FIELD = 2000
_write_lock = threading.Lock()

PATTERNS = [  # 순서 중요: 더 긴 형식을 먼저 가린다
    (re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"), "[이메일]"),
    (re.compile(r"(?<!\d)\d{6}\s?-\s?[1-8]\d{6}(?!\d)"), "[주민번호]"),
    (re.compile(r"(?<!\d)\d{4}[- ]\d{4}[- ]\d{4}[- ]\d{3,4}(?!\d)"), "[카드번호]"),
    (re.compile(r"(?<!\d)01[016789][- .]?\d{3,4}[- .]?\d{4}(?!\d)"), "[전화번호]"),
    (re.compile(r"(?<!\d)0\d{1,2}[- .)]\d{3,4}[- .]\d{4}(?!\d)"), "[전화번호]"),
]


def enabled() -> bool:
    return os.getenv("TRANSCRIPT", "1") != "0"


def mask(value) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    for pattern, label in PATTERNS:
        text = pattern.sub(label, text)
    return text if len(text) <= MAX_FIELD else text[:MAX_FIELD] + f"…(+{len(text) - MAX_FIELD}자)"


def user_tag(user_key: str) -> str:
    return hashlib.sha256(user_key.encode()).hexdigest()[:10]


def record(user_key: str, **fields) -> None:
    """한 턴을 기록한다. 실패해도 응답에는 영향을 주지 않는다."""
    if not enabled():
        return
    try:
        entry = {"kind": "transcript", "time": datetime.now(KST).isoformat(timespec="seconds"),
                 "user": user_tag(user_key), **fields}
        if os.getenv("K_SERVICE"):
            # Cloud Logging은 표준 출력의 JSON 한 줄을 jsonPayload로 받는다
            entry = {"severity": "INFO", "message": "대화 기록", **entry}
            with _write_lock:
                sys.stdout.write(json.dumps(entry, ensure_ascii=False, default=str) + "\n")
                sys.stdout.flush()
        else:
            with _write_lock:
                LOCAL_PATH.parent.mkdir(exist_ok=True)
                with LOCAL_PATH.open("a", encoding="utf-8") as file:
                    file.write(json.dumps(entry, ensure_ascii=False, default=str) + "\n")
    except Exception as error:
        logger.warning("대화 기록 실패; error=%s", type(error).__name__)
