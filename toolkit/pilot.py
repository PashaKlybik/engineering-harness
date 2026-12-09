"""Local task preparation and candidate observations for a trusted repository."""

import json
import os
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryFile

from .strict_json import Rejection, canonical, digest, read, require

_SHA = re.compile(r"[0-9a-f]{40}")
_PR = re.compile(r"https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/pull/[1-9][0-9]*")
_OUTPUT_LIMIT = 4096


def _strings(value):
    return isinstance(value, list) and bool(value) and all(
        isinstance(item, str) and item.strip() and "\0" not in item for item in value
    )


def _sha(value):
    return isinstance(value, str) and _SHA.fullmatch(value) is not None


def _task(repo, config_path):
    root = Path(repo).resolve()
    path = Path(config_path).resolve()
    require(not path.is_relative_to(root), "invalid_input", "keep task configuration outside checkout")
    config = read(path)
    require(len(canonical(config)) <= 65536, "invalid_input", "pilot config exceeds 64 KiB")
    fields = {"version", "task", "base_sha", "paths", "acceptance", "checks"}
    require(isinstance(config, dict) and config.keys() == fields
            and type(config["version"]) is int and config["version"] == 1,
            "invalid_input", "pilot configuration fields/version")
    require(_strings([config["task"]]) and _sha(config["base_sha"]),
            "invalid_input", "task and full base_sha required")
    paths = config["paths"]
    require(_strings(paths) and len(paths) == len(set(paths))
            and all("\\" not in path and all(
                part and part not in {".", ".."} and part.lower() != ".git"
                for part in path.split("/")
            ) for path in paths), "invalid_input", "paths must be exact repository-relative files")
    require(_strings(config["acceptance"]), "invalid_input", "acceptance conditions")
    checks = config["checks"]
    require(isinstance(checks, list) and 1 <= len(checks) <= 8
            and all(_strings(argv) for argv in checks),
            "invalid_input", "checks must contain nonempty argv arrays")
    return config


class Checkout:
    def __init__(self, path, *, isolated_git=False):
        self.root = Path(path).resolve()
        # Prevent inherited Git overrides from redirecting operations to another checkout.
        self.env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        self.env["GIT_OPTIONAL_LOCKS"] = "0"
        self.env["GIT_NO_REPLACE_OBJECTS"] = "1"
        self.env["PYTHONDONTWRITEBYTECODE"] = "1"
        if isolated_git:
            self.env["GIT_CONFIG_GLOBAL"] = os.devnull
            self.env["GIT_CONFIG_SYSTEM"] = os.devnull
            self.env["GIT_TERMINAL_PROMPT"] = "0"
        top = self.git("rev-parse", "--show-toplevel")
        require(top == os.fsencode(self.root) + b"\n", "invalid_repository",
                "repo must be a Git worktree root")

    def git(self, *args, failure="git_error"):
        try:
            result = subprocess.run(["git", *args], cwd=self.root, env=self.env,
                                    stdin=subprocess.DEVNULL, capture_output=True, timeout=60)
        except (OSError, subprocess.TimeoutExpired) as error:
            raise Rejection(failure, args[0]) from error
        require(result.returncode == 0, failure, args[0])
        return result.stdout

    def commit(self, sha):
        require(self.git("cat-file", "-t", sha, failure="missing_commit") == b"commit\n",
                "missing_commit", sha)

    def head(self):
        return self.git("rev-parse", "HEAD").decode("ascii").strip()

    def exact_clean(self, expected):
        head = self.head()
        require(head == expected, "stale_head", head)
        flags = self.git("ls-files", "-v", "-z").split(b"\0")
        require(not any(entry[:1] == b"S" or entry[:1].islower() for entry in flags),
                "dirty_checkout", "index contains skip-worktree or assume-unchanged entries")
        require(not self.git("status", "--porcelain=v1", "-z", "--untracked-files=all",
                             "--ignored", "--ignore-submodules=none"),
                "dirty_checkout", "checkout contains staged, unstaged, untracked or ignored changes")

    def check(self, argv):
        with TemporaryFile() as stdout, TemporaryFile() as stderr:
            result = {"argv": argv, "exit_code": None}
            try:
                completed = subprocess.run(argv, cwd=self.root, env=self.env, shell=False,
                                           stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr,
                                           timeout=60)
                result["exit_code"] = completed.returncode
                result["status"] = "passed" if completed.returncode == 0 else "failed"
            except subprocess.TimeoutExpired:
                result["status"] = "timeout"
            except OSError as error:
                result.update(status="launch_error", error=str(error))
            for name, stream in (("stdout", stdout), ("stderr", stderr)):
                stream.seek(0)
                data = stream.read(_OUTPUT_LIMIT + 1)
                result[name] = data[:_OUTPUT_LIMIT].decode("utf-8", errors="replace")
                result[f"{name}_truncated"] = len(data) > _OUTPUT_LIMIT
        return result


def prepare(repo, config):
    task = _task(repo, config)
    checkout = Checkout(repo)
    checkout.commit(task["base_sha"])
    checkout.exact_clean(task["base_sha"])
    return {"version": 1, "task_config": task, "config_digest": digest(task)}


def verify(repo, config, head, pr_url, *, runner=None):
    task = _task(repo, config)
    require(_sha(head), "invalid_input", "full head SHA required")
    require(_PR.fullmatch(pr_url), "invalid_input", "specific GitHub PR URL required")
    return observe(repo, task, head, pr_url, runner)


def observe(repo, task, head, pr_url=None, runner=None):
    """Observe the same diff and checks locally or against a confirmed PR."""
    base = task["base_sha"]
    report = {"version": 1, "task": task["task"], "config_digest": digest(task),
              "base_sha": base, "head_sha": head, "pr_url": pr_url,
              "allowed_paths": task["paths"], "acceptance": task["acceptance"],
              "changed_paths": None, "outside_paths": [], "checks": [],
              "status": "blocked", "issue": None}
    try:
        checkout = Checkout(repo)
        checkout.exact_clean(head)
        checkout.commit(base)
        checkout.git("merge-base", "--is-ancestor", base, head, failure="base_not_ancestor")
        # Disabled rename detection checks both sides of any move. NUL separates exact names.
        raw = checkout.git("diff", "--no-renames", "--no-ext-diff", "--no-relative",
                           "--ignore-submodules=none", "--name-only", "-z", base, head, "--")
        allowed = {os.fsencode(path) for path in task["paths"]}
        changed = raw.split(b"\0")[:-1]
        report["changed_paths"] = [_display(path) for path in changed]
        report["outside_paths"] = [_display(path) for path in changed if path not in allowed]
        require(not report["outside_paths"], "outside_paths", "changed files exceed task scope")
        require(changed, "empty_diff", "candidate has no changes")
        for argv in task["checks"]:
            report["checks"].append(runner(checkout.root, argv) if runner else checkout.check(argv))
            checkout.exact_clean(head)
        require(all(check["status"] == "passed" for check in report["checks"]),
                "check_failed", "one or more checks did not pass")
        report["status"] = "passed"
    except Rejection as error:
        report["issue"] = {"code": error.code, "subject": error.subject}
    return report


def _display(path):
    return path.decode("utf-8", errors="backslashreplace")


def markdown(report):
    """Render the local record and leave the human decision fields blank."""
    # Escaped, indented JSON keeps arbitrary check output inert in GitHub Markdown.
    observed = json.dumps(report, ensure_ascii=True, indent=2)
    block = "\n".join(f"    {line}" for line in observed.splitlines())
    return (
        "# Ручное ревью GitHub\n\n"
        f"PR {report['pr_url']}\n\n"
        f"Head `{report['head_sha']}`\n\n"
        f"Base `{report['base_sha']}`\n\n"
        f"Локальные проверки — `{report['status']}`\n\n"
        f"{block}\n\n"
        "Сверьте полный head в GitHub перед ревью и перед Approve. "
        "После любого изменения head нужно новое ревью точного SHA. "
        "Этот отчёт не даёт разрешения на merge.\n\n"
        "- Независимый ревьюер: \n"
        "- Head, сверенный в GitHub: \n"
        "- Проверенные критерии и файлы: \n"
        "- Вывод: \n"
        "- Замечания и открытые ограничения: \n"
    )
