# DataMind · 数据分析 Agent

**v0.6 · CSV 查询记忆与多轮评测**　[版本记录](docs/CHANGELOG.md) · [Agent 循环](datamind/chat.py) · [查询记忆](datamind/memory.py) · [执行轨迹](datamind/trace.py) · [评测代码](examples/evaluate.py)

> 5 月各城市销售额分别是多少？哪个城市最高，占全月多少？

用 [9 笔模拟销售记录](examples/sales.csv)演示，5 月共有 5 笔，销售额合计 **120 万元**。北京 60 万元，占 50%，广州 40 万元，上海 20 万元。

DataMind 是一个 Python 命令行 Agent。模型选择工具，程序负责参数校验、并发调度、超时和结果回传。CSV 分析既可以直接调用本地函数，也可以通过 MCP 在独立进程中执行。两条路径共用 Pandas 统计和逐组复算逻辑。

## 项目结构

| 位置 | 内容 |
| --- | --- |
| [main.py](main.py) | 程序入口、命令行参数和交互 |
| [datamind/](datamind/) | [对话循环](datamind/chat.py)、[消息管理](datamind/messages.py)、[工具注册与执行](datamind/agent_tools.py)、[CSV 读取与分析](datamind/csv_analysis.py) |
| [查询记忆](datamind/memory.py) 和 [相关测试](tests/test_memory.py) | 配对工具调用和结果，从本轮统计中提取可供追问参考的条件 |
| [MCP 客户端](datamind/mcp_client.py) 和 [MCP 服务端](datamind/mcp_server.py) | 客户端启动子进程、发现和调用工具。服务端绑定一份 CSV，提供两个只读工具。 |
| [examples/](examples/) | [CSV 问答](examples/demo_csv.py)、[多轮对话](examples/demo_chat.py)、[工具调用](examples/demo_tools.py)、[并发对比](examples/demo_concurrency.py) |
| [轨迹和评测测试](tests/test_trace.py) | 重试次数、并发名额、取消传播、轨迹隐私、评分规则和模型请求预算 |
| [tests/](tests/) | [CSV 统计](tests/test_csv_analysis.py)、[会话隔离](tests/test_csv_session.py)、[并发](tests/test_concurrency.py)、[流式调用](tests/test_stream.py)等离线测试 |
| [docs/](docs/) | [迭代记录](docs/CHANGELOG.md) |

## 离线体验

使用 Python 3.12。在项目根目录运行以下命令，安装依赖后，离线演示无需密钥。

```bash
uv venv --python 3.12
source .venv/bin/activate
uv pip install -r requirements.txt
python main.py --eval
```

从旧版本升级时，在现有虚拟环境中重新安装 `requirements.txt` 以添加 [MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk)。没有 uv 时，可用 `python3.12 -m venv .venv` 创建环境，激活后运行 `python -m pip install -r requirements.txt`。

### 两轮销售问答与故障回放

`--eval` 使用模拟的模型响应和真实 MCP 子进程。第一轮在分组查询发送前模拟一次连接故障，观察另一条总额查询是否能继续执行。第二轮追问“只看电脑呢？”，要求保留 5 月这个条件。两轮都从工具结果生成回答，标准答案单独用于评分。

| 问题 | 筛选后总额 | 销售额最高的城市 | 城市销售额 | 占比 |
| --- | ---: | --- | ---: | ---: |
| 5 月各城市合计 | 120 万元 | 北京 | 60 万元 | 50% |
| 只看电脑呢？ | 60 万元 | 北京 | 25 万元 | 41.67% |

评测会核对每轮的总额查询和城市分组查询，检查筛选条件、统计列、操作、工具结果以及回答里的四个字段。样本中 4 月和 5 月的总额恰好都是 120 万元。即使模型输出了正确答案，只查过 4 月也无法通过第一题。评测只读取以 `stop` 结束的回答，避免把工具调用前的说明文字混进 JSON。普通聊天保留逐段输出。

**真实模型评测**　配置密钥后，`python main.py --eval-live` 会将示例问答和工具结果发给 DeepSeek。每轮最多 4 次模型请求，合计最多 8 次，可能产生费用。此模式不注入故障。离线回放可验证调用与评分流程，模型自主选择工具和理解追问的效果需要在线实测。

### 追问“只看电脑呢？”时，5 月从哪里来？

第一轮完成后，输入 `/memory` 可以看到实际执行过的查询条件。第二轮发给模型的临时用户消息如下，`/history` 里仍然保留原问题。

```json
{
  "previous_query": {
    "column": "销售额（万元）",
    "operation": "sum",
    "filters": {"月份": "5月"},
    "group_by": "城市"
  },
  "question": "只看电脑呢？"
}
```

1. **记录本轮调用**　[对话循环](datamind/chat.py)为每个 CSV 问题新建 `TurnMemory`。每批工具执行完，`record_batch()` 按 `tool_call_id` 将参数和最终结果配对。重试过程在 `/trace` 中查看。
2. **提取查询条件**　收到完整回答后，`SessionMemory.commit()` 从本轮通过复算的聚合调用中提取参数。相同条件下的总额和分组统计合并为一份，保留分组列。跨轮最多保留一份条件，不保存原始工具结果。
3. **重新查询**　`build_question()` 在临时请求中附上条件。离线回放从中读取月份和分组，增加“产品=电脑”后重新统计。在线时由模型判断是否沿用，提示词要求优先遵循本次问题。程序不会强行修改模型发出的参数。

没有有效统计或回答中断时，保留上次条件。若同时比较多个不同条件，例如 4 月和 5 月，或条件序列化后超过 1024 个字符，则清除这份记忆。问答历史仍随每轮请求发送，可能包含过去的数字。记忆仅在当前会话内有效，退出后不写入磁盘。

### 如何读执行轨迹

交互对话中输入 `/trace` 查看上一轮。下面是离线回放第一轮的节选，省略了实际耗时。

```text
模型请求 3 次 ｜ 工具调用 3 次 ｜ 额外重试 1 次
第 1 步  模型  请求 1 个工具
  1.1  [MCP] inspect_csv    第 1 次尝试  成功
第 2 步  模型  请求 2 个工具
  2.1  [MCP] aggregate_csv  第 1 次尝试  连接异常，待重试
  2.2  [MCP] aggregate_csv  第 1 次尝试  成功
  2.1  [MCP] aggregate_csv  第 2 次尝试  成功
第 3 步  模型  完成
```

`2.1` 表示第二次模型请求发出的第一个工具调用。重试沿用原位置，最终每个调用 ID 只回传一条工具消息。轨迹按开始顺序记录模型请求和工具尝试的状态与耗时，工具耗时不含排队和重试等待。它只在内存中保留最近一轮，不记录提问、模型正文、调用 ID、参数、结果或异常原文。

### 同一道题，两种调用路径

| 命令 | CSV 工具在哪里执行 | 谁选择工具 |
| --- | --- | --- |
| `python main.py --demo-mcp` | 真实的本地 MCP 子进程 | 离线预设的模型响应 |
| `python main.py --demo-csv` | 主进程的线程池 | 离线预设的模型响应 |
| `python main.py --mcp-csv examples/sales.csv` | 真实的本地 MCP 子进程 | DeepSeek，需密钥 |
| `python main.py --csv examples/sales.csv` | 主进程的线程池 | DeepSeek，需密钥 |

### Agent 如何发现工具

1. 用户指定 CSV 文件。客户端用当前虚拟环境的 Python 启动 `datamind.mcp_server`，通过标准输入输出（stdio）通信。服务端读取一次文件，后续提问复用这份数据。
2. 客户端完成 `initialize` 握手，按页执行 `tools/list`，读取工具名、描述和参数结构。若工具重名、分页游标重复或握手与发现超过 15 秒，程序会停止启动。
3. [工具注册表](datamind/agent_tools.py)将发现的工具加入本次会话，和四个基础函数一起生成模型可用的工具清单。模型通过 Function Calling 请求工具，程序依照注册表选择调用路径。
4. 本地函数直接执行。MCP 工具通过 `tools/call` 交给子进程，由服务端复用 Pydantic 校验参数。客户端优先读取结构化结果，Agent 通过 `tool_call_id` 把结果交回模型。

在 [mcp_client.py](datamind/mcp_client.py) 中，`partial(call_mcp, session, tool.name)` 先绑定会话和工具名，实际调用时再传入参数。`@asynccontextmanager` 让 `open_csv_mcp()` 可以配合 `async with` 使用。执行到 `yield registry` 时，服务仍在运行，调用方可以连续提问。离开上下文后，`finally` 中的 `stack.aclose()` 依次关闭会话和传输。

可对照 [MCP 工具协议](https://modelcontextprotocol.io/specification/2025-11-25/server/tools) 阅读代码。当前只启动项目内置的 CSV 服务，在**每次启动会话时**发现工具。会话期间不自动刷新清单，也不接受模型提供的命令或文件路径。进程分离方便独立运行工具，不能替代操作系统的权限隔离。

[集成测试](tests/test_mcp_integration.py)禁止主进程直接执行 CSV 聚合，并让同一批调用混用本地求和和 MCP 统计。[客户端测试](tests/test_mcp_client.py)用两页临时工具清单检验动态绑定和重名处理。

### 从问题到答案

离线模式通过 `httpx.MockTransport` 模拟模型选工具和生成答复。SDK 解析、参数校验、并发执行、CSV 读取和统计都在本地实际运行。

| 模型请求 | 工具与结果 |
| --- | --- |
| 1 | `inspect_csv` 返回行数、列名、推断类型、缺失数量和非空去重数量。 |
| 2 | 两次 `aggregate_csv` 同时执行。一次按城市分组求和，一次直接计算 5 月总额。 |
| 3 | 演示程序核对 60 + 40 + 20 与 120 是否相等，使用分组结果中的占比生成答复。 |

第二步中，分组查询的参数如下。去掉 `group_by` 即可查询全月总额。

```json
{
  "column": "销售额（万元）",
  "operation": "sum",
  "filters": {"月份": "5月"},
  "group_by": "城市"
}
```

### 数据范围与校验

- 输入为逗号分隔的 UTF-8 文件，支持 BOM。上限为 5 MiB、5 万行、50 列。列名必须唯一且非空，字段数量不一致时报告行号。
- 读取时去掉字段两端空白，保留 `001` 和 `NA` 等文本。最多 8 个等值条件用“且”组合。没有匹配行时返回提示，不会把结果记为零。
- 支持 `sum`、`mean`、`min`、`max` 和非空计数 `count`。统计会报告匹配行数和缺失数量。缺失的分组标签保留为单独一组，分组上限为 20。
- 工具对每组有效值复算。比如求和时比较 Pandas 结果和 `math.fsum`，不一致时返回错误。分组求和时，如果目标列无缺失、各组非负且总和大于零，还会给出保留两位小数的百分比。
- `verified` 表示工具的统计值已通过复算。模型仍可能误解筛选条件或在最终回答里抄错数值。计算采用浮点数，适合探索性分析。

### 其他离线示例

运行 `python main.py --demo-tools`，观察模型调用求和工具以及程序如何处理重复请求。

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
- **超时和重试**　每次尝试在取得名额后最多等待 10 秒。仅内置 MCP 服务中标记为只读的 `inspect_csv` 和 `aggregate_csv` 遇到 `TimeoutError` 或 `ConnectionError` 时，释放名额并等待 100 毫秒，最多重试一次。重试复用当前连接，不重启服务。失败时仍保留同批其他工具的结果。
- **错误和取消**　参数错误、无匹配行、复算失败等直接交给模型处理。用户取消时继续传播取消信号。本地同步函数和模型请求均不自动重试。
- **同步工具**　异步工具直接等待，已有同步函数交给最多 3 个工作线程的共享线程池。超时可以停止等待，但无法强制终止已经运行的同步函数。接入阻塞式网络工具时，工具自身也应设置请求超时。

## 连接 DeepSeek

从 [DeepSeek 开放平台](https://platform.deepseek.com/) 获取密钥。首次使用时复制配置模板。

```bash
cp -n .env.example .env
```

在本地 `.env` 中填写 `DEEPSEEK_API_KEY`，保留默认模型 `deepseek-flash` 或填写可用的模型名。已设置的环境变量优先于文件。不要把密钥写入示例文件或提交到 Git。

运行 `python main.py --mcp-csv examples/sales.csv` 进入在线表格问答。输入 `/tools`，可看到标记为 MCP 的 `inspect_csv` 和 `aggregate_csv`。可以先问“5 月哪个城市销售额最高？”，再追问“只看电脑呢？”。运行 `python main.py` 则只启用基础计算和时间工具。

**数据边界**　启动时从指定路径加载一次文件。工具参数中没有路径或代码执行入口。文件变更后需重新启动才能读到新内容。自己的 CSV 可以放在被 Git 忽略的 `data/` 目录中。

**在线请求**　每轮会把会话历史、记住的查询条件和本轮工具结果发给 DeepSeek，可能产生多次请求及相关费用。列名、筛选值、分组值、统计结果都可能包含敏感信息，例如按姓名分组时会返回姓名。仅使用适合发送给该服务的数据。

| 本地命令 | 行为 |
| --- | --- |
| `/tools` | 显示本次会话的工具名称和来源，不请求模型 |
| `/trace` | 查看最近一次提问的执行轨迹，不请求模型 |
| `/memory` | 查看当前会话记住的 CSV 查询条件，不请求模型 |
| `/history` | 逐行显示系统提示和已完成的问答 |
| `/clear` | 清空问答历史、查询记忆和轨迹，保留系统提示和本次加载的数据集 |
| `/exit` | 结束会话，关闭客户端和已启动的 MCP 子进程 |

## 一轮对话如何运行

1. [messages.py](datamind/messages.py) 的 `new_history()` 为每个会话新建一份消息列表。使用列表能保留同一个角色的多次发言。
2. [chat.py](datamind/chat.py) 的 `chat_turn()` 复制历史列表，将本轮问题和可用的查询条件一起追加到副本。此处只追加新消息，不修改旧字典，所以浅拷贝就够了。
3. [main.py](main.py) 在多轮输入之间复用同一个事件循环和 `AsyncOpenAI` 客户端。`stream_reply()` 用 `async for` 逐个读取流式事件，`yield` 将正文片段交给外层循环立即打印。
4. 收到 `tool_calls` 时，程序按 `index` 拼好每次调用的参数，再按工具名查找本地函数或 MCP 工具。参数校验失败时会把错误交给模型，允许它修改参数。每个结果通过 `tool_call_id` 对应到原调用。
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
