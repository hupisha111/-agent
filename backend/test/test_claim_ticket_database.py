"""工单认领数据库事务函数的本地单元测试，不连接 MariaDB。"""

import unittest

from backend.database import claim_ticket_in_database


class FakeCursor:
    def __init__(self, update_rowcount: int, fail_on_log_insert: bool = False):
        self.update_rowcount = update_rowcount
        self.fail_on_log_insert = fail_on_log_insert
        self.rowcount = 0
        self.executions = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc_value, traceback):
        return False

    async def execute(self, query, params):
        self.executions.append((query, params))
        if len(self.executions) == 1:
            self.rowcount = self.update_rowcount
        elif self.fail_on_log_insert:
            raise RuntimeError("operation log insert failed")


class FakeConnection:
    def __init__(self, cursor: FakeCursor):
        self.fake_cursor = cursor
        self.begin_count = 0
        self.commit_count = 0
        self.rollback_count = 0

    def cursor(self):
        return self.fake_cursor

    async def begin(self):
        self.begin_count += 1

    async def commit(self):
        self.commit_count += 1

    async def rollback(self):
        self.rollback_count += 1


class FakePool:
    def __init__(self, connection: FakeConnection):
        self.connection = connection

    def acquire(self):
        return self

    async def __aenter__(self):
        return self.connection

    async def __aexit__(self, exc_type, exc_value, traceback):
        return False


class ClaimTicketInDatabaseTest(unittest.IsolatedAsyncioTestCase):
    async def test_success_updates_ticket_logs_operation_and_commits(self):
        cursor = FakeCursor(update_rowcount=1)
        connection = FakeConnection(cursor)

        result = await claim_ticket_in_database(
            FakePool(connection),
            ticket_id="CS-001",
            routing_decision="frontline_worker",
            operator_id="employee-001",
            operator_role="frontline_worker",
        )

        self.assertTrue(result)
        self.assertEqual(connection.begin_count, 1)
        self.assertEqual(connection.commit_count, 1)
        self.assertEqual(connection.rollback_count, 0)
        self.assertEqual(len(cursor.executions), 2)

        update_sql, update_params = cursor.executions[0]
        self.assertIn("UPDATE tickets", update_sql)
        self.assertIn("AND assigned_to IS NULL", update_sql)
        self.assertIn("AND routing_decision = %s", update_sql)
        self.assertEqual(
            update_params,
            (
                "processing",
                "employee-001",
                "CS-001",
                "pending",
                "frontline_worker",
            ),
        )

        log_sql, log_params = cursor.executions[1]
        self.assertIn("INSERT INTO ticket_operation_logs", log_sql)
        self.assertEqual(
            log_params,
            (
                "CS-001",
                "employee-001",
                "frontline_worker",
                "claim",
                "pending",
                "processing",
            ),
        )

    async def test_unclaimable_ticket_rolls_back_without_log(self):
        cursor = FakeCursor(update_rowcount=0)
        connection = FakeConnection(cursor)

        result = await claim_ticket_in_database(
            FakePool(connection),
            ticket_id="CS-002",
            routing_decision="manager_dashboard",
            operator_id="employee-002",
            operator_role="manager_dashboard",
        )

        self.assertFalse(result)
        self.assertEqual(len(cursor.executions), 1)
        self.assertEqual(connection.commit_count, 0)
        self.assertEqual(connection.rollback_count, 1)

    async def test_log_failure_rolls_back_ticket_update(self):
        cursor = FakeCursor(update_rowcount=1, fail_on_log_insert=True)
        connection = FakeConnection(cursor)

        with self.assertRaisesRegex(RuntimeError, "operation log insert failed"):
            await claim_ticket_in_database(
                FakePool(connection),
                ticket_id="CS-003",
                routing_decision="general_manager_dashboard",
                operator_id="employee-003",
                operator_role="general_manager_dashboard",
            )

        self.assertEqual(len(cursor.executions), 2)
        self.assertEqual(connection.commit_count, 0)
        self.assertEqual(connection.rollback_count, 1)


if __name__ == "__main__":
    unittest.main()
