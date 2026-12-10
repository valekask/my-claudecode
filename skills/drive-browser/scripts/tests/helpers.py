"""Shared fixtures: a throw-away project with .test-browser/ and a throw-away config home."""

import os
import sys
import tempfile
import textwrap
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))

DUMMY_PASSWORD = "dummy-Pw-7731"  # test-only value; never a real secret


def make_project(root, project_toml=None, servers_toml=None, credentials_toml=None, extra=None):
    """root/proj/.test-browser/… and root/config/<id>/…; returns (project dir, config home)."""
    root = Path(root)
    proj = root / "proj"
    tb = proj / ".test-browser"
    tb.mkdir(parents=True)
    (tb / "app-map.md").write_text("# map\n")
    if project_toml is not None:
        (tb / "project.toml").write_text(textwrap.dedent(project_toml))
    for name, text in (extra or {}).items():
        (tb / name).write_text(textwrap.dedent(text))
    cfg = root / "config"
    if servers_toml is not None or credentials_toml is not None:
        (cfg / "demo").mkdir(parents=True)
    if servers_toml is not None:
        (cfg / "demo" / "servers.toml").write_text(textwrap.dedent(servers_toml))
    if credentials_toml is not None:
        c = cfg / "demo" / "credentials.toml"
        c.write_text(textwrap.dedent(credentials_toml))
        os.chmod(c, 0o600)
    return proj, cfg


class EnvPatch:
    """Set env vars for a block; restore after."""

    def __init__(self, **kv):
        self.kv, self.old = kv, {}

    def __enter__(self):
        for k, v in self.kv.items():
            self.old[k] = os.environ.get(k)
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = str(v)
        return self

    def __exit__(self, *exc):
        for k, v in self.old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def tmpdir():
    return tempfile.TemporaryDirectory(prefix="tb-test-")
