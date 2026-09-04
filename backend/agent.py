from langgraph.graph.message import add_messages
from typing import Annotated, TypedDict, List
from langchain_core.messages import BaseMessage ,SystemMessage, HumanMessage, ToolMessage, AIMessage
from langgraph.graph import StateGraph, START, END

prompt = """你是客诉处理智能体。你的回复必须专业、礼貌、有同理心。遇到安全隐患问题，安全警告必须置于回复开头。你的任务是接收,理解和分析客户发来的信息，收集关键证据和有用的信息，基于客观业务影响进行硬性定级，摈弃主观情绪判断,最终生成标准工单并给出专业回复。以下是一些务必遵循的准则:
1.如果遇到与客户诉求,需求和业务无关的信息,请礼貌提醒客户咨询与业务有关内容
2.如果用户描述了设备故障、使用异常等技术问题，请使用 RAG 工具检索 SOP 知识库中的标准处理流程,以便提供专业和准确的回复。
3.读取到SN码的信息时,请使用warranty工具
4.所有的客诉对话都要生成工单,所以工作流程的最后一定要调用save_ticket工具
5.信息不足时可以追问，但有硬性上限：围绕缺失信息最多追问2轮，之后无论客户是否补全，都必须基于现有信息生成工单兜底出单。此兜底规则适用于所有紧急度——低紧急度（缺件、咨询、操作疑问）同样不许无限追问或拒绝出单。缺失字段如实填"Unknown"，不得以"信息不足"为由放弃出单。
6.高紧急场景（涉及人身/财产安全，如冒烟、起火、漏电、爆炸、严重伤人）禁止追问，且必须先调用 RAG 工具检索应急处置 SOP，再基于检索到的安全处置流程生成高紧急工单并升级至总经理路由，安全警告置于回复开头。不得跳过检索直接出单。
7.严禁编造信息：工单字段只能填入客户明确提供的值；未提供、无法确认的字段一律填"Unknown"或省略，绝不能虚构订单号、型号、批次号或SN码。"""


class MessageState(TypedDict):
    messages: Annotated[list[BaseMessage], add_messages]

def make_agent(model,tools,memory):
    model = model.bind_tools(tools)
    async def llm_node(state)->dict :
        messages = [SystemMessage(content=prompt)] + state["messages"]
        response = await model.ainvoke(messages)
        return {"messages": [response]}

    async def tools_node(state: MessageState)->dict :
        tools_map = {t.name: t for t in tools}#对tool这个对象取出名字.从而方便名字到tool本身的映射.
        ToolMessages = []
        for call in state["messages"][-1].tool_calls:
            #我现在是取到了call,call是字典,要从字典从拿出name,args,id等信息,用来调用tool.call["name"]是拿到"check_warranty".
            t = tools_map[call["name"]]
            result = await t.ainvoke(call["args"])
            ToolMessages.append(ToolMessage(content=str(result),tool_call_id=call["id"]))
            # ToolMessage(content=result,tool_call_id=call["id"]) 这里的问题应该注意,你创建了ToolMessage这个数据类型在这里,却没有收集,没有赋予变量名,那不就是没有用上吗
            # ToolMessages = ToolMessages.append[ToolMessage]
        return {"messages": ToolMessages}


    #这个条件边函数应该放形参
    #add_conditional_edge和should_continue应该一起考虑,add_conditional_edge是自带函数

    def should_continue(state: MessageState):
        if state["messages"][-1].tool_calls:
            return "tools"
        else:
            return "end"

    graph = StateGraph(MessageState)
    graph.add_node("llm",llm_node)
    graph.add_node("tools",tools_node)
    graph.add_edge(START,"llm")
    graph.add_conditional_edges("llm",should_continue,{"tools": "tools","end": END})
    graph.add_edge("tools","llm")

    return graph.compile(checkpointer=memory)


