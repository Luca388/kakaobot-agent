import logging
import os
import re
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import anthropic

import domain
import knowledge
import media
import transcript
from tools import TOOLS, run_tool

logger = logging.getLogger(__name__)
ROOT = Path(__file__).parent
KST = timezone(timedelta(hours=9))

MAX_CHARS = 480  # 심사 기준 말풍선당 500자 초과는 평가 제외
MAX_HISTORY = 30  # 사용자별로 남길 최근 메시지 수
MAX_TOOL_ROUNDS = 5
DEADLINE_SECONDS = 45  # 심사 기준 60초 무응답이면 케이스 종료
CALL_TIMEOUT = 25  # 모델 호출 1번의 상한. 주 모델이 멈춰도 대체 모델에 넘길 시간을 남긴다
TC_PATTERN = re.compile(r"\bTC\s*(?:ID)?\s*[:：=]?\s*([A-Za-z0-9][A-Za-z0-9._-]{0,99})", re.IGNORECASE)
FALLBACK = "죄송합니다. 잠시 문제가 생겼어요. 같은 내용을 한 번만 다시 보내 주시겠어요?"

_client = None
_histories: dict[str, list] = {}
_contexts: dict[str, dict] = {}  # 사용자별 도구 상태 (TC ID 등)
_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()


def _get_client() -> anthropic.Anthropic:
    global _client
    if _client is None:
        _client = anthropic.Anthropic(max_retries=2)  # 과부하(529)·429·5xx는 SDK가 백오프 재시도
    return _client


def _load_system() -> str:
    """행동 규칙 + 지식. 지식을 전부 붙일지 일부만 붙이고 검색하게 할지는 KNOWLEDGE_MODE (knowledge.py)."""
    return (ROOT / "prompts" / "agent.md").read_text(encoding="utf-8") + "\n\n" + knowledge.load()


SYSTEM = _load_system()


def _story_now() -> datetime:
    """세계관 날짜(domain.json의 story_date, 환경변수 STORY_DATE가 우선)에 실제 KST 시각을 붙인다.
    domain.json의 story_date가 빈 문자열이면 실제 날짜."""
    now = datetime.now(KST)
    story_date = domain.get("story_date", "")
    if not story_date:
        return now
    date = datetime.strptime(story_date, "%Y-%m-%d")
    return now.replace(year=date.year, month=date.month, day=date.day)


def reload_system() -> None:
    """로컬 CLI에서 프롬프트·지식 파일을 고친 뒤 다시 읽는다."""
    global SYSTEM
    SYSTEM = _load_system()


def reset(user_key: str) -> None:
    _histories.pop(user_key, None)
    _contexts.pop(user_key, None)


def _user_lock(user_key: str) -> threading.Lock:
    with _locks_guard:
        return _locks.setdefault(user_key, threading.Lock())


def _trim(messages: list) -> list:
    """최근 MAX_HISTORY개만 남기되, 도구 결과가 아닌 사용자 발화에서 시작하게 자른다."""
    start = max(0, len(messages) - MAX_HISTORY)
    while start < len(messages):
        message = messages[start]
        content = message["content"]
        is_tool_result = isinstance(content, list) and any(
            isinstance(b, dict) and b.get("type") == "tool_result" for b in content)
        if message["role"] == "user" and not is_tool_result:
            return messages[start:]
        start += 1
    return []


def _last_user_text(messages: list) -> str:
    """기록에서 가장 최근 고객 발화(도구 결과 제외)의 글."""
    for message in reversed(messages):
        content = message["content"]
        if message["role"] != "user":
            continue
        if isinstance(content, str):
            return content
        texts = [b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text"]
        if texts:
            return " ".join(texts)
    return ""


def _strip_thinking(messages: list) -> list:
    """thinking 블록은 만들어진 시점의 system 프롬프트에 묶인다. 현재 시각이 system에 있어
    다음 턴에는 거부되므로, 턴이 끝나면 기록에서 뺀다."""
    cleaned = []
    for message in messages:
        content = message["content"]
        if message["role"] == "assistant" and isinstance(content, list):
            content = [b for b in content if getattr(b, "type", None) not in ("thinking", "redacted_thinking")]
            if not content:
                continue
        cleaned.append({"role": message["role"], "content": content})
    return cleaned


def _fallback_model(model: str) -> str:
    """주 모델이 과부하·장애일 때 쓸 모델. FALLBACK_MODEL을 비우면(빈 값) 대체하지 않는다."""
    fallback = os.getenv("FALLBACK_MODEL")
    if fallback is None:
        fallback = "claude-haiku-5-5" if model != "claude-haiku-5-5" else "claude-sonnet-5-5"
    fallback = fallback.strip()
    return "" if fallback == model else fallback


def _should_fallback(error: Exception) -> bool:
    """다른 모델로 바꾸면 나아질 수 있는 오류: 과부하(529)·5xx·429·404(모델 이름 오타)·연결 실패·시간 초과.
    400(요청 형식)·401·403(키)은 모델을 바꿔도 같으니 제외한다."""
    if isinstance(error, (anthropic.APIConnectionError, TimeoutError)):  # APITimeoutError 포함
        return True
    return isinstance(error, anthropic.APIStatusError) and (error.status_code >= 500 or error.status_code in (404, 429))


def _fit(text: str) -> str:
    """카톡에서 깨지는 마크다운을 걷어내고 MAX_CHARS 안으로 줄인다."""
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text)
    text = re.sub(r"^#+\s*", "", text, flags=re.MULTILINE)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if len(text) <= MAX_CHARS:
        return text
    cut = text[:MAX_CHARS]
    end = max(cut.rfind(". "), cut.rfind("요."), cut.rfind("다."), cut.rfind("\n"))
    return cut[: end + 2].strip() if end > MAX_CHARS // 2 else cut.rstrip() + "…"


def reply(user_key: str, text: str) -> str:
    started = time.monotonic()
    model = os.getenv("MODEL", "claude-sonnet-5-5")
    effort = os.getenv("EFFORT", "").strip()
    now = _story_now().strftime("%Y-%m-%d (%a) %H:%M KST")
    system = [
        {"type": "text", "text": SYSTEM, "cache_control": {"type": "ephemeral", "ttl": "1h"}},
    ]
    # 링크(사진·음성·파일)는 서버가 받아 판별한다. 락 밖에서 해서 같은 사용자의 다른 메시지를 막지 않는다.
    content, text_only, media_count = media.prepare(text)

    with _user_lock(user_key):
        ctx = _contexts.setdefault(user_key, {})
        match = TC_PATTERN.search(text)
        if match and match.group(1) != ctx.get("tc_id"):
            # 새 TC가 시작되면 이전 케이스 대화를 버리고 TC ID를 저장한다
            _histories.pop(user_key, None)
            ctx["tc_id"] = match.group(1)
            logger.info("TC ID 설정")
        previous = _histories.get(user_key, [])
        messages = previous + [{"role": "user", "content": content}]
        previous_tc = ctx.get("tc_id")
        state = f"현재 시각: {now}"
        if ctx.get("tc_id"):
            state += f"\nTC ID {ctx['tc_id']}는 이미 저장됨 (set_test_case_id 호출 불필요)"
        # hybrid 모드: 이번 메시지와 직전 고객 메시지로 지식을 미리 찾아 붙인다 (캐시 밖이라 매번 바뀌어도 된다)
        retrieved = knowledge.prefetch(" ".join([_last_user_text(previous), text_only]))
        if retrieved:
            state += "\n\n" + retrieved
        system = system + [{"type": "text", "text": state}]
        tools_used, steps = [], []
        cache_read = cache_write = fresh_input = output = 0
        media_dropped = False
        fallback = _fallback_model(model)
        switched = ""  # 대체 모델로 바꾼 이유 (오류 종류)
        round_index = 0
        try:
            while round_index <= MAX_TOOL_ROUNDS:
                remaining = DEADLINE_SECONDS - (time.monotonic() - started)
                if remaining < 3:
                    raise TimeoutError("deadline")
                params = {
                    "model": model,
                    "max_tokens": 2048,
                    "system": system,
                    "messages": messages,
                }
                # 도구 목록은 프롬프트 캐시 앞부분이라 매번 같게 둔다 (바뀌면 캐시가 깨져 비용이 는다)
                if TOOLS:
                    params["tools"] = TOOLS
                    if round_index == MAX_TOOL_ROUNDS:
                        params["tool_choice"] = {"type": "none"}
                if effort:
                    params["output_config"] = {"effort": effort}

                try:
                    response = _get_client().with_options(timeout=min(remaining, CALL_TIMEOUT)).messages.create(**params)
                except anthropic.BadRequestError as error:
                    if not media_count or media_dropped:
                        raise
                    # 미디어 때문에 거부됐을 수 있다: 이번 메시지만 글 버전으로 바꿔 같은 단계를 다시 한다.
                    # 이미 실행한 도구 결과는 그대로 둔다 (처음부터 다시 하면 액션이 두 번 실행될 수 있다).
                    logger.warning("미디어 포함 요청 거부; 글로 바꿔 재시도 media=%d message=%s",
                                   media_count, str(error.message)[:200])
                    messages[len(previous)] = {"role": "user", "content": text_only}
                    media_dropped = True
                    continue
                except Exception as error:
                    if switched or not fallback or not _should_fallback(error):
                        raise
                    # 같은 단계를 대체 모델로 다시 한다. 이미 실행한 도구는 다시 실행하지 않는다.
                    # thinking 블록은 만든 모델에 묶이므로 걷어낸다.
                    switched = type(error).__name__
                    logger.warning("주 모델 실패; 대체 모델로 재시도 model=%s fallback=%s error=%s",
                                   model, fallback, switched)
                    model = fallback
                    messages[:] = _strip_thinking(messages)
                    continue
                usage = response.usage
                cache_read += usage.cache_read_input_tokens or 0
                cache_write += usage.cache_creation_input_tokens or 0
                fresh_input += usage.input_tokens
                output += usage.output_tokens
                messages.append({"role": "assistant", "content": response.content})
                if response.stop_reason != "tool_use":
                    break

                results = []
                for block in response.content:
                    if block.type == "tool_use":
                        tools_used.append(block.name)
                        result = run_tool(block.name, block.input, ctx)
                        steps.append({"tool": block.name, "args": transcript.mask(block.input),
                                      "result": transcript.mask(result[:800])})
                        results.append({
                            "type": "tool_result",
                            "tool_use_id": block.id,
                            "content": result,
                        })
                messages.append({"role": "user", "content": results})
                round_index += 1
        except Exception as error:
            detail = ""
            if isinstance(error, anthropic.APIStatusError):
                detail = f" status={error.status_code} message={str(error.message)[:200]}"
            logger.error(
                "에이전트 실패; model=%s error=%s%s media=%d elapsed=%.1fs",
                model, type(error).__name__, detail, media_count, time.monotonic() - started,
            )
            transcript.record(user_key, tc=ctx.get("tc_id"), model=model, fallback_from=switched or None,
                              user_text=transcript.mask(text_only), steps=steps, answer=FALLBACK,
                              error=type(error).__name__, elapsed=round(time.monotonic() - started, 1))
            return FALLBACK

        answer = "".join(b.text for b in response.content if b.type == "text")
        answer = _fit(answer) or FALLBACK
        if previous_tc and ctx.get("tc_id") != previous_tc:
            # 새 TC가 시작되면 이전 케이스 대화는 버린다
            messages = messages[len(previous):]
        _histories[user_key] = _trim(_strip_thinking(messages))

    elapsed = time.monotonic() - started
    logger.info(
        "에이전트 응답; model=%s%s rounds=%d tools=%s media=%d%s chars=%d elapsed=%.1fs tokens(in=%d cache_r=%d cache_w=%d out=%d)",
        model, f"(대체, {switched})" if switched else "", round_index + 1, ",".join(tools_used) or "-",
        media_count, "(글로 대체)" if media_dropped else "", len(answer), elapsed,
        fresh_input, cache_read, cache_write, output,
    )
    transcript.record(user_key, tc=ctx.get("tc_id"), model=model, fallback_from=switched or None,
                      user_text=transcript.mask(text_only), steps=steps, answer=transcript.mask(answer),
                      media=media_count, elapsed=round(elapsed, 1))
    return answer
