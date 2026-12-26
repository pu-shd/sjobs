"""Scheduling choices, policy checks and portable diagnostics."""

from __future__ import annotations

import hashlib
import json
import re
import time
from importlib.resources import files
from pathlib import Path

from . import insights, policy
from .config import Error, directory, job_id, lock, memory, minutes, name, read, require, write
from .transport import call

REASONS = {
    "Priority": "Other eligible jobs have higher priority. Inspect weighted factors before drawing conclusions.",
    "Resources": "The scheduler cannot currently fit the request. Check CPU, memory and GPU availability.",
    "Dependency": "Waiting on an earlier job. Check its state and dependency condition.",
    "DependencyNeverSatisfied": "An upstream job did not meet the dependency condition. Review its exit code.",
    "JobArrayTaskLimit": "The array has reached its concurrency limit.",
    "QOSMaxJobsPerUserLimit": "The account or user is at a scheduler job limit. Check running jobs and QoS.",
    "QOSMaxGRESPerUser": "Check the GPU or other per-user resource cap for this QoS.",
    "ReqNodeNotAvail": "A requested node may be reserved, drained or unavailable.",
    "JobHeldUser": "Held by the submitter. Review the hold before releasing it.",
    "JobHeldAdmin": "Held by an administrator. Contact support.",
    "None": "No scheduling reason is available yet.",
}


def select(t, mode):
    if mode:
        require(mode in t["modes"], "Execution mode is not authorized on this target")
        return mode
    require(len(t["modes"]) == 1, "This host supports multiple modes. Specify --mode slurm or --mode direct")
    return t["modes"][0]


def safe_args(args):
    require(args and args[0] and not args[0].startswith("-"), "Provide a command after --")
    require(
        sum(len(x) for x in args) < 32768 and all("\0" not in x for x in args), "Invalid command arguments"
    )
    require(
        not any(re.match(r"(?i)^(-{1,2})?(token|api[-_]?key|passwd|password|secret)(=|$)", x) for x in args),
        "Use a protected target-side credential provider instead of a command argument",
    )
    return args


def specification(t, a, argv):
    mode = select(t, a.mode)
    pins = {}
    for entry in a.pin:
        path, _, value = entry.partition("=")
        require(
            re.fullmatch("[A-Za-z0-9_./-]+", path)
            and not path.startswith("/")
            and ".." not in Path(path).parts
            and re.fullmatch("[0-9a-f]{64}", value)
            and path not in pins,
            "Use --pin RELATIVE_PATH=SHA256",
        )
        pins[path] = value
    if getattr(a, "recipe", None):
        for arg in argv:
            if arg.endswith((".py", ".sh", ".R", ".jl")):
                require(arg in pins, "Pin the workload script with --pin FILE=SHA256 before using a recipe")
    need = minutes(a.time)
    mem = memory(a.mem)
    cpus = a.cpus
    gpus = a.gpus
    require(
        1 <= cpus <= 1_000_000 and 0 <= gpus <= 1024 and mem <= 2**31 - 1, "Invalid CPU, GPU or memory count"
    )
    require(not a.serial or cpus == 1, "Serial tasks use one CPU")
    require(
        not a.surplus or (a.reserve_cpus >= 1 and a.reserve_mib >= 256),
        "Reserve at least one owner CPU and 256 MiB",
    )
    for key in ("account", "partition", "qos", "constraint", "gpu_type"):
        if getattr(a, key, None):
            name(getattr(a, key), key)
    if a.gpu_type:
        require(gpus, "--gpu-type requires --gpus")
    count = concurrent = 1
    if a.array:
        m = re.fullmatch(r"(\d{1,8})-(\d{1,8})(?:%([1-9]\d{0,7}))?", a.array)
        require(m, "Use an array range such as 0-19%4")
        assert m
        count = int(m[2]) - int(m[1]) + 1
        concurrent = int(m[3] or count)
        require(1 <= concurrent <= count, "Invalid array range or concurrency")
    if a.dependency:
        require(
            re.fullmatch(r"(afterok|afterany|afternotok):\d{1,15}(:\d{1,15})*", a.dependency),
            "Invalid dependency",
        )
    ids = a.gpu_ids.split(",") if a.gpu_ids else []
    if mode == "direct":
        require(
            not any([a.partition, a.account, a.array, a.qos, a.constraint, a.dependency, a.gpu_type]),
            "Slurm flags cannot be used for a direct run",
        )
        require(
            len(set(ids)) == len(ids) == gpus and all(re.fullmatch(r"\d{1,4}", d) for d in ids),
            "Select each direct GPU explicitly using --gpus and --gpu-ids",
        )
    else:
        require(not ids and not a.surplus, "GPU indices and surplus work are direct-only")
    if a.runtime != "native" and t["host"] == "local":
        require(
            Path(t["workdir"]).resolve() != Path.home().resolve(), "Never mount the entire home directory"
        )
    if a.runtime == "native":
        require(
            not (a.image or a.sha256 or a.network),
            "Native processes inherit host network access. Container flags require --runtime",
        )
    elif a.runtime == "apptainer":
        require(
            a.image
            and re.fullmatch(r"/[A-Za-z0-9._/-]+\.sif", a.image)
            and re.fullmatch("[a-f0-9]{64}", a.sha256 or ""),
            "Provide --image /absolute/file.sif and --sha256 HEX",
        )
        require(
            a.network,
            "Acknowledge site network policy with --network. Apptainer isolation is site dependent.",
        )
    else:
        require(mode == "direct" and not gpus, "Docker-compatible engines require a direct CPU target")
        require(
            a.image and re.fullmatch(r"[a-z0-9][a-z0-9./:_-]*@sha256:[0-9a-f]{64}", a.image),
            "Pin the OCI image by digest",
        )
        require(not a.sha256, "Use the digest in the OCI image reference")
    return {
        "name": name(a.job_name),
        "mode": mode,
        "cpus": cpus,
        "memory_mib": mem,
        "minutes": need,
        "array": a.array,
        "array_tasks": count,
        "concurrent": concurrent,
        "account": a.account or (t.get("account") if mode == "slurm" else None),
        "partition": a.partition or (t.get("partition") if mode == "slurm" else None),
        "qos": a.qos,
        "dependency": a.dependency,
        "constraint": a.constraint,
        "gpus": gpus,
        "gpu_type": a.gpu_type,
        "gpu_ids": ids,
        "runtime": a.runtime,
        "image": a.image,
        "sha256": a.sha256,
        "pins": pins,
        "network": a.network or a.runtime == "native",
        "surplus": a.surplus,
        "reserve_cpus": a.reserve_cpus,
        "reserve_mib": a.reserve_mib,
        "argv": argv,
    }


def fingerprint(t, spec, decision):
    raw = json.dumps([t, spec, decision], sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()


def authorize(t, spec, decision, recipe):
    require(t["profile"] == "autonomous", "Configure an autonomous target to approve a recipe")
    digest = fingerprint(t, spec, decision)
    write(directory() / "recipes" / t["name"] / (name(recipe) + ".json"), {"digest": digest})
    return {"approved": recipe, "fingerprint": digest}


def receipts(t, entry=None):
    path = directory() / "receipts" / (name(t["name"]) + ".json")
    with lock():
        entries = read(path, [])
        if entry:
            entries = [entry, *entries[:199]]
            write(path, entries)
        return entries


def plan(t, a, argv):
    if a.cmd == "alloc":
        require(
            not argv and not a.array and a.runtime == "native",
            "Use a native Slurm allocation without a command or array",
        )
        a.mode = "slurm"
        a.job_name = "interactive"
        argv = ["sleep", "infinity"]
    if a.cmd in ("run", "submit", "authorize", "alloc"):
        safe_args(argv)
    spec = specification(t, a, argv)
    decision = policy.evaluate(t, spec, "interactive" if a.cmd == "alloc" else "run")
    preview = {
        **decision,
        "request": {k: v for k, v in spec.items() if k != "argv" and v is not None},
        "executable": argv[0] if argv else None,
        "applied": False,
    }
    if a.cmd in ("recommend", "policy"):
        advice = []
        if spec["array_tasks"] > 1 and spec["concurrent"] == spec["array_tasks"]:
            advice.append("Consider a %N concurrency cap to limit simultaneous tasks.")
        if spec["cpus"] > 1:
            advice.append(
                "Confirm your code uses multiple threads or processes. A serial task needs one core."
            )
        if spec["gpus"]:
            advice.append("Confirm GPU utilization early in the run and release unused resources.")
        if getattr(a, "live", False) and not a.dry_run:
            snapshot = call(t, "discover", modes=[spec["mode"]], timeout=105)
            preview["inventory"] = insights.compare(spec, snapshot)
        preview["advice"] = advice
        return preview
    if decision["decision"] != "allow":
        return preview
    if a.cmd == "authorize":
        if a.dry_run:
            return preview
        require(a.yes and not a.dry_run, "Review the exact command and re-run authorize with --yes")
        return authorize(t, spec, decision, a.recipe)
    apply = a.yes
    if a.recipe:
        record = read(directory() / "recipes" / t["name"] / (name(a.recipe) + ".json"), {})
        require(
            t["profile"] == "autonomous" and record.get("digest") == fingerprint(t, spec, decision),
            "Request or policy differs from approved recipe",
        )
        apply = True
    if a.dry_run:
        return preview
    if not apply and spec["mode"] == "direct":
        return {**preview, "next": "Review and add --yes to run"}
    pkg = files("sjobs")
    batch_code = pkg.joinpath("runtime.py").read_text()
    result = call(
        t,
        "run",
        spec=spec,
        apply=apply,
        monitor=batch_code + "\n" + pkg.joinpath("supervisor.py").read_text(),
        batch_code=batch_code,
        timeout=600 if spec["runtime"] == "apptainer" else 75,
    )
    if not apply:
        return {**preview, **result, "next": "Validation passed. Add --yes to submit"}
    if result.get("job_id"):
        receipt = {
            k: spec[k]
            for k in ("mode", "cpus", "memory_mib", "minutes", "gpus", "array_tasks", "runtime", "surplus")
        }
        receipt.update(job_id=result["job_id"], submitted_at=int(time.time()))
        try:
            receipts(t, receipt)
        except (Error, OSError, TypeError):
            result["warning"] = "Submission succeeded, local receipt unavailable. Keep the job ID."
    return {"target": t["name"], "mode": spec["mode"], **result}


def state(t, action, job=None, **kwargs):
    if job:
        mode = "direct" if job_id(job).startswith("d-") else "slurm"
        require(mode in t["modes"], "Job ID does not match the target modes")
    if action in ("priority", "usage", "resize", "exec"):
        require("slurm" in t["modes"] and not (job or "").startswith("d-"), "Requires a Slurm target")
    if action == "exec":
        kwargs["step_timeout"] = kwargs["timeout"]
        kwargs["timeout"] += 30
    result = call(t, action, id=job, modes=t["modes"], **kwargs)
    result["target"] = t["name"]
    if action == "stats":
        return insights.utilization(result)
    if action in ("explain", "status", "priority"):
        for row in result.get("jobs", []):
            if row["state"] == "PENDING":
                reason = row.get("reason", "None").split(",")[0].strip("()")
                row["explanation"] = REASONS.get(reason, "Consult site guidance for this scheduler reason.")
    return result


def watch(t, a):
    wait = max(a.interval, policy.effective(t)["rules"]["min_poll_seconds"])
    require(0 < a.max_minutes <= 525600, "Use a positive watch budget")
    deadline = time.monotonic() + 60 * a.max_minutes
    while True:
        data = state(t, "status", a.job)
        statuses = [r["state"].split()[0].rstrip("+") for r in data["jobs"]]
        if a.until == "running" and all(s == "RUNNING" for s in statuses):
            return data
        if all(
            s
            in {
                "COMPLETED",
                "FAILED",
                "TIMEOUT",
                "CANCELLED",
                "NODE_FAIL",
                "PREEMPTED",
                "OUT_OF_MEMORY",
                "BOOT_FAIL",
                "DEADLINE",
                "UNKNOWN",
            }
            for s in statuses
        ):
            return {**data, "exit": 0 if all(s == "COMPLETED" for s in statuses) else 1}
        if time.monotonic() + wait > deadline:
            return {**data, "exit": 2, "message": "Watch budget reached. Job state unchanged by watcher."}
        time.sleep(wait)
