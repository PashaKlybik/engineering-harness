"""Process and GitHub adapters. Decisions about admissibility live in team_run."""

import json
import os
from pathlib import Path
import platform
import shutil
import signal
import subprocess
from tempfile import TemporaryDirectory, TemporaryFile
from urllib.parse import quote

from .strict_json import MAX_BYTES, Rejection, _pairs, canonical, parse, require


VERDICT_SCHEMA = json.dumps({"type": "object", "properties": {
    "verdict": {"enum": ["pass", "blocked"]}, "sha": {"type": "string"},
    "summary": {"type": "string"}}, "required": ["verdict", "sha", "summary"],
    "additionalProperties": False})


def process(argv, cwd, env, data=None, timeout=60, diagnostic=None):
    with TemporaryFile() as output:
        try:
            child = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.PIPE,
                                     stdout=output, stderr=output if diagnostic is not None else subprocess.DEVNULL,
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
        output.seek(0)
        if diagnostic is not None:
            recorded = output.read(4097)
            diagnostic.update(exit_code=child.returncode,
                              output=recorded[:4096].decode("utf-8", errors="replace"),
                              output_truncated=len(recorded) > 4096)
            output.seek(0)
        require(child.returncode == 0, "process_failed", Path(argv[0]).name)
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


def native_environment(temporary):
    # Keep the provider's normal login and omit inherited GitHub and SSH credentials.
    env = {key: value for key, value in os.environ.items()
           if key in {"HOME", "USER", "LOGNAME", "LANG", "PATH", "TERM"} or key.startswith("LC_")}
    env["PATH"] = str(Path.home() / ".local/bin") + os.pathsep + env.get("PATH", os.defpath)
    env.update(TMPDIR=str(temporary), PYTHONDONTWRITEBYTECODE="1",
               CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1", DISABLE_AUTOUPDATER="1")
    return env


def mac_box(root, temporary, *, writable=False, test=False):
    launcher = Path("/usr/bin/sandbox-exec")
    require(launcher.is_file(), "isolation_unavailable", "macOS sandbox-exec")
    def boundary(path):
        return "(subpath " + json.dumps(str(path), ensure_ascii=False) + ")"

    writable_paths = [boundary(temporary), '(literal "/dev/null")']
    if writable:
        writable_paths.append(boundary(root))
    rules = ["(version 1)", "(allow default)", "(deny file-write*)",
             "(allow file-write* " + " ".join(writable_paths) + ")",
             "(deny file-write* " + boundary(root / ".git") + ")"]
    if test:
        # Keep the host toolchain usable while denying access to common credential stores.
        credentials = (".ssh", ".config/gh", ".codex", ".claude", ".aws", ".kube", ".gnupg", ".docker")
        protected = [Path.home() / name for name in credentials]
        rules += ["(deny network*)",
                  "(deny file-read-data " + " ".join(map(boundary, protected)) + ")"]
    return [str(launcher), "-p", " ".join(rules)]


class Sandbox:
    def __init__(self, authentication, go_mod_cache=None):
        self.authentication = authentication
        self.go_mod_cache = go_mod_cache
        require(go_mod_cache is None or go_mod_cache.is_dir(), "missing_go_mod_cache", "operator cache")

    def check(self, root, argv):
        observations = {"argv": argv, "exit_code": None}
        try:
            if platform.system() == "Darwin":
                with TemporaryDirectory(prefix="toolkit-check-") as directory:
                    temporary = Path(directory).resolve()
                    env = native_environment(temporary)
                    env.update(HOME=str(temporary), GOCACHE=str(temporary / "go-build"),
                               GOPROXY="off", GOSUMDB="off")
                    if self.go_mod_cache:
                        env["GOMODCACHE"] = str(self.go_mod_cache)
                    launcher = mac_box(root, temporary, test=True)
                    process(launcher + argv, root, env, timeout=180, diagnostic=observations)
            else:
                launcher = box(root, True, False)
                if self.go_mod_cache:
                    launcher += ["--ro-bind", str(self.go_mod_cache), "/go-mod-cache",
                                 "--setenv", "GOMODCACHE", "/go-mod-cache"]
                process(launcher + ["--", *argv], root, {}, timeout=180, diagnostic=observations)
        except Rejection as error:
            return {**observations, "status": "failed", "issue": error.code}
        return {**observations, "status": "passed"}

    def preflight(self, root):
        try:
            if platform.system() == "Darwin":
                with TemporaryDirectory(prefix="toolkit-check-") as directory:
                    launcher = mac_box(root, Path(directory).resolve(), test=True)
                    process(launcher + ["/usr/bin/true"], root, {})
            else:
                process(box(root, False, False) + ["--", "/usr/bin/true"], root, {})
        except Rejection as error:
            raise Rejection("isolation_unavailable", "local sandbox preflight") from error

    def role(self, provider, role, root, prompt):
        require(provider in ("codex", "claude"), "provider_unavailable", provider)
        if platform.system() == "Darwin":
            response = self.native_role(provider, role, root, prompt)
        else:
            response = self.linux_role(provider, role, root, prompt)
        if role == "author":
            return None
        try:
            if provider == "claude":
                # Claude's transport envelope contains timing and cost floats. The verdict does not.
                require(len(response) <= MAX_BYTES, "invalid_input", "provider response size")
                result = json.loads(response.decode("utf-8"), object_pairs_hook=_pairs)
                require(isinstance(result, dict) and result.get("is_error") is False,
                        "process_failed", provider)
                verdict = result.get("structured_output")
                canonical(verdict)
                return verdict
            return parse(response)
        except (ValueError, RecursionError) as error:
            raise Rejection("provider_verdict_missing", provider + "/" + role) from error

    def native_role(self, provider, role, root, prompt):
        author = role == "author"
        with TemporaryDirectory(prefix="toolkit-role-") as directory:
            temporary = Path(directory).resolve()
            env = native_environment(temporary)
            binary = shutil.which(provider, path=env["PATH"])
            require(binary, "provider_unavailable", provider)
            if provider == "codex":
                # Codex applies its own macOS sandbox to tools. Reuse its normal login.
                argv = [binary, "--ask-for-approval", "never", "exec", "--ephemeral",
                        "--ignore-user-config", "-c", "sandbox_workspace_write.network_access=false",
                        "--sandbox", "workspace-write" if author else "read-only"]
                if not author:
                    schema = temporary / "verdict.json"
                    schema.write_text(VERDICT_SCHEMA, encoding="utf-8")
                    argv += ["--output-schema", str(schema)]
                argv += ["-"]
            else:
                argv = mac_box(root, temporary, writable=author) + [
                    binary, "--print", "--setting-sources", "", "--no-chrome",
                    "--permission-mode", "acceptEdits" if author else "default",
                    "--tools", "Read,Glob,Grep,Edit,Write" if author else "Read,Glob,Grep",
                    "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
                    "--no-session-persistence"]
                if not author:
                    argv += ["--output-format", "json", "--json-schema", VERDICT_SCHEMA]
            return process(argv, root, env, prompt.encode(), timeout=900)

    def linux_role(self, provider, role, root, prompt):
        executable = shutil.which(provider)
        require(executable, "provider_unavailable", provider)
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
                         "--skip-git-repo-check"]
                if not author:
                    (home / "verdict.json").write_text(VERDICT_SCHEMA, encoding="utf-8")
                    argv += ["--output-schema", "/home/pilot/verdict.json"]
                argv += ["-"]
            else:
                argv += ["--", str(binary), "--print", "--setting-sources", "user",
                         "--permission-mode", "acceptEdits" if author else "default",
                         "--tools", "Read,Glob,Grep,Edit,Write" if author else "Read,Glob,Grep",
                         "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
                         "--no-session-persistence"]
                if not author:
                    argv += ["--output-format", "json", "--json-schema", VERDICT_SCHEMA]
            return process(argv, root, {}, prompt.encode(), timeout=900)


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
