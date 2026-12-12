import json

import httpx
import pytest

from x_radar import cli, translator


@pytest.mark.parametrize("env,provider,model", [
    (dict(GEMINI_API_KEY="g", OPENAI_API_KEY="o"), "gemini", "gemini-3.5-flash-lite"),
    (dict(OPENAI_API_KEY="o", ANTHROPIC_API_KEY="a"), "openai", "gpt-4o-mini"),
    (dict(LLM_API_KEY="k", OPENAI_BASE_URL="https://relay/v1", ANTHROPIC_API_KEY="a",
          LLM_MODEL="custom", OPENAI_MODEL="old"), "openai", "custom"),
    (dict(ANTHROPIC_API_KEY="a", LLM_API_KEY="k"), "anthropic", "claude-3-5-haiku-latest"),
    (dict(LLM_API_KEY="k"), "openai", "gpt-4o-mini"),
    (dict(LLM_PROVIDER="anthropic", GEMINI_API_KEY="g", ANTHROPIC_MODEL="a"), "anthropic", "a"),
    (dict(GEMINI_API_KEY="g", GEMINI_MODEL="legacy"), "gemini", "legacy"),
    (dict(LLM_PROVIDER="none", GEMINI_API_KEY="g"), "none", ""),
    ({}, "none", ""),
])
def test_route(env, provider, model):
    config = translator.resolve(env)
    assert (config.provider, config.model) == (provider, model)
    if provider == "none":
        result = translator.analyze(config, None, "raw")
        assert result["translation"] == "raw" and result["tag"] == "原帖直推"
        assert result["importance"] == "low" and not result["fallback"]


@pytest.mark.parametrize("protocol", ["openai", "parts", "anthropic"])
def test_rest(protocol):
    claude = protocol == "anthropic"
    env = dict(LLM_API_KEY="secret", LLM_MODEL="custom", TARGET_LANGUAGE="Japanese")
    if claude:
        env["LLM_PROVIDER"] = "anthropic"
    else:
        env["LLM_BASE_URL"] = "https://relay.example/api/v1/"
    requests = []

    def handle(req):
        requests.append(req)
        raw = '```json\n{"importance":"high","tag":"a","summary":"b","translation":"c"}\n```'
        parts = [{"type": "thinking"}, {"type": "text", "text": raw[:12]},
                 {"type": "text", "text": raw[12:]}]
        message = {"content": raw if protocol == "openai" else parts}
        return httpx.Response(200, json=message if claude else {"choices": [{"message": message}]})

    with httpx.Client(transport=httpx.MockTransport(handle)) as http:
        result = translator.analyze(translator.resolve(env), http, "hello")
    assert result["translation"] == "c" and not result["fallback"]
    req, = requests
    body = json.loads(req.content)
    assert req.method == "POST" and body["model"] == "custom"
    assert body["messages"][-1] == {"role": "user", "content": "hello"}
    if claude:
        assert str(req.url) == "https://api.anthropic.com/v1/messages"
        assert req.headers["x-api-key"] == "secret"
        assert req.headers["anthropic-version"] == "2023-06-01"
        assert body["max_tokens"] == 1024 and "Japanese" in body["system"]
    else:
        assert str(req.url) == "https://relay.example/api/v1/chat/completions"
        assert req.headers["Authorization"] == "Bearer secret"
        assert body["temperature"] == 0.2
        assert body["messages"][0]["role"] == "system"
        assert "Japanese" in body["messages"][0]["content"]


def test_cli(monkeypatch, capsys):
    monkeypatch.setenv("LLM_PROVIDER", "none")
    monkeypatch.setattr(cli, "load_dotenv", lambda path: None)
    assert cli.main(["test-llm"]) == 0
    output = capsys.readouterr()
    assert "provider=none model= base_url=" in output.out
    assert "原帖直推" in output.out and not output.err


@pytest.mark.parametrize("failure", ["timeout", "malformed"])
def test_rest_failure_preserves_post(failure, capsys):
    def handle(req):
        if failure == "timeout":
            raise httpx.ReadTimeout("secret")
        return httpx.Response(200, json={"choices": [{"message": {"content": "invalid"}}]})

    config = translator.resolve({"OPENAI_API_KEY": "secret"})
    with httpx.Client(transport=httpx.MockTransport(handle)) as http:
        result = translator.analyze(config, http, "original")
    assert result["fallback"] and result["translation"] == "original"
    assert "secret" not in capsys.readouterr().err


@pytest.mark.parametrize("key", ["relay-key", ""])
def test_custom_base_key(key, monkeypatch, capsys):
    env = {"LLM_BASE_URL": "https://name:pass@relay.example:8080/private?token=hidden",
           "OPENAI_API_KEY": "openai-key", "LLM_API_KEY": key}
    config = translator.resolve(env)
    assert config.provider == "openai" and config.api_key == key
    monkeypatch.setattr(translator, "analyze", lambda *args: {"fallback": False})
    from argparse import Namespace
    assert cli.execute(Namespace(command="test-llm"), None, config) == 0
    assert capsys.readouterr().out.splitlines()[0].endswith("base_url=relay.example")
