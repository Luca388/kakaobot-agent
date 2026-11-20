"""에이전트 도구. 액션 API 도구는 docs/action-openapi.json에서 자동으로 만든다."""

import json
import logging
import os
import re
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

import domain
import knowledge

logger = logging.getLogger(__name__)
SPEC_PATH = Path(__file__).parent / "docs" / "action-openapi.json"
TC_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
EXCLUDED_PATHS = {"/api/action-data/reset"}  # 초기화는 모델에게 주지 않는다


def _dumps(value) -> str:
    return json.dumps(value, ensure_ascii=False)


def call_action(method: str, path: str, tc_id: str, params: dict | None = None, body: dict | None = None) -> str:
    """액션 API를 호출하고 응답 본문을 문자열로 돌려준다. 실패해도 모델이 읽을 수 있게 문자열로 준다."""
    base = (domain.get("action_api_base") or "").rstrip("/")
    if not base:
        return _dumps({"error": "액션 API 주소가 설정되지 않았습니다"})
    token = os.getenv("ACTION_API_TOKEN", "").strip()
    if not token:
        return _dumps({"error": "액션 API 토큰이 설정되지 않았습니다"})

    # 기본 Python-urllib User-Agent는 서버 앞단(Cloudflare)에서 403(error 1010)으로 막힌다
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "User-Agent": "kakaobot/1.0",
    }
    if tc_id:
        headers[domain.get("tc_header", "X-Aitop100-Test-Case-Id")] = tc_id
    url = base + path + ("?" + urlencode(params) if params else "")
    data = _dumps(body).encode("utf-8") if body is not None else None
    route = re.sub(r"/[^/]*\d[^/]*", "/:id", path)  # 로그에는 식별자를 남기지 않는다

    for attempt in range(2):
        try:
            with urlopen(Request(url, data=data, headers=headers, method=method), timeout=10) as response:
                logger.info("액션 API 완료; %s %s status=%s", method, route, response.status)
                return response.read().decode("utf-8") or _dumps({"status": response.status})
        except HTTPError as error:
            detail = error.read().decode("utf-8", errors="replace")
            retry_after = error.headers.get("Retry-After")
            error.close()
            logger.warning("액션 API 실패; %s %s status=%s", method, route, error.code)
            if attempt == 0 and error.code in (429, 500, 503) and "누적" not in detail:
                time.sleep(min(float(retry_after or 1), 5))
                continue
            if error.code == 404 and not detail:
                return _dumps({"error": "NOT_FOUND", "message": "해당 대상이 없습니다 (값을 다시 확인)"})
            if error.code == 400 and not detail:
                return _dumps({"error": "BAD_REQUEST", "message": "파라미터 또는 요청 본문 형식 오류"})
            return _dumps({"error": f"HTTP {error.code}", "detail": detail[:1000]})
        except (URLError, TimeoutError, OSError):
            logger.warning("액션 API 실패; %s %s network or timeout", method, route)
            if attempt == 0:
                continue
            return _dumps({"error": "네트워크 오류 또는 시간 초과"})
    return _dumps({"error": "재시도 후에도 실패"})


def _tool_name(method: str, path: str) -> str:
    """GET /api/orders?member_id= → get_orders_by_member_id, POST /api/orders/{order_no}/memos → post_orders_memos"""
    route, _, query = path.partition("?")
    parts = [p for p in route.removeprefix("/api/").split("/") if p and not p.startswith("{")]
    name = method + "_" + "_".join(parts)
    if query:
        name += "_by_" + query.rstrip("=")
    return re.sub(r"[^a-zA-Z0-9_]", "_", name)[:64]


def _build_from_spec() -> tuple[list[dict], dict]:
    spec = json.loads(SPEC_PATH.read_text(encoding="utf-8"))
    tools, handlers = [], {}
    for path, operations in spec["paths"].items():
        if path in EXCLUDED_PATHS:
            continue
        for method, op in operations.items():
            if method not in ("get", "post"):
                continue
            properties, required, path_params, query_params = {}, [], [], []
            for param in op.get("parameters", []):
                if param["in"] == "header":
                    continue
                schema = dict(param.get("schema", {"type": "string"}))
                schema.pop("example", None)
                if param.get("description"):
                    schema["description"] = param["description"]
                properties[param["name"]] = schema
                required.append(param["name"])
                (path_params if param["in"] == "path" else query_params).append(param["name"])
            body_schema = op.get("requestBody", {}).get("content", {}).get("application/json", {}).get("schema")
            body_fields = list((body_schema or {}).get("properties", {}))
            for field, schema in (body_schema or {}).get("properties", {}).items():
                properties[field] = schema
            required += (body_schema or {}).get("required", [])

            route = path.partition("?")[0]
            name = _tool_name(method, path)
            kind = "조회" if method == "get" else "접수 (기록만 됨, 정책은 호출 전에 직접 확인)"
            description = f"{op.get('summary', '')} [{kind}] {method.upper()} {path}"
            if op.get("description"):
                description += f". {op['description']}"
            tools.append({
                "name": name,
                "description": description,
                "input_schema": {"type": "object", "properties": properties, "required": required},
            })

            def handler(args, ctx, method=method.upper(), route=route, path_params=path_params,
                        query_params=query_params, body_fields=body_fields, has_body=body_schema is not None):
                url_path = route
                for key in path_params:
                    url_path = url_path.replace("{" + key + "}", quote(str(args.get(key, "")), safe=""))
                params = {k: args[k] for k in query_params if k in args}
                body = {k: args[k] for k in body_fields if k in args} if has_body else None
                return call_action(method, url_path, ctx.get("tc_id", ""), params, body)

            handlers[name] = handler
    return tools, handlers


def _set_test_case_id(args, ctx) -> str:
    tc_id = str(args.get("tc_id", "")).strip()
    if not TC_PATTERN.match(tc_id):
        return _dumps({"error": "TC ID 형식이 아닙니다 (영문·숫자·._- 1~100자)"})
    ctx["tc_id"] = tc_id
    return _dumps({"ok": True, "tc_id": tc_id})


TOOLS, HANDLERS = _build_from_spec()
TOOLS.insert(0, {
    "name": "set_test_case_id",
    "description": "고객 대화에서 TC ID(테스트 케이스 ID)를 전달받으면 다른 도구보다 먼저 호출해 저장한다. "
                   "이후 모든 액션 API 호출에 이 값이 자동으로 붙는다. 새 TC ID를 받으면 다시 호출한다.",
    "input_schema": {
        "type": "object",
        "properties": {"tc_id": {"type": "string", "description": "전달받은 TC ID 그대로"}},
        "required": ["tc_id"],
    },
})
HANDLERS["set_test_case_id"] = _set_test_case_id



HOLIDAYS = set(domain.get("holidays", []))  # 영업일·공휴일 달력 (domain.json)
SHIP_WEEKDAYS = set(domain.get("ship_weekdays", []))  # 출고 요일, 월=0
WEEKDAYS = "월화수목금토일"


def _is_business_day(day) -> bool:
    return day.weekday() < 5 and day.isoformat() not in HOLIDAYS


def _label(day) -> str:
    kind = "영업일" if _is_business_day(day) else "휴무"
    ship = "출고일" if _is_business_day(day) and day.weekday() in SHIP_WEEKDAYS else "출고 없음"
    return f"{day.isoformat()}({WEEKDAYS[day.weekday()]}, {kind}, {ship})"


def _calc_business_days(args, ctx) -> str:
    from datetime import date, timedelta
    try:
        base = date.fromisoformat(str(args["date"]))
    except (KeyError, ValueError):
        return _dumps({"error": "date는 YYYY-MM-DD 형식"})
    n = int(args.get("n", 0))
    direction = args.get("direction", "forward")
    result = {"base": _label(base)}
    if direction == "backward":
        day, count = base, 0
        while count < n:
            day -= timedelta(days=1)
            if _is_business_day(day):
                count += 1
        result["cutoff"] = _label(day) + " 24:00"
    else:
        start = base
        while not _is_business_day(start):
            start += timedelta(days=1)
        day, count = start, 0
        while count < n:
            day += timedelta(days=1)
            if _is_business_day(day):
                count += 1
        if start != base:
            result["note"] = f"기준일이 휴무라 {_label(start)}을 기준일로 봄"
        result["deadline"] = _label(day) + " 24:00"
    if "days" in args:
        result["calendar_days_later"] = _label(base + timedelta(days=int(args["days"])))
    return _dumps(result)


TOOLS.insert(1, {
    "name": "calc_business_days",
    "description": "영업일·공휴일 달력으로 날짜를 계산한다. forward: 기준일 다음 영업일부터 n영업일째 마감(이관 회신 3영업일 등). "
                   "backward: 기준일(결제일) 직전 영업일부터 거꾸로 n번째 영업일 24:00(정기배송 컷오프 n=3). "
                   "days를 주면 역일 n일 뒤 날짜도 알려 준다(하자 접수 7일 등). 결과에 요일·영업일·출고일 여부가 붙는다.",
    "input_schema": {
        "type": "object",
        "properties": {
            "date": {"type": "string", "description": "기준일 YYYY-MM-DD"},
            "n": {"type": "integer", "description": "영업일 수"},
            "direction": {"type": "string", "enum": ["forward", "backward"]},
            "days": {"type": "integer", "description": "역일 계산용 일수 (선택)"},
        },
        "required": ["date", "n", "direction"],
    },
})
HANDLERS["calc_business_days"] = _calc_business_days

# 지식 검색 도구는 KNOWLEDGE_MODE=hybrid일 때만 준다 (inline이면 도구 목록이 예선과 같다)
if knowledge.mode() == "hybrid":
    TOOLS.extend(knowledge.TOOL_SPECS)
    HANDLERS.update(knowledge.HANDLERS)


def run_tool(name: str, args: dict, ctx: dict) -> str:
    handler = HANDLERS.get(name)
    if handler is None:
        return _dumps({"error": f"알 수 없는 도구: {name}"})
    try:
        return handler(args, ctx)
    except Exception as error:
        logger.error("도구 실행 실패; tool=%s error=%s", name, type(error).__name__)
        return _dumps({"error": "도구 실행 중 오류"})


def reset_action_data() -> str:
    """로컬 CLI 전용: 내 액션 데이터를 처음 상태로 되돌린다."""
    return call_action("POST", "/api/action-data/reset", "", body={})
