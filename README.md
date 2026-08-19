# TestAgent Evaluation Console（FastAPI）

这是评测控制台的独立 Python 实现。服务端只需要 Python 和原生
TestAgent CLI；**不需要安装 Node.js、Bun、npm 或 pnpm**。前端静态文件由
FastAPI 一并提供。

原生 CLI 仍是执行 Agent 与读取可用模型的唯一来源。因此 Python 服务可以脱离
Bun 运行，但不能在没有可工作的 TestAgent 可执行文件、配置目录或认证信息时
伪造执行结果。

## 前提条件

- Python 3.7.9 或更高版本。为兼容 3.7.9，依赖已固定为较旧版本；3.12+ 环境建议根据实际依赖支持情况调整版本。
- 与服务器操作系统、CPU 架构匹配的 TestAgent 原生可执行文件：
  - Windows：`testagent.exe`
  - Linux（glibc）：`testagent`
  - Alpine Linux：必须使用 musl 构建版本。
- 运行服务的账户必须能启动 CLI，并拥有持久、可写的 TestAgent 配置与认证。
  若使用 Git 项目导入，还需要安装 `git`。
- 发布包中必须带有官方的
  `eval_console/skills/artifact-evaluation/SKILL.md`。服务启动时会检查它，缺失时
  会拒绝启动，不能用简化规则替代。

`TESTAGENT_BIN` 应指向上述原生二进制，而不是依赖本机 Bun/Node 的开发脚本。
请先使用同一服务账户在命令行验证：

```text
<TESTAGENT_BIN> --version
<TESTAGENT_BIN> models
```

## Windows 快速启动

在 `packages/testagent-eval-fastapi` 目录执行：

```powershell
py -3.7 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
Copy-Item .env.example .env
```

编辑 `.env`，至少设置实际的 CLI 路径和持久数据目录：

```dotenv
TESTAGENT_BIN=C:\tools\testagent.exe
EVAL_DATA_DIR=D:\testagent-eval-data
EVAL_ALLOWED_SOURCE_ROOTS=D:\evaluation-cases;E:\shared-cases
```

然后启动一个进程、一个 worker（Windows 上必须使用模块入口启动，以便在 uvicorn
创建事件循环前设置 ProactorEventLoop 策略——否则 Python 3.7 默认的
SelectorEventLoop 不支持启动 CLI 子进程）：

```powershell
python -m eval_console.main
```

访问 `http://127.0.0.1:8000/`（由 `.env` 中的 `HOST`/`PORT` 控制）。生产环境建议只绑定回环地址，并由经过认证的反向
代理提供 HTTPS 访问。

## Linux 快速启动

```bash
cd packages/testagent-eval-fastapi
python3.7 -m venv .venv
. .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
cp .env.example .env
```

编辑 `.env`：

```dotenv
TESTAGENT_BIN=/opt/testagent/bin/testagent
EVAL_DATA_DIR=/var/lib/testagent-eval
EVAL_ALLOWED_SOURCE_ROOTS=/srv/evaluation-cases:/srv/shared-cases
```

```bash
python -m uvicorn eval_console.main:app --host 127.0.0.1 --port 8000 --workers 1
```

Linux 使用 `:` 分隔 `EVAL_ALLOWED_SOURCE_ROOTS`，Windows 使用 `;`；这是各平台的
路径分隔符。目录源只能位于这些显式允许的根目录内。留空会禁用目录源导入。

## CLI 配置、模型与故障处理

服务会继承启动账户的环境。一般应让 CLI 使用该账户已有的配置目录；如果服务账户
无法使用默认目录，可在 `.env` 中设置下列持久路径：

```dotenv
EVAL_CLI_XDG_CONFIG_HOME=/var/lib/testagent-config
EVAL_CLI_XDG_DATA_HOME=/var/lib/testagent-data
EVAL_CLI_XDG_CACHE_HOME=/var/cache/testagent
EVAL_CLI_XDG_STATE_HOME=/var/lib/testagent-state
```

Windows 同样可以设置这些变量，但路径必须对服务账户可写。不要使用临时目录：认证和
CLI 身份必须跨重启保留。改变 XDG 路径不会自动迁移凭据，需在新位置以服务账户完成
相应的 CLI 配置/登录。

启动后可检查 CLI：

```bash
curl http://127.0.0.1:8000/api/v1/system/cli
curl http://127.0.0.1:8000/api/v1/cli/models
```

模型接口只接受 `testagent models` 的真实标准输出。失败、超时或没有输出时，它返回
HTTP `503` 和如下结构，而不是内置或默认模型列表：

```json
{
  "models": [],
  "source": "error",
  "error": {
    "code": "cli_failed",
    "message": "TestAgent CLI failed with exit code …"
  }
}
```

此时应停止为该环境配置或执行评测，先修复返回的 CLI 诊断。配置必须选择该接口返回的
一个真实模型；系统不再支持“CLI 默认模型”的隐式运行方式。常见原因包括二进制不匹配、
配置目录不可写、服务账户没有认证、网络/Provider 不可用，或 CLI 自身无法取得模型。
服务不会以猜测的模型、模拟指标或模拟语义评测结果继续运行。CLI 健康检查失败时，任务
入队 API 也会拒绝创建新任务。

当前开发机已经实测到原生 CLI 的外部前置问题：默认配置目录
`C:\Users\John\.config\testagent` 初始化时报 `EEXIST`。这不是 FastAPI 可修复的
问题；部署时请以运行服务的账户修复该目录，或设置上述四个持久 `EVAL_CLI_XDG_*`
路径并在新路径完成 CLI 配置/认证。直到 `/api/v1/cli/models` 返回 HTTP 200 和真实
模型列表前，控制台会停止配置、跑批和语义评测。

## 功能范围

- Git、受限服务端目录与安全 ZIP 导入；项目配置会验证 `project/`、提示词、README 与任务 Skill 均位于案例根目录内。`expected/` 参考产物目录可选：存在时执行确定性产物对比，缺失时任务只保留文件变更报告。
- 单轮或多轮独立 workspace 跑批，保留 JSONL 事件、错误日志、任务摘要、无 Git 变更报告和确定性产物对比。任务结束后会调用捆绑的 `export_dashboard_csv.py` 导出本轮指标（Token 用量、请求与工具统计），展示在任务详情中。
- 单任务语义评测与同一配置的 A/B 两轮语义比较；报告由内置 `artifact-evaluation` Skill 要求为中文 Markdown。
- CSV Git URL 导入 API：`POST /api/v1/imports/csv`，表单字段为 `archive`、`column` 与已验证的 `model`。
- 指标导出不会模拟旧版 mock exporter；摘要会明确写入 `not_configured`，直到部署方接入真实指标采集器。

语义 Judge 在一次性证据副本中执行，默认禁用 edit、bash、外部目录、项目配置和外部 Skill。
这不是操作系统级安全沙箱：生产环境仍应使用低权限服务账户，并通过容器或文件 ACL 限制其可访问目录。

## 运行与部署约束

`EVAL_DATA_DIR` 包含 SQLite 数据库、导入项目、workspace、事件日志、差异和评测
报告，应放在持久磁盘且仅授予服务账户访问权限。不要将它放进待评测项目或临时目录。

此版本在 Web 进程中运行调度器，必须使用**单个 Uvicorn worker**：

```text
--workers 1
```

不要对同一个 `EVAL_DATA_DIR` 启动多个 Uvicorn worker、多个服务实例，或在生产环境
使用 `--reload`。要进行高可用或横向扩展，需要先把调度器拆分为独立且协调的 worker，
当前版本不支持这种部署方式。

一个最小的 systemd 示例：

```ini
[Unit]
Description=TestAgent Evaluation Console
After=network-online.target

[Service]
Type=simple
User=testagent
WorkingDirectory=/opt/testagent-eval-fastapi
ExecStart=/opt/testagent-eval-fastapi/.venv/bin/python -m uvicorn eval_console.main:app --host 127.0.0.1 --port 8000 --workers 1
Restart=on-failure
Environment=PYTHONUNBUFFERED=1

[Install]
WantedBy=multi-user.target
```

将 `.env` 放在 `WorkingDirectory`（即本目录）并确保 `User` 对 `EVAL_DATA_DIR`、CLI
配置目录及 `TESTAGENT_BIN` 有访问权限。Windows 服务同理：服务身份必须与已经验证
CLI 的身份一致，或拥有其单独、持久的 CLI 配置目录。

## 验证与测试

单元测试不调用真实 TestAgent CLI，也不会要求 Bun/Node：

```bash
python -m unittest discover -s tests -v
python -m compileall eval_console tests
```

测试覆盖路径校验、SQLite 状态恢复、模型接口的“失败即空列表”契约，以及确定性产物
比较。部署验收还应由运维人员使用服务账户实际验证 `/api/v1/system/cli` 和
`/api/v1/cli/models`，这是唯一能证明该机器可执行真实评测的检查。
