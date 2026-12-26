"""Remote Python 3.9+ direct-job monitor. Only the owning monitor signals its child."""

import contextlib
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .runtime import command, verify_inputs
import json
import os
import resource
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path


def persist(folder, data):
    with tempfile.NamedTemporaryFile("w", dir=folder, delete=False) as f:
        json.dump(data, f)
    os.replace(f.name, folder / "state.json")


def supervise():
    task = json.load(sys.stdin)
    folder = Path(task["folder"])
    spec = task["spec"]
    state = task["state"]
    lease = task["lease"]
    cmd = []
    start = time.monotonic()
    last = 0.0
    process = None
    stopped = []
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stopped.append(True))

    def limits():
        if spec["runtime"] in ("native", "apptainer"):
            mb = spec["memory_mib"] * 1024 * 1024
            if sys.platform.startswith("linux"):
                resource.setrlimit(resource.RLIMIT_AS, (mb, mb))
            if hasattr(os, "sched_setaffinity"):
                os.sched_setaffinity(0, set(lease["cores"]))
            if spec["surplus"]:
                os.nice(15)

    def stop_child():
        if process is None or process.poll() is not None:
            return
        if lease.get("container"):
            # Ask the engine to remove the managed workload before ending its client.
            with contextlib.suppress(OSError, subprocess.TimeoutExpired):
                subprocess.run(
                    [cmd[0], "rm", "-f", lease["container"]], capture_output=True, timeout=10, check=False
                )
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGTERM)
            # Preserve the process group identity until the final signal.
            time.sleep(1)
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except PermissionError:
                # Darwin returns EPERM for a group containing only the unreaped child.
                if process.poll() is None:
                    raise
        process.wait()

    env = {
        k: v
        for k, v in os.environ.items()
        if k in ("HOME", "PATH", "LANG", "USER", "LOGNAME", "TMPDIR", "XDG_RUNTIME_DIR")
    }
    env.update(
        {
            "OMP_NUM_THREADS": str(spec["cpus"]),
            "OPENBLAS_NUM_THREADS": str(spec["cpus"]),
            "CUDA_VISIBLE_DEVICES": ",".join(lease["gpu_ids"]),
            "SJOBS_RESULTS": str(folder),
        }
    )
    last_gpu = 0.0
    try:
        cmd = command(spec, Path(task["root"]), folder, lease.get("container"))
        if spec["pins"]:
            verify_inputs(spec, Path(task["root"]))
        with (folder / "stdout").open("wb") as out, (folder / "stderr").open("wb") as err:
            process = subprocess.Popen(
                cmd,
                cwd=task["root"],
                env=env,
                stdout=out,
                stderr=err,
                stdin=subprocess.DEVNULL,
                start_new_session=True,
                preexec_fn=limits,
            )
        state.update(state="RUNNING", started=int(time.time()), pid=process.pid)
        pressure = 0
        while process.poll() is None:
            now = time.monotonic()
            elapsed = now - start
            reason = ""
            if stopped or (folder / "cancel").exists():
                reason = "CANCELLED"
            elif elapsed >= 60 * spec["minutes"]:
                reason = "TIMEOUT"
            if lease["gpu_ids"] and (not last_gpu or now - last_gpu >= 60):
                last_gpu = now
                with contextlib.suppress(OSError, subprocess.TimeoutExpired, ValueError):
                    sample = subprocess.run(
                        [
                            "nvidia-smi",
                            "-i",
                            ",".join(lease["gpu_ids"]),
                            "--query-gpu=utilization.gpu",
                            "--format=csv,noheader,nounits",
                        ],
                        capture_output=True,
                        text=True,
                        timeout=4,
                        check=False,
                    )
                    if sample.returncode == 0 and sample.stdout.strip():
                        peak = max(int(v) for v in sample.stdout.splitlines())
                        state["gpu_peak_pct"] = max(peak, state.get("gpu_peak_pct", 0))
                        state["gpu_samples"] = state.get("gpu_samples", 0) + 1
            if now - last >= 5 or not last:
                last = now
                state.update(heartbeat=int(time.time()), elapsed_seconds=int(elapsed))
                if spec["surplus"]:
                    mem = Path("/proc/meminfo").read_text().split("MemAvailable:")[1].split()[0]
                    busy = os.getloadavg()[0] > lease["max_load"] or int(mem) < lease["reserve_mib"] * 1024
                    pressure = pressure + 1 if busy else 0
                    if pressure >= 2 or (folder.parent.parent / ".sjobs" / "reclaim").exists():
                        reason = "PREEMPTED"
                persist(folder, state)
            if reason:
                stop_child()
                state["state"] = reason
                break
            time.sleep(0.5)
        code = process.wait()
        if state["state"] == "RUNNING":
            state["state"] = "COMPLETED" if code == 0 else "FAILED"
        state["exit_code"] = code
    except Exception:
        stop_child()
        state.update(
            state="FAILED",
            reason="Could not start or supervise command. Check executable, resource limits and job stderr.",
        )
    finally:
        usage = resource.getrusage(resource.RUSAGE_CHILDREN)
        state.update(
            finished=int(time.time()),
            elapsed_seconds=round(time.monotonic() - start, 2),
            cpu_seconds=round(usage.ru_utime + usage.ru_stime, 3),
            max_rss_kib=int(usage.ru_maxrss / (1024 if sys.platform == "darwin" else 1)),
        )
        if lease.get("container"):
            for field in ("cpu_seconds", "max_rss_kib"):
                state["engine_client_" + field] = state.pop(field)
        persist(folder, state)


if __name__ == "__main__":
    supervise()
