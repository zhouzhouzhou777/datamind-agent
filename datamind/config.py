"""DeepSeek 连接配置的唯一来源。CLI、HTTP 服务和评测脚本共用。

读取顺序：进程环境变量优先，其次是项目根目录的 .env。缺少密钥时返回 None，
由调用方决定提示文案（CLI 建议运行 --demo，服务端直接拒绝启动）。
"""

import os
from dataclasses import dataclass
from pathlib import Path

import httpx
from dotenv import dotenv_values
from openai import AsyncOpenAI

ROOT = Path(__file__).resolve().parents[1]
ENV_FILE = ROOT / ".env"
DEFAULT_BASE_URL = "https://api.deepseek.com"
DEFAULT_MODEL = "deepseek-flash"
REQUEST_TIMEOUT = 60


@dataclass(frozen=True)
class ModelConfig:
    api_key: str
    model: str
    base_url: str = DEFAULT_BASE_URL

    def __repr__(self):  # 避免日志或报错里打印出密钥
        return f"ModelConfig(model={self.model!r}, base_url={self.base_url!r}, api_key=***)"


def load_model_config(env_file=ENV_FILE):
    """返回在线模型配置；未配置 DEEPSEEK_API_KEY 时返回 None。"""
    values = {**dotenv_values(env_file), **os.environ}
    key = (values.get("DEEPSEEK_API_KEY") or "").strip()
    if not key:
        return None
    model = (values.get("DEEPSEEK_MODEL") or "").strip() or DEFAULT_MODEL
    base_url = (values.get("DEEPSEEK_BASE_URL") or "").strip() or DEFAULT_BASE_URL
    return ModelConfig(key, model, base_url)


def create_client(config=None, *, transport=None):
    """统一的客户端参数：不自动重试、不跟随重定向。config 为 None 时用于离线 MockTransport。"""
    if config is None:
        api_key, base_url = "offline", "https://example.invalid"
    else:
        api_key, base_url = config.api_key, config.base_url
    return AsyncOpenAI(
        api_key=api_key, base_url=base_url, timeout=REQUEST_TIMEOUT, max_retries=0,
        http_client=httpx.AsyncClient(transport=transport, follow_redirects=False),
    )
