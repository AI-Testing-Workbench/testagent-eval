from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv


APP = Path(__file__).resolve().parent.parent
load_dotenv(APP / ".env")


def path(value: str) -> Path:
    target = Path(value).expanduser()
    if not target.is_absolute():
        target = APP / target
    return target.resolve()


def integer(name: str, default: int, least: int = 1) -> int:
    raw = os.getenv(name, str(default)).strip()
    try:
        value = int(raw)
    except ValueError as err:
        raise ValueError(f"{name} must be an integer") from err
    if value < least:
        raise ValueError(f"{name} must be at least {least}")
    return value


def roots(value: str) -> tuple[Path, ...]:
    parts = [item.strip() for item in value.split(os.pathsep) if item.strip()]
    return tuple(path(item) for item in parts)


@dataclass(frozen=True)
class Settings:
    data: Path
    cli: str
    cli_env: dict[str, str]
    roots: tuple[Path, ...]
    jobs: int
    evaluations: int
    run_timeout: int
    judge_timeout: int
    models_timeout: int
    upload_limit: int
    zip_limit: int
    zip_members: int
    host: str
    port: int

    @property
    def database(self) -> Path:
        return self.data / "console.sqlite3"

    @property
    def projects(self) -> Path:
        return self.data / "projects"

    @property
    def uploads(self) -> Path:
        return self.data / "uploads"

    @property
    def results(self) -> Path:
        return self.data / "results"

    @property
    def logs(self) -> Path:
        return self.data / "logs"

    @property
    def cli_workdir(self) -> Path:
        return self.data / "cli-workdir"

    @property
    def skill(self) -> Path:
        return APP / "eval_console" / "skills" / "artifact-evaluation" / "SKILL.md"

    @property
    def metrics_script(self) -> Path:
        return APP / "eval_console" / "scripts" / "export_dashboard_csv.py"

    def prepare(self) -> None:
        for item in (self.data, self.projects, self.uploads, self.results, self.logs, self.cli_workdir):
            item.mkdir(parents=True, exist_ok=True)


def load() -> Settings:
    data = path(os.getenv("EVAL_DATA_DIR", "data"))
    return Settings(
        data=data,
        cli=os.getenv("TESTAGENT_BIN", "").strip(),
        cli_env={
            key: str(path(value))
            for key, value in {
                "XDG_CONFIG_HOME": os.getenv("EVAL_CLI_XDG_CONFIG_HOME", "").strip(),
                "XDG_DATA_HOME": os.getenv("EVAL_CLI_XDG_DATA_HOME", "").strip(),
                "XDG_CACHE_HOME": os.getenv("EVAL_CLI_XDG_CACHE_HOME", "").strip(),
                "XDG_STATE_HOME": os.getenv("EVAL_CLI_XDG_STATE_HOME", "").strip(),
            }.items()
            if value
        },
        roots=roots(os.getenv("EVAL_ALLOWED_SOURCE_ROOTS", "")),
        jobs=integer("EVAL_MAX_JOBS", 1),
        evaluations=integer("EVAL_MAX_EVALUATIONS", 1),
        run_timeout=integer("EVAL_RUN_TIMEOUT", 1800),
        judge_timeout=integer("EVAL_JUDGE_TIMEOUT", 600),
        models_timeout=integer("EVAL_MODELS_TIMEOUT", 20),
        upload_limit=integer("EVAL_UPLOAD_LIMIT", 1024 * 1024 * 1024),
        zip_limit=integer("EVAL_ZIP_LIMIT", 4 * 1024 * 1024 * 1024),
        zip_members=integer("EVAL_ZIP_MEMBERS", 100000),
        host=os.getenv("HOST", "127.0.0.1").strip() or "127.0.0.1",
        port=integer("PORT", 8000),
    )
