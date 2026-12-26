"""Provider adapters use synthetic data only. No external calls in tests."""

import io
import json
import urllib.request

import pytest

from sjobs import config, models


@pytest.mark.parametrize(
    ("provider", "key", "reply", "route"),
    [
        (
            "openai",
            "OPENAI_API_KEY",
            {"output": [{"content": [{"type": "output_text", "text": "advice"}]}]},
            "/v1/responses",
        ),
        ("claude", "ANTHROPIC_API_KEY", {"content": [{"type": "text", "text": "advice"}]}, "/v1/messages"),
        (
            "gemini",
            "GEMINI_API_KEY",
            {"candidates": [{"content": {"parts": [{"text": "advice"}]}}]},
            "/v1beta/models/test:generateContent",
        ),
        ("ollama", None, {"message": {"content": "advice"}}, "/api/chat"),
        (
            "compatible",
            "SJOBS_API_KEY",
            {"choices": [{"message": {"content": "advice"}}]},
            "/v1/chat/completions",
        ),
    ],
)
def test_adapter(cli, provider, key, reply, route, monkeypatch, tmp_path):
    """Keys belong only in headers. The assistant receives only the configured excerpt."""
    if key:
        monkeypatch.setenv(key, "SYNTHETIC_SECRET")
    monkeypatch.setenv("SJOBS_API_BASE", "https://example.invalid/v1")
    path = tmp_path / "question"
    path.write_text("QUESTION")

    class Fake:
        @staticmethod
        def open(req, timeout):
            assert req.full_url.endswith(route)
            assert "SYNTHETIC_SECRET" not in req.full_url
            assert b"QUESTION" in req.data and b"SYNTHETIC_SECRET" not in req.data
            return io.BytesIO(json.dumps(reply).encode())

    monkeypatch.setattr(urllib.request, "build_opener", lambda *args: Fake())
    result = cli("ask", "--provider", provider, "--input", path, "--model", "test", "--send")
    assert result == {"sent": True, "provider": provider, "text": "advice"}


def test_offline(cli, monkeypatch, tmp_path):
    """A configured provider must never send automatically."""
    monkeypatch.setenv("SJOBS_PROVIDER", "openai")
    p = tmp_path / "excerpt"
    p.write_text("A waiting job")
    monkeypatch.setattr(urllib.request, "build_opener", lambda *args: pytest.fail("network"))
    for flags in ([], ["--send", "--dry-run"]):
        result = cli("ask", "--input", p, *flags)
        assert not result["sent"] and "A waiting job" in result["text"]


def test_errors_private(cli, monkeypatch, tmp_path):
    p = tmp_path / "excerpt"
    p.write_text("private-synthetic")
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-token")

    def fail(*args):
        raise ValueError("private-synthetic synthetic-token")

    monkeypatch.setattr(urllib.request, "build_opener", fail)
    assert (
        "synthetic"
        not in cli("ask", "--provider", "openai", "--model", "test", "--send", "--input", p, code=1)["error"]
    )


@pytest.mark.parametrize(
    "endpoint", ["http://outside.invalid", "https://key@example.com", "http://x.y/z?q=1"]
)
def test_refuse_endpoint(endpoint):
    with pytest.raises(config.Error):
        models.endpoint(endpoint)


def test_ollama_local_only(monkeypatch):
    monkeypatch.setenv("SJOBS_OLLAMA_URL", "https://outside.invalid")
    with pytest.raises(config.Error):
        models.request("ollama", "demo", "hello")
