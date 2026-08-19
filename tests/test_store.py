from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from eval_console.store import Store


def job(ident: str, status: str = "scheduled") -> dict[str, str]:
    return {
        "id": ident,
        "status": status,
        "planned_at": "2026-01-01T00:00:00Z",
        "created_at": "2026-01-01T00:00:00Z",
        "config_id": "config-1",
        "name": ident,
    }


class StoreTests(unittest.TestCase):
    def test_claim_moves_one_due_job_to_running(self) -> None:
        with tempfile.TemporaryDirectory() as value:
            store = Store(Path(value) / "console.sqlite3")
            store.init()
            store.put("jobs", job("first"))
            store.put("jobs", job("second"))

            claimed = store.claim("2026-01-01T00:00:01Z")

            self.assertIsNotNone(claimed)
            assert claimed
            self.assertEqual(claimed["status"], "running")
            self.assertEqual(store.get("jobs", claimed["id"])["status"], "running")
            self.assertEqual(len([item for item in store.list("jobs") if item["status"] == "scheduled"]), 1)

    def test_recover_marks_inflight_records_interrupted(self) -> None:
        with tempfile.TemporaryDirectory() as value:
            store = Store(Path(value) / "console.sqlite3")
            store.init()
            store.put("jobs", job("running-job", "running"))
            store.put(
                "evaluations",
                {
                    "id": "running-evaluation",
                    "status": "evaluating",
                    "created_at": "2026-01-01T00:00:00Z",
                    "candidate_job_id": "running-job",
                },
            )

            store.recover()

            self.assertEqual(store.get("jobs", "running-job")["status"], "interrupted")
            self.assertEqual(store.get("evaluations", "running-evaluation")["status"], "interrupted")
