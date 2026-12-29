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


class PromotionTests(unittest.TestCase):
    def exercise(self, branch, services, results, promoted):
        """Check deployment side effects as well as execution of the test runner."""
        ci = load_controller(branch, services, results)
        ci.git_webhook()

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
