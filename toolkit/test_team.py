"""Installed CLI and real Git with explicitly synthetic agent and GitHub adapters."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from .strict_json import digest


FIXTURE_ENTRY = """
import json
import os
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, sys.argv.pop(1))
from toolkit import team_run
from toolkit.__main__ import main
from toolkit.pilot import Checkout
from toolkit.strict_json import Rejection, parse

remote = Path(os.environ["TOOLKIT_FIXTURE_REMOTE"])
registry = remote / "fixture-prs.json"
mode = os.environ.get("TOOLKIT_FIXTURE_MODE", "")

def git(*args):
    return subprocess.check_output(["git", "--git-dir", str(remote), *args], text=True).strip()

class FixtureGitHub:
    def __init__(self, *args):
        pass

    def find(self, branch):
        return json.loads(registry.read_text()).get(branch) if registry.exists() else None

    def manual_approvals(self, pr, head, author):
        return pr.get("fixture_manual_approvals", [])

    def create(self, branch, title):
        prs = json.loads(registry.read_text()) if registry.exists() else {}
        assert branch not in prs
        number = len(prs) + 1
        head = git("rev-parse", "refs/heads/" + branch)
        git("update-ref", f"refs/pull/{number}/head", head)
        prs[branch] = {"url": f"https://github.com/fixture/pilot/pull/{number}", "number": number,
                       "headRefOid": head, "state": "OPEN", "mergeCommit": None}
        registry.write_text(json.dumps(prs))

class FixtureSandbox:
    def __init__(self, *args):
        pass

    def preflight(self, root):
        pass

    def check(self, root, argv):
        return Checkout(root).check(argv)

    def role(self, provider, role, root, prompt):
        if mode == "interrupted":
            raise Rejection("interrupted", "synthetic provider")
        if mode == "adapter-error":
            raise TypeError("synthetic adapter error")
        payload = parse(prompt.rsplit("\\n", 1)[-1].encode())
        if role == "author":
            path = "outside.txt" if mode == "outside" else payload["paths"][0]
            (root / path).write_text("wrong" if mode == "failed" else "after")
            return None
        if mode == "private-output":
            assert payload["checks"] == [{"check": "test", "exit_code": 0, "status": "passed"}]
        return {"sha": payload["sha"] if mode != "wrong-verdict" else "0" * 40,
                "verdict": "pass", "summary": "synthetic verdict"}

class FixtureRun(team_run.PilotRun):
    def __init__(self, *args):
        super().__init__(*args)
        self.remote = str(remote)
        self.journal.report["test_fixture"] = "synthetic GitHub and providers"

team_run.GitHub = FixtureGitHub
team_run.Sandbox = FixtureSandbox
team_run.PilotRun = FixtureRun
sys.exit(main())
"""


class TeamPilotTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.root = Path(temp.name)
        cls.zipapp = cls.root / "toolkit.pyz"
        subprocess.run([sys.executable, "-I", str(Path(__file__).with_name("install.py")),
                        str(cls.zipapp)], check=True)
        cls.fixture = cls.root / "fixture.py"
        cls.fixture.write_text(FIXTURE_ENTRY)

    def setUp(self):
        directory = tempfile.TemporaryDirectory(dir=self.root)
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.repo = self.directory / "source"
        self.repo.mkdir()
        self.remote = self.directory / "bare.git"
        self.git("init", "-q", "-b", "develop")
        self.git("init", "-q", "--bare", str(self.remote))
        for filename in ("one.txt", "two.txt", "three.txt"):
            (self.repo / filename).write_text("before")
        self.base = self.commit("initialize")
        self.git("push", str(self.remote), "develop")
        self.git("remote", "add", "origin", "https://github.com/fixture/pilot.git")
        (self.repo / "developer.txt").write_text("preserve")
        self.profile = {
            "version": 1, "revision": "1" * 40, "repository": "fixture/pilot",
            "branch": "develop", "components": {"fixture": ["one.txt", "two.txt", "three.txt"]},
            "commands": {"test": [sys.executable, "-c", "from pathlib import Path; "
                        "assert any(p.read_text()=='after' for p in Path('.').glob('*.txt'))"]},
            "required": ["test"], "integration": [], "contract_paths": [], "contracts": {},
            "publish": True,
        }
        self.plan = {"version": 1, "revision": "2" * 40, "goal": "Update fixture values",
                     "component": "fixture", "approved_by": "Fixture Operator", "cards": {}}
        for number, filename in ((12, "one.txt"), (13, "two.txt"), (14, "three.txt")):
            self.plan["cards"][f"T-{number}"] = {
                "version": 1, "revision": "3" * 40, "goal": "Set fixture value",
                "paths": [filename], "acceptance": ["Value equals after."], "base_sha": self.base,
                "checks": ["test"], "dependencies": [], "classified_by": "Fixture Classifier",
                "criticality": "ordinary", "kind": "engineering", "contract": None, "integration": False,
            }

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.repo), *args],
                                       text=True, stderr=subprocess.PIPE).strip()

    def commit(self, title):
        self.git("add", "--all")
        self.git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                 "-c", "commit.gpgsign=false", "commit", "-qm", title)
        return self.git("rev-parse", "HEAD")

    def cli(self, command, *args, fixture=False, mode=""):
        entry = [str(self.fixture)] if fixture else []
        env = dict(os.environ, TOOLKIT_FIXTURE_REMOTE=str(self.remote), TOOLKIT_FIXTURE_MODE=mode)
        result = subprocess.run([sys.executable, "-I", *entry, str(self.zipapp), command, *args],
                                text=True, capture_output=True, env=env)
        self.assertIn(result.returncode, (0, 1), result.stderr)
        self.assertTrue(result.stdout, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(result.returncode, report["status"] != "passed", result.stdout)
        return report

    def run_cards(self, *cards, mode="", fixture=True, options=()):
        (self.directory / "profile.json").write_text(json.dumps(self.profile))
        self.plan["profile_digest"] = digest(self.profile)
        (self.directory / "plan.json").write_text(json.dumps(self.plan))
        return self.cli("team-run", "--repo", str(self.repo),
                        "--profile", str(self.directory / "profile.json"),
                        "--plan", str(self.directory / "plan.json"),
                        "--evidence", str(self.directory / "evidence"), *options, *cards,
                        fixture=fixture, mode=mode)

    def test_local_and_skill_install(self):
        report = self.run_cards("T-12")
        card = report["cards"][0]
        self.assertEqual(card["status"], "local_passed")
        self.assertEqual(report["test_fixture"], "synthetic GitHub and providers")
        self.assertEqual(self.git("rev-parse", "HEAD"), self.base)
        self.assertEqual((self.repo / "developer.txt").read_text(), "preserve")
        for path in card["artifacts"].values():
            self.assertTrue(Path(path).is_file())
        independent = json.loads(Path(card["artifacts"]["reviewer-codex"]).read_text())
        self.assertEqual(independent["sha"], card["head_sha"])
        self.assertIn("T-12", Path(report["evidence"], "report.md").read_text())
        result = self.cli("team-install-skills", "--project", str(self.repo))
        self.assertEqual(len(result["installed"]), 10)
        for directory in (self.repo / ".agents/skills").iterdir():
            path = directory.name + "/SKILL.md"
            self.assertEqual((self.repo / ".agents/skills" / path).read_bytes(),
                             (self.repo / ".claude/skills" / path).read_bytes())

    def test_repeat_and_changed_pr_sha(self):
        first = self.run_cards("T-12", options=("--publish",))
        repeat = self.run_cards("T-12", options=("--publish",))
        a, b = first["cards"][0], repeat["cards"][0]
        self.assertEqual((a["head_sha"], a["pr"]), (b["head_sha"], b["pr"]))
        self.assertNotEqual(first["run"], repeat["run"])
        git_registry = self.remote / "fixture-prs.json"
        registry = json.loads(git_registry.read_text())
        candidate = Path(first["evidence"], "T-12", "candidate")
        self.git("-C", str(candidate), "-c", "user.name=Fixture",
                 "-c", "user.email=fixture@example.invalid", "-c", "commit.gpgsign=false",
                 "commit", "--allow-empty", "-qm", "new head")
        changed = self.git("-C", str(candidate), "rev-parse", "HEAD")
        self.git("-C", str(candidate), "push", str(self.remote), changed + ":refs/heads/pilot/t-12")
        self.git("--git-dir", str(self.remote), "update-ref", "refs/pull/1/head", changed)
        registry["pilot/t-12"]["headRefOid"] = changed
        git_registry.write_text(json.dumps(registry))
        result = self.run_cards("T-12", options=("--publish",))
        self.assertEqual(result["status"], "passed")
        current = result["cards"][0]
        self.assertNotEqual(a["head_sha"], current["head_sha"])
        self.assertEqual(a["pr"], current["pr"])
        self.assertEqual(json.loads(Path(current["artifacts"]["reviewer-codex"]).read_text())["sha"],
                         changed)
        self.assertTrue(Path(first["evidence"], "report.json").is_file())
        self.assertEqual(len(registry), 1)

    def test_failures_preserve_evidence(self):
        for mode, code in (("outside", "outside_paths"), ("failed", "check_failed"),
                           ("interrupted", "interrupted"), ("wrong-verdict", "invalid_role_verdict"),
                           ("adapter-error", "adapter_error")):
            with self.subTest(mode=mode):
                result = self.run_cards("T-12", mode=mode)
                self.assertEqual(result["issue"]["code"], code)
                evidence = Path(result["evidence"])
                self.assertEqual(json.loads((evidence / "report.json").read_text())["status"], "blocked")
                self.assertTrue(result["finished_at"])
                self.assertTrue((evidence / "report.md").is_file())
                self.assertFalse((evidence.parent / ".active").exists())

    def test_check_output_stays_in_private_evidence(self):
        private_message = "synthetic private output"
        self.profile["commands"]["test"][2] += f"; print({private_message!r})"
        result = self.run_cards("T-12", mode="private-output", options=("--publish",))
        self.assertEqual(result["status"], "passed")
        artifacts = result["cards"][0]["artifacts"]
        private = json.loads(Path(artifacts["pr_checks"]).read_text())
        self.assertIn(private_message, private["checks"][0]["stdout"])
        public = Path(artifacts["github_review"]).read_text()
        self.assertNotIn(private_message, public)
        self.assertIn('"exit_code": 0', public)

    def test_github_pr_lookup_preserves_closed_history(self):
        from .team_adapters import GitHub
        from .strict_json import Rejection

        github = GitHub("fixture/pilot", self.repo, "develop")
        branch = "pilot/t-12"
        item = {"isCrossRepository": False, "headRefName": branch,
                "headRepositoryOwner": {"login": "fixture"}}
        closed = [{**item, "number": n, "state": "CLOSED"} for n in (1, 2)]
        active = {**item, "number": 3, "state": "OPEN"}
        with patch.object(github, "gh", return_value=json.dumps(closed).encode()):
            self.assertEqual(github.find(branch), closed[-1])
        with patch.object(github, "gh", return_value=json.dumps([*closed, active]).encode()):
            self.assertEqual(github.find(branch), active)
        with patch.object(github, "gh", return_value=b"null"), self.assertRaises(Rejection):
            github.find(branch)

    def test_contract_without_approval(self):
        self.plan["cards"]["T-12"].update(kind="contract", contract="contract-v1")
        result = self.run_cards("T-12")
        self.assertEqual(result["issue"]["code"], "contract_unconfirmed")
        self.assertEqual(len(result["cards"][0]["phases"]), 1)

    def test_claude_transport_metadata_is_not_part_of_the_verdict(self):
        from .team_adapters import Sandbox
        from .strict_json import Rejection

        verdict = {"verdict": "pass", "sha": self.base, "summary": "Observed"}
        response = {"is_error": False, "total_cost_usd": 0.003, "structured_output": verdict}
        sandbox = Sandbox({})
        with patch("toolkit.team_adapters.platform.system", return_value="Darwin"):
            with patch.object(sandbox, "native_role", return_value=json.dumps(response).encode()):
                self.assertEqual(sandbox.role("claude", "reviewer", self.repo, "review"), verdict)
            response["structured_output"] = {**verdict, "summary": 0.5}
            with patch.object(sandbox, "native_role", return_value=json.dumps(response).encode()):
                with self.assertRaises(Rejection):
                    sandbox.role("claude", "reviewer", self.repo, "review")

    def test_series_stops_at_dependency(self):
        self.plan["cards"]["T-13"]["dependencies"] = ["T-12"]
        result = self.run_cards("T-12", "T-13", "T-14", options=("--publish",))
        self.assertEqual([item["status"] for item in result["cards"]],
                         ["pr_open", "blocked", "not_started"])
        self.assertEqual(result["issue"]["code"], "dependency_not_merged")

    def test_squash_dependency_requires_exact_manual_approval_and_updated_base(self):
        first = self.run_cards("T-12", options=("--publish",))
        registry_path = self.remote / "fixture-prs.json"
        registry = json.loads(registry_path.read_text())
        registry["pilot/t-12"]["state"] = "CLOSED"
        registry_path.write_text(json.dumps(registry))
        retry = self.run_cards("T-12", options=("--publish",))
        first_card, retry_card = first["cards"][0], retry["cards"][0]
        self.assertEqual(retry_card["branch"], "pilot/t-12-retry-1")
        self.assertEqual(retry_card["closed_prs"], [{"pr": first_card["pr"], "branch": "pilot/t-12"}])
        self.assertNotEqual(first_card["pr"], retry_card["pr"])
        self.assertEqual(self.git("--git-dir", str(self.remote), "rev-parse", "pilot/t-12"),
                         first_card["head_sha"])
        resumed = self.run_cards("T-12", options=("--publish",))
        self.assertEqual(resumed["cards"][0]["pr"], retry_card["pr"])
        registry = json.loads(registry_path.read_text())
        registry["pilot/t-12"]["state"] = "OPEN"
        registry_path.write_text(json.dumps(registry))
        ambiguous = self.run_cards("T-12", options=("--publish",))
        self.assertEqual(ambiguous["issue"]["code"], "ambiguous_pr")
        registry["pilot/t-12"]["state"] = "CLOSED"
        registry_path.write_text(json.dumps(registry))
        head = retry_card["head_sha"]
        tree = self.git("--git-dir", str(self.remote), "rev-parse", head + "^{tree}")
        merge = self.git("--git-dir", str(self.remote), "-c", "user.name=Fixture",
                         "-c", "user.email=fixture@example.invalid", "commit-tree", tree,
                         "-p", self.base, "-m", "Squash T-12")
        self.git("--git-dir", str(self.remote), "update-ref", "refs/heads/develop", merge)
        self.git("fetch", str(self.remote), "develop")
        registry = json.loads(registry_path.read_text())
        pr = registry[retry_card["branch"]]
        pr.update(state="MERGED", mergeCommit={"oid": merge}, author={"login": "fixture-author"})
        registry_path.write_text(json.dumps(registry))
        card = self.plan["cards"]["T-13"]
        card.update(dependencies=["T-12"])
        pending = self.run_cards("T-13", options=("--publish",))
        self.assertEqual(pending["issue"]["code"], "dependency_manual_review_missing")
        pr["fixture_manual_approvals"] = [{"synthetic": True}]
        registry_path.write_text(json.dumps(registry))
        stale = self.run_cards("T-13", options=("--publish",))
        self.assertEqual(stale["issue"]["code"], "dependency_missing_from_base")
        self.git("branch", "fixture-fresh-develop", merge)
        card["base_sha"] = merge
        result = self.run_cards("T-13", options=("--publish",))
        self.assertEqual(result["cards"][0]["dependencies"][0]["merge_sha"], merge)
        self.assertEqual(result["cards"][0]["dependencies"][0]["pr"], retry_card["pr"])
        self.assertEqual(result["cards"][0]["status"], "pr_open")

    def test_financial_critical_requires_owner_decision_for_reviewed_sha(self):
        self.plan["cards"]["T-12"]["criticality"] = "financial-critical"
        first = self.run_cards("T-12")
        attempt = first["evidence"]
        card = first["cards"][0]
        self.assertEqual(card["status"], "local_passed")
        self.assertIn("reviewer-claude", card["artifacts"])
        blocked = self.run_cards("T-12", options=("--publish", "--resume", attempt))
        self.assertEqual(blocked["issue"]["code"], "owner_acceptance_missing")
        decision = self.directory / "decision.json"
        decision.write_text(json.dumps({"version": 1, "card": "T-12", "sha": card["head_sha"],
                                        "owner": "fixture", "decision": "accepted",
                                        "review_run": attempt}))
        result = self.run_cards("T-12", options=("--publish", "--resume", attempt,
                                                  "--owner-acceptance", str(decision)))
        self.assertEqual(result["cards"][0]["status"], "pr_open")
        self.assertEqual(result["cards"][0]["head_sha"], card["head_sha"])

    def test_series_starts_independent_cards(self):
        result = self.run_cards("T-12", "T-13", options=("--publish",))
        self.assertEqual([item["status"] for item in result["cards"]], ["pr_open", "pr_open"])
        for entry in result["cards"]:
            observed = json.loads(Path(entry["artifacts"]["pr_checks"]).read_text())
            self.assertEqual(observed["head_sha"], entry["head_sha"])
            self.assertEqual(observed["pr_url"], entry["pr"])

    def test_linux_provider_requires_native_binary_and_probes_before_work(self):
        from .team_adapters import LINUX_PROVIDER, Sandbox, box
        from .strict_json import Rejection

        binary = self.directory / "provider"
        auth = self.directory / "auth.json"
        auth.write_text("{}")
        binary.write_bytes(b"#!/bin/sh\n")
        binary.chmod(0o700)
        sandbox = Sandbox({"codex": auth}, binaries={"codex": binary})
        with self.assertRaisesRegex(Rejection, "native_provider_required"):
            sandbox.linux_role("codex", "author", self.repo, "author")
        binary.write_bytes(b"\x7fELF")
        with patch("toolkit.team_adapters.shutil.which", return_value=str(binary)):
            launcher = box(self.repo, True, True, binary)
            self.assertIn(["--ro-bind", str(binary), LINUX_PROVIDER],
                          [launcher[i:i + 3] for i, item in enumerate(launcher) if item == "--ro-bind"])
            with patch("toolkit.team_adapters.process", side_effect=Rejection("process_failed", "fixture")):
                with self.assertRaisesRegex(Rejection, "provider_preflight_failed"):
                    sandbox.linux_role("codex", "author", self.repo, "author")
            with patch("toolkit.team_adapters.process", return_value=b"") as process:
                sandbox.linux_role("codex", "author", self.repo, "author")
                sandbox.linux_role("codex", "author", self.repo, "author")
        self.assertEqual(process.call_count, 3)
        self.assertEqual(process.call_args_list[0].args[0][-2:], [LINUX_PROVIDER, "--version"])
        self.assertEqual(process.call_args_list[1].args[3], b"author")

    @unittest.skipUnless(os.environ.get("TOOLKIT_TEST_BWRAP"), "explicit Bubblewrap trial")
    def test_real_bubblewrap_runner(self):
        from .team_adapters import Sandbox, box, process

        secret = self.directory / "outside.txt"
        secret.write_text("synthetic private data")
        sandbox = Sandbox({})
        sandbox.preflight(self.repo)
        readonly = ["python3", "-c", "from pathlib import Path; import os, sys; "
                    "assert 'TOOLKIT_FAKE_SECRET' not in os.environ; "
                    "assert not Path(sys.argv[1]).exists(); "
                    "assert Path('one.txt').read_text() == 'before'; "
                    "assert not os.access('.', os.W_OK); "
                    "assert not os.access('.git', os.W_OK)", str(secret)]
        process(box(self.repo, False, False) + ["--", *readonly], self.repo,
                {"TOOLKIT_FAKE_SECRET": "hidden"})
        check = sandbox.check(self.repo, ["python3", "-c",
                             "from pathlib import Path; "
                             "assert Path('one.txt').read_text() == 'before'"])
        self.assertEqual(check["status"], "passed")

    @unittest.skipUnless(sys.platform == "darwin" and os.environ.get("TOOLKIT_TEST_MACOS"),
                         "explicit macOS sandbox trial")
    def test_real_macos_runner(self):
        from .team_adapters import Sandbox, mac_box, process
        from .strict_json import Rejection

        sandbox = Sandbox({})
        sandbox.preflight(self.repo)
        check = sandbox.check(self.repo, [sys.executable, "-c", "print('observed')"])
        self.assertEqual((check['status'], check['exit_code']), ('passed', 0), check)
        self.assertIn('observed', check['output'])
        private = self.directory.resolve() / "operator-private.txt"
        private.write_text("synthetic private data")
        cache = self.directory.resolve() / "operator-cache"
        cache.mkdir()
        (cache / "module.txt").write_text("synthetic module")
        check = Sandbox({}, cache).check(self.repo, [sys.executable, "-c",
            "from pathlib import Path; import os, sys; "
            "assert Path('one.txt').read_text() == 'before'; "
            "assert Path(os.environ['GOMODCACHE'], 'module.txt').read_text() == 'synthetic module'; "
            "\ntry: Path(sys.argv[1]).read_text()"
            "\nexcept PermissionError: pass"
            "\nelse: raise AssertionError('read outside fixture was permitted')", str(private)])
        self.assertEqual(check["status"], "passed", check)
        scratch = self.directory.resolve() / "role-scratch"
        scratch.mkdir()
        root = self.repo.resolve()
        write = [sys.executable, "-c", "from pathlib import Path; import sys; Path(sys.argv[1]).touch()"]
        with self.assertRaises(Rejection):
            process(mac_box(root, scratch) + write + [str(root / "read-only.txt")], root, os.environ)
        process(mac_box(root, scratch, writable=True) + write + [str(root / "permitted.txt")],
                root, os.environ)
        with self.assertRaises(Rejection):
            process(mac_box(root, scratch, writable=True) + write + [str(root / ".git/protected")],
                    root, os.environ)
        self.assertTrue((root / "permitted.txt").is_file())
        self.assertFalse((root / ".git/protected").exists())

    @unittest.skipUnless(os.environ.get("TOOLKIT_LIVE_CODEX_AUTH"), "explicit live Codex trial")
    def test_live_codex_adapter(self):
        result = self.run_cards("T-12", fixture=False,
                                options=("--codex-auth", os.environ["TOOLKIT_LIVE_CODEX_AUTH"]))
        print(json.dumps({"live_codex": result["status"], "issue": result.get("issue"),
                          "phases": result["cards"][0].get("phases")}, ensure_ascii=False))
        self.assertNotIn("test_fixture", result)
        self.assertIn(result["status"], ("passed", "blocked"))
