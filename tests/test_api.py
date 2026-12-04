import os
import sys
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import unittest

import tests  # noqa: F401 — тестовый BOT_TOKEN и временные файлы
import main_multiuser as core
import server
from fastapi.testclient import TestClient


class SessionApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Без context manager'а lifespan (polling) не запускается.
        cls.client = TestClient(server.app)
        cls.init_data = tests.make_init_data()
        cls.session = core.get_or_create_session(tests.TEST_USER_ID)
        cls.session.auth_token = "test-token-1234567890abcdef1234567890abcdef"
        cls.session.auth_ok = True
        cls.session.orders_manager = None
        cls.session.ensure_services()

    def setUp(self):
        self.session.settings.clear()
        self.session.settings.update(core.DEFAULT_SETTINGS)
        self.session.orders_running = False
        self.session.orders_last_result = None

    def test_version_endpoint_reports_build(self):
        response = self.client.get("/api/version")
        body = response.json()

        self.assertEqual(response.status_code, 200)
        self.assertTrue(body["ok"])
        self.assertEqual(body["service"], "tkrm")
        self.assertTrue(body["version"])
        self.assertIn("uptime_seconds", body)
        self.assertIn("commands_registered", body)

    def test_ready_depends_on_polling_and_commands(self):
        class FakeTask:
            def done(self):
                return False

        old_task = server.RUNTIME.polling_task
        old_commands = core.COMMANDS_REGISTERED
        try:
            server.RUNTIME.polling_task = None
            core.COMMANDS_REGISTERED = False
            response = self.client.get("/api/ready")
            self.assertEqual(response.status_code, 503)
            self.assertFalse(response.json()["checks"]["polling"])

            server.RUNTIME.polling_task = FakeTask()
            core.COMMANDS_REGISTERED = True
            response = self.client.get("/api/ready")
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.json()["ready"])
        finally:
            server.RUNTIME.polling_task = old_task
            core.COMMANDS_REGISTERED = old_commands

    def test_rate_limit_blocks_excess_requests(self):
        server.RATE_LIMITS.clear()
        try:
            max_calls = server.RATE_LIMIT_RULES["orders"][0]
            for _ in range(max_calls):
                self.assertIsNone(
                    server.enforce_rate_limit(tests.TEST_USER_ID, "orders")
                )

            limited = server.enforce_rate_limit(
                tests.TEST_USER_ID, "orders"
            )
            self.assertEqual(limited.status_code, 429)
            self.assertIn("rate_limited", limited.body.decode("utf-8"))
            self.assertGreater(int(limited.headers["retry-after"]), 0)
        finally:
            server.RATE_LIMITS.clear()

    def test_orders_endpoint_starts_sync(self):
        called = []

        def fake_start(telegram_id):
            called.append(telegram_id)
            self.session.orders_running = True
            return True

        with patch.object(core, "start_orders_sync_task", fake_start):
            response = self.client.post("/api/session/orders", json={
                "init_data": self.init_data,
                "settings": {
                    "order_discount_1": 20,
                    "order_discount_2": 40,
                    "order_discount_3": 60,
                    "order_discount_4": 80,
                },
            })

        body = response.json()
        self.assertEqual(response.status_code, 200)
        self.assertTrue(body["started"])
        self.assertTrue(body["orders_running"])
        self.assertEqual(called, [tests.TEST_USER_ID])
        self.assertEqual(self.session.settings["order_discount_4"], 80.0)

    def test_empty_discounts_do_not_start_sync(self):
        called = []

        def fake_start(telegram_id):
            called.append(telegram_id)
            return True

        with patch.object(core, "start_orders_sync_task", fake_start):
            response = self.client.post("/api/session/orders", json={
                "init_data": self.init_data,
                "settings": {
                    "order_discount_1": None,
                    "order_discount_2": "",
                    "order_discount_3": "  ",
                    "order_discount_4": None,
                    "order_discount_5": None,
                    "order_discount_6": None,
                    "order_discount_7": None,
                    "order_discount_8": None,
                },
            })

        body = response.json()
        self.assertEqual(response.status_code, 200)
        self.assertTrue(body["no_orders"])
        self.assertFalse(body["started"])
        self.assertEqual(called, [])

    def test_preview_returns_prices_without_creating_orders(self):
        floor_calls = []
        create_calls = []

        # Патчим экземпляр, поэтому self в сигнатуре не нужен.
        async def fake_floor(client, collection):
            floor_calls.append(collection)
            return 100 * core.NANO_TON

        async def fake_existing(client, collection):
            return []

        async def fake_create(
            client, collection, max_price_nano,
            discount_percent, quantity=5,
        ):
            create_calls.append(collection)
            return True

        with patch.object(
            self.session.orders_manager, "get_collection_floor", fake_floor
        ), patch.object(
            self.session.orders_manager, "get_orders_by_collection", fake_existing
        ), patch.object(
            self.session.orders_manager, "_send_create_order_request", fake_create
        ):
            response = self.client.post("/api/session/orders/preview", json={
                "init_data": self.init_data,
                "limit": 2,
                "settings": {
                    "order_discount_1": 30,
                    "order_discount_2": 50,
                    "order_discount_3": 70,
                    "order_discount_4": 90,
                    "order_discount_5": None,
                    "order_discount_6": None,
                    "order_discount_7": None,
                    "order_discount_8": None,
                },
            })

        body = response.json()
        self.assertEqual(response.status_code, 200)
        self.assertTrue(body["ok"])
        self.assertFalse(body["no_orders"])
        self.assertEqual(len(body["preview"]), 2)
        self.assertEqual(floor_calls, [
            item["collection"] for item in body["preview"]
        ])

        first = body["preview"][0]
        self.assertAlmostEqual(first["floor_ton"], 100.0)
        self.assertEqual(
            [o["discount"] for o in first["orders"]],
            [30.0, 50.0, 70.0, 90.0],
        )
        self.assertEqual(
            [round(o["price_ton"], 2) for o in first["orders"]],
            [70.0, 50.0, 30.0, 10.0],
        )
        self.assertEqual(
            [o["status"] for o in first["orders"]],
            ["create", "create", "create", "create"],
        )
        self.assertEqual(first["to_create"], 4)
        self.assertEqual(first["already_placed"], 0)
        self.assertEqual(create_calls, [])

    def test_preview_marks_existing_orders(self):
        async def fake_floor(client, collection):
            return 100 * core.NANO_TON

        async def fake_existing(client, collection):
            # -70% от 100 TON = 30 TON — этот ордер уже стоит.
            return [{
                "id": "live-70",
                "collectionName": collection,
                "priceMaxNanoTONs": 30 * core.NANO_TON,
                "completedQuantity": 0,
                "totalQuantity": 5,
                "endAt": "2099-01-01T00:00:00Z",
            }]

        with patch.object(
            self.session.orders_manager, "get_collection_floor", fake_floor
        ), patch.object(
            self.session.orders_manager, "get_orders_by_collection", fake_existing
        ):
            response = self.client.post("/api/session/orders/preview", json={
                "init_data": self.init_data,
                "limit": 1,
                "settings": {
                    "order_discount_1": 30,
                    "order_discount_2": 50,
                    "order_discount_3": 70,
                    "order_discount_4": 90,
                    "order_discount_5": None,
                    "order_discount_6": None,
                    "order_discount_7": None,
                    "order_discount_8": None,
                },
            })

        body = response.json()
        self.assertEqual(response.status_code, 200)
        first = body["preview"][0]
        self.assertEqual(
            [o["status"] for o in first["orders"]],
            ["create", "create", "exists", "create"],
        )
        self.assertEqual(first["live_orders"], 1)
        self.assertEqual(first["already_placed"], 1)
        self.assertEqual(first["to_create"], 3)
        self.assertEqual(
            first["orders"][2]["status_label"], "уже стоит"
        )

    def test_preview_with_empty_discounts(self):
        async def fake_floor(client, collection):
            self.fail("Не должен запрашивать флор при пустых скидках")

        with patch.object(
            self.session.orders_manager, "get_collection_floor", fake_floor
        ):
            response = self.client.post("/api/session/orders/preview", json={
                "init_data": self.init_data,
                "settings": {
                    "order_discount_1": None,
                    "order_discount_2": "",
                    "order_discount_3": None,
                    "order_discount_4": None,
                    "order_discount_5": None,
                    "order_discount_6": None,
                    "order_discount_7": None,
                    "order_discount_8": None,
                },
            })

        body = response.json()
        self.assertEqual(response.status_code, 200)
        self.assertTrue(body["no_orders"])
        self.assertEqual(body["preview"], [])

    def test_preview_without_token(self):
        token = self.session.auth_token
        self.session.auth_token = ""
        try:
            response = self.client.post("/api/session/orders/preview", json={
                "init_data": self.init_data,
                "settings": {"order_discount_1": 30},
            })
        finally:
            self.session.auth_token = token

        body = response.json()
        self.assertEqual(response.status_code, 200)
        self.assertTrue(body["no_token"])
        self.assertEqual(body["preview"], [])


if __name__ == "__main__":
    unittest.main()
