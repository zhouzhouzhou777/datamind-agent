const el = id => document.getElementById(id)
let session, controller

function node(tag, text, className = "") {
  const item = document.createElement(tag)
  item.className = className
  item.textContent = text
  return item
}

async function api(path, method = "GET", body, signal) {
  const headers = {}
  if (session) headers["X-Session-ID"] = session.session_id
  if (body) headers["Content-Type"] = "application/json"
  const response = await fetch("/api/" + path, { method, headers, body: JSON.stringify(body), signal })
  if (!response.ok) {
    const error = new Error((await response.json()).detail || "请求失败，请重试。")
    error.status = response.status
    throw error
  }
  return response
}

// 一段网络数据可能只包含半个汉字、半个事件，也可能包含多个事件。
async function* readEvents(body) {
  let buffer = ""
  for await (const chunk of body.pipeThrough(new TextDecoderStream())) {
    buffer += chunk
    const blocks = buffer.split(/\r?\n\r?\n/)
    buffer = blocks.pop()
    for (const block of blocks) {
      const lines = block.split(/\r?\n/)
      const type = lines.find(line => line.startsWith("event:"))?.slice(6).trim()
      const data = lines.filter(line => line.startsWith("data:")).map(line => line.slice(5))
      if (type && data.length) yield [type, JSON.parse(data.join("\n"))]
    }
  }
}

function message(role, text) {
  const item = node("div", text, "message " + role)
  el("messages").append(item)
  return item
}

function renderAnswer(text) {
  const item = message("assistant", text)
  if (session.mode !== "demo") return
  const [summary, ...lines] = text.split("\n")
  const rows = lines.map(line => line.match(/^(.+)　([\d.]+ 万元)，占 ([\d.]+)%$/))
  if (!rows.length || rows.some(row => !row)) return
  const bars = node("div", "", "bars")
  for (const [, city, amount, share] of rows) {
    const bar = document.createElement("meter")
    bar.max = 100
    bar.value = Number(share)
    bar.setAttribute("aria-label", city + "销售额占比")
    bars.append(node("span", city), bar, node("span", amount), node("span", share + "%"))
  }
  item.replaceChildren(document.createTextNode(summary), bars)
}

function renderState({history, previous_query: query}) {
  el("messages").replaceChildren()
  el("welcome").hidden = history.length > 0
  for (const {role, content} of history) {
    if (role === "assistant") renderAnswer(content)
    else message(role, content)
  }
  el("memory").textContent = query ? "" : "完成一次统计后，这里将显示可用于追问的查询条件。"
  if (query) {
    for (const [key, value] of Object.entries({...query.filters, "统计列": query.column, "分组": query.group_by})) {
      if (!value) continue
      const row = node("div", key)
      row.append(node("b", value))
      el("memory").append(row)
    }
  }
  const demo = session.mode === "demo"
  el("form").hidden = demo
  el("questions").replaceChildren()
  if (demo) {
    const options = query ? session.questions : session.questions.slice(0, 1)
    for (const question of options) {
      const button = node("button", question)
      button.onclick = () => ask(question)
      el("questions").append(button)
    }
  }
  el("note").className = ""
  el("note").textContent = demo
    ? (query ? "选择下一问，首题会重置筛选条件。" : "点击下方问题，查看实时工具调用和回答。")
    : "问题、会话上下文和统计结果会发送给 DeepSeek，可能产生费用。"
}

function step(title, status = "", detail = "") {
  const li = node("li", title, status)
  if (detail) li.append(node("small", detail))
  el("steps").append(li)
  el("steps").scrollTop = el("steps").scrollHeight
  return li
}

function resetTrace() {
  el("steps").replaceChildren()
  el("status").className = ""
  el("status").textContent = "等待提问"
  for (const id of ["requests", "tools", "tokens"]) el(id).textContent = "—"
  el("token-label").textContent = "估算 Token"
}

function warn(text) {
  el("note").textContent = text
  el("note").className = "warning"
}

async function newSession() {
  el("reset").disabled = true
  el("composer").hidden = true
  try {
    if (session) await api("session", "DELETE").catch(e => { if (e.status !== 404) throw e })
    session = null
    session = await (await api("session", "POST", {})).json()
    const demo = session.mode === "demo"
    el("mode").textContent = demo ? "离线演示" : "DeepSeek 在线"
    el("mode").classList.toggle("live", !demo)
    el("source").textContent = demo ? "sales.csv" : "本地 CSV"
    el("title").textContent = demo ? "从 5 月销售额开始" : "想了解这份数据的哪一面？"
    el("intro").textContent = demo
      ? "用 9 笔示例订单查看各城市的销售额和占比。\n试试追问某个产品，或切换月份。"
      : "输入一个统计问题，例如按城市汇总销售额。"
    resetTrace()
    for (const title of ["接收问题", "调用统计工具", "生成回答"]) step(title)
    el("question").value = ""
    renderState({history: []})
  } catch (e) {
    warn(e.message + " 请点击「新会话」重试。")
  } finally {
    el("composer").hidden = false
    el("reset").disabled = false
  }
}

async function ask(question) {
  if (controller || !question || !session) return
  controller = new AbortController()
  el("reset").disabled = true
  el("questions").hidden = el("form").hidden = el("welcome").hidden = true
  el("stop").hidden = false
  el("note").className = ""
  el("note").textContent = "正在分析…"
  resetTrace()
  el("status").className = "busy"
  el("status").textContent = "执行中"
  message("user", question)
  const answer = message("assistant", "")
  el("thread").scrollTop = el("thread").scrollHeight
  const tools = new Map()
  let done = false, warning = ""
  try {
    const response = await api("chat", "POST", { question }, controller.signal)
    for await (const [type, data] of readEvents(response.body)) {
      if (type === "start") step("接收第 " + data.turn + " 轮问题", "completed")
      if (type === "tool") {
        const id = data.step + "." + data.slot
        if (data.status === "started") {
          let label = data.name === "inspect_csv" ? "检查表结构" : "执行统计"
          if (session.mode === "demo" && data.name === "aggregate_csv") {
            label = data.slot === 1 ? "按城市分组统计" : "查询同条件总额"
          }
          tools.set(id, step(label, data.status, id + "  " + data.name))
        } else {
          tools.get(id).className = data.status
        }
      }
      if (type === "delta") {
        answer.append(document.createTextNode(data.text))
        el("thread").scrollTop = el("thread").scrollHeight
      }
      if (type === "error") throw new Error(data.message)
      if (type === "done") {
        done = true
        step("回答已保存", "completed")
        el("question").value = ""
        el("requests").textContent = data.requests
        el("tools").textContent = data.tools
        const usage = data.tokens
        el("token-label").textContent = usage.prompt_tokens === null ? "估算 Token" : "输入 Token"
        el("tokens").textContent = (usage.prompt_tokens ?? usage.estimated_after).toLocaleString()
      }
    }
    if (!done) throw new Error("连接中断。")
  } catch (e) {
    warning = controller.signal.aborted ? "已停止接收回答。" : e.message
    for (const item of tools.values()) if (item.className === "started") item.className = "failed"
    step(warning, "failed")
  } finally {
    el("status").textContent = done ? "已完成" : "已中断"
    el("status").className = ""
    el("stop").hidden = true
    // 以服务端已提交的历史为准，丢弃断线前收到的未完成片段。
    try {
      const state = await (await api("session")).json()
      renderState(state)
      if (warning) warn(warning)
    } catch (e) {
      warn("无法同步历史，请点击「新会话」重试。")
    }
    el("questions").hidden = el("reset").disabled = false
    el("thread").scrollTop = el("thread").scrollHeight
    controller = null
    if (!el("form").hidden) el("question").focus()
  }
}

el("reset").onclick = newSession
window.addEventListener("resize", () => { el("thread").scrollTop = el("thread").scrollHeight })
el("stop").onclick = () => controller?.abort()
el("form").onsubmit = e => {
  e.preventDefault()
  ask(el("question").value.trim())
}
newSession()
