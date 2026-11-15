from typing import Callable, List, Optional, Tuple
from pathlib import Path
import bm25s
import jieba
import logging
import math
import re
import threading
from time import perf_counter
from langchain.chat_models import init_chat_model
from langchain_core.documents import Document
from langchain_core.tools import tool
from backend.config import DASHSCOPE_API_KEY
from langchain_chroma import Chroma
from langchain_community.embeddings import DashScopeEmbeddings
from backend.config import LLM_API_KEY, LLM_BASE_URL, LLM_MODEL_NAME
from backend.config import (RERANK_ENABLED, RERANK_API_URL, RERANK_API_KEY,
                            RERANK_MODEL, RERANK_TIMEOUT_SECONDS)
import requests


BASE_DIR = Path(__file__).resolve().parent.parent.parent
logger = logging.getLogger(__name__)

REQUIRED_SCENARIO_METADATA = {
    "section_id",
    "category",
    "urgency",
    "route",
    "issue_category",
    "product_types",
}

# 基于 data/sop/rag_eval_cases.json 的首轮校准值。
# Dense 与 BM25 分数量纲不同，分别过滤后取候选并集。
DENSE_SCORE_THRESHOLD = 0.43
BM25_SCORE_THRESHOLD = 3.00


class RerankError(RuntimeError):
    """外部重排请求失败或返回了无法使用的数据。"""


def _parse_markdown_scenario(path: Path) -> Document:
    """读取单个场景 Markdown；front matter 作为 metadata，正文作为检索内容。"""
    text = path.read_text(encoding="utf-8").lstrip("\ufeff")
    parts = text.split("---", 2)
    if len(parts) != 3 or parts[0].strip():
        raise ValueError(f"SOP 场景文件缺少 front matter: {path}")

    raw_metadata, content = parts[1], parts[2].strip()
    metadata = {"source": str(path), "block_type": "sop_scenario"}
    for line in raw_metadata.splitlines():
        if not line.strip():
            continue
        key, separator, value = line.partition(":")
        if not separator:
            raise ValueError(f"SOP metadata 格式错误: {path} -> {line}")
        metadata[key.strip()] = value.strip().strip('"').strip("'")

    missing = REQUIRED_SCENARIO_METADATA - metadata.keys()
    if missing:
        raise ValueError(f"SOP 场景文件缺少 metadata {sorted(missing)}: {path}")
    if not content:
        raise ValueError(f"SOP 场景文件正文为空: {path}")

    metadata.update({"chunk_index": 0, "chunk_count": 1})
    return Document(page_content=content, metadata=metadata)


def load_sop_scenarios(directory: str) -> List[Document]:
    """加载场景目录；一个 Markdown 文件对应一个完整检索 chunk。"""
    scenario_directory = Path(directory)
    if not scenario_directory.is_dir():
        raise ValueError(f"SOP 场景目录不存在: {scenario_directory}")

    paths = sorted(scenario_directory.glob("*.md"))
    if not paths:
        raise ValueError(f"SOP 场景目录中没有 Markdown 文件: {scenario_directory}")

    documents = [_parse_markdown_scenario(path) for path in paths]
    section_ids = [document.metadata["section_id"] for document in documents]# section:部分.
    if len(section_ids) != len(set(section_ids)):
        raise ValueError("SOP 场景 section_id 存在重复")
    return documents


AGENT_CONTEXT_HEADINGS = (
    "适用与排除",
    "需要补充的信息",
    "处置指引",
    "业务评估与工单",
    "标准回复参考",
)

AGENT_METADATA_FIELDS = (
    "section_id",
    "category",
    "urgency",
    "route",
    "issue_category",
    "product_types",
)


def format_agent_context(document: Document) -> str:
    """只格式化发给 Agent 的 SOP 决策区块和必要场景字段。"""
    title_match = re.search(r"(?m)^#\s+(.+?)\s*$", document.page_content)
    context_match = re.search(
        r"(?ms)^## Agent 决策上下文\s*\n(.*?)(?=^## |\Z)",
        document.page_content,
    )
    if not title_match or not context_match:
        raise ValueError(
            f"SOP {document.metadata.get('section_id', 'unknown')} 缺少标题或 Agent 决策上下文"
        )

    context = context_match.group(1).strip()
    missing_headings = [
        heading for heading in AGENT_CONTEXT_HEADINGS
        if not re.search(rf"(?m)^### {re.escape(heading)}\s*$", context)
    ]
    if missing_headings:
        raise ValueError(
            f"SOP {document.metadata.get('section_id', 'unknown')} 缺少 Agent 决策小节: "
            + ", ".join(missing_headings)
        )

    missing_metadata = [
        field for field in AGENT_METADATA_FIELDS
        if not document.metadata.get(field)
    ]
    if missing_metadata:
        raise ValueError(
            f"SOP {document.metadata.get('section_id', 'unknown')} 缺少场景元数据: "
            + ", ".join(missing_metadata)
        )

    metadata = "；".join(
        f"{field}={document.metadata[field]}"
        for field in AGENT_METADATA_FIELDS
    )
    return (
        f"【SOP {document.metadata['section_id']}｜{title_match.group(1).strip()}】\n"
        f"场景字段：{metadata}\n\n{context}"
    )

# 融合分数保留作基线和重排失败的回退。
def _min_max_normalize(
        results: List[Tuple[Document, float]],
) -> List[Tuple[Document, float]]:
    if not results:
        return []
    scores = [score for _, score in results]
    min_score = min(scores)
    max_score = max(scores)
    if min_score == max_score:
        normalized_scores = [0.5 for _ in scores]
    else:
        normalized_scores = [
            (score - min_score) / (max_score - min_score)
            for score in scores
        ]
    return [
        (document, score)
        for (document, _), score in zip(results, normalized_scores)
    ]

def _unique_documents(
        vector_candidates: List[Tuple[Document, float]],
        bm25_candidates: List[Tuple[Document, float]],
) -> List[Document]:
    """按 section_id 合并两路候选，并保留首次出现的顺序。"""
    documents_by_section = {}
    for document, _ in vector_candidates + bm25_candidates:
        section_id = document.metadata.get("section_id")
        if not section_id:
            raise ValueError("候选 SOP 缺少 section_id")
        documents_by_section.setdefault(section_id, document)
    return list(documents_by_section.values())


def weighted_fusion(
        vector_candidates: List[Tuple[Document, float]],
        bm25_candidates: List[Tuple[Document, float]],
        top_k: int = 3,
) -> List[Tuple[Document, float]]:
    """分别归一化两路分数，再按 0.5/0.5 融合并按 section_id 去重。"""
    vector_results = _min_max_normalize(vector_candidates)
    bm25_results = _min_max_normalize(bm25_candidates)
    fused_scores = {}
    documents_by_section = {}

    for document, score in vector_results:
        section_id = document.metadata["section_id"]
        fused_scores[section_id] = fused_scores.get(section_id, 0.0) + 0.5 * score
        documents_by_section[section_id] = document

    for document, score in bm25_results:
        section_id = document.metadata["section_id"]
        fused_scores[section_id] = fused_scores.get(section_id, 0.0) + 0.5 * score
        documents_by_section[section_id] = document

    sorted_section_ids = sorted(fused_scores, key=fused_scores.get, reverse=True)
    return [
        (documents_by_section[section_id], fused_scores[section_id])
        for section_id in sorted_section_ids[:top_k]
    ]


def rerank(
        vector_candidates: List[Tuple[Document, float]],
        bm25_candidates: List[Tuple[Document, float]],
        query: str,
        top_k: int = 3,
) -> List[Tuple[Document, float]]:
    """调用 Qwen Rerank，对两路召回的唯一候选重新排序。"""
    candidates = _unique_documents(vector_candidates, bm25_candidates)
    if len(candidates) < 2:
        raise RerankError("候选不足两份，无需调用重排模型")

    try:
        response = requests.post(
            RERANK_API_URL,
            headers={"Authorization": f"Bearer {RERANK_API_KEY}"},
            json={
                "model": RERANK_MODEL,
                "query": query,
                "documents": [document.page_content for document in candidates],
                "top_n": min(top_k, len(candidates)),
            },
            timeout=(3, RERANK_TIMEOUT_SECONDS),
        )
        response.raise_for_status()
        data = response.json()
    except (requests.RequestException, ValueError) as exc:
        raise RerankError("重排 API 请求失败") from exc

    rerank_items = data.get("results")

    rerank_results = []
    seen_indices = set()
    for item in rerank_items:

        index = item.get("index")
        score = item.get("relevance_score")

        seen_indices.add(index)
        rerank_results.append((candidates[index], float(score)))

    rerank_results.sort(key=lambda result: result[1], reverse=True)
    return rerank_results


def rank_candidates(
        query: str,
        vector_candidates: List[Tuple[Document, float]],
        bm25_candidates: List[Tuple[Document, float]],
        rerank_enabled: bool,
) -> Tuple[List[Tuple[Document, float]], dict]:
    """优先使用外部重排；关闭、跳过或失败时使用本地加权融合。"""
    unique_count = len(_unique_documents(vector_candidates, bm25_candidates))
    if unique_count == 0:
        return [], {"status": "no_candidates", "latency_ms": 0.0}
    if not rerank_enabled:
        return weighted_fusion(vector_candidates, bm25_candidates), {
            "status": "disabled", "latency_ms": 0.0,
        }
    if unique_count == 1:
        return weighted_fusion(vector_candidates, bm25_candidates), {
            "status": "skipped_single_candidate", "latency_ms": 0.0,
        }

    started_at = perf_counter()
    try:
        results = rerank(vector_candidates, bm25_candidates, query)
        status, error = "success", None
    except RerankError as exc:
        logger.warning("Rerank failed (%s); using weighted fusion", type(exc).__name__)
        results = weighted_fusion(vector_candidates, bm25_candidates)
        status, error = "fallback", type(exc.__cause__ or exc).__name__

    return results, {
        "status": status,
        "error": error,
        "latency_ms": round((perf_counter() - started_at) * 1000, 2),
    }

#充当了原先闭包工厂的外层函数的角色?
def make_rag_engine(
    file_path: str = str(BASE_DIR/"data/sop/scenarios"),
    persist_directory: Optional[str] = str(BASE_DIR/"data/sop_db"),
    collection_name: str = "sop_knowledge_cosine_v2",
    dense_threshold: Optional[float] = DENSE_SCORE_THRESHOLD,
    bm25_threshold: Optional[float] = BM25_SCORE_THRESHOLD,
    rerank_enabled: bool = RERANK_ENABLED,
) -> Callable[[str], dict]:
    """构建混合检索引擎，并暴露评测所需的原始与融合结果。"""
    # 一个场景文件就是一个完整 chunk，不跨场景做字符切分或 overlap。
    chunks = load_sop_scenarios(file_path)

    #向量化
    dashscope_embeddings = DashScopeEmbeddings(
        model="text-embedding-v1",
        dashscope_api_key=DASHSCOPE_API_KEY
    )

    # 已存在且非空的 collection 直接加载；SOP 变更后删除持久化目录再重启即可重建。
    if persist_directory and Path(persist_directory).exists():
        existing_vectordb = Chroma(
            persist_directory=persist_directory,
            embedding_function=dashscope_embeddings,
            collection_name=collection_name,
            collection_configuration={"hnsw": {"space": "cosine"}},
        )
        vectordb = existing_vectordb
        index_mode = "loaded" if vectordb.get(limit=1).get("ids") else "empty"
    else:
        vectordb = None
        index_mode = "rebuild"

    if vectordb is None or index_mode == "empty":
        vectordb = Chroma.from_documents(
            documents=chunks,
            embedding=dashscope_embeddings,
            ids=[chunk.metadata["section_id"] for chunk in chunks],
            persist_directory=persist_directory,
            collection_name=collection_name,
            collection_configuration={"hnsw": {"space": "cosine"}},
        )
        index_mode = "built"

    # 只在首次低 BM25 置信度请求时创建重写模型客户端。
    rewrite_model = None
    rewrite_model_lock = threading.Lock()

    #TODO 详细了解是如何做到依据需求加载重写query的功能; 看不懂
    def get_rewrite_model():
        nonlocal rewrite_model
        if rewrite_model is None:
            with rewrite_model_lock:
                if rewrite_model is None:
                    rewrite_model = init_chat_model(
                        LLM_MODEL_NAME,
                        model_provider="openai",
                        api_key=LLM_API_KEY,
                        base_url=LLM_BASE_URL,
                        temperature=0,
                    )
        return rewrite_model

    prompt_template = """
    你的任务是把用户问题(query)改写成更适合用来转变为向量和进行语义匹配的形式,
    你需要优化query的表达,消除模糊不清的地方,但不能添加query没有表达的意思
    如果疑似存在错别字或同音字（如"制令"疑似"制冷"），保留原文用词，不要臆测改写，交由检索环节处理
    用户问题:{query}
    你的返回结果只有优化好的query,不包含其他无关部分"""

    # #给文档库分词.现在我们的bm25检索器,不用存储磁盘.
    #以下是我一开始的思路和代码,保留
    # for chunk in chunks:
    #     chunk.content_list = jieba.lcut(chunk.page_content)
    #     chunks是列表 → 里面每个
    #     chunk
    #     有
    #     page_content（文本） → jieba
    #     需要字符串入参 → 所以我要遍历 → 分词结果要跟原
    #     chunk
    #     绑定才能做匹配
    # bm25_retriever = BM25Retriever.from_texts(
    #     texts=[c.page_content for c in chunks],
    #     preprocess_func=jieba.lcut,
    # )
    #retriever有了,但是它只有文档库啊,没有检索规则所需要的k1和b->这种情况下,这两参数用默认的,被检索器藏起来了

    #retriever有了,接下来是调用了吧.那么bm25_retriever有什么对应的函数吗.

    #现在采用bm25s库来构建retriever
    #chunks是个List[(page_content,metadata)],一步步拆开到text
    corpus = chunks
    corpus_tokens = [jieba.lcut(c.page_content) for c in chunks]
    retriever = bm25s.BM25(corpus=corpus)
    retriever.index(corpus_tokens)

    def retrieve_with_details(query: str) -> dict:
        # BM25 使用原始词；其 top-1 分数同时充当自适应 query 重写门控。
        query_tokens = jieba.lcut(query)
        bm25_docs, bm25_scores = retriever.retrieve([query_tokens], k=3)
        docs = bm25_docs[0]
        scores = bm25_scores[0]
        raw_bm25_results = [
            (docs[i], float(scores[i]))
            for i in range(len(docs))
        ]
        bm25_top_score = max((score for _, score in raw_bm25_results), default=0.0)
        should_rewrite = bm25_top_score < BM25_SCORE_THRESHOLD

        if should_rewrite:
            rewrite_prompt = prompt_template.format(query=query)
            response = get_rewrite_model().invoke(rewrite_prompt)#model.invoke只接收一个入参,所以把query放到rewrite_prompt里面
            rewrite_query = response.content
        else:
            rewrite_query = query

        #混合检索
        #1.稠密检索
        raw_vector_results = vectordb.similarity_search_with_relevance_scores(
            rewrite_query,
            k=3,
        )

        #2.稀疏检索,需要原始文档,分词器,bm25.



        # 两路分数使用各自的绝对门槛；任一路达标的候选都可进入融合阶段。
        vector_candidates = [
            (doc, score) for doc, score in raw_vector_results
            if dense_threshold is None or score >= dense_threshold
        ]
        bm25_candidates = [
            (doc, score) for doc, score in raw_bm25_results
            if bm25_threshold is None or score >= bm25_threshold
        ]

        results, rerank_details = rank_candidates(
            query,
            vector_candidates,
            bm25_candidates,
            rerank_enabled,
        )

        return {
            "original_query": query,
            "rewritten_query": rewrite_query,
            "query_rewritten": should_rewrite,
            "raw_vector_results": raw_vector_results,
            "raw_bm25_results": raw_bm25_results,
            "filtered_vector_results": vector_candidates,
            "filtered_bm25_results": bm25_candidates,
            "retrieval_found": bool(results),
            "rerank": rerank_details,
            "score_source": "rerank" if rerank_details["status"] == "success" else "fusion",
            "results": results,
        }

    logger.info("rag初始化完成")
    return retrieve_with_details


#多套一层壳,其实是方便了RAG_detail的测评和RAG实际工作时返回的内容.
def make_rag(file_path: str = str(BASE_DIR/"data/sop/scenarios"),
             persist_directory: Optional[str] = str(BASE_DIR/"data/sop_db"),
             collection_name: str = "sop_knowledge_cosine_v2"):
    retrieve_with_details = make_rag_engine(
        file_path=file_path,
        persist_directory=persist_directory,
        collection_name=collection_name,
    )

    @tool
    def retrieve(query: str) -> str:
        """检索售后SOP，并只向 Agent 返回最多3条场景决策上下文。

        Args:
            query: 用户对产品问题或客诉场景的描述

        Returns:
            SOP 标题、必要场景字段及 Agent 决策上下文；无可信命中时返回 []。
        """
        results = retrieve_with_details(query)["results"]
        if not results:
            return "[]"
        return "\n\n---\n\n".join(
            format_agent_context(document)
            for document, _score in results
        )

    return retrieve






























    
