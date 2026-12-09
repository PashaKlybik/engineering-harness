"""CLI entry point. Every successful write emits one JSON document."""

import argparse
import json
import sys

from . import VERSION, core, review
from .strict_json import MAX_BYTES, Rejection, canonical, read, require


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

    commands.add_parser("review-template").add_argument("--context", required=True)
    for name in ("review-sign", "review-verify"):
        command = commands.add_parser(name)
        command.add_argument("artifact")
        command.add_argument("--context", required=True)
        command.add_argument("--keys", required=True)
        command.add_argument("--at", type=int, required=True, help="Unix seconds")
        if name == "review-sign":
            command.add_argument("--key", required=True, help="OpenSSH private key path")

    args = parser.parse_args()
    is_review = args.command.startswith("review-")
    try:
        if args.command == "review-template":
            result = review.template(read(args.context))
        elif is_review:
            artifact, context, registry = (read(path) for path in
                                           (args.artifact, args.context, args.keys))
            if args.command == "review-sign":
                result = review.sign(artifact, context, registry, args.key, args.at)
            else:
                result = review.verify(artifact, context, registry, args.at)
        elif args.command == "package":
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
        if args.command == "review-template":
            data = json.dumps(result, ensure_ascii=False, indent=2).encode("utf-8")
            require(len(data) <= MAX_BYTES, "invalid_input", "review template byte limit")
        else:
            data = canonical(result)
        sys.stdout.buffer.write(data + (b"\n" if len(data) < MAX_BYTES else b""))
        return int(args.command == "review-verify" and result["status"] == "hold")
    except Rejection as error:
        result = {"version": 1, "trust": "local-review" if is_review else "demo",
                  "status": "hold", "code": error.code,
                  "subject": error.subject}
        sys.stdout.buffer.write(canonical(result) + b"\n")
        return 1


if __name__ == "__main__":
    sys.exit(main())
