"""Repeat the synthetic E1–E3 probes from any working directory."""
import hashlib
import json
import os
from pathlib import Path
import signal
import select
import subprocess
import sys
import tempfile
import time
import unittest
import xml.etree.ElementTree as ET

from preflight import decide

HERE = Path(__file__).resolve().parent


def e1():
    package_bytes = (HERE / "package.json").read_bytes()
    package = json.loads(package_bytes)
    digest = hashlib.sha256(package_bytes).hexdigest()
    valid = dict(version=1, digest=digest, target=package["target"],
                 role="reviewer", actor=package["reviewer"], verdict="pass",
                 marker="DEMO_SKILL_41")
    assignment = ("reviewer", package["reviewer"], "demo-fresh-context")

    def accept(record, trusted_assignment):
        if not valid.keys() <= record.keys():
            return "incomplete"
        role, actor, context = trusted_assignment
        if (role, actor, context) != assignment or (record["role"], record["actor"]) != (role, actor):
            return "not_independent"
        return "accepted" if record == valid else "mismatch"

    incomplete = {key: value for key, value in valid.items() if key != "verdict"}
    cases = [
        (valid, assignment, "accepted"),
        (incomplete, assignment, "incomplete"),
        (valid, ("developer", package["author"], "demo-author-context"), "not_independent"),
        (dict(valid, target="old"), assignment, "mismatch"),
    ]
    for record, assigned, expected in cases:
        assert accept(record, assigned) == expected
    # Subprocess receives only the declared package, with an explicit empty environment.
    child = "import os,sys; print('DEMO_PRIVATE' in os.environ or 'DEMO_AUTHOR_ONLY' in sys.stdin.read())"
    env = dict(os.environ, DEMO_PRIVATE="DEMO_AUTHOR_ONLY")
    assert subprocess.check_output([sys.executable, "-c", child], input=package_bytes, env={}) == b"False\n"
    assert subprocess.check_output([sys.executable, "-c", child], input=package_bytes, env=env) == b"True\n"
    print("E1: 4 import outcomes; 2 child environment controls; package", digest)


def e2(go):
    cases = json.loads((HERE / "cases.json").read_text())
    base = cases[0]["input"]
    baseline = decide(base)["digest"]
    with tempfile.TemporaryDirectory() as run:
        binary = Path(run) / "preflight"
        start = time.monotonic()
        subprocess.run([go, "build", "-o", binary, HERE / "preflight.go"], check=True)
        print(f"E2: Go build {time.monotonic() - start:.3f}s, {binary.stat().st_size} bytes")
        commands = ([sys.executable, HERE / "preflight.py"], [binary])
        for command in commands:
            start = time.monotonic()
            cache = {}
            for case in cases:
                inputs = base | case.get("change", {})
                def cli(record, *args):
                    return json.loads(subprocess.check_output([*command, *args], input=json.dumps(record).encode()))

                direct = cli(inputs)
                composed = decide(inputs) if command == commands[0] else cli([inputs], "compose")
                wire = json.dumps({"method": "preflight", "inputs": inputs})
                coordinator = cli(json.loads(wire)["inputs"])
                assert direct == composed == coordinator == decide(inputs)
                assert direct["verdict"] == case["expect"]
                assert (direct["digest"] == baseline) == (inputs == base)
                request_key = (inputs["key"], direct["digest"])
                assert (request_key in cache) == (case["name"] == "repeat")
                cache.setdefault(request_key, direct)
            assert len(cache) == len(cases) - 1
            print(f"E2: {len(cases)} cases x 3 paths, {time.monotonic() - start:.3f}s ({Path(command[0]).name})")
    assert decide(dict(reversed(list(base.items()))))["digest"] == baseline
    print("E2: baseline", baseline)


def e3():
    class Targets(unittest.TestCase):
        def test_selected(self):
            self.assertEqual(2 + 2, 4)

        def test_unselected(self):
            self.fail("unselected")

    key = hashlib.sha256(b"demo-target/test-selected/code-a/contract-a/image-a").hexdigest()
    with tempfile.TemporaryDirectory() as root:
        first = Path(tempfile.mkdtemp(dir=root))
        second = Path(tempfile.mkdtemp(dir=root))
        second_marker = second / "result.xml"
        second_marker.write_text("parallel")
        output = first / "result.xml"
        ledger = {}

        def run_once(digest):
            if digest not in ledger:
                result = unittest.TestResult()
                unittest.TestSuite([Targets("test_selected")]).run(result)
                doc = ET.Element("testsuite", tests=str(result.testsRun),
                                 status="passed" if result.wasSuccessful() else "failed",
                                 digest=digest)
                ET.SubElement(doc, "testcase", name="test_selected")
                ET.ElementTree(doc).write(output)
                ledger[digest] = output.read_bytes()
            return ledger[digest]

        def import_result(raw, expected, exit_code):
            if exit_code != 0:
                return "interrupted"
            try:
                doc = ET.fromstring(raw)
            except ET.ParseError:
                return "incomplete"
            if doc.get("digest") != expected:
                return "stale"
            if doc.get("status") != "passed" or doc.get("tests") != "1" or [node.get("name") for node in doc] != ["test_selected"]:
                return "incomplete"
            return "accepted"

        raw = run_once(key)
        assert run_once(key) is raw and len(ledger) == 1
        assert import_result(raw, key, 0) == "accepted"
        assert import_result(raw[:20], key, 0) == "incomplete"
        for changed in ("test", "code", "contract", "image"):
            digest = hashlib.sha256(f"{key}/{changed}".encode()).hexdigest()
            assert import_result(raw, digest, 0) == "stale"
            assert import_result(run_once(digest), digest, 0) == "accepted"
        assert len(ledger) == 5

        worker = ("import subprocess,sys,time; "
                  "child=subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)']); "
                  "print(child.pid,flush=True); child.wait()")
        with subprocess.Popen([sys.executable, "-c", worker], start_new_session=True,
                              stdout=subprocess.PIPE, text=True) as process:
            child_pid = int(process.stdout.readline())
            assert os.getpgid(child_pid) == process.pid
            os.killpg(process.pid, signal.SIGTERM)
            assert process.wait(timeout=5) == -signal.SIGTERM
            # A closed pipe confirms the child also stopped holding stdout.
            assert select.select([process.stdout], [], [], 5)[0]
            assert process.stdout.read() == ""
            assert import_result(raw, key, process.returncode) == "interrupted"
        output.unlink()
        first.rmdir()
        assert second_marker.read_text() == "parallel"
    print("E3: 1 selected test, 1 cached repeat, 4 stale imports, 5 unique runs, partial and interrupted imports rejected, peer path intact")


if __name__ == "__main__":
    e1()
    if len(sys.argv) > 1:
        e2(sys.argv[1])
    e3()
