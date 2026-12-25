# Copyright (c) 2025 Mohd Zain. SurfMind Backend.
# Licensed under the PolyForm Noncommercial License 1.0.0 (see LICENSE).
# Commercial use requires a separate license: https://surfmind.docschat.in/contact

"""Bump the minor version in `pyproject.toml` (1.82.0 -> 1.83.0).

`pyproject.toml` is the single source of truth: `APP_VERSION` and `/health`
read it live, and the README badge reads it from `main`. Used by the staging
workflow's versioning job. Prints the new version on stdout and, when run in
GitHub Actions, writes `version=<new>` to `$GITHUB_OUTPUT`.
"""

import os
import re
import sys
import tomllib
from pathlib import Path

PYPROJECT = Path(__file__).resolve().parents[1] / "pyproject.toml"
_VERSION_LINE = re.compile(r'^version = "(\d+)\.(\d+)\.(\d+)"$', re.MULTILINE)


def bump_minor(text: str) -> tuple[str, str]:
    """Return `(new_text, new_version)` with the minor bumped, patch reset."""
    match = _VERSION_LINE.search(text)
    if match is None:
        raise SystemExit('No `version = "X.Y.Z"` line found in pyproject.toml')
    declared = tomllib.loads(text)["project"]["version"]
    if declared != ".".join(match.groups()):
        raise SystemExit("First version line is not the [project] version")
    major, minor, _ = (int(part) for part in match.groups())
    new_version = f"{major}.{minor + 1}.0"
    new_text = (
        text[: match.start()] + f'version = "{new_version}"' + text[match.end() :]
    )
    return new_text, new_version


def main() -> int:
    """Rewrite `pyproject.toml` and report the new version."""
    new_text, new_version = bump_minor(PYPROJECT.read_text())
    PYPROJECT.write_text(new_text)
    print(new_version)
    output = os.environ.get("GITHUB_OUTPUT")
    if output:
        with open(output, "a") as f:
            f.write(f"version={new_version}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
