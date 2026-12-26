"""Invoke a fixed receiver over a previously authenticated SSH session or local pipes."""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
from importlib.resources import files
from pathlib import Path

from .config import Error, name, require

BOOTSTRAP = "import json,sys; request=json.load(sys.stdin); exec(request.pop('program')); dispatch(request)"
SSH_FAILURE = (
    "No usable SSH master. Open ssh HOST yourself with ControlMaster and ControlPersist, then retry."
)


def ssh_options(host):
    name(host, "SSH alias")
    # Preserve the expanded ControlPath even when it depends on ProxyJump.
    cfg = subprocess.run(
        ["ssh", "-G", host], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=10, check=False
    )
    path = next((line[12:] for line in cfg.stdout.splitlines() if line.startswith("controlpath ")), "")
    require(
        cfg.returncode == 0 and os.path.isabs(path) and "$" not in path and "\n" not in path, SSH_FAILURE, 3
    )
    opts = [
        "ssh",
        "-S",
        path.replace("%", "%%"),
        "-oControlMaster=no",
        "-oControlPersist=no",
        "-oProxyCommand=false",
        "-oProxyJump=none",
        "-oBatchMode=yes",
        "-oPasswordAuthentication=no",
        "-oKbdInteractiveAuthentication=no",
        "-oForwardAgent=no",
        "-oForwardX11=no",
        "-oClearAllForwardings=yes",
        "-oPermitLocalCommand=no",
        "-oConnectionAttempts=1",
        "-T",
    ]
    check = subprocess.run(
        [*opts, "-O", "check", host], stdin=subprocess.DEVNULL, capture_output=True, timeout=10, check=False
    )
    require(check.returncode == 0, SSH_FAILURE, 3)
    return opts


def call(t, action, timeout=45, **data):
    host = t["host"]
    if host == "local":
        cmd = [sys.executable, "-I", "-c", BOOTSTRAP]
    else:
        cmd = [*ssh_options(host), host, shlex.join(["python3", "-I", "-c", BOOTSTRAP])]
    program = files("sjobs").joinpath("worker.py").read_text(encoding="utf8")
    program += "\n" + files("sjobs").joinpath("runtime.py").read_text(encoding="utf8")
    payload = {
        "program": program,
        "action": action,
        "root": t["workdir"],
        "identity": t.get("identity"),
        **data,
    }
    try:
        res = subprocess.run(
            cmd, input=json.dumps(payload).encode(), capture_output=True, timeout=timeout, check=False
        )
    except subprocess.TimeoutExpired as exc:
        raise Error("Request timed out. Check status before resubmitting.", 3) from exc
    require(res.returncode != 255, SSH_FAILURE, 3)
    require(res.returncode == 0, "Receiver failed. Check target Python 3.9+ and connection.", 3)
    try:
        reply = json.loads(res.stdout.splitlines()[-1])
    except (ValueError, IndexError) as exc:
        raise Error("Invalid receiver reply. Check job state before retrying.", 3) from exc
    if "error" in reply:
        raise Error(reply["error"], reply.get("code", 1))
    return reply


def shell(t):
    """An interactive session is deliberately separate from the command protocol."""
    require(sys.stdin.isatty() and sys.stdout.isatty(), "Full access requires a trusted interactive terminal")
    if t.get("identity"):
        call(t, "doctor", modes=t["modes"])
    host = t["host"]
    argv = (
        [os.getenv("SHELL", "/bin/sh"), "-i"] if host == "local" else [*ssh_options(host)[:-1], "-tt", host]
    )
    print(
        f"FULL ACCESS: {host} ({t['name']}). Commands may modify or delete account data and spend allocations."
    )
    print(
        "Host controls and site policies apply. Exit the shell to end this grant. Running jobs will continue."
    )
    require(input(f"Type FULL {t['name']} to open this session: ") == "FULL " + t["name"], "Grant declined")
    return subprocess.run(argv, check=False).returncode


def sync(t, direction, path, yes):
    require(t["host"] != "local", "Local targets already have filesystem access")
    local = Path(path).resolve()
    require(local.is_dir() and local not in (Path.home(), Path("/")), "Choose a dedicated project directory")
    require(not (local / "results").is_symlink(), "Refusing symlink as results directory")
    root = t["workdir"]
    host = t["host"]
    args = [
        "rsync",
        "-rt",
        "--no-links",
        "--no-devices",
        "--no-specials",
        "--itemize-changes",
        "-e",
        shlex.join(ssh_options(host)),
    ]
    if not yes:
        args.append("--dry-run")
    for exclude in [
        ".*",
        "*.pem",
        "*.key",
        "*credentials*",
        "*secret*",
        "*.db",
        "node_modules",
        "__pycache__",
        "build",
        "*.log",
    ]:
        args.extend(["--exclude", exclude])
    if direction == "up":
        args.extend(["--exclude", "results", "--", str(local) + "/", host + ":" + root + "/"])
    else:
        args.extend(["--", host + ":" + root + "/results/", str(local / "results") + "/"])
    info = call(t, "sync", prepare=yes and direction == "up", token=t["token"])
    if not info["exists"] and not yes:
        return {
            "dry_run": True,
            "direction": direction,
            "message": "New remote directory. No files transferred.",
        }
    if direction == "down" and not info["results"]:
        return {"dry_run": not yes, "direction": direction, "message": "No results yet"}
    p = subprocess.run(args, capture_output=True, timeout=1800, check=False)
    require(p.returncode == 0, "Sync failed. Verify the connection, project path and rsync installation.", 3)
    return {"direction": direction, "dry_run": not yes, "changes": len(p.stdout.splitlines())}
