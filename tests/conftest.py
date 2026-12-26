import json

import pytest

from sjobs.cli import main


@pytest.fixture(autouse=True)
def clean_env(tmp_path, monkeypatch):
    monkeypatch.setenv("SJOBS_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("HOME", str(tmp_path))
    for key in (
        "SJOBS_TARGET",
        "SJOBS_MODEL",
        "SJOBS_PROVIDER",
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "GEMINI_API_KEY",
        "SJOBS_API_KEY",
        "SJOBS_API_BASE",
        "SJOBS_OLLAMA_URL",
    ):
        monkeypatch.delenv(key, raising=False)


@pytest.fixture
def cli(capsys):
    def invoke(*args, code=0):
        status = main(["--json", *map(str, args)])
        out, err = capsys.readouterr()
        assert status == code, (out, err)
        assert not err, err
        return json.loads(out)

    return invoke


@pytest.fixture
def demo(cli, tmp_path):
    work = tmp_path / "project"
    work.mkdir()
    cli("init", "demo", "--host", "local", "--workdir", work, "--mode", "direct", "--policy", "generic")
    return work
