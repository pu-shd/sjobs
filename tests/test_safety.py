"""Trust-boundary regressions use inert markers and synthetic settings."""

import sys

import pytest

from sjobs import config, transport, worker
from sjobs.cli import main


def test_no_abbreviated_confirmation(demo, capsys):
    """argparse's abbreviation feature must not mistake --ye for explicit approval."""
    rc = main(["--json", "--ye", "run", "--", "true"])
    assert rc == 2
    assert not (demo / "results").exists()


def test_json_error(cli, demo):
    """Invalid option values must still be a single JSON response."""
    assert "error" in cli("run", "--cpus", "not-a-number", "--", "true", code=2)


def test_only_direct_can_reclaim(cli, tmp_path):
    cli("init", "submitter", "--host", "local", "--policy", "generic", "--workdir", tmp_path)
    cli("reclaim", "--yes", code=2)
    cli("run", "--surplus", "--yes", "--", "true", code=2)


def test_wrong_host_for_shell(monkeypatch):
    """An identity-pinned full shell must check the destination before opening."""
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda prompt: pytest.fail("asked for the wrong target"))
    with pytest.raises(config.Error):
        transport.shell(
            {
                "name": "example",
                "host": "local",
                "identity": "mismatch.invalid",
                "workdir": "/tmp/demo",
                "modes": ["direct"],
            }
        )


def test_directory_pairing(tmp_path):
    """Keep two different project workspaces from overwriting one another."""
    p = tmp_path / "lab"
    payload = {"token": "fictional", "prepare": False}
    assert not worker.manage_directory(p, payload)["exists"]
    assert not p.exists()
    worker.manage_directory(p, {**payload, "prepare": True})
    worker.manage_directory(p, {**payload, "prepare": True})
    with pytest.raises(worker.Refusal):
        worker.manage_directory(p, {**payload, "token": "other"})


def test_unpaired_directory(tmp_path):
    (tmp_path / "existing").touch()
    with pytest.raises(worker.Refusal):
        worker.manage_directory(tmp_path, {"token": "example", "prepare": True})


def test_private_config_import(cli, tmp_path):
    """Only an explicitly supplied remote username can expand a legacy workdir."""
    f = tmp_path / "cluster.env"
    f.write_text("SLURM_HOST=cluster\nREMOTE_PROJECT_DIR=/scratch/lab/$USER/project\n")
    cli("init", "alias", "--policy", "generic", "--from-env", f, "--remote-user", "student")
    assert config.target()["workdir"] == "/scratch/lab/student/project"


def test_ssh_account_injection(cli, tmp_path):
    cli("init", "bad", "--host", "-foo", "--workdir", tmp_path, "--policy", "generic", code=2)


def test_direct_state_other_host(tmp_path):
    """A shared scratch directory can hold direct runs from multiple machines."""
    import json

    job = "d-1234567890abcdef"
    part = tmp_path / "results" / job
    part.mkdir(parents=True)
    (part / "state.json").write_text(
        json.dumps({"job_id": job, "state": "COMPLETED", "hostname": "different.invalid"})
    )
    assert not worker.direct_states(tmp_path)


def test_container_mount_scope(cli, tmp_path):
    """Attaching the entire home directory to an image must fail at plan time."""
    cli("init", "laptop", "--host", "local", "--mode", "direct", "--workdir", tmp_path, "--policy", "generic")
    cli(
        "run",
        "--runtime",
        "docker",
        "--image",
        "python@sha256:" + "1" * 64,
        "--dry-run",
        "--",
        "true",
        code=2,
    )
