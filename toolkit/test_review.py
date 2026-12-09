"""End-to-end review checks using disposable OpenSSH keys."""

import base64
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from . import core, review
from .strict_json import Rejection, canonical, parse

AT = 1700000100


class ReviewTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.key = self.make_key("approver")
        self.context = {
            "version": 1, "project": "demo:engineering-harness", "revision": "review-1",
            "target": {"algorithm": "git-sha1", "oid": "a" * 40},
            "authors": ["demo-author"], "reviewer": "demo-reviewer",
            "approver": "demo-approver", "required_scope": ["toolkit"],
            "valid_from": AT - 100, "valid_until": AT + 100,
        }
        self.registry = {"version": 1, "entries": {
            "demo-approver": {"role": "review-approver", "public_key": self.public_key(self.key)},
        }}
        self.report = self.cli("review-template", "--context", self.write("context", self.context))
        self.assertEqual(self.report["project"], self.context["project"])
        self.assertEqual(self.report["target"], self.context["target"])
        self.report["review"].update(
            checks=[{"scope": "toolkit", "action": "Ran tests", "evidence": "Demo run: passed"}],
            findings="No findings", verdict="pass",
        )

    def make_key(self, name):
        key = self.directory / name
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "demo",
                        "-f", str(key)], check=True, capture_output=True)
        return key

    def public_key(self, key):
        return " ".join(key.with_suffix(".pub").read_text().split()[:2])

    def write(self, name, value):
        path = self.directory / (name + ".json")
        path.write_bytes(canonical(value))
        return path

    def cli(self, *args, expected=0):
        proc = subprocess.run([sys.executable, "-B", "-m", "toolkit", *map(str, args)],
                              capture_output=True, check=False)
        self.assertEqual(proc.returncode, expected, proc.stderr or proc.stdout)
        self.assertEqual(proc.stderr, b"")
        return parse(proc.stdout)

    def inputs(self, at):
        return ("--context", self.write("context", self.context),
                "--keys", self.write("registry", self.registry), "--at", at)

    def sign(self, *, at=AT, key=None, expected=0):
        return self.cli("review-sign", self.write("report", self.report),
                        *self.inputs(at), "--key", key or self.key, expected=expected)

    def verify(self, bundle, *, at=AT, expected=1):
        # Reformat the portable file independently before moving it to the verifier.
        path = self.directory / "imported.json"
        path.write_text(json.dumps(bundle, indent=2), encoding="utf-8")
        return self.cli("review-verify", path, *self.inputs(at), expected=expected)

    def test_portable_and_negative_verdicts(self):
        for verdict in ("pass", "fail", "inconclusive"):
            with self.subTest(verdict=verdict):
                self.report["review"]["verdict"] = verdict
                bundle = self.sign()
                result = self.verify(bundle, at=AT + 99, expected=int(verdict != "pass"))
                self.assertEqual(result["verdict"], verdict)
                self.assertEqual(result["status"], "applicable" if verdict == "pass" else "hold")

    def test_modified_content_even_with_recomputed_digest(self):
        bundle = self.sign()
        body = bundle["approval"]["body"]
        body["report"]["review"]["findings"] = "Substituted"
        self.assertEqual(self.verify(bundle)["code"], "digest_mismatch")
        bundle["approval"] = core.seal(body)
        self.assertEqual(self.verify(bundle)["code"], "unverified_origin")

    def test_signature_substitution_and_trailing_data(self):
        first = self.sign()
        second = self.sign(at=AT + 1)
        self.assertEqual(self.verify(first | {"signature": second["signature"]})["code"],
                         "unverified_origin")
        begin, *encoded, end = first["signature"].splitlines()
        raw = base64.b64decode("".join(encoded)) + b"extra"
        modified = "\n".join((begin, base64.b64encode(raw).decode(), end, ""))
        self.assertEqual(self.verify(first | {"signature": modified})["code"], "unverified_origin")

    def test_context_time_and_versions(self):
        bundle = self.sign()
        for change in (
            {"project": "demo:another"}, {"revision": "review-2"},
            {"target": self.context["target"] | {"oid": "b" * 40}},
            {"authors": ["another-author"]},
        ):
            with self.subTest(change=change):
                original = self.context
                self.context = original | change
                self.assertEqual(self.verify(bundle)["code"], "stale")
                self.context = original
        for at in (AT - 1, AT + 100):
            self.assertEqual(self.verify(bundle, at=at)["code"], "stale")
        self.assertEqual(self.verify(bundle | {"version": 2})["code"], "unsupported_version")
        self.report["version"] = True
        self.assertEqual(self.sign(expected=1)["code"], "unsupported_version")

    def test_independence_and_authorization(self):
        bundle = self.sign()
        for role in ("reviewer", "approver"):
            with self.subTest(role=role):
                self.context["authors"].append(self.context[role])
                self.assertEqual(self.verify(bundle)["code"], "not_independent")
                self.context["authors"].pop()
        self.context["authors"].append("Demo-Approver")
        self.assertEqual(self.verify(bundle)["code"], "invalid_input")
        self.context["authors"].pop()
        other_key = self.make_key("other")
        self.assertEqual(self.sign(key=other_key, expected=1)["code"], "unverified_origin")
        entry = self.registry["entries"]["demo-approver"]
        entry["role"] = "developer"
        self.assertEqual(self.verify(bundle)["code"], "unverified_origin")
        entry["role"] = "review-approver"
        entry["public_key"] = self.public_key(other_key)
        self.assertEqual(self.verify(bundle)["code"], "unverified_origin")
        self.registry["entries"].clear()
        self.assertEqual(self.verify(bundle)["code"], "unverified_origin")

    def test_unauthorized_signer_is_rejected_before_key_use(self):
        self.registry["entries"]["demo-approver"]["role"] = "developer"
        with patch.object(review, "_ssh") as ssh:
            with self.assertRaisesRegex(Rejection, "unverified_origin"):
                review.sign(self.report, self.context, self.registry, str(self.key), AT)
            ssh.assert_not_called()

    def test_incomplete_report_and_missing_attribution(self):
        for change, code in (
            ({"findings": " "}, "incomplete"), ({"checks": []}, "incomplete"),
            ({"scope": ["unrelated"]}, "coverage_insufficient"),
            ({"checks": [{"scope": "toolkit", "action": "Ran", "evidence": ""}]}, "incomplete"),
        ):
            with self.subTest(change=change):
                original = self.report["review"]
                self.report["review"] = original | change
                self.assertEqual(self.sign(expected=1)["code"], code)
                self.report["review"] = original
        bundle = self.sign()
        self.context["authors"] = []
        self.assertEqual(self.verify(bundle)["status"], "hold")
