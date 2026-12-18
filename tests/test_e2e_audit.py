"""End-to-end audit and validation test suite for sciflow-cicd.

Covers:
- Clean execution and audit of install.sh in fresh isolated environments (tempdir, PATH check, symlinks).
- Declarative Setup end-to-end through the public CLI entrypoint:
  - Read-only `sciflow-cicd dry-run --policy ...` inspection with zero API writes.
  - Drift-checked `sciflow-cicd apply --policy ... --dry-run-result ...` execution and Setup PR staging.
  - Repeat `dry-run` -> `apply` convergence (`status: "no-op"`, `changes: []`, zero API writes).
  - CAS drift protection exiting `2` without mutating drifted files.
  - Invalid inputs, missing token, and unaccepted plans exiting `1`.
- Verifying complete test suite execution with no regressions.
"""

from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))
SCRIPTS_DIR = ROOT_DIR / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))
TESTS_DIR = ROOT_DIR / "tests"
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

INSTALL_SH = ROOT_DIR / "install.sh"
SCIFLOW_CICD_ENTRY = ROOT_DIR / "sciflow-cicd"

from api_test_support import CleanRepoApi
from scripts.cli import main as cli_main


class TestInstallerScriptAudit(unittest.TestCase):
    """Audit tests for the install.sh installer script in clean, isolated environments."""

    def _setup_mock_gh(self, directory: Path) -> Path:
        mock_bin = directory / "mock_bin"
        mock_bin.mkdir(exist_ok=True)
        gh = mock_bin / "gh"
        gh.write_text('#!/bin/sh\nif [ "$1" = "auth" ] && [ "$2" = "status" ]; then exit 0; fi\nexit 0\n')
        gh.chmod(0o755)
        return mock_bin

    def test_installer_clean_execution_in_fresh_environment(self):
        """Installer clones repository, creates symlink, and reports PATH notice when bin_dir is not in PATH."""
        self.assertTrue(INSTALL_SH.exists(), "install.sh must exist in repository root")
        self.assertTrue(os.access(INSTALL_SH, os.X_OK), "install.sh must be executable")

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_path = Path(tmpdir)
            install_dir = tmp_path / "share" / "sciflow-cicd"
            bin_dir = tmp_path / "bin"
            mock_bin = self._setup_mock_gh(tmp_path)

            env = os.environ.copy()
            env["SCIFLOW_CICD_REPO_URL"] = str(ROOT_DIR)
            env["SCIFLOW_CICD_INSTALL_DIR"] = str(install_dir)
            env["SCIFLOW_CICD_BIN_DIR"] = str(bin_dir)
            env["PATH"] = f"{mock_bin}:{os.environ.get('PATH', '/usr/bin:/bin')}"

            proc = subprocess.run(
                [str(INSTALL_SH)],
                env=env,
                capture_output=True,
                text=True,
            )

            self.assertEqual(proc.returncode, 0, f"install.sh failed with stderr: {proc.stderr}")
            self.assertIn("Cloning sciflow-cicd into", proc.stdout)
            self.assertIn("installed successfully to", proc.stdout)
            self.assertIn("not in your PATH", proc.stdout)

            target_bin = bin_dir / "sciflow-cicd"
            self.assertTrue(target_bin.exists(), "Symlink in bin_dir must exist")
            self.assertTrue(target_bin.is_symlink(), "Target binary must be a symlink")
            self.assertEqual(
                target_bin.resolve(),
                (install_dir / "sciflow-cicd").resolve(),
                "Symlink must resolve to cloned sciflow-cicd entrypoint",
            )
            self.assertTrue(
                os.access(target_bin, os.X_OK),
                "Installed symlink target must be executable",
            )

    def test_installer_when_bin_dir_in_path_and_execution_verification(self):
        """Installer suppresses PATH notice when bin_dir is in PATH, and installed binary runs correctly."""
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_path = Path(tmpdir)
            install_dir = tmp_path / "share" / "sciflow-cicd"
            bin_dir = tmp_path / "bin"
            mock_bin = self._setup_mock_gh(tmp_path)

            env = os.environ.copy()
            env["SCIFLOW_CICD_REPO_URL"] = str(ROOT_DIR)
            env["SCIFLOW_CICD_INSTALL_DIR"] = str(install_dir)
            env["SCIFLOW_CICD_BIN_DIR"] = str(bin_dir)
            env["PATH"] = f"{bin_dir}:{mock_bin}:{os.environ.get('PATH', '/usr/bin:/bin')}"

            proc = subprocess.run(
                [str(INSTALL_SH)],
                env=env,
                capture_output=True,
                text=True,
            )

            self.assertEqual(proc.returncode, 0, f"install.sh failed: {proc.stderr}")
            self.assertIn("installed successfully", proc.stdout)
            self.assertNotIn("not in your PATH", proc.stdout)

            # Verify direct invocation of the installed symlink
            target_bin = bin_dir / "sciflow-cicd"
            help_proc = subprocess.run(
                [str(target_bin), "--help"],
                capture_output=True,
                text=True,
            )
            self.assertEqual(help_proc.returncode, 0)
            self.assertIn("sciflow-cicd", help_proc.stdout)
            self.assertIn("available commands", help_proc.stdout)
            self.assertIn("apply", help_proc.stdout)

    def test_installer_idempotent_reinstallation_updates_existing(self):
        """Re-running installer against an existing installation updates cleanly via git."""
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_path = Path(tmpdir)
            install_dir = tmp_path / "share" / "sciflow-cicd"
            bin_dir = tmp_path / "bin"
            mock_bin = self._setup_mock_gh(tmp_path)

            env = os.environ.copy()
            env["SCIFLOW_CICD_REPO_URL"] = str(ROOT_DIR)
            env["SCIFLOW_CICD_INSTALL_DIR"] = str(install_dir)
            env["SCIFLOW_CICD_BIN_DIR"] = str(bin_dir)
            env["PATH"] = f"{bin_dir}:{mock_bin}:{os.environ.get('PATH', '/usr/bin:/bin')}"

            # Initial installation
            proc1 = subprocess.run([str(INSTALL_SH)], env=env, capture_output=True, text=True)
            self.assertEqual(proc1.returncode, 0)

            # Re-installation in same location
            proc2 = subprocess.run([str(INSTALL_SH)], env=env, capture_output=True, text=True)
            self.assertEqual(proc2.returncode, 0)
            self.assertIn(
                "Updating existing sciflow-cicd installation",
                proc2.stdout,
                f"Expected update message in stdout: {proc2.stdout}",
            )
            self.assertIn("installed successfully", proc2.stdout)


class TestDeclarativeSetupEndToEnd(unittest.TestCase):
    """End-to-end Declarative Setup CLI tests against a clean repository."""

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        self.policy_file = Path(self.temp_dir) / "setup-policy.json"
        self.dry_run_file = Path(self.temp_dir) / "dry-run.json"
        self.api = CleanRepoApi(repo_name="acme/project")

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def _run_cli(self, argv, api=None):
        stdout = io.StringIO()
        stderr = io.StringIO()
        target_api = self.api if api is None else api
        with patch("scripts.headless.GitHubApi", return_value=target_api), \
             patch.dict(os.environ, {"GITHUB_TOKEN": "audit-test-token"}), \
             redirect_stdout(stdout), redirect_stderr(stderr):
            exit_code = cli_main(argv)
        return exit_code, stdout.getvalue(), stderr.getvalue()

    def test_clean_repo_dry_run_apply_and_noop_convergence(self):
        """sciflow-cicd dry-run -> apply --dry-run-result -> repeat no-op convergence."""
        policy = {
            "version": 2,
            "repository": "acme/project",
            "stages": [
                {"name": "features", "enable": ["issues"]},
                {"name": "security", "enable": ["vulnerability-alerts", "automated-security-fixes"]},
            ],
        }
        self.policy_file.write_text(json.dumps(policy, indent=2), encoding="utf-8")

        # 1. Read-only Dry-Run
        dr_code, dr_out, dr_err = self._run_cli(["dry-run", "--policy", str(self.policy_file)])
        self.assertEqual(dr_code, 0, dr_err)
        self.assertEqual(self.api.writes, [])
        dry_run = json.loads(dr_out)
        self.assertEqual(dry_run["mode"], "dry-run")
        self.assertEqual(dry_run["repository"], "acme/project")
        self.assertTrue(dry_run["policy_sha256"])
        self.assertTrue(all(c["status"] == "planned" for c in dry_run["changes"]))
        self.dry_run_file.write_text(dr_out, encoding="utf-8")

        # 2. Apply with accepted Dry-Run result
        ap_code, ap_out, ap_err = self._run_cli(
            ["apply", "--policy", str(self.policy_file), "--dry-run-result", str(self.dry_run_file)]
        )
        self.assertEqual(ap_code, 0, ap_err)
        applied = json.loads(ap_out)
        self.assertEqual(applied["mode"], "apply")
        self.assertTrue(all(c["status"] == "verified" for c in applied["changes"]))
        self.assertTrue(self.api.repo.get("has_issues"))
        self.assertTrue(self.api.features.get("vulnerability-alerts"))
        self.assertTrue(self.api.features.get("automated-security-fixes"))
        writes_after_apply = len(self.api.writes)
        self.assertGreaterEqual(writes_after_apply, 3)

        # 3. Repeat Dry-Run -> Apply converges to no-op with zero new writes
        dr2_code, dr2_out, dr2_err = self._run_cli(["dry-run", "--policy", str(self.policy_file)])
        self.assertEqual(dr2_code, 0, dr2_err)
        dry_run2 = json.loads(dr2_out)
        self.assertEqual(dry_run2["changes"], [])
        self.dry_run_file.write_text(dr2_out, encoding="utf-8")

        ap2_code, ap2_out, ap2_err = self._run_cli(
            ["apply", "--policy", str(self.policy_file), "--dry-run-result", str(self.dry_run_file)]
        )
        self.assertEqual(ap2_code, 0, ap2_err)
        converged = json.loads(ap2_out)
        self.assertEqual(converged["status"], "no-op")
        self.assertEqual(converged["changes"], [])
        self.assertEqual(len(self.api.writes), writes_after_apply)

    def test_clean_repo_declarative_workflows_and_gates_stage_setup_pr(self):
        """Declarative workflows + gates stage stages a draft Setup PR while keeping gate pending."""
        policy = {
            "version": 2,
            "repository": "acme/project",
            "stages": [
                {
                    "name": "workflows",
                    "workflows": [{
                        "template": "pr-ci",
                        "template_version": 1,
                        "filename": "ci.yml",
                        "triggers": ["pull_request"],
                        "checkout_sha": "11bd71901bbe5b1630ceea73d27597364c9af683",
                        "runs_on": "self-hosted",
                        "commands": ["python3 -m unittest discover -s tests -p 'test_*.py'"],
                    }],
                },
                {
                    "name": "gates",
                    "ruleset_name": "quality-gate",
                    "evidence_pr": 7,
                    "reviewer": "reviewer",
                    "checks": {"ci-check": ".github/workflows/ci.yml"},
                },
            ],
        }
        self.policy_file.write_text(json.dumps(policy, indent=2), encoding="utf-8")

        dr_code, dr_out, dr_err = self._run_cli(["dry-run", "--policy", str(self.policy_file)])
        self.assertEqual(dr_code, 0, dr_err)
        self.assertEqual(self.api.writes, [])
        dry_run = json.loads(dr_out)
        self.assertEqual({c["stage"] for c in dry_run["changes"]}, {"workflows", "gates"})
        self.dry_run_file.write_text(dr_out, encoding="utf-8")

        ap_code, ap_out, ap_err = self._run_cli(
            ["apply", "--policy", str(self.policy_file), "--dry-run-result", str(self.dry_run_file)]
        )
        self.assertEqual(ap_code, 0, ap_err)
        applied = json.loads(ap_out)
        self.assertEqual(applied["setup_pull_request"], "https://github.com/acme/project/pull/1")
        self.assertFalse(any(w[0] == "POST" and "rulesets" in w[1] for w in self.api.writes))
        self.assertTrue(any("workflows" in w[1] for w in self.api.writes))

    def test_cas_drift_detection_exits_two_without_modifying_files(self):
        """Concurrent upstream file modification between dry-run and apply fails CAS check with exit 2."""
        class DriftingWorkflowApi(CleanRepoApi):
            def __init__(self):
                super().__init__(repo_name="acme/project")
                self.default_ci_sha = "b" * 40
                self.workflow_files[("master", ".github/workflows/ci.yml")] = (
                    b"# sciflow-cicd workflow-template=pr-ci version=1\n# existing workflow\n"
                )

            def request(self, method, path, payload=None):
                base = "/repos/" + self.repo_name
                if method == "GET" and path.startswith(base + "/contents/.github/workflows/"):
                    status, body = super().request(method, path, payload)
                    if status == 200 and isinstance(body, dict) and "?ref=master" in path:
                        body = dict(body, sha=self.default_ci_sha)
                    return status, body
                return super().request(method, path, payload)

        api = DriftingWorkflowApi()
        policy = {
            "version": 2,
            "repository": "acme/project",
            "stages": [{
                "name": "workflows",
                "workflows": [{
                    "template": "pr-ci",
                    "template_version": 1,
                    "filename": "ci.yml",
                    "triggers": ["pull_request"],
                    "checkout_sha": "11bd71901bbe5b1630ceea73d27597364c9af683",
                    "expected_sha": "b" * 40,
                    "commands": ["pytest -q"],
                }],
            }],
        }
        self.policy_file.write_text(json.dumps(policy, indent=2), encoding="utf-8")

        dr_code, dr_out, dr_err = self._run_cli(["dry-run", "--policy", str(self.policy_file)], api=api)
        self.assertEqual(dr_code, 0, dr_err)
        self.dry_run_file.write_text(dr_out, encoding="utf-8")

        # Simulate upstream change on default branch before apply
        api.default_ci_sha = "c" * 40
        ap_code, ap_out, _ = self._run_cli(
            ["apply", "--policy", str(self.policy_file), "--dry-run-result", str(self.dry_run_file)],
            api=api,
        )
        self.assertEqual(ap_code, 2)
        applied = json.loads(ap_out)
        self.assertTrue(
            any(
                c.get("status") == "blocked" and "managed workflow drift" in c.get("reason", "")
                for c in applied["changes"]
            )
        )
        self.assertFalse(any(m == "PUT" and ".github/workflows/ci.yml" in p for m, p, _ in api.writes))

    def test_invalid_inputs_and_missing_token_exit_one(self):
        """Missing token, invalid repository/schema, and missing --dry-run-result exit 1 with no writes."""
        policy = {
            "version": 2,
            "repository": "acme/project",
            "stages": [{"name": "features", "enable": ["issues"]}],
        }
        self.policy_file.write_text(json.dumps(policy), encoding="utf-8")

        # 1. Missing GITHUB_TOKEN
        err_stream = io.StringIO()
        with patch.dict(os.environ, {}, clear=True), redirect_stderr(err_stream):
            code = cli_main(["dry-run", "--policy", str(self.policy_file)])
        self.assertEqual(code, 1)
        self.assertIn("GITHUB_TOKEN environment variable is required", err_stream.getvalue())

        # 2. Invalid repository format in Policy
        bad_repo_policy = Path(self.temp_dir) / "bad-repo.json"
        bad_repo_policy.write_text(
            json.dumps({"version": 2, "repository": "invalid-name", "stages": [{"name": "features", "enable": ["issues"]}]}),
            encoding="utf-8",
        )
        bad_code, _, bad_err = self._run_cli(["dry-run", "--policy", str(bad_repo_policy)])
        self.assertEqual(bad_code, 1)
        self.assertIn("repository must be OWNER/REPO", bad_err)
        self.assertEqual(self.api.writes, [])

        # 3. apply without --dry-run-result
        missing_plan_code, _, missing_plan_err = self._run_cli(["apply", "--policy", str(self.policy_file)])
        self.assertEqual(missing_plan_code, 1)
        self.assertIn("--dry-run-result", missing_plan_err)
        self.assertEqual(self.api.writes, [])


class TestFullTestSuiteRegression(unittest.TestCase):
    """Verify that all unit tests across the repository pass without regressions."""

    def test_all_unit_test_suites_pass_without_regressions(self):
        """Run all tests across tests/ directory in clean process and verify zero regressions."""
        if os.environ.get("SCIFLOW_CICD_REGRESSION_CHILD") == "1":
            return

        env = os.environ.copy()
        env["SCIFLOW_CICD_REGRESSION_CHILD"] = "1"
        proc = subprocess.run(
            [sys.executable, "-m", "unittest", "discover", "-s", str(TESTS_DIR), "-p", "test_*.py"],
            cwd=str(ROOT_DIR),
            env=env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(
            proc.returncode,
            0,
            f"Test suite regression detected! exit={proc.returncode}\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}",
        )
        self.assertIn("OK", proc.stderr)


if __name__ == "__main__":
    unittest.main()
