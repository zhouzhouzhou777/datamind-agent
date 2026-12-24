"""验证工具并发、超时与取消行为。"""

import asyncio
import threading
import unittest
from unittest.mock import patch

from datamind.agent.chat import run_tools
from datamind.tools.registry import REGISTRY, ToolArgs


def call(i, name="query"):
    return {"id": f"call_{i}", "function": {"name": name, "arguments": "{}"}}


class ConcurrencyTests(unittest.IsolatedAsyncioTestCase):
    async def test_invalid_limits_are_rejected_before_dispatch(self):
        for limit in (0, -1, 1.5, True):
            with self.subTest(limit=limit), self.assertRaises(ValueError):
                await run_tools([], max_concurrency=limit)
        for timeout in (0, -1, float("inf"), float("nan")):
            with self.subTest(timeout=timeout), self.assertRaises(ValueError):
                await run_tools([], timeout=timeout)

    async def test_three_slots_are_shared_by_all_eight_calls(self):
        active = peak = 0

        async def query():
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0)
            active -= 1
            return "完成"

        with patch.dict(REGISTRY, {"query": (query, ToolArgs)}):
            messages = await run_tools([call(i) for i in range(8)])
        self.assertEqual(peak, 3)
        self.assertEqual([msg["content"] for msg in messages], ["完成"] * 8)

    async def test_timeout_releases_slot_for_waiting_tool(self):
        cancelled = asyncio.Event()

        async def slow():
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()

        async def fast():
            return "正常"

        with patch.dict(REGISTRY, {"slow": (slow, ToolArgs), "fast": (fast, ToolArgs)}):
            results = await run_tools(
                [call(1, "slow"), call(2, "fast")], max_concurrency=1, timeout=0.05
            )
        self.assertTrue(cancelled.is_set())
        self.assertIn("超时", results[0]["content"])
        self.assertEqual(results[1], {"role": "tool", "tool_call_id": "call_2", "content": "正常"})

    async def test_sync_functions_run_off_the_event_loop(self):
        loop_thread = threading.get_ident()

        def sync_query():
            return threading.get_ident()

        with patch.dict(REGISTRY, {"query": (sync_query, ToolArgs)}):
            result, = await run_tools([call(0)])
        self.assertNotEqual(int(result["content"]), loop_thread)

    async def test_cancelling_batch_stops_waiting_and_active_coroutines(self):
        started = asyncio.Event()
        stopped = asyncio.Event()
        count = 0

        async def query():
            nonlocal count
            count += 1
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()

        with patch.dict(REGISTRY, {"query": (query, ToolArgs)}):
            batch = asyncio.create_task(run_tools([call(1), call(2)], max_concurrency=1))
            await asyncio.wait_for(started.wait(), 1)
            batch.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await batch
        self.assertTrue(stopped.is_set())
        self.assertEqual(count, 1)
