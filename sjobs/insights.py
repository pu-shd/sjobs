"""Advisory calculations. No state changes and no assumed start times."""

from __future__ import annotations

import math
import re


def seconds(value):
    m = re.fullmatch(r"(?:(\d+)-)?(?:(\d+):)?(\d+):(\d+(?:\.\d+)?)", str(value))
    if not m:
        return None
    return int(m[1] or 0) * 86400 + int(m[2] or 0) * 3600 + int(m[3]) * 60 + float(m[4])


def utilization(data):
    advice = []
    for row in data.get("accounting", data.get("jobs", [])):
        if "." in row["job_id"]:
            continue
        if row.get("runtime") in {"docker", "podman", "kiri"}:
            for field in ("cpu_seconds", "max_rss_kib"):
                if field in row:
                    row["engine_client_" + field] = row.pop(field)
            advice.append(
                "The engine client cannot report workload CPU or peak memory. Check the engine's metrics."
            )
        elapsed = str(row.get("elapsed_seconds", ""))
        cpu = str(row.get("cpus", len(row.get("cores", []))))
        used = row.get("cpu_seconds", seconds(row.get("total_cpu")))
        limit = str(row.get("limit_minutes", row.get("minutes", "")))
        if not re.fullmatch(r"\d+(\.\d+)?", elapsed) or not float(elapsed):
            continue
        if used is not None and cpu.isdecimal() and int(cpu):
            pct = round(100 * float(used) / (float(elapsed) * int(cpu)), 1)
            row["cpu_efficiency_pct"] = pct
            if pct < 40 and float(elapsed) >= 60 and int(cpu) > 1:
                advice.append(
                    "Low CPU occupancy. Check for serial work, GPU waits or I/O before changing cores."
                )
        if limit.isdecimal() and int(limit):
            row["time_used_pct"] = round(float(elapsed) * 100 / (int(limit) * 60), 1)
            if row["state"] == "COMPLETED" and row["time_used_pct"] < 50:
                row["candidate_minutes"] = max(1, math.ceil(float(elapsed) * 1.3 / 60))
                advice.append("Compare several representative runs before adopting a shorter time budget.")
        if row.get("gpu_samples", 0) >= 2 and row.get("gpu_peak_pct") == 0:
            advice.append(
                "No device activity in the samples. Check accelerator selection and release unused GPUs."
            )
    data["advice"] = list(dict.fromkeys(advice))
    data["memory_note"] = (
        "Peak RSS can describe a task or child process. It does not establish the aggregate peak."
    )
    return data


def compare(spec, snapshot):
    if spec["mode"] == "direct":
        hw = snapshot["hardware"]
        cautions = []
        if hw["cpus"] < spec["cpus"]:
            cautions.append("CPU request exceeds visible cores")
        if hw["available_mib"] is not None and hw["available_mib"] < spec["memory_mib"]:
            cautions.append("Memory request exceeds currently available memory")
        if spec["gpus"] and hw["gpus"] is None:
            cautions.append("Device availability is unknown")
        if spec["gpus"] and hw["gpus"] is not None and len(hw["gpus"]) < spec["gpus"]:
            cautions.append("GPU request exceeds visible devices")
        return {"hardware": hw, "warnings": cautions}
    options = []
    for row in snapshot["slurm"]["partitions"]:
        part = row["partition"].rstrip("*")
        if spec["partition"] and spec["partition"] != part:
            continue
        warnings = []
        if row["availability"] != "up":
            warnings.append("Partition unavailable")
        maximum = seconds(row["max_time"])
        if maximum is not None and maximum < 60 * spec["minutes"]:
            warnings.append("Partition time limit exceeded")
        if row["memory_mib"].isdigit() and int(row["memory_mib"]) < spec["memory_mib"]:
            warnings.append("Memory exceeds reported minimum node size")
        if spec["gpus"] and "gpu:" not in row["gres"]:
            warnings.append("GPU resources not confirmed")
        options.append({"partition": part, "warnings": warnings})
    return {
        "partitions": options,
        "note": "Inventory is advisory. Check account and QoS, then validate with sbatch.",
    }
