from __future__ import annotations

import asyncio
import os
import shutil
import signal
import subprocess
import sys
from pathlib import Path
from typing import Any, List, Optional, Tuple

import psutil

from .settings import Settings
from .util import ConsoleError, stamp


LIMIT = 2_000_000
MODELS = 10_000
MODEL_LENGTH = 300

# Environment variables belonging to a parent testagent process. When the
# eval service runs inside a testagent-spawned shell, these leak into every
# CLI child and break its internal server authentication (401 on /session),
# so they must be stripped before spawning.
INHERITED = {
    "OPENCODE_SERVER_PASSWORD",
    "OPENCODE_SERVER_USERNAME",
    "OPENCODE_SERVER_URL",
    "OPENCODE_PID",
    "OPENCODE_PROCESS_ROLE",
    "OPENCODE_RUN_ID",
    "OPENCODE_SESSION_ID",
}


def child_env() -> dict[str, str]:
    return {key: value for key, value in os.environ.items() if key not in INHERITED}


def discovery_env() -> dict[str, str]:
    return {
        "OPENCODE_DISABLE_EXTERNAL_SKILLS": "true",
        "OPENCODE_DISABLE_PROJECT_CONFIG": "true",
    }


def model_list(value: str) -> list[str]:
    rows = list(dict.fromkeys(item.strip() for item in value.splitlines() if item.strip()))
    return [item for item in rows if "/" in item and not any(char.isspace() for char in item)]


class Cli:
    def __init__(self, settings: Settings):
        self.settings = settings

    def resolve(self) -> Path:
        value = self.settings.cli
        if value:
            path = Path(value).expanduser()
            if path.is_absolute() or path.parent != Path("."):
                target = path.resolve()
                if target.is_file():
                    return target
                raise ConsoleError(f"Configured TestAgent CLI does not exist: {target}", 503, "cli_not_found")
            found = shutil.which(value)
            if found:
                return Path(found).resolve()
            raise ConsoleError(f"Configured TestAgent CLI is not on PATH: {value}", 503, "cli_not_found")
        name = "testagent.exe" if os.name == "nt" else "testagent"
        found = shutil.which(name) or shutil.which("testagent")
        if found:
            return Path(found).resolve()
        raise ConsoleError("TestAgent CLI was not found. Set TESTAGENT_BIN to a native executable path.", 503, "cli_not_found")

    def status(self) -> dict[str, Any]:
        try:
            path = self.resolve()
            return {"available": True, "configured": self.settings.cli or None, "resolved": str(path), "platform": sys.platform}
        except ConsoleError as err:
            return {"available": False, "configured": self.settings.cli or None, "platform": sys.platform, "error": {"code": err.code, "message": str(err)}}

    async def models(self) -> dict[str, Any]:
        try:
            path = self.resolve()
            try:
                result = await self.run(
                    [str(path), "models"],
                    cwd=self.settings.cli_workdir,
                    timeout=self.settings.models_timeout,
                    env=discovery_env(),
                )
            except OSError as err:
                return {
                    "models": [],
                    "source": "error",
                    "checked_at": stamp(),
                    "cli": str(path),
                    "error": {"code": "cli_start_failed", "message": f"Unable to start TestAgent CLI: {err}"},
                }
        except ConsoleError as err:
            return {"models": [], "source": "error", "checked_at": stamp(), "error": {"code": err.code, "message": str(err)}}
        if result["timed_out"]:
            return {
                "models": [],
                "source": "error",
                "checked_at": stamp(),
                "cli": str(path),
                "error": {"code": "cli_timeout", "message": f"TestAgent CLI did not finish within {self.settings.models_timeout} seconds."},
            }
        if result["code"] != 0:
            detail = result["stderr"].strip() or result["stdout"].strip() or "The CLI returned no diagnostic output."
            return {
                "models": [],
                "source": "error",
                "checked_at": stamp(),
                "cli": str(path),
                "error": {"code": "cli_failed", "message": f"TestAgent CLI failed with exit code {result['code']}: {detail[-2000:]}"},
            }
        models = model_list(result["stdout"])
        if not models:
            return {
                "models": [],
                "source": "error",
                "checked_at": stamp(),
                "cli": str(path),
                "error": {"code": "models_empty", "message": "TestAgent CLI returned no available models."},
            }
        if len(models) > MODELS or any(len(item) > MODEL_LENGTH for item in models):
            return {
                "models": [],
                "source": "error",
                "checked_at": stamp(),
                "cli": str(path),
                "error": {"code": "models_invalid", "message": "TestAgent CLI returned an invalid or excessively large model list."},
            }
        return {"models": models, "source": "cli", "checked_at": stamp(), "cli": str(path)}

    async def probe(self) -> dict[str, Any]:
        status = self.status()
        if not status["available"]:
            return status
        try:
            result = await self.run(
                [status["resolved"], "--version"],
                cwd=self.settings.cli_workdir,
                timeout=self.settings.models_timeout,
                env=discovery_env(),
            )
        except OSError as err:
            status["healthy"] = False
            status["error"] = {"code": "cli_start_failed", "message": f"Unable to start TestAgent CLI: {err}"}
            return status
        status["checked_at"] = stamp()
        status["exit_code"] = result["code"]
        status["version"] = result["stdout"].strip()[-500:]
        status["diagnostic"] = result["stderr"].strip()[-2000:]
        status["healthy"] = result["code"] == 0 and not result["timed_out"]
        if result["timed_out"]:
            status["error"] = {"code": "cli_timeout", "message": "TestAgent CLI version check timed out."}
        elif result["code"] != 0:
            status["error"] = {"code": "cli_failed", "message": status["diagnostic"] or "TestAgent CLI version check failed."}
        return status

    async def run(
        self,
        command: List[str],
        cwd: Optional[Path],
        timeout: int,
        stdin: Optional[Path] = None,
        env: Optional[dict[str, str]] = None,
        stdout: Optional[Path] = None,
        stderr: Optional[Path] = None,
        cancelled: Optional[asyncio.Event] = None,
    ) -> dict[str, Any]:
        flags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
        merged = {**child_env(), **self.settings.cli_env, **(env or {})}
        kwargs: dict[str, Any] = {
            "cwd": str(cwd) if cwd else None,
            "env": merged,
            "stdin": asyncio.subprocess.PIPE,
            "stdout": asyncio.subprocess.PIPE,
            "stderr": asyncio.subprocess.PIPE,
        }
        if os.name == "nt":
            kwargs["creationflags"] = flags
        else:
            kwargs["start_new_session"] = True
        source = stdin.open("rb") if stdin else None
        kwargs["stdin"] = source if source else subprocess.DEVNULL
        try:
            process = await asyncio.create_subprocess_exec(*command, **kwargs)
        except BaseException:
            if source:
                source.close()
            raise
        if stdout:
            stdout.parent.mkdir(parents=True, exist_ok=True)
        if stderr:
            stderr.parent.mkdir(parents=True, exist_ok=True)

        async def copy(reader: Optional[asyncio.StreamReader], path: Optional[Path]) -> Tuple[bytes, bool]:
            chunks: List[bytes] = []
            total = 0
            truncated = False
            file = path.open("wb") if path else None
            try:
                while reader:
                    chunk = await reader.read(65536)
                    if not chunk:
                        break
                    if file:
                        file.write(chunk)
                    if total >= LIMIT:
                        truncated = True
                        continue
                    remain = LIMIT - total
                    chunks.append(chunk[:remain])
                    total += min(len(chunk), remain)
                    truncated = truncated or len(chunk) > remain
            finally:
                if file:
                    file.close()
            return b"".join(chunks), truncated

        stdout_task = asyncio.create_task(copy(process.stdout, stdout))
        stderr_task = asyncio.create_task(copy(process.stderr, stderr))
        writer = asyncio.create_task(process.wait())
        stopper = asyncio.create_task(cancelled.wait()) if cancelled else None
        timed_out = False
        stopped = False
        try:
            waiters = {writer}
            if stopper:
                waiters.add(stopper)
            done, _ = await asyncio.wait(waiters, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
            timed_out = not done
            stopped = stopper in done if stopper else False
            if timed_out or stopped:
                await self.terminate(process)
            try:
                await asyncio.wait_for(writer, timeout=10)
            except asyncio.TimeoutError:
                writer.cancel()
            try:
                output, errors = await asyncio.wait_for(asyncio.gather(stdout_task, stderr_task), timeout=10)
            except asyncio.TimeoutError:
                output = (b"", False)
                errors = (b"", False)
                for task in (stdout_task, stderr_task):
                    task.cancel()
        except BaseException:
            await self.terminate(process)
            await asyncio.gather(stdout_task, stderr_task, return_exceptions=True)
            raise
        finally:
            if stopper:
                stopper.cancel()
            if source:
                source.close()
        text = output[0].decode("utf-8", errors="replace")
        diagnostic = errors[0].decode("utf-8", errors="replace")
        return {
            "code": process.returncode,
            "stdout": text,
            "stderr": diagnostic,
            "stdout_truncated": output[1],
            "stderr_truncated": errors[1],
            "timed_out": timed_out,
            "cancelled": stopped,
        }

    async def terminate(self, process: asyncio.subprocess.Process) -> None:
        if process.returncode is not None:
            return
        try:
            if os.name == "nt":
                tree = psutil.Process(process.pid)
                for child in tree.children(recursive=True):
                    child.kill()
                tree.kill()
            else:
                os.killpg(process.pid, signal.SIGTERM)
        except (OSError, psutil.Error):
            pass
        try:
            await asyncio.wait_for(process.wait(), timeout=5)
            return
        except asyncio.TimeoutError:
            pass
        try:
            if os.name == "nt":
                process.kill()
            else:
                os.killpg(process.pid, signal.SIGKILL)
        except OSError:
            pass
        try:
            await asyncio.wait_for(process.wait(), timeout=10)
        except asyncio.TimeoutError:
            pass
