"""Run the distribution in a separate home, without any production endpoints."""

import hashlib
import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from sjobs import updater

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def bundles(tmp_path):
    def build(version, out):
        path = tmp_path / out
        subprocess.run(
            [
                sys.executable,
                str(ROOT / "tools/build.py"),
                "--version",
                version,
                "--local",
                "--out",
                str(path),
            ],
            check=True,
            capture_output=True,
        )
        return path / "sjobs.pyz"

    return build("0.1.0", "old"), build("0.1.1", "new")


def run(path, *args, code=0):
    p = subprocess.run(
        [sys.executable, "-I", str(path), *map(str, args)],
        capture_output=True,
        check=False,
        text=True,
        timeout=30,
    )
    assert p.returncode == code, (p.stdout, p.stderr)
    return p.stdout.strip()


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_one_line_installer(bundles, tmp_path):
    """The release installer pins its payload and can be rerun without replacing another tool."""
    old, new = bundles
    installer = old.parent / "install.py"
    exe = tmp_path / ".local/bin/sjobs"
    run(installer, "--dry-run")
    assert not exe.exists()
    run(installer)
    inode = exe.stat().st_ino
    run(installer)
    assert exe.stat().st_ino == inode
    run(new, "install", code=1)
    assert sha(exe) == sha(old)
    old.write_bytes(b"broken")
    run(installer, code=1)
    assert run(exe, "--version") == "0.1.0"


def test_update(bundles, tmp_path):
    """Check is read-only, a corrupt update leaves the executable intact, and downgrade is refused."""
    old, new = bundles
    run(old, "install")
    exe = tmp_path / ".local/bin/sjobs"
    run(exe, "update", "--file", new, "--sha256", "0" * 64, code=1)
    args = ("update", "--file", new, "--sha256", sha(new))
    check = json.loads(run(exe, "--json", *args, "--check"))
    assert check["available"] and sha(exe) == sha(old)
    run(exe, *args)
    assert sha(exe) == sha(new)
    run(exe, "update", "--file", old, "--sha256", sha(old))
    assert sha(exe) == sha(new)


def test_launch_does_not_collect_or_autoupdate(bundles, tmp_path):
    old, _ = bundles
    assert "sjobs" in run(old, "skill", "show")
    for agent, dirname in (("codex", ".agents"), ("claude", ".claude"), ("gemini", ".gemini")):
        run(old, "skill", "install", "--agent", agent, "--yes")
        assert (tmp_path / dirname / "skills/sjobs/SKILL.md").read_bytes() == (ROOT / "SKILL.md").read_bytes()
    with zipfile.ZipFile(old) as z:
        assert {"sjobs/runtime.py", "sjobs/worker.py", "LICENSE"} <= set(z.namelist())
        assert all(
            n.startswith("sjobs/") or n in ("sjobs.json", "__main__.py", "LICENSE") for n in z.namelist()
        )


def test_managed_by_brew(bundles, tmp_path, monkeypatch):
    """A formula must never replace itself underneath the package manager."""
    old, _ = bundles
    marker = old.parent / "HOME_BREW"
    marker.write_text("pu-shd/tap/sjobs")
    fake = tmp_path / "brew"
    fake.write_text('#!/bin/bash\nset -euo pipefail\nprintf "%s\\n" "$@" > "$HOME/args"\n')
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path) + ":" + os.environ["PATH"])
    run(old, "update")
    assert (tmp_path / "args").read_text().splitlines() == ["upgrade", "pu-shd/tap/sjobs"]


def test_mock_public_update(bundles, tmp_path, monkeypatch):
    """Stable release checks must use the expected repository and a SHA-256 verified asset."""
    old, new = bundles
    run(old, "install")
    exe = tmp_path / ".local/bin/sjobs"
    monkeypatch.setattr(updater, "TARGET", exe)
    monkeypatch.setattr(updater, "APP", exe)

    def reply(url):
        if url == "https://api.github.com/repos/pu-shd/sjobs/releases/latest":
            return json.dumps(
                {
                    "tag_name": "v0.1.1",
                    "draft": False,
                    "prerelease": False,
                    "assets": [{"name": "sjobs.pyz", "digest": "sha256:" + sha(new)}],
                }
            ).encode()
        assert url == "https://github.com/pu-shd/sjobs/releases/download/v0.1.1/sjobs.pyz"
        return new.read_bytes()

    monkeypatch.setattr(updater, "fetch", reply)
    assert updater.entry(["update"]) == 0
    assert sha(exe) == sha(new)


def test_bad_release(monkeypatch):
    monkeypatch.setattr(
        updater, "fetch", lambda url: b'{"tag_name":"v1.2.3","draft":false,"prerelease":false,"assets":[]}'
    )
    with pytest.raises(ValueError):
        updater.latest()


@pytest.mark.parametrize(
    ("status", "entries", "expected"),
    [(0, [], 0), (1, [{"name": "pu-shd/tap/sjobs"}], 0), (1, [], 1), (2, [{"name": "sjobs"}], 1)],
)
def test_brew_outdated_exit_status(bundles, tmp_path, monkeypatch, status, entries, expected):
    """A named outdated formula returns 1 with a valid report. An error must stay an error."""
    old, _ = bundles
    (old.parent / "HOME_BREW").write_text("pu-shd/tap/sjobs")
    fake = tmp_path / "brew"
    payload = json.dumps({"formulae": entries})
    fake.write_text(f"#!/bin/bash\nset -euo pipefail\necho '{payload}'\nexit {status}\n")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path) + ":" + os.environ["PATH"])
    result = json.loads(run(old, "update", "--check", "--json", code=expected))
    if not expected:
        assert result["available"] is bool(entries)
