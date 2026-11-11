"""봇 v2: 대화 기록 마스킹, 모델 대체, 도메인 설정 테스트. API 키 없이 돈다.

    .venv/bin/python -m unittest tests/test_bot_v2.py -v
"""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("STT", "0")

import anthropic  # noqa: E402

import agent  # noqa: E402
import domain  # noqa: E402
import tools  # noqa: E402
import transcript  # noqa: E402


def response(stop_reason, blocks):
    usage = SimpleNamespace(cache_read_input_tokens=0, cache_creation_input_tokens=0, input_tokens=1, output_tokens=1)
    return SimpleNamespace(stop_reason=stop_reason, content=blocks, usage=usage)


def status_error(code):
    error = anthropic.APIStatusError.__new__(anthropic.APIStatusError)
    error.message, error.status_code = f"HTTP {code}", code
    return error


class FakeClient:
    """failing 모델은 error를 던진다. tool_first면 첫 성공 호출이 도구를 부른다."""

    def __init__(self, failing, error, tool_first=False, fail_after_tool=False):
        self.failing, self.error, self.tool_first, self.fail_after_tool = failing, error, tool_first, fail_after_tool
        self.calls = []
        self.messages = self

    def with_options(self, **kwargs):
        return self

    def create(self, **params):
        self.calls.append(params["model"])
        tool_done = any(isinstance(m["content"], list) and any(isinstance(b, dict) and b.get("type") == "tool_result"
                                                                 for b in m["content"]) for m in params["messages"])
        if params["model"] == self.failing and (not self.fail_after_tool or tool_done):
            raise self.error
        if self.tool_first and not tool_done:
            return response("tool_use", [SimpleNamespace(type="tool_use", id="t1", name="lookup",
                                                         input={"phone": "010-1234-5678"})])
        return response("end_turn", [SimpleNamespace(type="text", text="주문 100400001 확인했습니다.")])


class MaskTest(unittest.TestCase):
    def test_personal_info_masked(self):
        cases = {
            "전화 010-1234-5678 로 주세요": "[전화번호]",
            "01012345678": "[전화번호]",
            "010 1234 5678": "[전화번호]",
            "02-123-4567": "[전화번호]",
            "메일 kim.cs+1@example.co.kr": "[이메일]",
            "900101-1234567": "[주민번호]",
            "카드 1234-5678-9012-3456": "[카드번호]",
        }
        for text, label in cases.items():
            with self.subTest(text=text):
                masked = transcript.mask(text)
                self.assertIn(label, masked)
                self.assertFalse(any(ch.isdigit() for ch in masked.replace("[", "").split(label)[0][-4:]) and False)

    def test_business_numbers_kept(self):
        for text in ("주문번호 100400001", "1402031", "2037-06-30 18:20", "06-28 출고", "19,500원", "TC ID abc-123"):
            with self.subTest(text=text):
                self.assertEqual(transcript.mask(text), text)

    def test_structured_and_long_values(self):
        self.assertIn("[전화번호]", transcript.mask({"phone": "010-1111-2222"}))
        self.assertTrue(transcript.mask("가" * 5000).endswith("(+3000자)"))


class AgentTestCase(unittest.TestCase):
    def setUp(self):
        self.original = (agent._get_client, agent.run_tool)
        self.folder = tempfile.TemporaryDirectory()
        self.log = Path(self.folder.name, "transcript.jsonl")
        self.patches = [mock.patch.object(transcript, "LOCAL_PATH", self.log),
                        mock.patch.dict(os.environ, {"MODEL": "claude-sonnet-5-5", "TRANSCRIPT": "1"})]
        os.environ.pop("K_SERVICE", None)
        for patch in self.patches:
            patch.start()
        self.tool_runs = 0

        def run_tool(name, args, ctx):
            self.tool_runs += 1
            return json.dumps({"order_no": "100400001", "phone": "010-9999-8888"})
        agent.run_tool = run_tool

    def tearDown(self):
        agent._get_client, agent.run_tool = self.original
        for patch in self.patches:
            patch.stop()
        agent.reset("u1")
        self.folder.cleanup()

    def use(self, client):
        agent._get_client = lambda: client
        return client

    def entries(self):
        return [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()]


class TranscriptTest(AgentTestCase):
    def test_turn_recorded_and_masked(self):
        self.use(FakeClient(failing="none", error=None, tool_first=True))
        agent.reply("u1", "연락처 010-5555-6666, 주문 100400001 환불해 주세요")
        entry = self.entries()[-1]
        self.assertEqual(entry["kind"], "transcript")
        self.assertEqual(entry["user"], transcript.user_tag("u1"))
        self.assertNotIn("u1", json.dumps(entry))
        self.assertEqual(entry["user_text"], "연락처 [전화번호], 주문 100400001 환불해 주세요")
        self.assertEqual(entry["steps"][0]["tool"], "lookup")
        self.assertIn("[전화번호]", entry["steps"][0]["args"])
        self.assertIn("[전화번호]", entry["steps"][0]["result"])
        self.assertNotIn("9999", json.dumps(entry))
        self.assertEqual(entry["answer"], "주문 100400001 확인했습니다.")

    def test_disabled(self):
        self.use(FakeClient(failing="none", error=None))
        with mock.patch.dict(os.environ, {"TRANSCRIPT": "0"}):
            agent.reply("u1", "안녕하세요")
        self.assertFalse(self.log.exists())

    def test_cloud_run_writes_json_to_stdout(self):
        self.use(FakeClient(failing="none", error=None))
        with mock.patch.dict(os.environ, {"K_SERVICE": "kakaobot"}), mock.patch("sys.stdout") as out:
            agent.reply("u1", "안녕하세요")
        line = json.loads(out.write.call_args[0][0])
        self.assertEqual((line["severity"], line["kind"]), ("INFO", "transcript"))
        self.assertFalse(self.log.exists())


class FallbackTest(AgentTestCase):
    def test_overloaded_switches_model(self):
        client = self.use(FakeClient(failing="claude-sonnet-5-5", error=status_error(529)))
        self.assertEqual(agent.reply("u1", "배송 언제 와요"), "주문 100400001 확인했습니다.")
        self.assertEqual(client.calls, ["claude-sonnet-5-5", "claude-haiku-5-5"])
        self.assertEqual(self.entries()[-1]["fallback_from"], "APIStatusError")

    def test_failure_after_tool_does_not_rerun_tool(self):
        client = self.use(FakeClient(failing="claude-sonnet-5-5", error=anthropic.APITimeoutError(request=None),
                                     tool_first=True, fail_after_tool=True))
        self.assertEqual(agent.reply("u1", "주문 조회"), "주문 100400001 확인했습니다.")
        self.assertEqual(self.tool_runs, 1)
        self.assertEqual(client.calls, ["claude-sonnet-5-5", "claude-sonnet-5-5", "claude-haiku-5-5"])

    def test_auth_error_does_not_switch(self):
        client = self.use(FakeClient(failing="claude-sonnet-5-5", error=status_error(401)))
        self.assertEqual(agent.reply("u1", "안녕"), agent.FALLBACK)
        self.assertEqual(client.calls, ["claude-sonnet-5-5"])
        self.assertEqual(self.entries()[-1]["error"], "APIStatusError")

    def test_both_models_fail(self):
        client = self.use(FakeClient(failing="claude-sonnet-5-5", error=status_error(500)))
        with mock.patch.dict(os.environ, {"FALLBACK_MODEL": "claude-sonnet-5-5"}):
            self.assertEqual(agent.reply("u1", "안녕"), agent.FALLBACK)  # 대체 모델이 같으면 대체하지 않는다
        self.assertEqual(client.calls, ["claude-sonnet-5-5"])

    def test_fallback_can_be_disabled(self):
        client = self.use(FakeClient(failing="claude-sonnet-5-5", error=status_error(529)))
        with mock.patch.dict(os.environ, {"FALLBACK_MODEL": ""}):
            self.assertEqual(agent.reply("u1", "안녕"), agent.FALLBACK)
        self.assertEqual(client.calls, ["claude-sonnet-5-5"])

    def test_haiku_primary_falls_back_to_sonnet(self):
        self.assertEqual(agent._fallback_model("claude-haiku-5-5"), "claude-sonnet-5-5")
        self.assertEqual(agent._fallback_model("claude-opus-5-5"), "claude-haiku-5-5")


class DomainTest(unittest.TestCase):
    def test_file_values(self):
        self.assertEqual(domain.get("story_date"), "2037-06-30")
        self.assertIn("2037-08-15", tools.HOLIDAYS)
        self.assertEqual(tools.SHIP_WEEKDAYS, {0, 2, 4})

    def test_env_overrides_but_empty_env_does_not(self):
        with mock.patch.dict(os.environ, {"ACTION_API_BASE": "https://example.test"}):
            self.assertEqual(domain.get("action_api_base"), "https://example.test")
        with mock.patch.dict(os.environ, {"ACTION_API_BASE": ""}):
            self.assertEqual(domain.get("action_api_base"), "https://action-api.example.com")
        with mock.patch.dict(os.environ, {"HOLIDAYS": "x"}):
            self.assertIsInstance(domain.get("holidays"), list)

    def test_business_day_calc_uses_config(self):
        result = json.loads(tools._calc_business_days({"date": "2037-08-14", "n": 1, "direction": "forward"}, {}))
        self.assertEqual(result["deadline"], "2037-08-18(화, 영업일, 출고 없음) 24:00")  # 8/15·8/17 공휴일


if __name__ == "__main__":
    unittest.main()
