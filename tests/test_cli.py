from __future__ import annotations

import asyncio
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from eval_console.cli import Cli, child_env, model_list
from eval_console.settings import Settings


def settings(root: Path, cli: str = "") -> Settings:
    return Settings(
        data=root,
        cli=cli,
        cli_env={},
        roots=(),
        jobs=1,
        evaluations=1,
        run_timeout=60,
        judge_timeout=60,
        models_timeout=1,
        upload_limit=1024,
        zip_limit=1024,
        zip_members=10,
        host="127.0.0.1",
        port=8000,
    )


class ResultCli(Cli):
    def __init__(self, value: Settings, result: dict[str, object]):
        super().__init__(value)
        self.result = result

    def resolve(self) -> Path:
        return Path("testagent-fixture")

    async def run(self, *args: object, **kwargs: object) -> dict[str, object]:
        return self.result


class CliModelTests(unittest.TestCase):
    def test_missing_binary_returns_empty_models_with_diagnostic(self) -> None:
        with tempfile.TemporaryDirectory() as value:
            config = settings(Path(value), str(Path(value) / "missing-testagent"))
            config.prepare()

            result = asyncio.run(Cli(config).models())

            self.assertEqual(result["models"], [])
            self.assertEqual(result["source"], "error")
            self.assertEqual(result["error"]["code"], "cli_not_found")

    def test_cli_failure_never_falls_back_to_default_models(self) -> None:
        with tempfile.TemporaryDirectory() as value:
            config = settings(Path(value))
            config.prepare()
            cli = ResultCli(
                config,
                {"timed_out": False, "code": 9, "stdout": "provider/guessed", "stderr": "authentication failed"},
            )

            result = asyncio.run(cli.models())

            self.assertEqual(result["models"], [])
            self.assertEqual(result["source"], "error")
            self.assertEqual(result["error"]["code"], "cli_failed")
            self.assertIn("authentication failed", result["error"]["message"])

    def test_empty_cli_output_is_an_error_not_a_default_list(self) -> None:
        with tempfile.TemporaryDirectory() as value:
            config = settings(Path(value))
            config.prepare()
            cli = ResultCli(config, {"timed_out": False, "code": 0, "stdout": "\n", "stderr": ""})

            result = asyncio.run(cli.models())

            self.assertEqual(result["models"], [])
            self.assertEqual(result["error"]["code"], "models_empty")

    def test_success_uses_only_cli_output(self) -> None:
        with tempfile.TemporaryDirectory() as value:
            config = settings(Path(value))
            config.prepare()
            cli = ResultCli(config, {"timed_out": False, "code": 0, "stdout": "openai/gpt-a\ncustom/model-b\n", "stderr": ""})

            result = asyncio.run(cli.models())

            self.assertEqual(result["source"], "cli")
            self.assertEqual(result["models"], ["openai/gpt-a", "custom/model-b"])

    def test_model_list_ignores_cli_logs_and_duplicates(self) -> None:
        models = model_list("INFO starting\nopenai/gpt-a\ncustom/model-b\nopenai/gpt-a\n")

        self.assertEqual(models, ["openai/gpt-a", "custom/model-b"])

    def test_child_env_strips_inherited_testagent_session_vars(self) -> None:
        import os

        os.environ["OPENCODE_SERVER_PASSWORD"] = "secret"
        os.environ["OPENCODE_PID"] = "1234"
        os.environ["OPENCODE_PROCESS_ROLE"] = "main"
        os.environ["KEEP_ME"] = "value"
        try:
            env = child_env()
        finally:
            os.environ.pop("OPENCODE_SERVER_PASSWORD", None)
            os.environ.pop("OPENCODE_PID", None)
            os.environ.pop("OPENCODE_PROCESS_ROLE", None)
            os.environ.pop("KEEP_ME", None)

        self.assertNotIn("OPENCODE_SERVER_PASSWORD", env)
        self.assertNotIn("OPENCODE_PID", env)
        self.assertNotIn("OPENCODE_PROCESS_ROLE", env)
        self.assertEqual(env["KEEP_ME"], "value")
