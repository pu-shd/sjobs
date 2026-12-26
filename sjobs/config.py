"""User-owned settings. Never load executable preferences from a working tree."""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import re
import tempfile
from pathlib import Path

NAME = r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}"
MODES = ("slurm", "direct")
PROFILES = ("observe", "supervised", "autonomous")
RUNTIMES = ("native", "apptainer", "docker", "podman", "kiri")


class Error(Exception):
    def __init__(self, message, code=2):
        super().__init__(message)
        self.code = code


def require(cond, message, code=2):
    if not cond:
        raise Error(message, code)


def name(value, label="name"):
    require(isinstance(value, str) and re.fullmatch(NAME, value), f"Invalid {label}")
    return value


def directory():
    path = Path(
        os.getenv(
            "SJOBS_HOME", str(Path(os.getenv("XDG_CONFIG_HOME", str(Path.home() / ".config"))) / "sjobs")
        )
    )
    require(path.is_absolute() and path != Path("/"), "Use an absolute private SJOBS_HOME")
    return path


def private(path):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    require(
        not path.is_symlink() and path.stat().st_uid == os.getuid() and not (path.stat().st_mode & 0o077),
        "Settings directory must be owned by you with permissions 0700",
    )


def write(path, obj):
    private(path.parent)
    with tempfile.NamedTemporaryFile("w", encoding="utf8", dir=path.parent, delete=False) as f:
        try:
            json.dump(obj, f, indent=2, sort_keys=True, allow_nan=False)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
            os.replace(f.name, path)
        finally:
            Path(f.name).unlink(missing_ok=True)


def read(path, default=None):
    if path.is_symlink():
        raise Error("Refusing symlink in settings")
    if not path.exists():
        return default
    private(path.parent)
    require(
        path.stat().st_uid == os.getuid() and not (path.stat().st_mode & 0o077),
        "Settings must have permissions 0600",
    )
    try:
        return json.loads(path.read_text())
    except (ValueError, UnicodeError) as exc:
        raise Error("Invalid configuration JSON") from exc


@contextlib.contextmanager
def lock():
    private(directory())
    with (directory() / ".lock").open("a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield


def settings():
    value = read(directory() / "targets.json", {"targets": {}, "default": None})
    require(isinstance(value, dict) and isinstance(value.get("targets"), dict), "Invalid target settings")
    return value


def save_target(key, target, replace=False):
    with lock():
        conf = settings()
        require(replace or key not in conf["targets"], "Target exists. Use a new alias or --replace")
        conf["targets"][key] = target
        conf["default"] = conf["default"] or key
        write(directory() / "targets.json", conf)


def validate(t):
    from .policy import validate_rules

    require(isinstance(t, dict), "Invalid target")
    name(t.get("name"), "target")
    name(t.get("host"), "SSH alias")
    path = t.get("workdir")
    require(
        isinstance(path, str)
        and re.fullmatch(r"/[A-Za-z0-9._/-]+", path)
        and all(p not in (".", "..", "") for p in path.split("/")[1:]),
        "Use a dedicated absolute workdir without spaces, variables or traversal",
    )
    modes = t.get("modes")
    require(
        isinstance(modes, list)
        and modes
        and all(m in MODES for m in modes)
        and len(modes) == len(set(modes)),
        "Invalid modes",
    )
    require(t.get("profile") in PROFILES, "Invalid access profile")
    if "direct" in modes:
        name(t.get("identity"), "direct hostname (set --identity to the exact hostname)")
    for field in ("identity", "account", "partition"):
        if t.get(field):
            name(t[field], field)
    require(isinstance(t.get("sources"), list), "Invalid sources")
    require(t.get("selection") in ("generic", "review"), "Invalid policy selection")
    validate_rules(t.get("limits"))
    return t


def target(alias=None):
    conf = settings()
    alias = alias or os.getenv("SJOBS_TARGET") or conf["default"]
    require(alias, "Choose a target with sjobs init")
    t = conf["targets"].get(name(alias))
    require(t and t.get("name") == alias, "Unknown target")
    return validate(t)


def legacy(path):
    """Import three literal values on request. The shell never evaluates this file."""
    out = {}
    for line in path.read_text().splitlines():
        key, sep, value = line.partition("=")
        if sep and key.strip() in ("SLURM_HOST", "SLURM_ACCOUNT", "REMOTE_PROJECT_DIR"):
            out[key.strip()] = value.partition("#")[0].strip().strip('"')
    return out


def minutes(value):
    if re.fullmatch(r"\d{1,7}", value):
        n = int(value)
    else:
        match = re.fullmatch(r"(?:(\d{1,4})-)?(\d{1,4}):([0-5]\d):([0-5]\d)", value)
        require(match, "Use minutes or [D-]HH:MM:SS")
        assert match
        day, hour, minute, sec = (int(x or 0) for x in match.groups())
        n = day * 1440 + hour * 60 + minute + int(sec > 0)
    require(1 <= n <= 525600, "Time must be between 1 minute and 365 days")
    return n


def memory(value):
    m = re.fullmatch(r"([1-9]\d{0,8})([MGT]?)", value.upper())
    require(m, "Use memory in MiB, or 2G, 512M, 1T")
    assert m
    return int(m[1]) * {"": 1, "M": 1, "G": 1024, "T": 1048576}[m[2]]


def job_id(value):
    require(
        re.fullmatch(r"(?:[1-9]\d{0,15}(?:_\d{1,10})?|d-[a-f0-9]{16})", value),
        "Expected an exact numeric Slurm or d-… direct job ID",
    )
    return value
