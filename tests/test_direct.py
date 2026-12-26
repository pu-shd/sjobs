import json
import sys
import time

from sjobs import jobs


def finish(cli, folder, jid):
    for _ in range(100):
        state = json.loads((folder / "results" / jid / "state.json").read_text())
        if state["state"] not in ("RUNNING", "STARTING"):
            return cli("status", jid)["jobs"][0]
        time.sleep(0.1)
    raise AssertionError("Monitor did not finish")


def test_hello_world(cli, demo):
    """A Darwin RLIMIT_AS error previously killed even a one-line direct job."""
    data = cli("run", "--yes", "--", sys.executable, "-c", "print('hello')")
    state = finish(cli, demo, data["job_id"])
    assert state["state"] == "COMPLETED"
    assert cli("logs", data["job_id"])["text"] == "hello"
    assert cli("stats", data["job_id"])["jobs"][0]["exit_code"] == 0


def test_exec_timeout_is_forwarded(monkeypatch):
    """Interactive step timeouts belong in both the payload and the outer transport budget."""

    def inspect(target, action, timeout=45, **payload):
        assert timeout > 300 and payload["step_timeout"] == 300
        return {"output": "hello"}

    monkeypatch.setattr(jobs, "call", inspect)
    assert (
        jobs.state({"name": "cluster", "modes": ["slurm"]}, "exec", "17", argv=["true"], timeout=300)[
            "output"
        ]
        == "hello"
    )


def test_cancel(cli, demo):
    """The worker must signal only the child it actually owns and reap it."""
    job = cli("run", "--yes", "--", "sleep", "30")["job_id"]
    assert not cli("cancel", job)["applied"]
    assert cli("cancel", job, "--yes")["state"] == "CANCEL_REQUESTED"
    assert finish(cli, demo, job)["state"] == "CANCELLED"
    cli("cancel", job, "--yes", code=4)


def test_failed_command(cli, demo):
    """Failure accounting must survive the original client process."""
    job = cli(
        "run", "--yes", "--", sys.executable, "-c", "import sys; print('failure',file=sys.stderr);sys.exit(7)"
    )["job_id"]
    assert finish(cli, demo, job)["exit_code"] == 7
    assert cli("logs", job, "--err")["text"] == "failure"
    assert cli("watch", job, code=1)["exit"] == 1


def test_private_environment(cli, demo, monkeypatch):
    """Never pass model credentials, user config or forwarded agent sockets to direct workloads."""
    monkeypatch.setenv("OPENAI_API_KEY", "SYNTHETIC_API_KEY")
    monkeypatch.setenv("SSH_AUTH_SOCK", "SYNTHETIC_AUTH_SOCK")
    jid = cli(
        "run",
        "--yes",
        "--",
        sys.executable,
        "-c",
        "import os; print([k for k in ['SSH_AUTH_SOCK','OPENAI_API_KEY','SJOBS_HOME'] if k in os.environ])",
    )["job_id"]
    assert finish(cli, demo, jid)["state"] == "COMPLETED"
    assert cli("logs", jid)["text"] == "[]"


def test_no_action(cli, demo):
    cli("run", "--", "touch", "BAD")
    cli("run", "--dry-run", "--yes", "--", "touch", "BAD")
    cli("run", "--surplus", "--yes", "--", "touch", "BAD", code=2)
    assert not any(demo.iterdir())


def test_reclaim(cli, demo):
    assert cli("reclaim", "--yes")["surplus_suspended"]
    assert (demo / ".sjobs" / "reclaim").is_file()
    assert not cli("reclaim", "--resume", "--yes")["surplus_suspended"]
    assert not (demo / ".sjobs" / "reclaim").exists()


def test_noninteractive_full_access(cli, demo):
    """A generic --yes or machine caller cannot open the unrestricted terminal."""
    cli("shell", "--full", "--yes", code=2)


def test_unsafe_logs(cli, demo):
    """Reading job output must not follow a symlink into another directory."""
    out = demo / "results" / "d-1234567890abcdef"
    out.mkdir(parents=True)
    (out / "stdout").symlink_to(demo.parent / "config" / "targets.json")
    cli("logs", out.name, code=4)


def test_direct_gpu_request(cli, demo):
    cli("run", "--gpus", "2", "--gpu-ids", "0,0", "--", "true", code=2)
    assert cli("run", "--gpus", "1", "--gpu-ids", "0", "--", "true")["request"]["gpu_ids"] == ["0"]
