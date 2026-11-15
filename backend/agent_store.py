"""Approved cross-thread memories and the Agent's semantic search tool."""

import json
import logging
from pathlib import Path

from langchain_core.embeddings import Embeddings
from langchain_core.tools import tool
from langgraph.store.base import BaseStore
from langgraph.store.memory import InMemoryStore


logger = logging.getLogger(__name__)
EXPERIENCE_NAMESPACE = ("agent", "experiences")
CASE_NAMESPACE = ("agent", "successful_cases")
SEED_PATH = Path(__file__).resolve().parent.parent / "data" / "agent_store_seed.json"


async def load_agent_store(
    embeddings: Embeddings, seed_path: Path = SEED_PATH
) -> InMemoryStore:
    """Build an indexed Store from reviewed memories at application startup."""
    data = json.loads(seed_path.read_text(encoding="utf-8"))
    if data.get("version") != 1:
        raise ValueError("Unsupported agent Store seed version")

    # The project's text-embedding-v1 model returns 1536-dimensional vectors.
    store = InMemoryStore(
        index={"dims": 1536, "embed": embeddings, "fields": ["retrieval_text"]}
    )
    for field, namespace in (
        ("experiences", EXPERIENCE_NAMESPACE),
        ("successful_cases", CASE_NAMESPACE),
    ):
        for record in data[field]:
            if not record.get("id") or not record.get("retrieval_text"):
                raise ValueError(f"Store record needs id and retrieval_text: {record}")
            await store.aput(namespace, record["id"], record)
    return store


async def search_memory_records(store: BaseStore, query: str) -> str:
    """Return short candidate memories; the Agent judges applicability."""
    query = query.strip()[:300]
    if not query:
        return "请提供具体故障、诉求或场景描述后再搜索经验。"

    items = await store.asearch(("agent",), query=query, limit=3)
    if not items:
        return "没有找到可参考的历史经验；请继续依据业务规则和 SOP 处理。"

    lines = [
        "以下是语义相近的候选记忆，不保证适用于当前客户。请核对场景和证据范围，"
        "不要照搬历史定级、工单字段或操作；业务规则和 SOP 优先。"
    ]
    for item in items:
        value = item.value
        if item.namespace == EXPERIENCE_NAMESPACE:
            lines.append(
                f"经验 {value['id']}：适用场景：{value['applicable_when']}；"
                f"建议：{value['guidance']}；证据范围：{value['evidence_scope']}"
            )
        elif item.namespace == CASE_NAMESPACE:
            lines.append(
                f"成功案例 {value['test_case']}：场景：{value['scenario']}；"
                f"可借鉴做法：{value['successful_behavior']}；"
                f"证据范围：{value['evidence_scope']}"
            )
    return "\n".join(lines)


def make_search_memory(store: BaseStore):
    @tool("search_memory")
    async def search_memory(query: str) -> str:
        """按具体客诉场景搜索历史经验与成功案例；结果仅供参考，需自行判断是否适用。"""
        try:
            return await search_memory_records(store, query)
        except Exception:
            logger.exception("Agent Store 检索失败")
            return "历史经验检索暂不可用；请继续依据业务规则和 SOP 处理。"

    return search_memory
