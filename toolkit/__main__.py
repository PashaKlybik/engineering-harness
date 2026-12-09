"""CLI entry point. Every successful write emits one JSON document."""

import argparse
import sys

from . import VERSION, core
from .strict_json import MAX_BYTES, Rejection, canonical, read


def main():
    parser = argparse.ArgumentParser(prog="python3 -m toolkit")
    parser.add_argument("--version", action="version", version=VERSION)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("package").add_argument("request")
    commands.add_parser("history").add_argument("evidence")
    for name in ("preflight", "applicable"):
        command = commands.add_parser(name)
        command.add_argument("package")
        if name == "applicable":
            command.add_argument("evidence")
        command.add_argument("--materials", required=True)
        command.add_argument("--demo-trust", required=True)
        command.add_argument("--at", type=int, required=True, help="check time in Unix seconds")

    args = parser.parse_args()
    try:
        if args.command == "package":
            result = core.package(read(args.request))
        elif args.command == "history":
            evidence = read(args.evidence)
            record = core.history(evidence)
            result = {"version": 1, "trust": "demo", "status": "historical",
                      "applicability": "unchecked", "evidence_id": evidence["digest"],
                      "record": record}
        else:
            inputs = (read(args.package), read(args.materials), read(args.demo_trust), args.at)
            if args.command == "preflight":
                result = core.preflight(*inputs)
            else:
                result = {"version": 1, "trust": "demo", "status": "applicable",
                          **core.applicable(read(args.evidence), *inputs)}
        data = canonical(result)
        sys.stdout.buffer.write(data + (b"\n" if len(data) < MAX_BYTES else b""))
        return 0
    except Rejection as error:
        result = {"version": 1, "trust": "demo", "status": "hold", "code": error.code,
                  "subject": error.subject}
        sys.stdout.buffer.write(canonical(result) + b"\n")
        return 1


if __name__ == "__main__":
    sys.exit(main())
