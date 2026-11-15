"""工单认领的业务函数。"""

import json
import logging

from redis.exceptions import RedisError

from backend.database import claim_ticket_in_database, select_claimable_tickets


logger = logging.getLogger(__name__)


async def get_claimable_tickets(pool, redis_client, routing_decision: str) -> list[dict]:
    """按路由查询待认领工单，使用 Redis Cache-Aside 缓存。"""
    cache_key = f"tickets:claimable:{routing_decision}:v1"

    try:
        cached_value = await redis_client.get(cache_key)
        if cached_value is not None:
            return json.loads(cached_value)
    except (RedisError, json.JSONDecodeError) as exc:
        logger.warning("待认领工单缓存不可用，降级查询 MariaDB: %s", exc)

    claimable_tickets = await select_claimable_tickets(pool, routing_decision)

    try:
        await redis_client.setex(
            cache_key,
            30,
            json.dumps(claimable_tickets, ensure_ascii=False),
        )
    except RedisError as exc:
        logger.warning("待认领工单缓存写入失败，不影响数据库查询结果: %s", exc)

    return claimable_tickets


async def claim_ticket(
    pool,
    redis_client,
    ticket_id: str,
    operator_id: str,
    operator_role: str,
    routing_decision: str,
) -> bool:
    """认领工单，并在数据库提交成功后删除对应待认领缓存。"""
    claimed = await claim_ticket_in_database(
        pool,
        ticket_id,
        routing_decision,
        operator_id,
        operator_role,
    )
    if not claimed:
        return False

    try:
        await redis_client.delete(f"tickets:claimable:{routing_decision}:v1")
    except RedisError as exc:
        logger.warning("工单已认领，但待认领缓存删除失败: %s", exc)

    return True
