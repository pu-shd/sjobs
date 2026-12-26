"""Optional local helpers, never invoked by a scheduler diagnostic or model."""

from __future__ import annotations

import hashlib
import re
import shutil
import subprocess
import tempfile
from importlib.resources import files
from pathlib import Path

from .config import require

PIN = "python:3.13.18-slim-bookworm@sha256:f0fa218d5b06f9b9235024fa061cde2cb141f726de52134471053d2d9b5324a3"
PROBE = """import json,os,socket
from pathlib import Path
s=dict(line.split(":",1) for line in Path("/proc/self/status").read_text().splitlines() if ":" in line)
checks={
"uid":os.getuid()==65534, "capabilities":int(s["CapEff"],16)==0, "privileges":int(s["NoNewPrivs"])==1,
"seccomp":int(s["Seccomp"])==2, "readonly":bool(os.statvfs("/").f_flag & os.ST_RDONLY),
"loopback_only":{name for _,name in socket.if_nameindex()}=={"lo"},
"no_engine":not Path("/var/run/docker.sock").exists(),"no_ssh":not os.getenv("SSH_AUTH_SOCK"),
"limits":Path("/sys/fs/cgroup/pids.max").read_text().strip()=="64" and Path("/sys/fs/cgroup/memory.max").read_text().strip()=="268435456"}
print(json.dumps(checks))
raise SystemExit(0 if all(checks.values()) else 1)
"""


def options(add):
    p = add("skill", "Print or install the agent skill into your home directory")
    p.add_argument("operation", choices=["show", "install"], nargs="?", default="show")
    p.add_argument("--agent", choices=["codex", "claude", "gemini"], default="codex")
    p = add("sandbox", "Check isolation controls or run a disposable offline container")
    p.add_argument("operation", choices=["inspect", "test", "run"])
    p.add_argument("--engine", choices=["docker", "kiri", "podman"], default="docker")
    p.add_argument("--image", default=PIN)
    p = add("image", "Local image verification, OCI builds and SIF conversion")
    p.add_argument("operation", choices=["verify", "build", "convert"])
    p.add_argument("path", type=Path)
    p.add_argument("--sha256")
    p.add_argument("--tag")
    p.add_argument("--source", help="Digest-pinned OCI repository to convert")
    p.add_argument("--engine", choices=["docker", "podman", "kiri"], default="docker")


def engine(name, apply):
    if name == "kiri":
        if apply:
            context = subprocess.run(
                ["docker", "context", "show"], check=True, capture_output=True, text=True
            )
            require(context.stdout.strip() == "kiri", "Select the local kiri Docker context")
        return "docker"
    return name


def pinned(image):
    require(
        image and re.fullmatch(r"[a-z0-9][a-z0-9._:/-]*@sha256:[a-f0-9]{64}", image),
        "Pin the image by SHA-256 digest",
    )
    return image


def skill(a, apply):
    source = files("sjobs").joinpath("SKILL.md")
    text = (
        source.read_text()
        if source.is_file()
        else Path(__file__).resolve().parents[1].joinpath("SKILL.md").read_text()
    )
    if a.operation == "show":
        return {"text": text}
    target = (
        Path.home()
        / {"codex": ".agents", "claude": ".claude", "gemini": ".gemini"}[a.agent]
        / "skills/sjobs/SKILL.md"
    )
    if apply:
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        require(not target.is_symlink(), "Refusing skill symlink")
        if target.exists():
            current = target.read_text()
            require(
                current == text
                or current.startswith("---\nname: sjobs\n")
                and "github.com/pu-shd/sjobs" in current,
                "Existing third-party skill. Back it up before installing.",
            )
            if current != text:
                backup = target.with_suffix("." + hashlib.sha256(current.encode()).hexdigest()[:12] + ".bak")
                if not backup.exists():
                    with backup.open("x") as dest:
                        dest.write(current)
        with tempfile.NamedTemporaryFile("w", dir=target.parent, delete=False) as tmp:
            tmp.write(text)
        Path(tmp.name).replace(target)
    return {"agent": a.agent, "installed": apply, "path": str(target)}


def handle(a, argv):
    apply = a.yes and not a.dry_run
    if a.cmd == "skill":
        return skill(a, apply)
    if a.cmd == "image":
        p = a.path.resolve()
        if a.operation == "verify":
            require(
                a.sha256 and re.fullmatch("[0-9a-f]{64}", a.sha256), "Supply --sha256 from a trusted source"
            )
            with p.open("rb") as f:
                digest = hashlib.file_digest(f, "sha256").hexdigest()
            require(a.sha256 == digest, "Image digest mismatch", 1)
            return {"verified": True, "sha256": digest}
        if a.operation == "convert":
            require(not p.exists() and p.suffix == ".sif", "Choose a new .sif destination")
            cmd = ["apptainer", "pull", str(p), "docker://" + pinned(a.source)]
        else:
            require(
                p.is_dir() and (p / "Dockerfile").is_file() and (p / ".dockerignore").is_file(),
                "Use a dedicated build directory containing Dockerfile and .dockerignore",
            )
            require(a.tag and re.fullmatch(r"[a-z0-9][a-z0-9./:_-]+", a.tag), "Provide --tag")
            cmd = [engine(a.engine, apply), "build", "--tag", a.tag, str(p)]
    else:
        require(a.operation == "run" or not argv, "Only sandbox run accepts a workload")
        if a.operation == "inspect":
            return {
                "available_commands": [
                    k for k in ("docker", "kiri", "podman", "apptainer") if shutil.which(k)
                ],
                "image": PIN,
                "network": "none",
                "mounts": [],
                "limits": {"cpus": 1, "memory_mib": 256, "pids": 64},
            }
        if a.operation == "test":
            require(a.image == PIN, "The probe uses the bundled image reference")
        else:
            require(argv and not argv[0].startswith("-"), "Provide an executable after --")
        cmd = [
            engine(a.engine, apply),
            "run",
            "--rm",
            "--pull=never",
            "--network=none",
            "--read-only",
            "--user=65534:65534",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges:true",
            "--pids-limit=64",
            "--memory=256m",
            "--cpus=1",
            "--workdir=/tmp",
            "--env",
            "HOME=/tmp",
            "--tmpfs=/tmp:rw,noexec,nosuid,nodev,size=32m,mode=1777",
            pinned(a.image),
        ]
        cmd += ["python3", "-I", "-c", PROBE] if a.operation == "test" else argv
    if not apply:
        return {"plan": cmd, "applied": False}
    result = subprocess.run(cmd, check=False, capture_output=True, text=True, errors="replace", timeout=1800)
    require(
        result.returncode == 0,
        "Container action failed. Check the engine context, staged image and runtime settings.",
        1,
    )
    return {
        "applied": True,
        "text": result.stdout[-65536:] if a.cmd == "sandbox" else "Image operation completed",
    }
