import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "task_tracker.py"


class TrackerTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)

    def cli(self, *args):
        return subprocess.run(
            [sys.executable, "-B", str(SCRIPT), *args],
            cwd=self.directory,
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
            capture_output=True,
            encoding="utf-8",
            check=False,
        )

    def test_empty_list(self):
        result = self.cli("list")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "Нет задач.")

    def test_add_and_list_across_invocations(self):
        first = self.cli("add", "  Подготовить  демо\t")
        second = self.cli("add", "Проверить отчёт")
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertTrue((self.directory / "tasks.json").is_file())
        listing = self.cli("list")
        self.assertEqual(listing.returncode, 0, listing.stderr)
        self.assertEqual(
            listing.stdout.splitlines(),
            ["1. Подготовить  демо", "2. Проверить отчёт"],
        )

    def test_rejects_empty_title_without_writing(self):
        result = self.cli("add", " \t ")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("название", result.stderr.lower())
        self.assertFalse((self.directory / "tasks.json").exists())
