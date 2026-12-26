"""Keep measured scheduling facts separate from recommendations."""

import pytest

from sjobs import insights


@pytest.mark.parametrize(
    ("clock", "value"), [("1-01:00:00", 90000), ("00:05:00", 300), ("05:00.50", 300.5), ("UNLIMITED", None)]
)
def test_times(clock, value):
    assert insights.seconds(clock) == value


def test_measurement_boundaries():
    """Missing GPU telemetry and task-level RSS must never imply zero use or safe cuts."""
    data = insights.utilization(
        {
            "accounting": [
                {
                    "job_id": "20",
                    "elapsed_seconds": "600",
                    "total_cpu": "00:05:00",
                    "cpus": "2",
                    "limit_minutes": "180",
                    "state": "COMPLETED",
                    "max_rss": "10M",
                }
            ]
        }
    )
    row = data["accounting"][0]
    assert row["cpu_efficiency_pct"] == 25 and row["candidate_minutes"] == 13
    assert "memory_mib" not in row and "GPU" not in str(data["advice"][-1])


def test_recommend(cli, demo):
    data = cli("recommend", "--live", "--cpus", "1000000")
    assert data["inventory"]["warnings"]


def test_history_avoids_command_text(cli, demo):
    """Audit receipts record resources without retaining possibly sensitive payloads."""
    jid = cli("run", "--yes", "--", "echo", "private-example")["job_id"]
    data = cli("history")
    assert data["receipts"][0]["job_id"] == jid and "private-example" not in str(data)


@pytest.mark.parametrize("engine", ["docker", "podman", "kiri"])
def test_container_accounting(engine):
    """Engine client CPU time can look idle even when the container is saturated."""
    row = {
        "runtime": engine,
        "job_id": "d-abc",
        "state": "COMPLETED",
        "cores": [0, 1],
        "elapsed_seconds": 120,
        "cpu_seconds": 0.1,
        "max_rss_kib": 180,
        "minutes": 5,
    }
    report = insights.utilization({"jobs": [row]})
    assert "cpu_efficiency_pct" not in row
    assert row["engine_client_cpu_seconds"] == 0.1 and row["engine_client_max_rss_kib"] == 180
    assert row["time_used_pct"] == 40 and "occupancy" not in str(report["advice"])
