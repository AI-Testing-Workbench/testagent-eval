from __future__ import annotations

import asyncio
import json
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .cli import Cli
from . import artifacts
from .runner import paths, safe_copy, workspace
from .settings import Settings
from .store import Store
from .util import ConsoleError, run_in_thread, text_write


def report(events: Path) -> str:
    parts: list[str] = []
    if not events.is_file():
        return ""
    with events.open("r", encoding="utf-8", errors="replace") as file:
        for line in file:
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                continue
            part = item.get("part") if isinstance(item, dict) else None
            if isinstance(item, dict) and item.get("type") == "text" and isinstance(part, dict) and isinstance(part.get("text"), str):
                parts.append(part["text"])
    return "\n".join(parts).strip()


def evidence(source: Path, target: Path) -> Path:
    if source.is_dir():
        safe_copy(source, target)
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)
    return target


def command(binary: Path, root: Path, config: dict[str, Any]) -> list[str]:
    values = [str(binary), "run", "--format", "json", "--dir", str(root), "--agent", "build"]
    if config.get("model"):
        values.extend(["--model", config["model"]])
    return values


def environment(config: Path) -> dict[str, str]:
    return {
        "OPENCODE_DISABLE_EXTERNAL_SKILLS": "true",
        "OPENCODE_DISABLE_CLAUDE_CODE_PROMPT": "true",
        "OPENCODE_DISABLE_PROJECT_CONFIG": "true",
        "OPENCODE_CONFIG_DIR": str(config),
        "OPENCODE_CONFIG_CONTENT": '{"permission":{"read":"allow","skill":"allow","edit":"deny","bash":"deny","external_directory":"deny"}}',
    }


class Judge:
    def __init__(self, settings: Settings, store: Store, cli: Cli):
        self.settings = settings
        self.store = store
        self.cli = cli
        self.cancelled: dict[str, asyncio.Event] = {}
        self.gate = asyncio.Semaphore(settings.evaluations)

    def cancel(self, ident: str) -> bool:
        item = self.cancelled.get(ident)
        if not item:
            return False
        item.set()
        return True

    def check(self, signal: asyncio.Event, ident: str) -> None:
        if signal.is_set():
            raise ConsoleError("Semantic evaluation was cancelled.", 409, "evaluation_cancelled")

    async def task(self, evaluation: dict[str, Any]) -> None:
        async with self.gate:
            await self.execute(evaluation)

    async def execute(self, evaluation: dict[str, Any]) -> None:
        signal = asyncio.Event()
        self.cancelled[evaluation["id"]] = signal
        current = self.store.get("evaluations", evaluation["id"])
        if current and current.get("status") == "stopping":
            signal.set()
        try:
            if signal.is_set():
                self.store.patch("evaluations", evaluation["id"], {"status": "interrupted", "finished_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"), "error": "Semantic evaluation was cancelled before execution."})
                return
            candidate = self.store.get("jobs", evaluation["candidate_job_id"])
            if not candidate:
                raise ConsoleError("Candidate task was not found.", 404, "job_not_found")
            task_config = self.store.get("configs", candidate["config_id"])
            if not task_config:
                raise ConsoleError("Configuration was not found.", 404, "config_not_found")
            _, root, baseline, prompt, expected, readme, skill = paths(self.store, task_config)
            actual = workspace(self.settings, candidate)
            if evaluation["type"] == "round":
                reference = self.store.get("jobs", evaluation["reference_job_id"])
                if not reference:
                    raise ConsoleError("Reference task was not found.", 404, "job_not_found")
                expected = workspace(self.settings, reference)
            if not actual.is_dir():
                raise ConsoleError("Evaluation workspace is no longer available.", 404, "workspace_not_found")
            if expected and not expected.is_dir():
                raise ConsoleError("Evaluation workspace is no longer available.", 404, "workspace_not_found")
            output = self.settings.results / candidate["id"] / ("round-evaluations" if evaluation["type"] == "round" else "semantic-evaluations") / evaluation["id"]
            output.mkdir(parents=True, exist_ok=True)
            if evaluation["type"] == "round":
                await run_in_thread(
                    artifacts.compare,
                    root=root,
                    actual=actual,
                    expected=expected,
                    output=output,
                    prompt=prompt,
                    readme=readme,
                    skill=skill,
                    mode="round-to-round",
                )
            self.check(signal, evaluation["id"])
            judge = output / "judge"
            if judge.exists():
                await run_in_thread(shutil.rmtree, judge)
            profile = judge / ".eval-config"
            target = profile / "skills" / "artifact-evaluation" / "SKILL.md"
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(self.settings.skill, target)
            files = judge / "evidence"
            actual_copy = await run_in_thread(evidence, actual, files / "actual")
            self.check(signal, evaluation["id"])
            expected_copy = await run_in_thread(evidence, expected, files / "expected")
            self.check(signal, evaluation["id"])
            prompt_copy = await run_in_thread(evidence, prompt, files / "prompt.md")
            comparison_path = output / "comparison.json"
            if evaluation["type"] == "task":
                comparison_path = self.settings.results / candidate["id"] / "comparison" / "comparison.json"
            if not comparison_path.is_file():
                raise ConsoleError("Deterministic comparison report is unavailable.", 409, "comparison_missing")
            comparison_copy = await run_in_thread(evidence, comparison_path, files / "comparison.json")
            changes = self.settings.results / candidate["id"] / "changes.md"
            changes_copy = await run_in_thread(evidence, changes, files / "changes.md") if changes.is_file() else None
            readme_copy = await run_in_thread(evidence, readme, files / "README.md") if readme else None
            skill_copy = await run_in_thread(evidence, skill, files / "task-skill.md") if skill else None
            request = "\n".join(
                [
                    "Use the artifact-evaluation skill now.",
                    "Evaluate only from supplied evidence. Do not modify the evaluated artifacts; evidence copies are disposable.",
                    "Return only the required Chinese Markdown report. Do not return JSON, YAML, a code fence, or surrounding commentary.",
                    "",
                    f"Task root: {files}",
                    f"Task prompt: {prompt_copy}",
                    f"README: {readme_copy or 'not provided'}",
                    f"Resolved task Skill: {skill_copy or 'not provided'}",
                    f"Actual workspace: {actual_copy}",
                    f"Reference workspace: {expected_copy}",
                    f"Deterministic comparison report: {comparison_copy}",
                    f"Workspace changes report: {changes_copy or 'not provided'}",
                    f"Reference identifier: {evaluation.get('reference_job_id') or 'expected'}",
                    f"Candidate identifier: {candidate['id']}",
                ]
            )
            text_write(output / "judge-request.md", request + "\n")
            binary = self.cli.resolve()
            values = command(binary, judge, task_config)
            result = await self.cli.run(
                values,
                cwd=judge,
                timeout=self.settings.judge_timeout,
                stdin=output / "judge-request.md",
                env=environment(profile),
                stdout=output / "judge-events.jsonl",
                stderr=output / "judge-stderr.log",
                cancelled=signal,
            )
            markdown = report(output / "judge-events.jsonl")
            if result["cancelled"]:
                raise ConsoleError("Semantic evaluation was cancelled.", 409, "evaluation_cancelled")
            if result["timed_out"]:
                raise ConsoleError(f"Semantic evaluation timed out after {self.settings.judge_timeout} seconds.", 504, "evaluation_timeout")
            if result["code"] != 0:
                detail = result["stderr"].strip() or result["stdout"].strip()
                raise ConsoleError(f"Semantic evaluation CLI failed with exit code {result['code']}: {detail[-2000:]}", 502, "evaluation_cli_failed")
            if not markdown:
                raise ConsoleError("Semantic evaluator did not return a Markdown report.", 502, "evaluation_empty")
            text_write(output / "evaluation.md", markdown + "\n")
            self.store.patch(
                "evaluations",
                evaluation["id"],
                {"status": "succeeded", "finished_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"), "report": "evaluation.md", "output": str(output.relative_to(self.settings.results))},
            )
        except Exception as err:
            status = "interrupted" if isinstance(err, ConsoleError) and err.code == "evaluation_cancelled" else "failed"
            self.store.patch("evaluations", evaluation["id"], {"status": status, "finished_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"), "error": str(err)})
        finally:
            self.cancelled.pop(evaluation["id"], None)
