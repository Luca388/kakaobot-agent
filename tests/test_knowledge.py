"""지식 모드(inline/hybrid)와 검색 테스트. API 키 없이 돈다.

    .venv/bin/python -m unittest tests/test_knowledge.py -v
"""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("STT", "0")

import knowledge  # noqa: E402

FILES = {
    "배송-정책.md": "# 배송 정책\n\n출처: 테스트\n\n## 출고\n정기 출고는 월·수·금이다.\n\n## 제주\n제주·도서산간은 추가 운임 3,000원.\n",
    "환불-규정.md": "# 환불 규정\n\n## 하자\n하자는 수령 후 7일 안에 사진으로 접수한다.\n\n## 단순 변심\n신선식품은 단순 변심 환불이 안 된다.\n",
    "체험.md": "# 체험 프로그램\n\n## 요금\n1인 15,000원, 단체 20명 이상 10% 할인.\n\n## 코드\n예약 코드 EXP-2037-07 참고.\n",
}


class KnowledgeTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        for name, text in FILES.items():
            (root / name).write_text(text, encoding="utf-8")
        self.root = root
        patches = [mock.patch.object(knowledge, "DIR", root), mock.patch.object(knowledge, "CORE_FILE", root / "core.txt")]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(setattr, knowledge, "_index", None)

    def index(self) -> knowledge.Index:
        self.assertIsNotNone(knowledge._index)
        assert knowledge._index is not None
        return knowledge._index

    def env(self, **values):
        patch = mock.patch.dict(os.environ, values)
        patch.start()
        self.addCleanup(patch.stop)


class TokenChunkTest(unittest.TestCase):
    def test_tokens(self):
        self.assertEqual(knowledge.tokens("환불 KD-HGL-01 7일"), ["환불", "kd", "hgl", "01", "7", "일"])
        self.assertEqual(knowledge.tokens("정기배송"), ["정기", "기배", "배송"])

    def test_chunks_keep_heading_path(self):
        parts = knowledge.chunks("배송-정책.md", FILES["배송-정책.md"])
        heads = [c["head"] for c in parts]
        self.assertIn("배송 정책 > 출고", heads)
        self.assertIn("배송 정책 > 제주", heads)

    def test_long_section_is_split(self):
        text = "# 표\n\n" + "\n".join(f"| 행{i} | 값{i} 가나다라마바사아자차카타파하 |" for i in range(200))
        parts = knowledge.chunks("표.md", text)
        self.assertGreater(len(parts), 3)
        self.assertTrue(all(len(c["text"]) <= knowledge.CHUNK_CHARS + 100 for c in parts))
        self.assertTrue(all(c["head"] == "표" for c in parts))


class ModeTest(KnowledgeTestCase):
    def test_inline_is_default_and_includes_everything(self):
        self.env(KNOWLEDGE_MODE="")
        text = knowledge.load()
        self.assertEqual(knowledge.mode(), "inline")
        for name, body in FILES.items():
            self.assertIn(f"<knowledge file=\"{name}\">\n{body}\n</knowledge>", text)
        self.assertNotIn("knowledge_index", text)
        self.assertEqual(knowledge.prefetch("환불"), "")

    def test_hybrid_inlines_core_and_lists_rest(self):
        self.env(KNOWLEDGE_MODE="hybrid")
        (self.root / "core.txt").write_text("# 주석\n환불-규정  # 항상\n", encoding="utf-8")
        text = knowledge.load()
        self.assertIn("신선식품은 단순 변심", text)  # core는 본문째
        self.assertNotIn("추가 운임 3,000원", text)  # 나머지는 본문 없이
        self.assertIn("- 배송-정책.md: 배송 정책", text)
        self.assertIn("- 체험.md: 체험 프로그램", text)
        self.assertNotIn("- 환불-규정.md", text)

    def test_hybrid_without_core_searches_everything(self):
        self.env(KNOWLEDGE_MODE="hybrid")
        text = knowledge.load()
        self.assertNotIn("<knowledge file=", text)
        self.assertEqual(set(self.index().files), set(FILES))


class SearchTest(KnowledgeTestCase):
    def setUp(self):
        super().setUp()
        self.env(KNOWLEDGE_MODE="hybrid", KNOWLEDGE_PREFETCH="2")
        knowledge.load()

    def test_search_ranks_relevant_section_first(self):
        top = self.index().search("제주 추가 운임", 1)[0][1]
        self.assertEqual((top["file"], top["head"]), ("배송-정책.md", "배송 정책 > 제주"))
        top = self.index().search("EXP-2037-07", 1)[0][1]
        self.assertEqual(top["head"], "체험 프로그램 > 코드")

    def test_search_tool(self):
        out = knowledge.HANDLERS["search_knowledge"]({"query": "하자 사진 접수"}, {})
        self.assertTrue(out.startswith("[환불-규정.md > 환불 규정 > 하자]"))
        out = knowledge.HANDLERS["search_knowledge"]({"query": "하자", "file": "체험"}, {})
        self.assertIn("검색 결과 없음", out)
        out = knowledge.HANDLERS["search_knowledge"]({"query": "하자", "file": "없는파일"}, {})
        self.assertIn("없는 파일", out)

    def test_read_tool(self):
        self.assertEqual(knowledge.HANDLERS["read_knowledge"]({"file": "체험"}, {}), FILES["체험.md"])
        self.assertIn("없는 파일", knowledge.HANDLERS["read_knowledge"]({"file": "../.env"}, {}))

    def test_prefetch(self):
        out = knowledge.prefetch("단체 할인 얼마예요")
        self.assertTrue(out.startswith("<retrieved>\n[체험.md > 체험 프로그램 > 요금]"))
        self.assertLessEqual(out.count("[") - out.count("[체험.md > 체험 프로그램 > 요금]") + 1, 2)
        self.env(KNOWLEDGE_PREFETCH="0")
        self.assertEqual(knowledge.prefetch("단체 할인"), "")


class AgentPrefetchTest(unittest.TestCase):
    def test_prefetch_goes_to_uncached_block_with_previous_turn(self):
        """미리 찾은 단락은 캐시 밖 두 번째 system 블록에 붙고, 직전 고객 발화도 검색어에 들어간다."""
        import agent
        from types import SimpleNamespace
        seen, queries = [], []

        class Client:
            messages = None

            def with_options(self, **kwargs):
                return self

            def create(self, **params):
                seen.append(params["system"])
                usage = SimpleNamespace(cache_read_input_tokens=0, cache_creation_input_tokens=0,
                                        input_tokens=1, output_tokens=1)
                return SimpleNamespace(stop_reason="end_turn", usage=usage,
                                       content=[SimpleNamespace(type="text", text="네")])
        client = Client()
        client.messages = client

        def fake_prefetch(query):
            queries.append(query)
            return "<retrieved>\n[배송-정책.md > 제주]\nPREFETCH-MARK\n</retrieved>"
        with mock.patch.object(agent, "_get_client", lambda: client), \
                mock.patch.object(knowledge, "prefetch", fake_prefetch), \
                mock.patch.dict(os.environ, {"TRANSCRIPT": "0"}):
            agent.reply("kt", "제주도 배송돼요?")
            agent.reply("kt", "얼마예요?")
        agent.reset("kt")
        cached, state = seen[-1]
        self.assertIn("cache_control", cached)
        self.assertNotIn("PREFETCH-MARK", cached["text"])
        self.assertIn("PREFETCH-MARK", state["text"])
        self.assertNotIn("cache_control", state)
        self.assertIn("제주도 배송돼요?", queries[-1])
        self.assertIn("얼마예요?", queries[-1])


class AgentInlineTest(unittest.TestCase):
    def test_deployed_default_has_no_knowledge_tools(self):
        """기본(inline)이면 시스템 프롬프트와 도구 목록이 예선 방식과 같다."""
        if os.getenv("KNOWLEDGE_MODE"):
            self.skipTest("KNOWLEDGE_MODE가 설정된 환경")
        import agent
        import tools
        names = [t["name"] for t in tools.TOOLS]
        self.assertNotIn("search_knowledge", names)
        root = Path(agent.ROOT)
        expected = [(root / "prompts" / "agent.md").read_text(encoding="utf-8")]
        for path in sorted((root / "knowledge").glob("*.md")):
            expected.append(f"<knowledge file=\"{path.name}\">\n{path.read_text(encoding='utf-8')}\n</knowledge>")
        self.assertEqual(agent.SYSTEM, "\n\n".join(expected))


if __name__ == "__main__":
    unittest.main()
