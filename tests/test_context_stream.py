"""通过离线 SSE 检查实际发给模型的上下文，以及 chat_turn 提交的历史。"""

import json
import unittest
from copy import deepcopy
from functools import partial

import httpx
from openai import AsyncOpenAI

from datamind.agent.chat import chat_turn, stream_reply
from datamind.agent.reflection import Issue, ReflectionError
from datamind.agent.trace import Trace
from datamind.conversation.context import ContextBudgetError, estimate_tokens
from datamind.demo.fake_stream import event, tool_delta
from datamind.tools.registry import TOOLS


def usage_event(prompt, completion, *, stop=False):
    chunk = json.loads(event({}, "stop").removeprefix("data: "))
    if not stop:
        chunk["choices"] = []
    chunk["usage"] = {
        "prompt_tokens": prompt, "completion_tokens": completion, "total_tokens": prompt + completion,
    }
    return "data: " + json.dumps(chunk) + "\n\n"


CALL = tool_delta(0, '{"a":1,"b":2}', "call_1") + event({}, "tool_calls") + usage_event(30, 7)
ANSWER = event({"content": "3"}) + usage_event(50, 2, stop=True)


class ContextStreamTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.history = [
            {"role": "system", "content": "请简短回答。"},
            {"role": "user", "content": "之前的问题"},
            {"role": "assistant", "content": "之前的回答"},
        ]
        self.question = {"role": "user", "content": "1 + 2 等于几？"}

    async def ask(self, budget, *bodies, reflect=False):
        self.requests = []
        self.trace = Trace()

        def respond(request):
            self.requests.append(json.loads(request.content))
            body = bodies[len(self.requests) - 1] + "data: [DONE]\n\n"
            return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=body)

        async with AsyncOpenAI(
            api_key="test-only", base_url="https://example.invalid/v1", max_retries=0,
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(respond)),
        ) as client:
            reply = partial(
                stream_reply, client, "test-model", context_budget=budget, trace=self.trace, reflect=reflect,
            )
            await chat_turn(self.history, self.question["content"], reply, display=False)

    async def test_short_history_sent_intact(self):
        expected = deepcopy(self.history) + [self.question]
        await self.ask(estimate_tokens(expected, TOOLS) + 10, ANSWER)
        self.assertEqual(self.requests[0]["messages"], expected)
        self.assertEqual(self.trace.token_stats()["dropped_turns"], 0)

    async def test_long_history_trimmed_only_in_request(self):
        self.history[-1]["content"] *= 2000
        original = deepcopy(self.history)
        budget = estimate_tokens([original[0], self.question], TOOLS) + 300
        await self.ask(budget, ANSWER)
        sent = self.requests[0]
        self.assertLessEqual(estimate_tokens(sent["messages"], sent["tools"]), budget)
        self.assertEqual(sent["messages"][0], original[0])
        self.assertEqual(sent["messages"][-1], self.question)
        self.assertEqual(self.history, original + [self.question, {"role": "assistant", "content": "3"}])

    async def test_tool_result_triggers_second_request_trim_and_usage_accumulates(self):
        self.history[-1]["content"] *= 2000
        expected = deepcopy(self.history) + [self.question]
        budget = estimate_tokens(expected, TOOLS)
        await self.ask(budget, CALL, ANSWER)
        first, second = self.requests
        self.assertEqual(first["messages"], expected)
        self.assertTrue(all(r["stream_options"]["include_usage"] for r in self.requests))
        question, call, result = second["messages"][-3:]
        self.assertEqual(question, self.question)
        self.assertEqual(call["role"], "assistant")
        self.assertEqual(call["tool_calls"][0]["id"], "call_1")
        self.assertEqual((result["role"], result["tool_call_id"]), ("tool", "call_1"))
        self.assertEqual(json.loads(result["content"]), 3)
        sizes = [estimate_tokens(r["messages"], r["tools"]) for r in self.requests]
        self.assertLessEqual(max(sizes), budget)
        stats = self.trace.token_stats()
        self.assertEqual(stats["estimated_after"], sum(sizes))
        self.assertGreater(stats["estimated_before"], stats["estimated_after"])
        self.assertEqual(stats["dropped_turns"], 1)
        self.assertEqual(stats["usage_requests"], 2)
        self.assertEqual((stats["prompt_tokens"], stats["completion_tokens"]), (80, 9))

    async def test_feedback_does_not_start_a_new_turn(self):
        self.question["content"] = "5 月销售总额是多少？"
        self.history[-1]["content"] *= 2000
        original = deepcopy(self.history)
        budget = estimate_tokens(original + [self.question], TOOLS)
        with self.assertRaises(ReflectionError):  # 两次回答都缺少工具证据
            await self.ask(budget, ANSWER, ANSWER, reflect=True)
        self.assertEqual(self.requests[1]["messages"][-3:], [
            self.question, {"role": "assistant", "content": "3"},
            {"role": "user", "content": Issue.QUERY.feedback},
        ])
        self.assertEqual(self.trace.token_stats()["dropped_turns"], 1)
        self.assertEqual(self.history, original)

    async def test_oversized_draft_cannot_be_discarded_to_fit_feedback(self):
        self.history = self.history[:1]
        original = deepcopy(self.history)
        budget = estimate_tokens(original + [self.question], TOOLS) + 300
        with self.assertRaises(ContextBudgetError):
            await self.ask(budget, event({"content": "草稿" * 2000}, "stop"), reflect=True)
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(self.history, original)

    async def test_oversized_question_never_sent(self):
        original = deepcopy(self.history)
        budget = estimate_tokens(original + [self.question], TOOLS)
        self.question["content"] *= 2000
        with self.assertRaises(ContextBudgetError):
            await self.ask(budget)
        self.assertEqual(self.requests, [])
        self.assertEqual(self.history, original)

    async def test_oversized_tool_round_stops_before_second_request(self):
        self.history = self.history[:1]
        original = deepcopy(self.history)
        with self.assertRaises(ContextBudgetError):
            await self.ask(estimate_tokens(original + [self.question], TOOLS), CALL)
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(self.history, original)
