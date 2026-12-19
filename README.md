# DataMind · 数据分析 Agent

**v0.2.1 · 异步流式对话与并发工具调用**　[版本记录](docs/CHANGELOG.md) · [核心代码](datamind/chat.py) · [工具定义](datamind/agent_tools.py) · [并发测试](tests/test_concurrency.py)

用户问“请计算 123456 + 789012”。模型选择求和工具并生成参数，Python 在本地算出 `912468`，程序把结果交回模型生成回答。当前还支持计算平均值、查找最大值、查询本机时间和多轮追问。

当前版本接收文本输入。程序退出后不保存对话。CSV 读取和计算结果校验仍在计划中。

## 项目结构

| 位置 | 内容 |
| --- | --- |
| [main.py](main.py) | 程序入口、命令行参数和交互 |
| [datamind/](datamind/) | [对话循环](datamind/chat.py)、[消息管理](datamind/messages.py)、[工具注册与执行](datamind/agent_tools.py) |
| [examples/](examples/) | [多轮对话](examples/demo_chat.py)、[工具调用](examples/demo_tools.py)和[并发对比](examples/demo_concurrency.py)三组离线演示 |
| [tests/](tests/) | 消息、对话、流式响应和[工具测试](tests/test_tools.py) |
| [docs/](docs/) | [迭代记录](docs/CHANGELOG.md) |

## 离线体验

使用 Python 3.12。在项目根目录运行以下命令，安装依赖后，离线演示无需密钥。

```bash
uv venv --python 3.12
source .venv/bin/activate
uv pip install -r requirements.txt
python main.py --demo-tools
```

已有项目虚拟环境时，直接运行 `.venv/bin/python main.py --demo-tools`。没有 uv 时，可分别用 `python3.12 -m venv .venv` 和 `python -m pip install -r requirements.txt` 创建环境和安装依赖。

[工具演示](examples/demo_tools.py) 只模拟模型的流式响应。两段演示都运行实际的 Python 工具与循环。

| 第一次请求 | 第二次请求 | 程序行为 |
| --- | --- | --- |
| 调用求和工具 | 返回 `stop` 和正文 | 显示计算结果，结束本次提问 |
| 调用求和工具 | 用新 ID 重复相同计算 | 在第二次执行工具前停止，提示重复调用 |

运行 `python main.py --demo` 可查看预设的两轮对话，观察前一轮的问答如何进入下一轮请求。

| 轮次 | 问题 | 请求里的角色顺序 | 预设回答 |
| --- | --- | --- | --- |
| 1 | 4 月上海 80 万，5 月上海 20 万、北京 60 万。合计哪个城市最高？ | system → user | 上海，100 万 |
| 2 | 只看五月呢？ | system → user → assistant → user | 北京，60 万 |

## 验证并发执行

```bash
python main.py --demo-concurrency
```

同一组 8 次独立查询分别以串行和并发方式执行。每次用 `asyncio.sleep(0.1)` 模拟 100 毫秒的网络等待，经过正式的参数校验和工具调度。命令会打印并发峰值、完成数量和总耗时。

| 本地单次样例 | 并发峰值 | 完成数 | 总耗时 |
| --- | ---: | ---: | ---: |
| 串行 | 1 | 8/8 | 0.810 秒 |
| 并发 | 3 | 8/8 | 0.304 秒 |

这些数值只衡量模拟等待。实际模型延迟、网络限流和工具处理时间会影响端到端表现。求和等轻量计算本身很快，调度开销可能超过计算时间。

### 调用顺序与失败处理

模型可在同一次响应中请求最大值和平均值。两者独立执行，`asyncio.gather` 按请求顺序返回各自的结果，`tool_call_id` 保持配对。若后续计算需要上一项的结果，模型应在收到结果后再发起下一批调用。程序没有自动推断依赖关系。

- **并发范围**　每批调用共用一个 `Semaphore(3)`。模型一次请求 8 项时，先执行 3 项，其余 5 项排队，空出一个名额就补上一项。如果模型在同一条回复中请求第 9 项，程序会在执行前拒绝整批调用。
- **超时**　拿到名额后，`asyncio.wait_for` 为单个工具设置 10 秒等待上限。工具超时或抛出异常时，模型收到对应的错误消息，其他工具的成功结果仍保留。
- **同步工具**　异步工具直接等待，已有同步函数交给最多 3 个工作线程的共享线程池。超时可以停止等待，但无法强制终止已经运行的同步函数。接入阻塞式网络工具时，工具自身也应设置请求超时。

## 连接 DeepSeek

从 [DeepSeek 开放平台](https://platform.deepseek.com/) 获取密钥。首次使用时复制配置模板。

```bash
cp -n .env.example .env
```

在本地 `.env` 中填写 `DEEPSEEK_API_KEY`，保留默认模型 `deepseek-flash` 或填写可用的模型名。已设置的环境变量优先于文件。不要把密钥写入示例文件或提交到 Git。

```bash
python main.py
```

每次提问会把会话历史发给 DeepSeek。调用工具后，程序也会把工具结果发给模型。一道问题可能产生多次 API 请求及相关费用，请使用适合发送给该服务的示例数据。

| 本地命令 | 行为 |
| --- | --- |
| `/history` | 逐行显示系统提示和已完成的问答 |
| `/clear` | 清空本次对话，只保留初始系统提示 |
| `/exit` | 结束会话 |

## 一轮对话如何运行

1. [messages.py](datamind/messages.py) 的 `new_history()` 为每个会话新建一份消息列表。使用列表能保留同一个角色的多次发言。
2. [chat.py](datamind/chat.py) 的 `chat_turn()` 复制历史列表，再把本轮问题追加到副本。此处只追加新消息，不修改旧字典，所以浅拷贝就够了。
3. [main.py](main.py) 在多轮输入之间复用同一个事件循环和 `AsyncOpenAI` 客户端。`stream_reply()` 用 `async for` 逐个读取流式事件，`yield` 将正文片段交给外层循环立即打印。
4. 收到 `tool_calls` 时，程序按 `index` 拼好每次调用的参数，再按工具名查找本地函数。参数校验失败时会把错误交给模型，允许它修改参数。每个结果通过 `tool_call_id` 对应到原调用。
5. 收到 `stop` 且正文有效时，才把问题和本轮显示的回答写入会话。工具消息只在当前问题的临时上下文中保存。连接中断或触发限制时，本轮不会写入历史。

### 循环何时停止

模型可以主动给出最终回答。程序另外设置三项限制，常量与判断都在 [chat.py](datamind/chat.py)。

- 每个问题最多请求模型 5 次。第 5 次仍然可以正常回答，如果还要求调用工具，程序会直接停止。
- 单次回复最多包含 8 个工具调用。超出时整批不执行。
- 连续两次请求的整批工具名和参数相同，第二批不再执行。比较时忽略调用 ID、参数键的顺序和 JSON 空白。交替调用不同工具或不断变更参数的情况由总次数限制处理。

可对照 DeepSeek 官方的[工具调用说明](https://api-docs.deepseek.com/zh-cn/guides/tool_calls/)和[流式响应格式](https://api-docs.deepseek.com/zh-cn/api/create-chat-completion/)阅读代码。

## 验证

```bash
python -m unittest -v
```

所有测试都在本地运行。[消息测试](tests/test_messages.py)验证顺序和会话隔离，[对话测试](tests/test_chat.py)验证第二轮的请求内容及失败处理，[流式测试](tests/test_stream.py)让真实 SDK 读取模拟的 SSE 数据。测试无需联网，不验证真实密钥、服务可用性或模型的计算准确率。
