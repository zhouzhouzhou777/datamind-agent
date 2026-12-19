"""每次对话各用一份消息列表。"""

SYSTEM_PROMPT = (
    "你是 DataMind 数据分析助手。根据对话中提供的数据回答，说明计算过程。"
    "数据不足时，请明确告诉用户需要补充什么。"
)


def new_history():
    return [{"role": "system", "content": SYSTEM_PROMPT}]


def add_message(messages, role, content):
    message = {
        "role": role,
        "content": content,
    }
    messages.append(message)


def print_history(messages):
    for msg in messages:
        print(f"{msg['role']}: {msg['content']}")


if __name__ == "__main__":
    messages = new_history()
    add_message(messages, "user", "你好")
    add_message(messages, "assistant", "你好，有什么可以帮助你？")
    add_message(messages, "user", "你可以做什么？")
    add_message(messages, "assistant", "我可以帮你分析数据。")
    print_history(messages)
