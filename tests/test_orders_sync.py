import asyncio
import os
import sys
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import unittest

import tests  # noqa: F401 — тестовый BOT_TOKEN и временные файлы
import orders_manager as om


FLOOR = 100 * om.NANO_TON


async def no_sleep(_seconds):
    return None


class FourOrdersTest(unittest.TestCase):
    def test_only_missing_orders_are_created(self):
        config = tests.temp_config("four-orders.json", ["Four Coll"])
        existing = [
            {
                "id": "a",
                "priceMaxNanoTONs": om.apply_discount(FLOOR, 30),
                "completedQuantity": 0,
                "totalQuantity": 5,
                "endAt": "2099-01-01T00:00:00Z",
            },
            {
                "id": "b",
                "priceMaxNanoTONs": om.apply_discount(FLOOR, 50),
                "completedQuantity": 0,
                "totalQuantity": 5,
                "endAt": "2099-01-01T00:00:00Z",
            },
        ]
        created = []

        async def fake_floor(self, client, collection):
            return FLOOR

        async def fake_existing(self, client, collection):
            return existing

        async def fake_create(
            self, client, collection, max_price_nano,
            discount_percent, quantity=5,
        ):
            created.append((discount_percent, max_price_nano / om.NANO_TON))
            return True

        mgr = om.OrdersManager({})
        with patch.object(om.OrdersManager, "get_collection_floor", fake_floor), \
             patch.object(om.OrdersManager, "get_orders_by_collection", fake_existing), \
             patch.object(om.OrdersManager, "_send_create_order_request", fake_create), \
             patch.object(om.asyncio, "sleep", no_sleep):
            result = asyncio.run(mgr.sync_orders_file(
                client=None,
                file_path=config,
                dry_run=False,
                discount_1=30,
                discount_2=50,
                discount_3=70,
                discount_4=90,
                discount_5=None,
                discount_6=None,
                discount_7=None,
                discount_8=None,
            ))

        self.assertEqual([d for d, _ in created], [70.0, 90.0])
        self.assertAlmostEqual(created[0][1], 30.0, places=2)
        self.assertAlmostEqual(created[1][1], 10.0, places=2)
        self.assertEqual(result["success"], 2)
        self.assertEqual(result["existing_kept"], 2)
        self.assertEqual(result["failed"], 0)

    def test_empty_discounts_create_nothing(self):
        config = tests.temp_config("empty-discounts.json", ["Empty Coll"])
        created = []
        floor_calls = []
        cancelled = []

        async def fake_floor(self, client, collection):
            floor_calls.append(collection)
            return FLOOR

        async def fake_existing(self, client, collection):
            return []

        async def fake_create(
            self, client, collection, max_price_nano,
            discount_percent, quantity=5,
        ):
            created.append(discount_percent)
            return True

        async def fake_cancel(self, client, collection):
            cancelled.append(collection)
            return 0

        mgr = om.OrdersManager({})
        patches = (
            patch.object(om.OrdersManager, "get_collection_floor", fake_floor),
            patch.object(om.OrdersManager, "get_orders_by_collection", fake_existing),
            patch.object(om.OrdersManager, "_send_create_order_request", fake_create),
            patch.object(om.OrdersManager, "cancel_orders_by_collection", fake_cancel),
            patch.object(om.asyncio, "sleep", no_sleep),
        )

        with patches[0], patches[1], patches[2], patches[3], patches[4]:
            # Пустая скидка пропускается, заполненная — создаётся.
            result = asyncio.run(mgr.sync_orders_file(
                client=None,
                file_path=config,
                discount_1=None,
                discount_2="",
                discount_3=70,
                discount_4=None,
                discount_5=None,
                discount_6=None,
                discount_7=None,
                discount_8=None,
            ))
            self.assertEqual(created, [70.0])
            self.assertEqual(result["success"], 1)

            # Все пустые — нет ни флора, ни ордеров, ни отмен.
            created.clear()
            floor_calls.clear()
            result = asyncio.run(mgr.sync_orders_file(
                client=None,
                file_path=config,
                discount_1=None,
                discount_2="",
                discount_3=None,
                discount_4=None,
                discount_5=None,
                discount_6=None,
                discount_7=None,
                discount_8=None,
            ))

        self.assertEqual(created, [])
        self.assertEqual(floor_calls, [])
        self.assertEqual(cancelled, [])
        self.assertEqual(result["success"], 0)
        self.assertEqual(result["skipped"], 1)


if __name__ == "__main__":
    unittest.main()
