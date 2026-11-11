"""첨부 링크 처리와 미디어 거부 시 재시도 테스트. API 키 없이 돈다.

    .venv/bin/python -m unittest tests/test_media.py -v
"""

import functools
import http.server
import os
import struct
import sys
import tempfile
import threading
import unittest
import zlib
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("MEDIA_ALLOW_PRIVATE", "1")  # 테스트 서버가 127.0.0.1이다
os.environ.setdefault("TRANSCRIPT", "0")  # 테스트 대화는 기록하지 않는다
os.environ.setdefault("STT", "0")  # 기본은 실제 Google 호출 없이. 받아쓰기는 SttTest에서 가짜로 확인

import anthropic  # noqa: E402

import agent  # noqa: E402
import media  # noqa: E402


def tiny_png() -> bytes:
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"\x00\xff\x00\x00")) + chunk(b"IEND", b""))


FILES = {
    "photo.png": tiny_png(),
    "photo-no-ext": b"\xff\xd8\xff\xe0" + os.urandom(500),
    "doc.pdf": b"%PDF-1.4\n" + os.urandom(500),
    "voice.m4a": b"\x00\x00\x00\x20ftypM4A \x00\x00\x00\x00" + os.urandom(500),
    "voice.mp3": b"ID3\x04\x00" + os.urandom(500),
    "clip.mp4": b"\x00\x00\x00\x20ftypisom\x00\x00\x02\x00" + os.urandom(500),
    "big.jpg": b"\xff\xd8\xff\xe0" + os.urandom(media.MAX_IMAGE_BYTES + 10),
    "page.html": b"<!doctype html><html><body>hi</body></html>",
    "pack.zip": b"PK\x03\x04" + os.urandom(500),
}


class Handler(http.server.SimpleHTTPRequestHandler):
    def do_GET(self):
        if self.path.startswith("/forbidden"):
            self.send_error(403)
            return
        super().do_GET()

    def log_message(self, *args):
        pass


class MediaTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        media.ALLOW_PRIVATE = True  # 다른 테스트 파일이 media를 먼저 불러왔을 수 있다
        cls.folder = tempfile.TemporaryDirectory()
        for name, data in FILES.items():
            Path(cls.folder.name, name).write_bytes(data)
        handler = functools.partial(Handler, directory=cls.folder.name)
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.server.server_port}/"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.folder.cleanup()

    def prepare(self, text):
        return media.prepare(text.replace("BASE/", self.base))

    def test_plain_text_untouched(self):
        self.assertEqual(media.prepare("100400001이요. 환불해 주세요"), ("100400001이요. 환불해 주세요", "100400001이요. 환불해 주세요", 0))

    def test_image_becomes_base64_block(self):
        content, text_only, count = self.prepare("사진 보내요 BASE/photo.png 물러졌어요")
        self.assertEqual(count, 1)
        self.assertEqual(content[0]["type"], "image")
        self.assertEqual(content[0]["source"]["type"], "base64")
        self.assertEqual(content[0]["source"]["media_type"], "image/png")
        self.assertIn("[첨부 1: 사진, 위 이미지 1번]", content[-1]["text"])
        self.assertNotIn("http", content[-1]["text"])
        self.assertEqual(text_only, "사진 보내요 [첨부 1: 사진, 내용 확인 불가] 물러졌어요")

    def test_image_detected_by_signature_without_extension(self):
        content, _, count = self.prepare("BASE/photo-no-ext")
        self.assertEqual((count, content[0]["source"]["media_type"]), (1, "image/jpeg"))

    def test_pdf_becomes_document_block(self):
        content, _, count = self.prepare("계약서 BASE/doc.pdf")
        self.assertEqual((count, content[0]["type"]), (1, "document"))

    def test_audio_video_zip_html_become_text_only(self):
        for name, label in (("voice.m4a", "음성 메시지"), ("voice.mp3", "음성 메시지"), ("clip.mp4", "동영상"),
                            ("pack.zip", "압축 파일"), ("page.html", "링크(127.0.0.1)")):
            with self.subTest(name=name):
                content, text_only, count = self.prepare(f"이거요 BASE/{name}")
                self.assertEqual(count, 0)
                self.assertIsInstance(content, str)
                self.assertIn(label, content)
                self.assertNotIn("http", content)

    def test_oversized_image_not_sent(self):
        content, _, count = self.prepare("BASE/big.jpg")
        self.assertEqual(count, 0)
        self.assertIn("너무 커서", content)

    def test_forbidden_and_unreachable_links(self):
        content, _, count = self.prepare("BASE/forbidden/x.jpg 그리고 http://127.0.0.1:9/none.png")
        self.assertEqual(count, 0)
        self.assertEqual(content.count("파일을 열 수 없음"), 2)

    def test_several_links_and_limit(self):
        text = " ".join(f"BASE/{n}" for n in ("photo.png", "voice.m4a", "doc.pdf", "clip.mp4"))
        content, _, count = self.prepare(text)
        self.assertEqual(count, 2)  # 사진, PDF. 4번째 링크는 MAX_LINKS(3) 밖이라 받지 않는다
        self.assertIn("[첨부 2: 음성 메시지, 내용 확인 불가]", content[-1]["text"])
        self.assertIn("clip.mp4", content[-1]["text"])


class SttTest(MediaTest):
    """받아쓰기 결과에 따라 음성 첨부 설명이 바뀌는지. transcribe는 가짜로 바꾼다."""

    def setUp(self):
        self.original = (media.STT_ENABLED, media.transcribe)
        media.STT_ENABLED = True
        media.transcribe = lambda data, timeout: None  # 물려받은 MediaTest 테스트가 실제 Google을 부르지 않게

    def tearDown(self):
        media.STT_ENABLED, media.transcribe = self.original

    def test_transcript_goes_into_text(self):
        media.transcribe = lambda data, timeout: '수박이 깨져서 "왔어요"'
        content, text_only, count = self.prepare("음성이요 BASE/voice.m4a")
        self.assertEqual(count, 0)
        self.assertEqual(content, "음성이요 [첨부 1: 음성 메시지, 받아쓴 내용: \"수박이 깨져서 '왔어요'\"]")
        self.assertEqual(text_only, content)  # 미디어 거부 재시도 때도 받아쓴 내용은 남는다

    def test_failure_and_silence(self):
        media.transcribe = lambda data, timeout: None
        self.assertIn("음성 메시지, 내용 확인 불가", self.prepare("BASE/voice.mp3")[0])
        media.transcribe = lambda data, timeout: ""
        self.assertIn("알아들을 수 있는 말 없음", self.prepare("BASE/voice.mp3")[0])

    def test_video_not_transcribed(self):
        media.transcribe = lambda data, timeout: self.fail("영상은 받아쓰지 않는다")
        self.assertIn("동영상, 내용 확인 불가", self.prepare("BASE/clip.mp4")[0])


def fake_response(stop_reason, blocks):
    usage = SimpleNamespace(cache_read_input_tokens=0, cache_creation_input_tokens=0, input_tokens=1, output_tokens=1)
    return SimpleNamespace(stop_reason=stop_reason, content=blocks, usage=usage)


def bad_request(message):
    error = anthropic.BadRequestError.__new__(anthropic.BadRequestError)
    error.message, error.status_code = message, 400
    return error


class FakeClient:
    """미디어 블록이 있으면 400, 없으면 정상 응답. 도구를 쓰는 시나리오도 흉내 낸다."""

    def __init__(self, tool_first=False):
        self.calls, self.tool_first = [], tool_first
        self.messages = self

    def with_options(self, **kwargs):
        return self

    def create(self, **params):
        self.calls.append(list(params["messages"]))  # 에이전트가 같은 리스트에 계속 덧붙이므로 복사
        user = params["messages"][-1]["content"] if not self.tool_first else params["messages"][0]["content"]
        if self.tool_first and len(self.calls) == 1:
            return fake_response("tool_use", [SimpleNamespace(type="tool_use", id="t1", name="lookup", input={})])
        if isinstance(user, list) and any(b.get("type") == "image" for b in user if isinstance(b, dict)):
            raise bad_request("Could not process image")
        return fake_response("end_turn", [SimpleNamespace(type="text", text="확인했습니다.")])


class PrivateAddressTest(unittest.TestCase):
    def test_internal_addresses_blocked(self):
        original = media.ALLOW_PRIVATE
        media.ALLOW_PRIVATE = False
        try:
            for url in ("http://127.0.0.1/a.png", "http://169.254.169.254/computeMetadata/v1/",
                        "http://metadata.google.internal/", "http://10.0.0.5/x.jpg", "http://[::1]/x.png",
                        "ftp://example.com/a.png"):
                with self.subTest(url=url):
                    self.assertFalse(media.public_host(url))
                    self.assertEqual(media.fetch(url, 1)[2], -451)
        finally:
            media.ALLOW_PRIVATE = original


class RetryTest(unittest.TestCase):
    def setUp(self):
        self.original_client, self.original_prepare, self.original_tool = agent._get_client, media.prepare, agent.run_tool
        image = {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "AAAA"}}
        media.prepare = lambda text: ([image, {"type": "text", "text": "[첨부 1: 사진, 위 이미지 1번]"}],
                                      "[첨부 1: 사진, 내용 확인 불가]", 1)
        self.tool_runs = 0

        def run_tool(name, args, ctx):
            self.tool_runs += 1
            return "ok"
        agent.run_tool = run_tool

    def tearDown(self):
        agent._get_client, media.prepare, agent.run_tool = self.original_client, self.original_prepare, self.original_tool
        agent.reset("test")

    def test_media_rejected_then_text_retry(self):
        client = FakeClient()
        agent._get_client = lambda: client
        self.assertEqual(agent.reply("test", "사진 링크"), "확인했습니다.")
        self.assertEqual(len(client.calls), 2)
        self.assertEqual(client.calls[1][-1]["content"], "[첨부 1: 사진, 내용 확인 불가]")

    def test_retry_keeps_tool_results_and_does_not_rerun_tools(self):
        client = FakeClient(tool_first=True)
        agent._get_client = lambda: client
        self.assertEqual(agent.reply("test", "사진 링크"), "확인했습니다.")
        self.assertEqual(self.tool_runs, 1)
        last = client.calls[-1]
        self.assertEqual(last[0]["content"], "[첨부 1: 사진, 내용 확인 불가]")
        self.assertEqual(last[-1]["content"][0]["type"], "tool_result")


if __name__ == "__main__":
    unittest.main()
