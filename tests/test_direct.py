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
