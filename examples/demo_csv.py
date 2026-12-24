"""模拟三次模型响应，使用真实的 Agent 循环和本地 CSV 工具。"""

import asyncio
import json
import math
from pathlib import Path

import httpx
from openai import AsyncOpenAI

from datamind.agent.chat import stream_reply
from datamind.conversation.messages import add_message, new_history
from datamind.demo.fake_stream import event, tool_delta
from datamind.tools.csv_analysis import load_csv
from datamind.tools.registry import RemoteTool, csv_registry


def summarize(cities, month):
    """用两次计算的结果交叉检查，确认各城市合计与全月总额相符。"""
    rows = cities["results"]
    total = month["results"][0]["value"]
    if not rows or total is None or cities["missing_rows"] or month["missing_rows"]:
        return "部分销售额缺失，无法完整比较各城市。"
    subtotal = math.fsum(row["value"] for row in rows)
    if not (cities["verified"] and month["verified"] and math.isclose(subtotal, total)):
        return "结果未通过校验，请检查分组和筛选条件。"
    print(f"请求 3 → 复核 {month['matched_rows']} 条记录，城市合计与全月总额一致")
    details = "、".join(f"{row['group']} {row['value']:g} 万元" for row in rows)
    top = rows[0]
    if total == 0:
        share = "全月总额为零，无法计算占比"
    elif "share_percent" not in top:
        share = "分组含负数，未计算占比"
    else:
        share = f"占全月的 {top['share_percent']:g}%"
    return f"5月销售额共 {total:g} 万元。{details}。{top['group']}最高，{share}。"


def respond(request):
    messages = json.loads(request.content)["messages"]
    results = {}
    for msg in messages:
        if msg["role"] == "tool":
            if msg["content"].startswith("错误"):
                raise RuntimeError(msg["content"])
            results[msg["tool_call_id"]] = json.loads(msg["content"])

    if not results:
        print("请求 1 → inspect_csv 查看表结构")
        body = tool_delta(0, "{}", "schema", name="inspect_csv") + event({}, "tool_calls")
    elif "cities" not in results:
        schema = results["schema"]
        columns = "、".join(col["name"] for col in schema["columns"])
        print(f"读取 {schema['rows']} 行，字段为{columns}")
        print("请求 2 → 并发调用两次 aggregate_csv，分别统计各城市和全月销售额")
        args = {"column": "销售额（万元）", "operation": "sum", "filters": {"月份": "5月"}}
        grouped = dict(args, group_by="城市")
        body = tool_delta(0, json.dumps(grouped), "cities", name="aggregate_csv")
        body += tool_delta(1, json.dumps(args), "month", name="aggregate_csv")
        body += event({}, "tool_calls")
    else:
        answer = summarize(results["cities"], results["month"])
        body = event({"content": answer}, "stop")

    return httpx.Response(200, headers={"Content-Type": "text/event-stream"},
                          content=body + "data: [DONE]\n\n")


async def ask(registry):
    messages = new_history(csv_enabled=True)
    add_message(messages, "user", "5月各城市销售额合计分别是多少，哪个城市最高，占当月总额多少？")
    print("提问：", messages[-1]["content"])
    async with AsyncOpenAI(
        api_key="offline",
        base_url="https://example.invalid",
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(respond)),
        max_retries=0,
    ) as client:
        async for text in stream_reply(client, "offline", messages, registry=registry):
            print(text, end="", flush=True)
        print()


async def demo(*, use_mcp=False):
    path = Path(__file__).with_name("sales.csv")
    print("离线演示 · 模拟模型响应，本地分析示例数据 sales.csv")
    if use_mcp:
        from datamind.mcp.client import open_csv_mcp

        async with open_csv_mcp(path) as registry:
            names = [name for name, tool in registry.items() if isinstance(tool, RemoteTool)]
            print("MCP · 通过 stdio 连接独立进程，tools/list 发现", "、".join(names))
            await ask(registry)
    else:
        await ask(csv_registry(load_csv(path)))


if __name__ == "__main__":
    asyncio.run(demo())
