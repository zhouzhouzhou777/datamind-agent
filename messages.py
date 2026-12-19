"""用列表保存一次对话中的消息。"""

messages = []


def add_message(role, content):
    message = {
        "role": role,
        "content": content,
    }
    messages.append(message)


if __name__ == "__main__":
    add_message("user", "你好")
    add_message("assistant", "你好，有什么可以帮助你？")
    print(messages)
