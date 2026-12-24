"""构造 OpenAI 兼容的流式 SSE 片段，供离线演示、评测回放和测试共用。"""

import json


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
