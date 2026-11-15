"""Focused checks for semantic Store retrieval and the Agent tool loop."""

import unittest

from langchain_core.embeddings import Embeddings
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver

from backend.agent import make_agent
from backend.agent_store import load_agent_store, make_search_memory, search_memory_records


class FakeEmbeddings(Embeddings):
    """Small deterministic vectors with the production model's dimension."""

    def embed_query(self, text):
        vector = [0.0] * 1536
        if "冒烟" in text or "起火" in text:
            vector[0] = 1.0
        if "制令" in text or "错别字" in text:
            vector[1] = 1.0
        if "不会用" in text or "使用咨询" in text:
            vector[2] = 1.0
        if not any(vector[:3]):
            vector[3] = 1.0
        return vector

    def embed_documents(self, texts):
        return [self.embed_query(text) for text in texts]


class RecordingModel:
    def __init__(self):
        self.calls = []

    def bind_tools(self, tools):
        return self

    async def ainvoke(self, messages):
        self.calls.append(messages)
        if len(self.calls) == 1:
            return AIMessage(
                content="",
                tool_calls=[
                    {"name": "search_memory", "args": {"query": "电热水壶冒烟"}, "id": "memory-1"}
                ],
            )
        return AIMessage(
            content="",
            tool_calls=[
                {"name": "save_ticket", "args": {"ticket_id": "demo"}, "id": "ticket-1"}
            ],
        )


@tool("save_ticket")
async def fake_save_ticket(ticket_id: str) -> str:
    """Save a fake ticket to verify the terminal graph route."""
    return f"工单 {ticket_id} 已生成"


class AgentStoreTest(unittest.IsolatedAsyncioTestCase):
    async def test_semantic_search_returns_short_candidates(self):
        store = await load_agent_store(FakeEmbeddings())
        safety = await search_memory_records(store, "电热水壶冒烟了")
        self.assertIn("成功案例 A7", safety)
        self.assertNotIn("CS-20260906", safety)

        low_information = await search_memory_records(store, "我不会用")
        self.assertIn("成功案例 A2", low_information)

        typo = await search_memory_records(store, "空调不制令")
        self.assertIn("exp_typo_intent", typo)

        self.assertIn("请提供具体", await search_memory_records(store, "   "))

    async def test_agent_calls_search_tool_and_reads_its_result(self):
        model = RecordingModel()
        store = await load_agent_store(FakeEmbeddings())
        graph = make_agent(
            model, [make_search_memory(store), fake_save_ticket], InMemorySaver(), store
        )
        config = {"configurable": {"thread_id": "store-test"}}
        result = await graph.ainvoke(
            {"messages": [HumanMessage(content="电热水壶冒烟了")]},
            config=config,
        )
        self.assertEqual(len(model.calls[0]), 2)
        tool_results = [m for m in result["messages"] if isinstance(m, ToolMessage)]
        self.assertEqual(len(tool_results), 2)
        self.assertIn("成功案例 A7", tool_results[0].content)
        self.assertIn("成功案例 A7", str(model.calls[1]))
        self.assertEqual(result["messages"][-1].content, "工单 demo 已生成")


if __name__ == "__main__":
    unittest.main()
