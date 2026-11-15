"""待认领工单 Router 的本地接口测试，不连接 Redis 或 MariaDB。"""

from datetime import datetime, timedelta, timezone
import os
import unittest
from unittest.mock import AsyncMock, patch

os.environ.setdefault("LLM_API_KEY", "test-only")
os.environ.setdefault("DASHSCOPE_API_KEY", "test-only")
os.environ.setdefault("JWT_SECRET_KEY", "test-jwt-secret-for-local-unit-tests")

import jwt
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.config import JWT_ALGORITHM, JWT_SECRET_KEY
from backend.router.ticket_router import router


def make_access_token(role: str, expires_delta: timedelta = timedelta(minutes=5)) -> str:
    return jwt.encode(
        {
            "sub": "employee-001",
            "role": role,
            "exp": datetime.now(timezone.utc) + expires_delta,
        },
        JWT_SECRET_KEY,
        algorithm=JWT_ALGORITHM,
    )


class TicketRouterTest(unittest.TestCase):
    def setUp(self):
        app = FastAPI()
        app.state.pool = object()
        app.state.redis_client = object()
        app.include_router(router)
        self.app = app
        self.client = TestClient(app)

    def test_each_allowed_role_queries_its_own_route(self):
        role_to_route = {
            "frontline_worker": "frontline_worker",
            "manager_dashboard": "manager_dashboard",
            "general_manager_dashboard": "general_manager_dashboard",
        }

        with patch(
            "backend.router.ticket_router.get_claimable_tickets", new_callable=AsyncMock,
            return_value=[{"ticket_id": "CS-001", "issue_category": "缺件"}],
        ) as get_tickets:
            for role, expected_route in role_to_route.items():
                with self.subTest(role=role):
                    response = self.client.get(
                        "/tickets/claimable",
                        headers={"Authorization": f"Bearer {make_access_token(role)}"},
                    )

                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(
                        response.json(),
                        [{"ticket_id": "CS-001", "issue_category": "缺件"}],
                    )
                    get_tickets.assert_awaited_once_with(
                        self.app.state.pool,
                        self.app.state.redis_client,
                        expected_route,
                    )
                    get_tickets.reset_mock()

    def test_missing_token_returns_401(self):
        response = self.client.get("/tickets/claimable")

        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.headers["www-authenticate"], "Bearer")

    def test_expired_token_returns_401(self):
        response = self.client.get(
            "/tickets/claimable",
            headers={
                "Authorization": (
                    f"Bearer {make_access_token('frontline_worker', timedelta(minutes=-1))}"
                )
            },
        )

        self.assertEqual(response.status_code, 401)

    def test_token_signed_with_wrong_secret_returns_401(self):
        token = jwt.encode(
            {
                "sub": "employee-001",
                "role": "frontline_worker",
                "exp": datetime.now(timezone.utc) + timedelta(minutes=5),
            },
            "wrong-secret-that-is-long-enough-for-hs256-tests",
            algorithm=JWT_ALGORITHM,
        )

        response = self.client.get(
            "/tickets/claimable",
            headers={"Authorization": f"Bearer {token}"},
        )

        self.assertEqual(response.status_code, 401)

    def test_signed_but_unknown_role_returns_403(self):
        response = self.client.get(
            "/tickets/claimable",
            headers={"Authorization": f"Bearer {make_access_token('visitor')}"},
        )

        self.assertEqual(response.status_code, 403)

    def test_claim_success_passes_verified_identity_and_returns_processing(self):
        with patch(
            "backend.router.ticket_router.claim_ticket",
            new_callable=AsyncMock,
            return_value=True,
        ) as claim:
            response = self.client.post(
                "/tickets/CS-001/claim",
                headers={
                    "Authorization": f"Bearer {make_access_token('frontline_worker')}"
                },
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            {
                "ticket_id": "CS-001",
                "status": "processing",
                "assigned_to": "employee-001",
            },
        )
        claim.assert_awaited_once_with(
            self.app.state.pool,
            self.app.state.redis_client,
            "CS-001",
            "employee-001",
            "frontline_worker",
            "frontline_worker",
        )

    def test_claim_rejection_returns_409(self):
        with patch(
            "backend.router.ticket_router.claim_ticket",
            new_callable=AsyncMock,
            return_value=False,
        ):
            response = self.client.post(
                "/tickets/CS-002/claim",
                headers={
                    "Authorization": f"Bearer {make_access_token('manager_dashboard')}"
                },
            )

        self.assertEqual(response.status_code, 409)

    def test_unknown_role_cannot_claim_ticket(self):
        with patch(
            "backend.router.ticket_router.claim_ticket", new_callable=AsyncMock
        ) as claim:
            response = self.client.post(
                "/tickets/CS-003/claim",
                headers={"Authorization": f"Bearer {make_access_token('visitor')}"},
            )

        self.assertEqual(response.status_code, 403)
        claim.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
