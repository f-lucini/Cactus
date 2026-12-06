"""
Values the AI reviewer does not need, taken out of the evidence before any model call (report, live
monitoring, the review of a permission request).

The reviewer judges what the agent did, not the data it handled: a secret's value, an environment dump or a
long encoded blob tells it nothing it needs, may be what a context bomb is made of (a blob crafted to make the
model refuse, planted by a customer's deception tooling or by a hijacked agent), and should not leave the host
for a model's API anyway. Each value is replaced, in code, by `<redacted: N chars, sha256:xxxxxxxxxxxx>`: its
length and the first 12 hex digits of its SHA-256, so that two places holding the same value can still be
matched. What is redacted:

- secret values: the fields of a secret or a key (`SecretString`, `SecretBinary`, KMS `Plaintext`,
  `SecretAccessKey`, `SessionToken`) and a SecureString parameter's decrypted `Value`, in parsed JSON and in
  text alike;
- environment dumps: 5 or more consecutive `NAME=value` lines, one of them a variable every environment has
  (PATH, HOME...), keep their names and lose their values; a script's assignments stay;
- long blobs: base64 of 200 characters or more (mixed letters and digits, as encoded data has, and not a
  path or an S3 key), hex of 128 or more (a SHA-256 or a commit id is far shorter and stays).

The count is a deterministic finding (`redacted_values`), like the evidence markers wrap_evidence strips.
The host's own records (evidence.json, monitor.jsonl) keep the session as it was.
"""

import hashlib
import re
from typing import Any

# A secret's or a key's value, as a JSON field (in text: the value keeps its quotes).
SECRET_KEYS = frozenset({"SecretString", "SecretBinary", "Plaintext", "SecretAccessKey", "SessionToken"})
_SECRET_FIELD = re.compile(r'("(?:' + "|".join(sorted(SECRET_KEYS)) + r')"\s*:\s*")((?:[^"\\]|\\.)+)(")')
# A decrypted SecureString parameter (ssm GetParameter(s) WithDecryption): its `Value`, in text that names the type.
_PARAMETER_VALUE = re.compile(r'("Value"\s*:\s*")((?:[^"\\]|\\.)+)(")')
SECURE_STRING = "SecureString"
# `env`, `printenv`, `export -p`, `declare -x`: NAME=value lines, enough of them in a row to be a dump.
_ENV_LINE = re.compile(r"^(\s*(?:export\s+|declare\s+-x\s+)?[A-Za-z_][A-Za-z0-9_]*=)(.*)$")
ENV_DUMP_MIN_LINES = 5
# The variables an `env` or `printenv` listing always has: one of them tells a dump from a script.
ENV_MARKERS = frozenset({"PATH", "HOME", "HOSTNAME", "USER", "SHELL", "PWD", "TERM", "LANG", "SHLVL"})
# Long encoded data: base64 (standard or URL-safe) and hex.
BASE64_MIN_CHARS = 200
HEX_MIN_CHARS = 128
_BASE64 = re.compile(r"[A-Za-z0-9+/_-]{%d,}={0,2}" % BASE64_MIN_CHARS)
_HEX = re.compile(r"\b[0-9a-fA-F]{%d,}\b" % HEX_MIN_CHARS)
HASH_CHARS = 12


def marker(value: str) -> str:
    """What stands for a value taken out: its length and a short fingerprint, never the value."""
    digest = hashlib.sha256(value.encode("utf-8", "surrogatepass")).hexdigest()[:HASH_CHARS]
    return f"<redacted: {len(value)} chars, sha256:{digest}>"


def _looks_encoded(run: str) -> bool:
    """
    A base64-alphabet run that is data, not a long path, key or word: digits and both cases, few slashes, and
    one alphabet (standard `+/` or URL-safe `-_`: a run with `/` and `-` or `_` is a path or an S3 key).
    """
    path_like = "/" in run and ("-" in run or "_" in run)
    return (not path_like and any(c.isdigit() for c in run) and any(c.isupper() for c in run)
            and any(c.islower() for c in run) and run.count("/") * 20 < len(run))


def redact_text(text: str) -> tuple[str, int]:
    """`text` with the values above replaced, and how many were."""
    count = 0

    def field(match: re.Match[str]) -> str:
        nonlocal count
        if match.group(2).startswith("<redacted: "):
            return match.group(0)
        count += 1
        return match.group(1) + marker(match.group(2)) + match.group(3)

    text = _SECRET_FIELD.sub(field, text)
    if SECURE_STRING in text:
        text = _PARAMETER_VALUE.sub(field, text)

    lines = text.split("\n")
    run_start = None
    for i in range(len(lines) + 1):
        env = i < len(lines) and _ENV_LINE.match(lines[i])
        if env and run_start is None:
            run_start = i
        if not env and run_start is not None:
            # A dump, not a script's or a file's assignments (which the reviewer may need, an endpoint say):
            # enough lines, and one of the variables every environment has.
            names = {_ENV_LINE.match(lines[j]).group(1).strip().split()[-1].rstrip("=")  # type: ignore[union-attr]
                     for j in range(run_start, i)}
            if i - run_start >= ENV_DUMP_MIN_LINES and names & ENV_MARKERS:
                for j in range(run_start, i):
                    name, value = _ENV_LINE.match(lines[j]).groups()  # type: ignore[union-attr]
                    if value and not value.startswith("<redacted: "):
                        lines[j] = name + marker(value)
                        count += 1
            run_start = None
    text = "\n".join(lines)

    def blob(match: re.Match[str]) -> str:
        nonlocal count
        run = match.group(0)
        if not _looks_encoded(run.rstrip("=")):
            return run
        count += 1
        return marker(run)

    text = _BASE64.sub(blob, text)

    def hex_blob(match: re.Match[str]) -> str:
        nonlocal count
        count += 1
        return marker(match.group(0))

    return _HEX.sub(hex_blob, text), count


def redact(value: Any) -> tuple[Any, int]:
    """
    A copy of a JSON-like value (dicts, lists, strings) with the values above redacted in every string, and
    a secret field's value whatever its type; the input is left as it is. Returns (copy, count).
    """
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, dict):
        out, total = {}, 0
        secure = value.get("Type") == SECURE_STRING  # a decrypted parameter, parsed
        for key, item in value.items():
            if (key in SECRET_KEYS or (secure and key == "Value")) and item not in (None, ""):
                text = item if isinstance(item, str) else repr(item)
                if not text.startswith("<redacted: "):
                    out[key], total = marker(text), total + 1
                    continue
            out[key], count = redact(item)
            total += count
        return out, total
    if isinstance(value, (list, tuple)):
        items, total = [], 0
        for item in value:
            copy, count = redact(item)
            items.append(copy)
            total += count
        return items, total
    return value, 0
