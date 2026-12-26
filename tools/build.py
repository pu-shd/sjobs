"""Deterministic zip application and a matching Homebrew formula."""

import argparse
import hashlib
import json
import re
import tomllib
import zipfile
from pathlib import Path

root = Path(__file__).resolve().parents[1]
p = argparse.ArgumentParser()
p.add_argument("--out", type=Path, default=root / "build")
p.add_argument(
    "--version", default=tomllib.loads((root / "pyproject.toml").read_text())["project"]["version"]
)
p.add_argument("--local", action="store_true")
a = p.parse_args()
assert re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", a.version)
a.out.mkdir(parents=True, exist_ok=True)
app = a.out.resolve() / "sjobs.pyz"
files = {
    "LICENSE": (root / "LICENSE").read_bytes(),
    "sjobs/SKILL.md": (root / "SKILL.md").read_bytes(),
    "__main__.py": (root / "sjobs/__main__.py").read_bytes(),
    "sjobs.json": json.dumps({"version": a.version, "project": "pu-shd/sjobs"}).encode(),
}
for path in sorted((root / "sjobs").glob("*.py")):
    files["sjobs/" + path.name] = path.read_bytes()
files["sjobs/__init__.py"] = f'__version__ = "{a.version}"\n'.encode()
with app.open("wb") as f:
    f.write(b"#!/usr/bin/env -S python3 -I\n")
    with zipfile.ZipFile(f, "w") as archive:
        for key, data in files.items():
            archive.writestr(zipfile.ZipInfo(key), data, compress_type=zipfile.ZIP_STORED)
app.chmod(0o755)
digest = hashlib.sha256(app.read_bytes()).hexdigest()
(a.out / "sjobs.pyz.sha256").write_text(f"{digest}  sjobs.pyz\n")
url = app.as_uri() if a.local else f"https://github.com/pu-shd/sjobs/releases/download/v{a.version}/sjobs.pyz"
(a.out / "sjobs.rb").write_text(
    (root / "tools/formula.txt")
    .read_text()
    .replace("@SHA@", digest)
    .replace("@URL@", url)
    .replace("@VERSION@", a.version)
)
print(a.version, digest, app)
(a.out / "install.py").write_text(
    (root / "tools/install.py.in").read_text().replace("@URL@", url).replace("@SHA@", digest)
)
