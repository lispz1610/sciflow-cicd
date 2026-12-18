"""Tests for headless policy apply integration."""

import copy
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch
from urllib.parse import unquote

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))
SCRIPTS_DIR = ROOT_DIR / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))
TESTS_DIR = ROOT_DIR / "tests"
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

from configure_github_repo import ApiError
from scripts.headless import run_headless_apply
from scripts.setup_github_repo import compute_policy_sha256, run_policy


def apply_with_plan(policy_path, repo=None, token=None):
    """Exercise Headless Mode with a saved public Dry-Run result."""
    preview = io.StringIO()
    with redirect_stdout(preview):
        run_headless_apply(policy_path, repo=repo, token=token, apply=False)
    with tempfile.TemporaryDirectory() as directory:
        plan_path = Path(directory) / "dry-run.json"
        plan_path.write_text(preview.getvalue(), encoding="utf-8")
        return run_headless_apply(policy_path, repo=repo, token=token,
                                  plan_path=str(plan_path))
from test_review_setup import review_stage


class TestHeadlessApplyMissingToken(unittest.TestCase):
    def test_missing_github_token_exits_1_with_error_on_stderr(self):
        """Missing GITHUB_TOKEN exits 1 with error on stderr."""
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            f.write(json.dumps({"version": 1, "stages": [{"name": "actions"}]}))
            f.flush()
            policy_path = f.name

        try:
            stderr = io.StringIO()
            with tempfile.TemporaryDirectory() as gh_cfg_dir:
                env_without_token = {k: v for k, v in os.environ.items() if k not in ("GITHUB_TOKEN", "GH_TOKEN")}
                env_without_token["GH_CONFIG_DIR"] = gh_cfg_dir
                with patch.dict(os.environ, env_without_token, clear=True), redirect_stderr(stderr):
                    exit_code = run_headless_apply(policy_path, repo="octocat/Hello-World")

            self.assertEqual(exit_code, 1)
            err_output = stderr.getvalue()
            self.assertIn("GITHUB_TOKEN", err_output)
            self.assertIn("Error:", err_output)
        finally:
            if os.path.exists(policy_path):
                os.remove(policy_path)


class TestHeadlessApplyFileLoading(unittest.TestCase):
    def test_nonexistent_policy_file_exits_1_with_error_on_stderr(self):
        """Nonexistent policy file exits 1 with error on stderr."""
        stderr = io.StringIO()
        with patch.dict(os.environ, {"GITHUB_TOKEN": "mock-token"}), redirect_stderr(stderr):
            exit_code = run_headless_apply("nonexistent_path_policy.json", repo="octocat/Hello-World")

        self.assertEqual(exit_code, 1)
        err_output = stderr.getvalue()
        self.assertIn("Error:", err_output)
        self.assertIn("nonexistent_path_policy.json", err_output)

    def test_malformed_json_exits_1_with_error_on_stderr(self):
        """Malformed JSON in policy file exits 1 with error on stderr."""
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            f.write("{invalid json: not valid")
            f.flush()
            policy_path = f.name

        try:
            stderr = io.StringIO()
            with patch.dict(os.environ, {"GITHUB_TOKEN": "mock-token"}), redirect_stderr(stderr):
                exit_code = run_headless_apply(policy_path, repo="octocat/Hello-World")

            self.assertEqual(exit_code, 1)
            err_output = stderr.getvalue()
            self.assertIn("Error:", err_output)
            self.assertTrue("json" in err_output.lower() or "decode" in err_output.lower())
        finally:
            if os.path.exists(policy_path):
                os.remove(policy_path)


class TestHeadlessApplyPolicySchema(unittest.TestCase):
    def test_public_review_is_rejected_before_any_write_with_safe_diagnostic(self):
        policy = {"version": 2, "repository": "acme/project", "stages": [
            {"name": "features", "enable": ["issues"]}, review_stage()]}
        with tempfile.TemporaryDirectory() as directory:
            policy_path = Path(directory) / "policy.json"
            policy_path.write_text(json.dumps(policy), encoding="utf-8")
            api = InventoryApi()
            api.repo["visibility"] = "public"
            stderr = io.StringIO()
            with patch("scripts.headless.GitHubApi", return_value=api), redirect_stderr(stderr):
                result = apply_with_plan(str(policy_path), token="mock-token")
        self.assertEqual(result, 2)
        self.assertEqual(api.writes, [])

    def test_invalid_policy_schema_exits_1_with_error_on_stderr(self):
        """Invalid policy schema (failed validate_policy) exits 1 with error on stderr."""
        invalid_policies = [
            {"version": 1},  # missing stages
            {"version": 3, "stages": [{"name": "actions"}]},  # invalid version
            {"version": 1, "stages": []},  # empty stages
            {"version": 1, "stages": [{"name": "unknown_stage"}]},  # unknown stage
            {"version": 1, "stages": [{"name": "actions"}], "unknown_field": True},  # extra key
            {"version": 1, "stages": [{"name": "features", "enable": ["invalid_feature"]}]},  # invalid enable
        ]
        for idx, bad_policy in enumerate(invalid_policies):
            with tempfile.NamedTemporaryFile("w", suffix=f"_{idx}.json", delete=False) as f:
                f.write(json.dumps(bad_policy))
                f.flush()
                policy_path = f.name

            try:
                stderr = io.StringIO()
                with patch.dict(os.environ, {"GITHUB_TOKEN": "mock-token"}), redirect_stderr(stderr):
                    exit_code = run_headless_apply(policy_path, repo="octocat/Hello-World")

                self.assertEqual(exit_code, 1, f"Expected exit code 1 for invalid policy: {bad_policy}")
                err_output = stderr.getvalue()
                self.assertIn("Error:", err_output)
            finally:
                if os.path.exists(policy_path):
                    os.remove(policy_path)


class TestHeadlessApplyRepositoryResolution(unittest.TestCase):
    def test_missing_repository_exits_1_with_error_on_stderr(self):
        """Missing repository (neither --repo nor policy['repository']) exits 1."""
        policy_without_repo = {"version": 1, "stages": [{"name": "actions"}]}
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            f.write(json.dumps(policy_without_repo))
            f.flush()
            policy_path = f.name

        try:
            stderr = io.StringIO()
            with patch.dict(os.environ, {"GITHUB_TOKEN": "mock-token"}), redirect_stderr(stderr):
                exit_code = run_headless_apply(policy_path, repo=None)

            self.assertEqual(exit_code, 1)
            err_output = stderr.getvalue()
            self.assertIn("Error:", err_output)
            self.assertIn("repository", err_output.lower())
        finally:
            if os.path.exists(policy_path):
                os.remove(policy_path)

    def test_invalid_repository_format_exits_1_with_error_on_stderr(self):
        """Invalid repository format provided via repo argument exits 1."""
        policy = {"version": 1, "stages": [{"name": "actions"}]}
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            f.write(json.dumps(policy))
            f.flush()
            policy_path = f.name

        try:
            stderr = io.StringIO()
            with patch.dict(os.environ, {"GITHUB_TOKEN": "mock-token"}), redirect_stderr(stderr):
                exit_code = run_headless_apply(policy_path, repo="invalid-not-owner-repo")

            self.assertEqual(exit_code, 1)
            err_output = stderr.getvalue()
            self.assertIn("Error:", err_output)
            self.assertIn("repository", err_output.lower())
        finally:
            if os.path.exists(policy_path):
                os.remove(policy_path)


from api_test_support import InventoryApi


class TestHeadlessApplySuccess(unittest.TestCase):
    def test_successful_apply_with_repo_flag_prints_json_and_exits_0(self):
        """Successful apply with --repo executes run_policy, prints formatted JSON, exits 0."""
        policy = {"version": 1, "stages": [{"name": "actions"}]}
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            f.write(json.dumps(policy))
            f.flush()
            policy_path = f.name

        try:
            stdout = io.StringIO()
            stderr = io.StringIO()
            api = InventoryApi()
            with patch("scripts.headless.GitHubApi", return_value=api), \
                 patch.dict(os.environ, {"GITHUB_TOKEN": "mock-token"}), \
                 redirect_stdout(stdout), redirect_stderr(stderr):
                exit_code = apply_with_plan(policy_path, repo="acme/project")

            self.assertEqual(exit_code, 0)
            self.assertEqual(stderr.getvalue(), "")
            output_data = json.loads(stdout.getvalue())
            self.assertEqual(output_data["mode"], "apply")
            self.assertEqual(output_data["repository"], "acme/project")
            self.assertTrue(len(output_data["changes"]) > 0)
            self.assertTrue(all(c["status"] == "verified" for c in output_data["changes"]))
        finally:
            if os.path.exists(policy_path):
                os.remove(policy_path)

    def test_successful_apply_with_policy_repository_prints_json_and_exits_0(self):
        """Successful apply with policy['repository'] executes run_policy, prints formatted JSON, exits 0."""
        policy = {
            "version": 1,
            "repository": "acme/project",
            "stages": [{"name": "actions"}],
        }
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            f.write(json.dumps(policy))
            f.flush()
            policy_path = f.name

        try:
            stdout = io.StringIO()
            stderr = io.StringIO()
            api = InventoryApi()
            with patch("scripts.headless.GitHubApi", return_value=api), \
                 patch.dict(os.environ, {"GITHUB_TOKEN": "mock-token"}), \
                 redirect_stdout(stdout), redirect_stderr(stderr):
                exit_code = apply_with_plan(policy_path, repo=None)

            self.assertEqual(exit_code, 0)
            self.assertEqual(stderr.getvalue(), "")
            output_data = json.loads(stdout.getvalue())
            self.assertEqual(output_data["mode"], "apply")
            self.assertEqual(output_data["repository"], "acme/project")
        finally:
            if os.path.exists(policy_path):
                os.remove(policy_path)

    def test_repo_flag_overrides_policy_repository(self):
        """CLI --repo overrides policy['repository']."""
        policy = {
            "version": 1,
            "repository": "other/ignore-me",
            "stages": [{"name": "actions"}],
        }
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            f.write(json.dumps(policy))
            f.flush()
            policy_path = f.name

        try:
            stdout = io.StringIO()
            api = InventoryApi()
            with patch("scripts.headless.GitHubApi", return_value=api), \
                 patch.dict(os.environ, {"GITHUB_TOKEN": "mock-token"}), \
                 redirect_stdout(stdout):
                exit_code = apply_with_plan(policy_path, repo="acme/project")

            self.assertEqual(exit_code, 0)
            output_data = json.loads(stdout.getvalue())
            self.assertEqual(output_data["repository"], "acme/project")
        finally:
            if os.path.exists(policy_path):
                os.remove(policy_path)


class TestHeadlessApplyBlockedAndUnverified(unittest.TestCase):
    def test_blocked_change_status_prints_json_and_exits_2(self):
        """Blocked change status in run_policy result prints JSON and exits 2."""
        class BlockedApi(InventoryApi):
            def request(self, method, path, payload=None):
                if method == "GET" and path == "/repos/acme/project/actions/permissions":
                    raise ApiError("HTTP 403 Forbidden")
                return super().request(method, path, payload)

        policy = {"version": 1, "stages": [{"name": "actions"}]}
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            f.write(json.dumps(policy))
            f.flush()
            policy_path = f.name

        try:
            stdout = io.StringIO()
            stderr = io.StringIO()
            api = BlockedApi()
            with patch("scripts.headless.GitHubApi", return_value=api), \
                 patch.dict(os.environ, {"GITHUB_TOKEN": "mock-token"}), \
                 redirect_stdout(stdout), redirect_stderr(stderr):
                exit_code = apply_with_plan(policy_path, repo="acme/project")

            self.assertEqual(exit_code, 2)
            output_data = json.loads(stdout.getvalue())
            self.assertTrue(any(c["status"] == "blocked" for c in output_data["changes"]))
        finally:
            if os.path.exists(policy_path):
                os.remove(policy_path)

    def test_unverified_change_status_prints_json_and_exits_2(self):
        """Unverified change status in run_policy result prints JSON and exits 2."""
        class IgnoringApi(InventoryApi):
            def request(self, method, path, payload=None):
                if method == "PUT" and path == "/repos/acme/project/actions/permissions":
                    self.writes.append((method, path, payload))
                    # Ignore the write; don't update self.actions
                    return 200, {}
                return super().request(method, path, payload)

        policy = {"version": 1, "stages": [{"name": "actions"}]}
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            f.write(json.dumps(policy))
            f.flush()
            policy_path = f.name

        try:
            stdout = io.StringIO()
            stderr = io.StringIO()
            api = IgnoringApi()
            with patch("scripts.headless.GitHubApi", return_value=api), \
                 patch.dict(os.environ, {"GITHUB_TOKEN": "mock-token"}), \
                 redirect_stdout(stdout), redirect_stderr(stderr):
                exit_code = apply_with_plan(policy_path, repo="acme/project")

            self.assertEqual(exit_code, 2)
            output_data = json.loads(stdout.getvalue())
            self.assertTrue(any(c["status"] == "unverified" for c in output_data["changes"]))
        finally:
            if os.path.exists(policy_path):
                os.remove(policy_path)


class TestHeadlessApplyApiError(unittest.TestCase):
    def test_api_error_during_apply_reports_failed_operation_and_recovery(self):
        """A write failure preserves the computed Dry-Run and reports recovery."""
        class FailingWriteApi(InventoryApi):
            def request(self, method, path, payload=None):
                if method == "PUT" and path == "/repos/acme/project/actions/permissions":
                    raise ApiError("HTTP 500 Internal Server Error")
                return super().request(method, path, payload)

        policy = {"version": 1, "stages": [{"name": "actions"}]}
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            f.write(json.dumps(policy))
            f.flush()
            policy_path = f.name

        try:
            stdout = io.StringIO()
            stderr = io.StringIO()
            api = FailingWriteApi()
            with patch("scripts.headless.GitHubApi", return_value=api), \
                 patch.dict(os.environ, {"GITHUB_TOKEN": "mock-token"}), \
                 redirect_stdout(stdout), redirect_stderr(stderr):
                exit_code = apply_with_plan(policy_path, repo="acme/project")

            self.assertEqual(exit_code, 2)
            result = json.loads(stdout.getvalue())
            self.assertEqual(result["changes"][0]["status"], "failed")
            self.assertIn("HTTP 500", result["changes"][0]["reason"])
            self.assertIn("recovery", result)
            self.assertTrue(result["changes"])
        finally:
            if os.path.exists(policy_path):
                os.remove(policy_path)


class TestHeadlessApplyFilesStage(unittest.TestCase):
    def test_files_stage_relative_source_paths_resolved(self):
        """Relative file paths in files stages are resolved relative to policy file."""
        with tempfile.TemporaryDirectory() as tmpdir:
            tmpdir_path = Path(tmpdir)
            content_file = tmpdir_path / "custom-template.md"
            content_file.write_text("template content", encoding="utf-8")

            policy = {
                "version": 1,
                "repository": "acme/project",
                "stages": [
                    {
                        "name": "files",
                        "items": [
                            {
                                "path": ".github/template.md",
                                "source": "custom-template.md",
                            }
                        ],
                    }
                ],
            }
            policy_file = tmpdir_path / "policy.json"
            policy_file.write_text(json.dumps(policy), encoding="utf-8")

            resolved_sources = []

            def fake_run_policy(api, repository, resolved_policy, apply=False,
                                accepted_dry_run=None, accepted_plan=None, **kwargs):
                for stage in resolved_policy.get("stages", []):
                    if stage.get("name") == "files":
                        for item in stage.get("items", []):
                            resolved_sources.append(item.get("source"))
                return {"mode": "apply" if apply else "dry-run", "repository": repository, "changes": []}

            with patch("scripts.headless.GitHubApi"), patch("scripts.headless.inventory", return_value={}), \
                 patch("scripts.headless.run_policy", side_effect=fake_run_policy), \
                 patch.dict(os.environ, {"GITHUB_TOKEN": "mock-token"}), \
                 redirect_stdout(io.StringIO()):
                exit_code = apply_with_plan(str(policy_file))

            self.assertEqual(exit_code, 0)
            self.assertEqual(len(resolved_sources), 2)
            self.assertEqual(resolved_sources[0], str(content_file.resolve()))


SCIFLOW_CICD = ROOT_DIR / "sciflow-cicd"


class TestHeadlessApplyCliSubprocess(unittest.TestCase):
    def test_cli_subprocess_missing_token_exits_1(self):
        """sciflow-cicd apply without GITHUB_TOKEN exits 1 with error on stderr."""
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            f.write(json.dumps({"version": 1, "repository": "acme/repo", "stages": [{"name": "actions"}]}))
            f.flush()
            policy_path = f.name

        try:
            with tempfile.TemporaryDirectory() as gh_cfg_dir:
                env = {k: v for k, v in os.environ.items() if k not in ("GITHUB_TOKEN", "GH_TOKEN")}
                env["GH_CONFIG_DIR"] = gh_cfg_dir
                proc = subprocess.run(
                    [str(SCIFLOW_CICD), "apply", "--policy", policy_path],
                    capture_output=True,
                    text=True,
                    env=env,
                )
            self.assertEqual(proc.returncode, 1)
            self.assertIn("error:", proc.stderr.lower())
            self.assertIn("github_token", proc.stderr.lower())
        finally:
            if os.path.exists(policy_path):
                os.remove(policy_path)

    def test_cli_subprocess_nonexistent_policy_exits_1(self):
        """sciflow-cicd apply with nonexistent policy file exits 1 with error on stderr."""
        proc = subprocess.run(
            [str(SCIFLOW_CICD), "apply", "--policy", "nonexistent_cli_policy.json"],
            capture_output=True,
            text=True,
            env=dict(os.environ, GITHUB_TOKEN="mock-token"),
        )
        self.assertEqual(proc.returncode, 1)
        self.assertIn("error:", proc.stderr.lower())
        self.assertIn("nonexistent_cli_policy.json", proc.stderr.lower())

    def test_cli_subprocess_missing_repository_exits_1(self):
        """sciflow-cicd apply with missing repository exits 1 with error on stderr."""
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            f.write(json.dumps({"version": 1, "stages": [{"name": "actions"}]}))
            f.flush()
            policy_path = f.name

        try:
            proc = subprocess.run(
                [str(SCIFLOW_CICD), "apply", "--policy", policy_path],
                capture_output=True,
                text=True,
                env=dict(os.environ, GITHUB_TOKEN="mock-token"),
            )
            self.assertEqual(proc.returncode, 1)
            self.assertIn("error:", proc.stderr.lower())
            self.assertIn("repository", proc.stderr.lower())
        finally:
            if os.path.exists(policy_path):
                os.remove(policy_path)

    def test_cli_subprocess_invalid_schema_exits_1(self):
        """sciflow-cicd apply with invalid schema exits 1 with error on stderr."""
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            f.write(json.dumps({"version": 99, "stages": []}))
            f.flush()
            policy_path = f.name

        try:
            proc = subprocess.run(
                [str(SCIFLOW_CICD), "apply", "--policy", policy_path, "--repo", "acme/project"],
                capture_output=True,
                text=True,
                env=dict(os.environ, GITHUB_TOKEN="mock-token"),
            )
            self.assertEqual(proc.returncode, 1)
            self.assertIn("error:", proc.stderr.lower())
        finally:
            if os.path.exists(policy_path):
                os.remove(policy_path)


class _PublicWorkflowApi(InventoryApi):
    """InventoryApi for a public repository that supports workflow staging and apply."""

    def __init__(self):
        super().__init__()
        self.repo["visibility"] = "public"
        self.refs = {"master": "1" * 40}
        self.files = {}
        self.pulls = []

    def request(self, method, path, payload=None):
        base = "/repos/acme/project"
        if method == "GET" and "/git/commits/" in path:
            return 200, {"sha": path.rsplit("/", 1)[-1]}
        if method == "GET" and path.startswith(base + "/git/ref/heads/"):
            branch = unquote(path.removeprefix(base + "/git/ref/heads/"))
            if branch in self.refs:
                return 200, {"object": {"sha": self.refs[branch]}}
            return 404, None
        if method == "POST" and path == base + "/git/refs":
            branch = payload["ref"].removeprefix("refs/heads/")
            self.refs[branch] = payload["sha"]
            return 201, {"ref": payload["ref"]}
        if method == "GET" and path.startswith(base + "/compare/"):
            branch = unquote(path.split("...", 1)[1])
            files = [
                {"filename": fn, "status": "added"}
                for (ref, fn) in self.files
                if ref == branch
            ]
            return 200, {"files": files, "commits": []}
        if path.startswith(base + "/contents/"):
            parts = path.split("?ref=")
            filename = unquote(parts[0].removeprefix(base + "/contents/"))
            branch = unquote(parts[1]) if len(parts) > 1 else (payload or {}).get("branch", "master")
            if method == "GET":
                entry = self.files.get((branch, filename))
                if entry is None:
                    return 404, None
                return 200, entry
            if method == "PUT":
                self.writes.append((method, path, payload))
                self.files[(branch, filename)] = {
                    "type": "file",
                    "encoding": "base64",
                    "content": payload["content"],
                    "sha": "2" * 40,
                }
                return 201, {"content": {"sha": "2" * 40}}
        if method == "GET" and path.startswith(base + "/pulls/"):
            num = int(path.removeprefix(base + "/pulls/"))
            for pr in self.pulls:
                if pr["number"] == num:
                    return 200, pr
            return 404, None
        if method == "GET" and path.startswith(base + "/pulls"):
            return 200, self.pulls
        if method == "POST" and path == base + "/pulls":
            self.writes.append((method, path, payload))
            pr = {
                "number": len(self.pulls) + 1,
                "html_url": f"https://github.com/acme/project/pull/{len(self.pulls) + 1}",
                "draft": bool(payload.get("draft")),
                "head": {"ref": payload["head"]},
                "base": {"ref": payload["base"]},
            }
            self.pulls.append(pr)
            return 201, pr
        return super().request(method, path, payload)


class TestHeadlessApplyPublicSelfHostedForkGuard(unittest.TestCase):
    """Regression tests for Issue #69: public self-hosted pull_request fork_guard mutation."""

    @staticmethod
    def _public_self_hosted_policy():
        return {
            "version": 2,
            "repository": "acme/project",
            "stages": [
                {
                    "name": "workflows",
                    "workflows": [
                        {
                            "template": "pr-ci",
                            "template_version": 1,
                            "filename": "ci.yml",
                            "triggers": ["pull_request"],
                            "checkout_sha": "11bd71901bbe5b1630ceea73d27597364c9af683",
                            "commands": ["pytest"],
                            "runs_on": "self-hosted",
                        }
                    ],
                }
            ],
        }

    def test_run_policy_does_not_mutate_input_policy_on_public_self_hosted_pr(self):
        """run_policy must not mutate the caller's policy dictionary in-place."""
        policy = self._public_self_hosted_policy()
        original_policy = copy.deepcopy(policy)
        api = _PublicWorkflowApi()

        result = run_policy(api, "acme/project", policy, apply=False)

        self.assertEqual(policy, original_policy)
        self.assertNotIn("fork_guard", policy["stages"][0]["workflows"][0])
        self.assertEqual(result["policy_sha256"], compute_policy_sha256(original_policy))

    def test_headless_dry_run_then_apply_succeeds_with_matching_policy_sha256(self):
        """run_headless_apply(apply=False) followed by apply=True succeeds with matching policy_sha256."""
        policy = self._public_self_hosted_policy()
        expected_sha = compute_policy_sha256(policy)
        api = _PublicWorkflowApi()

        with tempfile.TemporaryDirectory() as tmpdir:
            tmpdir_path = Path(tmpdir)
            policy_path = tmpdir_path / "policy.json"
            plan_path = tmpdir_path / "dry-run.json"
            policy_path.write_text(json.dumps(policy), encoding="utf-8")

            dry_run_stdout = io.StringIO()
            with patch("scripts.headless.GitHubApi", return_value=api), \
                 patch.dict(os.environ, {"GITHUB_TOKEN": "mock-token"}), \
                 redirect_stdout(dry_run_stdout):
                dry_run_exit = run_headless_apply(str(policy_path), apply=False)

            self.assertEqual(dry_run_exit, 0)
            dry_run_data = json.loads(dry_run_stdout.getvalue())
            self.assertEqual(dry_run_data["policy_sha256"], expected_sha)
            plan_path.write_text(dry_run_stdout.getvalue(), encoding="utf-8")

            apply_stdout = io.StringIO()
            apply_stderr = io.StringIO()
            with patch("scripts.headless.GitHubApi", return_value=api), \
                 patch.dict(os.environ, {"GITHUB_TOKEN": "mock-token"}), \
                 redirect_stdout(apply_stdout), redirect_stderr(apply_stderr):
                apply_exit = run_headless_apply(
                    str(policy_path), apply=True, dry_run_path=str(plan_path)
                )

            self.assertEqual(apply_exit, 0, msg=f"stderr={apply_stderr.getvalue()} stdout={apply_stdout.getvalue()}")
            apply_data = json.loads(apply_stdout.getvalue())
            self.assertEqual(apply_data["mode"], "apply")
            self.assertTrue(apply_data["changes"])
            self.assertTrue(
                all(c["status"] in ("verified", "staged", "applied", "pending") for c in apply_data["changes"]),
                msg=f"unexpected statuses: {apply_data['changes']}",
            )

    def test_declarative_policy_dry_run_and_apply_in_headless_mode(self):
        """Saving Policy and Dry-Run from Declarative Setup on a public repo applies cleanly."""
        policy = self._public_self_hosted_policy()
        saved_policy = copy.deepcopy(policy)
        api = _PublicWorkflowApi()

        with tempfile.TemporaryDirectory() as tmpdir:
            tmpdir_path = Path(tmpdir)
            policy_path = tmpdir_path / "policy.json"
            plan_path = tmpdir_path / "dry-run.json"
            policy_path.write_text(json.dumps(saved_policy), encoding="utf-8")

            dry_stdout = io.StringIO()
            dry_stderr = io.StringIO()
            with patch("scripts.headless.GitHubApi", return_value=api), \
                 patch.dict(os.environ, {"GITHUB_TOKEN": "mock-token"}), \
                 redirect_stdout(dry_stdout), redirect_stderr(dry_stderr):
                dry_exit = run_headless_apply(str(policy_path), apply=False)
            self.assertEqual(dry_exit, 0, msg=f"stderr={dry_stderr.getvalue()} stdout={dry_stdout.getvalue()}")
            plan_path.write_text(dry_stdout.getvalue(), encoding="utf-8")

            apply_stdout = io.StringIO()
            apply_stderr = io.StringIO()
            with patch("scripts.headless.GitHubApi", return_value=api), \
                 patch.dict(os.environ, {"GITHUB_TOKEN": "mock-token"}), \
                 redirect_stdout(apply_stdout), redirect_stderr(apply_stderr):
                apply_exit = run_headless_apply(
                    str(policy_path), apply=True, dry_run_path=str(plan_path)
                )

            self.assertEqual(apply_exit, 0, msg=f"stderr={apply_stderr.getvalue()} stdout={apply_stdout.getvalue()}")
            apply_data = json.loads(apply_stdout.getvalue())
            self.assertEqual(apply_data["mode"], "apply")
            self.assertTrue(apply_data["changes"])
            self.assertTrue(
                all(c["status"] in ("verified", "staged", "applied", "pending") for c in apply_data["changes"]),
                msg=f"unexpected statuses: {apply_data['changes']}",
            )


class TestHeadlessIssueStateGateExpectedShas(unittest.TestCase):
    """End-to-end Headless Mode tests for Issue State Gate multi-file expected_shas."""

    def _seed_suite_api(self, changed_paths):
        import base64
        from scripts.install_github_workflows import render_issue_state_gate_suite

        api = _PublicWorkflowApi()
        suite = render_issue_state_gate_suite()
        shas = {}
        for index, (path, (content, _)) in enumerate(suite.items(), start=1):
            blob = content + (b"# outdated\n" if path in changed_paths else b"")
            sha = f"{index:040x}"
            shas[path] = sha
            api.files[("master", path)] = {
                "type": "file",
                "encoding": "base64",
                "content": base64.b64encode(blob).decode("ascii"),
                "sha": sha,
            }
        return api, suite, shas

    def test_invalid_expected_shas_exits_1_before_api_calls(self):
        bad_policy = {
            "version": 2,
            "repository": "acme/project",
            "stages": [{
                "name": "workflows",
                "workflows": [{
                    "template": "issue-state-gate",
                    "template_version": 1,
                    "filename": "issue-state-gate.yml",
                    "expected_shas": {".github/workflows/unknown.yml": "a" * 40},
                }],
            }],
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            policy_path = Path(tmpdir) / "policy.json"
            policy_path.write_text(json.dumps(bad_policy), encoding="utf-8")
            stderr = io.StringIO()
            with patch("scripts.headless.GitHubApi") as mock_api, \
                 patch.dict(os.environ, {"GITHUB_TOKEN": "mock-token"}), \
                 redirect_stderr(stderr):
                code = run_headless_apply(str(policy_path), apply=False)
            self.assertEqual(code, 1)
            mock_api.assert_not_called()
            self.assertIn("unknown suite path", stderr.getvalue())

    def test_unacknowledged_companion_drift_exits_2_with_drifting_path(self):
        script_path = "scripts/issue_state_gate.py"
        api, _, _ = self._seed_suite_api({script_path})
        policy = {
            "version": 2,
            "repository": "acme/project",
            "stages": [{"name": "issue-state-gate"}],
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            policy_path = Path(tmpdir) / "policy.json"
            policy_path.write_text(json.dumps(policy), encoding="utf-8")
            stdout = io.StringIO()
            with patch("scripts.headless.GitHubApi", return_value=api), \
                 patch.dict(os.environ, {"GITHUB_TOKEN": "mock-token"}), \
                 redirect_stdout(stdout):
                code = run_headless_apply(str(policy_path), apply=False)
            self.assertEqual(code, 2)
            payload = json.loads(stdout.getvalue())
            self.assertIn(script_path, json.dumps(payload))

    def test_headless_dry_run_apply_and_noop_convergence(self):
        import base64

        companion_path = ".github/workflows/issue-state-gate-refresh.yml"
        script_path = "scripts/issue_state_gate.py"
        api, suite, shas = self._seed_suite_api({companion_path, script_path})
        policy = {
            "version": 2,
            "repository": "acme/project",
            "stages": [{
                "name": "workflows",
                "workflows": [{
                    "template": "issue-state-gate",
                    "template_version": 1,
                    "filename": "issue-state-gate.yml",
                    "expected_shas": {
                        companion_path: shas[companion_path],
                        script_path: shas[script_path],
                    },
                }],
            }],
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            policy_path = Path(tmpdir) / "policy.json"
            plan_path = Path(tmpdir) / "dry-run.json"
            policy_path.write_text(json.dumps(policy), encoding="utf-8")

            dry_out = io.StringIO()
            with patch("scripts.headless.GitHubApi", return_value=api), \
                 patch.dict(os.environ, {"GITHUB_TOKEN": "mock-token"}), \
                 redirect_stdout(dry_out):
                dry_code = run_headless_apply(str(policy_path), apply=False)
            self.assertEqual(dry_code, 0)
            dry_data = json.loads(dry_out.getvalue())
            self.assertEqual({c["path"] for c in dry_data["changes"]}, {companion_path, script_path})
            plan_path.write_text(dry_out.getvalue(), encoding="utf-8")

            apply_out = io.StringIO()
            with patch("scripts.headless.GitHubApi", return_value=api), \
                 patch.dict(os.environ, {"GITHUB_TOKEN": "mock-token"}), \
                 redirect_stdout(apply_out):
                apply_code = run_headless_apply(str(policy_path), apply=True, dry_run_path=str(plan_path))
            self.assertEqual(apply_code, 0)
            apply_data = json.loads(apply_out.getvalue())
            self.assertIsNotNone(apply_data.get("setup_pull_request"))
            self.assertEqual({c["path"] for c in apply_data["changes"]}, {companion_path, script_path})

            # Simulate PR merge onto default branch -> repeat dry-run is no-op (exit 0)
            for path in (companion_path, script_path):
                api.files[("master", path)] = {
                    "type": "file",
                    "encoding": "base64",
                    "content": base64.b64encode(suite[path][0]).decode("ascii"),
                    "sha": "f" * 40,
                }
            noop_out = io.StringIO()
            with patch("scripts.headless.GitHubApi", return_value=api), \
                 patch.dict(os.environ, {"GITHUB_TOKEN": "mock-token"}), \
                 redirect_stdout(noop_out):
                noop_code = run_headless_apply(str(policy_path), apply=False)
            self.assertEqual(noop_code, 0)
            noop_data = json.loads(noop_out.getvalue())
            self.assertEqual(noop_data.get("status"), "no-op")
            self.assertEqual(noop_data["changes"], [])


class TestHeadlessDocumentationFreshnessExpectedShas(unittest.TestCase):
    """End-to-end Headless Mode tests for Documentation Freshness Audit expected_shas & standalone stage."""

    def test_invalid_expected_shas_on_agent_skills_or_doc_freshness_exits_1_before_api_calls(self):
        bad_policies = [
            {
                "version": 2,
                "repository": "acme/project",
                "stages": [{
                    "name": "agent-skills",
                    "bundle": "mattpocock",
                    "expected_shas": {"docs/other.md": "a" * 40},
                }],
            },
            {
                "version": 1,
                "repository": "acme/project",
                "stages": [{
                    "name": "documentation-freshness",
                    "expected_shas": {"docs/documentation-freshness.md": "not-a-sha"},
                }],
            },
            {
                "version": 2,
                "repository": "acme/project",
                "stages": [{
                    "name": "documentation-freshness",
                    "expected_sha": "a" * 40,
                    "expected_shas": {".github/workflows/documentation-freshness.yml": "b" * 40},
                }],
            },
            {
                "version": 2,
                "repository": "acme/project",
                "stages": [
                    {
                        "name": "agent-skills",
                        "bundle": "mattpocock",
                        "expected_shas": {"docs/documentation-freshness.md": "a" * 40},
                    },
                    {
                        "name": "documentation-freshness",
                        "expected_shas": {"docs/documentation-freshness.md": "b" * 40},
                    },
                ],
            },
        ]
        for policy in bad_policies:
            with tempfile.TemporaryDirectory() as tmpdir:
                policy_path = Path(tmpdir) / "policy.json"
                policy_path.write_text(json.dumps(policy), encoding="utf-8")
                stderr = io.StringIO()
                with patch("scripts.headless.GitHubApi") as mock_api, \
                     patch.dict(os.environ, {"GITHUB_TOKEN": "mock-token"}), \
                     redirect_stderr(stderr):
                    code = run_headless_apply(str(policy_path), apply=False)
                self.assertEqual(code, 1, f"expected exit 1 for {policy}; stderr={stderr.getvalue()}")
                mock_api.assert_not_called()

    def test_valid_documentation_freshness_policy_v1_and_v2_schemas_accepted(self):
        from scripts.setup_github_repo import validate_policy

        validate_policy({
            "version": 1,
            "stages": [{
                "name": "documentation-freshness",
                "expected_sha": "a" * 40,
                "expected_shas": {"docs/documentation-freshness.md": "b" * 40},
            }],
        })
        validate_policy({
            "version": 2,
            "stages": [
                {
                    "name": "agent-skills",
                    "bundle": "mattpocock",
                    "expected_shas": {"scripts/documentation_issue_reporter.py": "c" * 40},
                },
                {
                    "name": "documentation-freshness",
                    "expected_sha": "a" * 40,
                },
            ],
        })

    def _seed_doc_suite_api(self, changed_paths, include_skills=False):
        import base64
        from scripts.install_github_workflows import _agent_skills_bundle, render_documentation_suite

        api = _PublicWorkflowApi()
        suite = render_documentation_suite()
        shas = {}
        for index, (path, (content, _)) in enumerate(suite.items(), start=1):
            blob = content + (b"# outdated\n" if path in changed_paths else b"")
            sha = f"{index:040x}"
            shas[path] = sha
            api.files[("master", path)] = {
                "type": "file",
                "encoding": "base64",
                "content": base64.b64encode(blob).decode("ascii"),
                "sha": sha,
            }
        if include_skills:
            skill_files, _ = _agent_skills_bundle()
            for index, (path, content) in enumerate(skill_files.items(), start=100):
                api.files[("master", path)] = {
                    "type": "file",
                    "encoding": "base64",
                    "content": base64.b64encode(content).decode("ascii"),
                    "sha": f"{index:040x}",
                }
        return api, suite, shas

    def test_coupled_agent_skills_expected_shas_upgrade_and_convergence(self):
        import base64

        wf_path = ".github/workflows/documentation-freshness.yml"
        script_path = "scripts/documentation_issue_reporter.py"
        guide_path = "docs/documentation-freshness.md"
        api, suite, shas = self._seed_doc_suite_api({wf_path, script_path, guide_path}, include_skills=True)

        # Unacknowledged companion & guide drift exits 2
        unack_policy = {
            "version": 2,
            "repository": "acme/project",
            "stages": [{
                "name": "agent-skills",
                "bundle": "mattpocock",
                "expected_sha": shas[wf_path],
            }],
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            policy_path = Path(tmpdir) / "policy.json"
            policy_path.write_text(json.dumps(unack_policy), encoding="utf-8")
            stdout = io.StringIO()
            with patch("scripts.headless.GitHubApi", return_value=api), \
                 patch.dict(os.environ, {"GITHUB_TOKEN": "mock-token"}), \
                 redirect_stdout(stdout):
                code = run_headless_apply(str(policy_path), apply=False)
            self.assertEqual(code, 2)
            out = json.loads(stdout.getvalue())
            blocked_reason = out["changes"][0]["reason"]
            self.assertIn(script_path, blocked_reason)
            self.assertIn(guide_path, blocked_reason)
            self.assertIn("expected_sha", blocked_reason)

        # Acknowledged expected_sha + expected_shas stages all three in one Setup PR and converges
        ack_policy = {
            "version": 2,
            "repository": "acme/project",
            "stages": [{
                "name": "agent-skills",
                "bundle": "mattpocock",
                "expected_sha": shas[wf_path],
                "expected_shas": {
                    script_path: shas[script_path],
                    guide_path: shas[guide_path],
                },
            }],
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            policy_path = Path(tmpdir) / "policy.json"
            plan_path = Path(tmpdir) / "dry-run.json"
            policy_path.write_text(json.dumps(ack_policy), encoding="utf-8")

            dry_out = io.StringIO()
            with patch("scripts.headless.GitHubApi", return_value=api), \
                 patch.dict(os.environ, {"GITHUB_TOKEN": "mock-token"}), \
                 redirect_stdout(dry_out):
                dry_code = run_headless_apply(str(policy_path), apply=False)
            self.assertEqual(dry_code, 0, dry_out.getvalue())
            dry_data = json.loads(dry_out.getvalue())
            self.assertEqual({c["path"] for c in dry_data["changes"]}, {wf_path, script_path, guide_path})
            plan_path.write_text(dry_out.getvalue(), encoding="utf-8")

            apply_out = io.StringIO()
            with patch("scripts.headless.GitHubApi", return_value=api), \
                 patch.dict(os.environ, {"GITHUB_TOKEN": "mock-token"}), \
                 redirect_stdout(apply_out):
                apply_code = run_headless_apply(str(policy_path), apply=True, dry_run_path=str(plan_path))
            self.assertEqual(apply_code, 0, apply_out.getvalue())
            apply_data = json.loads(apply_out.getvalue())
            self.assertIsNotNone(apply_data.get("setup_pull_request"))
            self.assertEqual({c["path"] for c in apply_data["changes"]}, {wf_path, script_path, guide_path})

            # Simulate PR merge -> repeat dry-run converges to no-op
            for path in (wf_path, script_path, guide_path):
                api.files[("master", path)] = {
                    "type": "file",
                    "encoding": "base64",
                    "content": base64.b64encode(suite[path][0]).decode("ascii"),
                    "sha": "f" * 40,
                }
            noop_out = io.StringIO()
            with patch("scripts.headless.GitHubApi", return_value=api), \
                 patch.dict(os.environ, {"GITHUB_TOKEN": "mock-token"}), \
                 redirect_stdout(noop_out):
                noop_code = run_headless_apply(str(policy_path), apply=False)
            self.assertEqual(noop_code, 0)
            noop_data = json.loads(noop_out.getvalue())
            self.assertEqual(noop_data.get("status"), "no-op")
            self.assertEqual(noop_data["changes"], [])

    def test_standalone_and_combined_documentation_freshness_stage_headless(self):
        script_path = "scripts/documentation_audit_runner.py"
        api, _, shas = self._seed_doc_suite_api({script_path}, include_skills=True)

        # Standalone Policy v1
        standalone_policy = {
            "version": 1,
            "repository": "acme/project",
            "stages": [{
                "name": "documentation-freshness",
                "expected_shas": {script_path: shas[script_path]},
            }],
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            policy_path = Path(tmpdir) / "policy.json"
            policy_path.write_text(json.dumps(standalone_policy), encoding="utf-8")
            dry_out = io.StringIO()
            with patch("scripts.headless.GitHubApi", return_value=api), \
                 patch.dict(os.environ, {"GITHUB_TOKEN": "mock-token"}), \
                 redirect_stdout(dry_out):
                code = run_headless_apply(str(policy_path), apply=False)
            self.assertEqual(code, 0, dry_out.getvalue())
            dry_data = json.loads(dry_out.getvalue())
            self.assertEqual([c["path"] for c in dry_data["changes"]], [script_path])
            self.assertEqual(dry_data["changes"][0]["stage"], "documentation-freshness")

        # Combined agent-skills + documentation-freshness emits no duplicate paths
        combined_policy = {
            "version": 2,
            "repository": "acme/project",
            "stages": [
                {"name": "agent-skills", "bundle": "mattpocock"},
                {"name": "documentation-freshness", "expected_shas": {script_path: shas[script_path]}},
            ],
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            policy_path = Path(tmpdir) / "policy.json"
            policy_path.write_text(json.dumps(combined_policy), encoding="utf-8")
            dry_out = io.StringIO()
            with patch("scripts.headless.GitHubApi", return_value=api), \
                 patch.dict(os.environ, {"GITHUB_TOKEN": "mock-token"}), \
                 redirect_stdout(dry_out):
                code = run_headless_apply(str(policy_path), apply=False)
            self.assertEqual(code, 0, dry_out.getvalue())
            dry_data = json.loads(dry_out.getvalue())
            self.assertEqual([c["path"] for c in dry_data["changes"]], [script_path])
            self.assertEqual(dry_data["changes"][0]["stage"], "documentation-freshness")

    def test_headless_maintainer_edited_operator_guide_blocked_until_acknowledged(self):
        import base64

        guide_path = "docs/documentation-freshness.md"
        api, _, _ = self._seed_doc_suite_api(set(), include_skills=False)
        custom_sha = "e" * 40
        api.files[("master", guide_path)] = {
            "type": "file",
            "encoding": "base64",
            "content": base64.b64encode(b"# Custom Operator Guide\nMaintainer notes.\n").decode("ascii"),
            "sha": custom_sha,
        }

        unack_policy = {
            "version": 1,
            "repository": "acme/project",
            "stages": [{"name": "documentation-freshness"}],
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            policy_path = Path(tmpdir) / "policy.json"
            policy_path.write_text(json.dumps(unack_policy), encoding="utf-8")
            stdout = io.StringIO()
            with patch("scripts.headless.GitHubApi", return_value=api), \
                 patch.dict(os.environ, {"GITHUB_TOKEN": "mock-token"}), \
                 redirect_stdout(stdout):
                code = run_headless_apply(str(policy_path), apply=False)
            self.assertEqual(code, 2)
            out = json.loads(stdout.getvalue())
            self.assertIn(guide_path, out["changes"][0]["reason"])
            self.assertIn("expected_sha", out["changes"][0]["reason"])

        ack_policy = {
            "version": 1,
            "repository": "acme/project",
            "stages": [{
                "name": "documentation-freshness",
                "expected_shas": {guide_path: custom_sha},
            }],
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            policy_path = Path(tmpdir) / "policy.json"
            policy_path.write_text(json.dumps(ack_policy), encoding="utf-8")
            stdout = io.StringIO()
            with patch("scripts.headless.GitHubApi", return_value=api), \
                 patch.dict(os.environ, {"GITHUB_TOKEN": "mock-token"}), \
                 redirect_stdout(stdout):
                code = run_headless_apply(str(policy_path), apply=False)
            self.assertEqual(code, 0, stdout.getvalue())
            out = json.loads(stdout.getvalue())
            self.assertEqual([c["path"] for c in out["changes"]], [guide_path])

    def test_inventory_policy_headless_full_upgrade_convergence(self):
        import base64
        from scripts.dependabot_generator import render_dependabot_config
        from scripts.install_github_workflows import (
            DEFAULT_CHECKOUT_SHA,
            DEFAULT_CONTAINER_BUILD_SHA,
            DEFAULT_CONTAINER_LOGIN_SHA,
            DEFAULT_DEPENDENCY_SHA,
            _agent_skills_bundle,
            render,
            render_documentation_suite,
            render_issue_state_gate_suite,
        )
        from scripts.setup_github_repo import inventory
        from scripts.workflow_defaults import DEFAULT_PYTHON_VERSIONS, DEFAULT_TEST_COMMANDS

        class _FullUpgradeApi(_PublicWorkflowApi):
            def request(self, method, path, payload=None):
                base = "/repos/acme/project"
                if method == "GET" and path == base + "/contents/.github/workflows":
                    return 200, [
                        {"type": "file", "name": fp.rsplit("/", 1)[-1], "path": fp}
                        for (branch, fp) in sorted(self.files)
                        if branch == "master" and fp.startswith(".github/workflows/")
                    ]
                if method == "GET" and path.startswith(base + "/rulesets"):
                    return 200, []
                return super().request(method, path, payload)

        api = _FullUpgradeApi()
        api.repo["language"] = "Python"
        api.repo["security_and_analysis"] = {
            "secret_scanning": {"status": "disabled"},
            "secret_scanning_push_protection": {"status": "disabled"},
        }

        idx = 1
        def _seed(path, content_bytes):
            nonlocal idx
            sha = f"{idx:040x}"
            idx += 1
            api.files[("master", path)] = {
                "type": "file",
                "encoding": "base64",
                "content": base64.b64encode(content_bytes).decode("ascii"),
                "sha": sha,
            }
            return sha

        # Seed outdated issue-state-gate suite (primary workflow + companion workflow + script)
        gate_suite = render_issue_state_gate_suite()
        gate_wf = ".github/workflows/issue-state-gate.yml"
        gate_companion = ".github/workflows/issue-state-gate-refresh.yml"
        gate_script = "scripts/issue_state_gate.py"
        for p, (content, _) in gate_suite.items():
            blob = content + (b"# outdated\n" if p in (gate_wf, gate_companion, gate_script) else b"")
            _seed(p, blob)

        # Seed outdated documentation-freshness suite (primary workflow + reporter script + guide) + agent-skills
        doc_suite = render_documentation_suite()
        doc_wf = ".github/workflows/documentation-freshness.yml"
        doc_script = "scripts/documentation_issue_reporter.py"
        doc_guide = "docs/documentation-freshness.md"
        for p, (content, _) in doc_suite.items():
            blob = content + (b"# outdated\n" if p in (doc_wf, doc_script, doc_guide) else b"")
            _seed(p, blob)
        skill_files, _ = _agent_skills_bundle()
        for p, content in skill_files.items():
            _seed(p, content)

        # Seed outdated dependabot.yml
        dep_bytes = render_dependabot_config({
            "name": "dependabot",
            "cadence": "weekly",
            "package_ecosystems": ["github-actions"],
            "open_pull_requests_limit": 5,
            "groups": True,
        }).encode("utf-8") + b"# outdated\n"
        dep_sha = _seed(".github/dependabot.yml", dep_bytes)

        # Seed outdated ci.yml with Dependabot-bumped Action pins
        bumped_checkout = "a" * 40
        bumped_setup_python = "b" * 40
        ci_bytes = render({
            "template": "profile-ci",
            "template_version": 1,
            "profile": "scientific-python",
            "filename": "ci.yml",
            "triggers": ["pull_request"],
            "checkout_sha": bumped_checkout,
            "setup_python_sha": bumped_setup_python,
            "python": {"versions": ["3.12"], "commands": ["pytest -q"]},
        }) + b"# outdated\n"
        ci_sha = _seed(".github/workflows/ci.yml", ci_bytes)

        inv = inventory(api, "acme/project", include_workflows=True)
        managed_suites = inv.get("managed_suites", {})
        gate_shas = managed_suites.get("issue-state-gate", {})
        doc_shas = managed_suites.get("documentation-freshness", {})
        ci_meta = next(
            (
                item
                for item in inv.get("managed_workflows", [])
                if item.get("path") == ".github/workflows/ci.yml" or item.get("filename") == "ci.yml"
            ),
            {},
        )
        dep_meta = inv.get("dependabot", {})

        with tempfile.TemporaryDirectory() as tmpdir:
            policy = {
                "version": 2,
                "repository": "acme/project",
                "stages": [
                    {"name": "features", "enable": ["issues"], "disable": ["wiki"]},
                    {
                        "name": "merge",
                        "settings": {
                            "allow_squash_merge": True,
                            "allow_merge_commit": False,
                            "allow_rebase_merge": False,
                            "delete_branch_on_merge": True,
                            "allow_update_branch": True,
                        },
                    },
                    {
                        "name": "actions-policy",
                        "settings": {"default_workflow_permissions": "read"},
                    },
                    {
                        "name": "security",
                        "enable": ["vulnerability-alerts", "automated-security-fixes"],
                    },
                    {
                        "name": "workflows",
                        "workflows": [
                            {
                                "template": "profile-ci",
                                "template_version": 1,
                                "profile": "python",
                                "filename": "ci.yml",
                                "triggers": ["pull_request"],
                                "expected_sha": ci_meta.get("sha") or ci_sha,
                                "checkout_sha": ci_meta.get("checkout_sha", DEFAULT_CHECKOUT_SHA),
                                "setup_python_sha": ci_meta.get("setup_python_sha"),
                                "python": {
                                    "versions": list(DEFAULT_PYTHON_VERSIONS),
                                    "package_manager": "pip",
                                    "cache": True,
                                    "lfs": False,
                                    "commands": list(DEFAULT_TEST_COMMANDS),
                                },
                            },
                            {
                                "template": "container-publish",
                                "template_version": 1,
                                "filename": "container-publish.yml",
                                "triggers": ["pull_request"],
                                "checkout_sha": DEFAULT_CHECKOUT_SHA,
                                "login_action_sha": DEFAULT_CONTAINER_LOGIN_SHA,
                                "build_action_sha": DEFAULT_CONTAINER_BUILD_SHA,
                            },
                            {
                                "template": "dependency-review",
                                "template_version": 1,
                                "filename": "dependency-review.yml",
                                "triggers": ["pull_request"],
                                "checkout_sha": DEFAULT_CHECKOUT_SHA,
                                "action_sha": DEFAULT_DEPENDENCY_SHA,
                                "fail_on_severity": "high",
                                "allow_licenses": "MIT, Apache-2.0, BSD-3-Clause, BSD-2-Clause, ISC, Python-2.0",
                            },
                        ],
                    },
                    {
                        "name": "agent-skills",
                        "bundle": "mattpocock",
                        "expected_sha": doc_shas["expected_sha"],
                        "expected_shas": dict(doc_shas["expected_shas"]),
                    },
                    {
                        "name": "issue-state-gate",
                        "expected_sha": gate_shas["expected_sha"],
                        "expected_shas": dict(gate_shas["expected_shas"]),
                    },
                    {
                        "name": "dependabot",
                        "cadence": dep_meta.get("cadence", "weekly"),
                        "package_ecosystems": dep_meta.get("package_ecosystems", ["github-actions"]),
                        "open_pull_requests_limit": dep_meta.get("open_pull_requests_limit", 5),
                        "groups": dep_meta.get("groups", True),
                        "expected_sha": dep_meta.get("sha") or dep_sha,
                    },
                ],
            }
            policy_path = Path(tmpdir) / "policy.json"
            plan_path = Path(tmpdir) / "dry-run.json"
            policy_path.write_text(json.dumps(policy), encoding="utf-8")

            dry_out = io.StringIO()
            with patch("scripts.headless.GitHubApi", return_value=api), \
                 patch.dict(os.environ, {"GITHUB_TOKEN": "mock-token"}), \
                 redirect_stdout(dry_out):
                dry_code = run_headless_apply(str(policy_path), apply=False)
            self.assertEqual(dry_code, 0, dry_out.getvalue())
            dry_data = json.loads(dry_out.getvalue())
            staged_paths = {c["path"] for c in dry_data["changes"] if "path" in c}
            for required_path in (
                gate_wf,
                gate_companion,
                gate_script,
                doc_wf,
                doc_script,
                doc_guide,
                ".github/dependabot.yml",
                ".github/workflows/ci.yml",
            ):
                self.assertIn(required_path, staged_paths)
            plan_path.write_text(dry_out.getvalue(), encoding="utf-8")

            apply_out = io.StringIO()
            with patch("scripts.headless.GitHubApi", return_value=api), \
                 patch.dict(os.environ, {"GITHUB_TOKEN": "mock-token"}), \
                 redirect_stdout(apply_out):
                apply_code = run_headless_apply(str(policy_path), apply=True, dry_run_path=str(plan_path))
            self.assertEqual(apply_code, 0, apply_out.getvalue())
            self.assertEqual(len(api.pulls), 1)
            self.assertTrue(api.pulls[0]["draft"])
            # Verify observed CI Action pins were preserved in the staged ci.yml
            pr_branch = api.pulls[0]["head"]["ref"]
            staged_ci = base64.b64decode(api.files[(pr_branch, ".github/workflows/ci.yml")]["content"]).decode("utf-8")
            self.assertIn(f"actions/checkout@{bumped_checkout}", staged_ci)
            self.assertIn(f"actions/setup-python@{bumped_setup_python}", staged_ci)


if __name__ == "__main__":
    unittest.main()
