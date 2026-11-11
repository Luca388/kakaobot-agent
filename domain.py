"""대회 도메인 값(domain.json)을 읽는다. 같은 이름의 대문자 환경변수가 있으면 그 값이 우선한다.

예: STORY_DATE=2037-06-30, ACTION_API_BASE=https://..., TC_HEADER=X-...
빈 환경변수는 없는 것으로 본다. 목록 값(holidays, ship_weekdays)은 파일에서만 바꾼다.
"""

import json
import os
from pathlib import Path

PATH = Path(__file__).parent / "domain.json"
_values = json.loads(PATH.read_text(encoding="utf-8")) if PATH.exists() else {}


def get(key: str, default=None):
    env = (os.getenv(key.upper()) or "").strip()
    if env and not isinstance(_values.get(key), list):
        return env
    return _values.get(key, default)
