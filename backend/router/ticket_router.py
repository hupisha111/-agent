"""工单查询与认领的 HTTP Router。"""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status

from backend.auth import EmployeeIdentity, get_current_employee
from backend.ticket_claim import claim_ticket, get_claimable_tickets


router = APIRouter(prefix="/tickets", tags=["tickets"])

ALLOWED_ROLES = {
    "frontline_worker",
    "manager_dashboard",
    "general_manager_dashboard",
}


@router.get("/claimable")
async def list_claimable_tickets(
    request: Request,
    employee: Annotated[EmployeeIdentity, Depends(get_current_employee)],
) -> list[dict]:
    """返回与当前员工角色对应的待认领工单。"""
    if employee.role not in ALLOWED_ROLES:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="当前员工角色无权查询待认领工单",
        )
    routing_decision = employee.role

    return await get_claimable_tickets(
        request.app.state.pool,
        request.app.state.redis_client,
        routing_decision,
    )


@router.post("/{ticket_id}/claim")
async def claim_ticket_endpoint(
    ticket_id: str,
    request: Request,
    employee: Annotated[EmployeeIdentity, Depends(get_current_employee)],
) -> dict:
    """由当前员工认领与自身角色对应的待认领工单。"""
    if employee.role not in ALLOWED_ROLES:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="当前员工角色无权认领工单",
        )
    routing_decision = employee.role

    claimed = await claim_ticket(
        request.app.state.pool,
        request.app.state.redis_client,
        ticket_id,
        employee.employee_id,
        employee.role,
        routing_decision,
    )
    if not claimed:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="工单不存在、无权认领或已被其他员工认领",
        )

    return {
        "ticket_id": ticket_id,
        "status": "processing",
        "assigned_to": employee.employee_id,
    }
