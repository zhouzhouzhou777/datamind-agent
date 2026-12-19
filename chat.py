"""DataMind 的一轮对话。先准备请求，流式显示回答，最后保存完整的一轮。"""

from messages import add_message


def stream_reply(client, model, messages):
    """把 SDK 返回的事件转换成文字片段。"""
    stream = client.chat.completions.create(
        model=model,
        messages=messages,
        stream=True,
        extra_body={"thinking": {"type": "disabled"}},
    )
    finish_reason = None
    with stream:
        for chunk in stream:
            if not chunk.choices:
                continue
            choice = chunk.choices[0]
            if choice.delta.content:
                yield choice.delta.content
            if choice.finish_reason:
                finish_reason = choice.finish_reason

    if finish_reason != "stop":
        raise RuntimeError("回答被截断或连接提前结束，请重试或缩短问题。")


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
