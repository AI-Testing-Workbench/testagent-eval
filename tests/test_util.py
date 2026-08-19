from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from eval_console.util import ConsoleError, child, json_write, relative, text_write


class UtilTests(unittest.TestCase):
    def test_relative_normalizes_windows_separators(self) -> None:
        self.assertEqual(relative(r"nested\prompt.md", "prompt"), Path("nested") / "prompt.md")

    def test_relative_rejects_unsafe_paths(self) -> None:
        for value in ("", "../prompt.md", "nested/../prompt.md", "/tmp/prompt.md", r"C:\prompt.md"):
            with self.subTest(value=value), self.assertRaises(ConsoleError):
                relative(value, "prompt")

    def test_child_stays_under_root(self) -> None:
        with tempfile.TemporaryDirectory() as value:
            root = Path(value)
            target = child(root, "project/prompt.md", "prompt")
            self.assertEqual(target, root / "project" / "prompt.md")
            with self.assertRaises(ConsoleError):
                child(root, "../outside.md", "prompt")

    def test_atomic_text_and_json_writes(self) -> None:
        with tempfile.TemporaryDirectory() as value:
            root = Path(value)
            text_write(root / "report.md", "# report\n")
            json_write(root / "report.json", {"ok": True})
            self.assertEqual((root / "report.md").read_text(encoding="utf-8"), "# report\n")
            self.assertEqual(json.loads((root / "report.json").read_text(encoding="utf-8")), {"ok": True})
