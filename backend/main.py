"""
客诉自动回复与出单分发智能体 - FastAPI 应用入口
================================================
提供 RESTful API 服务，包含客诉处理、工单管理、健康检查等接口。
"""
from pathlib import Path
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from contextlib import asynccontextmanager
import redis.asyncio as redis
import logging
import uvicorn
from langchain.chat_models import init_chat_model
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langchain_community.embeddings import DashScopeEmbeddings

from backend.tools.save_ticket import make_save_ticket
from backend.tools.ocr_utils import make_ocr_extractor
from backend.tools.rag_simple import make_rag
from backend.tools.warranty import make_warranty
from backend.agent import make_agent
from backend.agent_store import load_agent_store, make_search_memory
from backend.router.chat_router import router as chat_router
from backend.router.ticket_router import router as ticket_router
from backend.config import LLM_API_KEY,LLM_BASE_URL,LLM_MODEL_NAME, DASHSCOPE_API_KEY
from backend.config import PORT, HOST, DB_HOST, DB_PORT, DB_USER, DB_PASSWORD, DB_NAME
from backend.config import REDIS_HOST, REDIS_PORT, REDIS_PASSWORD
from backend.test.perf_metrics import log_duration, start_timer

import aiomysql

from backend.database import init_tables

BASE_DIR = Path(__file__).resolve().parent.parent
DB_PATH = BASE_DIR / "data" / "checkpointer.db"
DB_PATH.parent.mkdir(parents=True, exist_ok=True)


logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(name)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """应用生命周期管理：启动时初始化依赖，关闭时释放资源。"""
    startup_started = start_timer()

    # ===== 数据库连接池 =====
    stage_started = start_timer()
    pool = await aiomysql.create_pool(
        host=DB_HOST,
        port=DB_PORT,
        user=DB_USER,
        password=DB_PASSWORD,
        db=DB_NAME,
        autocommit=False,
    )
    log_duration("startup.db_pool", stage_started)
    app.state.pool = pool#TODO app.state.db_pool是什么
    logger.info(" MariaDB 连接池已创建")

    # 建表
    stage_started = start_timer()
    await init_tables(pool) #项目一运行就建表了,能不能改成有insert请求过来再建表呢. 不需要了,因为启动就建表,还能防止异步请求同时进来产生冲突
    log_duration("startup.init_tables", stage_started)
    logger.info(" 数据库表初始化完成")

    #===========Redis初始化==============
    stage_started = start_timer()
    redis_client = redis.Redis(
        host=REDIS_HOST,
        port=REDIS_PORT,
        password=REDIS_PASSWORD or None,
        decode_responses=True,
        protocol=2
    )
    log_duration("startup.redis_client", stage_started, note="lazy_client_only")
    app.state.redis_client = redis_client
    logger.info(" redis初始化完成")


    #==========tools初始化============
    stage_started = start_timer()
    memory_embeddings = DashScopeEmbeddings(
        model="text-embedding-v1", dashscope_api_key=DASHSCOPE_API_KEY
    )
    app.state.agent_store = await load_agent_store(memory_embeddings)
    app.state.tools = [
        make_save_ticket(pool),
        make_rag(),
        make_warranty(redis_client, pool),
        make_search_memory(app.state.agent_store),
    ]
    log_duration("startup.tools", stage_started)
    stage_started = start_timer()
    app.state.ocr_extract = make_ocr_extractor()  # 启动时预热，后续附件请求复用同一实例
    log_duration("startup.ocr", stage_started)
    logger.info("tools初始化完成")

    #==========model初始化==============
    stage_started = start_timer()
    app.state.model = init_chat_model(
        model=LLM_MODEL_NAME,
        model_provider="openai",
        api_key=LLM_API_KEY,
        base_url=LLM_BASE_URL
    )#TODO 就这一句话是怎么找到我配置在.env和config上的key呢
    log_duration("startup.chat_model", stage_started)
    logger.info("model初始化完成")

    # ==========agent初始化==============
    async with AsyncSqliteSaver.from_conn_string(DB_PATH.as_posix()) as memory:
        stage_started = start_timer()
        app.state.agent = make_agent(app.state.model,app.state.tools,memory,app.state.agent_store)
        log_duration("startup.agent", stage_started)
        logger.info("agent初始化完成")

        log_duration("startup.total", startup_started)

        yield

        # ===== 关闭：释放连接池 =====
        pool.close()
        await pool.wait_closed()
        logger.info("[INFO] 数据库连接池已关闭")

        await redis_client.close()

app = FastAPI(title="客诉自动回复与出单分发智能体", lifespan=lifespan)

# 挂载核心业务路由（controller 层）
app.include_router(chat_router)
app.include_router(ticket_router)

# 跨域配置：允许前端页面（file:// 或 http://）跨域访问 API
# 注意：allow_origins=["*"] 与 allow_credentials=True 在浏览器规范里互斥，
# 前端不传 cookie 不需要凭证，故只放开 origin/method/header
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)





if __name__ == "__main__":


    uvicorn.run(app, host=HOST, port=PORT)
