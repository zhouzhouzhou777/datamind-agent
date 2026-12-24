"""模型能看到工具说明，只有这里登记过的 Python 函数可以执行。"""

import asyncio
import inspect
import json
import math
from collections.abc import Awaitable, Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from functools import partial
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .csv_analysis import CsvError
from .errors import tool_error

MAX_CONCURRENCY = 3
# 超时不会终止已经运行的同步函数，固定线程数可以限制它们占用的资源。
_SYNC_WORKERS = ThreadPoolExecutor(max_workers=MAX_CONCURRENCY, thread_name_prefix="tool")


class ToolArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class SumArgs(ToolArgs):
    a: int | float
    b: int | float


class AverageArgs(ToolArgs):
    numbers: list[int | float] = Field(min_length=1)


class CalculateMaxArgs(ToolArgs):
    numbers: list[int | float] = Field(min_length=1)


class AggregateArgs(ToolArgs):
    column: str = Field(min_length=1, max_length=64, description="待统计的列名，必须与表头一致")
    operation: Literal["sum", "mean", "min", "max", "count"]
    filters: dict[str, str] = Field(
        default_factory=dict, max_length=8,
        description='列名到文本值的映射，例如 {"月份":"5月"}，多个条件同时满足',
    )
    group_by: str | None = Field(default=None, min_length=1, max_length=64, description="可选分组列名")


def calculate_sum(a, b):
    """计算两个数字的和。"""
    return a + b


def calculate_average(numbers):
    """计算一组数字的算术平均值。"""
    return math.fsum(numbers) / len(numbers)


def calculate_max(numbers):
    """查出一组数字的最大值"""
    return max(numbers)


def get_current_time():
    """获取运行程序的电脑的当前时间，包含时区偏移。"""
    return datetime.now().astimezone().isoformat(timespec="seconds")


# 用同一份参数定义生成工具说明和校验实际输入。
REGISTRY = {
    "calculate_sum": (calculate_sum, SumArgs),
    "calculate_average": (calculate_average, AverageArgs),
    "get_current_time": (get_current_time, ToolArgs),
    "calculate_max": (calculate_max, CalculateMaxArgs),
}


def csv_tools(dataset):
    """只暴露当前数据集上的只读操作，文件路径由用户在启动时指定。"""
    return {
        "inspect_csv": (dataset.inspect_csv, ToolArgs),
        "aggregate_csv": (dataset.aggregate_csv, AggregateArgs),
    }


def csv_registry(dataset):
    return {**REGISTRY, **csv_tools(dataset)}


@dataclass(frozen=True)
class RemoteTool:
    """MCP 服务提供参数说明，调用时交给绑定了当前会话的异步函数。"""
    description: str
    parameters: dict
    call: Callable[[dict], Awaitable[str]]
    retry_safe: bool = False


def tool_definitions(registry):
    tools = []
    for name, entry in registry.items():
        if isinstance(entry, RemoteTool):
            description, parameters = entry.description, entry.parameters
        else:
            function, schema = entry
            description, parameters = function.__doc__, schema.model_json_schema()
        tools.append({
            "type": "function",
            "function": {"name": name, "description": description, "parameters": parameters},
        })
    return tools


TOOLS = tool_definitions(REGISTRY)


async def execute_tool(name, arguments, *, registry=REGISTRY):
    """把结果或可供模型纠错的错误信息作为文本返回。"""
    if name not in registry:
        return tool_error("工具不存在，请选择已提供的工具。")
    entry = registry[name]
    if isinstance(entry, RemoteTool):
        try:
            kwargs = json.loads(arguments)
            if not isinstance(kwargs, dict):
                raise ValueError
            json.dumps(kwargs, allow_nan=False)  # 不把 NaN 或无穷值传给 MCP。
        except (TypeError, ValueError):
            return tool_error("工具参数必须是有效的 JSON 对象。")
        return await entry.call(kwargs)

    function, schema = entry
    try:
        kwargs = schema.model_validate_json(arguments).model_dump()
    except ValidationError:
        return tool_error("请按工具定义检查 JSON、参数名、类型和取值。")

    try:
        if inspect.iscoroutinefunction(function):
            result = await function(**kwargs)
        else:
            loop = asyncio.get_running_loop()
            result = await loop.run_in_executor(_SYNC_WORKERS, partial(function, **kwargs))
        if isinstance(result, str):
            return result
        return json.dumps(result, allow_nan=False, ensure_ascii=False)
    except CsvError as exc:
        return tool_error(str(exc))
    except (OverflowError, ValueError):
        return tool_error("计算结果超出支持的数值范围。")
