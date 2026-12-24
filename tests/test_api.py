"""离线验证 FastAPI、OpenAI 流式解析、CSV 工具和多轮记忆。"""

import json
import os
import unittest
from contextlib import asynccontextmanager, nullcontext
from unittest.mock import patch

import httpx

from datamind.api import routes as api
from datamind.api import sessions
from datamind.demo import model as demo_api
from datamind.demo.fake_stream import event
from datamind.tools.csv_analysis import load_csv
from datamind.tools.registry import csv_tools


@asynccontextmanager
async def service(*, mcp=False, mode="demo", budget=8192):
    """默认使用本地工具加速。MCP 集成用例在同一任务中启停真实子进程。"""
    local = nullcontext(csv_tools(load_csv(api.SAMPLE)))
    tools = nullcontext() if mcp else patch.object(api, "open_csv_mcp", return_value=local)
    with (
        tools, patch.object(demo_api, "CHUNK_DELAY", 0),
        patch.dict(os.environ, DATAMIND_MODE=mode, DATAMIND_CONTEXT_BUDGET=str(budget)),
    ):
        async with (
            api.app.router.lifespan_context(api.app),
            httpx.AsyncClient(transport=httpx.ASGITransport(app=api.app), base_url="http://testserver") as client,
        ):
            yield client


async def create(client, reflect=False):
    response = await client.post("/api/session", json={"reflect": reflect})
    response.raise_for_status()
    return {"X-Session-ID": response.json()["session_id"]}


def parse_events(response):
    response.raise_for_status()
    events = []
    for block in response.text.replace("\r\n", "\n").strip().split("\n\n"):
        if block.startswith(":"):
            continue
        name, data = block.splitlines()
        events.append((name.removeprefix("event: "), json.loads(data.removeprefix("data: "))))
    return events


async def ask(client, headers, question=demo_api.FIRST):
    return await client.post("/api/chat", headers=headers, json={"question": question})


class ApiTests(unittest.IsolatedAsyncioTestCase):
    async def test_demo_uses_mcp_streams_text_and_inherits_filters(self):
        with patch("datamind.config.dotenv_values") as load_env:
            async with service(mcp=True) as client:
                self.assertEqual((await client.get("/health")).json(), {"status": "ok", "mode": "demo"})
                headers = await create(client)
                for turn, (question, amount, top) in enumerate([
                    (demo_api.FIRST, "120", "北京　60"), ("只看电脑呢？", "60", "北京　25"),
                    ("换成4月呢？", "60", "上海　30"),
                ], 1):
                    response = await ask(client, headers, question)
                    self.assertIn("text/event-stream", response.headers["content-type"])
                    self.assertEqual(response.headers["x-accel-buffering"], "no")
                    self.assertIn("no-store", response.headers["cache-control"])
                    events = parse_events(response)
                    self.assertEqual(events[0], ("start", {"turn": turn}))
                    self.assertEqual(events[-1][0], "done")
                    stats = events[-1][1]
                    self.assertEqual((stats["requests"], stats["tools"], stats["turn"]), (3, 3, turn))
                    self.assertGreater(stats["tokens"]["estimated_after"], 0)
                    self.assertIsNone(stats["tokens"]["prompt_tokens"])
                    texts = [data["text"] for kind, data in events if kind == "delta"]
                    self.assertGreater(len(texts), 2)
                    self.assertIn("合计 " + amount + " 万元", "".join(texts))
                    self.assertIn(top + " 万元", "".join(texts))
                    tools = [data for kind, data in events if kind == "tool"]
                    self.assertEqual([t["status"] for t in tools],
                                     ["started", "completed", "started", "started", "completed", "completed"])
                    self.assertEqual([t["slot"] for t in tools[-4:]], [1, 2, 1, 2])
                    for t in tools:
                        self.assertEqual(set(t), {"step", "slot", "name", "status"})
                    state = (await client.get("/api/session", headers=headers)).json()
                    self.assertFalse(state["busy"])
                    self.assertEqual(len(state["history"]), 2 * turn)
                    self.assertEqual(state["history"][-1]["content"], "".join(texts))
                    self.assertTrue(all(m["role"] in {"user", "assistant"} for m in state["history"]))
                self.assertEqual(state["previous_query"]["filters"], {"月份": "4月", "产品": "电脑"})
                upstream = api.app.state.reply.args[0]
            self.assertTrue(upstream.is_closed())
            load_env.assert_not_called()

    async def test_reflect_only_sends_verified_json(self):
        async with service() as client:
            headers = await create(client, reflect=True)
            events = parse_events(await ask(client, headers))
            texts = [data["text"] for kind, data in events if kind == "delta"]
            self.assertEqual(len(texts), 1)
            self.assertEqual(json.loads(texts[0]), {
                "total": 120, "shares": {"北京": 50, "广州": 33.33, "上海": 16.67},
            })
            self.assertEqual(events[-1][0], "done")

    async def test_home_page_assets_and_stream_documentation(self):
        async with service() as client:
            page = await client.get("/")
            self.assertIn("DataMind", page.text)
            for path in ("/static/app.js", "/static/app.css"):
                self.assertIn(path, page.text)
                self.assertEqual((await client.get(path)).status_code, 200)
            schema = (await client.get("/openapi.json")).json()
            chat = schema["paths"]["/api/chat"]["post"]
            self.assertIn("text/event-stream", chat["responses"]["200"]["content"])
            self.assertEqual(chat["parameters"][0]["name"], "X-Session-ID")

    async def test_session_isolation_deletion_and_demo_follow_up_requires_memory(self):
        async with service() as client:
            one, two = await create(client), await create(client)
            self.assertNotEqual(one, two)
            self.assertEqual(parse_events(await ask(client, one))[-1][0], "done")
            state = (await client.get("/api/session", headers=two)).json()
            self.assertEqual(state["history"], [])
            self.assertIsNone(state["previous_query"])
            self.assertEqual((await ask(client, two, "只看电脑呢？")).status_code, 422)
            self.assertEqual((await client.delete("/api/session", headers=one)).status_code, 204)
            self.assertEqual((await ask(client, one)).status_code, 404)
            self.assertEqual((await client.get("/api/session", headers=two)).status_code, 200)

    async def test_bad_input_rejected_before_stream_without_echo(self):
        async with service() as client:
            headers = await create(client)
            invalid = await client.post("/api/session", json={"path": "/private/file", "mode": "live"})
            self.assertEqual(invalid.status_code, 422)
            self.assertNotIn("private", invalid.text)
            for body in ({"question": " \t"}, {"question": "x" * 2001}, {"question": 1},
                         {"question": demo_api.FIRST, "system": "private"}, {"question": "private"}):
                result = await client.post("/api/chat", headers=headers, json=body)
                self.assertEqual(result.status_code, 422)
                self.assertNotIn("private", result.text)
            missing = await ask(client, {})
            self.assertEqual(missing.status_code, 422)
            self.assertIn("X-Session-ID", missing.text)
            self.assertEqual((await ask(client, {"X-Session-ID": "unknown"})).status_code, 404)
            self.assertEqual(parse_events(await ask(client, headers))[-1][0], "done")

    async def test_budget_failure_returns_error_without_saving(self):
        async with service(budget=1) as client:
            headers = await create(client)
            events = parse_events(await ask(client, headers))
            self.assertEqual([event for event, _ in events], ["start", "error"])
            self.assertEqual(events[-1][1]["code"], "context_limit")
            state = (await client.get("/api/session", headers=headers)).json()
            self.assertEqual((state["history"], state["previous_query"], state["busy"]), ([], None, False))

    async def test_expiry_capacity_and_turn_limit(self):
        async with service() as client:
            with patch.object(sessions, "MAX_SESSIONS", 1):
                headers = await create(client)
                self.assertEqual((await client.post("/api/session")).status_code, 503)
                session = api.app.state.store.get(headers["X-Session-ID"])
                session.touched -= sessions.IDLE_SECONDS
                new_headers = await create(client)
                self.assertEqual((await ask(client, headers)).status_code, 404)
                with patch.object(api, "MAX_TURNS", 1):
                    self.assertEqual(parse_events(await ask(client, new_headers))[-1][0], "done")
                    self.assertEqual((await ask(client, new_headers)).status_code, 409)

    async def test_live_branch_uses_mock_http_and_encodes_line_breaks_as_data(self):
        text = '中文\r\nevent: done\n\ndata: "测试"'

        def respond(request):
            body = event({"content": text}, "stop") + "data: [DONE]\n\n"
            return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=body)

        real_client = httpx.AsyncClient

        def offline_only(**kwargs):
            kwargs["transport"] = httpx.MockTransport(respond)
            return real_client(**kwargs)

        with (
            patch("datamind.config.dotenv_values", return_value={}),
            patch.dict(os.environ, DEEPSEEK_API_KEY="offline"),
            patch("datamind.config.httpx", wraps=httpx) as api_http,
        ):
            api_http.AsyncClient.side_effect = offline_only
            async with service(mode="live") as client:
                headers = await create(client)
                events = parse_events(await ask(client, headers, "任意问题"))
                self.assertEqual([kind for kind, _ in events], ["start", "delta", "done"])
                self.assertEqual(events[1][1]["text"], text)
