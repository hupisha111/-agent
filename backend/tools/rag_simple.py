from typing import Callable, List, Optional, Tuple
from pathlib import Path
import bm25s
import jieba
import logging
from langchain.chat_models import init_chat_model
from langchain_core.documents import Document
from langchain_core.tools import tool
from backend.config import DASHSCOPE_API_KEY
from langchain_chroma import Chroma
from langchain_community.embeddings import DashScopeEmbeddings
from backend.config import LLM_API_KEY, LLM_BASE_URL, LLM_MODEL_NAME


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
    section_ids = [document.metadata["section_id"] for document in documents]
    if len(section_ids) != len(set(section_ids)):
        raise ValueError("SOP 场景 section_id 存在重复")
    return documents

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


def make_rag_engine(
        file_path: str = str(BASE_DIR/"data/sop/scenarios"),
        persist_directory: Optional[str] = str(BASE_DIR/"data/sop_db"),
        collection_name: str = "sop_knowledge_cosine_v1",
        dense_threshold: Optional[float] = DENSE_SCORE_THRESHOLD,
        bm25_threshold: Optional[float] = BM25_SCORE_THRESHOLD,
) -> Callable[[str], dict]:
    """构建混合检索引擎，并暴露评测所需的原始与融合结果。"""
    # 一个场景文件就是一个完整 chunk，不跨场景做字符切分或 overlap。
    chunks = load_sop_scenarios(file_path)

    #向量化
    dashscope_embeddings = DashScopeEmbeddings(
        model="text-embedding-v1",
        dashscope_api_key=DASHSCOPE_API_KEY
    )

    #向量库 TODO 先采用langchain封装好的chroma跑通,后面再自己改造
    vectordb = Chroma.from_documents(
        documents=chunks,
        embedding=dashscope_embeddings,
        ids=[chunk.metadata["section_id"] for chunk in chunks],
        persist_directory=persist_directory,
        collection_name=collection_name,
        collection_configuration={"hnsw": {"space": "cosine"}},
    )

    #检索方案:query重写,现在已有vectordb,query重写还要有对应模型.
    #要点:怎么重写query,考虑到向量化模型依据语义对query重写,所以应该把query重写为语义更清晰明确
    rewrite_model=init_chat_model(
        LLM_MODEL_NAME,
        model_provider="openai",
        api_key=LLM_API_KEY,
        base_url=LLM_BASE_URL,
        temperature=0,
    )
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
        rewrite_prompt = prompt_template.format(query=query)
        response = rewrite_model.invoke(rewrite_prompt)#model.invoke只接收一个入参,所以把query放到rewrite_prompt里面
        rewrite_query = response.content

        #混合检索
        #1.稠密检索
        raw_vector_results = vectordb.similarity_search_with_relevance_scores(
            rewrite_query,
            k=3,
        )

        #2.稀疏检索,需要原始文档,分词器,bm25.



        #检索
        # 稀疏检索保留用户原词，避免 LLM 改写导致关键词和 BM25 分数漂移。
        query_tokens = jieba.lcut(query)
        results, scores = retriever.retrieve([query_tokens], k=3)#results,scores都是n(n取决于[query_tokens]的个数)维数组
        docs = results[0]
        scores = scores[0]

        #拼接得到bm25_results,首先是列表[],列表里边的单位是(docs[i], float(scores[i])),再用i for循环取呗
        raw_bm25_results = [
            (docs[i], float(scores[i]))
            for i in range(len(docs))
        ]

        # 两路分数使用各自的绝对门槛；任一路达标的候选都可进入融合阶段。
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

        return {
            "original_query": query,
            "rewritten_query": rewrite_query,
            "raw_vector_results": raw_vector_results,
            "raw_bm25_results": raw_bm25_results,
            "filtered_vector_results": vector_candidates,
            "filtered_bm25_results": bm25_candidates,
            "retrieval_found": bool(results),
            "results": results,
        }

    logger.info("rag初始化完成")
    return retrieve_with_details


#现在我要把rag模块改成闭包函数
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






























    
