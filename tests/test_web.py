import os
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class WebUiTest(unittest.TestCase):
    def test_key_controls_present(self):
        path = os.path.join(ROOT, "web", "index.html")
        with open(path, "r", encoding="utf-8") as f:
            html = f.read()

        for token in (
            'id="ordersPreview"',
            'id="saveStatus"',
            'id="ordersReportGroup"',
            "persistSettings",
            'aria-live="polite"',
            'role="dialog"',
        ):
            self.assertIn(token, html)

        self.assertNotIn(
            "Бот проверит все коллекции из конфига",
            html,
        )


if __name__ == "__main__":
    unittest.main()
