import asyncio
import logging
import os
import sys
import zipfile
from datetime import datetime, timezone
from pathlib import Path

from eval_console import artifacts
from eval_console.cli import Cli
from eval_console.projects import extract
from eval_console.runner import collect
from eval_console.settings import Settings
from eval_console.store import Store
from eval_console.util import ConsoleError


def settings(root: Path, cli: str = "") -> Settings:
    return Settings(
        data=root,
        cli=cli,
        cli_env={},
        roots=(root,),
        jobs=1,
        evaluations=1,
        run_timeout=30,
        judge_timeout=30,
        models_timeout=5,
        upload_limit=1024 * 1024,
        zip_limit=1024 * 1024,
        zip_members=100,
        host="127.0.0.1",
        port=8000,
    )


def test_compare_and_workspace_changes(tmp_path: Path):
    root = tmp_path / "case"
    baseline = root / "project"
    actual = tmp_path / "actual"
    expected = root / "expected"
    baseline.mkdir(parents=True)
    actual.mkdir()
    expected.mkdir(parents=True)
    (baseline / "a.txt").write_text("before\n")
    (actual / "a.txt").write_text("after\n")
    (actual / "new.txt").write_text("new\n")
    (expected / "a.txt").write_text("after\n")
    (root / "prompt.md").write_text("do work")

    report = artifacts.compare(root, actual, expected, tmp_path / "comparison", root / "prompt.md", baseline=baseline)

    assert report["verdict"] == "pass"
    assert report["workspace"]["added"] == ["new.txt"]
    assert (tmp_path / "comparison" / "judge-context.md").is_file()


def test_store_claim_is_atomic(tmp_path: Path):
    store = Store(tmp_path / "console.sqlite3")
    store.init()
    store.put("jobs", {"id": "one", "status": "scheduled", "planned_at": "2000-01-01T00:00:00Z", "created_at": "2000-01-01T00:00:00Z"})

    first = store.claim("2026-01-01T00:00:00Z")
    second = store.claim("2026-01-01T00:00:00Z")

    assert first and first["id"] == "one"
    assert second is None


def test_zip_rejects_path_escape(tmp_path: Path):
    archive = tmp_path / "unsafe.zip"
    with zipfile.ZipFile(archive, "w") as file:
        file.writestr("../escape.txt", "bad")

    try:
        extract(archive, tmp_path / "out", settings(tmp_path))
    except ConsoleError as err:
        assert err.code == "unsafe_zip"
    else:
        raise AssertionError("unsafe archive was accepted")


def test_zip_bad_archive_has_a_console_error(tmp_path: Path):
    archive = tmp_path / "invalid.zip"
    archive.write_text("not a zip", encoding="utf-8")

    try:
        extract(archive, tmp_path / "out", settings(tmp_path))
    except ConsoleError as err:
        assert err.code == "invalid_zip"
    else:
        raise AssertionError("invalid archive was accepted")


def test_models_never_fall_back_to_fake_values(tmp_path: Path):
    script = tmp_path / ("fake.cmd" if os.name == "nt" else "fake")
    if os.name == "nt":
        script.write_text("@echo off\necho CLI failed 1>&2\nexit /b 2\n")
    else:
        script.write_text("#!/bin/sh\necho 'CLI failed' >&2\nexit 2\n")
        script.chmod(0o755)

    result = asyncio.run(Cli(settings(tmp_path, str(script))).models())

    assert result["models"] == []
    assert result["source"] == "error"


def test_metrics_exporter_logs_invocation_outcome_and_skip(tmp_path: Path, caplog):
    output = tmp_path / "result"
    output.mkdir()
    script = tmp_path / "export.py"
    script.write_text(
        "from pathlib import Path\n"
        "file = Path.cwd() / 'metrics.json'\n"
        "file.write_text('{\"data\": [{\"sessionID\": \"ses_ok\"}]}', encoding='utf-8')\n"
        "print(file.resolve())\n",
        encoding="utf-8",
    )
    now = datetime.now(timezone.utc)

    with caplog.at_level(logging.INFO, logger="uvicorn.error"):
        done = collect(script, "ses_ok", output, now, now, False, False, delay=0, retries=0)
        skipped = collect(script, None, output, now, now, False, False)
        script.write_text("import sys\nprint('export failed', file=sys.stderr)\nsys.exit(2)\n", encoding="utf-8")
        failed = collect(script, "ses_failed", output, now, now, False, False, delay=0, retries=0)
        retry = tmp_path / "retry"
        retry.mkdir()
        script.write_text(
            "from pathlib import Path\n"
            "state = Path.cwd() / 'count'\n"
            "count = int(state.read_text()) + 1 if state.exists() else 1\n"
            "state.write_text(str(count), encoding='utf-8')\n"
            "if count > 1:\n"
            "    file = Path.cwd() / 'metrics' / 'dashboard-ses_retry.json'\n"
            "    file.parent.mkdir()\n"
            "    file.write_text('{\"data\": [{\"sessionID\": \"ses_retry\"}]}', encoding='utf-8')\n",
            encoding="utf-8",
        )
        retried = collect(script, "ses_retry", retry, now, now, False, False, delay=0, retries=1)

    assert done["exitCode"] == 0
    assert done["dataFilePath"] == str((output / "metrics.json").resolve())
    assert skipped["skipped"] == "session ID not found"
    assert failed["exitCode"] == 2
    assert retried["attempts"] == 2
    assert retried["dataFilePath"] == str((retry / "metrics" / "dashboard-ses_retry.json").resolve())
    assert "Metrics exporter started: session=ses_ok" in caplog.text
    assert "Metrics exporter completed: session=ses_ok attempt=1/1 exit_code=0" in caplog.text
    assert "Metrics exporter skipped: session=None reason=session ID not found" in caplog.text
    assert "Metrics exporter failed: session=ses_failed attempt=1/1 exit_code=2 stderr=export failed" in caplog.text
    assert "Metrics exporter retrying: session=ses_retry next_attempt=2/2 delay_seconds=0" in caplog.text
