"""Version-matched texts shared by project installation and role prompts."""

from importlib.resources import files

ROLES = ("planner", "architect", "developer", "test-agent", "reviewer")


def skill(role):
    return files("toolkit").joinpath("skills", "pilot-" + role, "SKILL.md").read_bytes()
