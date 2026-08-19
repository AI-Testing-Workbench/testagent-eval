from __future__ import annotations

import asyncio
import csv
import io
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from uuid import uuid4

# Python 3.7 Windows 兼容性修复: Windows 上只有 ProactorEventLoop 支持子进程,
# SelectorEventLoop 的 create_subprocess_exec 会抛出 NotImplementedError。
# 必须通过 `python -m eval_console.main` 启动, 使本策略在 uvicorn 创建事件循环前生效。
if sys.platform == 'win32' and sys.version_info < (3, 8):
    asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())

from fastapi import FastAPI, File, Form, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .cli import Cli
from .judge import Judge
from .projects import prepare
from .runner import Runner, date, metrics_data, paths, workspace
from .scheduler import EvaluationScheduler, Scheduler
from .settings import Settings, load
from .store import Store
from .util import ConsoleError, child, stamp, tail


class SaveConfig(BaseModel):
    project_id: str
    name: str = Field(min_length=1, max_length=160)
    project: str
    prompt: str
    expected: Optional[str] = None
    readme: Optional[str] = None
    skill: Optional[str] = None
    model: str = Field(min_length=1, max_length=300)
    approve: bool = False
    strict: bool = False


class Queue(BaseModel):
    config_ids: List[str] = Field(min_length=1, max_length=100)
    count: int = Field(default=1, ge=1, le=100)
    start_at: Optional[str] = None
    deadline: Optional[str] = None


class Round(BaseModel):
    reference_job_id: str
    candidate_job_id: str


def now() -> datetime:
    return datetime.now(timezone.utc)


def model_error(result: Dict[str, Any]) -> ConsoleError:
    error = result.get("error") or {}
    message = error.get("message") if isinstance(error, dict) else None
    return ConsoleError(
        f"Cannot continue until TestAgent CLI model discovery succeeds: {message or 'unknown CLI error'}",
        503,
        "models_unavailable",
    )


async def models_for(cli: Cli, configs: List[dict[str, Any]]) -> List[str]:
    probe = await cli.probe()
    if not probe.get("healthy"):
        error = probe.get("error") or {}
        message = error.get("message") if isinstance(error, dict) else None
        raise ConsoleError(
            f"Cannot continue until the TestAgent CLI is healthy: {message or probe.get('diagnostic') or 'unknown CLI error'}",
            503,
            "cli_unhealthy",
        )
    result = await cli.models()
    if result.get("source") != "cli":
        raise model_error(result)
    models = result["models"]
    for config in configs:
        model = config.get("model")
        if not model:
            raise ConsoleError(
                f"Configuration '{config['name']}' has no selected model. Choose a model returned by the TestAgent CLI before running it.",
                409,
                "model_required",
            )
        if model not in models:
            raise ConsoleError(
                f"Configuration '{config['name']}' selects '{model}', which is not in the current TestAgent CLI model list.",
                409,
                "model_unavailable",
            )
    return models


def api_error(err: ConsoleError) -> JSONResponse:
    return JSONResponse({"error": {"code": err.code, "message": str(err)}}, status_code=err.status)


def resource(root: Path, value: Optional[str]) -> Optional[str]:
    if not value:
        return None
    return str(child(root, value, "configured path").relative_to(root).as_posix())


def preferred(values: List[str], standard: str) -> Optional[str]:
    if standard in values:
        return standard
    return values[0] if values else None


def layout(item: Dict[str, Any]) -> Dict[str, Any]:
    directories = list(item["directories"])
    files = list(item["files"])
    project = preferred(directories, "project")
    prompt = preferred(files, "prompt.md")
    expected = "expected" if "expected" in directories else None
    issues = []
    if not project:
        issues.append({"code": "project_missing", "message": "The prepared project has no top-level directory to use as the agent workspace."})
    if not prompt:
        issues.append({"code": "prompt_missing", "message": "The prepared project has no top-level prompt file. Add a prompt file, then prepare the project again."})
    return {"defaults": {"project": project, "prompt": prompt, "expected": expected}, "issues": issues}


def config_view(item: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "id": item["id"],
        "name": item["name"],
        "project_id": item["project_id"],
        "project": item["project"],
        "prompt": item["prompt"],
        "expected": item["expected"],
        "readme": item.get("readme"),
        "skill": item.get("skill"),
        "model": item.get("model"),
        "approve": item["approve"],
        "strict": item["strict"],
        "created_at": item["created_at"],
        "updated_at": item.get("updated_at", item["created_at"]),
    }


def job_view(item: Dict[str, Any]) -> Dict[str, Any]:
    return {key: value for key, value in item.items() if key not in {"output"}}


def evaluation_view(item: Dict[str, Any]) -> Dict[str, Any]:
    return dict(item)


def get(app: FastAPI) -> Tuple[Settings, Store, Cli, Runner, Scheduler, Judge, EvaluationScheduler]:
    return (
        app.state.settings,
        app.state.store,
        app.state.cli,
        app.state.runner,
        app.state.scheduler,
        app.state.judge,
        app.state.evaluations,
    )


app = FastAPI(title="TestAgent Evaluation Console", version="2.0.0")


@app.on_event("startup")
async def startup():
    settings = load()
    settings.prepare()
    if not settings.skill.is_file():
        raise RuntimeError(f"Bundled artifact-evaluation skill is missing: {settings.skill}")
    store = Store(settings.database)
    store.init()
    cli = Cli(settings)
    runner = Runner(settings, store, cli)
    scheduler = Scheduler(store, runner, settings.jobs)
    judge = Judge(settings, store, cli)
    evaluations = EvaluationScheduler(store, judge)
    app.state.settings = settings
    app.state.store = store
    app.state.cli = cli
    app.state.runner = runner
    app.state.scheduler = scheduler
    app.state.judge = judge
    app.state.evaluations = evaluations
    await scheduler.start()
    await evaluations.start()


@app.on_event("shutdown")
async def shutdown():
    await app.state.evaluations.close()
    await app.state.scheduler.close()
STATIC = Path(__file__).parent / "static"
app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.exception_handler(ConsoleError)
async def handled(_: Request, err: ConsoleError) -> JSONResponse:
    return api_error(err)


@app.exception_handler(RequestValidationError)
async def invalid(_: Request, err: RequestValidationError) -> JSONResponse:
    return JSONResponse({"error": {"code": "invalid_request", "message": "Invalid request.", "details": err.errors()}}, status_code=422)


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(STATIC / "index.html")


@app.get("/api/v1/health")
async def health(request: Request) -> Dict[str, Any]:
    settings, _, cli, _, _, _, _ = get(request.app)
    return {"status": "healthy", "service": "testagent-eval-fastapi", "data_dir": str(settings.data), "cli": cli.status()}


@app.get("/api/v1/system/cli")
async def system_cli(request: Request) -> Dict[str, Any]:
    _, _, cli, _, _, _, _ = get(request.app)
    return await cli.probe()


@app.get("/api/v1/cli/models")
async def models(request: Request) -> JSONResponse:
    _, _, cli, _, _, _, _ = get(request.app)
    result = await cli.models()
    return JSONResponse(result, status_code=200 if result["source"] == "cli" else 503)


@app.get("/api/v1/state")
async def state(request: Request) -> Dict[str, Any]:
    _, store, _, _, _, _, _ = get(request.app)
    return {
        "configs": [config_view(item) for item in store.list("configs")],
        "jobs": [job_view(item) for item in store.list("jobs")],
        "evaluations": [evaluation_view(item) for item in store.list("evaluations")],
    }


@app.post("/api/v1/projects/prepare")
async def project_prepare(
    request: Request,
    source: str = Form(...),
    value: str = Form(""),
    archive: Optional[UploadFile] = File(None),
) -> Dict[str, Any]:
    settings, store, _, _, _, _, _ = get(request.app)
    item = await prepare(settings, source, value, archive)
    store.put("projects", item)
    return {"project": project_view(item)}


@app.post("/api/v1/imports/csv")
async def import_csv(
    request: Request,
    archive: UploadFile = File(...),
    column: str = Form(...),
    model: str = Form(...),
) -> Dict[str, Any]:
    settings, store, cli, _, _, _, _ = get(request.app)
    content = await archive.read()
    if len(content) > 10 * 1024 * 1024:
        raise ConsoleError("CSV exceeds the 10 MiB limit.", 413, "upload_too_large")
    try:
        rows = list(csv.DictReader(io.StringIO(content.decode("utf-8-sig"))))
    except UnicodeDecodeError as err:
        raise ConsoleError("CSV must be UTF-8 encoded.", 400, "invalid_csv") from err
    if not rows or column not in (rows[0] or {}):
        raise ConsoleError(f"CSV column not found: {column}", 400, "invalid_csv")
    urls = list(dict.fromkeys(row.get(column, "").strip() for row in rows if row.get(column, "").strip()))
    if not urls:
        raise ConsoleError("No Git URLs were found in the selected CSV column.", 400, "invalid_csv")
    value = model.strip()
    if not value:
        raise ConsoleError("Choose a model returned by the TestAgent CLI before importing configurations.", 422, "model_required")
    await models_for(cli, [{"name": "CSV import", "model": value}])
    configs, errors = [], []
    for url in urls:
        try:
            project = await prepare(settings, "git", url)
            store.put("projects", project)
            names = [item["name"] for item in store.list("configs")]
            label = Path(url.rstrip("/")).stem or "project"
            name = label
            index = 2
            while name in names:
                name = f"{label}-{index}"
                index += 1
            if "project" not in project["directories"] or "prompt.md" not in project["files"]:
                raise ConsoleError("Repository root must contain project/ and prompt.md.", 400, "invalid_project_layout")
            item = {
                "id": str(uuid4()),
                "name": name,
                "project_id": project["id"],
                "project": "project",
                "prompt": "prompt.md",
                "expected": "expected" if "expected" in project["directories"] else None,
                "readme": "README.md" if "README.md" in project["files"] else None,
                "skill": None,
                "model": value,
                "approve": False,
                "strict": False,
                "created_at": stamp(),
                "updated_at": stamp(),
            }
            store.put("configs", item)
            configs.append(config_view(item))
        except Exception as err:
            errors.append({"url": url, "error": str(err)})
    return {"configs": configs, "errors": errors}


def save(store: Store, payload: SaveConfig, existing: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    project = store.get("projects", payload.project_id)
    if not project:
        raise ConsoleError("Prepared project was not found.", 404, "project_not_found")
    root = Path(project["root"])
    if not root.is_dir():
        raise ConsoleError("Prepared project directory no longer exists.", 404, "project_not_found")
    project_path = resource(root, payload.project)
    prompt_path = resource(root, payload.prompt)
    expected_path = resource(root, payload.expected)
    readme_path = resource(root, payload.readme)
    skill_path = resource(root, payload.skill)
    if not child(root, project_path, "project").is_dir():
        raise ConsoleError("Project path must identify a directory inside the prepared project. Choose one of the directories returned by project preparation.", 422, "project_invalid")
    if not child(root, prompt_path, "prompt").is_file():
        raise ConsoleError("Prompt path must identify a file inside the prepared project. Choose one of the files returned by project preparation.", 422, "prompt_invalid")
    if payload.expected and not child(root, expected_path, "expected").is_dir():
        raise ConsoleError("Expected reference directory is missing or invalid. expected/ must contain the reference final artifacts when provided.", 422, "expected_missing")
    if readme_path and not child(root, readme_path, "readme").is_file():
        raise ConsoleError("readme must identify a file inside the prepared project.")
    if skill_path and not child(root, skill_path, "skill").is_file():
        raise ConsoleError("skill must identify a file inside the prepared project.")
    return {
        "id": existing["id"] if existing else str(uuid4()),
        "name": payload.name.strip(),
        "project_id": payload.project_id,
        "project": project_path,
        "prompt": prompt_path,
        "expected": expected_path,
        "readme": readme_path,
        "skill": skill_path,
        "model": payload.model.strip(),
        "approve": payload.approve,
        "strict": payload.strict,
        "created_at": existing["created_at"] if existing else stamp(),
        "updated_at": stamp(),
    }


def project_view(item: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "id": item["id"],
        "source": item["source"]["type"],
        "directories": item["directories"],
        "files": item["files"],
        "created_at": item["created_at"],
        **layout(item),
    }


@app.get("/api/v1/configs")
async def configs(request: Request) -> List[Dict[str, Any]]:
    _, store, _, _, _, _, _ = get(request.app)
    return [config_view(item) for item in store.list("configs")]


@app.get("/api/v1/projects")
async def projects(request: Request) -> List[Dict[str, Any]]:
    _, store, _, _, _, _, _ = get(request.app)
    return [project_view(item) for item in store.list("projects")]


@app.post("/api/v1/configs", status_code=201)
async def config_create(request: Request, payload: SaveConfig) -> Dict[str, Any]:
    _, store, cli, _, _, _, _ = get(request.app)
    await models_for(cli, [{"name": payload.name.strip(), "model": payload.model.strip()}])
    item = store.put("configs", save(store, payload))
    return config_view(item)


@app.get("/api/v1/configs/{ident}")
async def config_get(request: Request, ident: str) -> Dict[str, Any]:
    _, store, _, _, _, _, _ = get(request.app)
    item = store.get("configs", ident)
    if not item:
        raise ConsoleError("Configuration not found.", 404, "not_found")
    return config_view(item)


@app.patch("/api/v1/configs/{ident}")
async def config_update(request: Request, ident: str, payload: SaveConfig) -> Dict[str, Any]:
    _, store, cli, _, _, _, _ = get(request.app)
    old = store.get("configs", ident)
    if not old:
        raise ConsoleError("Configuration not found.", 404, "not_found")
    await models_for(cli, [{"name": payload.name.strip(), "model": payload.model.strip()}])
    return config_view(store.put("configs", save(store, payload, old)))


@app.delete("/api/v1/configs/{ident}")
async def config_delete(request: Request, ident: str) -> Dict[str, bool]:
    _, store, _, _, _, _, _ = get(request.app)
    if any(item["config_id"] == ident and item["status"] in {"scheduled", "running", "stopping"} for item in store.list("jobs")):
        raise ConsoleError("Cannot delete a configuration with active jobs.", 409, "config_active")
    if not store.delete("configs", ident):
        raise ConsoleError("Configuration not found.", 404, "not_found")
    return {"deleted": True}


@app.post("/api/v1/jobs", status_code=202)
async def jobs_create(request: Request, payload: Queue) -> Dict[str, Any]:
    _, store, cli, _, scheduler, _, _ = get(request.app)
    ids = list(dict.fromkeys(payload.config_ids))
    configs = [store.get("configs", ident) for ident in ids]
    if any(item is None for item in configs):
        raise ConsoleError("One or more configurations were not found.", 404, "not_found")
    values = [item for item in configs if item]
    await models_for(cli, values)
    planned = date(payload.start_at) or now()
    deadline = date(payload.deadline)
    if deadline and deadline <= planned:
        raise ConsoleError("deadline must be later than start_at")
    planned_jobs = []
    for config in configs:
        assert config
        for attempt in range(1, payload.count + 1):
            planned_jobs.append(
                {
                    "id": str(uuid4()),
                    "config_id": config["id"],
                    "name": config["name"] if payload.count == 1 else f"{config['name']} #{attempt}",
                    "status": "scheduled",
                    "planned_at": planned.isoformat().replace("+00:00", "Z"),
                    "deadline": deadline.isoformat().replace("+00:00", "Z") if deadline else None,
                    "attempt": attempt,
                    "created_at": stamp(),
                    "updated_at": stamp(),
                }
            )
    jobs = store.add_jobs(planned_jobs)
    scheduler.notify()
    return {"jobs": [job_view(item) for item in jobs]}


@app.get("/api/v1/jobs")
async def jobs(request: Request) -> List[Dict[str, Any]]:
    _, store, _, _, _, _, _ = get(request.app)
    return [job_view(item) for item in store.list("jobs")]


@app.get("/api/v1/jobs/{ident}")
async def job(request: Request, ident: str) -> Dict[str, Any]:
    _, store, _, _, _, _, _ = get(request.app)
    item = store.get("jobs", ident)
    if not item:
        raise ConsoleError("Job not found.", 404, "not_found")
    return job_view(item)


@app.post("/api/v1/jobs/{ident}/cancel", status_code=202)
async def job_cancel(request: Request, ident: str) -> Dict[str, Any]:
    _, store, _, runner, scheduler, _, _ = get(request.app)
    item = store.get("jobs", ident)
    if not item:
        raise ConsoleError("Job not found.", 404, "not_found")
    if item["status"] == "scheduled":
        item = store.patch("jobs", ident, {"status": "stopped", "finished_at": stamp(), "error": "Task was cancelled before execution."})
    elif item["status"] == "running":
        item = store.patch("jobs", ident, {"status": "stopping"})
        runner.cancel(ident)
    scheduler.notify()
    return job_view(item)


@app.post("/api/v1/jobs/{ident}/retry", status_code=202)
async def job_retry(request: Request, ident: str) -> Dict[str, Any]:
    _, store, cli, _, scheduler, _, _ = get(request.app)
    old = store.get("jobs", ident)
    if not old:
        raise ConsoleError("Job not found.", 404, "not_found")
    if old["status"] in {"scheduled", "running", "stopping"}:
        raise ConsoleError("Active jobs cannot be retried.", 409, "job_active")
    config = store.get("configs", old["config_id"])
    if not config:
        raise ConsoleError("Configuration no longer exists.", 404, "config_not_found")
    await models_for(cli, [config])
    item = store.put(
        "jobs",
        {
            "id": str(uuid4()),
            "config_id": old["config_id"],
            "name": f"{old['name']} (retry)",
            "status": "scheduled",
            "planned_at": stamp(),
            "deadline": None,
            "attempt": int(old["attempt"]) + 1,
            "created_at": stamp(),
            "updated_at": stamp(),
        },
    )
    scheduler.notify()
    return job_view(item)


def job_dir(settings: Settings, ident: str) -> Path:
    return settings.results / ident


@app.get("/api/v1/jobs/{ident}/logs")
async def job_logs(request: Request, ident: str) -> Dict[str, Any]:
    settings, store, _, _, _, _, _ = get(request.app)
    item = store.get("jobs", ident)
    if not item:
        raise ConsoleError("Job not found.", 404, "not_found")
    root = job_dir(settings, ident)
    return {"job": job_view(item), "stdout": tail(root / "events.jsonl"), "stderr": tail(root / "stderr.log"), "runner_error": tail(root / "runner-error.log")}


@app.get("/api/v1/jobs/{ident}/metrics")
async def job_metrics(request: Request, ident: str) -> Dict[str, Any]:
    settings, store, _, _, _, _, _ = get(request.app)
    item = store.get("jobs", ident)
    if not item:
        raise ConsoleError("Job not found.", 404, "not_found")
    metrics = item.get("metrics")
    if not metrics and item.get("summary"):
        summary = job_dir(settings, ident) / item["summary"]
        try:
            value = json.loads(summary.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            value = None
        raw = value.get("metrics") if isinstance(value, dict) else None
        metrics = metrics_data(raw) if isinstance(raw, dict) else None
        if metrics:
            item = store.patch("jobs", ident, {"metrics": metrics})
    return {"job": job_view(item), "metrics": metrics}


@app.get("/api/v1/jobs/{ident}/comparison")
async def job_comparison(request: Request, ident: str) -> Dict[str, Any]:
    settings, store, _, _, _, _, _ = get(request.app)
    if not store.get("jobs", ident):
        raise ConsoleError("Job not found.", 404, "not_found")
    root = job_dir(settings, ident)
    data = root / "comparison" / "comparison.json"
    return {
        "comparison": json.loads(data.read_text(encoding="utf-8")) if data.is_file() else None,
        "markdown": tail(root / "comparison" / "comparison.md"),
        "judge_context": tail(root / "comparison" / "judge-context.md"),
        "changes": tail(root / "changes.md"),
    }


@app.post("/api/v1/jobs/{ident}/evaluations", status_code=202)
async def evaluation_create(request: Request, ident: str) -> Dict[str, Any]:
    settings, store, cli, _, _, _, scheduler = get(request.app)
    job = store.get("jobs", ident)
    if not job:
        raise ConsoleError("Job not found.", 404, "not_found")
    if job["status"] != "succeeded":
        raise ConsoleError("Semantic evaluation is only available after a task succeeds.", 409, "job_not_succeeded")
    if not (settings.results / ident / "comparison" / "comparison.json").is_file():
        raise ConsoleError("Deterministic comparison is not available for this task.", 409, "comparison_missing")
    config = store.get("configs", job["config_id"])
    if not config:
        raise ConsoleError("Configuration no longer exists.", 404, "config_not_found")
    await models_for(cli, [config])
    item = store.put(
        "evaluations",
        {"id": str(uuid4()), "type": "task", "name": job["name"], "candidate_job_id": ident, "reference_job_id": None, "status": "preparing", "created_at": stamp(), "updated_at": stamp()},
    )
    scheduler.notify()
    return {"evaluation": evaluation_view(item)}


@app.post("/api/v1/evaluations/rounds", status_code=202)
async def evaluation_round(request: Request, payload: Round) -> Dict[str, Any]:
    _, store, cli, _, _, _, scheduler = get(request.app)
    if payload.reference_job_id == payload.candidate_job_id:
        raise ConsoleError("Choose two different jobs.")
    reference = store.get("jobs", payload.reference_job_id)
    candidate = store.get("jobs", payload.candidate_job_id)
    if not reference or not candidate:
        raise ConsoleError("Both jobs must exist.", 404, "not_found")
    if reference["status"] != "succeeded" or candidate["status"] != "succeeded":
        raise ConsoleError("Round comparisons require two successful tasks.", 409, "job_not_succeeded")
    if reference["config_id"] != candidate["config_id"]:
        raise ConsoleError("Round comparisons require jobs from the same configuration.", 409, "different_config")
    config = store.get("configs", candidate["config_id"])
    if not config:
        raise ConsoleError("Configuration no longer exists.", 404, "config_not_found")
    await models_for(cli, [config])
    if not workspace(request.app.state.settings, reference).is_dir() or not workspace(request.app.state.settings, candidate).is_dir():
        raise ConsoleError("Both jobs must have retained workspaces.", 409, "workspace_missing")
    item = store.put(
        "evaluations",
        {"id": str(uuid4()), "type": "round", "name": f"{reference['name']} vs {candidate['name']}", "candidate_job_id": candidate["id"], "reference_job_id": reference["id"], "status": "preparing", "created_at": stamp(), "updated_at": stamp()},
    )
    scheduler.notify()
    return {"evaluation": evaluation_view(item)}


@app.get("/api/v1/evaluations")
async def evaluations(request: Request) -> List[Dict[str, Any]]:
    _, store, _, _, _, _, _ = get(request.app)
    return [evaluation_view(item) for item in store.list("evaluations")]


@app.get("/api/v1/evaluations/{ident}")
async def evaluation(request: Request, ident: str) -> Dict[str, Any]:
    _, store, _, _, _, _, _ = get(request.app)
    item = store.get("evaluations", ident)
    if not item:
        raise ConsoleError("Evaluation not found.", 404, "not_found")
    return evaluation_view(item)


@app.post("/api/v1/evaluations/{ident}/cancel", status_code=202)
async def evaluation_cancel(request: Request, ident: str) -> Dict[str, Any]:
    _, store, _, _, _, judge, scheduler = get(request.app)
    item = store.get("evaluations", ident)
    if not item:
        raise ConsoleError("Evaluation not found.", 404, "not_found")
    if item["status"] == "preparing":
        item = store.patch("evaluations", ident, {"status": "interrupted", "finished_at": stamp(), "error": "Semantic evaluation was cancelled before execution."})
    elif item["status"] == "evaluating":
        item = store.patch("evaluations", ident, {"status": "stopping"})
        judge.cancel(ident)
    scheduler.notify()
    return evaluation_view(item)


def evaluation_dir(settings: Settings, item: Dict[str, Any]) -> Path:
    root = settings.results / item["candidate_job_id"]
    return root / ("round-evaluations" if item["type"] == "round" else "semantic-evaluations") / item["id"]


@app.get("/api/v1/evaluations/{ident}/logs")
async def evaluation_logs(request: Request, ident: str) -> Dict[str, Any]:
    settings, store, _, _, _, _, _ = get(request.app)
    item = store.get("evaluations", ident)
    if not item:
        raise ConsoleError("Evaluation not found.", 404, "not_found")
    root = evaluation_dir(settings, item)
    return {"evaluation": evaluation_view(item), "output": tail(root / "judge-events.jsonl"), "stderr": tail(root / "judge-stderr.log"), "request": tail(root / "judge-request.md")}


@app.get("/api/v1/evaluations/{ident}/report")
async def evaluation_report(request: Request, ident: str) -> Dict[str, Any]:
    settings, store, _, _, _, _, _ = get(request.app)
    item = store.get("evaluations", ident)
    if not item:
        raise ConsoleError("Evaluation not found.", 404, "not_found")
    return {"evaluation": evaluation_view(item), "markdown": tail(evaluation_dir(settings, item) / "evaluation.md", 2_000_000)}


if __name__ == "__main__":
    import uvicorn

    settings = load()
    uvicorn.run("eval_console.main:app", host=settings.host, port=settings.port, reload=False)
