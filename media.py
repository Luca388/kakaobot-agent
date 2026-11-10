"""메시지 속 링크(사진·음성·파일)를 서버가 직접 받아 Claude가 읽을 수 있는 형태로 바꾼다.

예선 실패 원인: 카톡 사진·음성은 링크로 온다. 링크를 그대로 Claude 이미지 URL 블록으로 넘겼더니
Claude가 링크를 못 열거나(403·만료) 이미지가 아니어서(음성 등) 요청 전체가 400으로 거부됐다.

이제는:
- 서버가 링크를 받아 파일 첫 바이트(시그니처)와 Content-Type으로 종류를 판별한다.
- 이미지(jpeg·png·gif·webp, 5MB 이하) → base64 이미지 블록
- PDF → base64 문서 블록
- 음성·영상·기타·받기 실패 → 블록 없이 "[첨부 n: 음성 메시지, 내용 확인 불가]" 같은 설명 글
- 링크 자리는 본문에서 "[첨부 n: …]"로 바꾼다 (모델이 열 수 없는 링크를 근거로 삼지 않게).

로그에는 종류·호스트·Content-Type·크기·상태만 남긴다. 링크 전체와 본문은 남기지 않는다.
표준 라이브러리만 쓴다.
"""

import base64
import ipaddress
import logging
import os
import re
import socket
import time
import urllib.error
import urllib.request
from urllib.parse import urlparse

logger = logging.getLogger(__name__)

URL = re.compile(r"https?://[^\s<>\"'\]\)]+")
MAX_LINKS = 3               # 한 메시지에서 받아 볼 링크 수
FETCH_TIMEOUT = 5           # 링크 하나당 (초)
TOTAL_BUDGET = 10           # 한 메시지의 링크 받기에 쓸 최대 시간 (초). 응답 제한 45초 안에 들어가야 한다
MAX_BYTES = 20 * 1024 * 1024
MAX_IMAGE_BYTES = 5 * 1024 * 1024   # Claude API 이미지 한도
USER_AGENT = "Mozilla/5.0 (compatible; kakaobot-media/1.0)"
# 내부 주소(메타데이터 서버, 사설망, localhost)는 받지 않는다. 테스트에서만 1로 켠다.
ALLOW_PRIVATE = os.getenv("MEDIA_ALLOW_PRIVATE") == "1"

IMAGE_TYPES = {"image/jpeg", "image/png", "image/gif", "image/webp"}
LABEL = {"image": "사진", "pdf": "PDF 문서", "audio": "음성 메시지", "video": "동영상",
         "zip": "압축 파일", "html": "웹 페이지", "file": "파일"}


def sniff(data: bytes, content_type: str) -> tuple[str, str]:
    """(종류, MIME)를 돌려준다. 파일 시그니처를 Content-Type보다 우선한다."""
    head = data[:16]
    if head.startswith(b"\xff\xd8\xff"):
        return "image", "image/jpeg"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image", "image/png"
    if head.startswith((b"GIF87a", b"GIF89a")):
        return "image", "image/gif"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image", "image/webp"
    if head.startswith(b"%PDF"):
        return "pdf", "application/pdf"
    if head[:4] == b"RIFF" and head[8:12] == b"WAVE":
        return "audio", "audio/wav"
    if head.startswith((b"ID3", b"OggS", b"#!AMR", b"fLaC")) or head[:2] in (b"\xff\xfb", b"\xff\xf3", b"\xff\xf2", b"\xff\xf1", b"\xff\xf9"):
        return "audio", content_type or "audio/mpeg"
    if head[4:8] == b"ftyp":
        brand = head[8:12]
        if brand in (b"M4A ", b"M4B ", b"mp4a"):
            return "audio", "audio/mp4"
        if content_type.startswith("audio/"):
            return "audio", content_type
        return "video", content_type or "video/mp4"
    if head.startswith(b"PK\x03\x04"):
        return "zip", "application/zip"
    lowered = data[:512].lower()
    if b"<html" in lowered or b"<!doctype html" in lowered:
        return "html", "text/html"
    for prefix, kind in (("image/", "image"), ("audio/", "audio"), ("video/", "video")):
        if content_type.startswith(prefix):
            return (kind if kind != "image" or content_type in IMAGE_TYPES else "file"), content_type
    return "file", content_type or "application/octet-stream"


def public_host(url: str) -> bool:
    """호스트가 가리키는 모든 IP가 공인 주소일 때만 True."""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return False
    if ALLOW_PRIVATE:
        return True
    try:
        infos = socket.getaddrinfo(parsed.hostname, parsed.port or (443 if parsed.scheme == "https" else 80))
    except (socket.gaierror, UnicodeError, ValueError):
        return False
    return all(ipaddress.ip_address(info[4][0].split("%")[0]).is_global for info in infos)


class CheckedRedirect(urllib.request.HTTPRedirectHandler):
    """리다이렉트로 내부 주소에 가는 것도 막는다."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not public_host(newurl):
            raise urllib.error.HTTPError(newurl, 451, "blocked redirect", headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


OPENER = urllib.request.build_opener(CheckedRedirect)


def fetch(url: str, timeout: float) -> tuple[bytes | None, str, int]:
    """(내용, Content-Type, 상태 코드). 실패하면 내용은 None. 상태 -451은 내부 주소라 막음."""
    if not public_host(url):
        return None, "", -451
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with OPENER.open(request, timeout=timeout) as response:
            content_type = (response.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            data = response.read(MAX_BYTES + 1)
            if len(data) > MAX_BYTES:
                return None, content_type, -413
            return data, content_type, response.status
    except urllib.error.HTTPError as error:
        return None, "", error.code
    except Exception as error:  # 시간 초과, DNS, 연결 실패
        logger.info("첨부 받기 실패; error=%s", type(error).__name__)
        return None, "", 0


def prepare(text: str) -> tuple[list | str, str, int]:
    """(모델에 넘길 content, 블록을 뺀 글 버전, 넣은 미디어 블록 수).

    블록을 뺀 글 버전은 미디어가 든 요청이 거부됐을 때 다시 보내는 용도다.
    """
    urls = list(dict.fromkeys(URL.findall(text)))[:MAX_LINKS]
    if not urls:
        return text, text, 0
    started = time.monotonic()
    blocks, labels = [], {}
    for index, url in enumerate(urls, 1):
        remaining = TOTAL_BUDGET - (time.monotonic() - started)
        host = urlparse(url).hostname or "?"
        if remaining < 1:
            labels[url] = f"[첨부 {index}: 시간이 부족해 확인하지 못함]"
            continue
        data, content_type, status = fetch(url, min(FETCH_TIMEOUT, remaining))
        if data is None:
            labels[url] = f"[첨부 {index}: 파일을 열 수 없음]"
            logger.info("첨부; n=%d host=%s status=%d kind=unavailable", index, host, status)
            continue
        kind, mime = sniff(data, content_type)
        logger.info("첨부; n=%d host=%s status=%d type=%s kind=%s bytes=%d",
                    index, host, status, content_type or "-", kind, len(data))
        label = LABEL[kind]
        if kind == "image" and len(data) <= MAX_IMAGE_BYTES:
            blocks.append({"type": "image", "source": {"type": "base64", "media_type": mime,
                                                       "data": base64.standard_b64encode(data).decode()}})
            labels[url] = f"[첨부 {index}: {label}, 위 이미지 {len(blocks)}번]"
        elif kind == "pdf":
            blocks.append({"type": "document", "source": {"type": "base64", "media_type": mime,
                                                          "data": base64.standard_b64encode(data).decode()}})
            labels[url] = f"[첨부 {index}: {label}, 위 문서 {len(blocks)}번]"
        elif kind == "image":
            labels[url] = f"[첨부 {index}: {label}, 너무 커서 내용 확인 불가]"
        elif kind == "html":
            labels[url] = f"[첨부 {index}: 링크({host}), 내용 확인 불가]"
        else:
            labels[url] = f"[첨부 {index}: {label}, 내용 확인 불가]"

    def relabel(with_blocks: bool) -> str:
        def swap(match):
            label = labels.get(match.group(0))
            if label and not with_blocks:
                label = re.sub(r", 위 (이미지|문서) \d+번", ", 내용 확인 불가", label)
            return label or match.group(0)
        return URL.sub(swap, text).strip()

    text_only = relabel(False)
    if not blocks:
        return text_only, text_only, 0
    return blocks + [{"type": "text", "text": relabel(True)}], text_only, len(blocks)
