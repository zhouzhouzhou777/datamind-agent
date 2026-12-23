"""只在离线模式使用。默认按工具结果作答，也可在四个指定题目中故意出错。"""

import json
import math

import httpx

from datamind.structured import ERRORS, rounded
from examples.demo_tools import event, tool_delta


def answer_from_tools(tools, query, *, infer_total=False):
    raw = tools.get("fixed_query") or tools["query"]
    if raw.startswith("错误："):
        for code, prefix in ERRORS.items():
            if raw.startswith(prefix):
                return {"error": code}
        return {"error": "unexpected"}
    rows = json.loads(raw)["results"]
    if "total" in tools or infer_total:
        # D01 的错误草稿直接累加分组数值，缺少独立的分母查询。
        total = (json.loads(tools["total"])["results"][0]["value"] if "total" in tools
                 else math.fsum(row["value"] for row in rows))
        return {"total": total, "shares": {row["group"]: row.get("share_percent") for row in rows}}
    if query.group_by:
        return {"groups": {row["group"]: rounded(row["value"]) for row in rows}}
    return {"value": rounded(rows[0]["value"])}


class Replay:
    """默认三步回答；收到核验反馈时，在原问题内模拟补查或更正。"""

    def __init__(self, cases, *, inject_errors=False):
        self.cases = iter(cases)
        self.previous = None
        self.inject_errors = inject_errors

    def __call__(self, request):
        messages = json.loads(request.content)["messages"]
        # 反思反馈也使用 user 角色，但不是新题，不能重置当前工具记录。
        user = max(i for i, msg in enumerate(messages)
                   if msg["role"] == "user" and not msg["content"].startswith("【核验反馈】"))
        following = messages[user + 1:]
        tools = {m["tool_call_id"]: m["content"] for m in following if m["role"] == "tool"}
        feedback = any(m["role"] == "user" for m in following)
        if not tools:
            self.current = next(self.cases)
            # 跨轮检查真正发给模型的记忆；不把标准答案放进对话历史。
            question = self.current.question
            if self.previous and self.current.session == self.previous.session:
                context = json.loads(messages[user]["content"])
                if context != {"question": question, "previous_query": self.previous.query.model_dump()}:
                    raise ValueError("追问缺少正确的上轮查询条件")
            elif user != 1 or messages[user]["content"] != question:
                raise ValueError("独立会话之间发生了历史串用")
            self.previous = self.current
            body = tool_delta(0, "{}", "profile", name="inspect_csv") + event({}, "tool_calls")
        else:
            body = self.respond(messages[:user + 1], tools, feedback)
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"},
                              content=body + "data: [DONE]\n\n")

    def respond(self, history, tools, feedback):
        fault = self.current.id if self.inject_errors else None
        args = self.current.query.model_dump(exclude_none=True)
        overall = {key: value for key, value in args.items() if key != "group_by"}
        if "query" not in tools:
            if fault == "A02":
                args["filters"]["月份"] = "4月"
            body = tool_delta(0, json.dumps(args), "query", name="aggregate_csv")
            # 题库中的占比追问沿用本段对话的占比需求。
            shares = any("占比" in m["content"] or "百分比" in m["content"]
                         for m in history if m["role"] == "user")
            if shares and fault != "D01":
                body += tool_delta(1, json.dumps(overall), "total", name="aggregate_csv")
            return body + event({}, "tool_calls")

        if feedback and fault == "A02" and "fixed_query" not in tools:
            return tool_delta(0, json.dumps(args), "fixed_query", name="aggregate_csv") + event({}, "tool_calls")
        if feedback and fault == "D01" and "total" not in tools:
            return tool_delta(0, json.dumps(overall), "total", name="aggregate_csv") + event({}, "tool_calls")

        answer = answer_from_tools(tools, self.current.query, infer_total=fault == "D01")
        if not feedback and fault == "B03" and "value" in answer:
            answer["value"] += 1
        if not feedback and fault == "C01" and "groups" in answer:
            answer["groups"].popitem()
        return event({"content": json.dumps(answer, ensure_ascii=False)}, "stop")
