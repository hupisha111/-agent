import logging
from typing import Literal

from backend.database import insert_ticket, generate_ticket_id, generate_extracted_data
from langchain_core.tools import tool
from backend.test.perf_metrics import log_duration, start_timer

logger = logging.getLogger(__name__)


def make_save_ticket(pool):
    logger.info("make_save_ticket初始化完成")

    @tool
    async def save_ticket(
        issue_category: Literal[
            "Missing_Part",
            "Damaged_Part",
            "Hardware_Thermal_Runaway",
            "Functional_Failure",
            "Cosmetic_Damage",
            "Batch_Defect",
            "Operational_Error",
            "Documentation_Missing",
            "Packaging_Damage",
            "Other",
        ],
        business_impact: Literal["Normal", "Production_Stop", "Safety_Hazard"],
        urgency_level: Literal["low", "medium", "high"],
        routing_decision: Literal[
            "frontline_worker",
            "manager_dashboard",
            "general_manager_dashboard",
        ],
        auto_reply_sent: str,
        sn_code: str | None = None,
        warranty_status: Literal[
            "In_Warranty", "Out_of_Warranty", "Unknown"
        ] = "Unknown",
    ) -> str:
        """生成标准工单并存入数据库。所有字段都是独立参数，缺失的可选字段用 None/Unknown 兜底。

        Args:
            issue_category: 问题分类
            business_impact: 业务影响（Normal / Production_Stop / Safety_Hazard）
            urgency_level: 紧急度（low / medium / high）
            routing_decision: 路由分派对象（frontline_worker / manager_dashboard / general_manager_dashboard）
            auto_reply_sent: 发送给客户的自动回复内容
            sn_code: 产品序列号（可选，缺失不影响出单）
            warranty_status: 质保状态（可选，缺省为 Unknown）
        """
        # 扁平参数重组回数据库期望的嵌套结构
        total_started = start_timer()
        stage_started = start_timer()
        ticket_id = await generate_ticket_id(pool)
        log_duration("ticket.generate_id", stage_started)
        stage_started = start_timer()
        extracted_data = await generate_extracted_data(pool,sn_code)
        log_duration("ticket.lookup_product", stage_started, found=extracted_data.get("sn_code") is not None)
        ticket = {
            "ticket_id": ticket_id,
            "extracted_data": extracted_data,
            "agent_business_assessment": {
                "issue_category": issue_category,
                "business_impact": business_impact,
                "urgency_level": urgency_level,
                "warranty_status": warranty_status,
            },
            "routing_decision": routing_decision,
            "auto_reply_sent": auto_reply_sent,
        }

        stage_started = start_timer()
        await insert_ticket(pool, ticket)
        log_duration("ticket.insert", stage_started)
        log_duration("ticket.total", total_started)
        logger.info(f"工单 {ticket_id} 已生成")
        return f"{auto_reply_sent}\n\n工单 {ticket_id} 已成功生成并入库。"

    return save_ticket
