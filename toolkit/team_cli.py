"""Command-line entry points for the team pilot and project skill installation."""

from pathlib import Path
import sys

from . import VERSION, team_plan, team_run
from .team_skills import ROLES, skill
from .strict_json import Rejection, canonical, digest, require

def commands(subparsers):
    skills = subparsers.add_parser("team-install-skills")
    skills.add_argument("--project", required=True, type=Path)
    for name in ("team-plan", "team-select", "team-run"):
        command = subparsers.add_parser(name)
        command.add_argument("--plan", required=True)
        command.add_argument("--profile", required=True)
        if name == "team-select":
            command.add_argument("card")
        if name == "team-run":
            command.add_argument("--repo", required=True)
            command.add_argument("--evidence", required=True)
            command.add_argument("--provider", choices=("codex", "claude"), default="codex")
            command.add_argument("--codex-auth")
            command.add_argument("--claude-auth")
            command.add_argument("--codex-bin", help="absolute path to the Codex executable")
            command.add_argument("--claude-bin", help="absolute path to the Claude Code executable")
            command.add_argument("--go-mod-cache", help="operator-owned read-only module cache for checks")
            command.add_argument("--publish", action="store_true")
            command.add_argument("--owner-acceptance")
            command.add_argument("--resume", help="absolute path to a prior evidence run")
            command.add_argument("cards", nargs="+")


def install(project):
    project = project.resolve(strict=True)
    require(project.is_dir(), "invalid_project", str(project))
    destinations = []
    for client in (".agents", ".claude"):
        for role in ROLES:
            path = project / client / "skills" / ("pilot-" + role) / "SKILL.md"
            require(path.resolve() == path, "unsafe_skill_path", str(path))
            data = skill(role)
            require(not path.exists() or path.read_bytes() == data,
                    "skill_install_conflict", str(path))
            destinations.append((path, data))
    for path, data in destinations:
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            with path.open("xb") as stream:
                stream.write(data)
    return {"version": 1, "skill_version": VERSION, "status": "passed",
            "installed": [str(path) for path, _ in destinations]}


def main(args):
    try:
        if args.command == "team-run":
            result = team_run.run(args)
        elif args.command == "team-install-skills":
            result = install(args.project)
        else:
            plan, profile = team_plan.load(args.plan, args.profile)
            result = {"version": 1, "status": "passed", "plan_digest": digest(plan),
                      "profile_digest": digest(profile)}
            if args.command == "team-select":
                result["card_digest"] = digest(team_plan.select(plan, profile, args.card))
    except Exception as error:
        issue = ({"code": error.code, "subject": error.subject} if isinstance(error, Rejection)
                 else {"code": "filesystem_error" if isinstance(error, OSError) else "adapter_error",
                       "subject": type(error).__name__})
        result = {"version": 1, "status": "blocked", "issue": issue}
    sys.stdout.buffer.write(canonical(result) + b"\n")
    return int(result["status"] != "passed")
