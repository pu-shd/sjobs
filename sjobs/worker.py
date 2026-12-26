"""Standard-library receiver for Linux and macOS. Commands always use argv lists."""

from __future__ import annotations

import base64
import fcntl
import getpass
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

TOOLS = (
    "sbatch",
    "squeue",
    "sacct",
    "sinfo",
    "scontrol",
    "srun",
    "scancel",
    "sprio",
    "sshare",
    "sacctmgr",
    "sstat",
    "seff",
    "jobstats",
    "checkquota",
    "qos",
    "rsync",
    "nvidia-smi",
    "apptainer",
    "docker",
    "podman",
    "kiri",
)
ACTIVE = ("STARTING", "RUNNING", "CANCELLING")
FIELDS = (
    "job_id",
    "state",
    "reason",
    "elapsed",
    "time_limit",
    "partition",
    "account",
    "nodes",
    "cpus",
    "user",
)
ACCOUNTING = (
    "job_id",
    "state",
    "exit_code",
    "elapsed_seconds",
    "limit_minutes",
    "cpus",
    "memory",
    "total_cpu",
    "max_rss",
    "nodes",
    "user",
)


class Refusal(Exception):
    pass


def check(value, message):
    if not value:
        raise Refusal(message)


def execute(args, stdin=None, required=True, timeout=25):
    try:
        p = subprocess.run(
            args,
            input=stdin if stdin is not None else "",
            text=True,
            errors="replace",
            capture_output=True,
            timeout=timeout,
            check=False,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired):
        if required:
            raise Refusal(f"{args[0]} unavailable or timed out. Verify state before retrying.") from None
        return None
    if p.returncode:
        if required:
            # Avoid echoing private scheduler diagnostics, scripts or paths.
            reason = next(
                (
                    label
                    for token, label in (
                        ("account", "check account eligibility"),
                        ("qos", "check QoS"),
                        ("partition", "check partition"),
                        ("time limit", "check time limit"),
                        ("memory", "check memory request"),
                        ("invalid job", "unknown job ID"),
                        ("permission", "permission denied"),
                        ("association", "check account association"),
                        ("node configuration", "request does not fit available hardware"),
                    )
                    if token in p.stderr.lower()
                ),
                "verify target configuration and permissions",
            )
            raise Refusal(f"{args[0]} rejected request ({p.returncode}): {reason}")
        return None
    return p.stdout.strip()


def rows(text, fields):
    return [
        dict(zip(fields, line.split("|")))
        for line in (text or "").splitlines()
        if line and len(line.split("|")) >= len(fields)
    ]


def measure():
    if Path("/proc/meminfo").exists():
        mem = dict(re.findall(r"^(MemTotal|MemAvailable):\s+(\d+)", Path("/proc/meminfo").read_text(), re.M))
        total = int(mem["MemTotal"]) // 1024
        available = int(mem["MemAvailable"]) // 1024
        group = Path("/sys/fs/cgroup")
        if (group / "memory.max").is_file():
            limit = (group / "memory.max").read_text().strip()
            if limit.isdigit():
                total = min(total, int(limit) // 1048576)
                available = max(
                    0, min(available, total - int((group / "memory.current").read_text()) // 1048576)
                )
        return total, available
    if sys.platform == "darwin":
        return int(execute(["sysctl", "-n", "hw.memsize"])) // 1048576, None
    return None, None


def cores():
    if hasattr(os, "sched_getaffinity"):
        return sorted(os.sched_getaffinity(0))
    return list(range(os.cpu_count() or 1))


def gpu_info():
    raw = execute(
        [
            "nvidia-smi",
            "--query-gpu=index,name,memory.total,memory.used,utilization.gpu",
            "--format=csv,noheader,nounits",
        ],
        required=False,
        timeout=8,
    )
    if raw is None:
        return None
    cards = []
    for line in raw.splitlines():
        parts = [v.strip() for v in line.split(",")]
        if len(parts) == 5:
            cards.append(dict(zip(["id", "name", "memory_mib", "used_mib", "utilization_pct"], parts)))
    return cards


def inventory(data):
    tools = [tool for tool in TOOLS if shutil.which(tool)]
    total, free = measure()
    root = Path(data["root"])
    result = {
        "hostname": socket.gethostname(),
        "free_disk_mib": shutil.disk_usage(root).free // 1048576 if root.is_dir() else None,
        "platform": sys.platform,
        "cpu_affinity_supported": hasattr(os, "sched_setaffinity"),
        "python": sys.version.split()[0],
        "tools": tools,
        "workdir_exists": Path(data["root"]).is_dir(),
        "hardware": {
            "cpus": len(cores()),
            "load_1m": round(os.getloadavg()[0], 2),
            "memory_mib": total,
            "available_mib": free,
            "gpus": gpu_info(),
        },
    }
    if data["action"] == "discover" and "slurm" in data["modes"]:
        partitions = execute(["sinfo", "-h", "-o", "%P|%a|%l|%C|%G|%m"], required=False)
        assoc = execute(
            [
                "sacctmgr",
                "-nP",
                "show",
                "assoc",
                "where",
                "user=" + getpass.getuser(),
                "format=Cluster,Account,Partition,QOS,DefaultQOS,MaxJobs,MaxSubmitJobs",
            ],
            required=False,
        )
        qos = execute(
            ["sacctmgr", "-nP", "show", "qos", "format=Name,MaxWall,MaxJobsPU,MaxSubmitPU,MaxTRESPU"],
            required=False,
        )
        result["slurm"] = {
            "partitions": rows(
                partitions,
                [
                    "partition",
                    "availability",
                    "max_time",
                    "cpus_alloc_idle_other_total",
                    "gres",
                    "memory_mib",
                ],
            ),
            "associations": rows(
                assoc, ["cluster", "account", "partition", "qos", "default_qos", "max_jobs", "max_submitted"]
            ),
            "qos": rows(
                qos,
                ["name", "max_time", "max_jobs_per_user", "max_submit_per_user", "max_resources_per_user"],
            ),
            "nodes": nodes() if data.get("nodes") else None,
        }
    return result


def nodes():
    raw = execute(
        ["sinfo", "-N", "-h", "-O", "NodeHost:80,Partition:32,Gres:160,GresUsed:160,StateCompact:16"],
        required=False,
    )
    items = []
    for line in (raw or "").splitlines():
        if len(line) < 432:
            continue
        total, used = line[112:272].strip(), line[272:432].strip()

        def count(text):
            return sum(int(n) for n in re.findall(r"gpu:(?:[^:,()]+:)?(\d+)(?=[,(]|$)", text))

        free = None
        if used and count(total) and (count(used) or used in ("(null)", "N/A", "none") or "gpu:" in used):
            free = max(0, count(total) - count(used))
        items.append(
            {
                "node": line[:80].strip(),
                "partition": line[80:112].strip(),
                "state": line[432:].strip(),
                "gres": total,
                "used": used,
                "unallocated_gpus": free,
            }
        )
    return items


def safe_dir(root, part, create=False):
    path = root / part
    check(not path.is_symlink(), "Symlink in managed directory")
    if create:
        path.mkdir(mode=0o700, exist_ok=True)
    return path


def manage_directory(root, data):
    token = data["token"]
    if not root.exists() and not data["prepare"]:
        return {"exists": False, "results": False}
    if data["prepare"]:
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
    private = safe_dir(root, ".sjobs")
    marker = private / "owner"
    if not marker.exists():
        check(not any(root.iterdir()), "Sync requires an empty or previously paired workdir")
        if data["prepare"]:
            private.mkdir(mode=0o700)
            with marker.open("x") as f:
                f.write(token)
    else:
        check(
            not marker.is_symlink() and marker.read_text() == token,
            "Different project already owns the destination",
        )
    return {"exists": True, "results": safe_dir(root, "results").is_dir()}


if __name__ != "__main__":
    from .runtime import verify_inputs


def validate_image(spec, root):
    if spec["mode"] == "direct":
        try:
            verify_inputs(spec, root)
        except (OSError, ValueError) as exc:
            raise Refusal("Input or image digest mismatch, or file unavailable") from exc
    if spec["runtime"] == "apptainer":
        image = Path(spec["image"])
        check(image.is_absolute() and image.is_file(), "Choose a staged absolute SIF file path")
    elif spec["runtime"] != "native":
        engine = "docker" if spec["runtime"] == "kiri" else spec["runtime"]
        check(shutil.which(engine), "Container runtime unavailable")
        if spec["runtime"] == "kiri":
            check(
                execute(["docker", "context", "show"]) == "kiri", "Select the kiri Docker context explicitly"
            )


def direct_states(root):
    base = safe_dir(root, "results")
    found = []
    if base.is_dir():
        for path in sorted(base.glob("d-*/state.json")):
            if (
                path.parent.is_symlink()
                or path.is_symlink()
                or not re.fullmatch("d-[a-f0-9]{16}", path.parent.name)
            ):
                continue
            item = json.loads(path.read_text())
            if item.get("hostname") != socket.gethostname():
                continue
            check(item["job_id"] == path.parent.name, "Job metadata mismatch")
            if item["state"] in ACTIVE and time.time() - item["heartbeat"] > 45:
                item.update(
                    state="UNKNOWN", reason="Monitor heartbeat missing. Check the host before retrying"
                )
            found.append(item)
    return found


def direct(root, spec, monitor):
    check(root.is_dir(), "Create or sync the workdir before running")
    private = safe_dir(root, ".sjobs", True)
    check(not (private / "launch.lock").is_symlink(), "Invalid lock")
    with (private / "launch.lock").open("a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        running = [x for x in direct_states(root) if x["state"] in (*ACTIVE, "UNKNOWN")]
        held = {i for x in running for i in x["cores"]}
        idle = [i for i in cores() if i not in held]
        check(len(idle) >= spec["cpus"], "Not enough unreserved CPUs in this workspace")
        if not hasattr(os, "sched_setaffinity") and spec["runtime"] == "native":
            check(not spec["surplus"], "Surplus requires Linux affinity and memory accounting")
        _, free = measure()
        if free is not None:
            check(free >= spec["memory_mib"], "Insufficient available memory")
        lease = {"cores": idle[: spec["cpus"]], "gpu_ids": spec["gpu_ids"]}
        if spec["gpus"]:
            cards = gpu_info()
            check(cards is not None, "GPU availability unknown")
            busy = {i for x in running for i in x["gpu_ids"]}
            for device in spec["gpu_ids"]:
                card = next((g for g in cards if g["id"] == device), None)
                check(
                    device not in busy
                    and card
                    and card["utilization_pct"] == "0"
                    and card["used_mib"].isdigit()
                    and int(card["used_mib"]) < 256,
                    "GPU is busy, unavailable or reserved",
                )
        if spec["surplus"]:
            check(
                Path("/proc/meminfo").is_file() and not (private / "reclaim").exists(),
                "Surplus suspended or unsupported",
            )
            reserve = spec["reserve_mib"]
            threshold = len(cores()) - spec["reserve_cpus"]
            check(
                threshold >= spec["cpus"]
                and os.getloadavg()[0] + spec["cpus"] <= threshold
                and free is not None
                and free >= reserve + spec["memory_mib"],
                "Owner reserve or load threshold prevents surplus work",
            )
            lease.update(reserve_mib=reserve, max_load=threshold)
        jid = "d-" + secrets.token_hex(8)
        output = safe_dir(root, "results", True) / jid
        output.mkdir(mode=0o700)
        if spec["runtime"] in ("docker", "podman", "kiri"):
            lease["container"] = "sjobs-" + jid
        state = {
            "job_id": jid,
            "hostname": socket.gethostname(),
            "state": "STARTING",
            "enforcement": (
                "container limits"
                if spec["runtime"] in ("docker", "podman", "kiri")
                else "affinity and per-process virtual memory"
                if sys.platform.startswith("linux")
                else "advisory CPU and memory"
            ),
            "heartbeat": int(time.time()),
            "cores": lease["cores"],
            "gpu_ids": lease["gpu_ids"],
            "surplus": spec["surplus"],
            "runtime": spec["runtime"],
            "memory_mib": spec["memory_mib"],
            "minutes": spec["minutes"],
        }
        (output / "state.json").write_text(json.dumps(state))
        task = {
            "root": str(root),
            "folder": str(output),
            "spec": spec,
            "state": state,
            "lease": lease,
        }
        child = subprocess.Popen(
            [sys.executable, "-I", "-c", monitor],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            close_fds=True,
        )
        assert child.stdin
        child.stdin.write(json.dumps(task).encode())
        child.stdin.close()
        return state


def submit(root, data):
    spec = data["spec"]
    check(root.is_dir(), "Create or sync the remote workdir first")
    args = [
        "sbatch",
        "--parsable",
        "--job-name=" + spec["name"],
        "--nodes=1",
        "--ntasks=1",
        "--cpus-per-task=" + str(spec["cpus"]),
        "--mem=" + str(spec["memory_mib"]) + "M",
        "--time=" + str(spec["minutes"]),
    ]
    for key in ("account", "partition", "array", "qos", "dependency", "constraint"):
        if spec.get(key):
            args.append("--" + key + "=" + spec[key])
    if spec["gpus"]:
        gpu = "gpu:" + ((spec["gpu_type"] + ":") if spec.get("gpu_type") else "") + str(spec["gpus"])
        args.append("--gres=" + gpu)
    path = "results/" + ("%A_%a" if spec.get("array") else "%j")
    args.extend(["--output=" + path + ".out", "--error=" + path + ".err"])
    # Only trusted source and base64 text are present in the shell script.
    encoded = base64.b64encode(json.dumps(spec).encode()).decode()
    script = (
        "#!/bin/sh\nexec python3 -I - <<'SJOBS_END'\n"
        + data["batch_code"]
        + "\nimport base64,json\nbatch(json.loads(base64.b64decode('"
        + encoded
        + "')))\nSJOBS_END\n"
    )
    os.chdir(root)
    execute([*args, "--test-only"], script)
    if not data["apply"]:
        return {"validated": True, "flags": args, "submitted": False}
    safe_dir(root, "results", True)
    response = execute(args, script).split(";")[0]
    check(re.fullmatch(r"\d+", response), "Submission returned no ID. Inspect your queue before retrying")
    return {"validated": True, "submitted": True, "job_id": response, "state": "SUBMITTED"}


def queue(job):
    user = getpass.getuser()
    cmd = ["squeue", "--me", "-h", "-o", "%i|%T|%r|%M|%l|%P|%a|%N|%C|%u"]
    if job:
        cmd += ["-j", job]
    output = execute(cmd, required=not job)
    return [
        {k: v for k, v in row.items() if k != "user"}
        for row in rows(output, FIELDS)
        if row["user"] == user and (not job or row["job_id"] == job or row["job_id"].startswith(job + "_"))
    ]


def history(job, steps=False):
    user = getpass.getuser()
    data = execute(
        [
            "sacct",
            *([] if steps else ["-X"]),
            "-nP",
            "-j",
            job,
            "-u",
            user,
            "-o",
            "JobID,State,ExitCode,ElapsedRaw,TimelimitRaw,AllocCPUS,ReqMem,TotalCPU,MaxRSS,NodeList,User",
        ],
        required=False,
    )
    result = []
    for item in rows(data, ACCOUNTING):
        if item.pop("user") not in ("", user):
            continue
        if item["job_id"].split(".")[0] == job or item["job_id"].startswith(job + "_"):
            result.append(item)
    return result


def slurm(root, data):
    action = data["action"]
    job = data.get("id")
    if action == "usage":
        user = getpass.getuser()
        raw = execute(
            [
                "sshare",
                "-nP",
                "-U",
                "-u",
                user,
                "-o",
                "Account,RawShares,NormShares,RawUsage,EffectvUsage,FairShare,User",
            ],
            required=False,
        )
        fields = [
            "account",
            "raw_shares",
            "normalized_shares",
            "raw_usage",
            "effective_usage",
            "fairshare",
            "user",
        ]
        associations = []
        for row in rows(raw, fields):
            if row.pop("user").strip() == user:
                row["account"] = row["account"].strip()
                associations.append(row)
        return {"available": raw is not None, "associations": associations}
    if action == "stats":
        report = history(job, True)
        check(report, "Accounting unavailable or job unknown")
        return {"accounting": report}
    if action == "cancel":
        # Slurm enforces ownership. Limit cancellation explicitly to the calling user.
        execute(["scancel", "--user", getpass.getuser(), job])
        return {"job_id": job, "state": "CANCEL_REQUESTED"}
    if action == "resize":
        current = queue(job)
        check(len(current) == 1 and current[0]["state"] == "PENDING", "Resize requires one pending job")
        fields = [f"{k}={v}" for k, v in data["updates"].items()]
        execute(["scontrol", "update", "JobId=" + job, *fields])
        return {"job_id": job, "updated": fields}
    if action == "exec":
        current = queue(job)
        check(len(current) == 1 and current[0]["state"] == "RUNNING", "A running allocation is required")
        os.chdir(root)
        cmd = [
            "srun",
            "--jobid=" + job,
            "--overlap",
            "--ntasks=1",
            "--cpus-per-task=" + current[0]["cpus"],
            "--",
            *data["argv"],
        ]
        result = execute(cmd, timeout=data["step_timeout"])
        return {"job_id": job, "output": result[-65536:]}
    found = queue(job)
    if job and not found:
        found = history(job)
        check(found, "Job absent from queue and accounting")
    result = {"jobs": found}
    if action in ("priority", "explain") and any(j["state"] == "PENDING" for j in found):
        factors = execute(["sprio", "-h", "-j", job, "-o", "%i|%Y|%A|%F|%J|%P|%Q"], required=False)
        result["weighted_priority"] = (
            rows(factors, ["job_id", "priority", "age", "fairshare", "size", "partition", "qos"])
            if factors
            else None
        )
        if action == "explain":
            assoc = slurm(root, {"action": "usage"})
            accts = {row.get("account") for row in found}
            result["fairshare"] = [
                row for row in assoc["associations"] if row["account"].strip() in accts
            ] or None
    return result


def logs(root, job, err, lines):
    base = safe_dir(root, "results")
    if job.startswith("d-"):
        path = safe_dir(base, job) / ("stderr" if err else "stdout")
    else:
        path = base / (job + (".err" if err else ".out"))
    check(not path.is_symlink(), "Refusing symlink log")
    check(path.is_file(), "No managed log yet. For an array specify JOB_TASK")
    with path.open("rb") as f:
        f.seek(max(0, path.stat().st_size - 131072))
        value = f.read(131072).decode(errors="replace")
    return {"job_id": job, "text": "\n".join(value.splitlines()[-lines:])}


def route(data):
    os.umask(0o077)
    action = data["action"]
    root = Path(data["root"])
    if data.get("identity"):
        check(
            socket.gethostname().lower() == data["identity"].lower(),
            "Connected host differs from approved identity",
        )
    check(root.is_absolute() and root != Path("/") and not root.is_symlink(), "Invalid working directory")
    if action in ("discover", "doctor"):
        return inventory(data)
    if action == "sync":
        return manage_directory(root, data)
    if action == "reclaim":
        marker = safe_dir(root, ".sjobs", True) / "reclaim"
        check(not marker.is_symlink(), "Invalid marker")
        if data["resume"]:
            marker.unlink(missing_ok=True)
        else:
            marker.touch()
        return {"surplus_suspended": not data["resume"]}
    if action == "run":
        spec = data["spec"]
        if spec["runtime"] != "native":
            check(
                root.resolve() != Path.home().resolve() and not (root / ".ssh").exists(),
                "Choose a dedicated project for container mounts",
            )
        validate_image(spec, root)
        if spec["mode"] == "slurm":
            return submit(root, data)
        if not data["apply"]:
            return {"validated": True, "submitted": False}
        return direct(root, spec, data["monitor"])
    job = data.get("id")
    if job:
        check(re.fullmatch(r"(?:d-[a-f0-9]{16}|[1-9]\d{0,15}(?:_\d{1,10})?)", job), "Invalid job")
    if action == "logs":
        return logs(root, job, data["err"], data["lines"])
    if (job and not job.startswith("d-")) or action == "usage":
        return slurm(root, data)
    states = direct_states(root) if "direct" in data["modes"] else []
    if not job:
        if "slurm" in data["modes"]:
            states.extend(queue(None))
        return {"jobs": states}
    item = next((s for s in states if s["job_id"] == job), None)
    check(item, "Unknown direct job in this workdir")
    assert item is not None
    if action == "cancel":
        check(item["state"] in ACTIVE, "Monitor is no longer active")
        marker = root / "results" / job / "cancel"
        check(not marker.is_symlink(), "Invalid marker")
        marker.touch()
        return {"job_id": job, "state": "CANCEL_REQUESTED"}
    check(action in ("status", "explain", "stats", "watch"), "Requires a Slurm job")
    return {"jobs": [item]}


def dispatch(data):
    try:
        result = route(data)
    except Refusal as exc:
        result = {"error": str(exc), "code": 4}
    except Exception:
        result = {"error": "Target operation failed. Check workdir permissions, runtime and job state."}
    print(json.dumps(result))
