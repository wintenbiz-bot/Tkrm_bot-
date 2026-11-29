import asyncio
import os
import sys
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import unittest

import tests  # noqa: F401 — тестовый BOT_TOKEN и временные файлы
from orders_manager import MY_ORDERS_URL, OrdersManager


future = (
    datetime.now(timezone.utc) + timedelta(days=7)
).isoformat().replace("+00:00", "Z")
past = (
    datetime.now(timezone.utc) - timedelta(days=1)
).isoformat().replace("+00:00", "Z")

ORDERS = [
    {
        "id": "new-dup",
        "collectionName": "Test Coll",
        "priceMaxNanoTONs": 7130000000,
        "createdAt": "2026-11-25T02:20:00Z",
        "completedQuantity": 0,
        "totalQuantity": 5,
        "endAt": future,
    },
    {
        "id": "old-keep",
        "collectionName": "Test Coll",
        "priceMaxNanoTONs": 7130000000,
        "createdAt": "2026-11-25T02:10:00Z",
        "completedQuantity": 0,
        "totalQuantity": 5,
        "endAt": future,
    },
    {
        "id": "other-price",
        "collectionName": "Test Coll",
        "priceMaxNanoTONs": 5090000000,
        "createdAt": "2026-11-25T02:11:00Z",
        "completedQuantity": 0,
        "totalQuantity": 5,
        "endAt": future,
    },
    {
        "id": "expired",
        "collectionName": "Test Coll",
        "priceMaxNanoTONs": 7130000000,
        "createdAt": "2026-11-24T02:10:00Z",
        "completedQuantity": 0,
        "totalQuantity": 5,
        "endAt": past,
    },
]


class FakeResponse:
    status_code = 200
    text = ""

    def json(self):
        return {"orders": ORDERS, "cursor": "", "total": len(ORDERS)}


class FakeClient:
    def __init__(self):
        self.cancelled = []

    async def post(self, url, *args, **kwargs):
        if kwargs.get("json") is not None:
            assert url == MY_ORDERS_URL
            return FakeResponse()
        self.cancelled.append(url.rsplit("/", 1)[-1])
        return FakeResponse()


class CleanupTest(unittest.TestCase):
    def test_oldest_live_order_kept_per_price(self):
        config = tests.temp_config("cleanup.json", ["Test Coll"])
        mgr = OrdersManager({})
        client = FakeClient()

        result = asyncio.run(mgr.cleanup_duplicate_orders(
            client=client,
            file_path=config,
            dry_run=False,
        ))

        self.assertEqual(client.cancelled, ["new-dup"])
        self.assertEqual(result["kept"], 2)
        self.assertEqual(result["duplicates"], 1)
        self.assertEqual(result["cancelled"], 1)


if __name__ == "__main__":
    unittest.main()
