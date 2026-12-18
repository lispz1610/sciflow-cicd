"""Public client exercise against a disposable scientific repository API."""

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from scripts import headless, setup_github_repo
from scripts.configure_github_repo import ApiError


class OptionalReadApi:
    def __init__(self):
        self.writes = []

    def request(self, method, path, payload=None):
        if method != "GET":
            self.writes.append((method, path, payload))
        base = "/repos/acme/science-sandbox"
        if path == base:
            return 200, {
                "full_name": "acme/science-sandbox", "visibility": "private",
                "default_branch": "main", "has_issues": False, "has_wiki": False,
                "has_projects": False, "allow_merge_commit": True,
                "allow_squash_merge": True, "allow_rebase_merge": True,
                "delete_branch_on_merge": False, "allow_update_branch": False,
            }
        if path == base + "/code-scanning/default-setup":
            raise ApiError("GET " + path + ": HTTP 403: code scanning is unavailable")
        if path.endswith("/rulesets?includes_parents=false&per_page=100&page=1"):
            return 200, []
        return 404, None


class ScienceClientExerciseTests(unittest.TestCase):
    def test_declarative_inventory_and_dry_run_survive_optional_codeql_403(self):
        api = OptionalReadApi()
        observed = setup_github_repo.inventory(api, "acme/science-sandbox")
        self.assertEqual(observed["codeql"]["status"], "inaccessible")
        self.assertEqual(api.writes, [])

        with tempfile.TemporaryDirectory() as directory:
            policy_path = Path(directory) / "policy.json"
            policy_path.write_text(json.dumps({
                "version": 2,
                "repository": "acme/science-sandbox",
                "stages": [{"name": "features", "enable": ["issues"]}],
            }), encoding="utf-8")
            output = io.StringIO()
            errors = io.StringIO()
            with patch("scripts.headless.GitHubApi", return_value=api), \
                 patch.dict(os.environ, {"GITHUB_TOKEN": "fake-token"}), \
                 contextlib.redirect_stdout(output), \
                 contextlib.redirect_stderr(errors):
                exit_code = headless.run_headless_apply(str(policy_path), apply=False)

        self.assertEqual(exit_code, 0, output.getvalue() + errors.getvalue())
        payload = json.loads(output.getvalue())
        self.assertEqual(payload["inventory"]["codeql"]["status"], "inaccessible")
        self.assertEqual(api.writes, [])
        self.assertEqual(errors.getvalue(), "")


if __name__ == "__main__":
    unittest.main()
