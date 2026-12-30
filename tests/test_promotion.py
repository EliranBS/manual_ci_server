"""Exercise the real webhook controller with an in-memory checkout and fake I/O."""

import importlib.util
import posixpath
import subprocess
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call, patch


APP_PATH = Path(__file__).resolve().parents[1] / "app.py"


def load_controller(branch, services, results):
    """Import a fresh controller so each request has its own environment and logs."""
    shell = Mock(return_value=0)
    env = {}
    checkout = [
        (f"test/{branch}/{name}", [], ["Dockerfile", "docker-compose.yml"])
        for name in services
    ]

    def walk(root):
        return [row for row in checkout if row[0] == root or row[0].startswith(root + "/")]

    def load_env(dotenv_path, override):
        name = posixpath.basename(posixpath.dirname(dotenv_path))
        env.update(IMAGE_NAME=name, PORT="8001", PROD_PORT="8002")

    fake_os = SimpleNamespace(
        getenv=lambda key, default: default,
        environ=env,
        system=shell,
        getcwd=lambda: "/workspace",
        chdir=Mock(),
        walk=walk,
        path=posixpath,
    )
    # Preserve decorated functions. No Flask server, request context or socket.
    flask = Mock()
    flask.Flask.return_value.route.side_effect = lambda *a, **kw: lambda func: func
    flask.Response.side_effect = lambda body="", status=200: SimpleNamespace(status_code=status)
    flask.request.get_json.return_value = {"ref": f"refs/heads/{branch}"}
    modules = {
        "flask": flask,
        "dotenv": SimpleNamespace(load_dotenv=load_env),
        "requests": SimpleNamespace(post=Mock()),
        "subprocess": SimpleNamespace(check_output=Mock(side_effect=results)),
        "os": fake_os,
        "time": SimpleNamespace(sleep=Mock()),
    }
    spec = importlib.util.spec_from_file_location("controller", APP_PATH)
    controller = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, modules):
        spec.loader.exec_module(controller)
    controller.mailing = Mock()
    return controller


class RoutingTests(unittest.TestCase):
    def assert_no_build(self, payload, expected_status):
        ci = load_controller("master", ["billing"], [b"0\n"])
        ci.request.get_json.return_value = payload
        response = ci.git_webhook()
        ci.os.system.assert_not_called()
        ci.os.chdir.assert_not_called()
        ci.subprocess.check_output.assert_not_called()
        ci.requests.post.assert_not_called()
        ci.mailing.assert_not_called()
        self.assertEqual(response.status_code, expected_status)

    def test_ignored_refs_do_not_start_a_build(self):
        for ref in (
            "refs/tags/master", "refs/tags/weight", "refs/tags/billing",
            "refs/heads/feature/master", "refs/heads/team/weight",
            "refs/heads/team/billing", "master", "refs/heads/other",
        ):
            with self.subTest(ref=ref):
                self.assert_no_build({"ref": ref}, 202)

    def test_deleted_branches_do_not_start_a_build(self):
        for branch in ("master", "weight", "billing"):
            with self.subTest(branch=branch):
                self.assert_no_build({"ref": f"refs/heads/{branch}", "deleted": True}, 202)

    def test_malformed_payload_is_rejected_before_checkout(self):
        for payload in (
            None, ["master"], "master", 1, {}, {"ref": ""}, {"ref": "   "}, {"ref": None},
            {"ref": True}, {"ref": 42}, {"ref": ["master"]}, {"ref": {"name": "master"}},
            {"ref": "refs/heads/master", "deleted": "false"},
            {"ref": "refs/heads/weight", "deleted": 0},
            {"ref": "refs/heads/billing", "deleted": None},
        ):
            with self.subTest(payload=payload):
                self.assert_no_build(payload, 400)


class PromotionTests(unittest.TestCase):
    def exercise(self, branch, services, results, promoted):
        """Check deployment side effects as well as execution of the test runner."""
        ci = load_controller(branch, services, results)
        if branch == "master":
            ci.request.get_json.return_value["deleted"] = False
        self.assertEqual(ci.git_webhook().status_code, 200)

        # Prove each test actually ran. An early return must not pass by accident.
        self.assertEqual(
            ci.subprocess.check_output.call_args_list,
            [call(["python3", "test/tests.py"])] * len(services),
        )
        self.assertEqual(ci.requests.post.call_count, len(services))
        self.assertEqual(ci.mailing.call_count, len(promoted) if branch == "master" else 0)

        target, folder = ("prod", "production") if branch == "master" else ("stage", "stage")
        expected = []
        for name in services:
            expected.append(f"docker-compose -p test-{name} up -d")
            if name in promoted:
                expected.extend([
                    f"docker-compose -p {target}-{name} up -d",
                    f"rm -rf {folder}/{name} && cp -R test/{branch}/{name}/ {folder}/{name}",
                ])
        commands = [invocation.args[0] for invocation in ci.os.system.call_args_list]
        launches_and_copies = [
            cmd for cmd in commands
            if " up " in cmd or "stage/" in cmd or "production/" in cmd or " cp " in cmd
        ]
        self.assertEqual(launches_and_copies, expected)

    def test_failed_or_empty_output_prevents_promotion(self):
        for branch in ("weight", "billing", "master"):
            for output in (b"1\n", b"", b"0\nERROR\n"):
                with self.subTest(branch=branch, output=output):
                    self.exercise(branch, [branch], [output], promoted=[])

    def test_runner_error_prevents_promotion_even_with_zero_on_stdout(self):
        for branch in ("weight", "billing", "master"):
            with self.subTest(branch=branch):
                failure = subprocess.CalledProcessError(
                    1, ["python3", "test/tests.py"], output=b"0\n"
                )
                self.exercise(branch, [branch], [failure], promoted=[])

    def test_passing_output_promotes_to_branch_target(self):
        for branch in ("weight", "billing", "master"):
            with self.subTest(branch=branch):
                self.exercise(branch, [branch], [b"0\n"], promoted=[branch])

    def test_master_promotes_only_the_passing_service(self):
        self.exercise("master", ["weight", "billing"], [b"1\n", b"0\n"], promoted=["billing"])

    def test_master_does_not_reuse_an_earlier_success_after_runner_error(self):
        failure = subprocess.CalledProcessError(1, ["python3", "test/tests.py"])
        self.exercise("master", ["weight", "billing"], [b"0\n", failure], promoted=["weight"])


class SetupFailureTests(unittest.TestCase):
    def assert_setup_failure(self, branch, failure, expected_cleanup=None):
        services = ["billing", "weight"] if branch == "master" else [branch]
        # A stale checkout, image or service would otherwise appear to pass.
        ci = load_controller(branch, services, [b"0\n"] * len(services))
        ci.os.system.side_effect = lambda cmd: 256 if cmd.startswith(failure) else 0

        response = ci.git_webhook()
        commands = [invocation.args[0] for invocation in ci.os.system.call_args_list]
        failed = [i for i, command in enumerate(commands) if command.startswith(failure)]
        self.assertEqual(len(failed), 1)
        self.assertEqual(response.status_code, 500)
        self.assertEqual(commands[failed[0] + 1:], expected_cleanup or [])
        ci.sleep.assert_not_called()
        ci.subprocess.check_output.assert_not_called()
        ci.requests.post.assert_not_called()
        ci.mailing.assert_not_called()
        if expected_cleanup is not None:
            self.assertEqual(ci.os.chdir.call_args_list, [
                call(f"test/{branch}/{services[0]}"), call("/workspace"),
            ])
            self.assertEqual(ci.os.environ["PORT"], "8001")
        else:
            ci.os.chdir.assert_not_called()

    def test_checkout_failure_stops_before_build(self):
        for branch in ("billing", "weight", "master"):
            with self.subTest(branch=branch):
                self.assert_setup_failure(branch, "git clone ")

    def test_build_failure_stops_before_starting_test_stack(self):
        for branch in ("billing", "weight", "master"):
            with self.subTest(branch=branch):
                self.assert_setup_failure(branch, "docker build ")

    def test_failed_reset_restores_directory_without_starting_a_stack(self):
        for branch in ("billing", "weight", "master"):
            with self.subTest(branch=branch):
                service = "billing" if branch == "master" else branch
                self.assert_setup_failure(
                    branch, f"docker-compose -p test-{service} down -v", expected_cleanup=[]
                )

    def test_startup_failure_cleans_only_test_project_and_restores_directory(self):
        for branch in ("billing", "weight", "master"):
            with self.subTest(branch=branch):
                service = "billing" if branch == "master" else branch
                compose = f"docker-compose -p test-{service}"
                self.assert_setup_failure(
                    branch, f"{compose} up -d", [f"{compose} kill", f"{compose} rm -f"]
                )

    def test_master_stops_at_failed_setup_after_one_success(self):
        ci = load_controller("master", ["weight", "billing", "other"], [b"0\n"] * 3)
        failed = "docker-compose -p test-billing up -d"
        ci.os.system.side_effect = lambda cmd: 1 if cmd == failed else 0

        self.assertEqual(ci.git_webhook().status_code, 500)
        ci.subprocess.check_output.assert_called_once_with(["python3", "test/tests.py"])
        ci.requests.post.assert_called_once()
        ci.mailing.assert_called_once()
        self.assertEqual(ci.os.chdir.call_args, call("/workspace"))
        commands = [invocation.args[0] for invocation in ci.os.system.call_args_list]
        self.assertIn("docker-compose -p prod-weight up -d", commands)
        self.assertEqual(commands[commands.index(failed) + 1:], [
            "docker-compose -p test-billing kill", "docker-compose -p test-billing rm -f",
        ])


class DeploymentFailureTests(unittest.TestCase):
    def test_failed_deployment_stops_before_copy_without_rolling_back(self):
        for branch in ("billing", "weight", "master"):
            with self.subTest(branch=branch):
                services = ["weight", "billing", "other"] if branch == "master" else [branch]
                ci = load_controller(branch, services, [b"0\n"] * len(services))
                target = "prod-billing" if branch == "master" else f"stage-{branch}"
                failed = f"docker-compose -p {target} up -d"
                ci.os.system.side_effect = lambda cmd: 256 if cmd == failed else 0

                self.assertEqual(ci.git_webhook().status_code, 500)
                commands = [item.args[0] for item in ci.os.system.call_args_list]
                self.assertEqual(commands[-1], failed)
                self.assertEqual(ci.os.chdir.call_args, call("/workspace"))
                self.assertEqual(ci.subprocess.check_output.call_count, 2 if branch == "master" else 1)
                self.assertEqual(ci.requests.post.call_count, ci.subprocess.check_output.call_count)
                self.assertEqual(ci.mailing.call_count, 1 if branch == "master" else 0)
                copies = [cmd for cmd in commands if " cp " in cmd]
                self.assertEqual(copies, [
                    "rm -rf production/weight && cp -R test/master/weight/ production/weight"
                ] if branch == "master" else [])


class CopyFailureTests(unittest.TestCase):
    def test_copy_failure_after_startup_stops_the_push(self):
        cases = [
            ("billing", ["billing"], 0),
            ("weight", ["weight"], 0),
            ("master", ["weight", "billing"], 0),
            ("master", ["weight", "billing", "other"], 1),
        ]
        for branch, services, index in cases:
            with self.subTest(branch=branch, index=index):
                ci = load_controller(branch, services, [b"0\n"] * len(services))
                service = services[index]
                production = branch == "master"
                target = "prod" if production else "stage"
                folder = "production" if production else "stage"
                dest = f"{folder}/{service}"
                failed = f"rm -rf {dest} && cp -R test/{branch}/{service}/ {dest}"
                ci.os.system.side_effect = lambda cmd: 256 if cmd == failed else 0

                response = ci.git_webhook()

                commands = [item.args[0] for item in ci.os.system.call_args_list]
                self.assertIn(f"docker-compose -p {target}-{service} up -d", commands)
                self.assertEqual(commands.count(failed), 1)
                self.assertEqual(response.status_code, 500)
                self.assertEqual(commands[-1], failed)
                self.assertEqual(ci.subprocess.check_output.call_count, index + 1)
                self.assertEqual(ci.requests.post.call_count, index + 1)
                self.assertEqual(ci.mailing.call_count, index + 1 if production else 0)
