"""离线演示。用预设的模型响应驱动正式的 Agent 循环与 Python 工具。"""

import asyncio
import json

import httpx
from openai import AsyncOpenAI

from datamind.chat import stream_reply
from datamind.messages import add_message, new_history


def event(delta, finish_reason=None):
    """生成一个 SSE 事件，空行表示这个事件结束。"""
    chunk = {
        "id": "chatcmpl-test",
        "object": "chat.completion.chunk",
        "created": 1,
        "model": "test-model",
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}],
    }
    return "data: " + json.dumps(chunk, ensure_ascii=False) + "\n\n"


def tool_delta(index, arguments, call_id=None, *, name="calculate_sum"):
    """首个分片带调用 ID 和函数名，后续分片只带序号和参数片段。"""
    call = {"index": index, "function": {"arguments": arguments}}
    if call_id is not None:
        call["id"] = call_id
        call["type"] = "function"
        call["function"]["name"] = name
    return event({"tool_calls": [call]})


async def run_demo(repeat=False):
    messages = new_history()
    add_message(messages, "user", "请计算 123456 + 789012。")
    print("提问：", messages[-1]["content"])

    def respond(request):
        history = json.loads(request.content)["messages"]
        step = 1 if history[-1]["role"] == "user" else 2
        if step == 2:
            print("本地工具结果：", history[-1]["content"])
        if step == 1 or repeat:
            print(f"请求 {step} → tool_calls · calculate_sum · call_{step}")
            body = tool_delta(0, '{"a":123456,', f"call_{step}")
            body += tool_delta(0, '"b":789012}') + event({}, "tool_calls")
        else:
            print(f"请求 {step} → stop")
            body = event({"content": f"两数之和是 {history[-1]['content']}。"}, "stop")
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"},
                              content=body + "data: [DONE]\n\n")

    async with AsyncOpenAI(
        api_key="offline",
        base_url="https://example.invalid",
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(respond)),
        max_retries=0,
    ) as client:
        return "".join([text async for text in stream_reply(client, "offline", messages)])


async def demo():
    print("离线演示一 · 正常调用（模拟模型，本地计算）")
    print(await run_demo())
    print("\n离线演示二 · 模型换了调用 ID，重复请求相同计算")
    try:
        await run_demo(repeat=True)
    except RuntimeError as error:
        print(error)


if __name__ == "__main__":
    asyncio.run(demo())
