"""Тесты массовой проверки истории подарков профиля (/check_history)."""

import asyncio
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import tests  # noqa: F401 — настраивает окружение до импорта core
import main_multiuser as core
import profit_tracker


NANO = 1_000_000_000


class FakeResponse:
    def __init__(self, status_code=200, payload=None, text=""):
        self.status_code = status_code
        self._payload = payload
        self.text = text

    def json(self):
        if self._payload is None:
            raise ValueError("empty json")
        return self._payload


class FakeClient:
    def __init__(self, gifts_handler, history_events):
        self.gifts_handler = gifts_handler
        self.history_events = history_events
        self.gift_calls = []
        self.history_calls = []

    async def post(self, url, headers=None, json=None):
        self.gift_calls.append(json or {})
        return self.gifts_handler(json or {})

    async def get(self, url, headers=None, params=None):
        self.history_calls.append(params or {})
        return FakeResponse(200, self.history_events)


HISTORY = [
    {
        "type": "buy",
        "price": 2 * NANO,
        "date": "2026-12-01T10:00:00Z",
        "gift": {"id": "g1", "number": 101, "collectionName": "Alpha & <Beta>"},
    },
    {
        "type": "sell",
        "price": 3 * NANO,
        "date": "2026-12-02T10:00:00Z",
        "gift": {"id": "g1", "number": 101, "collectionName": "Alpha & <Beta>"},
    },
    {
        "type": "buy",
        "price": 5 * NANO,
        "date": "2026-12-03T10:00:00Z",
        "gift": {"id": "g2", "number": 102, "collectionName": "Gamma"},
    },
]

VAULT_GIFTS = [
    {"number": "101", "isOnSale": False},
    {"number": 103, "isOnSale": False},
]
LISTED_GIFTS = [
    {"number": 102, "isListed": True},
]


def gifts_handler(payload):
    if payload.get("isListed") is False:
        return FakeResponse(200, {"gifts": VAULT_GIFTS, "total": 2})
    if payload.get("isListed") is True:
        return FakeResponse(200, {"gifts": LISTED_GIFTS, "total": 1})
    return FakeResponse(200, {"gifts": VAULT_GIFTS + LISTED_GIFTS, "total": 3})


class GiftHistoryCheckTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="tkrm-history-check-")
        self.patcher = patch.multiple(
            profit_tracker,
            CACHE_FILE=os.path.join(self.tmp, "purchase_cache.json"),
            HISTORY_CACHE_DIR=os.path.join(self.tmp, "history_cache"),
        )
        self.patcher.start()
        self.session = core.get_or_create_session(777004)
        self.token = core.CURRENT_SESSION.set(self.session)

    def tearDown(self):
        core.CURRENT_SESSION.reset(self.token)
        self.patcher.stop()

    def test_scope_parser_and_keyboard(self):
        self.assertEqual(core.parse_gift_history_scope("vault"), "vault")
        self.assertEqual(core.parse_gift_history_scope("Хранилище"), "vault")
        self.assertEqual(core.parse_gift_history_scope("на продаже"), "listed")
        self.assertEqual(core.parse_gift_history_scope("sale"), "listed")
        self.assertEqual(core.parse_gift_history_scope("ВСЁ"), "all")
        self.assertEqual(core.parse_gift_history_scope("both"), "all")
        self.assertIsNone(core.parse_gift_history_scope("мусор"))

        callbacks = [
            btn.callback_data
            for row in core.make_gift_history_keyboard().inline_keyboard
            for btn in row
        ]
        self.assertEqual(callbacks, [
            "check_history:vault",
            "check_history:listed",
            "check_history:all",
        ])

    def test_short_history_commands(self):
        self.assertEqual(core.parse_short_history_command("#vault"), "vault")
        self.assertEqual(core.parse_short_history_command("#LISTED"), "listed")
        self.assertEqual(core.parse_short_history_command(" #all "), "all")
        self.assertIsNone(core.parse_short_history_command("#384069"))
        self.assertIsNone(core.parse_short_history_command("#both"))

        handler = next(
            h for h in core.dp.message.handlers
            if h.callback.__name__ == "cmd_short_check_history"
        )
        check_filter = handler.filters[0].callback
        for text in ("#vault", "#listed", "#all", "#ALL", "#vault "):
            msg = type("Msg", (), {"text": text})()
            self.assertTrue(check_filter(msg), text)
            self.assertIsNotNone(core.parse_short_history_command(text))
        for text in ("#384069", "#all_extra", "/all", "#all:foo"):
            msg = type("Msg", (), {"text": text})()
            self.assertFalse(check_filter(msg), text)

    def test_fetch_profile_gift_numbers_scopes(self):
        client = FakeClient(gifts_handler, HISTORY)
        self.assertEqual(
            asyncio.run(core.fetch_profile_gift_numbers(client, "vault")),
            ["101", "103"],
        )
        self.assertEqual(
            asyncio.run(core.fetch_profile_gift_numbers(client, "listed")),
            ["102"],
        )
        self.assertEqual(
            asyncio.run(core.fetch_profile_gift_numbers(client, "all")),
            ["101", "103", "102"],
        )

    def test_fetch_numbers_falls_back_when_filters_fail(self):
        def broken_filters(payload):
            if "isListed" in payload:
                return FakeResponse(500, text="error")
            return FakeResponse(200, {
                "gifts": VAULT_GIFTS + LISTED_GIFTS,
                "total": 3,
            })

        client = FakeClient(broken_filters, HISTORY)
        self.assertEqual(
            asyncio.run(core.fetch_profile_gift_numbers(client, "vault")),
            ["101", "103"],
        )
        self.assertEqual(
            asyncio.run(core.fetch_profile_gift_numbers(client, "listed")),
            ["102"],
        )

    def test_check_gifts_history_all_scopes(self):
        client = FakeClient(gifts_handler, HISTORY)
        vault = asyncio.run(core.check_gifts_history(client, "vault"))
        self.assertEqual(vault["total"], 2)
        self.assertEqual(vault["found"], 1)
        self.assertEqual(vault["without_history"], 1)
        self.assertEqual(vault["bought_count"], 1)
        self.assertEqual(vault["sold_count"], 1)
        self.assertAlmostEqual(vault["profit_ton"], 1.0)

        listed = asyncio.run(core.check_gifts_history(client, "listed"))
        self.assertEqual(listed["total"], 1)
        self.assertEqual(listed["found"], 1)
        self.assertEqual(listed["bought_count"], 1)
        self.assertEqual(listed["sold_count"], 0)
        self.assertEqual(listed["profit_ton"], 0)

        both = asyncio.run(core.check_gifts_history(client, "all"))
        self.assertEqual(both["total"], 3)
        self.assertEqual(both["found"], 2)
        self.assertEqual(both["without_history"], 1)
        self.assertEqual(both["bought_count"], 2)
        self.assertEqual(both["sold_count"], 1)
        self.assertAlmostEqual(both["profit_ton"], 1.0)
        # История загружается один раз на всю проверку.
        self.assertEqual(len(client.history_calls), 1)

    def test_render_report_escapes_html_and_splits_chunks(self):
        client = FakeClient(gifts_handler, HISTORY)
        result = asyncio.run(core.check_gifts_history(client, "all"))

        chunks = core.render_gift_history_check(result)
        self.assertEqual(len(chunks), 1)
        report = chunks[0]
        self.assertIn("Alpha &amp; &lt;Beta&gt;", report)
        self.assertNotIn("Alpha & <Beta>", report)
        self.assertIn("#103", report)
        self.assertIn("нет событий в истории", report)
        self.assertIn("+1.00 TON", report)

        short_chunks = core.render_gift_history_check(result, max_len=320)
        self.assertGreater(len(short_chunks), 1)
        for chunk in short_chunks:
            self.assertLessEqual(len(chunk), 320)
        self.assertIn("продолжение", short_chunks[1])

    def test_render_empty_report(self):
        chunks = core.render_gift_history_check({
            "scope": "listed",
            "total": 0,
            "found": 0,
            "without_history": 0,
            "bought_count": 0,
            "sold_count": 0,
            "profit_ton": 0,
            "items": [],
        })
        self.assertEqual(len(chunks), 1)
        self.assertIn("Подарков в выбранной группе не найдено", chunks[0])


if __name__ == "__main__":
    unittest.main()
