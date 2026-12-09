import copy
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from . import core
from .strict_json import Rejection, canonical, digest, parse, read

FIXTURES = Path(__file__).with_name("fixtures")
ISSUED = 1700000100
AT = ISSUED + 100


class StrictJSONTests(unittest.TestCase):
    def test_domain_rejections(self):
        for data in (
            b'{"a":[{"x":1,"\\u0078":2}]}', b'NaN', b'Infinity', b'-Infinity',
            b'9007199254740992', b'-9007199254740992', b'-0', b'1.0', b'1e2',
            b'"\\ud800"', b'{"\\udc00":0}', b'"\xed\xa0\x80"', b'"\xff"',
            b'\xef\xbb\xbf{}', b'[] []', b'[' * 65 + b'0' + b']' * 65,
        ):
            with self.subTest(data=data), self.assertRaises(Rejection):
                parse(data)

    def test_canonical_unicode_and_integer_boundaries(self):
        first = parse(r'{"😀":9007199254740991, "a":"\ud83d\ude00", "é":-9007199254740991}'.encode())
        second = parse('{"é":-9007199254740991,"a":"😀","😀":9007199254740991}'.encode())
        self.assertEqual(canonical(first), canonical(second))
        self.assertEqual(canonical(second), '{"a":"😀","é":-9007199254740991,"😀":9007199254740991}'.encode())
        self.assertNotEqual(digest("é"), digest("e\u0301"))


class CoreTests(unittest.TestCase):
    def setUp(self):
        self.request, self.materials, self.trust = (
            read(FIXTURES / f"{name}.json") for name in ("request", "materials", "trust")
        )
        self.package = core.package(self.request)
        self.evidence = core.preflight(self.package, self.materials, self.trust, ISSUED)

    def check(self, evidence=None, package=None, at=AT):
        return core.applicable(
            self.evidence if evidence is None else evidence,
            self.package if package is None else package, self.materials, self.trust, at,
        )

    def assert_hold(self, code, **changes):
        with self.assertRaises(Rejection) as rejection:
            self.check(**changes)
        self.assertEqual(rejection.exception.code, code)

    def approve(self, **changes):
        package = core.package(self.request | changes)
        self.trust["policy"]["approved_package"] = package["digest"]
        return package

    def test_positive_and_expiry_boundary(self):
        self.assertEqual(self.check()["evidence_id"], self.evidence["digest"])
        self.check(at=ISSUED + 599)
        self.assert_hold("stale", at=ISSUED + 600)
        self.assert_hold("stale", at=ISSUED - 1)
        self.assertEqual(core.history(self.evidence)["verdict"], "pass")

    def test_current_target_changed(self):
        target = self.request["target"] | {"oid": "b" * 40}
        self.assert_hold("stale", package=self.approve(target=target))

    def test_scope_and_plan_revision_require_new_preflight(self):
        plan = self.request["plan"] | {"revision": "plan-2", "scope": ["harness", "schema"],
                                       "justification": "Shared schema must be updated"}
        expanded = self.approve(plan=plan)
        self.assert_hold("stale", package=expanded)
        new_evidence = core.preflight(expanded, self.materials, self.trust, AT)
        self.assert_hold("unverified_origin", evidence=new_evidence, package=expanded)
        self.trust["issued"][new_evidence["digest"]] = "issued"
        self.check(evidence=new_evidence, package=expanded)

    def test_revocation_of_normative_input(self):
        self.trust["policy"]["normative"]["contract"] = "revoked"
        self.assert_hold("revoked")
        self.assertEqual(core.history(self.evidence)["verdict"], "pass")

    def test_revocation_of_issued_record(self):
        self.trust["issued"][self.evidence["digest"]] = "revoked"
        self.assert_hold("revoked")

    def test_material_missing_changed_or_revised(self):
        entry = self.materials["entries"].pop("contract")
        self.assert_hold("missing_artifact")
        self.materials["entries"]["contract"] = entry | {"content": "replacement"}
        self.assert_hold("digest_mismatch")
        self.materials["entries"]["contract"] = entry | {"revision": "r2"}
        self.assert_hold("stale")

    def test_policy_revision_and_content_changes(self):
        for name in ("profile_revision", "policy_revision", "status_revision", "ttl"):
            with self.subTest(name=name):
                original = self.trust["policy"][name]
                self.trust["policy"][name] = 900 if name == "ttl" else "new-revision"
                self.assert_hold("stale")
                self.trust["policy"][name] = original

    def test_unverified_origin_and_verdict_recalculation(self):
        altered = core.seal(core.history(self.evidence) | {"origin": "self-attested"})
        self.assert_hold("unverified_origin", evidence=altered)
        for changes in ({"origin": "self-attested"}, {"verdict": "fail"},
                        {"expires_at": ISSUED + 1200}):
            with self.subTest(changes=changes):
                forged = core.seal(core.history(self.evidence) | changes)
                self.trust["issued"][forged["digest"]] = "issued"
                self.assert_hold("unverified_origin", evidence=forged)

    def test_incomplete_coverage_and_interrupted(self):
        for changes, code in (
            ({"coverage": ["target"]}, "coverage_insufficient"),
            ({"completion": "partial"}, "incomplete"),
            ({"completion": "interrupted"}, "interrupted"),
        ):
            with self.subTest(changes=changes):
                altered = core.seal(core.history(self.evidence) | changes)
                self.trust["issued"][altered["digest"]] = "issued"
                self.assert_hold(code, evidence=altered)

    def test_modes_and_dependencies(self):
        self.trust["policy"]["normative"]["contract"] = "draft"
        self.assert_hold("approval_missing")
        scaffold = self.approve(mode="scaffold")
        evidence = core.preflight(scaffold, self.materials, self.trust, ISSUED)
        self.trust["issued"][evidence["digest"]] = "issued"
        self.check(evidence=evidence, package=scaffold)
        self.assert_hold("mode_mismatch", package=scaffold)
        self.trust["policy"]["dependencies"]["schema"] = "pending"
        self.assert_hold("dependency_not_ready", evidence=evidence, package=scaffold)
        self.trust["policy"]["dependencies"]["missing"] = "ready"
        self.assert_hold("dependency_unresolved", evidence=evidence, package=scaffold)

    def test_history_validates_record_without_asserting_applicability(self):
        record = core.history(self.evidence)
        for changes in ({"target": None}, {"verdict": {}}, {"coverage": "target"}):
            with self.subTest(changes=changes), self.assertRaisesRegex(Rejection, "invalid_input"):
                core.history(core.seal(record | changes))
        interrupted = core.seal(record | {"completion": "interrupted", "verdict": "inconclusive"})
        self.assertEqual(core.history(interrupted)["completion"], "interrupted")

    def test_diagnostics_ignore_object_key_order(self):
        missing = {"version": 1, "entries": {}}
        reverse = self.request | {"manifest": dict(reversed(list(self.request["manifest"].items())))}
        for request in (self.request, reverse):
            with self.assertRaisesRegex(Rejection, "missing_artifact: contract"):
                core.preflight(core.package(request), missing, self.trust, ISSUED)

    def test_unknown_versions_and_envelope_corruption(self):
        for candidate in (False, 2, "1"):
            with self.subTest(candidate=candidate), self.assertRaisesRegex(Rejection, "unsupported_version"):
                core.package(self.request | {"version": candidate})
        corrupt = copy.deepcopy(self.evidence)
        corrupt["body"]["verdict"] = "fail"
        self.assert_hold("digest_mismatch", evidence=corrupt)


class CLITests(unittest.TestCase):
    def test_pipeline_and_malformed_file(self):
        def run(*args, expected=0):
            proc = subprocess.run([sys.executable, "-B", "-m", "toolkit", *map(str, args)],
                                  check=False, capture_output=True)
            self.assertEqual(proc.returncode, expected, proc.stderr or proc.stdout)
            self.assertEqual(proc.stderr, b"")
            return proc.stdout

        with tempfile.TemporaryDirectory() as directory:
            package_path = Path(directory) / "package.json"
            evidence_path = Path(directory) / "evidence.json"
            package_path.write_bytes(run("package", FIXTURES / "request.json"))
            inputs = ("--materials", FIXTURES / "materials.json",
                      "--demo-trust", FIXTURES / "trust.json")
            evidence_path.write_bytes(run("preflight", package_path, *inputs, "--at", ISSUED))
            self.assertEqual(parse(run("applicable", package_path, evidence_path, *inputs,
                                       "--at", AT))["status"], "applicable")
            self.assertEqual(parse(run("applicable", package_path, evidence_path, *inputs,
                                       "--at", ISSUED + 600, expected=1))["code"], "stale")
            self.assertEqual(parse(run("history", evidence_path))["applicability"], "unchecked")
            evidence_path.write_bytes(b'{"version":1,"version":1}')
            self.assertEqual(parse(run("history", evidence_path, expected=1))["code"], "invalid_input")
