"""一次用户提问可触发多轮模型请求，每次请求都可以流式返回。"""

import asyncio
import json
import logging
import math
from contextlib import aclosing
from dataclasses import dataclass

from datamind.conversation.context import DEFAULT_CONTEXT_BUDGET, fit_context
from datamind.conversation.memory import TurnMemory
from datamind.conversation.messages import add_message
from datamind.tools.errors import is_error, tool_error
from datamind.tools.registry import MAX_CONCURRENCY, REGISTRY, TOOLS, RemoteTool, execute_tool, tool_definitions

from .reflection import REPAIR_STEPS, Issue, ReflectionError, review
from .trace import Trace

MAX_STEPS = 5
MAX_CALLS_PER_STEP = 8
TOOL_TIMEOUT = 10.0
RETRY_DELAY = 0.1

logger = logging.getLogger(__name__)

# 会话内的 registry 不变，缓存工具说明，避免每个问题都重新生成 JSON Schema。
# 用“工具名 + 条目对象 id”做指纹，registry 被修改时会自动重新生成。
_DEFINITIONS_CACHE = {}
_CACHE_LIMIT = 32


def cached_definitions(registry):
    if registry is REGISTRY:
        return TOOLS
    fingerprint = tuple((name, id(entry)) for name, entry in registry.items())
    cached = _DEFINITIONS_CACHE.get(id(registry))
    if cached is not None and cached[0] is registry and cached[1] == fingerprint:
        return cached[2]
    tools = tool_definitions(registry)
    _DEFINITIONS_CACHE[id(registry)] = (registry, fingerprint, tools)
    while len(_DEFINITIONS_CACHE) > _CACHE_LIMIT:
        _DEFINITIONS_CACHE.pop(next(iter(_DEFINITIONS_CACHE)))
    return tools


@dataclass(frozen=True)
class ToolUpdate:
    """面向调用方的工具进度。只公开注册名和批次位置。"""

    step: int
    slot: int
    name: str
    status: str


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


async def run_tools(
    calls, *, registry=REGISTRY, max_concurrency=MAX_CONCURRENCY, timeout=TOOL_TIMEOUT,
    trace=None, step=1,
):
    """并发执行同一批独立调用，按模型发出的顺序返回 tool 消息。"""
    if type(max_concurrency) is not int or max_concurrency < 1:
        raise ValueError("并发数必须为正整数。")
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("超时秒数必须为有限正数。")
    semaphore = asyncio.Semaphore(max_concurrency)
    trace = trace if trace is not None else Trace()

    async def run_one(slot, call):
        function = call["function"]
        name = function["name"]
        entry = registry.get(name)
        remote = isinstance(entry, RemoteTool)
        attempts = 2 if remote and entry.retry_safe else 1
        source = "MCP" if remote else "本地"
        for attempt in range(1, attempts + 1):
            if attempt > 1:
                # 等待期间释放名额，让同批的其他工具先执行。
                await asyncio.sleep(RETRY_DELAY)
            async with semaphore:
                with trace.track(
                    step, slot=slot, tool=name if entry else "未注册工具",
                    source=source if entry else "未知", attempt=attempt,
                ) as event:
                    try:
                        result = await asyncio.wait_for(
                            execute_tool(name, function["arguments"], registry=registry),
                            timeout=timeout,
                        )
                        event.status = "工具报错" if is_error(result) else "成功"
                    except (TimeoutError, ConnectionError) as exc:
                        reason = "超时" if isinstance(exc, TimeoutError) else "连接异常"
                        if attempt < attempts:
                            event.status = f"{reason}，待重试"
                            continue
                        event.status = reason
                        result = tool_error(f"工具执行{reason}，请勿假设已获得结果。")
                    except Exception:
                        logger.exception("工具 %s 执行异常", name)
                        event.status = "执行异常"
                        result = tool_error("工具执行失败，请检查参数或说明缺少的数据。")
                    break
        return {"role": "tool", "tool_call_id": call["id"], "content": result}

    return await asyncio.gather(*(run_one(i, call) for i, call in enumerate(calls, 1)))


async def stream_reply(
    client, model, messages, *, registry=REGISTRY, max_steps=MAX_STEPS,
    trace=None, final_only=False, turn=None, reflect=False, context_budget=DEFAULT_CONTEXT_BUDGET,
    include_tools=False,
):
    """默认只输出文本。可选工具进度，纠错模式会隐藏未通过核验的文本。"""
    if type(max_steps) is not int or max_steps < 1:
        raise ValueError("模型请求上限必须为正整数。")
    request = messages.copy()
    current_start = len(request) - 1  # 后续的核验反馈也用 user 角色，不能据此重置起点。
    if reflect:
        final_only = True
        turn = turn if turn is not None else TurnMemory()
        original = request[-1]["content"]
    tools = cached_definitions(registry)
    trace = trace if trace is not None else Trace()
    seen_batches = set()
    repairing = False
    limit = max_steps

    # 首次回答沿用原来的上限。只有核验失败时才允许一次修正。
    step = 0
    while step < limit:
        step += 1
        window = fit_context(request, tools, current_start=current_start, budget=context_budget)
        with trace.track(step) as event:
            event.estimated_before = window.estimated_before
            event.estimated_after = window.estimated_after
            event.dropped_turns = window.dropped_turns
            event.summarized_turns = window.summarized_turns
            stream = await client.chat.completions.create(
                model=model,
                messages=window.messages,
                tools=tools,
                stream=True,
                stream_options={"include_usage": True},
                extra_body={"thinking": {"type": "disabled"}},
            )
            pending = {}
            parts = []
            finish_reason = None
            async with stream:
                async for chunk in stream:
                    event.record_usage(getattr(chunk, "usage", None))
                    if not chunk.choices:
                        continue
                    choice = chunk.choices[0]
                    if choice.delta.content:
                        parts.append(choice.delta.content)
                        if not final_only:
                            yield choice.delta.content
                    for delta in choice.delta.tool_calls or []:
                        collect_call(pending, delta)
                    if choice.finish_reason:
                        finish_reason = choice.finish_reason

            content = "".join(parts)
            if finish_reason == "stop" and not pending:
                if not content.strip():
                    raise RuntimeError("模型没有返回有效文本。")
                issue = review(original, content, turn) if reflect else None
                if issue is not None:
                    if repairing:
                        event.status = f"纠错失败（{issue.name}）"
                        raise ReflectionError("修正后仍未通过核验，请明确统计条件后重试。")
                    repairing = True
                    limit = step + REPAIR_STEPS
                    event.reflection = issue.name
                    event.status = f"核验未通过，发起纠错（{issue.name}）"
                    if issue in (Issue.MONTH, Issue.QUERY):
                        turn.evidence_start = len(turn.steps)
                    add_message(request, "assistant", content)
                    add_message(request, "user", issue.feedback)
                    continue
                event.status = "纠错通过" if repairing else "完成"
                if final_only:
                    yield content
                return
            if finish_reason != "tool_calls" or not pending:
                raise RuntimeError("回复被截断、连接提前结束或工具请求不完整。")
            if step == limit:
                event.status = "达到步数上限"
                if repairing:
                    raise ReflectionError("纠错请求已达上限，停止执行。")
                raise RuntimeError(f"已达到 {max_steps} 次模型请求上限，停止执行。")

            calls = [pending[index] for index in sorted(pending)]
            ids = {call["id"] for call in calls}
            if "" in ids or len(ids) != len(calls) or any(not c["function"]["name"] for c in calls):
                raise RuntimeError("工具调用缺少名称或调用 ID，或 ID 重复。")

            batch = tuple(sorted(call_signature(call) for call in calls))
            if batch in seen_batches:
                event.status = "重复调用"
                raise RuntimeError("工具和参数与本轮之前的请求完全相同，已停止重复调用。")
            seen_batches.add(batch)
            event.status = f"请求 {len(calls)} 个工具"

        # 先保存模型发出的整批调用，然后为每个 id 追加一条执行结果。
        request.append({"role": "assistant", "content": content, "tool_calls": calls})
        if include_tools:
            names = [call["function"]["name"] for call in calls]
            names = [name if name in registry else "unknown" for name in names]
            for slot, name in enumerate(names, 1):
                yield ToolUpdate(step, slot, name, "started")
        results = await run_tools(calls, registry=registry, trace=trace, step=step)
        if include_tools:
            for slot, (name, result) in enumerate(zip(names, results, strict=True), 1):
                status = "failed" if is_error(result["content"]) else "completed"
                yield ToolUpdate(step, slot, name, status)
        if turn is not None:
            turn.record_batch(step, calls, results)
        request.extend(results)
        if content and not final_only:
            yield "\n"


async def stream_turn(history, question, reply, *, memory=None, turn=None):
    """供 CLI 和 HTTP 共用。只有正常消费完所有片段时，才提交本轮记忆和问答。"""
    # 用临时列表发送请求，失败时保留上一次完整对话。
    request = history.copy()
    if memory is None:
        add_message(request, "user", question)
        stream = reply(request)
    else:
        turn = turn if turn is not None else TurnMemory()
        add_message(request, "user", memory.build_question(question))
        stream = reply(request, turn=turn)

    parts = []
    async with aclosing(stream):
        async for item in stream:
            if isinstance(item, str):
                parts.append(item)
            yield item

    answer = "".join(parts)
    if not answer.strip():
        raise RuntimeError("模型没有返回有效文本。")

    if memory is not None:
        memory.commit(turn)
    add_message(history, "user", question)
    add_message(history, "assistant", answer)


async def chat_turn(history, question, reply, *, memory=None, display=True):
    """流式展示回答。启用查询记忆时，返回本轮的工具记录供评测使用。"""
    turn = TurnMemory() if memory is not None else None
    async with aclosing(stream_turn(history, question, reply, memory=memory, turn=turn)) as stream:
        async for item in stream:
            if display and isinstance(item, str):
                print(item, end="", flush=True)
    return turn
