"""Тесты привязки Google Таблицы, cashflow в P&L и счётчиков профиля."""

import asyncio
import json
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
import server
from fastapi.testclient import TestClient


SHEET_URL = "https://script.google.com/macros/s/AKfycbxTestSheet123/exec"


class FakeResponse:
    def __init__(self, status_code=200, payload=None, text=""):
        self.status_code = status_code
        self._payload = payload
        self.text = text

    def json(self):
        if self._payload is None:
            raise ValueError("empty json")
        return self._payload


class FakeGiftsClient:
    """Подменяет POST /api/v1/gifts, отвечая по полю isListed."""

    def __init__(self, handler):
        self.handler = handler
        self.calls = []

    async def post(self, url, headers=None, json=None):
        payload = json or {}
        self.calls.append(payload)
        return self.handler(payload)


class SheetLinkTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="tkrm-sheet-test-")
        self.users_file = os.path.join(self.tmp, "users.json")
        self.links_file = os.path.join(self.tmp, "sheet_links.json")
        self.old_users = core.USER_SESSIONS.copy()
        core.USER_SESSIONS.clear()

        self.patcher = patch.multiple(
            core,
            USERS_FILE=self.users_file,
            SHEET_LINKS_FILE=self.links_file,
        )
        self.patcher.start()

    def tearDown(self):
        self.patcher.stop()
        core.USER_SESSIONS.clear()
        core.USER_SESSIONS.update(self.old_users)

    def test_link_is_bound_once_and_survives_reload(self):
        user_id = 777001
        session = core.get_or_create_session(user_id)

        self.assertTrue(core.bind_sheet_link(user_id, SHEET_URL))
        self.assertEqual(core.get_sheet_link(user_id), SHEET_URL)
        self.assertEqual(session.apps_script_url, SHEET_URL)

        # Новая ссылка не перезаписывает привязку.
        self.assertFalse(
            core.bind_sheet_link(user_id, SHEET_URL.replace("Test", "Other"))
        )
        self.assertEqual(core.get_sheet_link(user_id), SHEET_URL)

        core.save_users()
        self.assertTrue(os.path.exists(self.links_file))

        # Даже если users.json стёрли, ссылка остаётся в реестре.
        with open(self.users_file, "w", encoding="utf-8") as f:
            json.dump({}, f)
        core.USER_SESSIONS.clear()
        core.load_users()
        self.assertEqual(core.get_sheet_link(user_id), SHEET_URL)
        fresh_session = core.get_or_create_session(user_id)
        self.assertEqual(fresh_session.apps_script_url, SHEET_URL)

        # save_users() не теряет привязку и не вычищает чужие записи.
        core.save_users()
        with open(self.users_file, "r", encoding="utf-8") as f:
            stored = json.load(f)
        self.assertEqual(stored[str(user_id)]["apps_script_url"], SHEET_URL)

        stored["888002"] = {"auth_token": "other-user"}
        with open(self.users_file, "w", encoding="utf-8") as f:
            json.dump(stored, f)
        core.save_users()
        with open(self.users_file, "r", encoding="utf-8") as f:
            stored = json.load(f)
        self.assertIn("888002", stored)
        self.assertEqual(stored[str(user_id)]["apps_script_url"], SHEET_URL)

    def test_legacy_sheet_url_is_preserved_and_migrated(self):
        user_id = 777002
        with open(self.users_file, "w", encoding="utf-8") as f:
            json.dump({str(user_id): {"apps_script_url": SHEET_URL}}, f)

        core.USER_SESSIONS.clear()
        core.load_users()
        self.assertEqual(core.get_sheet_link(user_id), SHEET_URL)
        self.assertEqual(
            core.USER_SESSIONS[user_id].apps_script_url, SHEET_URL
        )

        # Привязка разовая и для старых ссылок.
        self.assertFalse(core.bind_sheet_link(user_id, SHEET_URL + "?x=1"))
        self.assertEqual(core.get_sheet_link(user_id), SHEET_URL)

        self.assertTrue(
            core.bind_sheet_link(user_id, SHEET_URL + "?x=1", force=True)
        )
        self.assertEqual(core.get_sheet_link(user_id), SHEET_URL + "?x=1")


class CashflowPnlTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="tkrm-pnl-test-")
        self.patcher = patch.multiple(
            profit_tracker,
            CACHE_FILE=os.path.join(self.tmp, "purchase_cache.json"),
            HISTORY_CACHE_DIR=os.path.join(self.tmp, "history_cache"),
        )
        self.patcher.start()

    def tearDown(self):
        self.patcher.stop()

    WITHDRAW_EVENT = {
        "type": "withdraw",
        "amount": -21000000000,
        "date": "2026-12-13T13:46:07.808822Z",
        "status": "Completed",
        "historyId": "d32d8176-456b-4a3e-b50f-69f3442dcf96",
        "withdrawalId": "89c149c3-830c-4c88-bf52-017a5184f263",
        "walletAddress": "UQAQQGYA5LlfI8QhBULZGKcY_eiHPcV9Bmtw1ONtvMcEWQDO",
        "boc": None,
    }
    DEPOSIT_EVENT = {
        "type": "deposit",
        "amount": 5000000000,
        "date": "2026-12-14T10:00:00Z",
        "status": "Completed",
        "historyId": "aaaa1111-456b-4a3e-b50f-69f3442dcf96",
    }

    def test_parse_cashflow_event(self):
        self.assertEqual(
            profit_tracker.parse_cashflow_event(self.WITHDRAW_EVENT),
            ("withdraw", 21000000000),
        )
        self.assertEqual(
            profit_tracker.parse_cashflow_event(self.DEPOSIT_EVENT),
            ("deposit", 5000000000),
        )
        # Незавершённые операции и события с подарком игнорируются.
        self.assertIsNone(
            profit_tracker.parse_cashflow_event({
                **self.WITHDRAW_EVENT,
                "status": "Pending",
            })
        )
        self.assertIsNone(
            profit_tracker.parse_cashflow_event({
                **self.WITHDRAW_EVENT,
                "gift": {"number": 42},
            })
        )

    def test_history_key_uses_event_ids(self):
        tracker = profit_tracker.ProfitTracker(
            headers={},
            telegram_id=0,
        )
        first = tracker._history_item_key(self.WITHDRAW_EVENT)
        second = tracker._history_item_key({
            **self.WITHDRAW_EVENT,
            "withdrawalId": "00000000-0000-0000-0000-000000000000",
        })
        self.assertIn("d32d8176", first)
        self.assertNotEqual(first, second)

    def test_monthly_stats_and_sheet_rows_include_cashflow(self):
        tracker = profit_tracker.ProfitTracker(
            headers={},
            telegram_id=0,
        )
        history = [
            self.WITHDRAW_EVENT,
            self.DEPOSIT_EVENT,
            {
                "type": "buy",
                "price": 1000000000,
                "date": "2026-12-01T10:00:00Z",
                "gift": {
                    "id": "gift-1",
                    "number": 123,
                    "collectionName": "Test Collection",
                },
            },
            {
                "type": "sell",
                "price": 1500000000,
                "date": "2026-12-02T10:00:00Z",
                "gift": {
                    "id": "gift-1",
                    "number": 123,
                    "collectionName": "Test Collection",
                },
            },
        ]

        stats = tracker.calculate_monthly_profit(history)
        month = stats["2026-12"]
        self.assertEqual(month["profit_nano"], 500000000)
        self.assertEqual(month["sales_count"], 1)
        self.assertEqual(month["deposit_nano"], 5000000000)
        self.assertEqual(month["withdraw_nano"], 21000000000)
        self.assertEqual(month["cashflow_count"], 2)

        cashflow_details = [
            d for d in month["details"] if d.get("kind") in ("deposit", "withdraw")
        ]
        self.assertEqual(len(cashflow_details), 2)
        by_kind = {d["kind"]: d for d in cashflow_details}
        self.assertEqual(by_kind["deposit"]["amount_ton"], 5.0)
        self.assertEqual(by_kind["deposit"]["profit_ton"], 5.0)
        self.assertEqual(by_kind["withdraw"]["amount_ton"], 21.0)
        self.assertEqual(by_kind["withdraw"]["profit_ton"], -21.0)

        trades = core.build_trades_for_sheet(history)
        cashflow_rows = [t for t in trades if t.get("kind") in ("deposit", "withdraw")]
        self.assertEqual(len(cashflow_rows), 2)
        by_kind = {r["kind"]: r for r in cashflow_rows}
        self.assertEqual(by_kind["deposit"]["sell_ton"], 5.0)
        self.assertEqual(by_kind["deposit"]["buy_ton"], 0)
        self.assertEqual(by_kind["deposit"]["status"], "Пополнение")
        self.assertEqual(by_kind["withdraw"]["buy_ton"], 21.0)
        self.assertEqual(by_kind["withdraw"]["sell_ton"], 0)
        self.assertEqual(by_kind["withdraw"]["status"], "Снятие средств")
        self.assertIn("d32d8176", by_kind["withdraw"]["title"])

        # Кэш для Mini App и /api/pnl отдают новые поля.
        with patch.object(core, "PNL_CACHE_FILE", os.path.join(tests.TMP_DIR, "pnl_cashflow_test.json")):
            core.save_pnl_cache(4242, stats)
            client = TestClient(server.app)
            body = client.get("/api/pnl", params={"telegram_id": "4242"}).json()
            month_api = body["months"][0]
            self.assertAlmostEqual(month_api["profit_ton"], 0.5)
            self.assertAlmostEqual(month_api["deposit_ton"], 5.0)
            self.assertAlmostEqual(month_api["withdraw_ton"], 21.0)
            self.assertEqual(month_api["cashflow_count"], 2)

        report = asyncio.run(core.render_profit_view(stats, "2026-12"))
        self.assertIn("Пополнения", report)
        self.assertIn("Снятие средств", report)
        self.assertIn("+5.00 TON", report)
        self.assertIn("21.00 TON", report)
        self.assertIn("d32d8176", report)


class UserStatsTest(unittest.TestCase):
    def _run_stats(self, handler):
        session = core.get_or_create_session(777003)
        expired = []
        session.mark_auth_expired = lambda source="unknown": expired.append(source) or False

        async def fake_balance(client, force=True):
            return 7 * core.NANO_TON

        fake_client = FakeGiftsClient(handler)
        token = core.CURRENT_SESSION.set(session)
        try:
            with patch.object(core, "get_balance_nano", fake_balance):
                result = asyncio.run(core.get_user_stats(fake_client))
        finally:
            core.CURRENT_SESSION.reset(token)
        return result, fake_client.calls, expired

    def test_fallback_classifies_gifts_when_filters_fail(self):
        def handler(payload):
            if "isListed" in payload:
                return FakeResponse(500, text="server error")
            return FakeResponse(200, {
                "gifts": [
                    {"id": 1, "isOnSale": False},
                    {"id": 2, "isOnSale": True},
                    {"id": 3, "isListed": False},
                ],
                "total": 3,
            })

        result, calls, _ = self._run_stats(handler)
        self.assertEqual(result["balance"], 7.0)
        self.assertEqual(result["inventory"], 2)
        self.assertEqual(result["listings"], 1)
        # 2 фильтрованных запроса + 1 без фильтра.
        self.assertEqual(len(calls), 3)

    def test_fallback_when_filters_return_zero(self):
        def handler(payload):
            if "isListed" in payload:
                return FakeResponse(200, {"total": 0, "gifts": []})
            return FakeResponse(200, {
                "items": [
                    {"status": "InVault"},
                    {"status": "OnSale"},
                    {"is_on_sale": True},
                ],
                "totalCount": 3,
            })

        result, _, _ = self._run_stats(handler)
        self.assertEqual(result["inventory"], 1)
        self.assertEqual(result["listings"], 2)

    def test_filtered_counts_and_cursor_pagination(self):
        def handler(payload):
            if payload.get("isListed") is False:
                if not payload.get("cursor"):
                    return FakeResponse(200, {
                        "gifts": [{"id": 1}],
                        "total": 2,
                        "cursor": "next-page",
                    })
                return FakeResponse(200, {
                    "gifts": [{"id": 2}],
                    "total": 2,
                    "cursor": "",
                })
            return FakeResponse(200, {"total": 4, "gifts": [{"id": 3}]})

        result, calls, _ = self._run_stats(handler)
        self.assertEqual(result["inventory"], 2)
        self.assertEqual(result["listings"], 4)
        self.assertEqual(len(calls), 3)

    def test_401_marks_auth_expired(self):
        def handler(payload):
            return FakeResponse(401, text="Unauthorized")

        result, calls, expired = self._run_stats(handler)
        self.assertEqual(result["inventory"], 0)
        self.assertEqual(result["listings"], 0)
        self.assertEqual(expired, ["gifts", "gifts", "gifts"])


if __name__ == "__main__":
    unittest.main()
