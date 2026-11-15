"""数据库读取函数的本地单元测试，不连接 MariaDB。"""

from datetime import date
import unittest

import aiomysql

from backend.database import (
    generate_extracted_data,
    generate_ticket_id,
    select_claimable_tickets,
    select_warranty,
)


class FakeCursor:
    def __init__(self, rows: list[dict] | None = None, row: dict | None = None):
        self.rows = rows
        self.row = row
        self.query = None
        self.params = None

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc_value, traceback):
        return False

    async def execute(self, query, params):
        self.query = query
        self.params = params

    async def fetchall(self):
        return self.rows

    async def fetchone(self):
        return self.row


class FakeConnection:
    def __init__(self, cursor: FakeCursor):
        self.fake_cursor = cursor
        self.cursor_type = None
        self.commit_count = 0

    def cursor(self, cursor_type=None):
        self.cursor_type = cursor_type
        return self.fake_cursor

    async def commit(self):
        self.commit_count += 1


class FakePool:
    def __init__(self, connection: FakeConnection):
        self.connection = connection

    def acquire(self):
        return self

    async def __aenter__(self):
        return self.connection

    async def __aexit__(self, exc_type, exc_value, traceback):
        return False


class SelectClaimableTicketsTest(unittest.IsolatedAsyncioTestCase):
    async def test_filters_pending_unassigned_tickets_by_route(self):
        rows = [{"ticket_id": "CS-20260922-0001", "issue_category": "缺件"}]
        cursor = FakeCursor(rows)
        connection = FakeConnection(cursor)
        pool = FakePool(connection)

        result = await select_claimable_tickets(pool, "frontline_worker")

        self.assertEqual(result, rows)
        self.assertIs(connection.cursor_type, aiomysql.DictCursor)
        self.assertEqual(cursor.params, ("pending", "frontline_worker"))
        self.assertIn("WHERE status = %s", cursor.query)
        self.assertIn("AND assigned_to IS NULL", cursor.query)
        self.assertIn("AND routing_decision = %s", cursor.query)


class ExistingDatabaseReadFunctionsTest(unittest.IsolatedAsyncioTestCase):
    async def test_select_warranty_returns_value_by_column_name(self):
        expected_expire_date = date(2027, 9, 22)
        cursor = FakeCursor(row={"expire_date": expected_expire_date})
        connection = FakeConnection(cursor)

        result = await select_warranty(FakePool(connection), "SN-001")

        self.assertEqual(result, expected_expire_date)
        self.assertIs(connection.cursor_type, aiomysql.DictCursor)

    async def test_generate_ticket_id_reads_seq_by_column_name(self):
        cursor = FakeCursor(row={"seq": 12})
        connection = FakeConnection(cursor)

        ticket_id = await generate_ticket_id(FakePool(connection))

        self.assertRegex(ticket_id, r"^CS-\d{8}-0012$")
        self.assertIs(connection.cursor_type, aiomysql.DictCursor)
        self.assertEqual(connection.commit_count, 1)

    async def test_generate_extracted_data_reads_each_field_by_name(self):
        cursor = FakeCursor(
            row={
                "model_number": "M-100",
                "batch_code": "B-2026",
                "order_id": "ORDER-001",
            }
        )
        connection = FakeConnection(cursor)

        result = await generate_extracted_data(FakePool(connection), "SN-001")

        self.assertEqual(
            result,
            {
                "sn_code": "SN-001",
                "model_number": "M-100",
                "batch_code": "B-2026",
                "order_id": "ORDER-001",
            },
        )
        self.assertIs(connection.cursor_type, aiomysql.DictCursor)
        self.assertEqual(connection.commit_count, 1)


if __name__ == "__main__":
    unittest.main()
