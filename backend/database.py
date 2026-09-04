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
                    warranty_status VARCHAR(20)  NOT NULL DEFAULT 'Unknown'
                    

                    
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
        async with conn.cursor() as cur:
            await cur.execute(
                "SELECT expire_date FROM product_records WHERE sn_code = %s",(sn_code,)
            )
            row = await cur.fetchone()
    return row[0] if row else None

#生成ticket_id的函数,由硬编码生成,而不是llm自己瞎编
async def generate_ticket_id(pool) -> str:
    today =datetime.now().strftime("%Y%m%d")
    async with pool.acquire() as conn:
        async with conn.cursor() as cur:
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
            seq = (await cur.fetchone())[0]#fetchone()取出的是(seq,)的tuple格式数据,因为不知道tuple里面有几个字段,所以用tuple,然后再[0]取出seq数据.
        await conn.commit()
    return f"CS-{today}-{seq:04d}"

async def generate_extracted_data(pool,sn_code):
    async with pool.acquire() as conn:
        async with conn.cursor() as cur:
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
                    "model_number": row[0],
                    "batch_code": row[1],
                    "order_id": row[2],
                }
        await conn.commit()
    return extracted_data