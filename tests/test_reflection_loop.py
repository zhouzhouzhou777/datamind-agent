"""通过模拟 SSE 和本地 CSV 验证草稿隔离、纠错预算和跨轮记忆。"""

import json
import unittest
from contextlib import redirect_stdout
from copy import deepcopy
from functools import partial
from io import StringIO
from pathlib import Path

import httpx
from openai import AsyncOpenAI

from datamind.agent.chat import chat_turn, stream_reply
from datamind.conversation.memory import SessionMemory
from datamind.conversation.messages import new_history
from datamind.demo.fake_stream import event, tool_delta
from datamind.tools.csv_analysis import load_csv
from datamind.tools.registry import csv_registry

QUESTION = "请汇总5月整月的销售额，单位为元。"
ANSWER = '{"value":120000}'


def query(month):
    args = {"column": "销售额（元）", "operation": "sum", "filters": {"月份": month}}
    return tool_delta(0, json.dumps(args), f"sum-{month}", name="aggregate_csv") + event({}, "tool_calls")


def answer(value=120000):
    # 拆成两个片段，首个片段也不能在核验前输出。
    return event({"content": '{"value":'}) + event({"content": str(value) + "}"}, "stop")


class ReflectionLoopTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        path = Path(__file__).resolve().parents[1] / "benchmarks" / "orders.csv"
        self.registry = csv_registry(load_csv(path))
        self.history = new_history(csv_enabled=True, structured=True)
        self.memory = SessionMemory()

    async def ask(self, *responses, question=QUESTION):
        self.requests = []
        self.output = StringIO()

        def respond(request):
            self.requests.append(json.loads(request.content)["messages"])
            body = responses[len(self.requests) - 1] + "data: [DONE]\n\n"
            return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=body)

        async with AsyncOpenAI(
            api_key="offline", base_url="https://example.invalid", max_retries=0,
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(respond)),
        ) as client:
            reply = partial(stream_reply, client, "offline", registry=self.registry, reflect=True)
            with redirect_stdout(self.output):
                await chat_turn(self.history, question, reply, memory=self.memory)

    async def test_same_total_wrong_month_needs_requery_and_only_may_is_remembered(self):
        # 4 月和 5 月恰好都是 12 万，只比较答案无法发现错误。
        await self.ask(query("4月"), answer(), query("5月"), answer())
        self.assertEqual(len(self.requests), 4)
        draft, feedback = self.requests[2][-2:]
        self.assertEqual(draft, {"role": "assistant", "content": ANSWER})
        self.assertEqual(feedback["role"], "user")
        self.assertTrue(feedback["content"].startswith("【核验反馈】"))
        self.assertEqual(self.requests[3][-1]["tool_call_id"], "sum-5月")
        self.assertEqual(self.memory.previous_query.filters, {"月份": "5月"})
        self.assertEqual(self.history[1:], [
            {"role": "user", "content": QUESTION}, {"role": "assistant", "content": ANSWER},
        ])
        self.assertEqual(self.output.getvalue(), ANSWER)

    async def test_typo_is_repaired_from_existing_result_without_showing_draft(self):
        intro = event({"content": "我先查一下。"})
        await self.ask(intro + query("5月"), answer(120001), answer())
        self.assertEqual(len(self.requests), 3)
        self.assertEqual(self.output.getvalue(), ANSWER)
        self.assertEqual(self.history[-1]["content"], ANSWER)
        self.assertEqual(self.memory.previous_query.filters, {"月份": "5月"})

    async def test_repeating_the_number_without_requery_does_not_fix_the_wrong_month(self):
        with self.assertRaises(RuntimeError):
            await self.ask(query("4月"), answer(), answer())
        self.assertEqual(len(self.requests), 3)
        self.assertEqual(self.output.getvalue(), "")
        self.assertIsNone(self.memory.previous_query)

    async def test_failed_correction_keeps_previous_turn(self):
        await self.ask(query("4月"), answer(), question="4月所有订单的销售额合计多少元？")
        before = deepcopy((self.history, self.memory))
        with self.assertRaises(RuntimeError):
            await self.ask(query("5月"), answer(120001), answer(120002), answer())
        self.assertEqual(len(self.requests), 3)
        self.assertEqual(self.output.getvalue(), "")
        self.assertEqual((self.history, self.memory), before)

    async def test_repair_stops_after_two_requests_even_if_model_wants_more_tools(self):
        extra = tool_delta(0, "{}", "profile", name="inspect_csv") + event({}, "tool_calls")
        with self.assertRaises(RuntimeError):
            await self.ask(query("4月"), answer(), query("5月"), extra, answer())
        self.assertEqual(len(self.requests), 4)
        self.assertEqual(self.output.getvalue(), "")
        self.assertEqual(len(self.history), 1)
        self.assertIsNone(self.memory.previous_query)

    async def test_valid_answer_needs_no_review_request(self):
        await self.ask(query("5月"), answer())
        self.assertEqual(len(self.requests), 2)
        self.assertEqual(self.output.getvalue(), ANSWER)

    async def test_corrected_empty_month_cannot_commit_wrong_month_or_manufacture_zero(self):
        await self.ask(query("5月"), answer())
        no_match = event({"content": '{"error":"no_match"}'}, "stop")
        await self.ask(query("4月"), answer(), query("8月"), no_match, question="8月的销售总额？")
        self.assertEqual(self.output.getvalue(), '{"error":"no_match"}')
        self.assertEqual(self.memory.previous_query.filters, {"月份": "5月"})
        self.assertNotIn("4月", json.dumps(self.history, ensure_ascii=False))
