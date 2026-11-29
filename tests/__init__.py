"""Общая настройка тестов.

Никаких реальных токенов и пользовательских файлов: всё тестовое лежит
во временной папке. Переменные окружения должны быть выставлены ДО импорта
main_multiuser / server, поэтому это делается именно здесь.
"""

import hashlib
import hmac
import json
import os
import sys
import tempfile
import time
import urllib.parse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP_DIR = tempfile.mkdtemp(prefix="tkrm-tests-")

BOT_TOKEN = "123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11"
TEST_USER_ID = 1591310608

os.environ["BOT_TOKEN"] = BOT_TOKEN
os.environ["USERS_FILE"] = os.path.join(TMP_DIR, "users.json")
os.environ["PNL_CACHE_FILE"] = os.path.join(TMP_DIR, "pnl_cache.json")
os.environ["RENDER_EXTERNAL_URL"] = ""
os.environ.pop("WEBAPP_URL", None)
os.environ.pop("PUBLIC_URL", None)

if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


def make_init_data(user_id: int = TEST_USER_ID) -> str:
    """Подписанный initData для тестового бота."""
    user = json.dumps(
        {"id": user_id, "first_name": "Test", "language_code": "ru"},
        separators=(",", ":"),
    )
    auth_date = int(time.time())
    check_string = f"auth_date={auth_date}\nuser={user}"
    secret_key = hmac.new(
        b"WebAppData", BOT_TOKEN.encode("utf-8"), hashlib.sha256
    ).digest()
    received_hash = hmac.new(
        secret_key, check_string.encode("utf-8"), hashlib.sha256
    ).hexdigest()
    return urllib.parse.urlencode(
        {"user": user, "auth_date": auth_date, "hash": received_hash}
    )


def temp_config(name: str, collections: list) -> str:
    path = os.path.join(TMP_DIR, name)
    with open(path, "w", encoding="utf-8") as f:
        json.dump([{"collection": c} for c in collections], f)
    return path
