from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient

class ApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.data = Path(self.temp.name) / "data"
        self.source = Path(self.temp.name) / "cases"
        self.case = self.source / "case"
        (self.case / "project").mkdir(parents=True)
        (self.case / "expected").mkdir()
        (self.case / "project" / "answer.txt").write_text("before\n", encoding="utf-8")
        (self.case / "expected" / "answer.txt").write_text("after\n", encoding="utf-8")
        (self.case / "prompt.md").write_text("replace answer", encoding="utf-8")
        self.old = {key: os.environ.get(key) for key in ("EVAL_DATA_DIR", "EVAL_ALLOWED_SOURCE_ROOTS", "TESTAGENT_BIN")}
        os.environ["EVAL_DATA_DIR"] = str(self.data)
        os.environ["EVAL_ALLOWED_SOURCE_ROOTS"] = str(self.source)
        os.environ["TESTAGENT_BIN"] = str(Path(self.temp.name) / "missing-testagent")
        from eval_console.main import app

        self.app = app
        self.client = TestClient(app)
        self.client.__enter__()

    def tearDown(self) -> None:
        self.client.__exit__(None, None, None)
        for key, value in self.old.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self.temp.cleanup()

    def wait(self, path: str, states: set[str]) -> dict[str, object]:
        end = time.monotonic() + 5
        while time.monotonic() < end:
            response = self.client.get(path)
            self.assertEqual(response.status_code, 200)
            value = response.json()
            if value["status"] in states:
                return value
            time.sleep(0.05)
        self.fail(f"Timed out waiting for {path}")

    def test_health_and_missing_cli_models_are_explicit(self) -> None:
        health = self.client.get("/api/v1/health")
        models = self.client.get("/api/v1/cli/models")

        self.assertEqual(health.status_code, 200)
        self.assertEqual(models.status_code, 503)
        self.assertEqual(models.json()["models"], [])
        self.assertEqual(models.json()["error"]["code"], "cli_not_found")

    def test_directory_project_and_config_validation(self) -> None:
        ready = self.client.post("/api/v1/projects/prepare", data={"source": "directory", "value": str(self.case)})

        self.assertEqual(ready.status_code, 200)
        project = ready.json()["project"]
        response = self.client.post(
            "/api/v1/configs",
            json={
                "project_id": project["id"],
                "name": "case",
                "project": "../escape",
                "prompt": "prompt.md",
                "expected": "expected",
                "model": "provider/model",
            },
        )

        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["error"]["code"], "cli_unhealthy")

    def test_jobs_cannot_be_queued_when_models_are_unavailable(self) -> None:
        self.app.state.store.put(
            "configs",
            {
                "id": "config",
                "name": "case",
                "project_id": "project",
                "project": "project",
                "prompt": "prompt.md",
                "expected": "expected",
                "model": "fixture/model",
                "approve": False,
                "strict": False,
                "created_at": "2026-01-01T00:00:00Z",
            },
        )

        response = self.client.post("/api/v1/jobs", json={"config_ids": ["config"]})

        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["error"]["code"], "cli_unhealthy")

    def test_failed_task_cannot_start_semantic_evaluation(self) -> None:
        self.app.state.store.put(
            "jobs",
            {
                "id": "job",
                "config_id": "config",
                "name": "case",
                "status": "failed",
                "planned_at": "2026-01-01T00:00:00Z",
                "created_at": "2026-01-01T00:00:00Z",
            },
        )

        response = self.client.post("/api/v1/jobs/job/evaluations")

        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["error"]["code"], "job_not_succeeded")

    def test_delete_config_returns_json_not_a_204_body(self) -> None:
        self.app.state.store.put(
            "configs",
            {
                "id": "config",
                "name": "case",
                "project_id": "project",
                "project": "project",
                "prompt": "prompt.md",
                "expected": "expected",
                "model": "provider/model",
                "approve": False,
                "strict": False,
                "created_at": "2026-01-01T00:00:00Z",
            },
        )

        response = self.client.delete("/api/v1/configs/config")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"deleted": True})

    def test_config_without_expected_runs_without_comparison(self) -> None:
        if os.name == "nt":
            cli = Path(self.temp.name) / "testagent.cmd"
            cli.write_text(
                "@echo off\r\n"
                "if \"%1\"==\"--version\" (echo 1.0.0 & exit /b 0)\r\n"
                "if \"%1\"==\"models\" (echo fixture/model & exit /b 0)\r\n"
                "if \"%1\"==\"run\" (echo done & exit /b 0)\r\n"
                "exit /b 2\r\n",
                encoding="utf-8",
            )
        else:
            cli = Path(self.temp.name) / "testagent"
            cli.write_text(
                "#!/bin/sh\n"
                "if [ \"$1\" = \"--version\" ]; then echo 1.0.0; exit 0; fi\n"
                "if [ \"$1\" = \"models\" ]; then echo fixture/model; exit 0; fi\n"
                "if [ \"$1\" = \"run\" ]; then echo done; exit 0; fi\n"
                "exit 2\n",
                encoding="utf-8",
            )
            cli.chmod(0o755)
        os.environ["TESTAGENT_BIN"] = str(cli)
        self.client.__exit__(None, None, None)
        self.client = TestClient(self.app)
        self.client.__enter__()

        case = self.source / "no-reference"
        (case / "project").mkdir(parents=True)
        (case / "prompts.txt").write_text("do work", encoding="utf-8")
        ready = self.client.post("/api/v1/projects/prepare", data={"source": "directory", "value": str(case)})
        self.assertEqual(ready.status_code, 200)
        project = ready.json()["project"]
        self.assertIsNone(project["defaults"]["expected"])
        self.assertNotIn("expected_missing", [item["code"] for item in project["issues"]])
        config = self.client.post(
            "/api/v1/configs",
            json={
                "project_id": project["id"],
                "name": "no-reference",
                "project": "project",
                "prompt": "prompts.txt",
                "expected": None,
                "model": "fixture/model",
            },
        )
        self.assertEqual(config.status_code, 201)
        self.assertIsNone(config.json()["expected"])
        jobs = self.client.post("/api/v1/jobs", json={"config_ids": [config.json()["id"]]})
        self.assertEqual(jobs.status_code, 202)
        job_id = jobs.json()["jobs"][0]["id"]
        done = self.wait(f"/api/v1/jobs/{job_id}", {"succeeded", "failed"})
        self.assertEqual(done["status"], "succeeded")
        self.assertIsNone(done["comparison"])
        comparison = self.client.get(f"/api/v1/jobs/{job_id}/comparison")
        self.assertEqual(comparison.status_code, 200)
        self.assertIsNone(comparison.json()["comparison"])
        semantic = self.client.post(f"/api/v1/jobs/{job_id}/evaluations")
        self.assertEqual(semantic.status_code, 409)
        self.assertEqual(semantic.json()["error"]["code"], "comparison_missing")

    def test_runner_and_round_evaluation_with_native_cli_fixture(self) -> None:
        if os.name == "nt":
            cli = Path(self.temp.name) / "testagent.cmd"
            cli.write_text(
                "@echo off\r\n"
                "if \"%1\"==\"--version\" (echo 1.0.0 & exit /b 0)\r\n"
                "if \"%1\"==\"models\" (echo fixture/model & exit /b 0)\r\n"
                "if \"%1\"==\"run\" (\r\n"
                "  echo {\"type\":\"step_start\",\"sessionID\":\"ses_test\",\"part\":{\"type\":\"step-start\"}}\r\n"
                "  echo {\"type\":\"text\",\"part\":{\"text\":\"# 评测结论\"}}\r\n"
                "  echo {\"type\":\"text\",\"part\":{\"text\":\"## 总结\"}}\r\n"
                "  echo {\"type\":\"text\",\"part\":{\"text\":\"通过\"}}\r\n"
                "  exit /b 0\r\n"
                ")\r\n"
                "exit /b 2\r\n",
                encoding="utf-8",
            )
        else:
            cli = Path(self.temp.name) / "testagent"
            cli.write_text(
                "#!/bin/sh\n"
                "if [ \"$1\" = \"--version\" ]; then echo 1.0.0; exit 0; fi\n"
                "if [ \"$1\" = \"models\" ]; then echo fixture/model; exit 0; fi\n"
                "if [ \"$1\" = \"run\" ]; then printf '%s\\n' '{\"type\":\"step_start\",\"sessionID\":\"ses_test\",\"part\":{\"type\":\"step-start\"}}' '{\"type\":\"text\",\"part\":{\"text\":\"# 评测结论\"}}' '{\"type\":\"text\",\"part\":{\"text\":\"## 总结\"}}' '{\"type\":\"text\":\"通过\"}}'; exit 0; fi\n"
                "exit 2\n",
                encoding="utf-8",
            )
            cli.chmod(0o755)
        os.environ["TESTAGENT_BIN"] = str(cli)
        self.client.__exit__(None, None, None)
        self.client = TestClient(self.app)
        self.client.__enter__()

        ready = self.client.post("/api/v1/projects/prepare", data={"source": "directory", "value": str(self.case)})
        self.assertEqual(ready.status_code, 200)
        config = self.client.post(
            "/api/v1/configs",
            json={
                "project_id": ready.json()["project"]["id"],
                "name": "case",
                "project": "project",
                "prompt": "prompt.md",
                "expected": "expected",
                "model": "fixture/model",
            },
        )
        self.assertEqual(config.status_code, 201)
        jobs = self.client.post("/api/v1/jobs", json={"config_ids": [config.json()["id"]], "count": 2})
        self.assertEqual(jobs.status_code, 202)
        first, second = [item["id"] for item in jobs.json()["jobs"]]
        one = self.wait(f"/api/v1/jobs/{first}", {"succeeded", "failed"})
        two = self.wait(f"/api/v1/jobs/{second}", {"succeeded", "failed"})
        self.assertEqual(one["status"], "succeeded")
        self.assertEqual(two["status"], "succeeded")
        comparison = self.client.get(f"/api/v1/jobs/{first}/comparison")
        self.assertEqual(comparison.status_code, 200)
        self.assertEqual(comparison.json()["comparison"]["verdict"], "fail")

        metrics = self.client.get(f"/api/v1/jobs/{first}/metrics")
        self.assertEqual(metrics.status_code, 200)
        self.assertEqual(metrics.json()["metrics"]["sessionID"], "ses_test")
        self.assertEqual(metrics.json()["metrics"]["modelID"], "deepseek")
        self.assertEqual(metrics.json()["metrics"]["total_tokens"], 2193467.0)
        self.assertEqual(metrics.json()["metrics"]["tool_calls"], 37.0)

        semantic = self.client.post(f"/api/v1/jobs/{first}/evaluations")
        self.assertEqual(semantic.status_code, 202)
        evaluated = self.wait(f"/api/v1/evaluations/{semantic.json()['evaluation']['id']}", {"succeeded", "failed"})
        if evaluated["status"] != "succeeded":
            self.fail(str(evaluated))
        self.assertEqual(evaluated["status"], "succeeded")
        report = self.client.get(f"/api/v1/evaluations/{evaluated['id']}/report")
        self.assertIn("# 评测结论", report.json()["markdown"])

        round_response = self.client.post("/api/v1/evaluations/rounds", json={"reference_job_id": first, "candidate_job_id": second})
        self.assertEqual(round_response.status_code, 202)
        round_item = self.wait(f"/api/v1/evaluations/{round_response.json()['evaluation']['id']}", {"succeeded", "failed"})
        self.assertEqual(round_item["status"], "succeeded")
        root = self.data / "results" / second / "round-evaluations" / round_item["id"]
        self.assertEqual(__import__("json").loads((root / "comparison.json").read_text(encoding="utf-8"))["mode"], "round-to-round")
