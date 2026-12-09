"""Process and GitHub adapters. Decisions about admissibility live in team_run."""

import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
from tempfile import TemporaryDirectory, TemporaryFile
from urllib.parse import quote

from .strict_json import Rejection, parse, require


def process(argv, cwd, env, data=None, timeout=60):
    with TemporaryFile() as output:
        try:
            child = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.PIPE,
                                     stdout=output, stderr=subprocess.DEVNULL,
                                     start_new_session=True)
        except OSError as error:
            raise Rejection("launch_failed", Path(argv[0]).name) from error
        try:
            child.communicate(data, timeout=timeout)
        except (KeyboardInterrupt, subprocess.TimeoutExpired) as error:
            try:
                os.killpg(child.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            child.wait()
            raise Rejection("interrupted", Path(argv[0]).name) from error
        require(child.returncode == 0, "process_failed", Path(argv[0]).name)
        output.seek(0)
        return output.read(1024 * 1024 + 1)


def box(root, writable, network, binary=None):
    launcher = shutil.which("bwrap")
    require(launcher, "isolation_unavailable", "bubblewrap")
    argv = [launcher, "--unshare-all", "--die-with-parent", "--clearenv",
            "--tmpfs", "/", "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp",
            "--dir", "/home/pilot", "--setenv", "HOME", "/home/pilot",
            "--setenv", "PATH", "/usr/local/go/bin:/usr/local/bin:/usr/bin:/bin",
            "--setenv", "GIT_OPTIONAL_LOCKS", "0",
            "--setenv", "PYTHONDONTWRITEBYTECODE", "1",
            "--setenv", "GIT_CONFIG_NOSYSTEM", "1"]
    for path in ("/usr", "/bin", "/lib", "/lib64", "/etc/ssl/certs"):
        if Path(path).exists():
            argv += ["--ro-bind", path, path]
    if network:
        argv += ["--share-net"]
        for path in ("/etc/resolv.conf", "/etc/hosts", "/etc/nsswitch.conf"):
            if Path(path).exists():
                argv += ["--ro-bind", path, path]
    if binary and not any(binary.is_relative_to(Path(p)) for p in ("/usr", "/bin")):
        argv += ["--ro-bind", str(binary.parent), str(binary.parent)]
    return argv + ["--bind" if writable else "--ro-bind", str(root), "/work",
                   "--ro-bind", str(root / ".git"), "/work/.git", "--chdir", "/work"]


class Sandbox:
    def __init__(self, authentication, go_mod_cache=None):
        self.authentication = authentication
        self.go_mod_cache = go_mod_cache
        require(go_mod_cache is None or go_mod_cache.is_dir(), "missing_go_mod_cache", "operator cache")

    def check(self, root, argv):
        try:
            launcher = box(root, True, False)
            if self.go_mod_cache:
                launcher += ["--ro-bind", str(self.go_mod_cache), "/go-mod-cache",
                             "--setenv", "GOMODCACHE", "/go-mod-cache"]
            process(launcher + ["--", *argv], root, {}, timeout=180)
        except Rejection as error:
            return {"argv": argv, "status": "failed", "issue": error.code}
        return {"argv": argv, "status": "passed"}

    def preflight(self, root):
        try:
            process(box(root, False, False) + ["--", "/usr/bin/true"], root, {})
        except Rejection as error:
            raise Rejection("isolation_unavailable", "bubblewrap preflight") from error

    def role(self, provider, role, root, prompt):
        executable = shutil.which(provider)
        require(executable and provider in ("codex", "claude"), "provider_unavailable", provider)
        binary = Path(executable).resolve()
        source = self.authentication.get(provider)
        require(source and source.is_file(), "provider_auth_unconfirmed", provider)
        author = role == "author"
        with TemporaryDirectory(prefix="toolkit-role-") as directory:
            home = Path(directory)
            auth = home / (".codex/auth.json" if provider == "codex" else ".claude/.credentials.json")
            auth.parent.mkdir()
            shutil.copyfile(source, auth)
            auth.chmod(0o600)
            argv = box(root, author, True, binary) + ["--bind", directory, "/home/pilot"]
            if provider == "codex":
                argv += ["--setenv", "CODEX_HOME", "/home/pilot/.codex",
                         "--", str(binary), "--ask-for-approval", "never", "exec",
                         "--ephemeral", "-c", "sandbox_workspace_write.network_access=false",
                         "--sandbox", "workspace-write" if author else "read-only",
                         "--skip-git-repo-check", "-"]
            else:
                argv += ["--", str(binary), "--print", "--setting-sources", "user",
                         "--permission-mode", "acceptEdits" if author else "default",
                         "--tools", "Read,Glob,Grep,Edit,Write" if author else "Read,Glob,Grep",
                         "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
                         "--no-session-persistence"]
            response = process(argv, root, {}, prompt.encode(), timeout=900)
        if author:
            return None
        try:
            return parse(response)
        except Rejection as error:
            raise Rejection("provider_verdict_missing", provider + "/" + role) from error


class GitHub:
    def __init__(self, repo, root, base):
        self.repo, self.root, self.base = repo, root, base

    def gh(self, *args):
        return process(["gh", *args], self.root, os.environ)

    def find(self, branch):
        fields = ("url,number,state,headRefOid,headRefName,headRepositoryOwner,"
                  "isCrossRepository,mergeCommit,author")
        items = json.loads(self.gh("pr", "list", "--repo", self.repo, "--base", self.base,
                                   "--head", branch, "--state", "all", "--json", fields))
        require(len(items) <= 1, "ambiguous_pr", branch)
        if items:
            item = items[0]
            require(not item["isCrossRepository"] and item["headRefName"] == branch
                    and item["headRepositoryOwner"]["login"].lower() ==
                    self.repo.split("/")[0].lower(), "wrong_pr_source", branch)
            return item
        return None

    def manual_approvals(self, pr, head, author):
        endpoint = "repos/%s/pulls/%d/reviews" % (self.repo, pr["number"])
        lines = self.gh("api", endpoint, "--paginate", "--jq", ".[] | @json").splitlines()
        latest = {}
        for review in sorted(map(json.loads, lines), key=lambda item: item["id"]):
            user = review["user"]
            if user and review["state"] in ("APPROVED", "CHANGES_REQUESTED", "DISMISSED"):
                latest[user["login"]] = review
        return [review for login, review in latest.items()
                if login != author and review["user"]["type"] == "User"
                and review["state"] == "APPROVED" and review["commit_id"] == head
                and review["author_association"] in ("MEMBER", "OWNER", "COLLABORATOR")]

    def create(self, branch, title):
        self.gh("pr", "create", "--repo", self.repo, "--head", branch, "--base",
                self.base, "--title", title, "--body", "Engineering Toolkit pilot. Manual review required.")

    def contract(self, contract, entry):
        repo, ref = entry["repository"], entry["ref"]
        prefix = "repos/" + repo
        tip = self.gh("api", prefix + "/git/ref/heads/" + ref, "--jq", ".object.sha").decode().strip()
        require(bool(tip) and len(tip) == 40, "contract_unconfirmed", contract)
        comparison = self.gh("api", prefix + "/compare/" + entry["revision"] + "..." + tip,
                             "--jq", ".status").strip()
        require(comparison in (b"ahead", b"identical"), "contract_unconfirmed", contract)
        contents = self.gh("api", prefix + "/contents/" + quote(entry["path"]) + "?ref=" + tip,
                           "-H", "Accept: application/vnd.github.raw+json")
        record = parse(contents)
        require(isinstance(record, dict) and record.get("contract") == contract
                and record.get("revision") == entry["revision"] and record.get("status") == "approved"
                and record.get("approved_by") in entry["authorities"], "contract_unconfirmed", contract)
        return tip
