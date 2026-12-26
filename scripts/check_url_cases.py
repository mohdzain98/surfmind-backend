# Copyright (c) 2025 Mohd Zain. SurfMind Backend.
# Licensed under the PolyForm Noncommercial License 1.0.0 (see LICENSE).
# Commercial use requires a separate license: https://surfmind.docschat.in/contact

"""Check `normalize_url` against the shared fixtures in
`docs/url_normalization_cases.json`.

The extension's client-side port is tested against the same file, so a saved
star and an "open in a tab" badge agree with the server. Exits 1 on any
mismatch.
"""

import json
import sys
from pathlib import Path

from src.utility.url import normalize_url, url_match_hash

CASES = Path(__file__).resolve().parents[1] / "docs" / "url_normalization_cases.json"


def main() -> int:
    """Run every case, print failures, and return the process exit code."""
    cases = json.loads(CASES.read_text())
    failures = []
    for case in cases["valid"]:
        try:
            got = normalize_url(case["input"])
        except ValueError:
            got = "<rejected>"
        if got != case["expected"]:
            failures.append(f'{case["name"]}: expected {case["expected"]}, got {got}')
        elif url_match_hash(case["input"]) != case["expected_hash"]:
            failures.append(f'{case["name"]}: hash mismatch for {case["expected"]}')
    for case in cases["invalid"]:
        try:
            got = normalize_url(case["input"])
            failures.append(f'{case["name"]}: expected rejection, got {got}')
        except ValueError:
            pass
    for line in failures:
        print(f"FAIL {line}")
    total = len(cases["valid"]) + len(cases["invalid"])
    print(f"{total - len(failures)}/{total} URL cases pass")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
