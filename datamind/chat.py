"""一次用户提问可触发多轮模型请求，每次请求都可以流式返回。"""

import json

from .agent_tools import TOOLS, execute_tool
from .messages import add_message

MAX_STEPS = 5
MAX_CALLS_PER_STEP = 8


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


def stream_reply(client, model, messages, *, max_steps=MAX_STEPS):
    """模型决定要不要使用工具，程序控制最多请求模型多少次。"""
    request = messages.copy()
    previous_batch = None

    for step in range(1, max_steps + 1):
        stream = client.chat.completions.create(
            model=model,
            messages=request,
            tools=TOOLS,
            stream=True,
            extra_body={"thinking": {"type": "disabled"}},
        )
        pending = {}
        parts = []
        finish_reason = None
        with stream:
            for chunk in stream:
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
        for call in calls:
            function = call["function"]
            result = execute_tool(function["name"], function["arguments"])
            request.append({"role": "tool", "tool_call_id": call["id"], "content": result})
        if content:
            yield "\n"


def chat_turn(history, question, reply):
    """reply 接收本轮的消息列表，逐段返回回答。"""
    # 用临时列表发送请求，失败时保留上一次完整对话。
    request = history.copy()
    add_message(request, "user", question)

    parts = []
    for text in reply(request):
        print(text, end="", flush=True)
        parts.append(text)

    answer = "".join(parts)
    if not answer.strip():
        raise RuntimeError("模型没有返回有效文本。")

    add_message(history, "user", question)
    add_message(history, "assistant", answer)
