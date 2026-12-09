"""E2 probe for the fixed, ASCII-only demonstration domain."""
import hashlib
import json
import sys


def decide(inputs):
    canonical = json.dumps(inputs, sort_keys=True, separators=(",", ":")).encode()
    if type(inputs["version"]) is not int or inputs["version"] != 1:
        verdict = "unsupported_version"
    elif inputs["profile"] not in ("strict", "scaffold"):
        verdict = "invalid_profile"
    elif inputs["contract"] != "approved" and (
        inputs["profile"] != "scaffold" or inputs["contract"] != "draft"
    ):
        verdict = "hold_contract"
    else:
        verdict = "allow"
    return {"verdict": verdict, "digest": hashlib.sha256(canonical).hexdigest()}


if __name__ == "__main__":
    print(json.dumps(decide(json.load(sys.stdin))))
