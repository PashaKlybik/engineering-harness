"""Integration checks with a synthetic repository outside the Toolkit checkout."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


class InstalledPilotTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.run_dir = Path(temp.name)
        cls.archive = cls.run_dir / "toolkit.pyz"
        subprocess.run([sys.executable, "-I", str(Path(__file__).with_name("install.py")),
                        str(cls.archive)], cwd=cls.run_dir, check=True)

    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=self.run_dir)
        self.addCleanup(temp.cleanup)
        self.repo = Path(temp.name)
        self.config = self.repo.with_suffix(".json")
        self.addCleanup(self.config.unlink, missing_ok=True)
        self.git("init", "--quiet", "--object-format=sha1")
        self.write("value.txt", "before")
        self.base = self.commit()
        self.task = {
            "version": 1, "task": "Set the fixture value to after.",
            "base_sha": self.base, "paths": ["value.txt"], "acceptance": ["Value is after."],
            "checks": [[sys.executable, "-c",
                        "from pathlib import Path; print('checked'); "
                        "assert Path('value.txt').read_text() == 'after'"]],
        }
        self.config.write_text(json.dumps(self.task), encoding="utf-8")

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.repo), *args], text=True).strip()

    def write(self, name, value):
        (self.repo / name).write_text(value, encoding="utf-8")

    def commit(self):
        self.git("add", "--all")
        self.git("-c", "user.name=Pilot Test", "-c", "user.email=pilot@example.invalid",
                 "-c", "commit.gpgsign=false", "commit", "--quiet", "-m", "Fixture")
        return self.git("rev-parse", "HEAD")

    def cli(self, command, *args):
        return subprocess.run([sys.executable, "-I", str(self.archive), command,
                               "--repo", str(self.repo), "--config", str(self.config), *args],
                              cwd=self.run_dir, capture_output=True, text=True)

    def verify(self, head, *args):
        return self.cli("pilot-verify", "--head", head,
                        "--pr-url", "https://github.com/example/pilot/pull/42", *args)

    def assert_blocked(self, result, code):
        self.assertEqual(result.returncode, 1, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report["issue"]["code"], code)
        return report

    def test_prepare_pass_and_markdown(self):
        prepared = self.cli("pilot-prepare")
        self.assertEqual(prepared.returncode, 0, prepared.stdout)
        self.assertEqual(json.loads(prepared.stdout)["task_config"], self.task)
        self.write("value.txt", "after")
        head = self.commit()
        result = self.verify(head)
        self.assertEqual(result.returncode, 0, result.stdout)
        observation = json.loads(result.stdout)["checks"][0]
        self.assertEqual((observation["exit_code"], observation["stdout"]), (0, "checked\n"))
        result = self.verify(head, "--format", "markdown")
        self.assertEqual(result.returncode, 0, result.stdout)
        for expected in (head, self.base, "https://github.com/example/pilot/pull/42",
                         "checked", "Независимый ревьюер", "Замечания"):
            self.assertIn(expected, result.stdout)

    def test_stale_dirty_and_empty_checkouts(self):
        self.assert_blocked(self.verify(self.base), "empty_diff")
        self.write("value.txt", "after")
        head = self.commit()
        self.assert_blocked(self.verify(self.base), "stale_head")
        self.write("untracked.txt", "dirty")
        self.assert_blocked(self.verify(head), "dirty_checkout")

    def test_move_outside_scope_is_blocked_before_checks(self):
        self.git("mv", "value.txt", "outside.txt")
        report = self.assert_blocked(self.verify(self.commit()), "outside_paths")
        self.assertEqual(report["outside_paths"], ["outside.txt"])
        self.assertEqual(report["checks"], [])

    def test_nonzero_exit_is_recorded(self):
        self.write("value.txt", "wrong")
        report = self.assert_blocked(self.verify(self.commit()), "check_failed")
        self.assertEqual(report["checks"][0]["exit_code"], 1)
        self.assertIn("AssertionError", report["checks"][0]["stderr"])

    def test_invalid_inputs(self):
        for result in (self.verify(self.base[:7]),
                       self.cli("pilot-verify", "--head", self.base,
                                "--pr-url", "https://github.com/example/pilot/pulls")):
            self.assertEqual(result.returncode, 1)
            self.assertEqual(json.loads(result.stdout)["code"], "invalid_input")
        self.config.write_text('{"version":1,"version":1}', encoding="utf-8")
        self.assertEqual(json.loads(self.cli("pilot-prepare").stdout)["code"], "invalid_input")
