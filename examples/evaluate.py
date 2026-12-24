"""固定销售样本、问题和答案。离线回放与在线实测共用 Agent、MCP 服务和评分规则。"""

import json
import math
from dataclasses import replace
from functools import partial
from pathlib import Path

import httpx
from openai import APIError, AsyncOpenAI

from datamind.agent.chat import chat_turn, stream_reply
from datamind.agent.trace import Trace
from datamind.conversation.memory import SessionMemory
from datamind.conversation.messages import new_history
from datamind.demo.fake_stream import event, tool_delta
from datamind.mcp.client import open_csv_mcp
from datamind.tools.errors import is_error

CASES = (
    ("5月销售额合计多少？哪个城市最高，销售额和占比分别是多少？",
     {"total": 120, "city": "北京", "sales": 60, "share": 50}),
    ("只看电脑呢？", {"total": 60, "city": "北京", "sales": 25, "share": 41.67}),
)
EXPECTED_FILTERS = ({"月份": "5月"}, {"月份": "5月", "产品": "电脑"})
FORMAT = (
    "本次评测每轮都要用 aggregate_csv 重新统计。最终仅输出一个 JSON 对象，"
    "包含 total（筛选后的总额）、city（最高城市）、sales（该城市销售额）、share（该城市占比）。"
    "金额用万元，数字不带单位，占比用百分数数值保留两位小数。不要输出额外说明。"
)


def grade(answer, expected, trace, *, turn=None, filters=None):
    """评分时同时检查模型回答和本轮真实查询，防止查错月份却碰巧答对。"""
    if not any(e.tool == "aggregate_csv" and e.status == "成功" for e in trace.events):
        return "缺少成功的聚合调用"
    try:
        data = json.loads(answer)
    except json.JSONDecodeError:
        return "回答不是有效 JSON"
    if not isinstance(data, dict) or data.keys() != expected.keys():
        return "返回字段不符合约定"
    if data["city"] != expected["city"]:
        return "最高城市不符"
    for key in ("total", "sales", "share"):
        value = data[key]
        if type(value) not in (int, float) or not math.isclose(value, expected[key], abs_tol=1e-6):
            return f"{key} 数值不符"
    if filters is not None and turn is None:
        return "缺少本轮工具记录"
    if turn is not None:
        total_ok = cities_ok = False
        for query, result in turn.verified_queries():
            if query.column != "销售额（万元）" or query.operation != "sum" or query.filters != filters:
                continue
            top = result["results"][0]
            if query.group_by is None and top.get("value") == expected["total"]:
                total_ok = True
            if query.group_by == "城市" and (
                top.get("group") == expected["city"]
                and top.get("value") == expected["sales"]
                and top.get("share_percent") == expected["share"]
            ):
                cities_ok = True
        if not (total_ok and cities_ok):
            return "本轮缺少符合筛选条件与预期结果的总额或城市分组查询"
    return "通过"


def fail_first_group(registry):
    """只在离线回放中模拟第一次分组查询发送前的连接故障。"""
    original = registry["aggregate_csv"]
    failed = False

    async def query(arguments):
        nonlocal failed
        if not failed and arguments.get("group_by"):
            failed = True
            raise ConnectionError("模拟瞬时连接故障")
        return await original.call(arguments)

    registry["aggregate_csv"] = replace(original, call=query)


async def evaluate_sales(client, model, *, replay=False):
    history = new_history(csv_enabled=True)
    history[0]["content"] += FORMAT
    memory = SessionMemory()
    passed = requests = retries = 0
    async with open_csv_mcp(Path(__file__).with_name("sales.csv")) as registry:
        if replay:
            fail_first_group(registry)
        for (question, expected), filters in zip(CASES, EXPECTED_FILTERS, strict=True):
            trace = Trace()
            reply = partial(
                stream_reply, client, model, registry=registry, max_steps=4, trace=trace, final_only=True,
            )
            print(f"\n提问  {question}")
            try:
                turn = await chat_turn(history, question, reply, memory=memory)
            except (RuntimeError, APIError, httpx.HTTPError) as exc:
                reason = type(exc).__name__
                if hasattr(exc, "status_code"):
                    reason += f" HTTP {exc.status_code}"
                print(f"\n本轮未完成（{reason}），停止后续追问。")
                print(trace.render())
                return False
            result = grade(history[-1]["content"], expected, trace, turn=turn, filters=filters)
            print(f"\n{trace.render()}\n{memory.render()}\n评分  {result}")
            passed += result == "通过"
            requests += trace.requests
            retries += trace.retries

    print(f"\n通过 {passed}/{len(CASES)} ｜ 模型请求 {requests} 次 ｜ 工具重试 {retries} 次")
    return passed == len(CASES) and (not replay or retries == 1)


def replay_queries(message):
    """模拟模型阅读本次问题。追问时只能从请求中的记忆取得月份和分组。"""
    if message == CASES[0][0]:
        args = {"column": "销售额（万元）", "operation": "sum", "filters": {"月份": "5月"}}
        group_by = "城市"
    else:
        if not message.startswith("{"):
            return event({"content": "追问缺少上次查询条件。"}, "stop")
        context = json.loads(message)
        args = context["previous_query"]
        group_by = args.pop("group_by")
        if context["question"] != CASES[1][0] or not group_by:
            return event({"content": "追问或分组信息不完整。"}, "stop")
        args["filters"]["产品"] = "电脑"
    body = tool_delta(0, json.dumps(dict(args, group_by=group_by)), "cities", name="aggregate_csv")
    body += tool_delta(1, json.dumps(args), "total", name="aggregate_csv")
    return body + event({}, "tool_calls")


def replay_response(request):
    """预设工具选择，用实际工具结果生成回答。标准答案只供 grade 评分。"""
    messages = json.loads(request.content)["messages"]
    last_user = max(i for i, msg in enumerate(messages) if msg["role"] == "user")
    results = {
        msg["tool_call_id"]: msg["content"]
        for msg in messages[last_user + 1:] if msg["role"] == "tool"
    }
    if not results:
        # 真实请求中模型可能在发起工具调用前先输出说明，评分时应与最终答案分开。
        body = event({"content": "我会先检查 CSV 结构，再聚合数据。"})
        body += tool_delta(0, "{}", "profile", name="inspect_csv") + event({}, "tool_calls")
    elif any(is_error(value) for value in results.values()):
        body = event({"content": "工具未能完成统计。"}, "stop")
    elif "cities" not in results:
        body = replay_queries(messages[last_user]["content"])
    else:
        top = json.loads(results["cities"])["results"][0]
        total = json.loads(results["total"])["results"][0]["value"]
        answer = {"total": total, "city": top["group"], "sales": top["value"], "share": top["share_percent"]}
        body = event({"content": json.dumps(answer, ensure_ascii=False)}, "stop")
    return httpx.Response(200, headers={"Content-Type": "text/event-stream"},
                          content=body + "data: [DONE]\n\n")


async def offline():
    print("离线回放 · 模拟模型，真实 MCP 进程，第一次分组查询注入一次连接故障。")
    async with AsyncOpenAI(
        api_key="offline", base_url="https://example.invalid", max_retries=0,
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(replay_response)),
    ) as client:
        return await evaluate_sales(client, "offline", replay=True)
