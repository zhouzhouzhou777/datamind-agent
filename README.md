# DataMind · 数据分析 Agent

**FastAPI + SSE 流式问答**　[项目结构](#项目结构) · [接口与演示](docs/API.md) · [版本记录](docs/CHANGELOG.md) · [Agent 循环](datamind/agent/chat.py) · [评分代码](benchmarks/grading.py)

> 5 月各城市销售额分别是多少？哪个城市最高，占全月多少？

用 [9 笔模拟销售记录](examples/sales.csv)演示，5 月共有 5 笔，销售额合计 **120 万元**。北京 60 万元，占 50%，广州 40 万元，上海 20 万元。

DataMind 是一个用 Python 实现的 CSV 数据分析 Agent。网页、HTTP 接口和命令行共用同一套多轮问答逻辑。模型选择工具，程序负责参数校验、并发调度、超时和结果回传。命令行可直接调用本地函数，网页通过 MCP 子进程执行只读统计。两条路径共用 Pandas 统计和逐组复算逻辑。

## 本地演示

使用 Python 3.12，在项目根目录运行以下命令。安装依赖后，演示无需密钥。

```bash
uv venv --python 3.12
source .venv/bin/activate
uv pip install -r requirements.txt
python -m uvicorn datamind.api:app --host 127.0.0.1 --port 8010
```

打开[本地演示页](http://127.0.0.1:8010)，点击首题，再选“只看电脑呢？”。先观察工具执行和逐段回答，再看查询记忆如何保留月份和分组条件。还可以在回答中途点“停止回答”，检查上一轮历史是否保留。

![离线演示中，先统计 5 月各城市销售额，再追问电脑销售额，右侧显示工具调用与查询记忆](docs/api-demo.png)

默认使用模拟模型，仅支持页面列出的示例问题，统计由真实 MCP 工具完成。[接口说明](docs/API.md)提供 curl 示例、流式事件格式和 DeepSeek 在线模式的启动方法。服务使用单进程内存会话，适合本机演示。重启后历史清空。

从旧版升级时，在原虚拟环境中重新执行安装依赖的命令即可。没有 uv 时，可用 `python3.12 -m venv .venv` 创建环境，激活后运行 `python -m pip install -r requirements.txt`。

## 项目结构

第一次读代码，可以跟着“只看电脑呢？”这条追问走一遍。先看 [API 如何接收问题](datamind/api/routes.py)，再看 [stream_turn 如何组织一轮对话](datamind/agent/chat.py)，最后看 [SessionMemory 如何保留月份和分组](datamind/conversation/memory.py)。

| `datamind/` 下的目录 | 主要职责 | 关键文件 |
| --- | --- | --- |
| [api/](datamind/api/) | 接收 HTTP 请求、隔离会话、发送 SSE 事件 | [routes.py](datamind/api/routes.py)、[sessions.py](datamind/api/sessions.py) |
| [agent/](datamind/agent/) | 驱动模型与工具循环、核验回答、记录轨迹 | [chat.py](datamind/agent/chat.py)、[reflection.py](datamind/agent/reflection.py)、[trace.py](datamind/agent/trace.py) |
| [conversation/](datamind/conversation/) | 构造消息、记忆查询条件、控制上下文预算、约定回答格式 | [messages.py](datamind/conversation/messages.py)、[memory.py](datamind/conversation/memory.py)、[context.py](datamind/conversation/context.py)、[structured.py](datamind/conversation/structured.py) |
| [tools/](datamind/tools/) | 注册工具、校验参数、执行 CSV 统计、识别错误 | [registry.py](datamind/tools/registry.py)、[csv_analysis.py](datamind/tools/csv_analysis.py)、[errors.py](datamind/tools/errors.py) |
| [mcp/](datamind/mcp/) | 启动子进程、发现和调用只读工具 | [client.py](datamind/mcp/client.py)、[server.py](datamind/mcp/server.py) |
| [demo/](datamind/demo/) | 模拟离线模型决策、生成流式响应片段 | [model.py](datamind/demo/model.py)、[fake_stream.py](datamind/demo/fake_stream.py) |

[main.py](main.py) 是命令行入口。[config.py](datamind/config.py) 提供共享模型配置。网页仍用 `datamind.api:app` 启动，旧的 `python -m datamind.mcp_server` 入口也可继续使用。自己编写的脚本请按表中的新路径导入，例如 `from datamind.agent.chat import stream_reply`。

仓库另有 [网页和命令行示例](examples/)、[60 道中文问答](benchmarks/questions.jsonl)、[批量评测](benchmarks/__main__.py)、[5 万行订单核验](benchmarks/verify_sales.py) 和 [离线测试](tests/)。

## 离线评测

命令行入口仍可单独使用。运行以下命令查看两轮销售问答和一次模拟连接故障。

```bash
python main.py --eval
```

### 49 轮之后还能追问吗

运行 `python -m benchmarks.context` 即可离线对照。[脚本](benchmarks/context.py)用题库 A01 至 E10 的 48 组问答和 F01 预置 49 轮模拟历史。最后一问是“5 月各城市的总销量分别是多少件？”，两组都接着问 F02 **“只看电脑呢？”**。待测题的参考查询和答案只用于评分。模拟历史无需逐轮请求模型。

两组使用相同的查询记忆、提示词、CSV 和两个只读 MCP 工具。离线回放从发出的消息里读取上次的统计列、月份和分组，再加上品类条件，用实际工具结果作答。正确结果为北京 4 件、上海 2 件、广州 2 件、杭州 1 件。[评分器](benchmarks/grading.py)还会检查本轮是否真的按这些条件查询过。

**一次 DeepSeek 实测**　`python -m benchmarks.context --live` 会发送模拟问答和工具结果，可能产生费用。每组最多 4 次请求，合计最多 8 次，关闭模型请求自动重试和草稿纠错。下表记录了 `deepseek-flash` 在同一追问上的一次对照，所有数字均来自接口返回的用量。

| 历史处理 | 第一次输入 | 第二次输入 | 累计输入 Token | 累计输出 Token | 回答和工具证据 |
| --- | ---: | ---: | ---: | ---: | --- |
| 发送完整历史 | 2,846 | 3,130 | 5,976 | 130 | 均通过 |
| 每次预算 2,200，触发压缩 | 1,302 | 1,586 | 2,888 | 130 | 均通过 |

这一次追问累计少输入 **3,088 Token（51.7%）**。两组各请求模型 2 次。测试特意调低预算来触发压缩，默认预算下这段问答可完整发送。该比例仅描述单个样本的输入量，无法推算其他任务的准确率、平均节省幅度或账单降幅。

**在交互模式中使用**　`python main.py --mcp-csv benchmarks/orders.csv --context-budget 2200` 需要密钥。每次发送请求前都估算输入，默认预算为 8192，设为 0 可关闭压缩。工具返回数据或模型收到核验反馈后，会重新检查预算。

1. 本地 `/history` 保留完整问答。请求能放下时原样发送。
2. 超出预算时，优先保留系统提示、工具定义、带查询记忆的本轮问题，连同本轮所有工具调用、结果和纠错消息。若仅这些内容就超限，在发送该次请求前停止，本轮不写入历史。
3. 在剩余空间里，从近到远保留最多 3 轮完整问答。再向前查看 6 轮，摘录不超过 80 字符的旧问题，空间不足时优先舍弃更早的问题。摘录使用普通消息，不包含旧答案。整个过程无需额外调用模型。若追问依赖更早的细节，建议在问题中重述条件。

**如何读用量**　`/trace` 显示本轮累计估算和服务端用量。[本地估算](datamind/conversation/context.py)参照 [DeepSeek 字符估算说明](https://api-docs.deepseek.com/zh-cn/quick_start/token_usage/)，将消息和工具定义转为紧凑 JSON，按 ASCII 字符 0.3、其他字符 0.6 粗估。预算只约束估算输入量，实际分词可能有偏差。实测值按[流式响应](https://api-docs.deepseek.com/zh-cn/api/create-chat-completion/)每次请求的最后一份完整 `usage` 累加。任一请求缺少用量时，累计实测值留空。对照报告写入 `outputs/context-*.json`，仅含设置、评分和用量等统计信息。

### 复现一次纠错

```bash
python -m benchmarks --sample --inject-errors            # 预期 4/8，失败退出码为 1
python -m benchmarks --sample --inject-errors --reflect  # 同一批故障，预期 8/8
python -m benchmarks --reflect                          # 60 题正常回放，无故障注入
```

以上命令都无需密钥。回放用脚本模拟模型犯错和接收反馈后的动作，工具统计由真实 MCP 子进程完成。第一条命令故意保留错误，第二条命令只有在核验器发现错误并给出反馈后才会触发修正。

| 题号 | 注入的错误 | 核验器要求的修正 | 追加模拟请求 |
| --- | --- | --- | ---: |
| A02 | 询问 5 月却查询 4 月，两个总额恰好相同 | 重新按 5 月查询并作答 | 2 |
| B03 | 把平均金额多报了 1 元 | 对照原结果重答 | 1 |
| C01 | 漏报一个城市 | 补齐分组 | 1 |
| D01 | 直接累加分组，没有独立查总额 | 沿用筛选条件补查总额，再核对占比 | 2 |

**运行时怎么判断要不要纠错**　`--reflect` 会暂存草稿。[review()](datamind/agent/reflection.py) 只接收当前提问、草稿和本轮实际工具记录，检查月份、统计结果、分组完整性、占比分母及空值。它没有题号或标准答案。通过后才显示和保存回答。失败时，程序把一条具体反馈追加到临时请求，最多允许修正一次。重查后，旧查询留在本轮步骤记录里，评分和跨轮记忆只取重查后的证据。若修正失败，历史和查询记忆保持原样。

**适用范围**　在线使用 `python main.py --mcp-csv benchmarks/orders.csv --reflect` 或 `python main.py --csv benchmarks/orders.csv --reflect`，需要密钥，可能产生费用。适合一项 CSV 统计及可选的同条件总额，输出单值、分组、总额与占比或空结果的 JSON。可用 `/trace` 查看核验与纠错事件。普通聊天保持原有的流式输出。核验器从问题和各个筛选值中提取数字月份，可以识别 `05月`、`2026-05` 等写法。它只识别部分追问表达，可能漏掉选错城市、指标等错误，也可能要求模型重查已有充分依据的答案。

**固定 8 题的一次对照**　两次 DeepSeek 实测使用相同的 8 题、相同提示和 `deepseek-flash`，未注入故障。所有通过数均由[独立评分器](benchmarks/grading.py)结合回答和工具证据判定。

| 测试方式 | 关闭纠错 | 开启纠错 | 触发纠错 |
| --- | --- | --- | --- |
| DeepSeek 实测 | 8/8，24 次模型请求 | 8/8，26 次模型请求 | E01 触发 1 次月份核验 |
| 预设四种错误的离线回放 | 4/8，24 次模拟请求 | 8/8，30 次模拟请求 | 4 次 |

实测中开启纠错多用了两次请求，通过题数相同。E01 询问不存在的 8 月订单，核验器发现查询月份不一致，补查后通过。报告未保存草稿，无法据此判断修正前的回答是否会被评分器判错。样本小且只运行了一轮，没有证据表明模型整体准确率提高。离线回放用于验证指定错误能否触发预期分支。

### 从一道查错月份的题开始

[评测数据](benchmarks/orders.csv)里有 43 笔模拟订单，金额单位为元。第 A01 题问 4 月销售额，第 A02 题问 5 月销售额。这两个月恰好都是 120000 元，但 4 月销售额最高的是上海，5 月是北京。只比最终数字会放过查错月份的模型。

[评分器](benchmarks/grading.py)把每题拆成两项检查，二者均符合才通过。

| 检查项 | 核对内容 |
| --- | --- |
| 回答 | JSON 字段、数值和分组是否与参考答案一致。均值和占比保留两位小数，区分无匹配、全空、数值零。 |
| 工具证据 | 这次提问是否实际查过指定统计列、操作、筛选条件和分组，并得到符合预期的结果。占比还要核对同条件总额。空结果题须命中相应工具错误。 |

运行以下命令不需要密钥。

```bash
python -m benchmarks --sample    # 固定 8 题，含一段三轮追问
python -m benchmarks             # 全部 60 题
python -m benchmarks.verify_sales  # 单独核对 5 万行模拟订单的统计结果
```

**60 题离线回放**　[回放程序](benchmarks/replay.py)预设每题的工具选择和回答类型，运行流式 Agent 循环并调用真实 MCP 子进程。回答中的数值来自工具结果。回放还会检查跨轮查询条件是否保留、不同会话是否隔离。[独立测试](tests/test_benchmark_dataset.py)用 CSV 原文和 Decimal 复算参考答案。离线通过数仅反映这些流程能否正常运行，无法衡量模型理解自然语言的准确率。

| 题号 | 题数 | 侧重点 |
| --- | ---: | --- |
| A01–A10 | 10 | 求和、均值、极值与非空计数 |
| B01–B10 | 10 | 月份、城市和品类的组合筛选 |
| C01–C10 | 10 | 按指定维度分组，返回所有组 |
| D01–D08 | 8 | 总额、分组占比和分母一致性 |
| E01–E10 | 10 | 无匹配、缺失、零值及部分分组全空 |
| F01–F12 | 12 | 4 段三轮对话，含首问，考查条件继承、替换与指标切换 |

**真实模型实测**　配置 DeepSeek 密钥后，`python -m benchmarks --live --sample` 运行固定 8 题，最多 32 次请求。`python -m benchmarks --live` 运行全量，最多 240 次请求。加 `--reflect` 后上限分别为 48 和 360 次。`--live` 与 `--inject-errors` 不能同时使用。在线模式会将测试问题、会话历史和工具结果发给 DeepSeek，可能产生费用。实测时模型只收到通用的输出格式要求和当前对话，独立完成工具选择。参考查询与答案留在评分端。模型生成等价但不符合指定查询形式的方案时，严格评分可能判为未通过。

**读报告**　两种模式都会在本地 `outputs/` 生成带时间戳的 JSON，分别标为 `offline` 和 `live`。按题号查看 `answer` 和 `evidence` 可以区分答错和查询依据不足。请求中断后跳过同一会话的后续追问，遇到 API 或网络异常则停止发出请求。未评分项保留在计划总数中。报告不保存密钥、原始回答或工具返回正文。

**独立核验 5 万行订单**　[核验脚本](benchmarks/verify_sales.py)另行生成固定种子的模拟数据，用整数分记录金额。对 12 个月、3 个品类、10 座城市执行 MCP 查询，再用 SQLite 和 Decimal 核对 36 个总额以及 360 组城市订单笔数、销售额和占比。测试结束后自动清理临时数据，整个过程不涉及模型。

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

1. **记录本轮调用**　[对话循环](datamind/agent/chat.py)为每个 CSV 问题新建 `TurnMemory`。每批工具执行完，`record_batch()` 按 `tool_call_id` 将参数和最终结果配对。重试过程在 `/trace` 中查看。
2. **提取查询条件**　收到完整回答后，`SessionMemory.commit()` 从本轮通过复算的聚合调用中提取参数。相同条件下的总额和分组统计合并为一份，保留分组列。跨轮最多保留一份条件，不保存原始工具结果。
3. **重新查询**　`build_question()` 在临时请求中附上条件。离线回放从中读取月份和分组，增加“产品=电脑”后重新统计。在线时由模型判断是否沿用，提示词要求优先遵循本次问题。程序不会强行修改模型发出的参数。

没有有效统计或回答中断时，保留上次条件。若同时比较多个不同条件，例如 4 月和 5 月，或条件序列化后超过 1024 个字符，则清除这份记忆。输入预算允许时，请求中仍会包含过去的问答和数字。记忆仅在当前会话内有效，退出后不写入磁盘。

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

1. 用户指定 CSV 文件。客户端用当前虚拟环境的 Python 启动 `datamind.mcp.server`，通过标准输入输出（stdio）通信。服务端读取一次文件，后续提问复用这份数据。
2. 客户端完成 `initialize` 握手，按页执行 `tools/list`，读取工具名、描述和参数结构。若工具重名、分页游标重复或握手与发现超过 15 秒，程序会停止启动。
3. [工具注册表](datamind/tools/registry.py)将发现的工具加入本次会话，和四个基础函数一起生成模型可用的工具清单。模型通过 Function Calling 请求工具，程序依照注册表选择调用路径。
4. 本地函数直接执行。MCP 工具通过 `tools/call` 交给子进程，由服务端复用 Pydantic 校验参数。客户端优先读取结构化结果，Agent 通过 `tool_call_id` 把结果交回模型。

在 [mcp/client.py](datamind/mcp/client.py) 中，`partial(call_mcp, session, tool.name)` 先绑定会话和工具名，实际调用时再传入参数。`@asynccontextmanager` 让 `open_csv_mcp()` 可以配合 `async with` 使用。执行到 `yield registry` 时，服务仍在运行，调用方可以连续提问。离开上下文后，`finally` 中的 `stack.aclose()` 依次关闭会话和传输。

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
| `/trace` | 查看最近一次提问的执行轨迹、历史压缩情况和 Token 用量，不请求模型 |
| `/memory` | 查看当前会话记住的 CSV 查询条件，不请求模型 |
| `/history` | 逐行显示系统提示和已完成的问答 |
| `/clear` | 清空问答历史、查询记忆和轨迹，保留系统提示和本次加载的数据集 |
| `/exit` | 结束会话，关闭客户端和已启动的 MCP 子进程 |

## 一轮对话如何运行

1. [messages.py](datamind/conversation/messages.py) 的 `new_history()` 为每个会话新建一份消息列表。使用列表能保留同一个角色的多次发言。
2. [chat.py](datamind/agent/chat.py) 的 `stream_turn()` 复制历史列表，将本轮问题和可用的查询条件一起追加到副本。命令行的 `chat_turn()` 和 API 的 `events()` 共用这个生成器。
3. [main.py](main.py) 在多轮输入之间复用同一个事件循环和 `AsyncOpenAI` 客户端。`stream_reply()` 每次请求前用 [fit_context()](datamind/conversation/context.py) 选择要发送的历史，再用 `async for` 逐个读取流式事件，`yield` 将正文片段交给外层循环打印。
4. 收到 `tool_calls` 时，程序按 `index` 拼好每次调用的参数，再按工具名查找本地函数或 MCP 工具。参数校验失败时会把错误交给模型，允许它修改参数。每个结果通过 `tool_call_id` 对应到原调用。
5. 收到 `stop` 且正文有效时，才把问题和本轮显示的回答写入会话。工具消息只在当前问题的临时上下文中保存。连接中断或触发限制时，本轮不会写入历史。

### 循环何时停止

模型可以主动给出最终回答。程序另外设置三项限制，常量与判断都在 [chat.py](datamind/agent/chat.py)。

- 交互模式下首次作答最多请求模型 5 次。第 5 次仍然可以正常回答，如果还要求调用工具，程序会直接停止。启用 `--reflect` 时只有草稿核验失败才能追加最多 2 次请求，单题总上限为 7 次。
- 单次回复最多包含 8 个工具调用。超出时整批不执行。
- 同一轮里出现过的整批工具名和参数再次出现时，程序停止执行。例如先查 A、再查 B、又查 A，第三批会被拦截。比较时忽略调用 ID、参数键的顺序和 JSON 空白。持续变更参数的情况由总次数限制处理。

可对照 DeepSeek 官方的[工具调用说明](https://api-docs.deepseek.com/zh-cn/guides/tool_calls/)和[流式响应格式](https://api-docs.deepseek.com/zh-cn/api/create-chat-completion/)阅读代码。

## 验证

```bash
python -m unittest -v
```

所有测试都在本地运行。[消息测试](tests/test_messages.py)验证顺序和会话隔离，[对话测试](tests/test_chat.py)验证第二轮的请求内容及失败处理，[流式测试](tests/test_stream.py)让真实 SDK 读取模拟的 SSE 数据。测试无需联网，不验证真实密钥、服务可用性或模型的计算准确率。
