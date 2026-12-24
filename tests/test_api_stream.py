"""直接驱动 ASGI 收发，验证客户端在第一段回答到达时就可以断开。"""

import asyncio
import json
import unittest
from unittest.mock import patch

import httpx

from datamind import api
from datamind.demo import model as demo_api
from tests.test_api import ask, create, parse_events, service


async def stream_request(headers, question, disconnect, send):
    body = json.dumps({"question": question}).encode()
    scope = {
        "type": "http", "asgi": {"version": "3.0", "spec_version": "2.4"},
        "http_version": "1.1", "method": "POST", "scheme": "http", "path": "/api/chat",
        "query_string": b"", "headers": [(b"content-type", b"application/json"),
                                       (b"x-session-id", headers["X-Session-ID"].encode())],
    }
    first = True

    async def receive():
        nonlocal first
        if first:
            first = False
            return {"type": "http.request", "body": body}
        await disconnect.wait()
        return {"type": "http.disconnect"}

    await api.app(scope, receive, send)


class StreamTests(unittest.IsolatedAsyncioTestCase):
    async def test_disconnect_cancels_upstream_and_rolls_back_only_the_active_session(self):
        disconnect, first_delta, closed = asyncio.Event(), asyncio.Event(), asyncio.Event()
        delivered = []

        async def send(message):
            body = message.get("body", b"")
            delivered.append(body)
            if b"event: delta" in body:
                first_delta.set()

        original = demo_api.DemoStream.__aiter__

        async def block_after_first_delta(stream):
            async for chunk in original(stream):
                yield chunk
                if b'"content"' in chunk:
                    try:
                        await asyncio.Event().wait()
                    finally:
                        closed.set()

        async with service() as client, asyncio.timeout(8):
            a, b = await create(client), await create(client)
            self.assertEqual(parse_events(await ask(client, a))[-1][0], "done")
            snapshot = (await client.get("/api/session", headers=a)).json()
            with patch.object(demo_api.DemoStream, "__aiter__", block_after_first_delta):
                task = asyncio.create_task(stream_request(a, "只看电脑呢？", disconnect, send))
                await first_delta.wait()
            try:
                self.assertFalse(task.done())
                self.assertTrue((await client.get("/api/session", headers=a)).json()["busy"])
                self.assertEqual((await ask(client, a)).status_code, 409)
                self.assertEqual((await client.delete("/api/session", headers=a)).status_code, 409)
                self.assertEqual(parse_events(await ask(client, b))[-1][0], "done")
            finally:
                disconnect.set()
                await task
            self.assertTrue(closed.is_set())
            self.assertNotIn(b"event: done", b"".join(delivered))
            self.assertNotIn(b"event: error", b"".join(delivered))
            self.assertEqual((await client.get("/api/session", headers=a)).json(), snapshot)
            self.assertEqual(parse_events(await ask(client, a, "只看手机呢？"))[-1][1]["turn"], 2)

    async def test_send_failure_before_first_event_releases_session(self):
        async def broken_send(message):
            raise OSError("connection lost")

        async with service() as client, asyncio.timeout(5):
            headers = await create(client)
            with self.assertRaises(OSError):
                await stream_request(headers, demo_api.FIRST, asyncio.Event(), broken_send)
            state = (await client.get("/api/session", headers=headers)).json()
            self.assertEqual((state["history"], state["busy"]), ([], False))

    async def test_partial_model_error_is_sanitized_and_never_committed(self):
        async def broken_reply(*args, **kwargs):
            yield "未完成的回答"
            raise httpx.ReadTimeout("private-token")

        async with service() as client:
            headers = await create(client)
            with patch.object(api.app.state, "reply", broken_reply):
                result = await ask(client, headers)
            events = parse_events(result)
            self.assertEqual([kind for kind, _ in events], ["start", "delta", "error"])
            self.assertEqual(events[-1][1]["code"], "model_error")
            self.assertNotIn("private-token", result.text)
            state = (await client.get("/api/session", headers=headers)).json()
            self.assertEqual((state["history"], state["previous_query"], state["busy"]), ([], None, False))
            self.assertEqual(parse_events(await ask(client, headers))[-1][1]["turn"], 1)
