"""一次用户提问可触发多轮模型请求，每次请求都可以流式返回。"""

import asyncio
import json
import math

from .agent_tools import MAX_CONCURRENCY, REGISTRY, TOOLS, execute_tool, tool_definitions
from .messages import add_message

MAX_STEPS = 5
MAX_CALLS_PER_STEP = 8
TOOL_TIMEOUT = 10.0


def collect_call(calls, delta):
    """同一条调用的参数可能分成很多片。用 index 找到该拼到哪条调用上。"""
    if delta.index not in calls:
        if len(calls) >= MAX_CALLS_PER_STEP:
            raise RuntimeError("单次回复请求的工具过多，请拆分问题。")
        calls[delta.index] = {
            "id": "",
            "type": "function",
            "function": {"name": "", "arguments": ""},
        }
    call = calls[delta.index]
    if delta.id:
        call["id"] = delta.id
    if delta.function:
        call["function"]["name"] += delta.function.name or ""
        call["function"]["arguments"] += delta.function.arguments or ""


def call_signature(call):
    """忽略每次重新生成的 id 和 JSON 的排版差异。"""
    function = call["function"]
    arguments = function["arguments"]
    try:
        arguments = json.dumps(json.loads(arguments), sort_keys=True)
    except json.JSONDecodeError:
        pass  # 保留原文，执行时会返回参数错误。
    return function["name"], arguments


async def run_tools(calls, *, registry=REGISTRY, max_concurrency=MAX_CONCURRENCY, timeout=TOOL_TIMEOUT):
    """并发执行同一批独立调用，按模型发出的顺序返回 tool 消息。"""
    if type(max_concurrency) is not int or max_concurrency < 1:
        raise ValueError("并发数必须为正整数。")
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("超时秒数必须为有限正数。")
    semaphore = asyncio.Semaphore(max_concurrency)

    async def run_one(call):
        function = call["function"]
        async with semaphore:
            # 拿到执行名额再开始计时，排队不会消耗工具的超时额度。
            try:
                result = await asyncio.wait_for(
                    execute_tool(function["name"], function["arguments"], registry=registry),
                    timeout=timeout,
                )
            except TimeoutError:
                result = "错误：工具执行超时，请勿假设已获得结果。"
            except Exception:
                # 不将内部异常或敏感信息发给模型。任务取消仍会向上传播。
                result = "错误：工具执行失败，请检查参数或说明缺少的数据。"
        return {"role": "tool", "tool_call_id": call["id"], "content": result}

    return await asyncio.gather(*(run_one(call) for call in calls))


async def stream_reply(client, model, messages, *, registry=REGISTRY, max_steps=MAX_STEPS):
    """模型决定要不要使用工具，程序控制最多请求模型多少次。"""
    request = messages.copy()
    tools = TOOLS if registry is REGISTRY else tool_definitions(registry)
    previous_batch = None

    for step in range(1, max_steps + 1):
        stream = await client.chat.completions.create(
            model=model,
            messages=request,
            tools=tools,
            stream=True,
            extra_body={"thinking": {"type": "disabled"}},
        )
        pending = {}
        parts = []
        finish_reason = None
        async with stream:
            async for chunk in stream:
                if not chunk.choices:
                    continue
                choice = chunk.choices[0]
                if choice.delta.content:
                    parts.append(choice.delta.content)
                    yield choice.delta.content
                for delta in choice.delta.tool_calls or []:
                    collect_call(pending, delta)
                if choice.finish_reason:
                    finish_reason = choice.finish_reason

        content = "".join(parts)
        if finish_reason == "stop" and not pending:
            if not content.strip():
                raise RuntimeError("模型没有返回有效文本。")
            return
        if finish_reason != "tool_calls" or not pending:
            raise RuntimeError("回复被截断、连接提前结束或工具请求不完整。")
        if step == max_steps:
            raise RuntimeError(f"已达到 {max_steps} 次模型请求上限，停止执行。")

        calls = [pending[index] for index in sorted(pending)]
        ids = {call["id"] for call in calls}
        if "" in ids or len(ids) != len(calls) or any(not c["function"]["name"] for c in calls):
            raise RuntimeError("工具调用缺少名称或调用 ID，或 ID 重复。")

        batch = sorted(call_signature(call) for call in calls)
        if batch == previous_batch:
            raise RuntimeError("连续两轮工具和参数完全相同，已停止重复调用。")
        previous_batch = batch

        # 先保存模型发出的整批调用，然后为每个 id 追加一条执行结果。
        request.append({"role": "assistant", "content": content, "tool_calls": calls})
        request.extend(await run_tools(calls, registry=registry))
        if content:
            yield "\n"


async def chat_turn(history, question, reply):
    """reply 接收本轮的消息列表，逐段返回回答。"""
    # 用临时列表发送请求，失败时保留上一次完整对话。
    request = history.copy()
    add_message(request, "user", question)

    parts = []
    async for text in reply(request):
        print(text, end="", flush=True)
        parts.append(text)

    answer = "".join(parts)
    if not answer.strip():
        raise RuntimeError("模型没有返回有效文本。")

    add_message(history, "user", question)
    add_message(history, "assistant", answer)
