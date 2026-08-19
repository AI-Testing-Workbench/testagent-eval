from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from eval_console import artifacts


class ArtifactTests(unittest.TestCase):
    def test_changes_reports_added_and_modified_files(self) -> None:
        with tempfile.TemporaryDirectory() as value:
            root = Path(value) / "workspace"
            root.mkdir()
            (root / "keep.txt").write_text("before\n", encoding="utf-8")
            before = artifacts.scan(root)
            (root / "keep.txt").write_text("after\n", encoding="utf-8")
            (root / "new.txt").write_text("new\n", encoding="utf-8")

            report = artifacts.changes(root, before)

            self.assertEqual(report["summary"]["added"], 1)
            self.assertEqual(report["summary"]["modified"], 1)
            self.assertEqual(report["added"][0]["path"], "new.txt")
            self.assertEqual(report["modified"][0]["path"], "keep.txt")

    def test_compare_marks_extra_files_only_when_strict(self) -> None:
        with tempfile.TemporaryDirectory() as value:
            root = Path(value)
            expected = root / "expected"
            actual = root / "actual"
            output = root / "comparison"
            expected.mkdir()
            actual.mkdir()
            (expected / "answer.txt").write_text("done\n", encoding="utf-8")
            (actual / "answer.txt").write_text("done\n", encoding="utf-8")
            (actual / "notes.txt").write_text("extra\n", encoding="utf-8")
            prompt = root / "prompt.md"
            prompt.write_text("finish the task", encoding="utf-8")

            permissive = artifacts.compare(root, actual, expected, output, prompt, strict=False)
            strict = artifacts.compare(root, actual, expected, output / "strict", prompt, strict=True)

            self.assertEqual(permissive["verdict"], "pass")
            self.assertEqual(strict["verdict"], "fail")
            self.assertEqual(permissive["extra"], ["notes.txt"])
            self.assertTrue((output / "comparison.json").is_file())
            self.assertTrue((output / "judge-context.md").is_file())
