# DataMind · 数据分析 Agent

**v0.1 · 命令行多轮对话**　[版本记录](CHANGELOG.md) · [核心代码](chat.py) · [流式测试](test_stream.py)

用户先问“合计哪个城市的销售额最高？”，再问“只看五月呢？”。DataMind 会把第一轮的数据、问题和回答一起带到第二轮，边接收边显示回答。

目前支持输入文本、查看和清空会话。程序退出后不保存对话。CSV 读取、工具调用和计算结果校验在后续计划中。

## 先看两轮对话

使用 Python 3.12。在项目根目录运行以下命令，安装依赖后，离线演示无需密钥。

```bash
uv venv --python 3.12
source .venv/bin/activate
uv pip install -r requirements.txt
python main.py --demo
```

已有项目虚拟环境时，直接运行 `.venv/bin/python main.py --demo`。没有 uv 时，可分别用 `python3.12 -m venv .venv` 和 `python -m pip install -r requirements.txt` 创建环境和安装依赖。

演示用预设文本展示每次请求的内容。两轮经过相同的历史管理逻辑。

| 轮次 | 问题 | 请求里的角色顺序 | 预设回答 |
| --- | --- | --- | --- |
| 1 | 4 月上海 80 万，5 月上海 20 万、北京 60 万。合计哪个城市最高？ | system → user | 上海，100 万 |
| 2 | 只看五月呢？ | system → user → assistant → user | 北京，60 万 |

## 连接 DeepSeek

从 [DeepSeek 开放平台](https://platform.deepseek.com/) 获取密钥。首次使用时复制配置模板。

```bash
cp -n .env.example .env
```

在本地 `.env` 中填写 `DEEPSEEK_API_KEY`，保留默认模型 `deepseek-flash` 或填写可用的模型名。已设置的环境变量优先于文件。不要把密钥写入示例文件或提交到 Git。

```bash
python main.py
```

每次提问都会向 DeepSeek 发送当前会话的完整历史，可能产生 API 费用。请使用适合发送给该服务的示例数据。

| 本地命令 | 行为 |
| --- | --- |
| `/history` | 逐行显示系统提示和已完成的问答 |
| `/clear` | 清空本次对话，只保留初始系统提示 |
| `/exit` | 结束会话 |

## 一轮对话如何运行

1. [messages.py](messages.py) 的 `new_history()` 为每个会话新建一份消息列表。使用列表能保留同一个角色的多次发言。
2. [chat.py](chat.py) 的 `chat_turn()` 复制历史列表，再把本轮问题追加到副本。此处只追加新消息，不修改旧字典，所以浅拷贝就够了。
3. [main.py](main.py) 把在线的 `stream_reply()` 或离线的预设回复传给 `chat_turn()`。在线时，SDK 逐个读取流式事件，`yield` 将正文片段交给外层循环立即打印。
4. 收到正常结束标记并拼出有效文本后，程序才将问题和完整回答写入历史。如果连接中断，用户可能在屏幕上看到部分文字，但下一轮不会引用这段残缺回复。

可对照 DeepSeek 官方的[多轮对话说明](https://api-docs.deepseek.com/zh-cn/guides/multi_round_chat/)和[流式响应格式](https://api-docs.deepseek.com/zh-cn/api/create-chat-completion/)阅读代码。

## 验证

```bash
python -m unittest -v
```

所有测试都在本地运行。[消息测试](test_messages.py)验证顺序和会话隔离，[对话测试](test_chat.py)验证第二轮的请求内容及失败处理，[流式测试](test_stream.py)让真实 SDK 读取模拟的 SSE 数据。测试无需联网，不验证真实密钥、服务可用性或模型的计算准确率。
