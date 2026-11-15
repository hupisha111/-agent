"""Rerank 排序与回退的纯本地单元测试，不访问外部 API。"""

import os
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("LLM_API_KEY", "test-only")
os.environ.setdefault("DASHSCOPE_API_KEY", "test-only")

from langchain_core.documents import Document

from backend.tools.rag_simple import rank_candidates, rerank


def make_document(section_id: str) -> Document:
    return Document(
        page_content=f"SOP {section_id}",
        metadata={"section_id": section_id},
    )


class RagRankingTest(unittest.TestCase):
    def setUp(self):
        self.doc_a = make_document("A")
        self.doc_b = make_document("B")
        self.doc_c = make_document("C")
        self.vector = [(self.doc_a, 0.9), (self.doc_b, 0.8)]
        self.bm25 = [(self.doc_b, 5.0), (self.doc_c, 4.0)]

    @patch("backend.tools.rag_simple.requests.post")
    def test_rerank_deduplicates_and_maps_indices(self, post):
        response = Mock()
        response.raise_for_status.return_value = None
        response.json.return_value = {
            "results": [
                {"index": 2, "relevance_score": 0.95},
                {"index": 0, "relevance_score": 0.80},
                {"index": 1, "relevance_score": 0.60},
            ]
        }
        post.return_value = response

        results = rerank(self.vector, self.bm25, "测试问题")

        self.assertEqual([doc.metadata["section_id"] for doc, _ in results], ["C", "A", "B"])
        self.assertEqual(len(post.call_args.kwargs["json"]["documents"]), 3)

    @patch("backend.tools.rag_simple.requests.post")
    def test_api_failure_falls_back_to_weighted_fusion(self, post):
        import requests

        post.side_effect = requests.Timeout("test timeout")
        results, details = rank_candidates("测试问题", self.vector, self.bm25, True)

        self.assertTrue(results)
        self.assertEqual(details["status"], "fallback")

    @patch("backend.tools.rag_simple.requests.post")
    def test_disabled_rerank_uses_weighted_fusion_without_api_call(self, post):
        results, details = rank_candidates("测试问题", self.vector, self.bm25, False)

        self.assertTrue(results)
        self.assertEqual(details["status"], "disabled")
        post.assert_not_called()

    @patch("backend.tools.rag_simple.requests.post")
    def test_invalid_response_falls_back_to_weighted_fusion(self, post):
        response = Mock()
        response.raise_for_status.return_value = None
        response.json.return_value = []
        post.return_value = response

        results, details = rank_candidates("测试问题", self.vector, self.bm25, True)

        self.assertTrue(results)
        self.assertEqual(details["status"], "fallback")


if __name__ == "__main__":
    unittest.main()
