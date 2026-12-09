"""Install a standalone Toolkit zipapp at an explicit, unused path."""

import argparse
from pathlib import Path
from zipfile import ZipFile, ZipInfo


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    source = Path(__file__).resolve().parent
    with ZipFile(args.destination, "x") as archive:
        # ZipInfo uses a fixed timestamp, so identical sources produce identical archives.
        archive.writestr(ZipInfo("__main__.py"),
                         "import sys\nfrom toolkit.__main__ import main\nsys.exit(main())\n")
        for name in ("__init__.py", "__main__.py", "core.py", "strict_json.py", "pilot.py"):
            archive.writestr(ZipInfo(f"toolkit/{name}"), (source / name).read_bytes())


if __name__ == "__main__":
    main()
