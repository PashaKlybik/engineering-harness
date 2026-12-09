"""Portable manual review attestations over operator-supplied trust."""

import base64
import binascii
import re
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from . import core
from .strict_json import Rejection, canonical, digest, require

NAMESPACE = "engineering-harness-review-v1"
ROLE = "review-approver"


def _principal(value):
    require(type(value) is str and re.fullmatch(r"[a-z0-9][a-z0-9._:-]*", value),
            "invalid_input", "canonical principal ID")


def _context(context):
    core.v1(context)
    core.fields(context, "version project target revision authors reviewer approver "
                "required_scope valid_from valid_until", "review context")
    for name in ("project", "revision"):
        core.identifier(context[name], name)
    core._target(context["target"])
    for name in ("authors", "required_scope"):
        core.unique_ids(context[name], name, nonempty=True)
    for name in ("valid_from", "valid_until"):
        core.timestamp(context[name], name)
    require(context["valid_from"] < context["valid_until"], "invalid_input", "review window")
    for author in context["authors"]:
        _principal(author)
    for name in ("reviewer", "approver"):
        _principal(context[name])
        require(context[name] not in context["authors"], "not_independent", name)


def template(context):
    _context(context)
    return {
        "version": 1, "project": context["project"], "target": context["target"].copy(),
        "context_digest": digest(context),
        "review": {
            "scope": context["required_scope"].copy(),
            "checks": [{"scope": item, "action": "", "evidence": ""}
                       for item in context["required_scope"]],
            "findings": "",
            "verdict": "",
        },
    }


def _report(report, context):
    expected = template(context)
    core.v1(report)
    core.fields(report, "version project target context_digest review", "review report")
    for name in ("project", "target", "context_digest"):
        require(report[name] == expected[name], "stale", name)

    content = report["review"]
    core.fields(content, "scope checks findings verdict", "review content")
    core.unique_ids(content["scope"], "scope", nonempty=True)
    require(set(context["required_scope"]) <= set(content["scope"]),
            "coverage_insufficient", "review scope")
    require(type(content["checks"]) is list and content["checks"], "incomplete", "checks")
    covered = set()
    for check in content["checks"]:
        core.fields(check, "scope action evidence", "review check")
        for name in ("scope", "action", "evidence"):
            require(type(check[name]) is str and check[name].strip(), "incomplete", name)
        covered.add(check["scope"])
    require(covered == set(content["scope"]), "coverage_insufficient", "checks")
    require(type(content["findings"]) is str and content["findings"].strip(),
            "incomplete", "findings")
    require(content["verdict"] in ("pass", "fail", "inconclusive"), "incomplete", "verdict")


def _key(registry, approver):
    core.v1(registry)
    core.fields(registry, "version entries", "review key registry")
    entries = registry["entries"]
    require(type(entries) is dict, "invalid_input", "registry entries")
    seen = set()
    for identity, entry in entries.items():
        _principal(identity)
        core.fields(entry, "role public_key", "key entry")
        core.identifier(entry["role"], "key role")
        key = entry["public_key"]
        # Accept a single canonical OpenSSH Ed25519 public key, with no options or comment.
        require(type(key) is str and re.fullmatch(r"ssh-ed25519 [A-Za-z0-9+/]{68}", key),
                "invalid_input", "Ed25519 public key")
        blob = base64.b64decode(key.split()[1])
        require(blob.startswith(b"\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20"),
                "invalid_input", "Ed25519 key format")
        require(blob not in seen, "unverified_origin", "key assigned to multiple identities")
        seen.add(blob)
    entry = entries.get(approver)
    require(entry is not None and entry["role"] == ROLE, "unverified_origin", "review approver")
    return entry["public_key"]


def _ssh(operation, args, data):
    try:
        result = subprocess.run(["ssh-keygen", "-Y", operation, *args], input=data,
                                capture_output=True, timeout=30, check=False)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise Rejection("unverified_origin", "ssh-keygen unavailable") from error
    require(result.returncode == 0, "unverified_origin", "review signature")
    return result.stdout


def _window(context, issued_at, at):
    core.timestamp(issued_at, "approval time")
    core.timestamp(at, "check time")
    require(context["valid_from"] <= issued_at <= at < context["valid_until"],
            "stale", "review window")


def sign(report, context, registry, private_key, at):
    _report(report, context)
    _window(context, at, at)
    _key(registry, context["approver"])
    payload = core.seal({"report": report, "approved_at": at})
    signature = _ssh("sign", ["-n", NAMESPACE, "-f", private_key], canonical(payload))
    bundle = {"version": 1, "approval": payload, "signature": signature.decode("ascii")}
    verify(bundle, context, registry, at)
    return bundle


def verify(bundle, context, registry, at):
    core.v1(bundle)
    core.fields(bundle, "version approval signature", "review bundle")
    payload = bundle["approval"]
    body = core.unseal(payload)
    core.fields(body, "report approved_at", "review approval")
    report = body["report"]
    _report(report, context)
    _window(context, body["approved_at"], at)
    key = _key(registry, context["approver"])
    signature = bundle["signature"]
    require(type(signature) is str and len(signature) <= 4096 and re.fullmatch(
        r"-----BEGIN SSH SIGNATURE-----\n(?:[A-Za-z0-9+/=]+\n)+-----END SSH SIGNATURE-----\n",
        signature), "unverified_origin", "review signature format")
    # OpenSSH may ignore extra bytes in an armored signature. Require that the
    # decoded object contains exactly one complete SSHSIG.
    try:
        encoded = "".join(signature.splitlines()[1:-1])
        raw = base64.b64decode(encoded, validate=True)
    except binascii.Error as error:
        raise Rejection("unverified_origin", "review signature encoding") from error
    require(base64.b64encode(raw).decode() == encoded and raw.startswith(b"SSHSIG\0\0\0\1"),
            "unverified_origin", "review signature encoding")
    cursor = 10
    for _ in range(5):  # public key, namespace, reserved, hash algorithm, signature
        require(cursor + 4 <= len(raw), "unverified_origin", "review signature length")
        cursor += 4 + int.from_bytes(raw[cursor:cursor + 4], "big")
    require(cursor == len(raw), "unverified_origin", "review signature length")

    try:
        with TemporaryDirectory() as directory:
            allowed = Path(directory) / "allowed_signers"
            allowed.write_text(f'{ROLE} namespaces="{NAMESPACE}" {key}\n', encoding="ascii")
            detached = Path(directory) / "review.sig"
            detached.write_text(signature, encoding="ascii")
            _ssh("verify", ["-f", str(allowed), "-I", ROLE, "-n", NAMESPACE,
                            "-s", str(detached)], canonical(payload))
    except OSError as error:
        raise Rejection("unverified_origin", "signature verification files") from error

    verdict = report["review"]["verdict"]
    return {
        "version": 1, "trust": "local-review", "status": "applicable" if verdict == "pass" else "hold",
        "verdict": verdict, "project": context["project"], "target": context["target"],
        "review_id": payload["digest"], "context_digest": report["context_digest"],
        "reviewer": context["reviewer"], "approver": context["approver"], "checked_at": at,
    }
