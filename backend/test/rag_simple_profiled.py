"""Performance-instrumented RAG copy for local profiling; not wired into the Agent."""

from typing import Callable, List, Optional, Tuple
from pathlib import Path
import bm25s
import jieba
import logging
import threading
from backend.test.perf_metrics import log_duration, start_timer
from langchain.chat_models import init_chat_model
from langchain_core.documents import Document
from langchain_core.tools import tool
from backend.config import DASHSCOPE_API_KEY
from langchain_chroma import Chroma
from langchain_community.embeddings import DashScopeEmbeddings
from backend.config import LLM_API_KEY, LLM_BASE_URL, LLM_MODEL_NAME

## 注意如果修改了rag模块,测试模块需要同步修改.
BASE_DIR = Path(__file__).resolve().parent.parent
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

##TODO 把min-max改造为rerank.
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


#充当了原先闭包工厂的外层函数的角色?
def make_rag_engine(
    file_path: str = str(BASE_DIR/"data/sop/scenarios"),
    persist_directory: Optional[str] = str(BASE_DIR/"data/sop_db"),
    collection_name: str = "sop_knowledge_cosine_v1",
    dense_threshold: Optional[float] = DENSE_SCORE_THRESHOLD,
    bm25_threshold: Optional[float] = BM25_SCORE_THRESHOLD,
) -> Callable[[str], dict]:
    """构建混合检索引擎，并暴露评测所需的原始与融合结果。"""
    total_started = start_timer()
    # 一个场景文件就是一个完整 chunk，不跨场景做字符切分或 overlap。
    stage_started = start_timer()
    chunks = load_sop_scenarios(file_path)
    log_duration("rag.init.load_documents", stage_started, chunks=len(chunks))

    #向量化
    stage_started = start_timer()
    dashscope_embeddings = DashScopeEmbeddings(
        model="text-embedding-v1",
        dashscope_api_key=DASHSCOPE_API_KEY
    )
    log_duration("rag.init.embedding_client", stage_started)

    # 已存在且非空的 collection 直接加载；SOP 变更后删除持久化目录再重启即可重建。
    stage_started = start_timer()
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

    log_duration(
        "rag.init.vector_store",
        stage_started,
        chunks=len(chunks),
        index_mode=index_mode,
    )

    # 只在首次低 BM25 置信度请求时创建重写模型客户端。
    rewrite_model = None
    rewrite_model_lock = threading.Lock()

    #TODO 详细了解是如何做到依据需求加载重写query的功能; 看不懂
    def get_rewrite_model():
        nonlocal rewrite_model
        if rewrite_model is None:
            with rewrite_model_lock:
                if rewrite_model is None:
                    stage_started = start_timer()
                    rewrite_model = init_chat_model(
                        LLM_MODEL_NAME,
                        model_provider="openai",
                        api_key=LLM_API_KEY,
                        base_url=LLM_BASE_URL,
                        temperature=0,
                    )
                    log_duration("rag.query.rewrite_model_init", stage_started)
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
    stage_started = start_timer()
    corpus = chunks
    corpus_tokens = [jieba.lcut(c.page_content) for c in chunks]
    retriever = bm25s.BM25(corpus=corpus)
    retriever.index(corpus_tokens)
    log_duration("rag.init.bm25", stage_started, chunks=len(chunks))

    def retrieve_with_details(query: str) -> dict:
        total_query_started = start_timer()

        # BM25 使用原始词；其 top-1 分数同时充当自适应 query 重写门控。
        stage_started = start_timer()
        query_tokens = jieba.lcut(query)
        bm25_docs, bm25_scores = retriever.retrieve([query_tokens], k=3)
        log_duration("rag.query.bm25", stage_started, tokens=len(query_tokens))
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
            stage_started = start_timer()
            response = get_rewrite_model().invoke(rewrite_prompt)#model.invoke只接收一个入参,所以把query放到rewrite_prompt里面
            rewrite_query = response.content
            rewrite_usage = getattr(response, "usage_metadata", None) or {}
            log_duration(
                "rag.query.rewrite",
                stage_started,
                input_tokens=rewrite_usage.get("input_tokens", "unknown"),
                output_tokens=rewrite_usage.get("output_tokens", "unknown"),
            )
        else:
            rewrite_query = query

        #混合检索
        #1.稠密检索
        stage_started = start_timer()
        raw_vector_results = vectordb.similarity_search_with_relevance_scores(
            rewrite_query,
            k=3,
        )
        log_duration("rag.query.vector", stage_started, results=len(raw_vector_results))

        #2.稀疏检索,需要原始文档,分词器,bm25.



        # 两路分数使用各自的绝对门槛；任一路达标的候选都可进入融合阶段。
        stage_started = start_timer()
        vector_candidates = [
            (doc, score) for doc, score in raw_vector_results
            if dense_threshold is None or score >= dense_threshold
        ]
        bm25_candidates = [
            (doc, score) for doc, score in raw_bm25_results
            if bm25_threshold is None or score >= bm25_threshold
        ]

        #接下来是加权求和,已得vectordb_results和bm25_results(数据结构都是List[Tuple(document,score)])
        #思路是先用min-max对二者score统一,然后是加权求和,
        #先取出scores,用到元组解包
        vector_results = _min_max_normalize(vector_candidates)
        bm25_results = _min_max_normalize(bm25_candidates)

        #加权求和融合
        fused_scores = {}
        docs = {}

        for doc, score in vector_results:
            fused_scores[doc.page_content] = fused_scores.get(doc.page_content, 0) + 0.5 * score
            docs[doc.page_content] = doc
        for doc, score in bm25_results:
            fused_scores[doc.page_content] = fused_scores.get(doc.page_content, 0) + 0.5 * score
            docs[doc.page_content] = doc

        sorted_content = sorted(fused_scores, key=fused_scores.get, reverse=True)[:3]
        results = [(docs[content], fused_scores[content]) for content in sorted_content]
        log_duration("rag.query.fusion", stage_started, results=len(results))
        log_duration(
            "rag.query.total",
            total_query_started,
            results=len(results),
            rewritten=should_rewrite,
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
            "results": results,
        }

    log_duration("rag.init.total", total_started, chunks=len(chunks))
    logger.info("rag初始化完成")
    return retrieve_with_details


#多套一层壳,其实是方便了RAG_detail的测评和RAG实际工作时返回的内容.
def make_rag(file_path: str = str(BASE_DIR/"data/sop/scenarios"),
             persist_directory: Optional[str] = str(BASE_DIR/"data/sop_db"),
             collection_name: str = "sop_knowledge_cosine_v1"):
    retrieve_with_details = make_rag_engine(
        file_path=file_path,
        persist_directory=persist_directory,
        collection_name=collection_name,
    )

    @tool
    def retrieve(query: str) -> List[Tuple[Document, float]]:
        """检索售后SOP知识库，返回达到可信门槛的最多3条处置方案；空列表表示应追问或转人工。

        Args:
            query: 用户对产品问题或客诉场景的描述

        Returns:
            包含3个元组的列表，每个元组为 (Document, 相关性分数)
        """
        return retrieve_with_details(query)["results"]

    return retrieve






























    
