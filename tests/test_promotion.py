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
