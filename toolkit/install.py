"""Install a standalone Toolkit zipapp at an explicit, unused path."""

import argparse
from pathlib import Path
from zipfile import ZipFile, ZipInfo


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    source = Path(__file__).resolve().parent
    modules = ("__init__.py", "__main__.py", "core.py", "strict_json.py", "pilot.py",
               "team_cli.py", "team_skills.py", "team_plan.py", "team_run.py", "team_adapters.py")
    with ZipFile(args.destination, "x") as archive:
        archive.writestr(ZipInfo("__main__.py"),
                         "import sys\nfrom toolkit.__main__ import main\nsys.exit(main())\n")
        for path in [*(source / name for name in modules), *sorted(source.glob("skills/*/SKILL.md"))]:
            relative = path.relative_to(source).as_posix()
            archive.writestr(ZipInfo(f"toolkit/{relative}"), path.read_bytes())


if __name__ == "__main__":
    main()
