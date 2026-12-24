"""用两轮预设问答展示上下文如何累积。"""

import asyncio

from datamind.agent.chat import chat_turn
from datamind.conversation.messages import new_history, print_history


async def demo():
    print("DataMind · 离线演示｜回复为预设文本，不会发送网络请求。")
    history = new_history()
    examples = [
        ("4 月上海 80 万，5 月上海 20 万、北京 60 万。合计哪个城市最高？",
         ["上海最高，", "合计 80 + 20 = 100 万。"]),
        ("只看五月呢？", ["北京最高，", "60 万，高于上海的 20 万。"]),
    ]
    for question, parts in examples:
        async def replay(request, parts=parts):
            print(f"本轮请求有 {len(request)} 条消息")
            print_history(request)
            print("本轮回复 → ", end="")
            for text in parts:
                yield text

        await chat_turn(history, question, replay)
        print("\n")


if __name__ == "__main__":
    asyncio.run(demo())
