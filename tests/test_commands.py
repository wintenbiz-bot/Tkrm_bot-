import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import unittest

import tests  # noqa: F401 — настраивает окружение до импорта core
import main_multiuser as core


class CommandsTest(unittest.TestCase):
    def test_bot_commands_are_valid(self):
        commands = [c.command for c in core.BOT_COMMANDS]
        self.assertEqual(len(commands), len(set(commands)))
        self.assertLessEqual(len(commands), 100)

        for command in core.BOT_COMMANDS:
            self.assertTrue(1 <= len(command.command) <= 32)
            self.assertTrue(1 <= len(command.description) <= 256)

        for expected in (
            "start", "help", "status", "orders_status", "auth",
            "settings", "feed", "stats", "profit", "start_orders",
            "cancel_orders", "cleanup_orders",
        ):
            self.assertIn(expected, commands)

    def test_help_lists_all_new_commands(self):
        for command in (
            "/help", "/status", "/orders_status", "/auth", "/feed",
            "/settings", "/stats", "/profit", "/start_orders",
            "/cancel_orders", "/cleanup_orders", "/gift",
        ):
            self.assertIn(command, core.HELP_TEXT)

    def test_default_webapp_url(self):
        # tests/__init__.py очищает WEBAPP_URL и RENDER_EXTERNAL_URL.
        self.assertEqual(core.WEBAPP_URL, "https://tkrm-bot.onrender.com/")

    def test_has_order_discounts(self):
        keys = core.ORDER_DISCOUNT_KEYS
        self.assertFalse(core.has_order_discounts({key: None for key in keys}))
        self.assertFalse(core.has_order_discounts({key: "" for key in keys}))
        self.assertFalse(core.has_order_discounts({key: "  " for key in keys}))
        self.assertTrue(core.has_order_discounts({keys[0]: 0}))
        self.assertTrue(core.has_order_discounts({keys[0]: "30"}))
        self.assertFalse(core.has_order_discounts({keys[0]: 100}))

    def test_apply_settings_keeps_empty_discounts_empty(self):
        session = core.get_or_create_session(999000111)
        session.settings.clear()
        session.settings.update(core.DEFAULT_SETTINGS)

        core.apply_settings_dict(session, {
            "order_discount_1": None,
            "order_discount_2": "",
            "order_discount_3": "  ",
            "order_discount_4": "70",
        })

        self.assertIsNone(session.settings["order_discount_1"])
        self.assertIsNone(session.settings["order_discount_2"])
        self.assertIsNone(session.settings["order_discount_3"])
        self.assertEqual(session.settings["order_discount_4"], 70.0)
        self.assertTrue(core.has_order_discounts(session.settings))


if __name__ == "__main__":
    unittest.main()
