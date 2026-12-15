"""Shared fixtures: a throw-away project with .test-browser/ (and, when given, its credentials.toml)."""

import os
import sys
import tempfile
import textwrap
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))

DUMMY_PASSWORD = "dummy-Pw-7731"  # test-only value; never a real secret


def account(host, actor, login="agent", password=DUMMY_PASSWORD):
    return f'[[account]]\nhost = "{host}"\nactor = "{actor}"\nlogin = "{login}"\npassword = "{password}"\n'


def make_project(root, credentials=None):
    """root/proj/.test-browser/ (+ credentials.toml); returns the project dir."""
    proj = Path(root) / "proj"
    tb = proj / ".test-browser"
    tb.mkdir(parents=True)
    (tb / "project.md").write_text("# project\n")
    if credentials is not None:
        (tb / "credentials.toml").write_text(textwrap.dedent(credentials))
    return proj


class Cwd:
    """chdir for a block; restore after."""

    def __init__(self, path):
        self.path, self.old = path, None

    def __enter__(self):
        self.old = os.getcwd()
        os.chdir(self.path)
        return self

    def __exit__(self, *exc):
        os.chdir(self.old)


def tmpdir():
    return tempfile.TemporaryDirectory(prefix="tb-test-")
