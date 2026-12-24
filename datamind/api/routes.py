"""本地 FastAPI 服务。运行 uvicorn datamind.api:app，默认全程离线。"""

import logging
import os
from contextlib import aclosing, asynccontextmanager
from dataclasses import asdict
from functools import partial
from pathlib import Path
from time import monotonic
from typing import Annotated

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from openai import APIError
from pydantic import BaseModel, ConfigDict, Field
from sse_starlette import EventSourceResponse, JSONServerSentEvent

from datamind.agent.chat import ToolUpdate, stream_reply, stream_turn
from datamind.agent.reflection import ReflectionError
from datamind.agent.trace import Trace
from datamind.config import ROOT, create_client, load_model_config
from datamind.conversation.context import DEFAULT_CONTEXT_BUDGET, ContextBudgetError
from datamind.demo import model as demo_api
from datamind.mcp.client import McpStartupError, open_csv_mcp

from .sessions import MAX_TURNS, Session, SessionStore

logger = logging.getLogger(__name__)
WEB = ROOT / "examples" / "web"
SAMPLE = ROOT / "examples" / "sales.csv"
CSV_TOOLS = ("inspect_csv", "aggregate_csv")


@asynccontextmanager
async def lifespan(app):
    """进程共享一个模型客户端和一个只读 MCP 连接，问答与记忆按会话分开。"""
    mode = os.getenv("DATAMIND_MODE", "demo")
    try:
        budget = int(os.getenv("DATAMIND_CONTEXT_BUDGET", str(DEFAULT_CONTEXT_BUDGET)))
    except ValueError:
        raise ValueError("DATAMIND_CONTEXT_BUDGET 必须是非负整数。") from None
    if budget < 0:
        raise ValueError("DATAMIND_CONTEXT_BUDGET 必须是非负整数。")
    if mode == "demo":
        config, model = None, "demo"
        transport = httpx.MockTransport(demo_api.respond)
        path = SAMPLE
    elif mode == "live":
        config = load_model_config()
        if config is None:
            raise RuntimeError("在线模式需配置 DEEPSEEK_API_KEY。")
        model, transport = config.model, None
        path = Path(os.getenv("DATAMIND_CSV", str(SAMPLE)))
    else:
        raise ValueError("DATAMIND_MODE 只能是 demo 或 live。")

    async with open_csv_mcp(path) as tools, create_client(config, transport=transport) as client:
        missing = [name for name in CSV_TOOLS if name not in tools]
        if missing:
            raise McpStartupError("CSV 服务缺少必需的工具：" + "、".join(missing))
        app.state.mode = mode
        app.state.store = SessionStore()
        app.state.reply = partial(
            stream_reply, client, model, context_budget=budget, include_tools=True,
            registry={name: tools[name] for name in CSV_TOOLS},
        )
        yield


app = FastAPI(title="DataMind", version="1.0.0", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=WEB), name="static")


@app.get("/", include_in_schema=False)
async def index():
    return FileResponse(WEB / "index.html")


@app.get("/health")
async def health(request: Request):
    return {"status": "ok", "mode": request.app.state.mode}


class SessionOptions(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    reflect: bool = False


DEFAULT_SESSION_OPTIONS = SessionOptions()


class Question(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    question: str = Field(min_length=1, max_length=2000, examples=[demo_api.FIRST])


@app.exception_handler(RequestValidationError)
async def invalid_request(request, exc):
    # 默认的校验错误可能包含用户输入的全文。
    if any(error["loc"][0] == "header" for error in exc.errors()):
        detail = "请在 X-Session-ID 请求头中提供会话 ID。"
    elif request.url.path == "/api/chat":
        detail = "只接受 question 字段，问题须为 1 至 2000 个字符的非空文本。"
    else:
        detail = "创建会话仅接受可选的布尔字段 reflect。"
    return JSONResponse({"detail": detail}, 422)


@app.post("/api/session", status_code=201)
async def create_session(request: Request, response: Response, options: SessionOptions = DEFAULT_SESSION_OPTIONS):
    """创建会话。后续请求将返回的 session_id 放在 X-Session-ID 请求头里。"""
    state = request.app.state
    key = state.store.create(options.reflect)
    if key is None:
        raise HTTPException(503, "会话已满，请稍后再试。")
    response.headers["Cache-Control"] = "no-store"
    return {"session_id": key, "mode": state.mode, "reflect": options.reflect,
            "questions": list(demo_api.QUESTIONS) if state.mode == "demo" else []}


SessionKey = Annotated[str, Header(alias="X-Session-ID")]


async def current_session(request: Request, key: SessionKey):
    session = request.app.state.store.get(key)
    if session is None:
        raise HTTPException(404, "会话不存在或已过期，请新建会话。")
    return session


CurrentSession = Annotated[Session, Depends(current_session)]


@app.get("/api/session")
async def read_session(session: CurrentSession, response: Response):
    """只返回已提交的问答和最近一次查询条件。"""
    response.headers["Cache-Control"] = "no-store"
    return {"history": session.history[1:], "previous_query": session.memory.previous_query,
            "busy": session.busy, "reflect": session.reflect}


@app.delete("/api/session", status_code=204)
async def delete_session(request: Request, key: SessionKey, session: CurrentSession):
    if session.busy:
        raise HTTPException(409, "请先结束本轮问答。")
    request.app.state.store.delete(key)
    return Response(status_code=204)


async def claim_session(session: CurrentSession):
    # 单事件循环中检查和占用之间没有 await。依赖的清理覆盖整个响应，包括断线和发送失败。
    if session.busy:
        raise HTTPException(409, "本会话正在回答，请稍后再试。")
    if session.turns >= MAX_TURNS:
        raise HTTPException(409, "已达到单会话轮数上限，请新建会话。")
    session.busy = True
    try:
        yield session
    finally:
        session.busy = False
        session.touched = monotonic()


def failure(exc):
    """仅发送已知的错误类别，不向浏览器透传 SDK 异常、密钥或工具结果。"""
    if isinstance(exc, ContextBudgetError):
        return "context_limit", "必要上下文超出预算，请缩小统计范围。"
    if isinstance(exc, ReflectionError):
        return "verification_failed", "纠错后仍未通过核验，请明确统计条件。"
    if isinstance(exc, (APIError, httpx.HTTPError)):
        return "model_error", "模型请求失败，请检查服务配置或稍后重试。"
    return "turn_failed", "回答未完成，请稍后重试。"


async def events(session, question, reply):
    trace = Trace()
    reply = partial(reply, trace=trace, reflect=session.reflect)
    yield JSONServerSentEvent({"turn": session.turns + 1}, event="start")
    try:
        # 下游每消费一个事件，才继续读取上游。断线时逐层关闭生成器。
        async with aclosing(stream_turn(session.history, question, reply, memory=session.memory)) as stream:
            async for item in stream:
                if isinstance(item, ToolUpdate):
                    yield JSONServerSentEvent(asdict(item), event="tool")
                else:
                    yield JSONServerSentEvent({"text": item}, event="delta")
    except Exception as exc:
        code, message = failure(exc)
        # 日志只记录异常类型和堆栈，不记录问题原文。
        logger.warning("会话第 %s 轮失败（%s）", session.turns + 1, code, exc_info=True)
        yield JSONServerSentEvent({"code": code, "message": message}, event="error")
        return
    yield JSONServerSentEvent({
        "turn": session.turns, "requests": trace.requests,
        "tools": trace.tool_calls,
        "retries": trace.retries, "reflection": trace.reflection, "tokens": trace.token_stats(),
    }, event="done")


@app.post("/api/chat", response_class=EventSourceResponse,
          responses={200: {"content": {"text/event-stream": {"schema": {"type": "string"}}}}})
async def chat(request: Request, body: Question,
               session: Annotated[Session, Depends(claim_session, scope="request")]):
    """发送问题。SSE 事件为 start、tool、delta，最后以 done 或 error 结束。"""
    state = request.app.state
    if state.mode == "demo":
        if body.question not in demo_api.QUESTIONS:
            raise HTTPException(422, "离线演示仅支持页面列出的示例问题。")
        if body.question != demo_api.FIRST and session.memory.previous_query is None:
            raise HTTPException(422, "请先提问“" + demo_api.FIRST + "”")
    return EventSourceResponse(events(session, body.question, state.reply), ping=15, send_timeout=15,
                               headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})
