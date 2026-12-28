"""Тесты автоматической CSRF-защиты MRKT (X-XSRF-TOKEN)."""

import asyncio
import unittest
from collections.abc import Mapping

import httpx

import mrkt_http
from mrkt_http import CSRF_HEADER, CSRF_URL, MrktAsyncClient, clear_csrf_cache

AUTH_HEADERS = {
    "authorization": "test-access-token",
    "cookie": "access_token=test-access-token",
}


class FakeMrktClient(MrktAsyncClient):
    """Не ходит в сеть: отдаёт заранее настроенные ответы и пишет запросы."""

    def __init__(self, handler):
        super().__init__()
        self._handler = handler
        self.calls = []

    async def send(self, request, *args, **kwargs):
        self.calls.append(request)
        return self._handler(request)


def response(request, status=200, payload=None, text=None):
    if payload is not None:
        return httpx.Response(status, json=payload, request=request)
    return httpx.Response(status, text=text or "", request=request)


class CsrfTests(unittest.TestCase):
    def setUp(self):
        clear_csrf_cache()

    def tearDown(self):
        clear_csrf_cache()

    def test_post_gets_csrf_token_and_reuses_cache(self):
        def handler(req):
            if req.url.path == "/api/v1/auth/csrf":
                return response(req, payload={"token": "CSRF-1"})
            self.assertEqual(req.headers.get(CSRF_HEADER), "CSRF-1")
            return response(req, payload={"ok": True})

        async def run():
            async with FakeMrktClient(handler) as client:
                for _ in range(3):
                    r = await client.post(
                        "https://api.tgmrkt.io/api/v1/gifts",
                        headers=dict(AUTH_HEADERS),
                        json={"isListed": False},
                    )
                    self.assertEqual(r.status_code, 200)
                return client.calls

        calls = asyncio.run(run())
        csrf_calls = [c for c in calls if c.url.path == "/api/v1/auth/csrf"]
        self.assertEqual(len(csrf_calls), 1)
        self.assertEqual(len(calls), 4)  # 1 CSRF + 3 POST

    def test_csrf_failure_refreshes_token_and_retries_once(self):
        state = {"csrf": 0, "posts": 0}

        def handler(req):
            if req.url.path == "/api/v1/auth/csrf":
                state["csrf"] += 1
                return response(req, payload={"token": f"CSRF-{state['csrf']}"})
            state["posts"] += 1
            expected = "CSRF-1" if state["posts"] == 1 else "CSRF-2"
            self.assertEqual(req.headers.get(CSRF_HEADER), expected)
            if state["posts"] == 1:
                return response(
                    req,
                    status=403,
                    payload={"error": "CSRF_VALIDATION_FAILED"},
                )
            return response(req, payload={"orders": []})

        async def run():
            async with FakeMrktClient(handler) as client:
                r = await client.post(
                    "https://api.tgmrkt.io/api/v1/orders/get-my-orders",
                    headers=dict(AUTH_HEADERS),
                    json={},
                )
                self.assertEqual(r.status_code, 200)

        asyncio.run(run())
        self.assertEqual(state, {"csrf": 2, "posts": 2})

    def test_no_retry_when_refreshed_token_is_identical(self):
        def handler(req):
            if req.url.path == "/api/v1/auth/csrf":
                return response(req, payload={"token": "SAME"})
            return response(
                req,
                status=403,
                payload={"error": "CSRF_VALIDATION_FAILED"},
            )

        async def run():
            async with FakeMrktClient(handler) as client:
                r = await client.post(
                    "https://api.tgmrkt.io/api/v1/gifts",
                    headers=dict(AUTH_HEADERS),
                    json={},
                )
                self.assertEqual(r.status_code, 403)
                return client.calls

        calls = asyncio.run(run())
        self.assertEqual(len(calls), 3)  # 1 CSRF + 1 POST + 1 refresh CSRF

    def test_unauthenticated_or_non_mrkt_or_get_are_untouched(self):
        def handler(req):
            self.assertIsNone(req.headers.get(CSRF_HEADER))
            return response(req, payload={})

        async def run():
            async with FakeMrktClient(handler) as client:
                await client.post(
                    "https://api.tgmrkt.io/api/v1/auth",
                    headers={"content-type": "application/json"},
                    json={"data": "..."},
                )
                await client.get(
                    "https://api.tgmrkt.io/api/v1/balance",
                    headers=dict(AUTH_HEADERS),
                )
                await client.post(
                    "https://api.telegram.org/bot123/sendMessage",
                    headers=dict(AUTH_HEADERS),
                    json={},
                )
                return client.calls

        calls = asyncio.run(run())
        self.assertEqual(len(calls), 3)
        self.assertFalse(any(c.url.path == "/api/v1/auth/csrf" for c in calls))

    def test_mapping_headers_supported(self):
        class ReadOnlyHeaders(Mapping):
            def __init__(self, data):
                self._data = dict(data)

            def __getitem__(self, key):
                return self._data[key]

            def __iter__(self):
                return iter(self._data)

            def __len__(self):
                return len(self._data)

        def handler(req):
            if req.url.path == "/api/v1/auth/csrf":
                return response(req, payload={"token": "CSRF-MAP"})
            self.assertEqual(req.headers.get(CSRF_HEADER), "CSRF-MAP")
            return response(req, payload={"ok": True})

        async def run():
            async with FakeMrktClient(handler) as client:
                r = await client.post(
                    "https://api.tgmrkt.io/api/v1/gifts",
                    headers=ReadOnlyHeaders(AUTH_HEADERS),
                    json={},
                )
                self.assertEqual(r.status_code, 200)

        asyncio.run(run())

    def test_clear_cache_forces_new_csrf_fetch(self):
        def handler(req):
            if req.url.path == "/api/v1/auth/csrf":
                return response(req, payload={"token": "TOKEN"})
            return response(req, payload={})

        async def run():
            async with FakeMrktClient(handler) as client:
                url = "https://api.tgmrkt.io/api/v1/gifts"
                await client.post(url, headers=dict(AUTH_HEADERS), json={})
                clear_csrf_cache(AUTH_HEADERS)
                await client.post(url, headers=dict(AUTH_HEADERS), json={})
                return client.calls

        calls = asyncio.run(run())
        self.assertEqual(
            len([c for c in calls if c.url == CSRF_URL]), 2
        )


if __name__ == "__main__":
    unittest.main()
