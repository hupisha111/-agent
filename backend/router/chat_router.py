"""Controller 层：HTTP 路由

- POST /chat   核心对话接口（文本 + 可选图片/视频 → agent 回复）
- GET  /health 健康检查
"""
import logging
import uuid
from typing import Callable

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from langchain_core.messages import HumanMessage, messages_to_dict
from backend.test.perf_metrics import log_duration, reset_run_id, set_run_id, start_timer

logger = logging.getLogger(__name__)

router = APIRouter()


@router.post("/chat")
async def chat(
    request: Request,
    message: str = Form(...),
    session_id: str = Form(""),
    image: UploadFile | None = File(None),
    video: UploadFile | None = File(None),
):
    """对话接口：multipart 接收文本 + 可选附件，走 agent 生成回复。"""
    request_started = start_timer()
    perf_token = None
    try:
        # 会话标识：前端没传则兜底生成，返回给前端记住
        thread_id = session_id if session_id else str(uuid.uuid4())
        perf_token = set_run_id(thread_id)

        # 附件预处理：OCR 提取文字（controller 的翻译层职责）
        ocr_extract: Callable[[bytes, str], dict] = request.app.state.ocr_extract#TODO 这个request是啥,取出app.state前面为什么要加它
        ocr_text = ""
        for f, ftype in ((image, "image"), (video, "video")):
            if f is not None:
                stage_started = start_timer()
                file_bytes = await f.read()               # I/O → await
                log_duration("request.upload_read", stage_started, file_type=ftype, bytes=len(file_bytes))
                stage_started = start_timer()
                result = await run_in_threadpool(         # CPU 密集 → 线程池
                    ocr_extract, file_bytes, ftype
                )
                log_duration("request.ocr", stage_started, file_type=ftype)
                ocr_text += result.get("text", "")

        user_content = message
        if ocr_text:
            user_content += f"\n从用户提供的图片或视频提取出来的文本信息:{ocr_text}"

        # 调 agent（LangGraph），同一个 thread_id 自动累积多轮历史
        stage_started = start_timer()
        result = await request.app.state.agent.ainvoke(
            {"messages": [HumanMessage(content=user_content)]},
            config={"configurable": {"thread_id": thread_id}},
        )
        log_duration("request.agent", stage_started)
        reply = result["messages"][-1].content

        log_duration("request.total", request_started, reply_chars=len(reply))
        return {"reply": reply, "thread_id": thread_id}
    except Exception as e:
        logger.error(f"[ERROR] chat 处理失败: {e}", exc_info=True)
        log_duration("request.failed", request_started, error_type=type(e).__name__)
        raise HTTPException(status_code=500, detail=f"处理失败: {str(e)}")
    finally:
        if perf_token is not None:
            reset_run_id(perf_token)


@router.get("/health")
async def health():
    return {"status": "ok", "rag_available": True}

@router.get("/get_messages")#TODO 这个router是啥,有啥作用,注意事项
async def get_messages(thread_id: str,request: Request):
    config = {"configurable": {"thread_id": thread_id}}
    state = await request.app.state.agent.aget_state(config)
    msgs = state.values["messages"]
    return messages_to_dict(msgs)
