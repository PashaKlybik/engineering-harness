"""Deterministic Preflight and applicability over explicit demo inputs."""

import re

from .strict_json import MAX_INT, digest, require

# The demo trust fixture allowlists the original deterministic producer bytes.
DEMO_PRODUCER_VERSION = "0.1.0"

MODE_CHECKS = {
    "scaffold": ("foundation",),
    "function": ("foundation", "specification", "contract"),
}
COMMON_CHECKS = ("plan", "scope", "dependencies", "manifest", "target")
ORIGIN = "local-demo-preflight"


def fields(value, names, subject):
    require(type(value) is dict and value.keys() == set(names.split()),
            "invalid_input", subject)


def v1(value):
    require(type(value) is dict and type(value.get("version")) is int
            and value["version"] == 1, "unsupported_version", "document version")


def identifier(value, subject):
    require(type(value) is str and bool(value.strip()), "invalid_input", subject)


def hex_value(value, length, subject):
    require(type(value) is str and re.fullmatch(r"[0-9a-f]{%d}" % length, value),
            "invalid_input", subject)


def timestamp(value, subject):
    require(type(value) is int and 0 <= value <= MAX_INT, "invalid_input", subject)


def unique_ids(value, subject, *, nonempty=False):
    require(type(value) is list and (value or not nonempty), "invalid_input", subject)
    for item in value:
        identifier(item, subject)
    require(len(value) == len(set(value)), "invalid_input", subject)


def seal(body):
    return {"version": 1, "digest": digest(body), "body": body}


def unseal(envelope):
    v1(envelope)
    fields(envelope, "version digest body", "envelope")
    hex_value(envelope["digest"], 64, "envelope digest")
    require(digest(envelope["body"]) == envelope["digest"], "digest_mismatch", "envelope")
    return envelope["body"]


def _target(target):
    fields(target, "algorithm oid", "target")
    require(target["algorithm"] in ("git-sha1", "git-sha256"), "invalid_input", "target algorithm")
    hex_value(target["oid"], 40 if target["algorithm"] == "git-sha1" else 64, "target oid")


def package(request):
    v1(request)
    fields(request, "version project task role purpose profile_revision policy_revision "
           "status_revision mode plan target dependencies manifest", "request")
    for name in ("project", "task", "role", "purpose", "profile_revision",
                 "policy_revision", "status_revision"):
        identifier(request[name], name)
    require(type(request["mode"]) is str and request["mode"] in MODE_CHECKS,
            "invalid_input", "mode")

    plan = request["plan"]
    fields(plan, "revision goal scope justification", "plan")
    identifier(plan["revision"], "plan revision")
    identifier(plan["goal"], "plan goal")
    unique_ids(plan["scope"], "scope", nonempty=True)
    require(type(plan["justification"]) is str, "invalid_input", "scope justification")
    require(len(plan["scope"]) == 1 or plan["justification"].strip(),
            "scope_unjustified", "plan")

    _target(request["target"])

    unique_ids(request["dependencies"], "dependencies")
    manifest = request["manifest"]
    require(type(manifest) is dict and manifest, "incomplete", "manifest")
    for name, reference in sorted(manifest.items()):
        identifier(name, "material ID")
        fields(reference, "revision digest", "material reference")
        identifier(reference["revision"], name)
        hex_value(reference["digest"], 64, name)
    return seal(request)


def _policy(trust):
    v1(trust)
    fields(trust, "version kind policy issued", "demo trust fixture")
    require(trust["kind"] == "demo", "unverified_origin", "demo trust fixture")
    policy = trust["policy"]
    fields(policy, "profile_revision policy_revision status_revision valid_from valid_until ttl "
           "approved_package normative dependencies", "demo policy")
    for name in ("profile_revision", "policy_revision", "status_revision"):
        identifier(policy[name], name)
    for name in ("valid_from", "valid_until", "ttl"):
        timestamp(policy[name], name)
    require(policy["valid_from"] < policy["valid_until"] and policy["ttl"] > 0,
            "invalid_input", "policy time window")
    hex_value(policy["approved_package"], 64, "approved package digest")
    for name, statuses in (("normative", ("approved", "draft", "revoked")),
                           ("dependencies", ("ready", "pending", "revoked"))):
        require(type(policy[name]) is dict, "invalid_input", name)
        for key, status in sorted(policy[name].items()):
            identifier(key, name)
            require(status in statuses, "status_unknown", key)
    require(type(trust["issued"]) is dict, "invalid_input", "issued registry")
    for record_digest, state in sorted(trust["issued"].items()):
        hex_value(record_digest, 64, "issued digest")
        require(state in ("issued", "revoked"), "status_unknown", "issued record")
    return policy


def _check_inputs(envelope, materials, policy, at):
    request = unseal(envelope)
    package(request)
    timestamp(at, "check time")
    require(policy["valid_from"] <= at < policy["valid_until"], "stale", "policy time window")
    required = MODE_CHECKS[request["mode"]]
    for name in required:
        status = policy["normative"].get(name)
        require(status != "revoked", "revoked", name)
        require(status is not None, "status_unknown", name)
        require(status == "approved", "approval_missing", name)

    for name in ("profile_revision", "policy_revision", "status_revision"):
        require(request[name] == policy[name], "stale", name)
    require(envelope["digest"] == policy["approved_package"], "approval_missing", "exact package")

    require(set(request["dependencies"]) == policy["dependencies"].keys(),
            "dependency_unresolved", "dependency set")
    for name, status in sorted(policy["dependencies"].items()):
        require(status != "revoked", "revoked", name)
        require(status == "ready", "dependency_not_ready", name)

    v1(materials)
    fields(materials, "version entries", "materials")
    entries = materials["entries"]
    require(type(entries) is dict, "invalid_input", "material entries")
    for name, reference in sorted(request["manifest"].items()):
        require(name in entries, "missing_artifact", name)
        entry = entries[name]
        fields(entry, "revision content", "material entry")
        require(entry["revision"] == reference["revision"], "stale", name)
        require(digest(entry["content"]) == reference["digest"], "digest_mismatch", name)
    return request, list(COMMON_CHECKS + required)


def _record(envelope, request, checks, policy, at):
    return {
        "version": 1, "producer_version": DEMO_PRODUCER_VERSION, "operation": "preflight",
        "verdict": "pass", "completion": "complete", "origin": ORIGIN,
        "package_digest": envelope["digest"], "policy_digest": digest(policy),
        "target": request["target"], "mode": request["mode"],
        "issued_at": at, "expires_at": min(at + policy["ttl"], policy["valid_until"]),
        "coverage": checks,
    }


def preflight(envelope, materials, trust, at):
    policy = _policy(trust)
    request, checks = _check_inputs(envelope, materials, policy, at)
    return seal(_record(envelope, request, checks, policy, at))


def history(evidence):
    record = unseal(evidence)
    v1(record)
    fields(record, "version producer_version operation verdict completion origin package_digest "
           "policy_digest target mode issued_at expires_at coverage", "Preflight record")
    for name in ("producer_version", "origin"):
        identifier(record[name], name)
    require(record["operation"] == "preflight", "unsupported_version", "operation")
    require(record["verdict"] in ("pass", "fail", "inconclusive"), "invalid_input", "verdict")
    require(record["completion"] in ("complete", "partial", "interrupted"),
            "invalid_input", "completion")
    require(type(record["mode"]) is str and record["mode"] in MODE_CHECKS,
            "invalid_input", "mode")
    for name in ("package_digest", "policy_digest"):
        hex_value(record[name], 64, name)
    _target(record["target"])
    unique_ids(record["coverage"], "coverage")
    timestamp(record["issued_at"], "issued time")
    timestamp(record["expires_at"], "expiry time")
    require(record["issued_at"] < record["expires_at"], "invalid_input", "record time window")
    return record


def applicable(evidence, envelope, materials, trust, at):
    record = history(evidence)
    policy = _policy(trust)
    request, checks = _check_inputs(envelope, materials, policy, at)

    require(record["producer_version"] == DEMO_PRODUCER_VERSION, "unsupported_version", "Preflight producer")
    require(record["completion"] != "interrupted", "interrupted", "Preflight record")
    require(record["completion"] == "complete", "incomplete", "Preflight record")
    require(record["target"] == request["target"], "stale", "target")
    require(record["mode"] == request["mode"], "mode_mismatch", "Preflight mode")
    require(record["package_digest"] == envelope["digest"], "stale", "package")
    require(record["policy_digest"] == digest(policy), "stale", "policy digest")
    require(record["coverage"] == checks, "coverage_insufficient", "Preflight coverage")
    require(policy["valid_from"] <= record["issued_at"] <= at < record["expires_at"],
            "stale", "Preflight time window")
    state = trust["issued"].get(evidence["digest"])
    require(state != "revoked", "revoked", "issued record")
    require(state == "issued", "unverified_origin", "issued record")
    expected = _record(envelope, request, checks, policy, record["issued_at"])
    require(evidence["digest"] == digest(expected), "unverified_origin", "Preflight record")
    return {
        "evidence_id": evidence["digest"], "package_digest": envelope["digest"],
        "policy_digest": digest(policy), "profile_revision": policy["profile_revision"],
        "policy_revision": policy["policy_revision"], "status_revision": policy["status_revision"],
        "checked_at": at, "coverage": checks,
    }
