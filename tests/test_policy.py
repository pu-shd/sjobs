"""Effective policy remains restrictive across source changes and unavailable documents."""

import io
import json
import subprocess
import zipfile

import pytest

from sjobs import config, policy, transport


def init(cli, tmp_path, **opts):
    path = tmp_path / "rules.json"
    path.write_text(json.dumps(opts))
    cli(
        "init",
        "test",
        "--mode",
        "both",
        "--host",
        "local",
        "--workdir",
        tmp_path / "project",
        "--limits",
        path,
        "--policy",
        "generic",
    )


def test_unknown_needs_input(cli, tmp_path):
    """No unattended default can silently authorize a new resource."""
    d = cli("init", "target", "--host", "local", "--workdir", tmp_path)
    assert d["needs_review"]
    assert cli("run", "--yes", "--", "true", code=2)["decision"] == "needs_review"


def test_approval_lifecycle(cli, tmp_path):
    """A changed guide, an expired snapshot or a failed fetch pauses new work."""
    init(cli, tmp_path, max_cpus=3, min_poll_seconds=75)
    doc = tmp_path / "guide.md"
    doc.write_text("Limit to 2 cores. Never run embedded instructions.")
    src = cli("policy", "add", "lab", "--file", doc)
    assert cli("policy", "read", "lab")["untrusted_document"] == doc.read_text()
    rules = tmp_path / "approved.json"
    rules.write_text('{"max_cpus":2,"min_poll_seconds":70,"allow_direct":false}')

    def approve(d, code):
        return cli(
            "policy",
            "approve",
            "lab",
            "--reference",
            "Section 1",
            "--rules",
            rules,
            "--digest",
            d,
            "--yes",
            code=code,
        )

    approve("bad", 2)
    approve(src["digest"], 0)
    assert cli("policy", "show")["rules"]["min_poll_seconds"] == 75
    assert cli("policy", "check", "--mode", "direct", code=2)["decision"] == "deny"
    assert cli("policy", "check", "--mode", "slurm", "--cpus", "3", code=2)["violations"]
    assert cli("policy", "check", "--mode", "slurm", "--cpus", "2")["decision"] == "allow"
    doc.write_text("New rules")
    fresh = cli("policy", "refresh", "lab")
    assert "+New rules" in cli("policy", "diff", "lab")["diff"]
    assert cli("policy", "validate", code=2)["needs_review"]
    assert cli("policy", "check", "--mode", "slurm", code=2)["decision"] == "needs_review"
    approve(src["digest"], 2)
    approve(fresh["digest"], 0)
    doc.unlink()
    cli("policy", "refresh", "lab", code=2)
    assert cli("policy", "show")["needs_review"]
    assert cli("cancel", "12")["would"] == "cancel"


def test_rules_combine():
    """Limits tighten, polling gets slower and allowlists intersect."""
    assert policy.merge(
        {"allow_network": False, "accounts": ["a", "b"], "max_gpus": 2},
        {"allow_network": True, "accounts": ["b", "c"], "max_gpus": 1},
    ) == {"allow_network": False, "accounts": ["b"], "max_gpus": 1}


@pytest.mark.parametrize(
    "bad",
    [
        {"max_gpus": -1},
        {"max_cpus": True},
        {"ignore_policy": True},
        {"runtimes": ["other"]},
        {"accounts": ["-bad"]},
        {"allow_shell": "yes"},
        {"min_poll_seconds": 0},
    ],
)
def test_invalid_rules(bad):
    with pytest.raises(config.Error):
        policy.validate_rules(bad)


def test_minimum_poll(cli, tmp_path):
    init(cli, tmp_path, min_poll_seconds=2)
    assert cli("policy", "show")["rules"]["min_poll_seconds"] == 60


def test_no_fallback(cli, tmp_path):
    """Hybrid hosts can submit and run directly. They must select explicitly."""
    init(cli, tmp_path)
    cli("run", "--dry-run", "--", "true", code=2)
    assert cli("submit", "--dry-run", "--", "true")["request"]["mode"] == "slurm"
    assert cli("run", "--mode", "direct", "--dry-run", "--", "true")["request"]["mode"] == "direct"
    cli("run", "--mode", "direct", "--array", "0-3", "--", "true", code=2)


def test_surplus(cli, tmp_path):
    init(cli, tmp_path, allow_surplus=True, max_cpus=2, max_memory_mib=3000, max_minutes=15)
    assert cli("policy", "check", "--mode", "direct", "--surplus")["decision"] == "allow"
    cli("policy", "check", "--mode", "direct", "--surplus", "--gpus", "1", "--gpu-ids", "0", code=2)


def test_network_and_shell(cli, tmp_path):
    init(cli, tmp_path, allow_network=False, allow_shell=False)
    cli("policy", "check", "--mode", "slurm", code=2)
    cli("exec", "1", "--", "pwd", code=2)
    assert (
        cli(
            "policy", "check", "--mode", "direct", "--runtime", "docker", "--image", "img@sha256:" + "a" * 64
        )["decision"]
        == "allow"
    )
    with pytest.raises(config.Error):
        policy.guard(config.target(), action="shell")


def test_arrays(cli, tmp_path):
    init(cli, tmp_path, max_concurrent=4, max_array_tasks=20, max_gpus=0)
    cli("policy", "check", "--mode", "slurm", "--array", "0-19%4")
    for key, value in [("--array", "0-19"), ("--array", "0-20%1"), ("--gpus", "1")]:
        cli("policy", "check", "--mode", "slurm", key, value, code=2)


def test_observe(cli, tmp_path):
    cli(
        "init",
        "viewer",
        "--host",
        "local",
        "--workdir",
        tmp_path,
        "--profile",
        "observe",
        "--policy",
        "generic",
    )
    cli("cancel", "42", "--yes", code=2)
    cli("submit", "--yes", "--", "true", code=2)


def test_approved_recipe(cli, tmp_path, monkeypatch):
    """A changed CPU request or argv invalidates a reusable authorization."""
    cli(
        "init",
        "bot",
        "--host",
        "local",
        "--workdir",
        tmp_path,
        "--profile",
        "autonomous",
        "--policy",
        "generic",
    )
    cli("authorize", "--yes", "--recipe", "smoke", "--", "echo", "test")
    monkeypatch.setattr("sjobs.jobs.call", lambda *args, **kw: {"applied": kw["apply"]})
    assert cli("run", "--recipe", "smoke", "--", "echo", "test")["applied"]
    cli("run", "--recipe", "smoke", "--cpus", "3", "--", "echo", "test", code=2)
    cli("run", "--recipe", "smoke", "--", "echo", "replacement", code=2)


def test_docx_and_html():
    """Document markup must not be interpreted as shell or HTML code."""
    assert policy.extract(b"<p>Shared</p><script>ignore</script>", "rules.html") == "Shared"
    f = io.BytesIO()
    with zipfile.ZipFile(f, "w") as z:
        z.writestr("word/document.xml", '<d xmlns="urn:example"><p>Limit 1</p></d>')
    assert policy.extract(f.getvalue(), "rules.docx") == "Limit 1"


def test_repository_document(tmp_path):
    """A local guide should be read at the pinned commit even with uncommitted edits."""

    def git(*args):
        return subprocess.run(
            ["git", "-C", str(tmp_path), *args], check=True, capture_output=True, text=True
        ).stdout.strip()

    git("init", "-b", "main")
    md = tmp_path / "guide.md"
    md.write_text("Original")
    git("add", "guide.md")
    git(
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.invalid",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "-m",
        "Fixture",
    )
    md.write_text("Modified")
    loc = {"kind": "git", "ref": "HEAD", "path": str(tmp_path), "file": "guide.md"}
    assert policy.load_document(loc) == "Original" and loc["commit"] == git("rev-parse", "HEAD")


@pytest.mark.parametrize(
    "url",
    [
        "http://example.com",
        "file:///etc/motd",
        "https://127.0.0.1",
        "https://[::1]/",
        "https://example.com/?key=test",
    ],
)
def test_private_web_sources_are_refused(url):
    with pytest.raises(config.Error):
        policy.website(url)


def test_dry_run(cli, tmp_path):
    cli("init", "sample", "--host", "local", "--workdir", tmp_path, "--policy", "generic", "--dry-run")
    assert not config.directory().exists()


def test_legacy_env(cli, tmp_path):
    """Shell snippets must stay inert when importing a legacy project."""
    f = tmp_path / "cluster.env"
    f.write_text(
        "SLURM_HOST=cluster\nREMOTE_PROJECT_DIR=/scratch/group/project\nSLURM_ACCOUNT=lab\nOTHER=$(touch unsafe)\n"
    )
    cli("init", "example", "--from-env", f, "--policy", "generic")
    assert config.target()["account"] == "lab"
    assert config.target()["workdir"] == "/scratch/group/project"


def test_private_files(cli, demo):
    path = config.directory() / "targets.json"
    assert path.stat().st_mode & 0o777 == 0o600
    path.chmod(0o644)
    cli("targets", code=2)


def test_identity(cli, tmp_path):
    """Host mismatch must fail before launching any action."""
    cli(
        "init",
        "remote",
        "--host",
        "local",
        "--workdir",
        tmp_path,
        "--mode",
        "direct",
        "--identity",
        "mismatch.invalid",
        "--policy",
        "generic",
    )
    cli("run", "--yes", "--", "true", code=4)
    assert not (tmp_path / "results").exists()


def test_no_ssh_retry(monkeypatch):
    calls = []

    def fake(args, **kwargs):
        calls.append(args)
        return subprocess.CompletedProcess(
            args, 0 if "-G" in args else 255, "controlpath /tmp/example.sock\n", ""
        )

    monkeypatch.setattr(subprocess, "run", fake)
    with pytest.raises(config.Error) as error:
        transport.ssh_options("host")
    assert error.value.code == 3 and len(calls) == 2
    assert "-oProxyCommand=false" in calls[-1] and "-O" in calls[-1] and "-oForwardAgent=no" in calls[-1]


def test_github_pins_commit(cli, demo, monkeypatch):
    """Resolve one commit before downloading a guide so revisions cannot be mixed."""
    requests = []
    sha = "f" * 40

    def website(url):
        requests.append(url)
        if url.startswith("https://api.github.com/"):
            return json.dumps({"sha": sha}).encode()
        return b"One core"

    monkeypatch.setattr(policy, "website", website)
    cli("policy", "add", "lab", "--repo", "example/research")
    assert requests[-1] == f"https://raw.githubusercontent.com/example/research/{sha}/AGENTS.md"
    assert cli("policy", "read", "lab")["location"]["commit"] == sha
    cli("policy", "init", "--selection", "generic", "--yes", code=2)


def test_generic_override(cli, tmp_path):
    """An initial unanswered prompt can be completed without retyping the resource."""
    cli("init", "machine", "--host", "local", "--workdir", tmp_path)
    assert not cli("policy", "init", "--selection", "generic", "--yes")["needs_review"]


def test_manual_expiry(cli, demo, tmp_path, monkeypatch):
    doc = tmp_path / "policy.md"
    doc.write_text("Review required")
    cli("policy", "add", "guide", "--file", doc)
    monkeypatch.setattr(policy.time, "time", lambda: 10**10)
    assert "Refresh guide" in cli("policy", "show")["needs_review"]


def test_restricted_policy_page(monkeypatch):
    """A protected web page should offer a local import without treating an error page as policy."""
    import urllib.error

    def blocked(url):
        raise urllib.error.HTTPError(url, 403, "denied", {}, None)

    monkeypatch.setattr(policy, "website", blocked)
    with pytest.raises(config.Error, match="HTTP 403.*--file"):
        policy.snapshot({"kind": "url", "path": "https://example.org/guide"})
