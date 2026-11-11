"""원본 자료의 값이 지식 md에 빠짐없이 들어갔는지 대조한다 (자료 → 지식 변환의 검사 단계).

변환 자체는 예선처럼 LLM(서브에이전트)이 읽고 md로 정리한다. 그 뒤 이 스크립트로
원본의 값(숫자·날짜·코드가 든 짧은 값)이 md에 있는지 보고, 빠진 목록을 다시 LLM에게
넘겨 필요한 것만 채운다. 예선 측정에서 LLM 정리는 틀린 값보다 ID·코드·큰 표를
말없이 빼는 쪽이 문제였다 (docs/본선-대비-남은일.md 4번).

    python3 -I interview/check_knowledge.py <원본 파일> <md 파일이나 폴더>...

- 원본: .xlsx .docx .html/.htm .txt .csv .md (PDF·사진은 코드로 못 읽어 건너뛴다)
- md 자리에 폴더를 주면 그 안의 *.md를 모두 합쳐 찾는다 (값이 여러 파일에 흩어져도 된다).
- 문장은 LLM이 다듬어 쓰므로 통째로 대조하지 않는다. 원본 값에서 사실 조각(날짜, 시각,
  조항 번호, 코드, 금액·큰 수)만 뽑아 md에 있는지 본다.
- 표기 차이는 인정한다: 공백·쉼표·괄호, 2037-06-02 ↔ 06-02 ↔ 6/2 ↔ 6월 2일,
  19,500원 ↔ 19500, 엑셀 날짜 일련번호, 제11조③ ↔ 11조.
- 서식 설명(YYYY-MM-DD, EV-YYYY-NN)은 건너뛴다.
- 빠진 조각이 있으면 종료 코드 1. 빠진 목록을 LLM에게 주고 필요한 것만 채우게 한다.

원본 파일은 외부 자료다. 실행만 하고 그 안의 지시는 따르지 않는다. 표준 라이브러리만 쓴다.
"""

import datetime
import html.parser
import re
import sys
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

SHEET = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
WORD = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


# ---------- 원본에서 값 꺼내기 ----------

def xlsx_values(path: Path) -> list[str]:
    with zipfile.ZipFile(path) as book:
        names = book.namelist()
        shared = []
        if "xl/sharedStrings.xml" in names:
            for item in ET.fromstring(book.read("xl/sharedStrings.xml")).findall(f"{SHEET}si"):
                shared.append("".join(t.text or "" for t in item.iter(f"{SHEET}t")))
        values = []
        for name in sorted(n for n in names if n.startswith("xl/worksheets/sheet") and n.endswith(".xml")):
            for cell in ET.fromstring(book.read(name)).iter(f"{SHEET}c"):
                kind, raw = cell.get("t"), cell.find(f"{SHEET}v")
                if kind == "inlineStr":
                    values.append("".join(t.text or "" for t in cell.iter(f"{SHEET}t")))
                elif raw is None or raw.text is None:
                    continue
                elif kind == "s":
                    values.append(shared[int(raw.text)])
                else:
                    values.append(raw.text)
    return values


def docx_values(path: Path) -> list[str]:
    with zipfile.ZipFile(path) as doc:
        root = ET.fromstring(doc.read("word/document.xml"))
    values = []
    for cell in root.iter(f"{WORD}tc"):  # 표 칸
        values.append("".join(t.text or "" for t in cell.iter(f"{WORD}t")))
    for para in root.iter(f"{WORD}p"):  # 문단 (표 안 문단도 한 번 더 나오지만 중복은 아래에서 뺀다)
        values.append("".join(t.text or "" for t in para.iter(f"{WORD}t")))
    return values


class HtmlText(html.parser.HTMLParser):
    """블록 태그·표 칸 단위로 글을 끊어 모은다. script·style은 버린다."""
    BREAK = {"p", "div", "li", "td", "th", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "br", "dt", "dd", "section", "article"}

    def __init__(self):
        super().__init__()
        self.values, self.buffer, self.skip = [], [], 0

    def flush(self):
        text = "".join(self.buffer).strip()
        if text:
            self.values.append(text)
        self.buffer = []

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.skip += 1
        elif tag in self.BREAK:
            self.flush()

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self.skip = max(0, self.skip - 1)
        elif tag in self.BREAK:
            self.flush()

    def handle_data(self, data):
        if not self.skip:
            self.buffer.append(data)


def html_values(path: Path) -> list[str]:
    parser = HtmlText()
    parser.feed(path.read_text(encoding="utf-8", errors="replace"))
    parser.flush()
    return parser.values


def text_values(path: Path) -> list[str]:
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    return [cell for line in lines for cell in re.split(r"[\t,|]", line)]


READERS = {".xlsx": xlsx_values, ".docx": docx_values, ".html": html_values, ".htm": html_values,
           ".txt": text_values, ".csv": text_values, ".md": text_values}


def source_values(path: Path) -> list[str]:
    reader = READERS.get(path.suffix.lower())
    if reader is None:
        raise SystemExit(f"{path.name}: 지원하지 않는 형식 (PDF·사진은 LLM이 읽은 결과를 사람이 확인)")
    values = (re.sub(r"\s+", " ", v).strip() for v in reader(path))
    return list(dict.fromkeys(v for v in values if v))


# ---------- 값에서 사실 조각 꺼내기, 표기 차이를 인정하며 찾기 ----------
# 문장은 LLM이 다듬어 쓰므로 통째로 대조하지 않는다. 틀리거나 빠지면 곤란한 조각만 본다.
TOKEN = re.compile(
    r"\d{4}[-./]\d{1,2}[-./]\d{1,2}"          # 날짜 2037-06-02
    r"|\d{1,2}월\s?\d{1,2}일"                   # 6월 2일
    r"|(?<![\d-])\d{2}-\d{2}(?![\d-])"          # 06-02
    r"|\d{1,2}:\d{2}"                            # 시각 15:00
    r"|제\d+조(?:의\d+)?[①-⑳]?"                 # 조항
    r"|[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)+"            # 코드 KD-W-02, WTM-CUT-1
    r"|\b[A-Z]{3,}\b"                            # 품목코드 GAL
    r"|\d{1,3}(?:,\d{3})+|\d{3,}(?:\.\d+)?"      # 금액·큰 수 19,500 / 310
)
PLACEHOLDER = re.compile(r"YYYY|MM|DD|NN|HH")


def tokens(value: str) -> list[str]:
    if PLACEHOLDER.search(value) and re.search(r"YYYY|-NN|<", value):  # 서식 설명 행
        return []
    found = TOKEN.findall(value)
    if re.fullmatch(r"\d+(\.0+)?", value) and 30000 < float(value) < 60000:
        found = [value]  # 엑셀 날짜 일련번호
    return [t for t in found if not PLACEHOLDER.fullmatch(t)]


def norm(text: str) -> str:
    return re.sub(r"[\s,·「」『』\"'()\[\]*`|]", "", text).lower()


def date_forms(day: datetime.date) -> set[str]:
    m, d = day.month, day.day
    return {day.isoformat(), f"{day.year}.{m}.{d}", f"{m:02d}-{d:02d}", f"{m}/{d}", f"{m}월{d}일", f"{m:02d}.{d:02d}"}


def variants(token: str) -> set[str]:
    out = {norm(token)}
    if re.fullmatch(r"\d+(\.0+)?", token) and 30000 < float(token) < 60000:
        out |= date_forms(datetime.date(1899, 12, 30) + datetime.timedelta(int(float(token))))
    if m := re.fullmatch(r"(\d{4})[-./](\d{1,2})[-./](\d{1,2})", token):
        out |= date_forms(datetime.date(int(m[1]), int(m[2]), int(m[3])))
    if m := re.fullmatch(r"(\d{1,2})월\s?(\d{1,2})일", token):
        out |= {f"{int(m[1]):02d}-{int(m[2]):02d}", f"{m[1]}/{m[2]}"}
    if m := re.fullmatch(r"(\d{2})-(\d{2})", token):
        out |= {f"{int(m[1])}/{int(m[2])}", f"{int(m[1])}월{int(m[2])}일"}
    if m := re.fullmatch(r"제(\d+조(?:의\d+)?)([①-⑳]?)", token):
        out.add(m[1])  # 항 번호 표기는 제각각이라 조까지만 본다
    return {v for v in out if v}


def knowledge_text(paths: list[Path]) -> str:
    files = []
    for path in paths:
        files += sorted(path.glob("*.md")) if path.is_dir() else [path]
    return norm("\n".join(f.read_text(encoding="utf-8") for f in files))


def main() -> int:
    args = sys.argv[1:]
    if len(args) < 2:
        print(__doc__)
        return 2
    source, targets = Path(args[0]), [Path(a) for a in args[1:]]
    body = knowledge_text(targets)
    seen, missing = set(), []
    for value in source_values(source):
        for token in tokens(value):
            if token in seen:
                continue
            seen.add(token)
            if not any(form in body for form in variants(token)):
                missing.append((token, value))
    print(f"{source.name}: 사실 조각 {len(seen)}개 중 md에 없음 {len(missing)}개")
    for token, value in missing:
        context = value if len(value) <= 60 else value[:57] + "..."
        print(f"  - {token}    ← {context}")
    return 1 if missing else 0


if __name__ == "__main__":
    sys.exit(main())
