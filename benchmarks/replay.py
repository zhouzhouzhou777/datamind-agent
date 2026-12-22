"""只在离线模式使用。预设工具选择，回答中的数字来自本轮 MCP 返回值。"""

import json

import httpx

from examples.demo_tools import event, tool_delta

from .grading import ERRORS, rounded


def answer_from_tools(tools, query):
    raw = tools["query"]
    if raw.startswith("错误："):
        for code, prefix in ERRORS.items():
            if raw.startswith(prefix):
                return {"error": code}
        return {"error": "unexpected"}
    rows = json.loads(raw)["results"]
    if "total" in tools:
        total = json.loads(tools["total"])["results"][0]["value"]
        return {"total": total, "shares": {row["group"]: row.get("share_percent") for row in rows}}
    if query.group_by:
        return {"groups": {row["group"]: rounded(row["value"]) for row in rows}}
    return {"value": rounded(rows[0]["value"])}


class Replay:
    """每个问题按 inspect → aggregate → stop 返回三次模拟的流式响应。"""

    def __init__(self, cases):
        self.cases = iter(cases)
        self.previous = None

    def __call__(self, request):
        messages = json.loads(request.content)["messages"]
        user = max(i for i, msg in enumerate(messages) if msg["role"] == "user")
        tools = {m["tool_call_id"]: m["content"] for m in messages[user + 1:] if m["role"] == "tool"}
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
        elif "query" not in tools:
            args = self.current.query.model_dump(exclude_none=True)
            body = tool_delta(0, json.dumps(args), "query", name="aggregate_csv")
            if "shares" in self.current.expected:
                overall = {k: v for k, v in args.items() if k != "group_by"}
                body += tool_delta(1, json.dumps(overall), "total", name="aggregate_csv")
            body += event({}, "tool_calls")
        else:
            answer = answer_from_tools(tools, self.current.query)
            body = event({"content": json.dumps(answer, ensure_ascii=False)}, "stop")
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"},
                              content=body + "data: [DONE]\n\n")
