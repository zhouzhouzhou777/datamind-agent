"""本地只读 CSV 服务。标准输出只用于 MCP 消息，文件路径仅在启动时指定。"""

import argparse
import asyncio
import json
from pathlib import Path

from mcp.server import Server
from mcp.server.stdio import stdio_server
from mcp.types import CallToolResult, TextContent, Tool, ToolAnnotations

from datamind.tools.csv_analysis import CsvError, load_csv
from datamind.tools.errors import is_error, tool_error
from datamind.tools.registry import csv_tools, execute_tool


def create_server(dataset):
    server = Server("datamind-csv", version="0.4")
    registry = csv_tools(dataset)

    @server.list_tools()
    async def list_tools() -> list[Tool]:
        return [
            Tool(
                name=name,
                description=function.__doc__,
                inputSchema=schema.model_json_schema(),
                annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False),
            )
            for name, (function, schema) in registry.items()
        ]

    # 复用 execute_tool 的严格 Pydantic 校验，避免 SDK 将无效参数原文发回客户端。
    @server.call_tool(validate_input=False)
    async def call_tool(name, arguments) -> CallToolResult:
        try:
            text = await execute_tool(name, json.dumps(arguments, allow_nan=False), registry=registry)
            if not is_error(text):
                return CallToolResult(
                    content=[TextContent(type="text", text=text)],
                    structuredContent=json.loads(text),
                )
        except Exception:
            text = tool_error("CSV 工具执行失败，请检查参数。")
        return CallToolResult(content=[TextContent(type="text", text=text)], isError=True)

    return server


async def serve(server):
    async with stdio_server() as (reader, writer):
        await server.run(reader, writer, server.create_initialization_options())


def main():
    parser = argparse.ArgumentParser(description="为单个 CSV 文件启动本地 MCP 服务")
    parser.add_argument("path", type=Path)
    args = parser.parse_args()
    try:
        dataset = load_csv(args.path)
    except CsvError as exc:
        raise SystemExit(str(exc)) from None
    asyncio.run(serve(create_server(dataset)))


if __name__ == "__main__":
    main()
