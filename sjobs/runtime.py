"""Shared allocation and direct-job entry points. This file is bundled into each launch."""

import hashlib
import os
from pathlib import Path


def digest_of(path):
    sha = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            sha.update(chunk)
    return sha.hexdigest()


def verify_inputs(spec, root):
    for name, expected in spec.get("pins", {}).items():
        path = root / name
        if not path.is_file() or root.resolve() not in path.resolve().parents or digest_of(path) != expected:
            raise ValueError("Input missing or digest changed")
    if spec["runtime"] == "apptainer" and digest_of(Path(spec["image"])) != spec["sha256"]:
        raise ValueError("SIF digest changed")


def command(spec, root, output, container=None):
    argv = spec["argv"]
    kind = spec["runtime"]
    if kind == "native":
        return argv
    if kind == "apptainer":
        args = [
            "apptainer",
            "exec",
            "--cleanenv",
            "--containall",
            "--no-mount",
            "hostfs,bind-paths,cwd",
            "--bind",
            str(root) + ":/work:ro",
            "--bind",
            str(output) + ":/results:rw",
            "--env",
            "SJOBS_RESULTS=/results",
            "--pwd",
            "/work",
        ]
        if spec["gpus"]:
            args.append("--nv")
            mask = (
                ",".join(spec["gpu_ids"]) if spec["mode"] == "direct" else os.getenv("CUDA_VISIBLE_DEVICES")
            )
            if mask is not None:
                args += ["--env", "CUDA_VISIBLE_DEVICES=" + mask]
        return args + [spec["image"], *argv]
    engine = "docker" if kind == "kiri" else kind
    args = [
        engine,
        "run",
        "--rm",
        "--pull=never",
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--pids-limit=128",
        "--tmpfs=/tmp:rw,nosuid,nodev,size=128m",
        "--user",
        f"{os.getuid()}:{os.getgid()}",
        "--cpus",
        str(spec["cpus"]),
        "--memory",
        str(spec["memory_mib"]) + "m",
        "--workdir",
        "/work",
        "--mount",
        f"type=bind,src={root},dst=/work,readonly",
        "--mount",
        f"type=bind,src={output},dst=/results",
        "--env",
        "SJOBS_RESULTS=/results",
    ]
    if container:
        args += ["--name", container]
    if not spec["network"]:
        args += ["--network=none"]
    return args + [spec["image"], *argv]


def batch(spec):
    """Inside an allocation, construct the workload vector without a shell."""
    root = Path.cwd()
    verify_inputs(spec, root)
    job = os.environ.get("SLURM_ARRAY_JOB_ID", os.environ["SLURM_JOB_ID"])
    if "SLURM_ARRAY_TASK_ID" in os.environ:
        job += "_" + os.environ["SLURM_ARRAY_TASK_ID"]
    output = root / "results" / job
    output.mkdir(mode=0o700, exist_ok=False)
    os.environ["SJOBS_RESULTS"] = str(output)
    for key in list(os.environ):
        if (
            key.startswith(
                (
                    "SJOBS_",
                    "AWS_",
                    "ANTHROPIC_",
                    "OPENAI_",
                    "GEMINI_",
                    "GOOGLE_",
                    "GITHUB_",
                    "SSH_",
                    "APPTAINER_BIND",
                    "APPTAINERENV_",
                )
            )
            and key != "SJOBS_RESULTS"
        ):
            del os.environ[key]
    os.environ["OMP_NUM_THREADS"] = str(spec["cpus"])
    os.environ["OPENBLAS_NUM_THREADS"] = str(spec["cpus"])
    args = command(spec, root, output)
    os.execvp(args[0], args)
