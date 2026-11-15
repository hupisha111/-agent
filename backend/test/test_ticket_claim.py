"""工单待认领缓存查询的本地单元测试，不连接 Redis 或 MariaDB。"""

import json
import unittest
from unittest.mock import AsyncMock, patch

from redis.exceptions import RedisError

from backend.ticket_claim import claim_ticket, get_claimable_tickets


class GetClaimableTicketsTest(unittest.IsolatedAsyncioTestCase):
    async def test_cache_hit_returns_cached_tickets_without_database_query(self):
        cached_tickets = [{"ticket_id": "CS-001", "issue_category": "缺件"}]
        redis_client = AsyncMock()
        redis_client.get.return_value = json.dumps(cached_tickets, ensure_ascii=False)

        with patch(
            "backend.ticket_claim.select_claimable_tickets", new_callable=AsyncMock
        ) as select_tickets:
            result = await get_claimable_tickets(
                pool=object(),
                redis_client=redis_client,
                routing_decision="frontline_worker",
            )

        self.assertEqual(result, cached_tickets)
        redis_client.get.assert_awaited_once_with(
            "tickets:claimable:frontline_worker:v1"
        )
        redis_client.setex.assert_not_awaited()
        select_tickets.assert_not_awaited()

    async def test_cache_miss_queries_database_and_populates_cache(self):
        database_tickets = [{"ticket_id": "CS-002", "issue_category": "漏电"}]
        pool = object()
        redis_client = AsyncMock()
        redis_client.get.return_value = None

        with patch(
            "backend.ticket_claim.select_claimable_tickets", new_callable=AsyncMock,
            return_value=database_tickets,
        ) as select_tickets:
            result = await get_claimable_tickets(
                pool=pool,
                redis_client=redis_client,
                routing_decision="manager_dashboard",
            )

        self.assertEqual(result, database_tickets)
        select_tickets.assert_awaited_once_with(pool, "manager_dashboard")
        cache_key, ttl, cache_value = redis_client.setex.await_args.args
        self.assertEqual(cache_key, "tickets:claimable:manager_dashboard:v1")
        self.assertEqual(ttl, 30)
        self.assertEqual(json.loads(cache_value), database_tickets)

    async def test_redis_read_failure_falls_back_to_database_result(self):
        database_tickets = [{"ticket_id": "CS-003", "issue_category": "冒烟"}]
        pool = object()
        redis_client = AsyncMock()
        redis_client.get.side_effect = RedisError("Redis unavailable")
        redis_client.setex.side_effect = RedisError("Redis unavailable")

        with patch(
            "backend.ticket_claim.select_claimable_tickets", new_callable=AsyncMock,
            return_value=database_tickets,
        ) as select_tickets:
            result = await get_claimable_tickets(
                pool=pool,
                redis_client=redis_client,
                routing_decision="general_manager_dashboard",
            )

        self.assertEqual(result, database_tickets)
        select_tickets.assert_awaited_once_with(pool, "general_manager_dashboard")

    async def test_invalid_cached_json_falls_back_to_database_and_refreshes_cache(self):
        database_tickets = [{"ticket_id": "CS-004", "issue_category": "异响"}]
        pool = object()
        redis_client = AsyncMock()
        redis_client.get.return_value = "not-json"

        with patch(
            "backend.ticket_claim.select_claimable_tickets", new_callable=AsyncMock,
            return_value=database_tickets,
        ) as select_tickets:
            result = await get_claimable_tickets(
                pool=pool,
                redis_client=redis_client,
                routing_decision="frontline_worker",
            )

        self.assertEqual(result, database_tickets)
        select_tickets.assert_awaited_once_with(pool, "frontline_worker")
        self.assertEqual(json.loads(redis_client.setex.await_args.args[2]), database_tickets)


class ClaimTicketTest(unittest.IsolatedAsyncioTestCase):
    async def test_database_success_deletes_route_cache_and_returns_true(self):
        pool = object()
        redis_client = AsyncMock()

        with patch(
            "backend.ticket_claim.claim_ticket_in_database",
            new_callable=AsyncMock,
            return_value=True,
        ) as claim_in_database:
            result = await claim_ticket(
                pool=pool,
                redis_client=redis_client,
                ticket_id="CS-001",
                operator_id="employee-001",
                operator_role="frontline_worker",
                routing_decision="frontline_worker",
            )

        self.assertTrue(result)
        claim_in_database.assert_awaited_once_with(
            pool,
            "CS-001",
            "frontline_worker",
            "employee-001",
            "frontline_worker",
        )
        redis_client.delete.assert_awaited_once_with(
            "tickets:claimable:frontline_worker:v1"
        )

    async def test_database_rejection_returns_false_without_deleting_cache(self):
        redis_client = AsyncMock()

        with patch(
            "backend.ticket_claim.claim_ticket_in_database",
            new_callable=AsyncMock,
            return_value=False,
        ):
            result = await claim_ticket(
                pool=object(),
                redis_client=redis_client,
                ticket_id="CS-002",
                operator_id="employee-002",
                operator_role="manager_dashboard",
                routing_decision="manager_dashboard",
            )

        self.assertFalse(result)
        redis_client.delete.assert_not_awaited()

    async def test_cache_delete_failure_does_not_undo_database_success(self):
        redis_client = AsyncMock()
        redis_client.delete.side_effect = RedisError("Redis unavailable")

        with patch(
            "backend.ticket_claim.claim_ticket_in_database",
            new_callable=AsyncMock,
            return_value=True,
        ):
            result = await claim_ticket(
                pool=object(),
                redis_client=redis_client,
                ticket_id="CS-003",
                operator_id="employee-003",
                operator_role="general_manager_dashboard",
                routing_decision="general_manager_dashboard",
            )

        self.assertTrue(result)


if __name__ == "__main__":
    unittest.main()
