"""Strict JSON v1 and its canonical byte representation."""

import hashlib
import json
from pathlib import Path

MAX_INT = 2**53 - 1
MAX_BYTES = 1024 * 1024
MAX_DEPTH = 64


class Rejection(ValueError):
    def __init__(self, code, subject):
        self.code = code
        self.subject = subject
        super().__init__(f"{code}: {subject}")


def require(condition, code, subject):
    if not condition:
        raise Rejection(code, subject)


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, "invalid_input", "duplicate JSON key")
        result[key] = value
    return result


def _integer(token):
    require(token != "-0" and len(token) <= 17, "invalid_input", "integer domain")
    value = int(token)
    require(abs(value) <= MAX_INT, "invalid_input", "integer domain")
    return value


def _reject_number(_):
    raise Rejection("invalid_input", "only signed safe integers are supported")


def _validate(value, depth=0):
    require(depth <= MAX_DEPTH, "invalid_input", "JSON nesting depth")
    if type(value) is str:
        value.encode("utf-8", errors="strict")
    elif type(value) is dict:
        for key, item in value.items():
            require(type(key) is str, "invalid_input", "JSON object key")
            _validate(key, depth + 1)
            _validate(item, depth + 1)
    elif type(value) is list:
        for item in value:
            _validate(item, depth + 1)
    elif type(value) is int:
        require(abs(value) <= MAX_INT, "invalid_input", "integer domain")
    else:
        require(value is None or type(value) is bool, "invalid_input", "JSON value")


def canonical(value):
    try:
        _validate(value)
        data = json.dumps(value, ensure_ascii=False, sort_keys=True,
                          separators=(",", ":"), allow_nan=False).encode("utf-8")
    except UnicodeError as error:
        raise Rejection("invalid_input", "Unicode scalar values required") from error
    require(len(data) <= MAX_BYTES, "invalid_input", "canonical JSON byte limit")
    return data


def parse(data):
    require(len(data) <= MAX_BYTES, "invalid_input", "JSON byte limit")
    try:
        value = json.loads(data.decode("utf-8", errors="strict"), object_pairs_hook=_pairs,
                           parse_int=_integer, parse_float=_reject_number,
                           parse_constant=_reject_number)
    except (UnicodeError, json.JSONDecodeError, RecursionError) as error:
        raise Rejection("invalid_input", "malformed UTF-8 JSON") from error
    canonical(value)
    return value


def read(path):
    try:
        with Path(path).open("rb") as stream:
            return parse(stream.read(MAX_BYTES + 1))
    except OSError as error:
        raise Rejection("missing_artifact", ascii(str(path))) from error


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()
