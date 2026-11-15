
"""数据库操作 —— MariaDB"""

import aiomysql
from datetime import datetime


async def init_tables(pool) -> None:
    """建表（启动时调用一次），结构对齐 save_ticket 的 ticket dict"""
    async with pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute("""
                CREATE TABLE IF NOT EXISTS tickets (
                    id              INT AUTO_INCREMENT PRIMARY KEY,

                    -- ticket top-level
                    ticket_id       VARCHAR(30)  NOT NULL UNIQUE,
                    routing_decision VARCHAR(30) NOT NULL,
                    auto_reply_sent TEXT         NOT NULL,

                    -- extracted_data
                    order_id        VARCHAR(50)  NULL,
                    model_number    VARCHAR(50)  NULL,
                    batch_code      VARCHAR(50)  NULL,
                    sn_code         VARCHAR(50)  NULL,

                    -- agent_business_assessment
                    issue_category  VARCHAR(50)  NOT NULL,
                    business_impact VARCHAR(30)  NOT NULL,
                    urgency_level   VARCHAR(10)  NOT NULL,
                    warranty_status VARCHAR(20)  NOT NULL DEFAULT 'Unknown',

                    -- ticket claim state
                    status          VARCHAR(20)  NOT NULL DEFAULT 'pending',
                    assigned_to     VARCHAR(50)  NULL,
                    INDEX idx_tickets_status_routing (status, routing_decision)
                )
            """)
            await cur.execute("""
                CREATE TABLE IF NOT EXISTS ticket_operation_logs (
                    id              INT AUTO_INCREMENT PRIMARY KEY,
                    ticket_id       VARCHAR(30) NOT NULL,
                    operator_id     VARCHAR(50) NOT NULL,
                    operator_role   VARCHAR(30) NOT NULL,
                    action          VARCHAR(30) NOT NULL,
                    old_status      VARCHAR(20) NOT NULL,
                    new_status      VARCHAR(20) NOT NULL,
                    created_at      DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
            """)
            await cur.execute("""
                CREATE TABLE IF NOT EXISTS ticket_sequences (
                    date_str VARCHAR(8) PRIMARY KEY,
                    seq      INT NOT NULL DEFAULT 0
                )
            """)
            await cur.execute("""
                CREATE TABLE IF NOT EXISTS product_records(
                    sn_code VARCHAR(30) PRIMARY KEY,
                    expire_date DATE NOT NULL,
                    model_number VARCHAR(30) NOT NULL,
                    batch_code VARCHAR(30) NOT NULL,
                    order_id VARCHAR(50) NOT NULL
                )
            """)
        await conn.commit()


async def insert_ticket(pool, ticket: dict) -> None:
    """写入工单"""
    extracted = ticket.get("extracted_data", {})
    assessment = ticket.get("agent_business_assessment", {})

    async with pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                """
                INSERT INTO tickets (
                    ticket_id, routing_decision, auto_reply_sent,
                    order_id, model_number, batch_code, sn_code,
                    issue_category, business_impact, urgency_level, warranty_status
                ) VALUES (
                    %s, %s, %s,
                    %s, %s, %s, %s,
                    %s, %s, %s, %s
                )
                """,
                (
                    ticket["ticket_id"],
                    ticket["routing_decision"],
                    ticket["auto_reply_sent"],
                    extracted.get("order_id"),
                    extracted.get("model_number"),
                    extracted.get("batch_code"),
                    extracted.get("sn_code"),
                    assessment["issue_category"],
                    assessment["business_impact"],
                    assessment["urgency_level"],
                    assessment.get("warranty_status", "Unknown"),

                ),
            )
        await conn.commit()

#查询product_records
async def select_warranty(pool,sn_code):
    async with pool.acquire() as conn:
        async with conn.cursor(aiomysql.DictCursor) as cur:
            await cur.execute(
                "SELECT expire_date FROM product_records WHERE sn_code = %s",(sn_code,)
            )
            row = await cur.fetchone()
    return row["expire_date"] if row else None


async def select_claimable_tickets(pool, routing_decision: str) -> list[dict]:
    """查询指定路由下仍待认领的工单。"""
    async with pool.acquire() as conn:
        async with conn.cursor(aiomysql.DictCursor) as cur:
            await cur.execute(
                """
                SELECT ticket_id, issue_category
                FROM tickets
                WHERE status = %s
                  AND assigned_to IS NULL
                  AND routing_decision = %s
                ORDER BY id ASC
                """,
                ("pending", routing_decision),
            )
            return await cur.fetchall()


async def claim_ticket_in_database(
    pool,
    ticket_id: str,
    routing_decision: str,
    operator_id: str,
    operator_role: str,
) -> bool:
    """在一个事务中认领工单并记录成功操作日志。"""
    async with pool.acquire() as conn:
        await conn.begin()
        try:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    UPDATE tickets
                    SET status = %s,
                        assigned_to = %s
                    WHERE ticket_id = %s
                      AND status = %s
                      AND assigned_to IS NULL
                      AND routing_decision = %s
                    """,
                    (
                        "processing",
                        operator_id,
                        ticket_id,
                        "pending",
                        routing_decision,
                    ),
                )

                if cur.rowcount != 1:
                    await conn.rollback()
                    return False

                await cur.execute(
                    """
                    INSERT INTO ticket_operation_logs (
                        ticket_id,
                        operator_id,
                        operator_role,
                        action,
                        old_status,
                        new_status
                    ) VALUES (%s, %s, %s, %s, %s, %s)
                    """,
                    (
                        ticket_id,
                        operator_id,
                        operator_role,
                        "claim",
                        "pending",
                        "processing",
                    ),
                )

            await conn.commit()
            return True
        except BaseException:
            await conn.rollback()
            raise


#生成ticket_id的函数,由硬编码生成,而不是llm自己瞎编
async def generate_ticket_id(pool) -> str:
    today =datetime.now().strftime("%Y%m%d")
    async with pool.acquire() as conn:
        async with conn.cursor(aiomysql.DictCursor) as cur:
            await cur.execute(
                """
                INSERT INTO ticket_sequences (date_str, seq)
                VALUES (%s, 1)
                ON DUPLICATE KEY UPDATE seq = seq + 1
                """,
                (today,),
            )
            await cur.execute(
                "SELECT seq FROM ticket_sequences WHERE date_str = %s",
                (today,),
            )
            seq = (await cur.fetchone())["seq"]
        await conn.commit()
    return f"CS-{today}-{seq:04d}"

async def generate_extracted_data(pool,sn_code):
    async with pool.acquire() as conn:
        async with conn.cursor(aiomysql.DictCursor) as cur:
            await cur.execute(
                """
                SELECT model_number,batch_code,order_id FROM product_records WHERE sn_code = %s
                """,
                (sn_code,),

            )
            row = await cur.fetchone()
            if row is None:
                extracted_data = {
                    "sn_code": None,
                    "model_number": None,
                    "batch_code": None,
                    "order_id": None,
                }
            else:
                extracted_data = {
                    "sn_code": sn_code,
                    "model_number": row["model_number"],
                    "batch_code": row["batch_code"],
                    "order_id": row["order_id"],
                }
        await conn.commit()
    return extracted_data
