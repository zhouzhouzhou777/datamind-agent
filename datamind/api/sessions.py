"""API 的进程内会话。只在同一事件循环上使用，切换数据集时重新启动服务。

会话保存在当前进程内存中，只支持单个 worker（uvicorn 默认）。使用 --workers N
时不同请求会落到不同进程，会话会"随机丢失"；需要多进程时应把 SessionStore 换成共享存储。
"""

from dataclasses import dataclass, field
from secrets import token_urlsafe
from time import monotonic

from datamind.conversation.memory import SessionMemory
from datamind.conversation.messages import new_history

MAX_SESSIONS = 64
MAX_TURNS = 50
IDLE_SECONDS = 30 * 60


@dataclass
class Session:
    reflect: bool
    history: list[dict] = field(init=False)
    memory: SessionMemory = field(default_factory=SessionMemory)
    busy: bool = False
    touched: float = field(default_factory=monotonic)

    def __post_init__(self):
        self.history = new_history(csv_enabled=True, structured=self.reflect)

    @property
    def turns(self):
        return (len(self.history) - 1) // 2


class SessionStore:
    def __init__(self):
        self.sessions: dict[str, Session] = {}

    def create(self, reflect):
        for key in list(self.sessions):
            self._expire(key)
        if len(self.sessions) >= MAX_SESSIONS:
            return None
        key = token_urlsafe(32)
        self.sessions[key] = Session(reflect=reflect)
        return key

    def _expire(self, key):
        session = self.sessions.get(key)
        if session and not session.busy and monotonic() - session.touched >= IDLE_SECONDS:
            del self.sessions[key]

    def get(self, key):
        self._expire(key)
        session = self.sessions.get(key)
        if session:
            session.touched = monotonic()
        return session

    def delete(self, key):
        del self.sessions[key]
