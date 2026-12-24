"""离线演示。用预设的模型响应驱动正式的 Agent 循环与 Python 工具。"""

import asyncio
import json

import httpx
from openai import AsyncOpenAI

from datamind.agent.chat import stream_reply
from datamind.conversation.messages import add_message, new_history
from datamind.demo.fake_stream import event, tool_delta  # noqa: F401  保留旧的导入路径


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
