"""셀프 채점(가벼운 버전): 시나리오 파일을 케이스별로 병렬 실행하고 결과를 표 하나로 모은다. 로컬 전용 (배포 제외).

    .venv/bin/python bench.py tests/공개TC.txt                       # 지금 .env 설정으로
    .venv/bin/python bench.py tests/공개TC.txt --mode hybrid --model claude-haiku-5-5
    .venv/bin/python bench.py tests/공개TC.txt --cases 1,3 --judge   # 일부 케이스만, 기대값 채점 포함

시나리오 파일 형식은 chat.py와 같다. 빈 줄로 케이스를 나눈다.
- 일반 줄: 고객 메시지 (한 줄 = 한 턴)
- `#`로 시작: 주석.  `/`로 시작(/resetdata 등): 무시 (액션 데이터 초기화는 --resetdata)
- `=`로 시작: 그 케이스의 기대 (예: `= 반일 15,000원 안내, 최소 20명`). --judge일 때만 쓴다.

보는 것: 답, 걸린 시간(p50·p95·최대), 말풍선 글자 수, 마크다운, 부른 도구, 실패 답(FALLBACK).
맞았는지는 기본으로 사람이 표를 보고 판단한다. --judge면 기대(`=`)가 있는 케이스만 모델이 PASS/FAIL을 매긴다
(지식 원문 없이 대화와 기대만 보내므로 싸다. 기대를 잘 써야 의미가 있다).
결과: logs/bench/<시각>.md (표), .json (원자료).
"""

import argparse
import json
import math
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
LIMIT_CHARS = 500  # 예선 심사: 말풍선당 500자 초과는 평가 제외
MARKDOWN = re.compile(r"\*\*|^#+\s|^\|.*\|$|```", re.MULTILINE)


def parse(text: str) -> list[dict]:
    cases, current = [], {"turns": [], "expect": []}
    for raw in text.splitlines() + [""]:
        line = raw.strip()
        if not line:
            if current["turns"]:
                cases.append(current)
            current = {"turns": [], "expect": []}
        elif line.startswith("#") or line.startswith("/"):
            continue
        elif line.startswith("="):
            current["expect"].append(line[1:].strip())
        else:
            current["turns"].append(line)
    for n, case in enumerate(cases, 1):
        case["id"] = n
    return cases


def percentile(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    return ordered[max(0, math.ceil(p / 100 * len(ordered)) - 1)]


def run_case(agent, case: dict, records: dict) -> dict:
    user = f"bench-{case['id']}-{time.monotonic_ns()}"
    agent.reset(user)
    turns = []
    for message in case["turns"]:
        started = time.monotonic()
        answer = agent.reply(user, message)
        record = records.pop(user, {})
        turns.append({
            "q": message, "a": answer, "sec": round(time.monotonic() - started, 1), "chars": len(answer),
            "tools": [s["tool"] for s in record.get("steps", [])],
            "fallback": answer == agent.FALLBACK, "error": record.get("error"),
            "markdown": bool(MARKDOWN.search(answer)),
        })
    agent.reset(user)
    return {**case, "results": turns}


JUDGE_PROMPT = """너는 고객 상담 챗봇 대화를 채점한다. 아래 '기대'를 모두 만족하면 PASS, 하나라도 어기면 FAIL.
표현이 달라도 뜻이 같으면 만족으로 본다 (예: "6/30(화)"와 "화요일"). 기대에 없는 것으로 감점하지 않는다.
첫 줄에 PASS 또는 FAIL, 둘째 줄에 이유 한 문장.

기대:
{expect}

대화:
{dialog}"""


def judge(case: dict, model: str) -> tuple[str, str]:
    import anthropic
    dialog = "\n".join(f"고객: {t['q']}\n봇: {t['a']}\n(부른 도구: {', '.join(t['tools']) or '없음'})"
                       for t in case["results"])
    prompt = JUDGE_PROMPT.format(expect="\n".join(f"- {e}" for e in case["expect"]), dialog=dialog)
    # thinking이 출력 한도를 다 쓰면 글이 비어 온다: 한도를 넉넉히, effort는 낮게
    response = anthropic.Anthropic(max_retries=2).messages.create(
        model=model, max_tokens=2048, output_config={"effort": "low"},
        messages=[{"role": "user", "content": prompt}])
    text = "".join(b.text for b in response.content if b.type == "text").strip()
    match = re.search(r"\b(PASS|FAIL)\b", text.split("\n", 1)[0].upper()) if text else None
    if not match:
        return "ERROR", f"판정을 못 읽음 (stop={response.stop_reason}): {text[:100]}"
    rest = [line.strip() for line in text.split("\n")[1:] if line.strip()]
    return match.group(1), (rest[0] if rest else text)[:200]


def summarize(cases: list[dict]) -> dict:
    turns = [t for c in cases for t in c["results"]]
    secs = [t["sec"] for t in turns]
    chars = [t["chars"] for t in turns]
    judged = [c for c in cases if c.get("verdict")]
    return {
        "cases": len(cases), "turns": len(turns),
        "p50": percentile(secs, 50), "p95": percentile(secs, 95), "max_sec": max(secs, default=0),
        "avg_chars": round(sum(chars) / len(chars)) if chars else 0, "max_chars": max(chars, default=0),
        "over_limit": sum(c > LIMIT_CHARS for c in chars), "markdown": sum(t["markdown"] for t in turns),
        "fallback": sum(t["fallback"] for t in turns),
        "judged": len(judged), "passed": sum(c["verdict"] == "PASS" for c in judged),
    }


def one_line(text: str, width: int) -> str:
    text = " ".join(text.split()).replace("|", "/")
    return text if len(text) <= width else text[: width - 1] + "…"


def report(cases: list[dict], summary: dict, settings: dict) -> str:
    s = summary
    lines = [
        f"# bench {settings['when']}",
        "",
        f"설정: 파일 {settings['file']}, 모델 {settings['model']}, 지식 모드 {settings['mode']}, 병렬 {settings['jobs']}",
        f"케이스 {s['cases']}개, 턴 {s['turns']}개 / 시간 p50 {s['p50']}초, p95 {s['p95']}초, 최대 {s['max_sec']}초 / "
        f"글자 평균 {s['avg_chars']}, 최대 {s['max_chars']}, {LIMIT_CHARS}자 초과 {s['over_limit']} / "
        f"마크다운 {s['markdown']} / 실패 답 {s['fallback']}"
        + (f" / 채점 PASS {s['passed']}/{s['judged']}" if s["judged"] else ""),
        "",
        "| 케이스 | 턴 | 고객 | 봇 | 초 | 자 | 도구 |",
        "|---|---|---|---|---|---|---|",
    ]
    for case in cases:
        for n, t in enumerate(case["results"], 1):
            flags = ("⚠실패 " if t["fallback"] else "") + ("⚠MD " if t["markdown"] else "") + \
                    ("⚠초과 " if t["chars"] > LIMIT_CHARS else "")
            lines.append(f"| {case['id']} | {n} | {one_line(t['q'], 40)} | {flags}{one_line(t['a'], 160)} | "
                         f"{t['sec']} | {t['chars']} | {', '.join(t['tools']) or '-'} |")
        if case.get("verdict"):
            lines.append(f"| {case['id']} | 채점 | 기대: {one_line('; '.join(case['expect']), 60)} | "
                         f"**{case['verdict']}** {one_line(case['reason'], 120)} | | | |")
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("file")
    parser.add_argument("--mode", choices=["inline", "hybrid"], help="KNOWLEDGE_MODE (기본: 환경변수)")
    parser.add_argument("--model", help="MODEL (기본: 환경변수)")
    parser.add_argument("--jobs", type=int, default=4, help="동시에 돌릴 케이스 수 (기본 4)")
    parser.add_argument("--cases", default="", help="돌릴 케이스 번호 (예: 1,3,5)")
    parser.add_argument("--judge", action="store_true", help="기대(=)가 있는 케이스를 모델로 채점")
    parser.add_argument("--judge-model", default="claude-sonnet-5-5")
    parser.add_argument("--resetdata", action="store_true", help="시작 전에 액션 데이터 초기화 (한 번)")
    args = parser.parse_args()

    # agent를 불러오기 전에 정한다 (지식 모드·모델은 불러올 때 읽는다)
    if args.mode:
        os.environ["KNOWLEDGE_MODE"] = args.mode
    if args.model:
        os.environ["MODEL"] = args.model
    os.environ.setdefault("TRANSCRIPT", "0")
    sys.path.insert(0, str(ROOT))
    import logging
    import chat  # noqa: F401  .env를 읽는다 (이미 있는 환경변수는 덮지 않는다)
    logging.getLogger().setLevel(logging.WARNING)
    import agent
    import tools
    import transcript

    cases = parse(Path(args.file).read_text(encoding="utf-8"))
    if args.cases:
        wanted = {int(n) for n in args.cases.split(",") if n.strip()}
        cases = [c for c in cases if c["id"] in wanted]
    if not cases:
        sys.exit("돌릴 케이스가 없다")
    if args.resetdata:
        print("액션 데이터 초기화:", tools.reset_action_data()[:100])

    records: dict[str, dict] = {}
    transcript.record = lambda user_key, **fields: records.__setitem__(user_key, fields)  # 도구·오류만 모은다
    settings = {"when": datetime.now().strftime("%Y-%m-%d %H:%M"), "file": args.file,
                "model": os.getenv("MODEL", "claude-sonnet-5-5"), "mode": os.getenv("KNOWLEDGE_MODE") or "inline",
                "jobs": args.jobs}
    print(f"케이스 {len(cases)}개, 병렬 {args.jobs}, 모델 {settings['model']}, 지식 모드 {settings['mode']}")
    started = time.monotonic()
    with ThreadPoolExecutor(max_workers=max(1, args.jobs)) as pool:
        done = list(pool.map(lambda c: run_case(agent, c, records), cases))
    print(f"실행 {time.monotonic() - started:.0f}초")

    if args.judge:
        for case in done:
            if case["expect"]:
                try:
                    case["verdict"], case["reason"] = judge(case, args.judge_model)
                except Exception as error:
                    case["verdict"], case["reason"] = "ERROR", type(error).__name__

    summary = summarize(done)
    out_dir = ROOT / "logs" / "bench"
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = datetime.now().strftime("%Y%m%d-%H%M%S") + f"-{settings['mode']}"
    text = report(done, summary, settings)
    (out_dir / f"{stem}.md").write_text(text, encoding="utf-8")
    (out_dir / f"{stem}.json").write_text(json.dumps({"settings": settings, "summary": summary, "cases": done},
                                                     ensure_ascii=False, indent=1), encoding="utf-8")
    print(text.split("\n\n")[1])
    for case in done:
        if case.get("verdict") in ("FAIL", "ERROR"):
            print(f"  케이스 {case['id']} {case['verdict']}: {case['reason']}")
    print(f"표: logs/bench/{stem}.md")


if __name__ == "__main__":
    main()
