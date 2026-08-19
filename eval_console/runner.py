from __future__ import annotations

import asyncio
import json
import logging
import os
import shlex
import shutil
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional, Tuple

from . import artifacts
from .cli import Cli
from .settings import Settings
from .store import Store
from .util import ConsoleError, child, json_write, run_in_thread, stamp, text_write


log = logging.getLogger("uvicorn.error")


def date(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)


def seconds(value: Optional[str], fallback: int) -> int:
    deadline = date(value)
    if not deadline:
        return fallback
    return max(1, min(fallback, int((deadline - datetime.now(timezone.utc)).total_seconds())))


def safe_copy(source: Path, target: Path) -> None:
    if any(item.is_symlink() or (item.stat(follow_symlinks=False).st_file_attributes & 0x400 if os.name == "nt" else False) for item in source.rglob("*")):
        raise ConsoleError("Source project contains symbolic links, which are not supported for isolated workspaces.", 400, "symlink_source")
    shutil.copytree(source, target, copy_function=shutil.copy2)


def command(binary: Path, work: Path, config: dict[str, Any]) -> list[str]:
    values = [str(binary), "run", "--format", "json", "--dir", str(work)]
    if config.get("model"):
        values.extend(["--model", config["model"]])
    if config.get("approve"):
        values.append("--dangerously-skip-permissions")
    return values


def output(settings: Settings, job: dict[str, Any]) -> Path:
    return settings.results / job["id"]


def workspace(settings: Settings, job: dict[str, Any]) -> Path:
    return output(settings, job) / "workspace"


def paths(store: Store, config: dict[str, Any]) -> Tuple[dict[str, Any], Path, Path, Path, Path, Optional[Path], Optional[Path]]:
    project = store.get("projects", config["project_id"])
    if not project:
        raise ConsoleError("Prepared project is no longer available.", 404, "project_not_found")
    root = Path(project["root"])
    if not root.is_dir():
        raise ConsoleError("Prepared project directory no longer exists.", 404, "project_not_found")
    baseline = child(root, config["project"], "project")
    prompt = child(root, config["prompt"], "prompt")
    expected = child(root, config["expected"], "expected") if config.get("expected") else None
    readme = child(root, config["readme"], "readme") if config.get("readme") else None
    skill = child(root, config["skill"], "skill") if config.get("skill") else None
    if not baseline.is_dir():
        raise ConsoleError("Configured project directory no longer exists.", 404, "source_not_found")
    if not prompt.is_file():
        raise ConsoleError("Configured prompt file no longer exists.", 404, "source_not_found")
    if expected and not expected.is_dir():
        raise ConsoleError("Configured expected directory no longer exists.", 404, "source_not_found")
    if readme and not readme.is_file():
        raise ConsoleError("Configured README file no longer exists.", 404, "source_not_found")
    if skill and not skill.is_file():
        raise ConsoleError("Configured task Skill file no longer exists.", 404, "source_not_found")
    return project, root, baseline, prompt, expected, readme, skill


def events(path: Path) -> Tuple[int, Optional[str]]:
    total = 0
    session = None
    if not path.is_file():
        return total, session
    with path.open("r", encoding="utf-8", errors="replace") as file:
        for line in file:
            if not line.strip():
                continue
            total += 1
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(item, dict) and isinstance(item.get("sessionID"), str):
                session = item["sessionID"]
    return total, session


def day(value: datetime) -> str:
    return f"{value.year:04d}-{value.month:02d}-{value.day:02d}"


def collect(
    script: Path,
    session: Optional[str],
    output: Path,
    started: datetime,
    finished: datetime,
    cancelled: bool,
    timed_out: bool,
    delay: float = 15,
    retries: int = 3,
) -> dict[str, Any]:
    if not script.is_file() or not session or cancelled or timed_out:
        reason = "not configured" if not script.is_file() else "session ID not found" if not session else "evaluation cancelled" if cancelled else "evaluation timed out"
        log.info("Metrics exporter skipped: session=%s reason=%s script=%s", session, reason, script)
        return {"file": str(script), "sessionID": session, "skipped": reason}
    end = finished + timedelta(days=1)
    command = [sys.executable, str(script), "--json", "--session", session, "--start-time", day(started), "--end-time", day(end)]
    shell = " ".join(shlex.quote(item) for item in command)
    log.info("Metrics exporter started: session=%s script=%s output=%s command=%s", session, script, output, shell)
    attempts = max(1, retries + 1)
    if delay:
        log.info("Metrics exporter waiting for data: session=%s delay_seconds=%s", session, delay)
        time.sleep(delay)
    for attempt in range(1, attempts + 1):
        log.info("Metrics exporter calling: session=%s attempt=%s/%s", session, attempt, attempts)
        try:
            proc = subprocess.run(command, cwd=output, capture_output=True, text=True, timeout=120)
        except subprocess.TimeoutExpired as err:
            text_write(output / "metrics.stderr.log", f"Metrics exporter timed out: {err}\n")
            log.error("Metrics exporter timed out: session=%s attempt=%s/%s error=%s", session, attempt, attempts, err)
            metric = {"file": str(script), "command": command, "sessionID": session, "startTime": day(started), "endTime": day(end), "attempts": attempt, "maxAttempts": attempts, "exitCode": -1, "dataFilePath": None}
        except OSError as err:
            text_write(output / "metrics.stderr.log", f"Metrics exporter could not start: {err}\n")
            log.exception("Metrics exporter could not start: session=%s attempt=%s/%s script=%s", session, attempt, attempts, script)
            metric = {"file": str(script), "command": command, "sessionID": session, "startTime": day(started), "endTime": day(end), "attempts": attempt, "maxAttempts": attempts, "exitCode": -1, "dataFilePath": None}
        else:
            text_write(output / "metrics.stdout.log", proc.stdout)
            text_write(output / "metrics.stderr.log", proc.stderr)
            data = None
            if proc.returncode == 0:
                for line in reversed([line for line in proc.stdout.splitlines() if line.strip()]):
                    path = Path(line)
                    if not path.is_absolute():
                        path = output / path
                    try:
                        found = path.is_file()
                    except OSError:
                        found = False
                    if found:
                        data = str(path.resolve())
                        break
                safe = "".join(char if char.isalnum() or char in "-_" else "_" for char in session)
                path = output / "metrics" / f"dashboard-{safe}.json"
                if not data:
                    try:
                        value = json.loads(proc.stdout)
                    except json.JSONDecodeError:
                        value = None
                    rows = value.get("data") if isinstance(value, dict) else None
                    if isinstance(value, dict) and ((isinstance(rows, list) and rows) or (isinstance(rows, dict) and rows)):
                        json_write(path, value)
                        data = str(path.resolve())
                if not data and path.is_file():
                    data = str(path.resolve())
            metric = {
                "file": str(script),
                "command": command,
                "sessionID": session,
                "startTime": day(started),
                "endTime": day(end),
                "attempts": attempt,
                "maxAttempts": attempts,
                "exitCode": proc.returncode,
                "dataFilePath": data,
            }
            if proc.returncode:
                log.error("Metrics exporter failed: session=%s attempt=%s/%s exit_code=%s stderr=%s", session, attempt, attempts, proc.returncode, proc.stderr.strip() or "(empty)")
            elif data and metrics_data(metric):
                log.info("Metrics exporter completed: session=%s attempt=%s/%s exit_code=0 data_file=%s", session, attempt, attempts, data)
                return metric
            elif data:
                log.warning("Metrics exporter output is not usable yet: session=%s attempt=%s/%s data_file=%s", session, attempt, attempts, data)
            else:
                log.warning("Metrics exporter completed without an output path: session=%s attempt=%s/%s", session, attempt, attempts)
        if attempt == attempts:
            return metric
        log.info("Metrics exporter retrying: session=%s next_attempt=%s/%s delay_seconds=%s", session, attempt + 1, attempts, delay)
        if delay:
            time.sleep(delay)
    raise RuntimeError("Metrics exporter retry loop ended unexpectedly.")


def metrics_data(metric: dict[str, Any]) -> Optional[dict[str, Any]]:
    path = metric.get("dataFilePath")
    if not path or not Path(path).is_file():
        return None
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    rows = value.get("data") if isinstance(value, dict) else None
    row = rows[0] if isinstance(rows, list) and rows else rows if isinstance(rows, dict) else value if isinstance(value, dict) and "sessionID" in value else None
    if not isinstance(row, dict):
        return None
    fields = {
        "sessionID": str,
        "modelID": str,
        "providerID": str,
        "team": str,
        "room": str,
        "group": str,
        "user": str,
        "version": str,
        "last_timestamp": str,
        "total_tokens": float,
        "input_tokens": float,
        "output_tokens": float,
        "reasoning_tokens": float,
        "cache_read_tokens": float,
        "cache_hit_rate": float,
        "user_prompts": float,
        "llm_requests": float,
        "llm_ttft_ms": float,
        "compacted": float,
        "tool_calls": float,
        "tool_fail_execution": float,
        "tool_fail_invalid_args": float,
        "tool_questions": float,
        "tool_tasks": float,
        "event_count": int,
    }
    return {name: cast(row.get(name, ""), convert) for name, convert in fields.items()}


def cast(value: Any, convert: type) -> Any:
    try:
        return convert(value)
    except (TypeError, ValueError):
        return convert()


class Runner:
    def __init__(self, settings: Settings, store: Store, cli: Cli):
        self.settings = settings
        self.store = store
        self.cli = cli
        self.cancelled: dict[str, asyncio.Event] = {}

    def cancel(self, ident: str) -> bool:
        item = self.cancelled.get(ident)
        if not item:
            return False
        item.set()
        return True

    async def run(self, job: dict[str, Any]) -> None:
        signal = asyncio.Event()
        self.cancelled[job["id"]] = signal
        current = self.store.get("jobs", job["id"])
        if current and current.get("status") == "stopping":
            signal.set()
        started = datetime.now(timezone.utc)
        dir = output(self.settings, job)
        work = workspace(self.settings, job)
        try:
            if signal.is_set():
                self.store.patch("jobs", job["id"], {"status": "stopped", "finished_at": stamp(), "error": "Task was cancelled before execution."})
                return
            config = self.store.get("configs", job["config_id"])
            if not config:
                raise ConsoleError("Configuration no longer exists.", 404, "config_not_found")
            _, root, baseline, prompt, expected, readme, skill = paths(self.store, config)
            if date(job.get("deadline")) and date(job["deadline"]) <= datetime.now(timezone.utc):
                self.store.patch("jobs", job["id"], {"status": "stopped", "finished_at": stamp(), "error": "Job deadline elapsed before execution."})
                return
            if dir.exists():
                shutil.rmtree(dir)
            dir.mkdir(parents=True, exist_ok=True)
            await run_in_thread(safe_copy, baseline, work)
            if signal.is_set():
                self.store.patch("jobs", job["id"], {"status": "stopped", "finished_at": stamp(), "error": "Task was cancelled."})
                return
            before = await run_in_thread(artifacts.scan, work)
            binary = self.cli.resolve()
            values = command(binary, work, config)
            request = {
                "started_at": stamp(),
                "project": str(work),
                "prompt": str(prompt),
                "cli": str(binary),
                "command": values,
                "model": config.get("model"),
                "timeout_seconds": seconds(job.get("deadline"), self.settings.run_timeout),
                "approved": bool(config.get("approve")),
            }
            json_write(dir / "request.json", request)
            self.store.patch("jobs", job["id"], {"workspace": "workspace", "started_at": stamp()})
            result = await self.cli.run(
                values,
                cwd=work,
                timeout=request["timeout_seconds"],
                stdin=prompt,
                stdout=dir / "events.jsonl",
                stderr=dir / "stderr.log",
                cancelled=signal,
            )
            report = await run_in_thread(artifacts.changes, work, before)
            await run_in_thread(artifacts.save_changes, dir, report)
            comparison = None
            if expected:
                comparison = await run_in_thread(
                    artifacts.compare,
                    root,
                    work,
                    expected,
                    dir / "comparison",
                    prompt,
                    baseline,
                    readme,
                    skill,
                    bool(config.get("strict")),
                )
            total, session = events(dir / "events.jsonl")
            finished = datetime.now(timezone.utc)
            metric = await run_in_thread(collect, self.settings.metrics_script, session, dir, started, finished, bool(result["cancelled"]), bool(result["timed_out"]))
            metrics = await run_in_thread(metrics_data, metric)
            state = "succeeded"
            error = None
            if result["cancelled"]:
                state = "stopped"
                error = "Task was cancelled."
            elif result["timed_out"]:
                state = "failed"
                error = f"Task timed out after {request['timeout_seconds']} seconds."
            elif result["code"] != 0:
                state = "failed"
                error = f"TestAgent CLI exited with code {result['code']}."
            summary = {
                **request,
                "finished_at": stamp(),
                "duration_ms": int((finished - started).total_seconds() * 1000),
                "exit_code": result["code"],
                "timed_out": result["timed_out"],
                "cancelled": result["cancelled"],
                "event_lines": total,
                "session_id": session,
                "changes": {"data_file_path": "changes.json", "markdown_file_path": "changes.md", "summary": report["summary"]},
                "metrics": metric,
            }
            json_write(dir / "summary.json", summary)
            self.store.patch(
                "jobs",
                job["id"],
                {
                    "status": state,
                    "finished_at": stamp(),
                    "exit_code": result["code"],
                    "error": error,
                    "summary": "summary.json",
                    "metrics": metrics,
                    "comparison": {"report": "comparison/comparison.json", "markdown": "comparison/comparison.md", "verdict": comparison["verdict"]} if comparison else None,
                },
            )
        except Exception as err:
            finished = datetime.now(timezone.utc)
            text_write(dir / "runner-error.log", f"{type(err).__name__}: {err}\n")
            json_write(
                dir / "summary.json",
                {
                    "started_at": started.isoformat(),
                    "finished_at": finished.isoformat(),
                    "duration_ms": int((finished - started).total_seconds() * 1000),
                    "error": str(err),
                },
            )
            self.store.patch("jobs", job["id"], {"status": "failed", "finished_at": stamp(), "error": str(err), "summary": "summary.json"})
        finally:
            self.cancelled.pop(job["id"], None)
