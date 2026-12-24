"""兼容原有的 python -m datamind.mcp_server 启动命令。"""

from .mcp.server import main

if __name__ == "__main__":
    main()
