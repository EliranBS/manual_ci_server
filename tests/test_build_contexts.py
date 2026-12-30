"""Offline checks for the simple COPY instructions used by this stack.

Run on a clean checkout. This checks the input manifest, not a Docker build.
"""
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]


class BuildContexts(unittest.TestCase):
    def test_compose_contexts(self):
        # Keep this fixture in sync with the short-form build paths in Compose.
        lines = (ROOT / "docker-compose.yml").read_text(encoding="utf-8").splitlines()
        builds = []
        service = None
        for line in lines:
            if line.startswith("  ") and not line.startswith("   ") and line.endswith(":"):
                service = line.strip()[:-1]
            if line.lstrip().startswith("build:"):
                builds.append((service, line.split(":", 1)[1].strip()))
        self.assertCountEqual(builds, [
            ("ci", "."),
            ("logs", "./mail_notifications"),
            ("monitor", "./monitoring"),
        ])

    def check_inputs(self, directory, script):
        context = ROOT / directory
        recipe = context / "Dockerfile"
        for name in (".dockerignore", "Dockerfile.dockerignore"):
            self.assertFalse((context / name).exists(),
                             f"Review input exclusions for {directory}/{name}")
        # Compare the literal inputs before probing any paths. Never follow
        # arbitrary source paths from a modified Dockerfile on the host.
        copies = []
        for line in recipe.read_text(encoding="utf-8").splitlines():
            words = line.split()
            if words and words[0].upper() in {"COPY", "ADD"}:
                copies.append((words[0].upper(), *words[1:]))
        inputs = ("requirements.txt", script)
        self.assertCountEqual(copies, [("COPY", name, ".") for name in inputs])
        for name in inputs:
            path = context / name
            self.assertFalse(path.is_symlink(), str(path))
            self.assertTrue(path.is_file(), f"Missing build input: {path}")

    def test_ci(self):
        self.check_inputs(".", "app.py")

    def test_logs(self):
        self.check_inputs("mail_notifications", "mailing.py")

    def test_monitor(self):
        self.check_inputs("monitoring", "monitoring.py")
