"""通过标准输入输出连接随项目提供的 CSV 服务。每个会话独立发现和绑定工具。"""

import asyncio
import json
import re
import sys
from contextlib import AsyncExitStack, asynccontextmanager
from functools import partial
from pathlib import Path

import anyio
from mcp import ClientSession, McpError, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.types import CONNECTION_CLOSED, PaginatedRequestParams

from datamind.config import ROOT
from datamind.tools.errors import ToolConnectionError, is_error, tool_error
from datamind.tools.registry import REGISTRY, RemoteTool

_TRANSPORT_ERRORS = (anyio.ClosedResourceError, anyio.BrokenResourceError, anyio.EndOfStream)


class McpStartupError(RuntimeError):
    """启动或发现失败时，停止当前会话，避免模型在没有数据时作答。"""


async def call_mcp(session, name, arguments):
    """把 MCP 的结构化结果或文本转成 Agent 循环使用的一条 tool 消息内容。

    传输层断开统一转成 ToolConnectionError（ConnectionError 子类），
    这样 run_tools 才能对只读工具触发重试，而不是落入通用异常分支。
    """
    try:
        result = await session.call_tool(name, arguments)
    except _TRANSPORT_ERRORS as exc:
        raise ToolConnectionError("MCP 连接已断开。") from exc
    except McpError as exc:
        if exc.error.code == CONNECTION_CLOSED:
            raise ToolConnectionError("MCP 连接已关闭。") from exc
        raise
    text = "\n".join(block.text for block in result.content if block.type == "text")
    if result.isError:
        # 本地服务只对可以展示的错误使用这一前缀，隐藏协议栈的原始异常。
        return text if is_error(text) else tool_error("MCP 工具执行失败。")
    if result.structuredContent is not None:
        return json.dumps(result.structuredContent, ensure_ascii=False, allow_nan=False)
    return text if text.strip() else tool_error("MCP 工具没有返回可用结果。")


async def discover_tools(session):
    """按页读取 tools/list。新工具只进入本次会话，禁止覆盖本地工具。"""
    registry = REGISTRY.copy()
    cursor = None
    seen = set()
    while True:
        page = await session.list_tools(params=PaginatedRequestParams(cursor=cursor))
        for tool in page.tools:
            if tool.name in registry or not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", tool.name):
                raise McpStartupError("工具名冲突或不符合模型接口的命名规则。")
            if tool.inputSchema.get("type") != "object":
                raise McpStartupError("工具参数必须使用对象类型的 JSON Schema。")
            registry[tool.name] = RemoteTool(
                tool.description or tool.name,
                tool.inputSchema,
                partial(call_mcp, session, tool.name),
                # 只对项目内置服务的两个只读工具开放自动重试。
                retry_safe=(
                    tool.name in {"inspect_csv", "aggregate_csv"}
                    and tool.annotations is not None
                    and tool.annotations.readOnlyHint is True
                ),
            )
        cursor = page.nextCursor
        if cursor is None:
            break
        if cursor in seen:
            raise McpStartupError("工具列表的分页游标重复。")
        seen.add(cursor)
    if len(registry) == len(REGISTRY):
        raise McpStartupError("服务没有提供可用工具。")
    return registry


@asynccontextmanager
async def open_csv_mcp(path):
    """启动固定的本地模块。文件路径只传给子进程，模型无法指定启动命令。"""
    server = StdioServerParameters(
        command=sys.executable,
        args=["-m", "datamind.mcp.server", "--", str(Path(path).absolute())],
        cwd=ROOT,
    )
    # 先关闭会话再关闭传输。启动失败和用户中断时也会回收子进程。
    stack = AsyncExitStack()
    try:
        try:
            streams = await stack.enter_async_context(stdio_client(server))
            session = await stack.enter_async_context(ClientSession(*streams))
            async with asyncio.timeout(15):
                await session.initialize()
                registry = await discover_tools(session)
        except McpStartupError:
            raise
        except TimeoutError as exc:
            raise McpStartupError("MCP 握手或工具发现超过 15 秒。") from exc
        except Exception as exc:
            raise McpStartupError("无法连接 CSV 工具服务，请检查 CSV 文件和 MCP 依赖。") from exc
        yield registry
    finally:
        await stack.aclose()
