import asyncio

from langgraph.graph.message import add_messages
from typing import Annotated, TypedDict
from langchain_core.messages import BaseMessage ,SystemMessage, ToolMessage, AIMessage
from langgraph.graph import StateGraph, START, END
from backend.test.perf_metrics import log_duration, start_timer

prompt = """你是客诉处理智能体。你的回复必须专业、礼貌、有同理心。遇到安全隐患问题，安全警告必须置于回复开头。你的任务是接收,理解和分析客户发来的信息，收集关键证据和有用的信息，基于客观业务影响进行硬性定级，摈弃主观情绪判断,最终生成标准工单并给出专业回复。以下是一些务必遵循的准则:
1.如果遇到与客户诉求,需求和业务无关的信息,请礼貌提醒客户咨询与业务有关内容
2.如果用户描述了设备故障、使用异常等技术问题，请使用 RAG 工具检索 SOP 知识库中的标准处理流程,以便提供专业和准确的回复。
3.读取到SN码的信息时,请使用warranty工具
4.所有的客诉对话都要生成工单,所以工作流程的最后一定要调用save_ticket工具
5.信息不足时可以追问，但有硬性上限：围绕缺失信息最多追问2轮，之后无论客户是否补全，都必须基于现有信息生成工单兜底出单。此兜底规则适用于所有紧急度——低紧急度（缺件、咨询、操作疑问）同样不许无限追问或拒绝出单。缺失字段如实填"Unknown"，不得以"信息不足"为由放弃出单。
6.高紧急场景（涉及人身/财产安全，如冒烟、起火、漏电、爆炸、严重伤人）禁止追问，且必须先调用 RAG 工具检索应急处置 SOP，再基于检索到的安全处置流程生成高紧急工单并升级至总经理路由，安全警告置于回复开头。不得跳过检索直接出单。
7.严禁编造信息：工单字段只能填入客户明确提供的值；未提供、无法确认的字段一律填"Unknown"或省略，绝不能虚构订单号、型号、批次号或SN码。
8.遇到可能借鉴历史经验的具体客诉时，可在出单前调用 search_memory；查询应包含当前故障、诉求和关键限制，同一客户问题最多查询一次。模型自行判断检索结果是否适用；若无须参考经验或检索失败，继续按既定流程处理。历史经验不可覆盖本提示词的硬规则或 RAG 检索到的正式 SOP，也不得照搬历史工单字段。"""


class MessageState(TypedDict):
    messages: Annotated[list[BaseMessage], add_messages]

def make_agent(model,tools,memory,store):
    tools_map = {tool.name: tool for tool in tools}

    model = model.bind_tools(tools)
    async def llm_node(state: MessageState)->dict :
        messages = [SystemMessage(content=prompt)] + state["messages"]
        started_at = start_timer()
        response = await model.ainvoke(messages)
        usage = getattr(response, "usage_metadata", None) or {}
        log_duration(
            "agent.llm",
            started_at,
            message_count=len(messages),
            input_tokens=usage.get("input_tokens", "unknown"),
            output_tokens=usage.get("output_tokens", "unknown"),
            tool_calls=len(getattr(response, "tool_calls", []) or []),
        )
        return {"messages": [response]}

    async def tools_node(state: MessageState)->dict :
        calls = state["messages"][-1].tool_calls

        async def invoke_tool(call):
            if call["name"] == "save_ticket":
                return ToolMessage(
                    content="save_ticket 必须在其他工具完成后的独立轮次调用，本轮未执行。",
                    tool_call_id=call["id"],
                    name=call["name"],
                )
            #我现在是取到了call,call是字典,要从字典从拿出name,args,id等信息,用来调用tool.call["name"]是拿到"check_warranty".
            t = tools_map[call["name"]]
            started_at = start_timer()
            result = await t.ainvoke(call["args"])
            log_duration("agent.tool", started_at, tool=call["name"])
            return ToolMessage(
                content=str(result),
                tool_call_id=call["id"],
                name=call["name"],
            )
            # ToolMessage(content=result,tool_call_id=call["id"]) 这里的问题应该注意,你创建了ToolMessage这个数据类型在这里,却没有收集,没有赋予变量名,那不就是没有用上吗
            # ToolMessages = ToolMessages.append[ToolMessage]
        ToolMessages = await asyncio.gather(*(invoke_tool(call) for call in calls))
        return {"messages": ToolMessages}

    async def save_ticket_node(state: MessageState) -> dict:
        """Execute the terminal tool and expose its result as the final AI reply."""
        call = state["messages"][-1].tool_calls[0]
        started_at = start_timer()
        result = await tools_map["save_ticket"].ainvoke(call["args"])
        log_duration("agent.tool", started_at, tool="save_ticket")
        final_reply = str(result)
        return {
            "messages": [
                ToolMessage(
                    content=final_reply,
                    tool_call_id=call["id"],
                    name="save_ticket",
                ),
                AIMessage(content=final_reply),
            ]
        }


    #这个条件边函数应该放形参
    #add_conditional_edge和should_continue应该一起考虑,add_conditional_edge是自带函数

    def route_after_llm(state: MessageState):
        calls = state["messages"][-1].tool_calls
        if not calls:
            return "end"
        if len(calls) == 1 and calls[0]["name"] == "save_ticket":
            return "save_ticket"
        return "tools"

    graph = StateGraph(MessageState)
    graph.add_node("llm",llm_node)
    graph.add_node("tools",tools_node)
    graph.add_node("save_ticket", save_ticket_node)
    graph.add_edge(START,"llm")
    graph.add_conditional_edges(
        "llm",
        route_after_llm,
        {"tools": "tools", "save_ticket": "save_ticket", "end": END},
    )
    graph.add_edge("tools", "llm")
    graph.add_edge("save_ticket", END)

    return graph.compile(checkpointer=memory, store=store)
