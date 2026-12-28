import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import unittest

from cryptography.fernet import Fernet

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
            "cancel_orders", "cancel_order", "cancel_collection",
            "cleanup_orders",
        ):
            self.assertIn(expected, commands)

    def test_help_lists_all_new_commands(self):
        for command in (
            "/help", "/status", "/orders_status", "/auth", "/feed",
            "/settings", "/stats", "/profit", "/start_orders",
            "/cancel_orders", "/cancel_order ID",
            "/cancel_collection Название", "/cleanup_orders", "/gift",
            "#vault", "#listed", "#all",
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

    def test_cancel_command_parsers(self):
        self.assertEqual(core.parse_cancel_order_arg("/cancel_order 123"), "123")
        self.assertEqual(
            core.parse_cancel_order_arg("/cancel_order abc-123_Ok"),
            "abc-123_Ok",
        )
        self.assertIsNone(core.parse_cancel_order_arg("/cancel_order"))
        self.assertIsNone(core.parse_cancel_order_arg("/cancel_order ../bad"))

        self.assertEqual(
            core.parse_cancel_collection_arg(
                "/cancel_collection Foo Bar"
            ),
            "Foo Bar",
        )
        self.assertIsNone(
            core.parse_cancel_collection_arg("/cancel_collection")
        )

    def test_cancel_confirmation_is_bound_to_user(self):
        core.PENDING_CANCELS.clear()
        try:
            token, markup = core.create_cancel_confirmation(
                111, "order", "123"
            )
            buttons = markup.inline_keyboard[0]
            self.assertIn(f"target_cancel:yes:{token}", buttons[0].callback_data)

            # Другой пользователь не может подтвердить чужой запрос.
            self.assertIsNone(core.take_cancel_confirmation(token, 222))
            self.assertEqual(
                core.take_cancel_confirmation(token, 111)["value"], "123"
            )
            self.assertIsNone(core.take_cancel_confirmation(token, 111))
        finally:
            core.PENDING_CANCELS.clear()

    def test_optional_token_encryption(self):
        old_cipher = core.TOKEN_CIPHER
        try:
            core.TOKEN_CIPHER = None
            self.assertEqual(core.encrypt_token("plain"), "plain")
            self.assertEqual(core.decrypt_token("plain"), "plain")

            key = Fernet.generate_key()
            core.TOKEN_CIPHER = Fernet(key)
            encrypted = core.encrypt_token("secret-token")
            self.assertTrue(encrypted.startswith("enc:v1:"))
            self.assertNotEqual(encrypted, "secret-token")
            self.assertEqual(core.decrypt_token(encrypted), "secret-token")

            core.TOKEN_CIPHER = None
            self.assertEqual(core.decrypt_token(encrypted), "")
        finally:
            core.TOKEN_CIPHER = old_cipher

    def test_status_diagnostics_helpers(self):
        self.assertEqual(core.format_clock(0), "—")
        self.assertEqual(core.format_duration(65), "1 мин 5 сек")

        session = core.get_or_create_session(999000222)
        old = session.settings.get("auto_refresh_orders")
        try:
            session.settings["auto_refresh_orders"] = False
            self.assertIn("выключена", core.describe_next_order_run(session))

            core.record_mrkt_error(session, ValueError("boom"), "test")
            self.assertEqual(session.last_mrkt_error["text"], "boom")
            self.assertEqual(session.last_mrkt_error["source"], "test")
        finally:
            session.settings["auto_refresh_orders"] = old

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
