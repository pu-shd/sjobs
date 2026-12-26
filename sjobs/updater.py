"""Local management commands run without reading any project or SSH configuration."""

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path

from .config import Error

APP = Path(sys.argv[0]).resolve()
TARGET = Path.home() / ".local/bin/sjobs"
REPO = "pu-shd/sjobs"
LIMIT = 8 * 1024 * 1024


def version_key(value):
    if not isinstance(value, str) or not re.fullmatch(
        r"(0|[1-9]\d{0,5})(\.(0|[1-9]\d{0,5})){2}", value, re.ASCII
    ):
        raise ValueError("Expected a stable x.y.z release")
    return tuple(map(int, value.split(".")))


def metadata(path):
    with zipfile.ZipFile(path) as archive:
        data = json.loads(archive.read("sjobs.json"))
        if data["project"] != REPO or archive.testzip() is not None:
            raise ValueError("Invalid sjobs archive")
        version_key(data["version"])
        return data


def fetch(url):
    with urllib.request.urlopen(url, timeout=8) as response:
        if not response.geturl().startswith("https://"):
            raise ValueError("Insecure release redirect")
        data = response.read(LIMIT + 1)
        if len(data) > LIMIT:
            raise ValueError("Oversize response")
        return data


def latest():
    data = json.loads(fetch("https://api.github.com/repos/" + REPO + "/releases/latest"))
    tag = data["tag_name"]
    if data["draft"] or data["prerelease"] or not tag.startswith("v"):
        raise ValueError("Expected a published stable release")
    version_key(tag[1:])
    asset = next((a for a in data["assets"] if a["name"] == "sjobs.pyz"), None)
    if not asset or not re.fullmatch(r"sha256:[0-9a-f]{64}", asset.get("digest") or ""):
        raise ValueError("No release with a verified asset digest available")
    return tag[1:], asset["digest"][7:]


def place(payload, version, digest, current=None):
    """Stage on the destination filesystem. Leave the active binary intact on failure."""
    if len(payload) > LIMIT or hashlib.sha256(payload).hexdigest() != digest:
        raise ValueError("Release checksum mismatch")
    TARGET.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=TARGET.parent) as tmp:
        stage = Path(tmp) / "sjobs"
        stage.write_bytes(payload)
        if metadata(stage)["version"] != version:
            raise ValueError("Version mismatch")
        stage.chmod(0o755)
        result = subprocess.run(
            [sys.executable, "-I", str(stage), "--version"], capture_output=True, check=False, timeout=10
        )
        if result.returncode or result.stdout.strip() != version.encode():
            raise ValueError("Release self-test failed")
        if current is None:
            os.link(stage, TARGET)
        else:
            if TARGET.is_symlink() or TARGET.read_bytes() != current:
                raise ValueError("Installation changed. Recheck before updating")
            os.replace(stage, TARGET)


def manage(command, args, info):
    parser = argparse.ArgumentParser(prog="sjobs " + command)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    if command == "update":
        parser.add_argument("--check", action="store_true", help="Report availability without installing")
        parser.add_argument("--file", type=Path, help="Apply a local release with --sha256")
        parser.add_argument("--sha256")
    a = parser.parse_args(args)
    ver = info["version"]
    if a.dry_run and command == "install":
        print(json.dumps({"install": str(TARGET), "version": ver, "applied": False}))
        return 0
    if a.dry_run:
        a.check = True
    brew = APP.with_name("HOME_BREW").is_file()
    if command == "install":
        if brew:
            raise ValueError("Use Homebrew to manage this installation")
        payload = APP.read_bytes()
        if TARGET.is_symlink() or (TARGET.exists() and TARGET.read_bytes() != payload):
            raise ValueError(
                "Existing installation or file at " + str(TARGET) + ". Use sjobs update for upgrades."
            )
        if not TARGET.exists():
            place(payload, ver, hashlib.sha256(payload).hexdigest())
        result = {"installed": ver, "path": str(TARGET)}
        if str(TARGET.parent) not in os.get_exec_path() and not a.json:
            print('Add to your shell profile: export PATH="$HOME/.local/bin:$PATH"', file=sys.stderr)
    elif brew:
        if a.file or a.sha256:
            raise ValueError("Homebrew owns this installation")
        if a.json and not a.check:
            raise ValueError("Use --check with --json for Homebrew")
        exe = str(APP.parent.parent.parent.parent.parent / "bin/brew")
        if not Path(exe).is_file():
            exe = shutil.which("brew") or ""
        if not exe:
            raise ValueError("Homebrew unavailable")
        formula = (APP.parent / "HOME_BREW").read_text().strip()
        if formula not in {"pu-shd/tap/sjobs", "local/sjobs-preview/sjobs"}:
            raise ValueError("Invalid formula name")
        if not a.check:
            return subprocess.run([exe, "upgrade", formula], check=False).returncode
        query = subprocess.run(
            [exe, "outdated", "--formula", "--json=v2", formula], capture_output=True, check=False
        )
        # A named outdated formula sets exit status 1, even with a valid JSON result.
        try:
            entries = json.loads(query.stdout)["formulae"]
        except (ValueError, TypeError, KeyError) as exc:
            raise Error("Homebrew returned no usable version report.", 1) from exc
        if not isinstance(entries, list) or any(
            not isinstance(entry, dict) or entry.get("name") not in (formula, "sjobs") for entry in entries
        ):
            raise Error("Unexpected formula report from Homebrew.", 1)
        if query.returncode and not (query.returncode == 1 and entries):
            query.check_returncode()
        result = {"current": ver, "manager": "brew", "available": bool(entries)}
    else:
        if (a.file is None) != (a.sha256 is None):
            parser.error("--file and --sha256 are required together")
        if not a.check and (TARGET.is_symlink() or APP != TARGET.resolve()):
            raise ValueError("Use install first, or update with the original package manager")
        if a.file:
            if a.file.stat().st_size > LIMIT:
                raise ValueError("Oversize release")
            payload = a.file.read_bytes()
            digest = a.sha256
            if hashlib.sha256(payload).hexdigest() != digest:
                raise ValueError("Release checksum mismatch")
            new = metadata(a.file)["version"]
        else:
            new, digest = latest()
        available = version_key(new) > version_key(ver)
        result = {"current": ver, "latest": new, "available": available}
        if available and not a.check:
            current = APP.read_bytes()
            if not a.file:
                payload = fetch(f"https://github.com/{REPO}/releases/download/v{new}/sjobs.pyz")
            place(payload, new, digest, current)
            result = {"previous": ver, "installed": new}
    print(json.dumps(result) if a.json else "  ".join(f"{k}={v}" for k, v in result.items()))
    return 0


def entry(args):
    if not APP.is_file() or not zipfile.is_zipfile(APP):
        if "--help" in args or "-h" in args:
            return manage(args[0], args[1:], {})
        raise Error("Install or update the packaged sjobs.pyz. Source checkouts use Git.")
    try:
        return manage(args[0], args[1:], metadata(APP))
    except (OSError, subprocess.SubprocessError) as exc:
        raise Error("Update unavailable. Check network, manager and file permissions.", 1) from exc
    except (ValueError, zipfile.BadZipFile, KeyError) as exc:
        raise Error(
            "Unverified release or incompatible installation. Verify the archive and existing destination.", 1
        ) from exc
