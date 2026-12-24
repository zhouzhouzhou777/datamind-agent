"""网页离线演示。只模拟模型决策和出字节奏，销售数字全部来自 MCP。

放在 datamind 包内，是因为 DATAMIND_MODE=demo 的 HTTP 服务要用它；
包不能反过来依赖 examples/。
"""

import asyncio
import json

import httpx

from datamind.conversation.structured import FORMAT
from datamind.tools.errors import is_error

from .fake_stream import event, tool_delta

# 第一题重置筛选，追问只改动一项条件。
QUESTIONS = {
    "5月各城市销售额和占比是多少？": {"月份": "5月"},
    "只看电脑呢？": {"产品": "电脑"},
    "只看手机呢？": {"产品": "手机"},
    "换成4月呢？": {"月份": "4月"},
    "换成5月呢？": {"月份": "5月"},
}
FIRST = next(iter(QUESTIONS))
CHUNK_DELAY = 0.07


def query_for(message):
    context = json.loads(message) if message.startswith("{") else {"question": message}
    question = context["question"]
    if question == FIRST:
        return {"column": "销售额（万元）", "operation": "sum",
                "group_by": "城市", "filters": QUESTIONS[FIRST].copy()}
    query = context["previous_query"]
    query["filters"].update(QUESTIONS[question])
    return query


def answer_for(query, results, structured):
    total = json.loads(results["total"])["results"][0]["value"]
    cities = json.loads(results["cities"])["results"]
    if structured:
        shares = {row["group"]: row["share_percent"] for row in cities}
        return json.dumps({"total": total, "shares": shares}, ensure_ascii=False)
    filters = query["filters"]
    scope = filters["月份"] + filters.get("产品", "")
    lines = [f"{scope}销售额合计 {total:g} 万元。"]
    for row in cities:
        lines.append(f"{row['group']}　{row['value']:g} 万元，占 {row['share_percent']:g}%")
    return "\n".join(lines)


class DemoStream(httpx.AsyncByteStream):
    def __init__(self, chunks):
        self.chunks = chunks

    async def __aiter__(self):
        for chunk in self.chunks:
            await asyncio.sleep(CHUNK_DELAY)
            yield chunk.encode()
        yield b"data: [DONE]\n\n"


def respond(request):
    messages = json.loads(request.content)["messages"]
    latest = max(i for i, m in enumerate(messages) if m["role"] == "user")
    query = query_for(messages[latest]["content"])
    results = {m["tool_call_id"]: m["content"] for m in messages[latest + 1:] if m["role"] == "tool"}
    if any(is_error(text) for text in results.values()):
        raise RuntimeError("演示工具执行失败。")
    if not results:
        chunks = [tool_delta(0, "{}", "profile", name="inspect_csv"), event({}, "tool_calls")]
    elif "cities" not in results:
        overall = {k: v for k, v in query.items() if k != "group_by"}
        chunks = [tool_delta(0, json.dumps(query), "cities", name="aggregate_csv"),
                  tool_delta(1, json.dumps(overall), "total", name="aggregate_csv"),
                  event({}, "tool_calls")]
    else:
        text = answer_for(query, results, FORMAT in messages[0]["content"])
        chunks = [event({"content": text[i:i + 4]}) for i in range(0, len(text), 4)]
        chunks.append(event({}, "stop"))
    return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, stream=DemoStream(chunks))
