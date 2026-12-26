"""Check the release binary outside the source tree with disposable user state."""

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

app = Path(__file__).resolve().parents[1] / "build" / "sjobs.pyz"


def smoke():
    with tempfile.TemporaryDirectory() as home:
        root = Path(home).resolve()
        exe = root / ".local/bin/sjobs"
        env = {"HOME": str(root), "PATH": os.environ["PATH"]}

        def run(*args, code=0):
            if args[0] == exe and not os.access(exe, os.X_OK):
                args = (sys.executable, "-I", *args)
            p = subprocess.run(
                args, capture_output=True, text=True, timeout=30, cwd=root, env=env, check=False
            )
            if p.returncode != code:
                raise RuntimeError(f"Smoke command failed: {p.stdout} {p.stderr}")
            return p.stdout.strip()

        run(sys.executable, "-I", app, "install", "--dry-run")
        assert not exe.exists()
        run(sys.executable, "-I", app, "install")
        run(sys.executable, "-I", app, "install")
        assert exe.read_bytes() == app.read_bytes()
        run(exe, "init", "test", "--host", "local", "--mode", "direct", "--policy", "generic")
        run(exe, "skill", "install", "--agent", "codex", "--yes")
        assert (root / ".agents/skills/sjobs/SKILL.md").exists()
        response = json.loads(
            run(exe, "run", "--mem", "128M", "--yes", "--json", "--", "python3", "-c", "print('hello world')")
        )
        job = response["job_id"]
        for _ in range(60):
            if json.loads((root / "results" / job / "state.json").read_text())["state"] == "COMPLETED":
                break
            time.sleep(0.2)
        assert run(exe, "logs", job) == "hello world"
        run(exe, "update", "--file", app, "--sha256", "0" * 64, code=1)
        assert hashlib.sha256(exe.read_bytes()).digest() == hashlib.sha256(app.read_bytes()).digest()
        print("Packaged client smoke passed", run(exe, "--version"))


if __name__ == "__main__":
    smoke()
