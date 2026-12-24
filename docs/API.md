# DataMind 流式问答接口

按 [README](../README.md#本地演示) 启动服务后，打开[本机演示页](http://127.0.0.1:8010) 或 [OpenAPI 文档](http://127.0.0.1:8010/docs)。首页的脚本和样式都随仓库提供，Swagger UI 加载外部资源时可能需要网络。

## 在终端里跑两轮

在已激活项目环境的另一个终端运行。每条提问使用同一个会话 ID，`curl -N` 让终端收到片段就显示。

```bash
base=http://127.0.0.1:8010
sid=$(curl -fsS -X POST "$base/api/session" | python -c 'import json,sys; print(json.load(sys.stdin)["session_id"])')

curl -NsS "$base/api/chat" -H "X-Session-ID: $sid" -H "Content-Type: application/json" \
  -d '{"question":"5月各城市销售额和占比是多少？"}'
curl -NsS "$base/api/chat" -H "X-Session-ID: $sid" -H "Content-Type: application/json" \
  -d '{"question":"只看电脑呢？"}'
curl -fsS "$base/api/session" -H "X-Session-ID: $sid"
curl -fsS -X DELETE "$base/api/session" -H "X-Session-ID: $sid"
```

示例数据中，5 月销售额是 120 万元，筛选电脑后合计 60 万元，北京占 41.67%。再追问“换成4月呢？”时，电脑销售额仍为 60 万元，上海和北京各占 50%。这时只比较总额无法判断有没有切换月份，可以查看 `previous_query.filters` 和城市分组。

## 接口约定

| 请求 | 作用 | 成功响应 |
| --- | --- | --- |
| `GET /health` | 查看进程状态与运行模式，不请求模型 | 200，`status`、`mode` |
| `POST /api/session` | 空请求创建普通会话，传 `{"reflect":true}` 创建结构化核验会话 | 201，`session_id`、`mode`、`reflect` 和演示问题 `questions` |
| `POST /api/chat` | 传 `{"question":"..."}`，去除首尾空白后限 1 至 2000 字符 | 200，`text/event-stream` |
| `GET /api/session` | 查看已完成问答、上一条查询条件、忙碌和核验状态 | 200，`history`、`previous_query`、`busy`、`reflect` |
| `DELETE /api/session` | 释放会话和查询记忆 | 204，无响应体 |

后三个请求都需要 `X-Session-ID` 请求头。持有该 ID 就能读取或修改对应的会话，请勿公开。页面仅在当前页内保留 ID，刷新会新建会话。

**流开始前**，无效或过期的会话返回 404，会话正忙或已满 50 轮返回 409，缺少请求头、请求格式错误或演示问题不受支持返回 422，进程中 64 个会话名额都在使用时返回 503。错误说明放在 JSON 的 `detail` 字段。

**流开始后**，客户端按空行拆分事件。下面是第一轮的部分事件。

```text
event: start
data: {"turn":1}

event: tool
data: {"step":1,"slot":1,"name":"inspect_csv","status":"started"}

event: tool
data: {"step":1,"slot":1,"name":"inspect_csv","status":"completed"}

event: delta
data: {"text":"5月销售"}
```

- `tool` 中的 `step` 是模型请求序号，`slot` 是工具在这批调用中的位置。用两者配对 `started` 和整批完成后的 `completed` 或 `failed`。事件不含工具参数或结果正文。
- `delta.text` 按到达顺序拼接。普通模式下，模型可能在调用工具前先发一段说明。核验模式只返回通过核验的完整 JSON，等待期间仍可看到工具进度。
- `done` 表示已提交完整问答。它包含 `turn`、模型请求数 `requests`、工具调用数 `tools`、额外重试数 `retries`、纠错类型 `reflection` 和用量 `tokens`。离线模型没有实测用量，`prompt_tokens`、`completion_tokens` 为 `null`。
- `error` 表示本轮失败，返回 `code` 和 `message`，不再发送 `done`。错误码包括预算不足 `context_limit`、核验失败 `verification_failed`、上游异常 `model_error` 和其他中断 `turn_failed`。

[网页客户端](../examples/web/app.js)用 `fetch` 携带请求头和 JSON，通过 `TextDecoderStream` 解码，保留半个事件等待后续数据，忽略心跳注释。点击停止会触发 `AbortController.abort()`。如果连接关闭时没有收到结束事件，重新读取会话核对历史，避免重复提交已经完成的提问。

## 从请求到提交

1. [claim_session()](../datamind/api/routes.py) 在打开事件流前占用会话。[请求级依赖](https://fastapi.tiangolo.com/tutorial/dependencies/dependencies-with-yield/)在整个响应结束后释放占用。同一会话的重复提问和删除会立即被拒绝，其他会话可以继续。
2. [stream_turn()](../datamind/agent/chat.py) 把上次已确认的查询条件和新问题交给 `stream_reply()`。后者按预算整理上下文、调用模型和 MCP，产出工具进度与文本。
3. [events()](../datamind/api/routes.py) 将输出编码为 JSON 事件。[sse-starlette](https://github.com/sysid/sse-starlette) 负责发送、心跳和断线监听。流中止时，生成器逐层关闭，未完成的问答不提交。已经开始的同步统计可能继续运行，已经发出的付费请求也可能产生费用。

## 在线模式与边界

在本机 `.env` 中设置 `DEEPSEEK_API_KEY`，可选 `DEEPSEEK_MODEL`。以下命令**显式启用在线模式**，发送问题会把上下文、列信息和工具结果传给 DeepSeek，可能产生费用。仅使用允许发送的数据。

```bash
DATAMIND_MODE=live DATAMIND_CSV=examples/sales.csv \
  python -m uvicorn datamind.api:app --host 127.0.0.1 --port 8010
```

运行模式、文件路径和 `DATAMIND_CONTEXT_BUDGET` 仅从启动环境读取。预算默认为 8192，设为 0 关闭压缩。离线模式固定使用仓库示例数据。服务启动时绑定一份 CSV，所有会话共享只读工具。浏览器不能指定服务器路径、密钥或模型地址。

当前版本用于本机单进程演示。会话保存在内存中，空闲 30 分钟后在访问或新建会话时清理，重启即清空。尚未提供账号认证、跨进程共享和费用配额，请勿直接暴露到公网。
