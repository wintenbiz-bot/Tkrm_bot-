"""Проверка запроса /api/v1/gifts по данным DevTools и диагностики ошибок MRKT."""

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


HINT_DIR = os.path.join(ROOT, "подсказка- URL Запроса gifts")


def read_hint_payload(filename):
    """Разбирает вывод DevTools «Payload» вида 'key\\n: \\nvalue'."""
    path = os.path.join(HINT_DIR, filename)
    if not os.path.exists(path):
        return None
    with open(path, "r", encoding="utf-8") as f:
        lines = [line.strip() for line in f.read().splitlines()]
    result = {}
    for idx in range(len(lines) - 2):
        if lines[idx + 1] == ":":
            raw = lines[idx + 2]
            if raw in ("null", "true", "false"):
                result[lines[idx]] = {
                    "null": None, "true": True, "false": False
                }[raw]
            elif raw == '""' or raw == '':
                result[lines[idx]] = ""
            elif raw == "[]":
                result[lines[idx]] = []
            elif raw.isdigit():
                result[lines[idx]] = int(raw)
            else:
                result[lines[idx]] = raw.strip('"')
    return result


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
    def __init__(self, handler, history_events=None):
        self.handler = handler
        self.history_events = history_events or []
        self.gift_calls = []
        self.history_calls = 0

    async def post(self, url, headers=None, json=None):
        payload = json or {}
        self.gift_calls.append(payload)
        return self.handler(payload)

    async def get(self, url, headers=None, params=None):
        self.history_calls += 1
        return FakeResponse(200, self.history_events)


class GiftsRequestDiagnosticsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="tkrm-gifts-diag-")
        self.patcher = patch.multiple(
            profit_tracker,
            CACHE_FILE=os.path.join(self.tmp, "purchase_cache.json"),
            HISTORY_CACHE_DIR=os.path.join(self.tmp, "history_cache"),
        )
        self.patcher.start()
        self.session = core.get_or_create_session(777009)
        self.token = core.CURRENT_SESSION.set(self.session)

    def tearDown(self):
        core.CURRENT_SESSION.reset(self.token)
        self.patcher.stop()

    def test_base_payload_matches_devtools_hint(self):
        for name in (
            "gifts Полезная нагрузка.txt",
            "giftsПолезная нагрузка.txt",
        ):
            hint = read_hint_payload(name)
            if hint is None:
                self.skipTest(f"Нет файла подсказки: {name}")
            expected = dict(hint)
            is_listed = expected.pop("isListed")
            self.assertEqual(core._base_gifts_payload(), expected, name)
            self.assertIsInstance(is_listed, bool)

    def test_hint_preview_counts_are_parsed(self):
        vault_hint = read_hint_payload("gifts предварительный просмотр.txt")
        listed_hint = read_hint_payload("giftsпредварительный просмотр.txt")
        if vault_hint is None or listed_hint is None:
            self.skipTest("Нет файлов предпросмотра DevTools")

        vault_gift = {
            "number": 3549,
            "id": "85cef641-1b63-49b6-8124-15e76343a7ad",
            "isMine": True,
            "isOnSale": False,
            "collectionTitle": "Mask",
        }
        listed_gifts = [
            {"number": 4000 + i, "isOnSale": True}
            for i in range(5)
        ]

        def handler(payload):
            if payload.get("isListed") is False:
                return FakeResponse(200, {
                    "gifts": [vault_gift], "total": 1, "cursor": None,
                })
            if payload.get("isListed") is True:
                return FakeResponse(200, {
                    "gifts": listed_gifts, "total": 5, "cursor": None,
                })
            return FakeResponse(200, {
                "gifts": [vault_gift] + listed_gifts, "total": 6,
            })

        async def fake_balance(client, force=True):
            return 10 * core.NANO_TON

        client = FakeClient(handler)
        with patch.object(core, "get_balance_nano", fake_balance):
            stats = asyncio.run(core.get_user_stats(client))

        self.assertEqual(stats["inventory"], 1)
        self.assertEqual(stats["listings"], 5)
        self.assertIsNone(stats["gifts_error"])

    def test_404_empty_body_is_reported_not_hidden(self):
        def handler(payload):
            return FakeResponse(404, text="")

        async def fake_balance(client, force=True):
            return 0

        client = FakeClient(handler)
        with (
            patch.object(core, "get_balance_nano", fake_balance),
            patch.object(core, "notify_auth_expired", lambda _tid: asyncio.sleep(0)),
        ):
            stats = asyncio.run(core.get_user_stats(client))

        self.assertEqual(stats["inventory"], 0)
        self.assertEqual(stats["listings"], 0)
        self.assertIn("HTTP 404", stats["gifts_error"])
        self.assertIn("пустой ответ", stats["gifts_error"])

        client2 = FakeClient(handler, history_events=[])
        result = asyncio.run(core.check_gifts_history(client2, "all"))
        self.assertEqual(result["total"], 0)
        self.assertTrue(result["errors"])
        self.assertTrue(any("HTTP 404" in e for e in result["errors"]))
        report = core.render_gift_history_check(result)[0]
        self.assertIn("/auth СВЕЖИЙ_AUTH_TOKEN", report)
        self.assertNotIn("Подарков в выбранной группе не найдено", report)


if __name__ == "__main__":
    unittest.main()
