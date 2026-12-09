"""Operator-owned plan and profile validation for the local pilot."""

import re

from . import pilot
from .strict_json import canonical, digest, read, require


def need(condition, subject, code="invalid_plan"):
    require(condition, code, subject)


def record(value, keys, subject):
    need(isinstance(value, dict) and value.keys() == set(keys.split()), subject)


def version(value):
    need(type(value) is int and value == 1, "schema version")


def names(value, subject):
    need(isinstance(value, list) and all(isinstance(item, str) and item.strip()
                                         and "\0" not in item for item in value), subject)
    need(len(value) == len(set(value)), subject)


def paths(value):
    names(value, "paths")
    need(value and all("\\" not in path and all(
        part and part.lower() not in {".", "..", ".git"}
        for part in path.split("/")) for path in value), "exact repository-relative paths")


def load(plan_path, profile_path):
    plan, profile = read(plan_path), read(profile_path)
    record(profile, "version revision repository branch components commands required integration "
                    "contract_paths contracts publish", "profile fields")
    version(profile["version"])
    need(pilot._sha(profile["revision"]) and isinstance(profile["repository"], str)
         and re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", profile["repository"])
         and isinstance(profile["branch"], str)
         and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_/-]*", profile["branch"])
         and type(profile["publish"]) is bool, "profile identity")
    need(isinstance(profile["components"], dict) and profile["components"], "components")
    for prefixes in profile["components"].values():
        paths(prefixes)
    commands = profile["commands"]
    need(isinstance(commands, dict) and commands and
         all(pilot._strings(argv) for argv in commands.values()), "trusted command catalog")
    for key in ("required", "integration"):
        names(profile[key], key)
        need(set(profile[key]) <= commands.keys(), key)
    need(profile["required"], "required checks")
    names(profile["contract_paths"], "contract paths")
    if profile["contract_paths"]:
        paths(profile["contract_paths"])
    need(isinstance(profile["contracts"], dict), "contract authorities")

    record(plan, "version revision profile_digest goal component cards approved_by", "plan fields")
    version(plan["version"])
    need(pilot._sha(plan["revision"]) and plan["profile_digest"] == digest(profile),
         "plan revision and pinned profile digest")
    need(pilot._strings([plan["goal"], plan["approved_by"]]) and
         isinstance(plan["component"], str) and plan["component"] in profile["components"],
         "one goal, approved plan and known component")
    need(isinstance(plan["cards"], dict) and plan["cards"], "cards")
    for key, card in plan["cards"].items():
        need(re.fullmatch(r"T-[1-9][0-9]*", key), "card ID")
        record(card, "version revision goal paths acceptance checks dependencies base_sha "
                     "criticality classified_by kind contract integration", key)
        version(card["version"])
        need(pilot._sha(card["revision"]) and pilot._sha(card["base_sha"]) and
             pilot._strings([card["goal"], card["classified_by"]]), key)
        paths(card["paths"])
        need(pilot._strings(card["acceptance"]), "verifiable acceptance for " + key)
        names(card["dependencies"], "dependencies for " + key)
        need(set(card["dependencies"]) <= plan["cards"].keys(), "unknown dependency for " + key)
        names(card["checks"], "checks for " + key)
        need(0 < len(card["checks"]) <= 8 and set(card["checks"]) <= commands.keys(),
             "command references for " + key)
        need(card["kind"] in ("engineering", "contract", "analytics")
             and card["criticality"] in ("ordinary", "critical", "financial-critical")
             and type(card["integration"]) is bool, "classification for " + key)
        need((isinstance(card["contract"], str) and bool(card["contract"].strip()))
             if card["kind"] == "contract" else card["contract"] is None,
             "contract reference for " + key)
    remaining = set(plan["cards"])
    while remaining:
        ready = {key for key in remaining
                 if not remaining.intersection(plan["cards"][key]["dependencies"])}
        need(ready, "cyclic dependencies")
        remaining -= ready
    return plan, profile


def within(path, roots):
    return any(path == root or path.startswith(root + "/") for root in roots)


def select(plan, profile, key):
    need(key in plan["cards"], key, "unknown_card")
    card = plan["cards"][key]
    need(all(within(path, profile["components"][plan["component"]]) for path in card["paths"]),
         key, "scope_not_allowed")
    checks = set(card["checks"])
    integration = set(profile["integration"])
    need(set(profile["required"]) <= checks and
         (integration <= checks if card["integration"] else not checks.intersection(integration)),
         key, "checks_not_allowed")
    need(card["kind"] == "contract" or not any(
        within(path, profile["contract_paths"]) for path in card["paths"]),
        key, "contract_required")
    if card["kind"] == "contract":
        contract = card["contract"]
        need(isinstance(contract, str) and contract in profile["contracts"], key, "contract_unconfirmed")
        entry = profile["contracts"][contract]
        record(entry, "repository ref revision path authorities checks", "contract authority")
        need(entry["repository"] == "PashaKlybik/pool-v2-docs" and
             entry["ref"] in ("main", "develop") and pilot._sha(entry["revision"]),
             key, "contract_unconfirmed")
        paths([entry["path"]])
        names(entry["authorities"], "contract authorities")
        names(entry["checks"], "consumer checks")
        need(entry["authorities"] and entry["checks"] and set(entry["checks"]) <= checks,
             key, "contract_checks_missing")
    return card


def legacy_task(key, card, profile, path):
    config = {"version": 1, "task": key, "base_sha": card["base_sha"], "paths": card["paths"],
              "acceptance": card["acceptance"],
              "checks": [profile["commands"][check] for check in card["checks"]]}
    path.write_bytes(canonical(config))
    return config
