from typing import List, Tuple
from pathlib import Path
import bm25s
import jieba
import logging
from langchain.chat_models import init_chat_model
from langchain_community.document_loaders import TextLoader
from langchain_core.documents import Document
from langchain_core.tools import tool
from langchain_text_splitters import RecursiveCharacterTextSplitter
from backend.config import DASHSCOPE_API_KEY
from langchain_chroma import Chroma
from langchain_community.embeddings import DashScopeEmbeddings
from backend.config import LLM_API_KEY, LLM_BASE_URL, LLM_MODEL_NAME


BASE_DIR = Path(__file__).resolve().parent.parent.parent
logger = logging.getLogger(__name__)

#现在我要把rag模块改成闭包函数
def make_rag(file_path: str = str(BASE_DIR/"data/sop/sop_document.txt"),
             persist_directory: str = str(BASE_DIR/"data/sop_db"),
             collection_name: str = "sop_knowledge"):
    #加载文本
    loader = TextLoader(file_path, encoding="utf-8")
    documents = loader.load()

    # print(f"加载了{len(documents)}个文档")
    # print(f"内容为{documents[0].page_content}")
    # print(f"元数据为{documents[0].metadata}")

    #切割文档
    recursive_splitter = RecursiveCharacterTextSplitter(
        chunk_size=500,#TODO chunk_size和overlap的大小有待优化和商议
        chunk_overlap=50,
        separators=["\n\n", "\n", "。"]  # 优先级从高到低
    )

    chunks = recursive_splitter.split_documents(documents)

    #向量化
    dashscope_embeddings = DashScopeEmbeddings(
        model="text-embedding-v1",
        dashscope_api_key=DASHSCOPE_API_KEY
    )

    #向量库 TODO 先采用langchain封装好的chroma跑通,后面再自己改造
    vectordb = Chroma.from_documents(
        documents=chunks,
        embedding=dashscope_embeddings,
        persist_directory=persist_directory,
        collection_name=collection_name
    )

    #检索方案:query重写,现在已有vectordb,query重写还要有对应模型.
    #要点:怎么重写query,考虑到向量化模型依据语义对query重写,所以应该把query重写为语义更清晰明确
    rewrite_model=init_chat_model(
        LLM_MODEL_NAME,
        model_provider="openai",
        api_key=LLM_API_KEY,
        base_url=LLM_BASE_URL,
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

    logger.info("rag初始化完成")

    @tool
    def retrieve(query: str) -> List[Tuple[Document, float]]:
        """检索售后SOP知识库，返回与用户问题最相关的3条处置方案。

        Args:
            query: 经过优化的用户问题文本，用于语义+关键词混合检索

        Returns:
            包含3个元组的列表，每个元组为 (Document, 相关性分数)
        """

        rewrite_prompt = prompt_template.format(query=query)
        response = rewrite_model.invoke(rewrite_prompt)#model.invoke只接收一个入参,所以把query放到rewrite_prompt里面
        rewrite_query = response.content

        #混合检索
        #1.稠密检索
        vector_results = vectordb.similarity_search_with_relevance_scores(rewrite_query, k=3)
        for doc, score in vector_results:
            print(doc.model_dump_json(indent=2))
            print(f"=========score: {score}============")

        #2.稀疏检索,需要原始文档,分词器,bm25.



        #检索
        query_tokens = jieba.lcut(rewrite_query)
        results, scores = retriever.retrieve([query_tokens], k=3)#results,scores都是n(n取决于[query_tokens]的个数)维数组
        docs = results[0]
        scores = scores[0]

        #拼接得到bm25_results,首先是列表[],列表里边的单位是(docs[i], float(scores[i])),再用i for循环取呗
        bm25_results = [(docs[i], float(scores[i])) for i in range(len(docs))]

        #接下来是加权求和,已得vectordb_results和bm25_results(数据结构都是List[Tuple(document,score)])
        #思路是先用min-max对二者score统一,然后是加权求和,
        #先取出scores,用到元组解包
        vector_scores = [s for _, s in vector_results]
        min_val= min(vector_scores)
        max_val= max(vector_scores)
        if min_val == max_val:
            vector_scores = [0.5 for _ in vector_scores]
        else:
            vector_scores = [(x - min_val) / (max_val - min_val) for x in vector_scores]
        vector_results= [(doc,score) for (doc,_), score in zip(vector_results, vector_scores)]

        bm25_scores = [s for _, s in bm25_results]
        min_val= min(bm25_scores)
        max_val= max(bm25_scores)
        if min_val == max_val:
            bm25_scores = [0.5 for _ in bm25_scores]
        else:
            bm25_scores = [(x - min_val) / (max_val - min_val) for x in bm25_scores]
        bm25_results= [(doc,score) for (doc,_), score in zip(bm25_results, bm25_scores)]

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

        return results

    return retrieve






























    
