"""Synthetic scheduler, exercising CLI, wire protocol and real generated batch scripts."""

import json
import os
import sys

import pytest

from sjobs import config, jobs, worker

STUB = r"""import getpass,json,os,subprocess,sys
from pathlib import Path
root=Path(os.environ["FAKE_CLUSTER"])
tool=Path(sys.argv[0]).name
args=sys.argv[1:]
with (root/"calls").open("a") as log:
    print(json.dumps([tool,*args]),file=log)
if tool=="sbatch":
    script=sys.stdin.read()
    if "--test-only" in args:
        if (root/"reject").exists():
            print("partition rejected",file=sys.stderr)
            sys.exit(1)
        (root/"checked").write_text(script)
        sys.exit(0)
    assert script==(root/"checked").read_text()
    if "--job-name=interactive" not in args:
        env=dict(os.environ,SLURM_JOB_ID="42")
        if any(arg.startswith("--array=") for arg in args):
            env.update(SLURM_ARRAY_JOB_ID="42",SLURM_ARRAY_TASK_ID="3")
        job="42_3" if "SLURM_ARRAY_TASK_ID" in env else "42"
        p=subprocess.run(["/bin/sh"],input=script,env=env,capture_output=True,text=True)
        Path("results/"+job+".out").write_text(p.stdout)
        Path("results/"+job+".err").write_text(p.stderr)
        if p.returncode:
            sys.exit(1)
    print("42;cluster")
elif tool=="squeue":
    assert "--me" in args
    state=(root/"state").read_text()
    if state!="DONE":
        print("42|"+state+"|Priority|00:00|01:00|cpu|lab|node01|2|"+getpass.getuser())
        print("108|PENDING|Resources|00:00|01:00|cpu|lab|node01|1|other")
elif tool=="sacct":
    print("42|COMPLETED|0:0|1|5|1|1G|00:00:01||node01|"+getpass.getuser())
elif tool=="sshare":
    assert "-u" in args
    if "User" in args[-1]:
        print(" lab|1|0.1|200|0.2|0.6|"+getpass.getuser())
        print("lab|1|0.1|200|0.2|0.6|")
        print("other|1|0.2|200|0.2|0.4|unrelated-account-user")
    else:
        print("lab|1|0.1|200|0.2|0.6")
        print("other|1|0.2|200|0.2|0.4")
elif tool=="sprio":
    assert "-j" in args
    print("42|200|50|100|25|0|25")
elif tool=="srun":
    assert "--jobid=42" in args and "--overlap" in args
    print("step")
elif tool=="sinfo":
    print("cpu*|up|2-00:00:00|1/2/0/3|(null)|1000")
elif tool=="sacctmgr":
    if "assoc" in args:
        print("lab|group|cpu|standard|standard|10|12")
    else:
        print("standard|01:00:00|20|200|cpu=4")
"""


@pytest.fixture
def cluster(tmp_path, monkeypatch, cli):
    for tool in (
        "sbatch",
        "sinfo",
        "sacctmgr",
        "squeue",
        "sacct",
        "scontrol",
        "scancel",
        "sprio",
        "sshare",
        "srun",
    ):
        cmd = tmp_path / tool
        cmd.write_text("#!" + sys.executable + "\n" + STUB)
        cmd.chmod(0o755)
    (tmp_path / "state").write_text("PENDING")
    monkeypatch.setenv("PATH", str(tmp_path) + ":" + os.environ["PATH"])
    monkeypatch.setenv("FAKE_CLUSTER", str(tmp_path))
    cli(
        "init",
        "cluster",
        "--host",
        "local",
        "--mode",
        "slurm",
        "--workdir",
        tmp_path,
        "--policy",
        "generic",
        "--account",
        "lab",
    )
    return tmp_path


def calls(path):
    return [json.loads(line) for line in (path / "calls").read_text().splitlines()]


def test_submit_preview_and_protected_argv(cli, cluster):
    """A workload should see literal metacharacters and the same script as validation."""
    arg = "$(touch BAD_FILE); 'unsafe' --yes"
    cli("submit", "--", "echo", arg)
    assert not (cluster / "results").exists()
    result = cli("run", "--yes", "--", "echo", arg)
    assert result["job_id"] == "42"
    assert not (cluster / "BAD_FILE").exists()
    assert cli("logs", "42")["text"] == arg
    assert ["--test-only" in cmd for cmd in calls(cluster)] == [True, True, False]


def test_dry_run(cli, cluster):
    cli("run", "--yes", "--dry-run", "--", "echo", "hello")
    assert not (cluster / "calls").exists()


def test_rejection_stops_submission(cli, cluster):
    """A rejected scheduler request must never fall back to direct execution."""
    (cluster / "reject").touch()
    cli("run", "--yes", "--", "touch", "BAD_FILE", code=4)
    assert len(calls(cluster)) == 1
    assert not (cluster / "BAD_FILE").exists()


def test_array(cli, cluster):
    cli(
        "submit",
        "--array",
        "1-8%2",
        "--cpus",
        "2",
        "--mem",
        "2G",
        "--dependency",
        "afterok:20",
        "--yes",
        "--",
        "python3",
        "-c",
        "import os;print(os.environ['SLURM_ARRAY_TASK_ID'])",
    )
    assert cli("logs", "42_3")["text"] == "3"
    assert (cluster / "results" / "42_3").is_dir()
    assert "--mem=2048M" in calls(cluster)[1]


def test_usage_scope(cli, cluster):
    """Some sites return the entire account tree even when sshare has an explicit user."""
    report = cli("usage")
    assert [row["account"] for row in report["associations"]] == ["lab"]
    assert "user" not in report["associations"][0]
    assert "-U" in calls(cluster)[0]


def test_fairshare_filtered(cli, cluster):
    result = cli("explain", "42")
    assert result["jobs"][0]["reason"] == "Priority" and len(result["jobs"]) == 1
    assert result["weighted_priority"][0]["fairshare"] == "100"
    assert [r["account"] for r in result["fairshare"]] == ["lab"]


def test_watch_and_stats(cli, cluster):
    (cluster / "state").write_text("DONE")
    assert cli("watch", "42")["jobs"][0]["state"] == "COMPLETED"
    assert cli("stats", "42")["accounting"][0]["elapsed_seconds"] == "1"


def test_allocation(cli, cluster):
    cli("alloc", "--cpus", "2", "--yes")
    cli("exec", "42", "--yes", "--", "true", code=4)
    assert "srun" not in [r[0] for r in calls(cluster)]
    (cluster / "state").write_text("RUNNING")
    assert cli("exec", "42", "--yes", "--", "true")["output"] == "step"


def test_pending_change_and_cancel(cli, cluster):
    cli("resize", "42", "--time", "01:00:00", "--yes")
    assert calls(cluster)[-1] == ["scontrol", "update", "JobId=42", "TimeLimit=60"]
    cli("cancel", "42")
    assert calls(cluster)[-1][0] == "scontrol"
    cli("cancel", "42", "--yes")
    assert calls(cluster)[-1][0] == "scancel"
    cli("cancel", "*", "--yes", code=2)


def test_discover(cli, cluster):
    info = cli("discover")["slurm"]
    assert info["partitions"][0]["partition"] == "cpu*"
    assert info["associations"][0]["account"] == "group"
    assert info["qos"][0]["name"] == "standard"


def test_watch_floor(monkeypatch, cluster):
    """Tight requested loops or short watch budgets must never hammer the controller."""

    class Args:
        job = "42"
        interval = 1
        max_minutes = 2
        until = "running"

    times = []

    def wait(seconds):
        times.append(seconds)
        (cluster / "state").write_text("RUNNING")

    monkeypatch.setattr(jobs.time, "sleep", wait)
    jobs.watch(config.target(), Args())
    assert times == [60]


def test_gpu_node_inventory(monkeypatch):
    raw = "".join(
        s.ljust(n)
        for s, n in zip(
            ["n1", "gpu", "gpu:unit:8", "gpu:unit:3(IDX:0-2)", "mix"], [80, 32, 160, 160, 16], strict=True
        )
    )
    monkeypatch.setattr(worker, "execute", lambda *args, **kwargs: raw)
    assert worker.nodes()[0]["unallocated_gpus"] == 5
