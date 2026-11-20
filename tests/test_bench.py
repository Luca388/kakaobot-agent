"""bench.py(셀프 채점) 테스트. API 키 없이 가짜 agent로 돈다.

    .venv/bin/python -m unittest tests/test_bench.py -v
"""

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import bench  # noqa: E402

SCENARIO = """# 주석
/resetdata
[TC A] 체험 얼마예요?
= 반일 15,000원 안내

[TC B] 주소 바꿔 주세요
100100003이요
= 주문 조회 후 주소 변경 접수


"""


def fake_agent(records):
    def reply(user, text):
        if "주소" in text:
            records[user] = {"steps": [{"tool": "get_orders"}]}
            return "**주문번호** 알려 주세요"
        records[user] = {"steps": []}
        return "가" * 600 if "1001" in text else "반일 1인 15,000원입니다."
    return SimpleNamespace(reply=reply, reset=lambda user: None, FALLBACK="죄송합니다")


class BenchTest(unittest.TestCase):
    def test_parse(self):
        cases = bench.parse(SCENARIO)
        self.assertEqual([c["id"] for c in cases], [1, 2])
        self.assertEqual(cases[0]["turns"], ["[TC A] 체험 얼마예요?"])
        self.assertEqual(cases[1]["turns"], ["[TC B] 주소 바꿔 주세요", "100100003이요"])
        self.assertEqual(cases[1]["expect"], ["주문 조회 후 주소 변경 접수"])

    def test_percentile(self):
        self.assertEqual(bench.percentile([1, 2, 3, 4, 5, 6, 7, 8, 9, 10], 95), 10)
        self.assertEqual(bench.percentile([1, 2, 3, 4], 50), 2)
        self.assertEqual(bench.percentile([], 95), 0.0)

    def test_run_summarize_report(self):
        records = {}
        agent = fake_agent(records)
        done = [bench.run_case(agent, c, records) for c in bench.parse(SCENARIO)]
        self.assertEqual(done[1]["results"][0]["tools"], ["get_orders"])
        self.assertTrue(done[1]["results"][0]["markdown"])
        self.assertEqual(records, {})  # 턴마다 꺼내 간다
        done[0]["verdict"], done[0]["reason"] = "PASS", "안내함"
        summary = bench.summarize(done)
        self.assertEqual((summary["cases"], summary["turns"]), (2, 3))
        self.assertEqual((summary["over_limit"], summary["markdown"], summary["judged"], summary["passed"]), (1, 1, 1, 1))
        text = bench.report(done, summary, {"when": "t", "file": "f", "model": "m", "mode": "inline", "jobs": 1})
        self.assertIn("⚠MD", text)
        self.assertIn("⚠초과", text)
        self.assertIn("**PASS**", text)


if __name__ == "__main__":
    unittest.main()
