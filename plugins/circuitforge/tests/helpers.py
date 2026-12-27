"""Shared test helpers. Tests that need a tool are skipped, and reported, when it is missing."""
import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(ROOT, "scripts"))

from cforge_lib import cli, config, tools  # noqa: E402


def needs(*names):
    settings = config.load()[0]
    missing = [n for n in names if tools.find(n, required=False, settings=settings) is None]
    return unittest.skipIf(missing, "needs " + ", ".join(missing))


class Workspace(unittest.TestCase):
    """Each test runs in its own empty folder."""

    def setUp(self):
        self.old = os.getcwd()
        self.folder = tempfile.mkdtemp(prefix="cforge-test-")
        os.chdir(self.folder)
        self.settings = config.load()[0]

    def tearDown(self):
        os.chdir(self.old)
        shutil.rmtree(self.folder, ignore_errors=True)

    def write(self, name, text):
        with open(name, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text if isinstance(text, str) else json.dumps(text))
        return name

    def cforge(self, *args):
        """Run a command and return (exit code, all output)."""
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = cli.main(list(args))
        return code, out.getvalue()
