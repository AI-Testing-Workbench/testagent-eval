const api = "/api/v1"
const state = { configs: [], jobs: [], evaluations: [], projects: [], models: [], job: null, evaluation: null, checks: new Set(), queue: new Set(), view: "setup" }
const notice = document.querySelector("#notice")

function say(text = "", type = "") {
  notice.textContent = text
  notice.className = `notice ${type}`
  notice.classList.remove("flash")
  void notice.offsetWidth
  notice.classList.add("flash")
}

function escape(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
}

async function request(path, options = {}) {
  const response = await fetch(`${api}${path}`, options)
  const value = response.status === 204 ? null : await response.json().catch(() => null)
  if (!response.ok) throw new Error(value?.error?.message || `请求失败 (${response.status})`)
  return value
}

function iso(value) {
  return value ? new Date(value).toLocaleString() : "—"
}

function options(root, values, selected = "", empty = "") {
  const rows = values.map(value => {
    const id = String(value.id || value)
    const name = String(value.name || value)
    return `<option value="${escape(id)}" ${id === selected ? "selected" : ""}>${escape(name)}</option>`
  })
  root.innerHTML = `${empty ? `<option value="">${escape(empty)}</option>` : ""}${rows.join("")}`
}

function tab(name) {
  state.view = name
  document.querySelectorAll("[data-tab]").forEach(item => item.classList.toggle("active", item.dataset.tab === name))
  document.querySelectorAll("[data-view]").forEach(item => {
    const match = item.dataset.view === name
    item.classList.toggle("active", match)
    item.classList.toggle("hidden", !match)
  })
}

function modelOptions(selected = "") {
  options(document.querySelector("#model"), state.models, selected, state.models.length ? "选择 CLI 返回的模型" : "没有可用模型")
}

function jobsForRound() {
  return state.jobs.filter(item => item.status === "succeeded")
}

async function cli() {
  const root = document.querySelector("#cli")
  try {
    const value = await request("/system/cli")
    root.classList.toggle("bad", !value.healthy)
    root.textContent = value.healthy
      ? `CLI 可用：${value.resolved}${value.version ? `\n${value.version}` : ""}`
      : `CLI 不可用：${value.error?.message || value.diagnostic || "未知错误"}`
  } catch (err) {
    root.classList.add("bad")
    root.textContent = `CLI 检查失败：${err.message}`
  }
}

async function models() {
  try {
    const value = await request("/cli/models")
    state.models = value.models
    modelOptions(document.querySelector("#model").value)
  } catch (err) {
    state.models = []
    modelOptions()
    say(`无法读取 CLI 模型列表：${err.message}。系统不会显示或使用伪造模型，也不能保存或执行无模型配置。`, "error")
  }
}

function projectOptions() {
  const select = document.querySelector("#project-id")
  const project = state.projects.find(item => item.id === select.value)
  const projectField = document.querySelector("#project")
  const promptField = document.querySelector("#prompt")
  const expectedField = document.querySelector("#expected")
  if (!project) {
    options(projectField, [], "", "请先准备项目")
    options(promptField, [], "", "请先准备项目")
    projectField.disabled = true
    promptField.disabled = true
    expectedField.value = ""
    return
  }
  const defaults = project.defaults || {}
  options(projectField, project.directories, defaults.project)
  options(promptField, project.files, defaults.prompt)
  expectedField.value = defaults.expected || ""
  projectField.disabled = false
  promptField.disabled = false
}

function render() {
  document.querySelector("#job-count").textContent = state.jobs.length
  document.querySelector("#evaluation-count").textContent = state.evaluations.length
  document.querySelector("#config-count").textContent = state.configs.length
  document.querySelector("#queue-configs").innerHTML = state.configs.length
    ? state.configs.map(item => `<label class="check"><input type="checkbox" data-queue-check="${escape(item.id)}" ${state.queue.has(item.id) ? "checked" : ""} /> ${escape(item.name)}</label>`).join("")
    : '<span class="hint">暂无配置</span>'
  const labeled = project => ({ id: project.id, name: `${project.source} · ${iso(project.created_at)}` })
  options(document.querySelector("#project-id"), state.projects.map(labeled), document.querySelector("#project-id").value, "选择已准备项目")
  projectOptions()
  const rounds = jobsForRound()
  const reference = document.querySelector("#round-reference")
  const candidate = document.querySelector("#round-candidate")
  options(reference, rounds, reference.value, "选择参考轮次")
  options(candidate, rounds, candidate.value, "选择候选轮次")
  document.querySelector("#configs").innerHTML = state.configs.length
    ? state.configs.map(item => `<div class="item"><label class="check" title="选择 ${escape(item.name)}"><input type="checkbox" data-check="${escape(item.id)}" ${state.checks.has(item.id) ? "checked" : ""} /></label><button data-config="${escape(item.id)}"><strong>${escape(item.name)}</strong><br><span class="meta">${escape(item.project)} · ${escape(item.model)}</span></button><button data-delete-config="${escape(item.id)}" class="secondary">删除</button></div>`).join("")
    : '<p class="hint">暂无配置。</p>'
  document.querySelector("#start-selected").disabled = state.checks.size === 0
  document.querySelector("#start-all").disabled = state.configs.length === 0
  document.querySelector("#jobs").innerHTML = state.jobs.length
    ? state.jobs.map(item => `<div class="item${item.id === state.job ? " selected" : ""}"><button data-job="${escape(item.id)}"><strong>${escape(item.name)}</strong> <span class="status ${escape(item.status)}">${escape(item.status)}</span><br><span class="meta">${iso(item.planned_at)} · ${escape(item.id)}</span></button></div>`).join("")
    : '<p class="hint">暂无任务。</p>'
  document.querySelector("#evaluations").innerHTML = state.evaluations.length
    ? state.evaluations.map(item => `<div class="item${item.id === state.evaluation ? " selected" : ""}"><button data-evaluation="${escape(item.id)}"><strong>${escape(item.name)}</strong> <span class="status ${escape(item.status)}">${escape(item.status)}</span><br><span class="meta">${escape(item.type)} · ${iso(item.created_at)}</span></button></div>`).join("")
    : '<p class="hint">暂无语义评测。</p>'
}

async function refresh() {
  const [value, projects] = await Promise.all([request("/state"), request("/projects")])
  state.configs = value.configs
  state.jobs = value.jobs
  state.evaluations = value.evaluations
  state.projects = projects
  state.checks = new Set([...state.checks].filter(id => state.configs.some(item => item.id === id)))
  state.queue = new Set([...state.queue].filter(id => state.configs.some(item => item.id === id)))
  render()
}

function clear() {
  document.querySelector("#config-id").value = ""
  document.querySelector("#config-form").reset()
  projectOptions()
  modelOptions()
}

function config(item) {
  document.querySelector("#config-id").value = item.id
  document.querySelector("#name").value = item.name
  document.querySelector("#project-id").value = item.project_id
  projectOptions()
  document.querySelector("#project").value = item.project
  document.querySelector("#prompt").value = item.prompt
  document.querySelector("#expected").value = item.expected
  document.querySelector("#readme").value = item.readme || ""
  document.querySelector("#skill").value = item.skill || ""
  modelOptions(item.model)
  document.querySelector("#approve").checked = item.approve
  document.querySelector("#strict").checked = item.strict
  tab("setup")
  window.scrollTo({ top: 0, behavior: "smooth" })
}

function local(value) {
  return value ? new Date(value).toISOString() : null
}

document.querySelectorAll("[data-tab]").forEach(button => button.addEventListener("click", () => tab(button.dataset.tab)))

document.querySelector("#project-id").addEventListener("change", projectOptions)

document.querySelector("#source").addEventListener("change", event => {
  const upload = event.target.value === "upload"
  const directory = event.target.value === "directory"
  document.querySelector("#source-archive").hidden = !upload
  const label = document.querySelector("#source-value")
  label.hidden = upload
  label.firstChild.textContent = directory ? "服务器目录 " : "Git URL "
})

document.querySelector("#prepare-form").addEventListener("submit", async event => {
  event.preventDefault()
  const form = new FormData(event.currentTarget)
  say("正在准备项目…")
  try {
    const value = await request("/projects/prepare", { method: "POST", body: form })
    await refresh()
    document.querySelector("#project-id").value = value.project.id
    projectOptions()
    document.querySelector("#prepared").textContent = `已准备：${value.project.source}\n目录：${value.project.directories.join(", ") || "无"}\n文件：${value.project.files.join(", ") || "无"}${value.project.issues?.length ? `\n提示：${value.project.issues.map(item => item.message).join(" ")}` : ""}`
    say("项目已准备。", "ok")
  } catch (err) {
    say(err.message, "error")
  }
})

document.querySelector("#config-form").addEventListener("submit", async event => {
  event.preventDefault()
  const id = document.querySelector("#config-id").value
  const model = document.querySelector("#model").value
  if (!model) {
    say("必须选择 TestAgent CLI 实际返回的模型。", "error")
    return
  }
  const payload = {
    project_id: document.querySelector("#project-id").value,
    name: document.querySelector("#name").value,
    project: document.querySelector("#project").value,
    prompt: document.querySelector("#prompt").value,
    expected: document.querySelector("#expected").value || null,
    readme: document.querySelector("#readme").value || null,
    skill: document.querySelector("#skill").value || null,
    model,
    strict: document.querySelector("#strict").checked,
    approve: document.querySelector("#approve").checked,
  }
  try {
    await request(`/configs${id ? `/${id}` : ""}`, { method: id ? "PATCH" : "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(payload) })
    await refresh()
    clear()
    say("配置已保存。", "ok")
  } catch (err) {
    say(err.message, "error")
  }
})

document.querySelector("#clear").addEventListener("click", clear)

async function launch(ids) {
  if (!ids.length) return
  const payload = {
    config_ids: ids,
    count: Number(document.querySelector("#count").value) || 1,
    start_at: local(document.querySelector("#start-at").value),
    deadline: local(document.querySelector("#deadline").value),
  }
  try {
    await request("/jobs", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(payload) })
    await refresh()
    tab("jobs")
    say(`已为 ${ids.length} 个配置创建跑批任务。`, "ok")
  } catch (err) {
    say(err.message, "error")
  }
}

document.querySelector("#start-selected").addEventListener("click", () => launch([...state.checks]))
document.querySelector("#start-all").addEventListener("click", () => launch(state.configs.map(item => item.id)))

document.querySelector("#queue-form").addEventListener("submit", async event => {
  event.preventDefault()
  const ids = [...state.queue]
  if (!ids.length) {
    say("请先勾选要执行的配置。", "error")
    return
  }
  const payload = {
    config_ids: ids,
    count: Number(document.querySelector("#count").value),
    start_at: local(document.querySelector("#start-at").value),
    deadline: local(document.querySelector("#deadline").value),
  }
  try {
    await request("/jobs", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(payload) })
    await refresh()
    say("任务已加入队列。", "ok")
  } catch (err) {
    say(err.message, "error")
  }
})

document.querySelector("#round-form").addEventListener("submit", async event => {
  event.preventDefault()
  const reference_job_id = document.querySelector("#round-reference").value
  const candidate_job_id = document.querySelector("#round-candidate").value
  if (!reference_job_id || !candidate_job_id) {
    say("请选择参考轮次和候选轮次。", "error")
    return
  }
  try {
    const value = await request("/evaluations/rounds", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ reference_job_id, candidate_job_id }) })
    await refresh()
    await showEvaluation(value.evaluation.id)
    say("已开始两轮语义比较。", "ok")
  } catch (err) {
    say(err.message, "error")
  }
})

document.addEventListener("click", async event => {
  const check = event.target.closest("[data-check]")
  if (check) {
    const id = check.dataset.check
    check.checked ? state.checks.add(id) : state.checks.delete(id)
    render()
    return
  }
  const queue = event.target.closest("[data-queue-check]")
  if (queue) {
    const id = queue.dataset.queueCheck
    queue.checked ? state.queue.add(id) : state.queue.delete(id)
    return
  }
  const target = event.target.closest("[data-config],[data-delete-config],[data-job],[data-evaluation],[data-action]")
  if (!target) return
  try {
    if (target.dataset.config) return config(state.configs.find(item => item.id === target.dataset.config))
    if (target.dataset.deleteConfig) {
      await request(`/configs/${target.dataset.deleteConfig}`, { method: "DELETE" })
      return refresh()
    }
    if (target.dataset.job) return showJob(target.dataset.job, true)
    if (target.dataset.evaluation) return showEvaluation(target.dataset.evaluation)
    await action(target.dataset.action, target.dataset.id)
  } catch (err) {
    say(err.message, "error")
  }
})

async function action(type, id) {
  if (type === "cancel-job") await request(`/jobs/${id}/cancel`, { method: "POST" })
  if (type === "retry-job") await request(`/jobs/${id}/retry`, { method: "POST" })
  if (type === "evaluate") await request(`/jobs/${id}/evaluations`, { method: "POST" })
  if (type === "cancel-evaluation") await request(`/evaluations/${id}/cancel`, { method: "POST" })
  await refresh()
  if (type.includes("job") || type === "evaluate") await showJob(id, true)
}

async function showJob(id, scroll = false) {
  const [item, logs, comparison, metrics] = await Promise.all([request(`/jobs/${id}`), request(`/jobs/${id}/logs`), request(`/jobs/${id}/comparison`), request(`/jobs/${id}/metrics`)])
  const detail = document.querySelector("#job-detail")
  if (state.job !== id) {
    state.job = id
    tab("jobs")
    detail.innerHTML = `<h2></h2><p class="job-status"></p><div class="actions"></div><h3>确定性对比</h3><pre class="job-comparison"></pre><h3>文件变更</h3><pre class="job-changes"></pre><h3>任务指标</h3><pre class="job-metrics"></pre><h3>CLI 输出</h3><pre class="job-output"></pre><div class="job-stderr"></div>`
  }
  const active = ["scheduled", "running", "stopping"].includes(item.status)
  const stored = state.jobs.find(job => job.id === id)
  if (!stored || stored.status !== item.status || stored.updated_at !== item.updated_at) {
    state.jobs = state.jobs.map(job => job.id === id ? item : job)
    render()
  }
  detail.querySelector("h2").textContent = item.name
  detail.querySelector(".job-status").innerHTML = `<span class="status ${escape(item.status)}">${escape(item.status)}</span> ${escape(item.error || "")}`
  detail.querySelector(".actions").innerHTML = `${active ? `<button data-action="cancel-job" data-id="${escape(id)}" class="stop">取消任务</button>` : `<button data-action="retry-job" data-id="${escape(id)}" class="secondary">重试</button>`}${comparison.comparison ? `<button data-action="evaluate" data-id="${escape(id)}">发起语义评测</button>` : ""}`
  detail.querySelector(".job-comparison").textContent = comparison.markdown || "尚未生成"
  detail.querySelector(".job-changes").textContent = comparison.changes || "尚未生成"
  detail.querySelector(".job-metrics").textContent = metrics.metrics ? metricsText(metrics.metrics) : "暂无指标数据"
  const output = detail.querySelector(".job-output")
  const pinned = output.scrollHeight - output.scrollTop - output.clientHeight < 40
  output.textContent = readable(logs.stdout) || "暂无输出"
  if (pinned) output.scrollTop = output.scrollHeight
  const stderr = logs.stderr || logs.runner_error || ""
  detail.querySelector(".job-stderr").innerHTML = stderr ? `<h3>CLI 错误输出</h3><pre>${escape(stderr)}</pre>` : ""
  if (scroll) detail.scrollIntoView({ behavior: "smooth", block: "start" })
}

function metricsText(value) {
  const num = item => Number(item || 0).toLocaleString()
  return [
    "# 任务执行指标",
    "",
    "## 基本信息",
    `- Session ID: ${value.sessionID || "—"}`,
    `- 模型: ${value.modelID || "—"}`,
    `- 提供商: ${value.providerID || "—"}`,
    `- 版本: ${value.version || "—"}`,
    `- 最后时间戳: ${value.last_timestamp || "—"}`,
    "",
    "## Token 使用统计",
    `- 总 Token 数: ${num(value.total_tokens)}`,
    `- 输入 Token: ${num(value.input_tokens)}`,
    `- 输出 Token: ${num(value.output_tokens)}`,
    `- 推理 Token: ${num(value.reasoning_tokens)}`,
    `- 缓存读取 Token: ${num(value.cache_read_tokens)}`,
    `- 缓存命中率: ${Number(value.cache_hit_rate || 0).toFixed(2)}%`,
    "",
    "## 请求统计",
    `- 用户提示数: ${num(value.user_prompts)}`,
    `- LLM 请求数: ${num(value.llm_requests)}`,
    `- 平均首 Token 时间: ${Number(value.llm_ttft_ms || 0).toFixed(2)} ms`,
    `- 上下文压缩次数: ${num(value.compacted)}`,
    "",
    "## 工具调用统计",
    `- 工具调用总数: ${num(value.tool_calls)}`,
    `- 工具执行失败: ${num(value.tool_fail_execution)}`,
    `- 工具参数错误: ${num(value.tool_fail_invalid_args)}`,
    `- 工具问询: ${num(value.tool_questions)}`,
    `- 工具任务: ${num(value.tool_tasks)}`,
    "",
    "## 其他",
    `- 事件总数: ${num(value.event_count)}`,
    "",
    "---",
    "",
    `**团队**: ${value.team || "N/A"} | **房间**: ${value.room || "N/A"} | **组**: ${value.group || "N/A"} | **用户**: ${value.user || "N/A"}`,
  ].join("\n")
}

function readable(events) {
  const parts = []
  for (const line of String(events || "").split("\n")) {
    if (!line.trim()) continue
    try {
      const item = JSON.parse(line)
      const part = item?.part
      if (item?.type === "text" && typeof part?.text === "string") parts.push(part.text)
      else if (item?.type === "tool_use" && typeof part?.tool === "string") parts.push(`[工具] ${part.tool}`)
    } catch {
      parts.push(line)
    }
  }
  return parts.join("\n")
}

async function showEvaluation(id) {
  const [item, logs] = await Promise.all([request(`/evaluations/${id}`), request(`/evaluations/${id}/logs`)])
  const detail = document.querySelector("#evaluation-detail")
  if (state.evaluation !== id) {
    state.evaluation = id
    tab("evaluations")
    detail.innerHTML = `<h2></h2><p class="eval-status"></p><div class="actions"></div><h3>Markdown 报告</h3><pre class="eval-report"></pre><h3>评测过程</h3><pre class="eval-output"></pre><div class="eval-stderr"></div>`
  }
  const active = ["preparing", "evaluating", "stopping"].includes(item.status)
  const stored = state.evaluations.find(value => value.id === id)
  if (!stored || stored.status !== item.status || stored.updated_at !== item.updated_at) {
    state.evaluations = state.evaluations.map(value => value.id === id ? item : value)
    render()
  }
  const report = detail.querySelector(".eval-report")
  detail.querySelector("h2").textContent = item.name
  detail.querySelector(".eval-status").innerHTML = `<span class="status ${escape(item.status)}">${escape(item.status)}</span> ${escape(item.error || "")}`
  detail.querySelector(".actions").innerHTML = active ? `<div class="actions"><button data-action="cancel-evaluation" data-id="${escape(id)}" class="stop">取消评测</button></div>` : ""
  if (active) {
    report.textContent = "尚未生成"
  } else if (report.dataset.rendered !== "1") {
    const value = await request(`/evaluations/${id}/report`)
    report.textContent = value.markdown || "尚未生成"
    report.dataset.rendered = "1"
  }
  const output = detail.querySelector(".eval-output")
  const pinned = output.scrollHeight - output.scrollTop - output.clientHeight < 40
  output.textContent = readable(logs.output) || (active ? "等待评测 Agent 输出…" : "")
  if (pinned) output.scrollTop = output.scrollHeight
  const stderr = logs.stderr || ""
  detail.querySelector(".eval-stderr").innerHTML = stderr ? `<h3>错误输出</h3><pre>${escape(stderr)}</pre>` : ""
}

Promise.all([cli(), models(), refresh()]).catch(err => say(err.message, "error"))
setInterval(async () => {
  try {
    if (state.view === "jobs" && state.job) {
      const job = state.jobs.find(item => item.id === state.job)
      if (["scheduled", "running", "stopping"].includes(job?.status)) await showJob(state.job)
    }
    if (state.view === "evaluations" && state.evaluation) {
      const item = state.evaluations.find(value => value.id === state.evaluation)
      if (["preparing", "evaluating", "stopping"].includes(item?.status)) await showEvaluation(state.evaluation)
    }
  } catch {}
}, 2000)
