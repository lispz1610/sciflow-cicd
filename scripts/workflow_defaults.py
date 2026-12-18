#!/usr/bin/env python3
"""Single source of truth for workflow defaults and check specification helpers."""

from __future__ import annotations

import re
from typing import Dict, Optional


DEFAULT_PYTHON_VERSIONS = ["3.11", "3.12"]
DEFAULT_TEST_COMMANDS = ["python3 -m unittest discover -s tests -p 'test_*.py'"]
DEFAULT_HOSTED_RUNNER = "ubuntu-24.04"
WORKFLOW_PATH_PATTERN = re.compile(r"^\.github/workflows/[^/]+\.ya?ml\Z")


def normalize_workflow_path(path: str) -> str:
    """Return a canonical ``.github/workflows/...`` path for a workflow file."""
    if not isinstance(path, str) or path.startswith(".github/workflows/"):
        return path
    return f".github/workflows/{path}"


def parse_check_spec(spec: str) -> Optional[Dict[str, str]]:
    """Parse a check specification into ``{check_name: workflow_path}``.

    Shared across Setup stage normalization so shorthand forms and
    workflow paths are validated identically.
    """
    if not isinstance(spec, str):
        return None
    stripped = spec.strip()
    if not stripped:
        return None
    tokens = [token.strip() for token in stripped.split(",") if token.strip()]
    if not tokens:
        return None

    checks: Dict[str, str] = {}
    for token in tokens:
        if "=" in token:
            left, right = [part.strip() for part in token.split("=", 1)]
            if not left or not right:
                return None
            if left.endswith((".yml", ".yaml")) or left.startswith(".github/"):
                workflow_path, check_name = left, right
            elif right.endswith((".yml", ".yaml")) or right.startswith(".github/"):
                check_name, workflow_path = left, right
            else:
                workflow_path, check_name = left, right
        else:
            check_name = token
            if "dependency-review" in check_name.lower():
                workflow_path = ".github/workflows/dependency-review.yml"
            else:
                workflow_path = ".github/workflows/ci.yml"

        workflow_path = normalize_workflow_path(workflow_path)
        if not check_name or not WORKFLOW_PATH_PATTERN.fullmatch(workflow_path):
            return None
        checks[check_name] = workflow_path

    return checks if checks else None
