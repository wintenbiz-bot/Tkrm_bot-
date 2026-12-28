"""
Автоматическая CSRF-защита для запросов к MRKT API.

С декабря 2026 MRKT требует заголовок `X-XSRF-TOKEN` на все POST/PUT/PATCH/DELETE
авторизованные запросы. Токен выдаётся GET /api/v1/auth/csrf только при
наличии `access_token` в cookie (то есть для живой сессии пользователя).

Повторяем поведение фронтенда cdn.tgmrkt.io:
  • получаем токен один раз и кэшируем в памяти на сессию;
  • при 403 {"error": "CSRF_VALIDATION_FAILED"} принудительно обновляем
    токен и повторяем запрос ровно один раз;
  • токены не пишутся на диск и не логируются.
"""

import asyncio
import hashlib
import logging

import httpx

logger = logging.getLogger("mrkt_http")

CSRF_HEADER = "x-xsrf-token"
CSRF_URL = "https://api.tgmrkt.io/api/v1/auth/csrf"
API_PREFIX = "https://api.tgmrkt.io/api/v1/"
UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})

# Ключ кэша — хеш access_token (только в памяти процесса).
_csrf_cache: dict[str, str] = {}
_csrf_locks: dict[str, asyncio.Lock] = {}


def _cache_key(headers) -> str:
    raw = str(
        headers.get("cookie")
        or headers.get("authorization")
        or ""
    ).strip()
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def clear_csrf_cache(headers=None) -> None:
    """Сбросить кэш CSRF (например, при смене токена пользователя)."""
    if headers is None:
        _csrf_cache.clear()
        return
    _csrf_cache.pop(_cache_key(headers), None)


def is_csrf_error(response) -> bool:
    """True, если MRKT отклонил запрос именно из-за CSRF."""
    if getattr(response, "status_code", None) != 403:
        return False
    try:
        data = response.json()
    except Exception:
        return False
    return (
        isinstance(data, dict)
        and data.get("error") == "CSRF_VALIDATION_FAILED"
    )


def needs_csrf(method: str, url: str, headers) -> bool:
    """CSRF нужен только на запись в авторизованном MRKT API."""
    method = str(method).upper()
    url = str(url)
    if not url.startswith(API_PREFIX):
        return False
    if (
        method not in UNSAFE_METHODS
        and not url.startswith(API_PREFIX + "wallet/withdraw/tons")
    ):
        return False
    # Без access_token в cookie / authorization MRKT всё равно вернёт
    # {"token": null} — это неавторизованные запросы вроде POST /api/v1/auth.
    return bool(headers.get("cookie") or headers.get("authorization"))


async def fetch_csrf_token(client, headers, *, force_refresh: bool = False) -> str:
    """Получить (и закэшировать) CSRF-токен для текущей сессии."""
    key = _cache_key(headers)
    lock = _csrf_locks.setdefault(key, asyncio.Lock())

    async with lock:
        if force_refresh:
            _csrf_cache.pop(key, None)
        cached = _csrf_cache.get(key)
        if cached:
            return cached

        csrf_headers = {
            k: v for k, v in headers.items()
            if str(k).lower() != CSRF_HEADER
        }
        res = await client.get(CSRF_URL, headers=csrf_headers)
        if res.status_code >= 400:
            raise RuntimeError(f"CSRF endpoint returned {res.status_code}")
        token = str((res.json() or {}).get("token") or "").strip()
        if token:
            _csrf_cache[key] = token
        return token


class MrktAsyncClient(httpx.AsyncClient):
    """
    httpx.AsyncClient, который прозрачно добавляет `X-XSRF-TOKEN`
    ко всем авторизованным POST-запросам к MRKT и обновляет токен при 403.
    """

    async def request(self, method, url, *args, **kwargs):
        headers = kwargs.get("headers")
        if headers is None:
            headers = {}
            kwargs["headers"] = headers
        elif not hasattr(headers, "__setitem__"):
            # HeadersProxy / Mapping → редактируемая копия
            headers = dict(headers)
            kwargs["headers"] = headers

        if not needs_csrf(method, url, headers):
            return await super().request(method, url, *args, **kwargs)

        key = _cache_key(headers)
        if not headers.get(CSRF_HEADER):
            try:
                token = await fetch_csrf_token(self, headers)
            except Exception as e:
                logger.warning(
                    "⚠️ Не удалось получить CSRF-токен MRKT: %s",
                    type(e).__name__,
                )
            else:
                if token:
                    headers[CSRF_HEADER] = token

        response = await super().request(method, url, *args, **kwargs)
        if not is_csrf_error(response):
            return response

        # MRKT отклонил токен: принудительно обновляем и ретраим один раз.
        clear_csrf_cache(headers)
        try:
            fresh = await fetch_csrf_token(self, headers, force_refresh=True)
        except Exception as e:
            logger.warning(
                "⚠️ Не удалось обновить CSRF-токен MRKT: %s",
                type(e).__name__,
            )
            return response

        if not fresh or fresh == headers.get(CSRF_HEADER):
            return response

        headers[CSRF_HEADER] = fresh
        return await super().request(method, url, *args, **kwargs)
