"""DataMind 的对话、消息和工具。"""

import logging

# 库代码只产生日志、不决定输出位置：CLI 默认不在终端打印堆栈，
# 部署 HTTP 服务时由 uvicorn 或 logging.basicConfig 配置 "datamind" 记录器即可看到。
logging.getLogger(__name__).addHandler(logging.NullHandler())
