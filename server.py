"""
Единый сервис для Render:
  • Telegram-бот (aiogram polling) — в том же процессе;
  • Mini App (статический web/index.html);
  • внутренний API для безопасного входа и управления feed.

Запуск:
    uvicorn server:app --host 0.0.0.0 --port $PORT
"""

import asyncio
import hashlib
import hmac
import json
import logging
import os
import platform
import re
import time
import urllib.parse
from contextlib import asynccontextmanager
from datetime import datetime, timezone

import httpx

# MRKT известный чувствительностью к TLS-отпечатку: их рабочий пример
# использует curl_cffi. Если библиотеки нет — откатываемся на httpx.
try:
    from curl_cffi import AsyncSession as CurlAsyncSession
except ImportError:  # pragma: no cover
    CurlAsyncSession = None

from fastapi import Body, FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles

import main_multiuser as core
from monochrome_data import DEFAULT_MONOCHROME_FILE, load_monochrome_pairs
from orders_manager import build_order_specs

logger = logging.getLogger(__name__)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
WEB_DIR = os.path.join(BASE_DIR, "web")
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip() or core.BOT_TOKEN

MAX_INIT_DATA_AGE = 24 * 60 * 60

ORDERS_FILE_NAME = "orders_to_create.json"
ORDERS_PREVIEW_DEFAULT = 6
ORDERS_PREVIEW_MAX = 20
# Совпадает с tolerancem в orders_manager.sync_orders_file().
ORDERS_PRICE_TOLERANCE_PERCENT = 3.0

STARTED_AT = time.time()


def get_commit_sha() -> str:
    """Короткий commit SHA для проверки, что Render поднял нужную версию."""
    for name in ("RENDER_GIT_COMMIT", "GITHUB_SHA", "COMMIT_SHA"):
        value = os.getenv(name, "").strip()
        if value:
            return value[:40]

    git_dir = os.path.join(BASE_DIR, ".git")
    try:
        with open(os.path.join(git_dir, "HEAD"), "r", encoding="utf-8") as f:
            head = f.read().strip()

        if head.startswith("ref:"):
            ref = head[4:].strip()
            ref_path = os.path.join(git_dir, ref)
            if os.path.exists(ref_path):
                with open(ref_path, "r", encoding="utf-8") as f:
                    return f.read().strip()[:40]

            packed = os.path.join(git_dir, "packed-refs")
            if os.path.exists(packed):
                with open(packed, "r", encoding="utf-8") as f:
                    for line in f:
                        if line.startswith("#") or not line.strip():
                            continue
                        sha, _, name = line.partition(" ")
                        if name.strip() == ref:
                            return sha.strip()[:40]
        elif head:
            return head[:40]
    except Exception:
        pass

    return os.getenv("APP_VERSION", "").strip()[:40] or "unknown"


APP_VERSION = os.getenv("APP_VERSION", "").strip() or get_commit_sha()


class RuntimeState:
    """Состояние процессов, которое нельзя получить из users.json."""

    def __init__(self):
        self.polling_task = None
        self.polling_error = ""


RUNTIME = RuntimeState()

# Простая защита от случайного/злонамеренного спама в чувствительные эндпоинты.
# Хранится только в памяти: после рестарта окно начинается заново.
RATE_LIMITS = {}
RATE_LIMIT_RULES = {
    "auth": (10, 60),
    "orders": (10, 60),
}


def enforce_rate_limit(telegram_id: int, bucket: str):
    """Возвращает 429 JSONResponse, если лимит исчерпан, иначе None."""
    max_calls, window = RATE_LIMIT_RULES[bucket]
    key = (int(telegram_id), bucket)
    now = time.time()

    calls = [
        ts for ts in RATE_LIMITS.get(key, [])
        if now - ts < window
    ]
    if len(calls) >= max_calls:
        retry_after = max(1, int(window - (now - calls[0])))
        return JSONResponse(
            {
                "ok": False,
                "error": "rate_limited",
                "detail": f"Слишком много запросов. Повтори через {retry_after} сек.",
                "retry_after": retry_after,
            },
            status_code=429,
            headers={"Retry-After": str(retry_after)},
        )

    calls.append(now)
    RATE_LIMITS[key] = calls
    return None


def runtime_snapshot() -> dict:
    task = RUNTIME.polling_task
    polling_alive = bool(task is not None and not task.done())

    return {
        "service": "tkrm",
        "version": APP_VERSION,
        "commit": get_commit_sha(),
        "python": platform.python_version(),
        "started_at": datetime.fromtimestamp(
            STARTED_AT, tz=timezone.utc
        ).isoformat(),
        "uptime_seconds": int(time.time() - STARTED_AT),
        "polling_alive": polling_alive,
        "polling_error": RUNTIME.polling_error,
        "commands_registered": bool(core.COMMANDS_REGISTERED),
        "commands_error": core.COMMANDS_ERROR,
        "webapp_url": core.WEBAPP_URL,
    }


# ============================================================
# ПРОВЕРКА TELEGRAM initData
# ============================================================

def validate_init_data(init_data: str) -> int:
    """
    Проверяет подпись Telegram WebApp и возвращает telegram_id.

    Никаких «доверяем initDataUnsafe»: подпись считается на сервере
    через HMAC-SHA256 с ключом, выведенным из BOT_TOKEN.
    """
    if not init_data or not isinstance(init_data, str):
        raise HTTPException(400, "init_data обязателен")

    parsed = dict(
        urllib.parse.parse_qsl(
            init_data,
            keep_blank_values=True,
        )
    )

    received_hash = parsed.pop("hash", "")
    if not received_hash:
        raise HTTPException(401, "В initData нет hash")

    auth_date = int(parsed.get("auth_date") or 0)
    if auth_date and time.time() - auth_date > MAX_INIT_DATA_AGE:
        raise HTTPException(401, "initData устарел, открой Mini App заново")

    check_string = "\n".join(
        f"{key}={value}"
        for key, value in sorted(parsed.items())
    )

    secret_key = hmac.new(
        b"WebAppData",
        BOT_TOKEN.encode("utf-8"),
        hashlib.sha256,
    ).digest()

    expected_hash = hmac.new(
        secret_key,
        check_string.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()

    if not hmac.compare_digest(expected_hash, received_hash):
        raise HTTPException(401, "Неверная подпись initData")

    try:
        user = json.loads(parsed.get("user") or "{}")
    except Exception:
        raise HTTPException(400, "Не удалось прочитать user из initData")

    telegram_id = int(user.get("id") or 0)

    if telegram_id not in core.ALLOWED_USER_IDS:
        raise HTTPException(403, "Доступ закрыт")

    return telegram_id


def session_state(telegram_id: int) -> dict:
    session = core.get_or_create_session(telegram_id)
    return {
        "telegram_id": telegram_id,
        "auth_configured": bool(session.auth_token),
        "auth_ok": bool(session.auth_ok),
        "sheet_configured": bool(session.apps_script_url),
        "orders_running": bool(session.orders_running),
        "orders_last_result": session.orders_last_result,
        "feed_enabled": session.feed_active(),
        "feed_seconds_left": session.feed_seconds_left(),
        "feed_window_seconds": core.FEED_WINDOW_SECONDS,
        "settings": dict(session.settings),
    }


def normalize_auth_token(raw: str) -> str:
    """
    Пользователи часто копируют не только сам token, а кусок JSON,
    кавычки или 'Bearer '. Достаём из этого 32+ hex-символа.
    """
    value = str(raw or "").strip()
    if not value:
        return ""

    if value.lstrip().startswith("{"):
        try:
            value = str((json.loads(value) or {}).get("token") or "")
        except Exception:
            pass

    if value.lower().startswith("bearer "):
        value = value[7:].strip()

    value = value.strip().strip("\"'")

    match = re.search(r"[0-9a-fA-F]{32,}", value)
    return match.group(0) if match else value


# ============================================================
# LIFESPAN: бот живёт внутри FastAPI
# ============================================================

@asynccontextmanager
async def lifespan(app: FastAPI):
    await core.start_scheduled_tasks()
    await core.set_bot_commands()

    polling_task = asyncio.create_task(
        core.dp.start_polling(core.bot),
    )
    RUNTIME.polling_task = polling_task
    RUNTIME.polling_error = ""

    def _polling_done(task: asyncio.Task) -> None:
        if task.cancelled():
            return
        try:
            error = task.exception()
        except asyncio.CancelledError:
            return
        if error is not None:
            RUNTIME.polling_error = str(error)[:500]
            logger.error("Polling task stopped: %s", error)

    polling_task.add_done_callback(_polling_done)

    try:
        yield
    finally:
        RUNTIME.polling_task = None
        polling_task.cancel()
        try:
            await polling_task
        except (asyncio.CancelledError, Exception):
            pass

        for telegram_id in list(core.USER_POLL_TASKS):
            await core.stop_user_polling(telegram_id)

        for telegram_id in list(core.USER_ORDER_REFRESH_TASKS):
            await core.stop_order_refresh_loop(telegram_id)

        for task in list(core.USER_ORDER_SYNC_TASKS.values()):
            task.cancel()

        try:
            await core.bot.session.close()
        except Exception:
            pass


app = FastAPI(
    title="TKRM Mini App API",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


# ============================================================
# СТАРЫЕ ЭНДПОИНТЫ (совместимость)
# ============================================================

@app.get("/api/health")
def health():
    """Liveness. Остаётся мягким, чтобы transient-ошибки не роняли сервис."""
    return {
        "ok": True,
        "service": "tkrm",
        "version": APP_VERSION,
    }


@app.get("/api/version")
def version():
    """ Быстрая проверка: какая сборка поднята и жив ли polling. """
    snapshot = runtime_snapshot()
    return {"ok": True, **snapshot}


@app.get("/api/ready")
def ready():
    """Readiness для диагностики; health-check Render остаётся на /api/health."""
    snapshot = runtime_snapshot()
    is_ready = snapshot["polling_alive"] and snapshot["commands_registered"]

    if not is_ready:
        return JSONResponse(
            {
                "ok": False,
                "ready": False,
                "checks": {
                    "polling": snapshot["polling_alive"],
                    "commands": snapshot["commands_registered"],
                },
                **snapshot,
            },
            status_code=503,
        )

    return {"ok": True, "ready": True, "checks": {"polling": True, "commands": True}, **snapshot}


@app.get("/api/config")
def get_config():
    """Возвращает список валидных пар для Mini App."""
    try:
        pairs = load_monochrome_pairs(
            DEFAULT_MONOCHROME_FILE,
            base_dir=BASE_DIR,
        )
    except Exception:
        pairs = []

    matches = [
        {
            "collection": collection,
            "model_id": model,
            "backdrop_id": backdrop,
            "pair_key": f"{collection}|{model}|{backdrop}",
            "score": 1.0,
        }
        for collection, model, backdrop in pairs
    ]
    return {"matches": matches}


@app.get("/api/pnl")
def get_pnl(telegram_id: str = Query(...)):
    cache_path = core.PNL_CACHE_FILE
    if not os.path.exists(cache_path):
        return {"months": []}

    try:
        with open(cache_path, "r", encoding="utf-8") as f:
            all_data = json.load(f)
    except Exception as e:
        return {"error": str(e), "months": []}

    user_data = all_data.get(str(telegram_id), {})
    months = [
        {
            "month": month,
            "profit_ton": user_data[month].get("profit_ton", 0),
            "sales_count": user_data[month].get("sales_count", 0),
            "deposit_ton": user_data[month].get("deposit_ton", 0),
            "withdraw_ton": user_data[month].get("withdraw_ton", 0),
            "cashflow_count": user_data[month].get("cashflow_count", 0),
        }
        for month in sorted(user_data.keys())
    ]
    return {"months": months}


# ============================================================
# НОВЫЕ ЭНДПОИНТЫ MINI APP
# ============================================================

@app.post("/api/session/state")
async def api_session_state(payload: dict = Body(...)):
    telegram_id = validate_init_data(payload.get("init_data"))
    return session_state(telegram_id)


@app.post("/api/session/auth")
async def api_session_auth(payload: dict = Body(...)):
    """
    Два режима:

    1) без `token` — пытаемся обменять initData нашего бота на MRKT-токен.
       MRKT обычно проверяет подпись своим bot token и возвращает 403 —
       тогда пользователь один раз вставляет токен вручную.
    2) с `token` — сохраняем сразу, как команда `/auth`, без проверки
       через `/balance` (Mini App не должна блокировать сохранение).
    """
    init_data = payload.get("init_data")
    telegram_id = validate_init_data(init_data)

    limited = enforce_rate_limit(telegram_id, "auth")
    if limited:
        return limited

    token = normalize_auth_token(payload.get("token"))

    if not token:
        # Повторяем payload MRKT Web App:
        # {"data": initData, "photo": "...", "appId": null}
        try:
            parsed = dict(
                urllib.parse.parse_qsl(init_data, keep_blank_values=True)
            )
            user = json.loads(parsed.get("user") or "{}")
        except Exception:
            user = {}

        auth_payload = {"data": init_data, "appId": None}
        photo = user.get("photo_url")
        if photo:
            auth_payload["photo"] = photo

        try:
            if CurlAsyncSession is not None:
                async with CurlAsyncSession(impersonate="chrome") as client:
                    response = await client.post(
                        core.AUTH_URL,
                        json=auth_payload,
                    )
            else:
                async with core.MrktAsyncClient(timeout=15.0) as client:
                    response = await client.post(
                        core.AUTH_URL,
                        json=auth_payload,
                    )
        except Exception as e:
            logger.warning("⚠️ MRKT auth network error: %s", e)
            return JSONResponse(
                {
                    "ok": False,
                    "error": "network_error",
                    "detail": str(e)[:200],
                },
                status_code=502,
            )

        if response.status_code != 200:
            logger.warning(
                "⚠️ MRKT auth rejected: status=%s body=%s",
                response.status_code,
                response.text[:300],
            )
            return JSONResponse(
                {
                    "ok": False,
                    "error": "mrkt_auth_failed",
                    "detail": response.text[:200],
                },
                status_code=502,
            )

        try:
            token = str(
                (response.json() or {}).get("token") or ""
            ).strip()
        except Exception:
            token = ""

        if not token:
            return JSONResponse(
                {
                    "ok": False,
                    "error": "empty_token",
                    "detail": "MRKT не вернул token",
                },
                status_code=502,
            )
    # Ручной токен сохраняется точно так же, как команда /auth:
    # никакой дополнительной проверки через /balance. Если токен
    # не подойдёт, фоновые циклы сами пометят сессию невалидной.
    await core.apply_auth_token(
        telegram_id,
        token,
        source="miniapp_api",
    )

    return {
        "ok": True,
        "auth_configured": True,
        **session_state(telegram_id),
    }


@app.post("/api/session/feed")
async def api_session_feed(payload: dict = Body(...)):
    telegram_id = validate_init_data(payload.get("init_data"))
    enabled = bool(payload.get("enabled", True))

    if enabled:
        try:
            seconds = int(
                payload.get("seconds")
                or core.FEED_WINDOW_SECONDS
            )
        except (TypeError, ValueError):
            seconds = core.FEED_WINDOW_SECONDS

        try:
            await core.enable_feed_monitoring(telegram_id, seconds)
        except ValueError as e:
            return JSONResponse(
                {"ok": False, "error": "no_token", "detail": str(e)},
                status_code=400,
            )
    else:
        await core.disable_feed_monitoring(telegram_id)

    return {"ok": True, **session_state(telegram_id)}


@app.post("/api/session/settings")
async def api_session_settings(payload: dict = Body(...)):
    telegram_id = validate_init_data(payload.get("init_data"))
    session = core.get_or_create_session(telegram_id)

    core.apply_settings_dict(session, payload.get("settings") or {})

    if session.settings.get("auto_refresh_orders", False):
        await core.start_order_refresh_loop(telegram_id)
    else:
        await core.stop_order_refresh_loop(telegram_id)

    return {"ok": True, **session_state(telegram_id)}


def order_price_nano(order: dict) -> int:
    """Достаёт цену из ордера MRKT, не важно, как назвали поле."""
    raw = (
        (order or {}).get("priceMaxNanoTONs")
        or (order or {}).get("priceMax")
        or (order or {}).get("maxPrice")
        or (order or {}).get("price")
        or 0
    )
    try:
        return int(raw)
    except (TypeError, ValueError):
        return 0


def price_is_covered(target_nano: int, existing_prices: set[int]) -> bool:
    """Есть ли уже живой ордер на эту цену (с той же толерантностью, что и sync)."""
    if target_nano <= 0:
        return False
    tolerance = int(
        target_nano * (ORDERS_PRICE_TOLERANCE_PERCENT / 100.0)
    )
    return any(
        abs(price - target_nano) <= tolerance
        for price in existing_prices
    )


@app.post("/api/session/orders/preview")
async def api_session_orders_preview(payload: dict = Body(...)):
    """
    Предпросмотр ордеров: флор, цены и какие из них уже стоят.
    Только читает MRKT — НИКАКИХ запросов на создание/отмену ордеров.
    """
    telegram_id = validate_init_data(payload.get("init_data"))
    session = core.get_or_create_session(telegram_id)
    core.apply_settings_dict(session, payload.get("settings") or {})
    state = session_state(telegram_id)

    if not session.auth_token:
        return {
            "ok": True,
            "no_token": True,
            "preview": [],
            "detail": "Сначала подключи токен",
            **state,
        }

    if not core.has_order_discounts(session.settings):
        return {
            "ok": True,
            "no_orders": True,
            "preview": [],
            "detail": "Все поля скидок пустые — ордера не ставятся",
            **state,
        }

    try:
        limit = int(payload.get("limit") or ORDERS_PREVIEW_DEFAULT)
    except (TypeError, ValueError):
        limit = ORDERS_PREVIEW_DEFAULT
    limit = max(1, min(ORDERS_PREVIEW_MAX, limit))

    orders_path = os.path.join(core.BASE_DIR, ORDERS_FILE_NAME)
    try:
        with open(orders_path, "r", encoding="utf-8") as f:
            configured = json.load(f)
        if not isinstance(configured, list):
            raise ValueError("файл должен содержать список")
    except Exception as e:
        logger.exception("⚠️ Не удалось прочитать orders_to_create.json")
        return JSONResponse(
            {
                "ok": False,
                "error": "orders_file_error",
                "detail": str(e)[:200],
            },
            status_code=500,
        )

    collections = []
    for item in configured[:limit]:
        collection = item.get("collection") if isinstance(item, dict) else item
        collection = str(collection or "").strip()
        if collection and collection not in collections:
            collections.append(collection)
        if len(collections) >= limit:
            break

    discounts = [
        session.settings.get(key) for key in core.ORDER_DISCOUNT_KEYS
    ]
    session.ensure_services()

    preview = []
    async with core.MrktAsyncClient(timeout=15.0) as client:
        for collection in collections:
            floor_nano = await session.orders_manager.get_collection_floor(
                client, collection
            )
            specs = build_order_specs(floor_nano, discounts)

            # Только чтение: какие живые ордера уже стоят по этой коллекции.
            existing_orders = []
            if specs:
                existing_orders = await session.orders_manager.get_orders_by_collection(
                    client, collection
                )

            existing_prices = {
                price
                for price in (order_price_nano(o) for o in existing_orders)
                if price > 0
            }

            orders = []
            for price_nano, discount in specs:
                already_exists = price_is_covered(price_nano, existing_prices)
                orders.append({
                    "discount": discount,
                    "price_nano": price_nano,
                    "price_ton": round(price_nano / core.NANO_TON, 4),
                    "status": "exists" if already_exists else "create",
                    "status_label": "уже стоит" if already_exists else "будет создано",
                })

            preview.append({
                "collection": collection,
                "floor_nano": floor_nano,
                "floor_ton": round(floor_nano / core.NANO_TON, 4),
                "orders": orders,
                "live_orders": len(existing_orders),
                "already_placed": sum(
                    1 for o in orders if o["status"] == "exists"
                ),
                "to_create": sum(
                    1 for o in orders if o["status"] == "create"
                ),
                "floor_error": not bool(floor_nano),
            })

    return {
        "ok": True,
        "no_token": False,
        "no_orders": False,
        "limit": limit,
        "total_collections": len(configured),
        "preview": preview,
        **state,
    }


@app.post("/api/session/orders")
async def api_session_orders(payload: dict = Body(...)):
    """Запускает массовую установку ордеров (до 8 на коллекцию) для текущего пользователя."""
    telegram_id = validate_init_data(payload.get("init_data"))

    limited = enforce_rate_limit(telegram_id, "orders")
    if limited:
        return limited

    session = core.get_or_create_session(telegram_id)

    core.apply_settings_dict(session, payload.get("settings") or {})

    if not session.auth_token:
        return JSONResponse(
            {"ok": False, "error": "no_token", "detail": "Сначала подключи токен"},
            status_code=400,
        )

    if not core.has_order_discounts(session.settings):
        return {
            "ok": True,
            "started": False,
            "no_orders": True,
            "detail": "Все поля скидок пустые — ордера не ставятся",
            **session_state(telegram_id),
        }

    if not core.start_orders_sync_task(telegram_id):
        return JSONResponse(
            {"ok": False, "error": "already_running", "detail": "Уже выполняется"},
            status_code=409,
        )

    return {"ok": True, "started": True, **session_state(telegram_id)}


@app.get("/favicon.ico", include_in_schema=False)
def favicon():
    """Браузер всё равно просит /favicon.ico — убираем 404 из логов."""
    return Response(status_code=204)


# ============================================================
# СТАТИКА MINI APP — ПОСЛЕ API, ЧТОБЫ НЕ ПЕРЕХВАТЫВАТЬ /api/*
# ============================================================

app.mount(
    "/",
    StaticFiles(directory=WEB_DIR, html=True),
    name="miniapp",
)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        app,
        host="0.0.0.0",
        port=int(os.getenv("PORT", "8000")),
    )
