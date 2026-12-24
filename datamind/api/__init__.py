"""FastAPI 入口和 HTTP 会话管理。"""

# 保持 uvicorn datamind.api:app 启动方式不变。
from .routes import app as app
