#!/usr/bin/env python3
"""Remove QNX credentials from Software Center output before it is logged.

The QNX Software Center writes the myQNX password to its own log in
cleartext when the password is passed on the command line (the QNX
Software Center User's Guide says so explicitly, and recommends an
options file instead). It also prints the account e-mail address in a
rewritten form -- `someone_at_example_com` -- and prints licence keys in
error messages.

This repository is public and the CI log is public, so every line of
QNX Software Center output is passed through this scrubber before it is
printed.

Usage:
    qnxsoftwarecenter_clt ... 2>&1 | scrub_qnx_log.py

Environment:
    QNX_USER      the myQNX account e-mail (scrubbed in several spellings)
    QNX_PASSWORD  the myQNX password (scrubbed)
    QNX_LICENSE   the licence key (scrubbed)
"""
from __future__ import annotations

import os
import re
import sys

# QNX licence keys are groups of 4-6 alphanumerics separated by dashes.
_KEY_RE = re.compile(r"\b[0-9A-Za-z]{4,6}(?:-[0-9A-Za-z]{4,6}){3,5}\b")

_REDACTED = "<redacted>"
_KEY_REDACTED = "<redacted-licence-key>"


def _spelling_variants(value: str) -> list[str]:
    """Every spelling of a secret that the tools might print."""
    variants = {value}
    # The Software Center rewrites an e-mail address by replacing the
    # punctuation with underscores: someone@example.com -> someone_example_com
    variants.add(value.replace("@", "_"))
    variants.add(value.replace("@", "_").replace(".", "_"))
    variants.add(value.replace(".", "_"))
    return [v for v in variants if v]


def scrub(text: str, extra: list[str] | None = None) -> str:
    """Remove every known secret spelling from ``text``."""
    secrets: list[str] = []
    for env_name in ("QNX_PASSWORD", "QNX_LICENSE", "QNX_USER"):
        value = os.environ.get(env_name, "")
        if value:
            secrets.extend(_spelling_variants(value))
    for value in extra or []:
        if value:
            secrets.extend(_spelling_variants(value))

    # Longest first, so a password that contains the e-mail address is
    # replaced as a whole rather than in parts.
    for secret in sorted(set(secrets), key=len, reverse=True):
        text = text.replace(secret, _REDACTED)

    text = _KEY_RE.sub(_KEY_REDACTED, text)
    return text


def main() -> int:
    data = sys.stdin.read()
    sys.stdout.write(scrub(data))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
