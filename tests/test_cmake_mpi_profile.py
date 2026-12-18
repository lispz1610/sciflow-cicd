"""Tests for CMake and MPI CI profile with smoke tests, ccache, and device boundary demarcation."""

import pathlib
import sys
import unittest

ROOT_DIR = pathlib.Path(__file__).resolve().parents[1]
SCRIPTS_DIR = ROOT_DIR / "scripts"
TESTS_DIR = ROOT_DIR / "tests"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

import install_github_workflows as installer
from setup_github_repo import run_policy
from test_install_github_workflows import WorkflowApi

CHECKOUT = "11bd71901bbe5b1630ceea73d27597364c9af683"


class CMakeMPIProfileWorkflowRenderingTests(unittest.TestCase):
    """Test rendered CMake/MPI CI profile workflow YAML, ccache, smoke tests, and demarcation."""

    def test_render_cmake_mpi_profile_default_ranks_and_demarcation(self):
        try:
            import yaml
        except ImportError:
            self.skipTest("PyYAML is optional and unavailable")

        workflow_spec = {
            "template": "profile-ci",
            "template_version": 1,
            "filename": "ci.yml",
            "triggers": ["pull_request"],
            "checkout_sha": CHECKOUT,
            "profile": "cmake-mpi",
            "runs_on": "ubuntu-24.04",
            "cmake_mpi": {
                "ranks": [1, 2],
                "build_commands": ["cmake -B build -S .", "cmake --build build"],
                "test_commands": ["ctest --test-dir build --output-on-failure"],
                "runner_dependencies": ["libopenmpi-dev", "openmpi-bin"],
                "ccache": True,
            },
        }
        content = installer.render(workflow_spec)
        text = content.decode("utf-8")
        parsed = yaml.load(content, Loader=yaml.BaseLoader)

        # Header documentation contains explicit evidence demarcation
        self.assertIn("EVIDENCE DEMARCATION", text)
        self.assertIn("GitHub Actions hosted runners execute on virtual CPU-only environments", text)
        self.assertIn("does NOT verify execution on", text)
        self.assertIn("physical GPU hardware", text)

        # Job configuration
        self.assertIn("ci", parsed["jobs"])
        ci_job = parsed["jobs"]["ci"]
        self.assertEqual(ci_job["strategy"]["matrix"]["ranks"], ["1", "2"])

        # Steps inspection
        step_names = [step.get("name", "") for step in ci_job["steps"]]
        step_runs = [step.get("run", "") for step in ci_job["steps"] if "run" in step]
        combined_runs = "\n".join(step_runs)

        # Evidence demarcation step with GitHub Actions notice annotation
        self.assertTrue(any("Demarcate" in name for name in step_names))
        self.assertIn("::notice title=Device Boundary Demarcation::", combined_runs)
        self.assertIn("Unverified: Real GPU/accelerator hardware execution", combined_runs)

        # Compiler cache (ccache) configuration
        self.assertTrue(any("ccache" in step.get("name", "").lower() or "ccache" in step.get("run", "") for step in ci_job["steps"]))
        self.assertIn("GITHUB_PATH", combined_runs)
        self.assertIn("CCACHE_DIR", combined_runs)

        # Runner dependencies
        self.assertIn("apt-get install", combined_runs)
        self.assertIn("libopenmpi-dev", combined_runs)
        self.assertIn("openmpi-bin", combined_runs)

        # Build and test commands
        self.assertIn("cmake -B build -S .", combined_runs)
        self.assertIn("cmake --build build", combined_runs)
        self.assertIn("ctest --test-dir build", combined_runs)

        # Test step exposes MPI_RANKS for dynamic matrix rank parameterization
        test_step = next(step for step in ci_job["steps"] if "ctest --test-dir build" in step.get("run", ""))
        self.assertEqual(test_step.get("env", {}).get("MPI_RANKS"), "${{ matrix.ranks }}")
        self.assertEqual(test_step.get("env", {}).get("OMP_NUM_THREADS"), "2")

        # Stable status check anchor
        self.assertIn("status-check", parsed["jobs"])
        self.assertEqual(parsed["jobs"]["status-check"]["if"], "always()")

    def test_render_cmake_mpi_profile_with_opencl_and_demarcation(self):
        try:
            import yaml
        except ImportError:
            self.skipTest("PyYAML is optional and unavailable")

        workflow_spec = {
            "template": "profile-ci",
            "template_version": 1,
            "filename": "ci.yml",
            "triggers": ["pull_request"],
            "checkout_sha": CHECKOUT,
            "profile": "cmake-mpi",
            "runs_on": "ubuntu-24.04",
            "cmake_mpi": {
                "ranks": [1, 2, 4],
                "opencl": True,
            },
        }
        content = installer.render(workflow_spec)
        text = content.decode("utf-8")
        parsed = yaml.load(content, Loader=yaml.BaseLoader)

        ci_job = parsed["jobs"]["ci"]
        self.assertEqual(ci_job["strategy"]["matrix"]["ranks"], ["1", "2", "4"])

        step_runs = [step.get("run", "") for step in ci_job["steps"] if "run" in step]
        combined_runs = "\n".join(step_runs)

        # OpenCL runner packages present
        self.assertIn("pocl-opencl-icd", combined_runs)
        self.assertIn("clinfo", combined_runs)

        # OpenCL device boundary demarcation
        self.assertIn("::notice title=OpenCL Device Boundary::", combined_runs)
        self.assertIn("OpenCL execution uses CPU POCL runtime", combined_runs)

    def test_render_cmake_mpi_profile_manual_build(self):
        try:
            import yaml
        except ImportError:
            self.skipTest("PyYAML is optional and unavailable")

        workflow_spec = {
            "template": "profile-ci",
            "template_version": 1,
            "filename": "ci.yml",
            "triggers": ["pull_request"],
            "checkout_sha": CHECKOUT,
            "profile": "cmake-mpi",
            "cmake_mpi": {
                "manual_build": True,
                "build_commands": ["make -j4"],
                "test_commands": ["mpirun -n 1 ./test_bin", "mpirun -n 2 ./test_bin"],
            },
        }
        content = installer.render(workflow_spec)
        parsed = yaml.load(content, Loader=yaml.BaseLoader)
        ci_job = parsed["jobs"]["ci"]

        step_runs = [step.get("run", "") for step in ci_job["steps"] if "run" in step]
        combined_runs = "\n".join(step_runs)
        self.assertIn("make -j4", combined_runs)
        self.assertIn("mpirun -n 1 ./test_bin", combined_runs)
        self.assertIn("mpirun -n 2 ./test_bin", combined_runs)

    def test_render_cmake_mpi_self_hosted_default_and_demarcation(self):
        try:
            import yaml
        except ImportError:
            self.skipTest("PyYAML is optional and unavailable")

        workflow_spec = {
            "template": "profile-ci",
            "template_version": 1,
            "filename": "ci.yml",
            "triggers": ["pull_request"],
            "checkout_sha": CHECKOUT,
            "profile": "cmake-mpi",
            "cmake_mpi": {
                "ranks": [1, 2],
            },
        }
        content = installer.render(workflow_spec)
        text = content.decode("utf-8")
        parsed = yaml.load(content, Loader=yaml.BaseLoader)

        ci_job = parsed["jobs"]["ci"]
        self.assertEqual(ci_job["runs-on"], "self-hosted")

        # Demarcation mentions self-hosted runner execution
        self.assertIn("Self-hosted runners execute on user-provisioned infrastructure", text)
        self.assertNotIn("GitHub Actions hosted runners execute on virtual CPU-only environments", text)

        step_runs = [step.get("run", "") for step in ci_job["steps"] if "run" in step]
        combined_runs = "\n".join(step_runs)
        self.assertIn("::notice title=Device Boundary Demarcation::GitHub Actions executes on self-hosted runner.", combined_runs)
        self.assertIn("Observed: Host compilation and CPU execution on self-hosted runner with ${{ matrix.ranks }} MPI rank(s).", combined_runs)

        # By default on self-hosted runners, install_system_deps is False (no apt-get)
        self.assertNotIn("sudo apt-get", combined_runs)
        self.assertNotIn("apt-get install", combined_runs)

        # Control jobs stay on ubuntu-24.04
        status_check = parsed["jobs"]["status-check"]
        self.assertEqual(status_check["runs-on"], "ubuntu-24.04")

    def test_render_cmake_mpi_custom_runs_on_list_and_control_pinning(self):
        try:
            import yaml
        except ImportError:
            self.skipTest("PyYAML is optional and unavailable")

        workflow_spec = {
            "template": "profile-ci",
            "template_version": 1,
            "filename": "ci.yml",
            "triggers": ["pull_request"],
            "checkout_sha": CHECKOUT,
            "profile": "cmake-mpi",
            "runs_on": ["self-hosted", "linux", "hpc-gpu"],
            "paths": ["src/**"],
            "cmake_mpi": {
                "ranks": [1, 2],
            },
        }
        content = installer.render(workflow_spec)
        parsed = yaml.load(content, Loader=yaml.BaseLoader)

        ci_job = parsed["jobs"]["ci"]
        self.assertEqual(ci_job["runs-on"], ["self-hosted", "linux", "hpc-gpu"])

        # Control jobs remain pinned to ubuntu-24.04
        detect_job = parsed["jobs"]["detect-changes"]
        self.assertEqual(detect_job["runs-on"], "ubuntu-24.04")
        status_check = parsed["jobs"]["status-check"]
        self.assertEqual(status_check["runs-on"], "ubuntu-24.04")

    def test_render_cmake_mpi_fork_execution_guard(self):
        try:
            import yaml
        except ImportError:
            self.skipTest("PyYAML is optional and unavailable")

        workflow_spec = {
            "template": "profile-ci",
            "template_version": 1,
            "filename": "ci.yml",
            "triggers": ["pull_request"],
            "checkout_sha": CHECKOUT,
            "profile": "cmake-mpi",
            "runs_on": "self-hosted",
            "is_public": True,
            "cmake_mpi": {
                "ranks": [1, 2],
            },
        }
        content = installer.render(workflow_spec)
        parsed = yaml.load(content, Loader=yaml.BaseLoader)
        ci_job = parsed["jobs"]["ci"]
        self.assertEqual(
            ci_job["if"],
            "github.event_name != 'pull_request' || github.event.pull_request.head.repo.full_name == github.repository",
        )

    def test_render_cmake_mpi_opt_in_system_deps_on_self_hosted(self):
        try:
            import yaml
        except ImportError:
            self.skipTest("PyYAML is optional and unavailable")

        workflow_spec = {
            "template": "profile-ci",
            "template_version": 1,
            "filename": "ci.yml",
            "triggers": ["pull_request"],
            "checkout_sha": CHECKOUT,
            "profile": "cmake-mpi",
            "runs_on": "self-hosted",
            "cmake_mpi": {
                "ranks": [1],
                "install_system_deps": True,
                "runner_dependencies": ["libopenmpi-dev"],
                "ccache": True,
            },
        }
        content = installer.render(workflow_spec)
        parsed = yaml.load(content, Loader=yaml.BaseLoader)
        ci_job = parsed["jobs"]["ci"]

        step_runs = [step.get("run", "") for step in ci_job["steps"] if "run" in step]
        combined_runs = "\n".join(step_runs)
        self.assertIn("sudo apt-get update && sudo apt-get install -y --no-install-recommends libopenmpi-dev", combined_runs)
        self.assertIn("sudo apt-get install -y --no-install-recommends ccache", combined_runs)

    def test_render_cmake_mpi_opt_out_system_deps_on_hosted(self):
        try:
            import yaml
        except ImportError:
            self.skipTest("PyYAML is optional and unavailable")

        workflow_spec = {
            "template": "profile-ci",
            "template_version": 1,
            "filename": "ci.yml",
            "triggers": ["pull_request"],
            "checkout_sha": CHECKOUT,
            "profile": "cmake-mpi",
            "runs_on": "ubuntu-24.04",
            "cmake_mpi": {
                "ranks": [1],
                "install_system_deps": False,
                "ccache": True,
            },
        }
        content = installer.render(workflow_spec)
        parsed = yaml.load(content, Loader=yaml.BaseLoader)
        ci_job = parsed["jobs"]["ci"]

        step_runs = [step.get("run", "") for step in ci_job["steps"] if "run" in step]
        combined_runs = "\n".join(step_runs)
        self.assertNotIn("sudo apt-get", combined_runs)
        self.assertNotIn("apt-get install", combined_runs)

    def test_render_cmake_mpi_compilers_matrix_and_env_setting(self):
        try:
            import yaml
        except ImportError:
            self.skipTest("PyYAML is optional and unavailable")

        workflow_spec = {
            "template": "profile-ci",
            "template_version": 1,
            "filename": "ci.yml",
            "triggers": ["pull_request"],
            "checkout_sha": CHECKOUT,
            "profile": "cmake-mpi",
            "runs_on": "ubuntu-24.04",
            "cmake_mpi": {
                "ranks": [1, 2],
                "compilers": ["gcc", "clang"],
            },
        }
        content = installer.render(workflow_spec)
        parsed = yaml.load(content, Loader=yaml.BaseLoader)
        ci_job = parsed["jobs"]["ci"]

        self.assertEqual(ci_job["name"], "CMake MPI CI (${{ matrix.compiler }}, ${{ matrix.ranks }}-rank)")
        self.assertEqual(ci_job["strategy"]["matrix"]["compiler"], ["gcc", "clang"])
        self.assertEqual(ci_job["strategy"]["matrix"]["ranks"], ["1", "2"])

        step_names = [step.get("name", "") for step in ci_job["steps"]]
        self.assertIn("Set compiler environment", step_names)
        env_step = next(step for step in ci_job["steps"] if step.get("name") == "Set compiler environment")
        self.assertIn('echo "CC=clang" >> "$GITHUB_ENV"', env_step["run"])
        self.assertIn('echo "CXX=clang++" >> "$GITHUB_ENV"', env_step["run"])
        self.assertIn('echo "CC=gcc" >> "$GITHUB_ENV"', env_step["run"])
        self.assertIn('echo "CXX=g++" >> "$GITHUB_ENV"', env_step["run"])

    def test_render_cmake_mpi_single_compiler_matrix(self):
        try:
            import yaml
        except ImportError:
            self.skipTest("PyYAML is optional and unavailable")

        workflow_spec = {
            "template": "profile-ci",
            "template_version": 1,
            "filename": "ci.yml",
            "triggers": ["pull_request"],
            "checkout_sha": CHECKOUT,
            "profile": "cmake-mpi",
            "cmake_mpi": {
                "ranks": [1],
                "compilers": ["gcc"],
            },
        }
        content = installer.render(workflow_spec)
        parsed = yaml.load(content, Loader=yaml.BaseLoader)
        ci_job = parsed["jobs"]["ci"]
        self.assertEqual(ci_job["strategy"]["matrix"]["compiler"], ["gcc"])
        self.assertEqual(ci_job["name"], "CMake MPI CI (${{ matrix.compiler }}, ${{ matrix.ranks }}-rank)")

    def test_render_cmake_mpi_omp_threads_configuration(self):
        try:
            import yaml
        except ImportError:
            self.skipTest("PyYAML is optional and unavailable")

        # Scalar int
        spec1 = {
            "template": "profile-ci",
            "template_version": 1,
            "filename": "ci.yml",
            "triggers": ["pull_request"],
            "checkout_sha": CHECKOUT,
            "profile": "cmake-mpi",
            "cmake_mpi": {
                "ranks": [1],
                "omp_threads": 4,
            },
        }
        content1 = installer.render(spec1)
        parsed1 = yaml.load(content1, Loader=yaml.BaseLoader)
        ci1 = parsed1["jobs"]["ci"]
        test_step1 = next(s for s in ci1["steps"] if "ctest" in s.get("run", ""))
        self.assertEqual(test_step1["env"]["OMP_NUM_THREADS"], "4")

        # List of omp_threads is rejected (must be scalar positive integer)
        spec2 = {
            "template": "profile-ci",
            "template_version": 1,
            "filename": "ci.yml",
            "triggers": ["pull_request"],
            "checkout_sha": CHECKOUT,
            "profile": "cmake-mpi",
            "cmake_mpi": {
                "ranks": [1],
                "omp_threads": [1, 2],
            },
        }
        with self.assertRaises(ValueError):
            installer.render(spec2)

    def test_render_cmake_mpi_ccache_actions_cache(self):
        try:
            import yaml
        except ImportError:
            self.skipTest("PyYAML is optional and unavailable")

        workflow_spec = {
            "template": "profile-ci",
            "template_version": 1,
            "filename": "ci.yml",
            "triggers": ["pull_request"],
            "checkout_sha": CHECKOUT,
            "profile": "cmake-mpi",
            "cmake_mpi": {
                "ranks": [1],
                "ccache": True,
                "cache": True,
                "compilers": ["gcc", "clang"],
            },
        }
        content = installer.render(workflow_spec)
        text = content.decode("utf-8")
        parsed = yaml.load(content, Loader=yaml.BaseLoader)
        ci_job = parsed["jobs"]["ci"]

        self.assertIn("13aacd865c2ea734d23908f43a1f0d9bf8ec9456 # v4.2.0", text)
        cache_step = next(s for s in ci_job["steps"] if s.get("name") == "Restore compiler cache (ccache)")
        self.assertTrue(cache_step["uses"].startswith(f"actions/cache@{installer.DEFAULT_CACHE_SHA}"))
        self.assertEqual(cache_step["with"]["path"], ".ccache")
        self.assertIn("${{ matrix.compiler }}", cache_step["with"]["key"])
        self.assertIn("${{ github.sha }}", cache_step["with"]["key"])

    def test_render_cmake_mpi_post_merge_and_extended_ranks(self):
        try:
            import yaml
        except ImportError:
            self.skipTest("PyYAML is optional and unavailable")

        workflow_spec = {
            "template": "profile-ci",
            "template_version": 1,
            "filename": "ci.yml",
            "triggers": ["pull_request", "push"],
            "checkout_sha": CHECKOUT,
            "profile": "cmake-mpi",
            "cmake_mpi": {
                "ranks": [1, 2],
                "extended_ranks": [4],
                "post_merge_commands": ["make deploy-docs"],
            },
        }
        content = installer.render(workflow_spec)
        parsed = yaml.load(content, Loader=yaml.BaseLoader)

        self.assertIn("extended-validation", parsed["jobs"])
        ext_job = parsed["jobs"]["extended-validation"]
        self.assertEqual(ext_job["if"], "github.event_name == 'push'")
        self.assertEqual(ext_job["strategy"]["matrix"]["ranks"], ["4"])

        self.assertIn("post-merge", parsed["jobs"])
        pm_job = parsed["jobs"]["post-merge"]
        self.assertEqual(pm_job["if"], "github.event_name == 'push'")
        self.assertEqual(pm_job["steps"][-1]["run"], "make deploy-docs")

        # Verify status-check excludes both extended-validation and post-merge
        status_check = parsed["jobs"]["status-check"]
        needs = status_check["needs"]
        needs_list = [n.strip() for n in needs.strip("[]").split(",")] if isinstance(needs, str) else list(needs)
        self.assertNotIn("extended-validation", needs_list)
        self.assertNotIn("post-merge", needs_list)

    def test_render_cmake_mpi_extended_validation_single_compiler(self):
        try:
            import yaml
        except ImportError:
            self.skipTest("PyYAML is optional and unavailable")

        workflow_spec = {
            "template": "profile-ci",
            "template_version": 1,
            "filename": "ci.yml",
            "triggers": ["pull_request", "push"],
            "checkout_sha": CHECKOUT,
            "profile": "cmake-mpi",
            "cmake_mpi": {
                "ranks": [1, 2],
                "extended_ranks": [4],
                "compilers": ["clang"],
            },
        }
        content = installer.render(workflow_spec)
        parsed = yaml.load(content, Loader=yaml.BaseLoader)
        ext_job = parsed["jobs"]["extended-validation"]

        self.assertEqual(ext_job["strategy"]["matrix"]["ranks"], ["4"])
        env_step = next(step for step in ext_job["steps"] if step.get("name") == "Set compiler environment")
        self.assertIn('echo "CC=clang" >> "$GITHUB_ENV"', env_step["run"])
        self.assertIn('echo "CXX=clang++" >> "$GITHUB_ENV"', env_step["run"])
        self.assertNotIn('echo "CC=gcc" >> "$GITHUB_ENV"', env_step["run"])
        self.assertNotIn('echo "CXX=g++" >> "$GITHUB_ENV"', env_step["run"])

    def test_render_cmake_mpi_extended_validation_multiple_compilers(self):
        try:
            import yaml
        except ImportError:
            self.skipTest("PyYAML is optional and unavailable")

        workflow_spec = {
            "template": "profile-ci",
            "template_version": 1,
            "filename": "ci.yml",
            "triggers": ["pull_request", "push"],
            "checkout_sha": CHECKOUT,
            "profile": "cmake-mpi",
            "cmake_mpi": {
                "ranks": [1, 2],
                "extended_ranks": [4],
                "compilers": ["gcc", "clang"],
            },
        }
        content = installer.render(workflow_spec)
        parsed = yaml.load(content, Loader=yaml.BaseLoader)
        ci_job = parsed["jobs"]["ci"]
        ext_job = parsed["jobs"]["extended-validation"]

        self.assertEqual(ci_job["strategy"]["matrix"]["compiler"], ["gcc", "clang"])
        self.assertEqual(ext_job["strategy"]["matrix"]["compiler"], ["gcc", "clang"])
        self.assertEqual(ext_job["strategy"]["matrix"]["ranks"], ["4"])

        ext_env_step = next(step for step in ext_job["steps"] if step.get("name") == "Set compiler environment")
        ci_env_step = next(step for step in ci_job["steps"] if step.get("name") == "Set compiler environment")
        self.assertEqual(ext_env_step["run"], ci_env_step["run"])
        self.assertIn('${{ matrix.compiler }}', ext_env_step["run"])
        self.assertIn('echo "CC=clang" >> "$GITHUB_ENV"', ext_env_step["run"])
        self.assertIn('echo "CXX=clang++" >> "$GITHUB_ENV"', ext_env_step["run"])

    def test_render_cmake_mpi_extended_validation_without_compilers_unchanged(self):
        try:
            import yaml
        except ImportError:
            self.skipTest("PyYAML is optional and unavailable")

        workflow_spec = {
            "template": "profile-ci",
            "template_version": 1,
            "filename": "ci.yml",
            "triggers": ["pull_request", "push"],
            "checkout_sha": CHECKOUT,
            "profile": "cmake-mpi",
            "cmake_mpi": {
                "ranks": [1, 2],
                "extended_ranks": [4],
            },
        }
        content = installer.render(workflow_spec)
        parsed = yaml.load(content, Loader=yaml.BaseLoader)
        ext_job = parsed["jobs"]["extended-validation"]

        self.assertEqual(list(ext_job["strategy"]["matrix"]), ["ranks"])
        self.assertFalse(any(step.get("name") == "Set compiler environment" for step in ext_job["steps"]))

    def test_render_cmake_mpi_extended_validation_display_names_and_parity(self):
        try:
            import yaml
        except ImportError:
            self.skipTest("PyYAML is optional and unavailable")

        workflow_spec = {
            "template": "profile-ci",
            "template_version": 1,
            "filename": "ci.yml",
            "triggers": ["pull_request", "push"],
            "checkout_sha": CHECKOUT,
            "profile": "cmake-mpi",
            "cmake_mpi": {
                "ranks": [1, 2],
                "extended_ranks": [4],
                "compilers": ["gcc", "clang"],
                "opencl": True,
                "ccache": True,
                "cache": True,
            },
        }
        content = installer.render(workflow_spec)
        parsed = yaml.load(content, Loader=yaml.BaseLoader)
        ci_job = parsed["jobs"]["ci"]
        ext_job = parsed["jobs"]["extended-validation"]

        self.assertIn("${{ matrix.compiler }}", ext_job["name"])
        self.assertIn("${{ matrix.ranks }}", ext_job["name"])
        self.assertEqual(ext_job["name"], "Extended MPI Validation (${{ matrix.compiler }}, ${{ matrix.ranks }}-rank)")

        parity_step_names = [
            "Demarcate OpenCL Runtime Boundary",
            "Configure compiler cache (ccache)",
            "Restore compiler cache (ccache)",
            "Verify OpenCL CPU platform and devices",
        ]
        for step_name in parity_step_names:
            ci_step = next((s for s in ci_job["steps"] if s.get("name") == step_name), None)
            ext_step = next((s for s in ext_job["steps"] if s.get("name") == step_name), None)
            self.assertIsNotNone(ci_step, f"Missing {step_name} in ci job")
            self.assertIsNotNone(ext_step, f"Missing {step_name} in extended-validation job")
            self.assertEqual(ext_step, ci_step)

    def test_render_cmake_mpi_extended_validation_single_compiler_ccache_no_matrix_compiler(self):
        try:
            import yaml
        except ImportError:
            self.skipTest("PyYAML is optional and unavailable")

        workflow_spec = {
            "template": "profile-ci",
            "template_version": 1,
            "filename": "ci.yml",
            "triggers": ["pull_request", "push"],
            "checkout_sha": CHECKOUT,
            "profile": "cmake-mpi",
            "cmake_mpi": {
                "ranks": [1, 2],
                "extended_ranks": [4],
                "compilers": ["clang"],
                "ccache": True,
                "cache": True,
            },
        }
        content = installer.render(workflow_spec)
        parsed = yaml.load(content, Loader=yaml.BaseLoader)
        ext_job = parsed["jobs"]["extended-validation"]

        self.assertEqual(ext_job["name"], "Extended MPI Validation (${{ matrix.ranks }}-rank)")
        self.assertNotIn("compiler", ext_job["strategy"]["matrix"])
        cache_step = next((s for s in ext_job["steps"] if s.get("name") == "Restore compiler cache (ccache)"), None)
        self.assertIsNotNone(cache_step)
        self.assertNotIn("${{ matrix.compiler }}", cache_step["with"]["key"])
        self.assertNotIn("${{ matrix.compiler }}", cache_step["with"]["restore-keys"])
        self.assertIn("clang", cache_step["with"]["key"])


class CMakeMPIHeadlessStagingTests(unittest.TestCase):
    """Test Headless Mode Dry-Run and Setup Pull Request staging for cmake-mpi profile."""

    def test_headless_dry_run_and_apply_cmake_mpi_ci_profile(self):
        api = WorkflowApi()
        policy = {
            "version": 2,
            "repository": "acme/project",
            "stages": [
                {
                    "name": "workflows",
                    "workflows": [
                        {
                            "template": "profile-ci",
                            "template_version": 1,
                            "profile": "cmake-mpi",
                            "filename": "ci.yml",
                            "triggers": ["pull_request"],
                            "checkout_sha": CHECKOUT,
                            "cmake_mpi": {
                                "ranks": [1, 2],
                                "build_commands": ["cmake -B build -S .", "cmake --build build"],
                                "test_commands": ["ctest --test-dir build --output-on-failure"],
                                "runner_dependencies": ["libopenmpi-dev", "openmpi-bin"],
                                "ccache": True,
                                "opencl": False,
                                "manual_build": False,
                            },
                        }
                    ],
                }
            ],
        }

        # Dry-Run result
        dry_run = run_policy(api, "acme/project", policy, apply=False)
        self.assertEqual(dry_run["mode"], "dry-run")
        self.assertEqual(len(dry_run["changes"]), 1)
        change = dry_run["changes"][0]
        self.assertEqual(change["path"], ".github/workflows/ci.yml")
        self.assertEqual(change["status"], "planned")
        self.assertEqual(api.writes, [])

        # Apply into draft Setup Pull Request
        applied = run_policy(api, "acme/project", policy, apply=True, accepted_dry_run=dry_run)
        self.assertEqual(applied["mode"], "apply")
        self.assertEqual(len(api.prs), 1)
        self.assertEqual(applied["setup_pull_request"], "https://github.com/acme/project/pull/1")

    def test_cmake_mpi_with_path_filtering_in_headless_mode(self):
        try:
            import yaml
        except ImportError:
            self.skipTest("PyYAML is optional and unavailable")

        workflow_spec = {
            "template": "profile-ci",
            "template_version": 1,
            "filename": "ci.yml",
            "triggers": ["pull_request"],
            "checkout_sha": CHECKOUT,
            "profile": "cmake-mpi",
            "paths": ["CMakeLists.txt", "src/**", "include/**"],
            "cmake_mpi": {
                "ranks": [1, 2],
            },
        }
        content = installer.render(workflow_spec)
        parsed = yaml.load(content, Loader=yaml.BaseLoader)
        self.assertIn("detect-changes", parsed["jobs"])
        self.assertIn("ci", parsed["jobs"])
        self.assertIn("status-check", parsed["jobs"])
        self.assertEqual(parsed["jobs"]["status-check"]["needs"], ["detect-changes", "ci"])


class CMakeMPIValidationAndResumeTests(unittest.TestCase):
    """Test validation errors for CMake/MPI CI profiles."""

    def test_rejects_invalid_ranks(self):
        for invalid_ranks in ([0], [-2], ["one"], [1, 1], []):
            with self.subTest(ranks=invalid_ranks):
                spec = {
                    "template": "profile-ci",
                    "template_version": 1,
                    "filename": "ci.yml",
                    "triggers": ["pull_request"],
                    "checkout_sha": CHECKOUT,
                    "profile": "cmake-mpi",
                    "cmake_mpi": {"ranks": invalid_ranks},
                }
                with self.assertRaises(ValueError):
                    installer.render(spec)

    def test_rejects_empty_or_non_string_build_commands(self):
        for invalid_cmds in ([], ["   "], [123]):
            with self.subTest(cmds=invalid_cmds):
                spec = {
                    "template": "profile-ci",
                    "template_version": 1,
                    "filename": "ci.yml",
                    "triggers": ["pull_request"],
                    "checkout_sha": CHECKOUT,
                    "profile": "cmake-mpi",
                    "cmake_mpi": {"build_commands": invalid_cmds},
                }
                with self.assertRaises(ValueError):
                    installer.render(spec)

    def test_rejects_invalid_compilers(self):
        for invalid in ([], ["   "], ["msvc"], ["gcc", "gcc"], [123]):
            with self.subTest(compilers=invalid):
                spec = {
                    "template": "profile-ci",
                    "template_version": 1,
                    "filename": "ci.yml",
                    "triggers": ["pull_request"],
                    "checkout_sha": CHECKOUT,
                    "profile": "cmake-mpi",
                    "cmake_mpi": {"compilers": invalid},
                }
                with self.assertRaises(ValueError):
                    installer.render(spec)

    def test_rejects_invalid_omp_threads(self):
        for invalid in (0, -1, "none", [], [0], [1, 1]):
            with self.subTest(omp_threads=invalid):
                spec = {
                    "template": "profile-ci",
                    "template_version": 1,
                    "filename": "ci.yml",
                    "triggers": ["pull_request"],
                    "checkout_sha": CHECKOUT,
                    "profile": "cmake-mpi",
                    "cmake_mpi": {"omp_threads": invalid},
                }
                with self.assertRaises(ValueError):
                    installer.render(spec)

    def test_rejects_invalid_extended_ranks(self):
        for invalid in ([], [0], [-2], ["one"], [4, 4]):
            with self.subTest(extended_ranks=invalid):
                spec = {
                    "template": "profile-ci",
                    "template_version": 1,
                    "filename": "ci.yml",
                    "triggers": ["pull_request", "push"],
                    "checkout_sha": CHECKOUT,
                    "profile": "cmake-mpi",
                    "cmake_mpi": {"extended_ranks": invalid},
                }
                with self.assertRaises(ValueError):
                    installer.render(spec)


if __name__ == "__main__":
    unittest.main()
