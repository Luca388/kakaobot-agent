"""지식 md를 시스템 프롬프트에 붙이는 방식. 표준 라이브러리만 쓴다.

KNOWLEDGE_MODE (환경변수):
- inline (기본): knowledge/*.md를 전부 시스템 프롬프트에 붙인다. 예선 방식.
- hybrid: knowledge/core.txt에 적은 파일만 붙이고, 나머지는 목록(파일 이름·제목)만 보여 준다.
  나머지는 search_knowledge(단락 검색)·read_knowledge(파일 읽기) 도구로 필요할 때 읽는다.
  core.txt가 없거나 비면 전부 검색이다.
  KNOWLEDGE_PREFETCH(기본 3): 고객 메시지로 미리 검색한 단락 n개를 캐시 밖 system 블록에 붙인다.
  도구를 한 번 덜 부르게 해 응답 시간을 줄인다. 0이면 끈다.

검색은 BM25. 한국어 형태소 분석기가 없으니 한글은 글자 2개씩(bigram), 영문·숫자는 단어 단위로 자른다.
"""

import json
import logging
import math
import os
import re
from collections import Counter
from pathlib import Path

logger = logging.getLogger(__name__)
DIR = Path(__file__).parent / "knowledge"
CORE_FILE = DIR / "core.txt"
CHUNK_CHARS = 1000  # 검색 단위 단락의 대략 최대 길이
SEARCH_RESULT_CHARS = 4500  # 검색 결과 한 번에 돌려주는 글자 수 상한
READ_CHARS = 15000  # read_knowledge 한 번에 돌려주는 글자 수 상한
WORD = re.compile(r"[0-9a-z]+|[가-힣]+")


def mode() -> str:
    return "hybrid" if os.getenv("KNOWLEDGE_MODE", "").strip().lower() == "hybrid" else "inline"


def prefetch_count() -> int:
    try:
        return max(0, int(os.getenv("KNOWLEDGE_PREFETCH", "3")))
    except ValueError:
        return 3


def tokens(text: str) -> list[str]:
    out = []
    for word in WORD.findall(text.lower()):
        if "가" <= word[0] <= "힣" and len(word) > 1:
            out.extend(word[i:i + 2] for i in range(len(word) - 1))
        else:
            out.append(word)
    return out


def title(text: str) -> str:
    for line in text.splitlines():
        if line.strip():
            return line.lstrip("#").strip()[:100]
    return ""


def chunks(name: str, text: str) -> list[dict]:
    """제목(#) 단위로 자르고, 길면 빈 줄(단락)·줄 단위로 더 자른다. 각 조각 앞에 제목 경로를 붙인다."""
    sections, heads, lines = [], [], []

    def flush():
        body = "\n".join(lines).strip()
        if body:
            sections.append((" > ".join(h for _, h in heads), body))
        lines.clear()

    for line in text.splitlines():
        match = re.match(r"^(#{1,6})\s+(.*)", line)
        if match:
            flush()
            level = len(match.group(1))
            heads[:] = [(lv, h) for lv, h in heads if lv < level] + [(level, match.group(2).strip())]
        else:
            lines.append(line)
    flush()

    out = []
    for head, body in sections:
        pieces, current = [], ""
        for para in re.split(r"\n\s*\n", body):
            parts = [para] if len(para) <= CHUNK_CHARS else para.splitlines()
            for part in parts:
                if current and len(current) + len(part) > CHUNK_CHARS:
                    pieces.append(current)
                    current = ""
                current = f"{current}\n{part}" if current else part
        if current:
            pieces.append(current)
        out.extend({"file": name, "head": head, "text": p.strip()} for p in pieces if p.strip())
    return out


class Index:
    def __init__(self, files: dict[str, str]):
        self.files = files
        self.chunks = [c for name, text in files.items() for c in chunks(name, text)]
        self.counts = [Counter(tokens(c["head"] + " " + c["text"])) for c in self.chunks]
        self.lengths = [sum(c.values()) for c in self.counts]
        self.avg = sum(self.lengths) / len(self.lengths) if self.lengths else 1
        df = Counter(t for c in self.counts for t in c)
        n = len(self.chunks)
        self.idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}

    def search(self, query: str, k: int = 5, file: str = "") -> list[tuple[float, dict]]:
        terms = Counter(tokens(query))
        scored = []
        for i, (chunk, count) in enumerate(zip(self.chunks, self.counts)):
            if file and chunk["file"] != file:
                continue
            score = 0.0
            for term, q in terms.items():
                tf = count.get(term, 0)
                if tf:
                    score += q * self.idf[term] * tf * 2.2 / (tf + 1.2 * (0.25 + 0.75 * self.lengths[i] / self.avg))
            if score > 0:
                scored.append((score, chunk))
        scored.sort(key=lambda s: -s[0])
        return scored[:k]


def _read_dir() -> dict[str, str]:
    return {p.name: p.read_text(encoding="utf-8") for p in sorted(DIR.glob("*.md"))}


def core_names() -> list[str]:
    if not CORE_FILE.exists():
        return []
    names = []
    for line in CORE_FILE.read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            names.append(line if line.endswith(".md") else line + ".md")
    return names


def _wrap(name: str, text: str) -> str:
    return f"<knowledge file=\"{name}\">\n{text}\n</knowledge>"


_index: Index | None = None


def load() -> str:
    """시스템 프롬프트의 지식 부분을 만든다. hybrid면 검색 색인도 새로 만든다."""
    global _index
    files = _read_dir()
    if mode() != "hybrid":
        _index = None
        logger.info("지식 모드 inline; files=%d chars=%d", len(files), sum(map(len, files.values())))
        return "\n\n".join(_wrap(n, t) for n, t in files.items())

    core = core_names()
    missing = [n for n in core if n not in files]
    if missing:
        logger.warning("core.txt에 없는 파일; %s", ", ".join(missing))
    inline = {n: t for n, t in files.items() if n in core}
    rest = {n: t for n, t in files.items() if n not in core}
    _index = Index(rest)
    logger.info("지식 모드 hybrid; inline=%d(%d자) search=%d(%d자) chunks=%d",
                len(inline), sum(map(len, inline.values())), len(rest), sum(map(len, rest.values())),
                len(_index.chunks))
    parts = [_wrap(n, t) for n, t in inline.items()]
    if rest:
        listing = "\n".join(f"- {n}: {title(t)}" for n, t in rest.items())
        parts.append(
            "<knowledge_index>\n"
            "아래 파일은 프롬프트에 붙어 있지 않다. 내용은 search_knowledge(단락 검색)와 read_knowledge(파일 전체)로 읽는다. "
            "도구로 읽은 내용도 <knowledge>와 똑같이 근거로 쓴다.\n"
            "- 답에 필요한 사실이 위 <knowledge>에 없으면 추측하지 말고 먼저 검색한다. 상품명·코드·규정 이름·날짜 같은 핵심어로 찾는다.\n"
            "- 검색 결과가 잘렸거나 표·조항 전체가 필요하면 read_knowledge로 그 파일을 읽는다.\n"
            "- 자동 검색 결과(<retrieved>)가 있으면 먼저 본다. 관련 없을 수 있으니 맞는 것만 쓴다.\n"
            "- 찾아도 없는 사실은 지어내지 않는다.\n"
            f"{listing}\n"
            "</knowledge_index>"
        )
    return "\n\n".join(parts)


def _format(results: list[tuple[float, dict]], limit: int) -> str:
    out, used = [], 0
    for _, chunk in results:
        block = f"[{chunk['file']} > {chunk['head']}]\n{chunk['text']}"
        if out and used + len(block) > limit:
            break
        out.append(block[:limit])
        used += len(block)
    return "\n\n".join(out)


def prefetch(query: str) -> str:
    """고객 메시지로 미리 찾은 단락. hybrid가 아니거나 결과가 없으면 빈 문자열."""
    k = prefetch_count()
    if _index is None or not k or not query.strip():
        return ""
    found = _format(_index.search(query, k), SEARCH_RESULT_CHARS)
    return f"<retrieved>\n{found}\n</retrieved>" if found else ""


def _name(value) -> str:
    name = str(value or "").strip()
    return name if not name or name.endswith(".md") else name + ".md"


def _search_tool(args, ctx) -> str:
    if _index is None:
        return json.dumps({"error": "검색 색인이 없습니다 (KNOWLEDGE_MODE=hybrid가 아님)"}, ensure_ascii=False)
    file = _name(args.get("file"))
    if file and file not in _index.files:
        return json.dumps({"error": f"없는 파일: {file}", "files": list(_index.files)}, ensure_ascii=False)
    k = min(max(int(args.get("k") or 5), 1), 10)
    found = _format(_index.search(str(args.get("query", "")), k, file), SEARCH_RESULT_CHARS)
    return found or json.dumps({"result": "검색 결과 없음. 다른 핵심어로 찾거나 read_knowledge로 파일을 읽는다."},
                               ensure_ascii=False)


def _read_tool(args, ctx) -> str:
    files = _index.files if _index is not None else {}
    name = _name(args.get("file"))
    if name not in files:
        return json.dumps({"error": f"없는 파일: {name}", "files": list(files)}, ensure_ascii=False)
    text = files[name]
    if len(text) > READ_CHARS:
        return text[:READ_CHARS] + f"\n…(잘림: 전체 {len(text)}자. 뒷부분은 search_knowledge에 file을 주어 찾는다)"
    return text


TOOL_SPECS = [
    {
        "name": "search_knowledge",
        "description": "knowledge_index에 있는 지식 파일에서 질문과 관련된 단락을 찾는다 (키워드 검색). "
                       "상품명·코드·규정 이름·날짜·금액 같은 핵심어를 넣는다. file을 주면 그 파일 안에서만 찾는다.",
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "찾을 핵심어 (여러 개는 띄어 쓴다)"},
                "file": {"type": "string", "description": "파일 이름 (선택, 예: 배송-정책.md)"},
                "k": {"type": "integer", "description": "돌려받을 단락 수 (기본 5, 최대 10)"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "read_knowledge",
        "description": "knowledge_index에 있는 지식 파일 하나를 통째로 읽는다. 표·조항 전체가 필요할 때 쓴다.",
        "input_schema": {
            "type": "object",
            "properties": {"file": {"type": "string", "description": "파일 이름 (예: 배송-정책.md)"}},
            "required": ["file"],
        },
    },
]
HANDLERS = {"search_knowledge": _search_tool, "read_knowledge": _read_tool}
