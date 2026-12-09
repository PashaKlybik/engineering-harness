"""One-shot execution of an explicit selection of approved cards."""

from datetime import datetime, timezone
import os
from pathlib import Path
import re
from uuid import uuid4

from . import VERSION, pilot, team_plan
from .team_skills import skill
from .strict_json import Rejection, canonical, digest, read, require
from .team_adapters import GitHub, Sandbox


def utc():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def branch_for(key):
    return "pilot/" + key.lower()


def check_statuses(ids, checks):
    return [{"check": name, "status": result["status"], "exit_code": result["exit_code"]}
            for name, result in zip(ids, checks)]


def outside(path, source):
    path = Path(path).resolve()
    require(not path.is_relative_to(source.root), "untrusted_location", str(path))
    common = Path(os.fsdecode(source.git("rev-parse", "--path-format=absolute",
                                        "--git-common-dir")).strip()).resolve()
    require(not path.is_relative_to(common), "untrusted_location", str(path))
    return path


def clone(source, destination, revision, branch=None):
    source.commit(revision)
    source.git("init", "--quiet", "--object-format=sha1", "--template=", "--", str(destination))
    checkout = pilot.Checkout(destination, isolated_git=True)
    checkout.git("fetch", "--quiet", "--no-tags", str(source.root), revision)
    checkout.commit(revision)
    target = ("-c", branch) if branch else ("--detach",)
    checkout.git("-c", "core.hooksPath=/dev/null", "switch", *target, revision)
    checkout.exact_clean(revision)
    return checkout


class Journal:
    def __init__(self, path, plan, profile, selection):
        self.path = path
        self.report = {"version": 1, "toolkit_version": VERSION, "skill_version": VERSION,
                       "run": path.name, "plan_revision": plan["revision"], "plan_digest": digest(plan),
                       "profile_revision": profile["revision"], "profile_digest": digest(profile),
                       "started_at": utc(), "status": "running", "evidence": str(path),
                       "cards": [{"card": key, "status": "pending"} for key in selection]}
        self.write()

    def write(self):
        target = self.path / "report.json"
        temporary = self.path / "report.tmp"
        temporary.write_bytes(canonical(self.report) + b"\n")
        temporary.replace(target)

    def summary(self):
        rows = ["# Итог командного пилота", "",
                f"- Попытка {self.report['run']}",
                f"- Статус {self.report['status']}",
                f"- Начало {self.report['started_at']}",
                f"- Завершение {self.report['finished_at']}", ""]
        for entry in self.report["cards"]:
            rows += [f"## {entry['card']}", "", f"- Статус {entry['status']}"]
            for key, label in (("base_sha", "Base"), ("head_sha", "Head"), ("pr", "PR"),
                               ("manual_decision", "Ручное решение")):
                if entry.get(key):
                    rows.append(f"- {label} {entry[key]}")
            if entry.get("issue"):
                rows.append(f"- Причина {entry['issue']['code']}")
            for previous in entry.get("closed_prs", []):
                rows.append(f"- Закрытая попытка {previous['pr']}")
            rows.append("")
        rows += ["[Журнал и ссылки на доказательства](report.json)", ""]
        (self.path / "report.md").write_text("\n".join(rows), encoding="utf-8")

    def phase(self, entry, name, operation, provider=None, role=None):
        event = {"phase": name, "started_at": utc(), "status": "running"}
        if provider:
            event.update(provider=provider, role=role)
        entry["phases"].append(event)
        self.write()
        try:
            result = operation()
        except (Exception, KeyboardInterrupt):
            event["status"] = "blocked"
            raise
        else:
            event["status"] = ("blocked" if isinstance(result, dict) and
                               (result.get("status") == "blocked" or result.get("verdict") == "blocked")
                               else "passed")
            return result
        finally:
            event["finished_at"] = utc()
            self.write()

    def evidence(self, directory, name, data):
        path = directory / (name + ".json")
        path.write_bytes(canonical(data) + b"\n")
        return str(path)


class PilotRun:
    def __init__(self, args, source, plan, profile, journal):
        self.args, self.source, self.plan, self.profile = args, source, plan, profile
        self.journal = journal
        self.remote = "https://github.com/" + profile["repository"] + ".git"
        origin = source.git("remote", "get-url", "origin").decode().strip()
        require(origin in (self.remote, self.remote[:-4],
                           "git@github.com:" + profile["repository"] + ".git",
                           "ssh://git@github.com/" + profile["repository"] + ".git"),
                "wrong_origin", profile["repository"])
        self.github = GitHub(profile["repository"], source.root, profile["branch"])
        authentication = {provider: outside(path, source) for provider, path in
                          (("codex", args.codex_auth), ("claude", args.claude_auth)) if path}
        binaries = {}
        for provider, path in (("codex", args.codex_bin), ("claude", args.claude_bin)):
            if path:
                require(Path(path).is_absolute(), "invalid_provider_path", provider)
                binaries[provider] = outside(path, source)
        self.sandbox = Sandbox(authentication, outside(args.go_mod_cache, source)
                               if args.go_mod_cache else None, binaries)
        require(not args.publish or profile["publish"], "publication_not_allowed", "trusted profile")

    def git_remote(self, checkout, *args):
        return checkout.git("-c", "credential.helper=!gh auth git-credential",
                            "-c", "core.hooksPath=/dev/null", *args,
                            failure="github_" + args[0].replace("-", "_") + "_failed")

    def fresh_base(self, checkout, base):
        self.git_remote(checkout, "fetch", "--no-tags", self.remote,
                        "refs/heads/" + self.profile["branch"])
        tip = checkout.git("rev-parse", "FETCH_HEAD").decode().strip()
        checkout.git("merge-base", "--is-ancestor", base, tip, failure="base_not_on_target")
        return tip

    def publication(self, key):
        first = branch_for(key)
        branch = first
        closed = []
        active = None
        prior_number = 0
        pr = self.github.find(branch)
        while pr:
            number = pr["number"]
            require(number > prior_number, "invalid_github_response", branch)
            if pr["state"] == "CLOSED":
                closed.append({"branch": branch, "pr": pr["url"]})
            else:
                require(active is None, "ambiguous_pr", key)
                active = (branch, pr)
            prior_number = number
            branch = f"{first}-retry-{number}"
            pr = self.github.find(branch)
        if active:
            branch, pr = active
        return branch, pr, closed

    def dependency(self, checkout, base, key, entry):
        branch, pr, _ = self.publication(key)
        entry["manual_decision"] = pr["url"] if pr else "GitHub " + branch
        require(pr and pr["state"] == "MERGED" and pr["mergeCommit"],
                "dependency_not_merged", key)
        head = pr["headRefOid"]
        author = pr.get("author")
        require(isinstance(author, dict) and isinstance(author.get("login"), str)
                and author["login"] and pilot._sha(head), "invalid_github_response", branch)
        author = author["login"]
        approvals = self.github.manual_approvals(pr, head, author)
        require(approvals, "dependency_manual_review_missing", key)
        merge = pr["mergeCommit"]["oid"]
        tip = self.fresh_base(checkout, base)
        checkout.git("merge-base", "--is-ancestor", merge, tip, failure="dependency_missing_on_target")
        checkout.git("merge-base", "--is-ancestor", merge, base, failure="dependency_missing_from_base")
        return {"card": key, "pr": pr["url"], "head_sha": head, "merge_sha": merge, "target_sha": tip}

    def verdict(self, provider, role, checkout, head, material, phase):
        instructions = {
            "probe": "Confirm fresh session access by returning the supplied SHA in the required JSON.",
            "test-agent": "Inspect the exact commit, test coverage and observed checks. "
                          "Return blocked if the criteria or evidence are insufficient.",
            "reviewer": "Review the base-to-head diff and every criterion independently. "
                        "Return blocked if you find a defect or cannot verify a criterion.",
        }
        prompt = (instructions[role] + "\nReturn only JSON with keys verdict (pass or blocked), "
                  "sha (the exact supplied SHA), and summary (a nonempty reason). "
                  "Use read-only inspection. Do not copy credentials.\n" +
                  (skill(role).decode() + "\n" if role != "probe" else "") +
                  canonical({"sha": head, **material}).decode())
        result = phase(role, lambda: self.sandbox.role(provider, role, checkout.root, prompt),
                       provider, role)
        require(isinstance(result, dict) and set(result) == {"verdict", "sha", "summary"} and
                result["sha"] == head and result["verdict"] in ("pass", "blocked") and
                isinstance(result["summary"], str) and result["summary"].strip(),
                "invalid_role_verdict", provider + "/" + role)
        checkout.exact_clean(head)
        return result

    def verify_pr(self, checkout, branch, config, head, pr):
        require(pr["state"] == "OPEN" and pr["headRefOid"] == head, "pr_head_changed", branch)
        self.git_remote(checkout, "fetch", "--no-tags", self.remote, "refs/pull/%d/head" % pr["number"])
        observed = checkout.git("rev-parse", "FETCH_HEAD").decode().strip()
        require(observed == head, "pr_head_changed", branch)
        checkout.git("switch", "--detach", observed)
        report = pilot.verify(checkout.root, config, observed, pr["url"], runner=self.sandbox.check)
        current = self.github.find(branch)
        require(current and current["state"] == "OPEN" and current["headRefOid"] == head,
                "pr_head_changed", branch)
        return report

    def card(self, entry):
        key = entry["card"]
        journal = self.journal
        directory = journal.path / key
        directory.mkdir(mode=0o700)
        branch = branch_for(key)
        entry.update(status="running", attempt=directory.parent.name, started_at=utc(),
                     branch=branch, phases=[], artifacts={}, head_sha=None, pr=None,
                     manual_decision=None)
        journal.write()

        def phase(name, operation, provider=None, role=None):
            return journal.phase(entry, name, operation, provider, role)

        card = phase("select", lambda: team_plan.select(self.plan, self.profile, key))
        base = card["base_sha"]
        entry.update(card_revision=card["revision"], card_digest=digest(card), base_sha=base,
                     criticality=card["criticality"], classified_by=card["classified_by"],
                     analysis_status="manual_evidence_only" if card["kind"] == "analytics" else None)
        config = directory / "pilot-config.json"
        task = team_plan.legacy_task(key, card, self.profile, config)
        candidate = phase("checkout", lambda: clone(self.source, directory / "candidate", base, branch))
        phase("prepare", lambda: pilot.prepare(candidate.root, config))
        phase("isolation", lambda: self.sandbox.preflight(candidate.root))
        if self.args.publish:
            entry["target_sha"] = phase("target", lambda: self.fresh_base(candidate, base))
        entry["dependencies"] = []
        for dependency in card["dependencies"]:
            evidence = phase("dependency", lambda: self.dependency(candidate, base, dependency, entry))
            entry["dependencies"].append(evidence)
            entry["manual_decision"] = None
        if card["kind"] == "contract":
            def contract_status():
                key = card["contract"]
                return self.github.contract(key, self.profile["contracts"][key])
            entry["contract_status_sha"] = phase("contract", contract_status)

        provider = self.args.provider
        reviewers = ("codex", "claude") if card["criticality"] != "ordinary" else (provider,)
        for reviewer in reviewers:
            if card["criticality"] != "ordinary":
                verdict = self.verdict(reviewer, "probe", candidate, base, {}, phase)
                require(verdict["verdict"] == "pass", "provider_readiness_blocked", reviewer)
        pr = None
        if self.args.publish:
            branch, pr, closed = phase("lookup_pr", lambda: self.publication(key))
            entry.update(branch=branch, closed_prs=closed)
            if branch != branch_for(key):
                phase("retry_branch", lambda: candidate.git("branch", "-m", branch))
        if pr:
            entry["pr"] = pr["url"]
            require(pr["state"] == "OPEN" and pilot._sha(pr["headRefOid"]),
                    "existing_pr_unavailable", branch)
        matches = []
        if self.args.resume:
            prior_root = outside(self.args.resume, self.source)
            prior = read(prior_root / "report.json")
            require(isinstance(prior, dict) and isinstance(prior.get("cards"), list)
                    and all(isinstance(item, dict) for item in prior["cards"]),
                    "resume_mismatch", key)
            matches = [item for item in prior["cards"] if item.get("card") == key]
            require(prior.get("plan_digest") == digest(self.plan) and len(matches) == 1
                    and pilot._sha(matches[0].get("head_sha")), "resume_mismatch", key)
            head = matches[0]["head_sha"]
            require(not pr or pr["headRefOid"] == head, "pr_head_changed", branch)
            entry["resumed_from"] = str(prior_root)
            candidate.git("fetch", "--no-tags", str(prior_root / key / "candidate"), head)
            candidate.git("reset", "--hard", head)
        elif pr:
            head = pr["headRefOid"]
            self.git_remote(candidate, "fetch", "--no-tags", self.remote, "refs/pull/%d/head" % pr["number"])
            candidate.git("reset", "--hard", head)
        else:
            prompt = ("Implement this approved card. Edit the listed paths only. "
                      "Do not commit, publish, or modify the test policy.\n" +
                      skill("developer").decode() + "\n" +
                      canonical({"goal": card["goal"], "paths": card["paths"],
                                 "acceptance": card["acceptance"], "base_sha": base}).decode())
            phase("author", lambda: self.sandbox.role(provider, "author", candidate.root, prompt),
                  provider, "author")
            candidate.git("add", "--all")
            candidate.git("-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false",
                          "-c", "user.name=Toolkit Pilot", "-c", "user.email=pilot@localhost",
                          "commit", "--allow-empty", "-m", key)
            head = candidate.head()
        entry["head_sha"] = head
        candidate.exact_clean(head)
        review_checkout = clone(candidate, directory / "inspection", head)
        observed = phase("scope_and_tests", lambda: pilot.observe(
            review_checkout.root, task, head, runner=self.sandbox.check))
        entry["artifacts"]["checks"] = journal.evidence(directory, "checks", observed)
        require(observed["status"] == "passed", observed["issue"]["code"] if observed["issue"]
                else "check_failed", key)
        material = {"base_sha": base, "paths": card["paths"], "acceptance": card["acceptance"],
                    "checks": check_statuses(card["checks"], observed["checks"])}
        for role, executor in [("test-agent", provider), *(("reviewer", r) for r in reviewers)]:
            verdict = self.verdict(executor, role, review_checkout, head, material, phase)
            label = role + "-" + executor
            # Keep the short actionable reason in private evidence, separate from the run index.
            entry["artifacts"][label] = journal.evidence(
                directory, label, {"sha": head, "provider": executor, "role": role,
                                   "verdict": verdict["verdict"],
                                   "summary": " ".join(verdict["summary"].split())[:1200]})
            require(verdict["verdict"] == "pass", "independent_review_blocked", label)
        if card["criticality"] == "financial-critical":
            entry["manual_decision"] = "owner acceptance for " + head
        if self.args.publish:
            if card["criticality"] == "financial-critical":
                require(self.args.owner_acceptance, "owner_acceptance_missing", head)
                approval = read(outside(self.args.owner_acceptance, self.source))
                require(approval == {"version": 1, "card": key, "sha": head,
                                     "owner": self.profile["repository"].split("/")[0],
                                     "decision": "accepted", "review_run": entry.get("resumed_from")},
                        "owner_acceptance_mismatch", head)
                require(entry.get("resumed_from"), "owner_acceptance_requires_prior_reviews", head)
                prior_entry = matches[0]
                required = {"reviewer-codex", "reviewer-claude"}
                require(prior_entry["status"] in ("local_passed", "blocked"),
                        "prior_reviews_missing", head)
                for label in sorted(required):
                    evidence = read(prior_root / key / (label + ".json"))
                    expected = {"sha": head, "provider": label.removeprefix("reviewer-"),
                                "role": "reviewer", "verdict": "pass"}
                    require(isinstance(evidence, dict) and expected.items() <= evidence.items(),
                            "prior_reviews_missing", head)
                entry["artifacts"]["owner_acceptance"] = journal.evidence(directory, "owner-acceptance", approval)
            if card["kind"] == "contract":
                require(phase("recheck_contract", contract_status) == entry["contract_status_sha"],
                        "contract_status_changed", key)
            if not pr:
                ref = "refs/heads/" + branch
                def push():
                    current = self.git_remote(candidate, "ls-remote", self.remote, ref).split()
                    if current:
                        require(current[0].decode() == head, "existing_branch_changed", branch)
                    else:
                        self.git_remote(candidate, "push", "--force-with-lease=" + ref + ":",
                                        self.remote, head + ":" + ref)
                phase("push", push)
                phase("open_pr", lambda: self.github.create(branch, key + " " + card["goal"]))
                pr = phase("read_pr_head", lambda: self.github.find(branch))
            require(pr is not None, "pr_not_found", branch)
            entry["pr"] = pr["url"]
            entry["manual_decision"] = pr["url"]
            observed = phase("pilot-verify", lambda: self.verify_pr(
                review_checkout, branch, config, head, pr))
            entry["artifacts"]["pr_checks"] = journal.evidence(directory, "pr-checks", observed)
            template = directory / "github-review.md"
            public_report = {**observed,
                             "checks": check_statuses(card["checks"], observed["checks"])}
            template.write_text(pilot.markdown(public_report), encoding="utf-8")
            entry["artifacts"]["github_review"] = str(template)
            require(observed["status"] == "passed", "pr_verification_failed", key)
        entry["status"] = "pr_open" if self.args.publish else "local_passed"


def run(args):
    source = pilot.Checkout(args.repo, isolated_git=True)
    plan_path, profile_path = (outside(path, source) for path in (args.plan, args.profile))
    plan, profile = team_plan.load(plan_path, profile_path)
    require(1 <= len(args.cards) <= 3 and len(set(args.cards)) == len(args.cards)
            and all(re.fullmatch(r"T-[1-9][0-9]*", key) for key in args.cards),
            "invalid_selection", "select one card or an ordered list of two or three distinct cards")
    for index, key in enumerate(args.cards):
        dependencies = plan["cards"].get(key, {}).get("dependencies", [])
        require(not set(dependencies).intersection(args.cards[index + 1:]),
                "selection_out_of_order", key)
    require(len(args.cards) == 1 or args.publish, "series_requires_pr", "series advances after PR")
    root = outside(args.evidence, source)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock = root / ".active"
    try:
        lock.mkdir(mode=0o700)
    except FileExistsError as error:
        raise Rejection("pilot_already_active", str(lock)) from error
    try:
        path = root / ("run-" + uuid4().hex)
        path.mkdir(mode=0o700)
        journal = Journal(path, plan, profile, args.cards)
        try:
            workflow = PilotRun(args, source, plan, profile, journal)
            for entry in journal.report["cards"]:
                workflow.card(entry)
                entry["finished_at"] = utc()
                journal.write()
            journal.report["status"] = "passed"
        except (Exception, KeyboardInterrupt) as error:
            issue = ({"code": error.code, "subject": error.subject} if isinstance(error, Rejection)
                     else {"code": "interrupted" if isinstance(error, KeyboardInterrupt)
                           else "adapter_error", "subject": type(error).__name__})
            journal.report.update(status="blocked", issue=issue)
            for entry in journal.report["cards"]:
                if entry["status"] == "running":
                    entry.update(status="blocked", finished_at=utc(), issue=issue)
                elif entry["status"] == "pending":
                    entry.update(status="not_started", issue=issue)
        journal.report["finished_at"] = utc()
        journal.write()
        journal.summary()
        return journal.report
    finally:
        lock.rmdir()
