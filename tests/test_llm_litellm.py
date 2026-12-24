"""Tests for agentkit.llm._litellm — alias resolution + auth fallback + HTTP transport (no live API)."""
from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest

from agentkit.core import LLMError
from agentkit.llm import (
    DEFAULT_MODEL_ALIASES,
    complete,
    complete_with_tools,
    resolve_model,
    response_cost_usd,
)
from agentkit.llm._litellm import (
    CLAUDE_FALLBACK_MODEL,
    ClaudeLimitReached,
    _build_completion_kwargs,
    _build_headers,
    _complete_via_claude,
    _complete_via_deepseek,
    _get_go_api_key,
)


def _mock_response(
    content: str = "hello",
    *,
    prompt_tokens: int = 10,
    completion_tokens: int = 5,
    total_tokens: int = 15,
    model: str = "test/model",
    tool_calls: list | None = None,
) -> SimpleNamespace:
    """Build a SimpleNamespace response matching the _post_completion return type."""
    message = SimpleNamespace(
        role="assistant",
        content=content,
        tool_calls=tool_calls or [],
    )
    return SimpleNamespace(
        choices=[SimpleNamespace(message=message, finish_reason="stop", index=0)],
        usage=SimpleNamespace(
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=total_tokens,
        ),
        model=model,
        id="test-id",
    )


class TestResolveModel:
    def test_default_aliases(self):
        assert resolve_model("fast") == "deepseek/deepseek-v4-flash"
        assert resolve_model("smart") == "deepseek/deepseek-v4-pro"

    def test_custom_aliases(self):
        aliases = {"fast": "custom/model"}
        assert resolve_model("fast", aliases=aliases) == "custom/model"

    def test_env_override(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setenv("FAST_MODEL", "env/model")
        assert resolve_model("fast") == "env/model"

    def test_unknown_alias_passthrough(self):
        assert resolve_model("nonexistent") == "nonexistent"


class TestGoApiKey:
    def test_env_var(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setenv("OPENCODE_API_KEY", "sk-env-go")
        assert _get_go_api_key() == "sk-env-go"

    def test_opencode_block(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.delenv("OPENCODE_API_KEY", raising=False)
        auth = tmp_path / "auth.json"
        auth.write_text(json.dumps({"opencode": {"key": "sk-opencode"}}))
        monkeypatch.setattr("agentkit.llm._litellm._AUTH_PATH", auth)
        assert _get_go_api_key() == "sk-opencode"

    def test_opencode_go_block(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.delenv("OPENCODE_API_KEY", raising=False)
        auth = tmp_path / "auth.json"
        auth.write_text(json.dumps({"opencode-go": {"key": "sk-go"}}))
        monkeypatch.setattr("agentkit.llm._litellm._AUTH_PATH", auth)
        assert _get_go_api_key() == "sk-go"

    def test_zen_block(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.delenv("OPENCODE_API_KEY", raising=False)
        auth = tmp_path / "auth.json"
        auth.write_text(json.dumps({"zen": {"key": "sk-zen"}}))
        monkeypatch.setattr("agentkit.llm._litellm._AUTH_PATH", auth)
        assert _get_go_api_key() == "sk-zen"

    def test_returns_none_when_no_key(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.delenv("OPENCODE_API_KEY", raising=False)
        monkeypatch.setattr(
            "agentkit.llm._litellm._AUTH_PATH", tmp_path / "nonexistent.json"
        )
        assert _get_go_api_key() is None

    def test_ignores_deepseek_block(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.delenv("OPENCODE_API_KEY", raising=False)
        auth = tmp_path / "auth.json"
        auth.write_text(json.dumps({"deepseek": {"key": "sk-personal"}}))
        monkeypatch.setattr("agentkit.llm._litellm._AUTH_PATH", auth)
        assert _get_go_api_key() is None



class TestCompleteMocked:
    def test_complete_returns_text(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setenv("OPENCODE_API_KEY", "sk-test")
        with patch("agentkit.llm._litellm._post_completion", return_value=_mock_response("hello")):
            result = complete(
                [{"role": "user", "content": "hi"}],
                alias="fast",
                aliases={"fast": "test/model"},
            )
            assert result == "hello"

    def test_complete_log_fn_called(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setenv("OPENCODE_API_KEY", "sk-test")
        records = []

        with patch("agentkit.llm._litellm._post_completion", return_value=_mock_response("ok", prompt_tokens=1, completion_tokens=1, total_tokens=2)):
            with patch("agentkit.llm._litellm._estimate_cost", return_value=0.01):
                complete(
                    [{"role": "user", "content": "x"}],
                    alias="fast",
                    aliases={"fast": "test/model"},
                    log_fn=records.append,
                )

        assert len(records) == 1
        assert records[0]["alias"] == "fast"
        assert records[0]["model"] == "test/model"
        assert records[0]["input_tokens"] == 1
        assert records[0]["output_tokens"] == 1
        assert records[0]["error"] is None

    def test_complete_log_fn_called_on_error(self, monkeypatch: pytest.MonkeyPatch):
        records = []

        with patch("agentkit.llm._litellm._post_completion", side_effect=RuntimeError("boom")):
            with pytest.raises(LLMError):
                complete(
                    [{"role": "user", "content": "x"}],
                    alias="local",
                    aliases={"local": "openai/local-model"},
                    log_fn=records.append,
                )

        assert len(records) == 1
        assert records[0]["error"] == "boom"
        assert records[0]["cost_usd"] == 0.0

    def test_complete_with_tools_returns_raw(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setenv("OPENCODE_API_KEY", "sk-test")
        fake = _mock_response("raw-response")
        with patch("agentkit.llm._litellm._post_completion", return_value=fake):
            resp = complete_with_tools(
                [{"role": "user", "content": "x"}],
                tools=[{"type": "function", "function": {"name": "test"}}],
                alias="fast",
                aliases={"fast": "test/model"},
            )
            assert resp is fake

    def test_complete_raises_on_empty_content(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setenv("OPENCODE_API_KEY", "sk-test")
        empty = SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(role="assistant", content="", tool_calls=[]),
                    finish_reason="length",
                    index=0,
                )
            ],
            usage=SimpleNamespace(prompt_tokens=1, completion_tokens=4096, total_tokens=4097),
            model="test/model",
            id="x",
        )
        with patch("agentkit.llm._litellm._post_completion", return_value=empty):
            with patch("agentkit.llm._litellm.subprocess.run",
                       side_effect=AssertionError("empty content must not fall back")):
                with pytest.raises(LLMError, match="no content"):
                    complete(
                        [{"role": "user", "content": "x"}],
                        alias="fast",
                        aliases={"fast": "test/model"},
                    )


def _claude_json(result: str = "hello", *, is_error: bool = False, prompt: int = 10,
                 output: int = 5, cache_create: int = 2, cache_read: int = 3) -> str:
    return json.dumps({
        "result": result,
        "is_error": is_error,
        "usage": {
            "input_tokens": prompt,
            "cache_creation_input_tokens": cache_create,
            "cache_read_input_tokens": cache_read,
            "output_tokens": output,
        },
    })


def _claude_run(stdout: str = "", *, returncode: int = 0, stderr: str = ""):
    seen: dict[str, Any] = {}

    def fake_run(cmd, **kwargs):
        seen["cmd"] = list(cmd)
        seen.update(kwargs)
        return SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)

    return fake_run, seen


def _enable_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENTKIT_LLM_FALLBACK", "1")


POST = "agentkit.llm._litellm._post_completion"
RUN = "agentkit.llm._litellm.subprocess.run"
WHICH = "agentkit.llm._litellm.shutil.which"
LIMIT_TEXT = "You've hit your limit · resets 5pm"
DEEPSEEK_LINE = ("agentkit: Claude's usage limit is reached; answering on the DeepSeek API, "
                 "which bills per call")
WAIT_LINE = ("agentkit: Claude's usage limit is reached (You've hit your limit \u00b7 resets 5pm); "
             "waiting until it lifts, one try every 10 minutes. The DeepSeek API bills per call "
             "and runs only when Chaehan approves it.")
LIFTED_LINE = "agentkit: Claude's usage limit has lifted"
TOOL_LOOKUP = {"type": "function", "function": {
    "name": "lookup", "description": "Look up a term in the glossary.",
    "parameters": {"type": "object", "properties": {"q": {"type": "string"}}, "required": ["q"]},
}}
TOOL_OTHER = {"type": "function", "function": {"name": "other", "description": "Does the other thing."}}


def _claude_structured(obj: dict) -> str:
    """Stdout of `claude -p --json-schema`: the object under structured_output, its JSON as result."""
    return json.dumps({
        "is_error": False,
        "result": json.dumps(obj),
        "structured_output": obj,
        "usage": {"input_tokens": 10, "output_tokens": 5},
    })


def _claude_error_stdout(result: str, *, status: int | None) -> str:
    obj: dict[str, Any] = {"type": "result", "subtype": "error", "is_error": True,
                           "result": result, "usage": {"input_tokens": 0, "output_tokens": 0}}
    if status is not None:
        obj["api_error_status"] = status
    return json.dumps(obj)


def _schema_of(seen: dict) -> dict:
    return json.loads(seen["cmd"][seen["cmd"].index("--json-schema") + 1])


def _go_down(calls: list, answer: Any):
    """A _post_completion stand-in: OpenCode Go is down, the DeepSeek API answers. Every call is recorded."""
    def fake(**kwargs):
        calls.append(kwargs)
        if kwargs["api_base"].startswith("https://api.deepseek.com"):
            return answer
        raise RuntimeError("Go API unavailable")
    return fake


class TestClaudeHaikuFallback:
    def _no_go_key(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("OPENCODE_API_KEY", raising=False)
        monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
        monkeypatch.setattr("agentkit.llm._litellm._AUTH_PATH", tmp_path / "nonexistent.json")

    def test_go_failure_falls_back_to_haiku(self, monkeypatch: pytest.MonkeyPatch):
        _enable_fallback(monkeypatch)
        monkeypatch.setenv("OPENCODE_API_KEY", "sk-go")
        fake, seen = _claude_run(_claude_json("fallback text"))
        records: list[dict] = []
        with patch("agentkit.llm._litellm._post_completion", side_effect=RuntimeError("Go API unavailable")):
            with patch("agentkit.llm._litellm.subprocess.run", side_effect=fake):
                with patch("agentkit.llm._litellm.shutil.which", return_value="/usr/bin/claude"):
                    out = complete([{"role": "user", "content": "hi"}], alias="fast",
                                   log_fn=records.append)
        assert out == "fallback text"
        assert seen["cmd"][0] == "/usr/bin/claude"
        assert seen["cmd"][seen["cmd"].index("--model") + 1] == CLAUDE_FALLBACK_MODEL
        assert records[0]["model"] == "claude/claude-haiku-5-5"
        assert records[0]["cost_usd"] == 0.0
        assert records[0]["error"] is None

    def test_no_go_key_goes_to_haiku(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        _enable_fallback(monkeypatch)
        self._no_go_key(tmp_path, monkeypatch)
        fake, seen = _claude_run(_claude_json("from haiku"))
        records: list[dict] = []
        with patch("agentkit.llm._litellm._post_completion",
                   side_effect=AssertionError("Go must not be called")):
            with patch("agentkit.llm._litellm.subprocess.run", side_effect=fake):
                with patch("agentkit.llm._litellm.shutil.which", return_value="/usr/bin/claude"):
                    out = complete([{"role": "user", "content": "hi"}], alias="fast",
                                   log_fn=records.append)
        assert out == "from haiku"
        assert seen["cmd"][0] == "/usr/bin/claude"
        assert records[0]["model"] == "claude/claude-haiku-5-5"
        assert records[0]["cost_usd"] == 0.0

    def test_both_failing_names_both_failures(self, monkeypatch: pytest.MonkeyPatch):
        _enable_fallback(monkeypatch)
        monkeypatch.setenv("OPENCODE_API_KEY", "sk-go")
        fake, _ = _claude_run("", returncode=1, stderr="haiku broke")
        with patch("agentkit.llm._litellm._post_completion", side_effect=RuntimeError("Go API unavailable")):
            with patch("agentkit.llm._litellm.subprocess.run", side_effect=fake):
                with patch("agentkit.llm._litellm.shutil.which", return_value="/usr/bin/claude"):
                    with pytest.raises(LLMError) as exc:
                        complete([{"role": "user", "content": "hi"}], alias="fast")
        msg = str(exc.value)
        assert "Go API unavailable" in msg and "haiku broke" in msg

    def test_local_alias_does_not_fall_back(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setenv("OPENCODE_API_KEY", "sk-go")
        with patch("agentkit.llm._litellm._post_completion", side_effect=RuntimeError("LM Studio down")):
            with patch("agentkit.llm._litellm.subprocess.run",
                       side_effect=AssertionError("Claude must not be called")):
                with patch("agentkit.llm._litellm.shutil.which",
                           side_effect=AssertionError("Claude must not be looked up")):
                    with pytest.raises(LLMError, match="LM Studio down"):
                        complete([{"role": "user", "content": "hi"}], alias="local",
                                 aliases={"local": "openai/local-model"})

    def test_json_mode_strips_one_fence(self, monkeypatch: pytest.MonkeyPatch):
        fake, _ = _claude_run(_claude_json('```json\n{"a": 1}\n```'))
        with patch("agentkit.llm._litellm.subprocess.run", side_effect=fake):
            with patch("agentkit.llm._litellm.shutil.which", return_value="/usr/bin/claude"):
                resp = _complete_via_claude([{"role": "user", "content": "hi"}], json_mode=True)
        assert resp.choices[0].message.content == '{"a": 1}'

    def test_command_holds_no_prompt_text(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-secret")
        fake, seen = _claude_run(_claude_json("ok"))
        with patch("agentkit.llm._litellm.subprocess.run", side_effect=fake):
            with patch("agentkit.llm._litellm.shutil.which", return_value="/usr/bin/claude"):
                _complete_via_claude([
                    {"role": "system", "content": "SYS-TEXT"},
                    {"role": "user", "content": "USER-SECRET"},
                ])
        assert not any("USER-SECRET" in a for a in seen["cmd"])
        assert "USER-SECRET" in seen["input"]
        assert "--setting-sources=" in seen["cmd"]
        i = seen["cmd"].index("--system-prompt")
        assert "SYS-TEXT" in seen["cmd"][i + 1]
        allowed = {
            "HOME", "USER", "LOGNAME", "SHELL", "PATH", "LANG", "TMPDIR", "TERM",
            "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "ALL_PROXY",
            "https_proxy", "http_proxy", "no_proxy", "all_proxy",
            "NODE_EXTRA_CA_CERTS", "SSL_CERT_FILE",
        }
        assert "ANTHROPIC_API_KEY" not in seen["env"]
        assert set(seen["env"]) <= allowed

    def test_environment_has_no_anthropic_key_even_when_set(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant")
        fake, seen = _claude_run(_claude_json("ok"))
        with patch("agentkit.llm._litellm.subprocess.run", side_effect=fake):
            with patch("agentkit.llm._litellm.shutil.which", return_value="/usr/bin/claude"):
                _complete_via_claude([{"role": "user", "content": "hi"}])
        assert "ANTHROPIC_API_KEY" not in seen["env"]

    def test_proxy_variables_reach_the_command_and_anthropic_key_does_not(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        for k in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "NO_PROXY", "ALL_PROXY",
                  "NODE_EXTRA_CA_CERTS", "SSL_CERT_FILE"):
            monkeypatch.setenv(k, f"value-{k}")
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-secret")
        fake, seen = _claude_run(_claude_json("ok"))
        with patch("agentkit.llm._litellm.subprocess.run", side_effect=fake):
            with patch("agentkit.llm._litellm.shutil.which", return_value="/usr/bin/claude"):
                _complete_via_claude([{"role": "user", "content": "hi"}])
        for k in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "NO_PROXY", "ALL_PROXY",
                  "NODE_EXTRA_CA_CERTS", "SSL_CERT_FILE"):
            assert seen["env"][k] == f"value-{k}"
        assert "ANTHROPIC_API_KEY" not in seen["env"]

    def test_pdf_part_becomes_a_document_block_on_stdin_and_stream_result_is_read(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        result = {
            "type": "result",
            "subtype": "success",
            "result": "read the invoice",
            "is_error": False,
            "usage": {"input_tokens": 10, "cache_creation_input_tokens": 0,
                      "cache_read_input_tokens": 0, "output_tokens": 5},
        }
        stdout = "\n".join([
            json.dumps({"type": "system", "subtype": "init"}),
            json.dumps({"type": "assistant", "message": {"content": []}}),
            json.dumps(result),
        ]) + "\n"
        fake, seen = _claude_run(stdout)
        with patch("agentkit.llm._litellm.subprocess.run", side_effect=fake):
            with patch("agentkit.llm._litellm.shutil.which", return_value="/usr/bin/claude"):
                resp = _complete_via_claude([{
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "Read this"},
                        {"type": "image_url",
                         "image_url": {"url": "data:application/pdf;base64,QUJD"}},
                    ],
                }])
        assert resp.choices[0].message.content == "read the invoice"
        cmd = seen["cmd"]
        assert cmd[cmd.index("--input-format") + 1] == "stream-json"
        assert "--verbose" in cmd
        assert cmd[cmd.index("--output-format") + 1] == "stream-json"
        sent = json.loads(seen["input"])
        assert sent == {
            "type": "user",
            "message": {
                "role": "user",
                "content": [
                    {"type": "text", "text": "Read this"},
                    {"type": "document",
                     "source": {"type": "base64", "media_type": "application/pdf",
                                "data": "QUJD"}},
                ],
            },
        }

    def test_image_part_becomes_an_image_block_with_message_labels(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        result = {"type": "result", "result": "looked", "is_error": False,
                  "usage": {"input_tokens": 1, "output_tokens": 1}}
        fake, seen = _claude_run(json.dumps(result) + "\n")
        with patch("agentkit.llm._litellm.subprocess.run", side_effect=fake):
            with patch("agentkit.llm._litellm.shutil.which", return_value="/usr/bin/claude"):
                resp = _complete_via_claude([
                    {"role": "user", "content": [
                        {"type": "image_url",
                         "image_url": {"url": "data:image/png;base64,iVBORw0KGgo="}},
                    ]},
                    {"role": "assistant", "content": "seen"},
                ])
        assert resp.choices[0].message.content == "looked"
        sent = json.loads(seen["input"])
        assert sent["message"]["content"] == [
            {"type": "text", "text": "User:"},
            {"type": "image", "source": {"type": "base64", "media_type": "image/png",
                                         "data": "iVBORw0KGgo="}},
            {"type": "text", "text": "Assistant:"},
            {"type": "text", "text": "seen"},
        ]

    def test_http_image_url_raises(self, monkeypatch: pytest.MonkeyPatch):
        with patch("agentkit.llm._litellm.subprocess.run",
                   side_effect=AssertionError("must not run")):
            with patch("agentkit.llm._litellm.shutil.which", return_value="/usr/bin/claude"):
                with pytest.raises(LLMError, match="data URL"):
                    _complete_via_claude([{
                        "role": "user",
                        "content": [{"type": "image_url",
                                     "image_url": {"url": "https://example.com/a.png"}}],
                    }])

    def test_unsupported_media_type_raises(self, monkeypatch: pytest.MonkeyPatch):
        with patch("agentkit.llm._litellm.subprocess.run",
                   side_effect=AssertionError("must not run")):
            with patch("agentkit.llm._litellm.shutil.which", return_value="/usr/bin/claude"):
                with pytest.raises(LLMError):
                    _complete_via_claude([{
                        "role": "user",
                        "content": [{"type": "image_url",
                                     "image_url": {"url": "data:audio/mpeg;base64,QUJD"}}],
                    }])

    def test_switch_off_does_not_call_haiku(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setenv("AGENTKIT_LLM_FALLBACK", "0")
        monkeypatch.setenv("OPENCODE_API_KEY", "sk-go")
        hits: list[str] = []

        def never(*args, **kwargs):
            hits.append("called")
            raise AssertionError("switch is off")

        with patch("agentkit.llm._litellm._post_completion",
                   side_effect=RuntimeError("Go API unavailable")):
            with patch("agentkit.llm._litellm.subprocess.run", side_effect=never):
                with patch("agentkit.llm._litellm.shutil.which", side_effect=never):
                    with pytest.raises(LLMError) as exc:
                        complete([{"role": "user", "content": "hi"}], alias="fast")
        assert hits == []
        assert "Go API unavailable" in str(exc.value)
        assert "Claude Haiku" not in str(exc.value)

    def test_switch_off_without_go_key_raises_the_go_error(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        monkeypatch.setenv("AGENTKIT_LLM_FALLBACK", "0")
        self._no_go_key(tmp_path, monkeypatch)
        hits: list[str] = []

        def never(*args, **kwargs):
            hits.append("called")
            raise AssertionError("switch is off")

        with patch("agentkit.llm._litellm.subprocess.run", side_effect=never):
            with patch("agentkit.llm._litellm.shutil.which", side_effect=never):
                with pytest.raises(LLMError) as exc:
                    complete([{"role": "user", "content": "hi"}], alias="fast")
        assert hits == []
        assert "OpenCode Go API key" in str(exc.value)
        assert "Claude Haiku" not in str(exc.value)

    def test_is_error_raises_with_result(self, monkeypatch: pytest.MonkeyPatch):
        fake, _ = _claude_run(_claude_json("the model refused", is_error=True))
        with patch("agentkit.llm._litellm.subprocess.run", side_effect=fake):
            with patch("agentkit.llm._litellm.shutil.which", return_value="/usr/bin/claude"):
                with pytest.raises(LLMError, match="the model refused"):
                    _complete_via_claude([{"role": "user", "content": "hi"}])

    def test_complete_with_tools_without_go_key_goes_to_haiku(self, tmp_path: Path,
                                                              monkeypatch: pytest.MonkeyPatch):
        _enable_fallback(monkeypatch)
        self._no_go_key(tmp_path, monkeypatch)
        fake, _ = _claude_run(_claude_structured(
            {"text": "", "tool_calls": [{"name": "lookup", "arguments": {"q": "x"}}]}))
        with patch(POST, side_effect=AssertionError("Go must not be called")):
            with patch(RUN, side_effect=fake):
                with patch(WHICH, return_value="/usr/bin/claude"):
                    resp = complete_with_tools([{"role": "user", "content": "x"}],
                                               tools=[TOOL_LOOKUP], alias="fast")
        assert resp.choices[0].message.tool_calls[0].function.name == "lookup"


class TestToolCallsThroughHaiku:
    def test_go_failure_answers_tool_calls_from_haiku(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setenv("OPENCODE_API_KEY", "sk-go")
        _enable_fallback(monkeypatch)
        obj = {"text": "", "tool_calls": [{"name": "lookup", "arguments": {"q": "ACME"}}]}
        fake, _ = _claude_run(_claude_structured(obj))
        with patch(POST, side_effect=RuntimeError("Go API unavailable")):
            with patch(RUN, side_effect=fake):
                with patch(WHICH, return_value="/usr/bin/claude"):
                    resp = complete_with_tools([{"role": "user", "content": "find ACME"}],
                                               tools=[TOOL_LOOKUP], alias="fast")
        msg = resp.choices[0].message
        assert msg.content is None
        call = msg.tool_calls[0]
        assert call.type == "function" and call.function.name == "lookup"
        assert isinstance(call.function.arguments, str)
        assert json.loads(call.function.arguments) == {"q": "ACME"}
        assert re.fullmatch(r"call_[0-9a-f]{24}", call.id)
        assert resp.choices[0].finish_reason == "tool_calls"

    def test_text_answer_has_no_tool_calls(self, monkeypatch: pytest.MonkeyPatch):
        fake, _ = _claude_run(_claude_structured({"text": "plain answer", "tool_calls": []}))
        with patch(RUN, side_effect=fake):
            with patch(WHICH, return_value="/usr/bin/claude"):
                resp = _complete_via_claude([{"role": "user", "content": "hi"}], tools=[TOOL_LOOKUP])
        msg = resp.choices[0].message
        assert msg.content == "plain answer"
        assert msg.tool_calls == []
        assert resp.choices[0].finish_reason == "stop"

    def test_result_string_is_read_when_structured_output_is_missing(self, monkeypatch: pytest.MonkeyPatch):
        stdout = json.dumps({"is_error": False, "result": json.dumps({"text": "from result", "tool_calls": []})})
        fake, _ = _claude_run(stdout)
        with patch(RUN, side_effect=fake):
            with patch(WHICH, return_value="/usr/bin/claude"):
                resp = _complete_via_claude([{"role": "user", "content": "hi"}], tools=[TOOL_LOOKUP])
        assert resp.choices[0].message.content == "from result"

    def test_one_tool_gets_one_object_schema(self, monkeypatch: pytest.MonkeyPatch):
        fake, seen = _claude_run(_claude_structured({"text": "", "tool_calls": []}))
        with patch(RUN, side_effect=fake):
            with patch(WHICH, return_value="/usr/bin/claude"):
                _complete_via_claude([{"role": "user", "content": "hi"}], tools=[TOOL_LOOKUP])
        schema = _schema_of(seen)
        assert schema["required"] == ["text", "tool_calls"]
        arr = schema["properties"]["tool_calls"]
        assert "minItems" not in arr
        item = arr["items"]
        assert item["required"] == ["name", "arguments"]
        assert item["additionalProperties"] is False
        assert item["properties"]["name"] == {"type": "string", "enum": ["lookup"]}
        assert item["properties"]["arguments"] == TOOL_LOOKUP["function"]["parameters"]

    def test_system_prompt_lists_the_tool_and_the_caller_rules(self, monkeypatch: pytest.MonkeyPatch):
        fake, seen = _claude_run(_claude_structured({"text": "", "tool_calls": []}))
        with patch(RUN, side_effect=fake):
            with patch(WHICH, return_value="/usr/bin/claude"):
                _complete_via_claude([{"role": "user", "content": "hi"}], tools=[TOOL_LOOKUP])
        system = seen["cmd"][seen["cmd"].index("--system-prompt") + 1]
        assert "lookup" in system and "Look up a term in the glossary." in system
        assert "run by the caller" in system
        assert "leave text empty" in system

    def test_several_tools_give_an_anyof_of_one_object_each(self, monkeypatch: pytest.MonkeyPatch):
        fake, seen = _claude_run(_claude_structured({"text": "", "tool_calls": []}))
        with patch(RUN, side_effect=fake):
            with patch(WHICH, return_value="/usr/bin/claude"):
                _complete_via_claude([{"role": "user", "content": "hi"}],
                                     tools=[TOOL_LOOKUP, TOOL_OTHER])
        item = _schema_of(seen)["properties"]["tool_calls"]["items"]
        assert [v["properties"]["name"]["enum"] for v in item["anyOf"]] == [["lookup"], ["other"]]
        assert item["anyOf"][1]["properties"]["arguments"] == {"type": "object"}

    def test_forced_tool_offers_only_that_tool_and_needs_a_call(self, monkeypatch: pytest.MonkeyPatch):
        fake, seen = _claude_run(_claude_structured({"text": "", "tool_calls": []}))
        forced = {"type": "function", "function": {"name": "other"}}
        with patch(RUN, side_effect=fake):
            with patch(WHICH, return_value="/usr/bin/claude"):
                _complete_via_claude([{"role": "user", "content": "hi"}],
                                     tools=[TOOL_LOOKUP, TOOL_OTHER], tool_choice=forced)
        arr = _schema_of(seen)["properties"]["tool_calls"]
        assert arr["minItems"] == 1
        assert arr["items"]["properties"]["name"] == {"type": "string", "enum": ["other"]}
        system = seen["cmd"][seen["cmd"].index("--system-prompt") + 1]
        assert "- lookup" not in system

    def test_required_choice_needs_a_call(self, monkeypatch: pytest.MonkeyPatch):
        fake, seen = _claude_run(_claude_structured({"text": "", "tool_calls": []}))
        with patch(RUN, side_effect=fake):
            with patch(WHICH, return_value="/usr/bin/claude"):
                _complete_via_claude([{"role": "user", "content": "hi"}],
                                     tools=[TOOL_LOOKUP, TOOL_OTHER], tool_choice="required")
        arr = _schema_of(seen)["properties"]["tool_calls"]
        assert arr["minItems"] == 1
        assert len(arr["items"]["anyOf"]) == 2

    def test_tool_choice_none_sends_no_schema(self, monkeypatch: pytest.MonkeyPatch):
        fake, seen = _claude_run(_claude_json("plain"))
        with patch(RUN, side_effect=fake):
            with patch(WHICH, return_value="/usr/bin/claude"):
                resp = _complete_via_claude([{"role": "user", "content": "hi"}],
                                            tools=[TOOL_LOOKUP], tool_choice="none")
        assert "--json-schema" not in seen["cmd"]
        assert resp.choices[0].message.content == "plain"


class TestToolHistoryRendersAsText:
    def test_plain_path_renders_calls_and_results(self, monkeypatch: pytest.MonkeyPatch):
        fake, seen = _claude_run(_claude_json("ok"))
        messages = [
            {"role": "user", "content": "Find ACME"},
            {"role": "assistant", "content": None, "tool_calls": [
                {"id": "call_1", "type": "function",
                 "function": {"name": "lookup", "arguments": '{"q": "ACME"}'}}]},
            {"role": "tool", "tool_call_id": "call_1", "content": "ACME Ltd"},
        ]
        with patch(RUN, side_effect=fake):
            with patch(WHICH, return_value="/usr/bin/claude"):
                _complete_via_claude(messages)
        assert seen["input"] == (
            'User: Find ACME\n\nAssistant:\n[called tool lookup with {"q": "ACME"}]'
            "\n\nTool result (lookup): ACME Ltd"
        )

    def test_call_objects_keep_their_text_and_an_unnamed_result_is_tool(self, monkeypatch: pytest.MonkeyPatch):
        fake, seen = _claude_run(_claude_json("ok"))
        call = SimpleNamespace(id="c2", type="function",
                               function=SimpleNamespace(name="lookup", arguments={"q": "X"}))
        messages = [
            {"role": "user", "content": "Go"},
            {"role": "assistant", "content": "Let me check.", "tool_calls": [call]},
            {"role": "tool", "tool_call_id": "unknown", "content": "7"},
        ]
        with patch(RUN, side_effect=fake):
            with patch(WHICH, return_value="/usr/bin/claude"):
                _complete_via_claude(messages)
        assert seen["input"] == (
            'User: Go\n\nAssistant: Let me check.\n[called tool lookup with {"q": "X"}]'
            "\n\nTool result (tool): 7"
        )

    def test_media_path_renders_calls_as_text_parts(self, monkeypatch: pytest.MonkeyPatch):
        result = {"type": "result", "result": "ok", "is_error": False,
                  "usage": {"input_tokens": 1, "output_tokens": 1}}
        fake, seen = _claude_run(json.dumps(result) + "\n")
        messages = [
            {"role": "user", "content": [{"type": "image_url",
                                          "image_url": {"url": "data:image/png;base64,iVBORw0KGgo="}}]},
            {"role": "assistant", "content": None, "tool_calls": [
                {"id": "c1", "type": "function", "function": {"name": "lookup", "arguments": '{"q":1}'}}]},
            {"role": "tool", "tool_call_id": "c1", "name": "lookup", "content": "7"},
        ]
        with patch(RUN, side_effect=fake):
            with patch(WHICH, return_value="/usr/bin/claude"):
                _complete_via_claude(messages)
        sent = json.loads(seen["input"])
        assert sent["message"]["content"] == [
            {"type": "text", "text": "User:"},
            {"type": "image", "source": {"type": "base64", "media_type": "image/png",
                                         "data": "iVBORw0KGgo="}},
            {"type": "text", "text": "Assistant:"},
            {"type": "text", "text": '[called tool lookup with {"q":1}]'},
            {"type": "text", "text": "Tool result (lookup):"},
            {"type": "text", "text": "7"},
        ]


class TestClaudeLimitReachesDeepSeek:
    def _setup(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str = "deepseek") -> None:
        monkeypatch.setenv("OPENCODE_API_KEY", "sk-go")
        monkeypatch.setenv("AGENTKIT_LLM_FALLBACK", mode)
        monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-personal")
        monkeypatch.delenv("DEEPSEEK_API_BASE", raising=False)
        monkeypatch.setattr("agentkit.llm._litellm._AUTH_PATH", tmp_path / "nonexistent.json")

    def test_complete_on_smart_answers_on_deepseek_pro(self, tmp_path: Path,
                                                       monkeypatch: pytest.MonkeyPatch, capsys):
        self._setup(tmp_path, monkeypatch)
        fake, _ = _claude_run(_claude_error_stdout(LIMIT_TEXT, status=429), returncode=1)
        calls: list = []
        answer = _mock_response("from deepseek", prompt_tokens=1000, completion_tokens=500, total_tokens=1500)
        records: list[dict] = []
        with patch(POST, side_effect=_go_down(calls, answer)):
            with patch(RUN, side_effect=fake):
                with patch(WHICH, return_value="/usr/bin/claude"):
                    out = complete([{"role": "user", "content": "hi"}], alias="smart",
                                   log_fn=records.append)
        assert out == "from deepseek"
        assert len(calls) == 2
        ds = calls[1]
        assert ds["api_base"] == "https://api.deepseek.com/v1"
        assert ds["api_key"] == "sk-personal"
        assert ds["model"] == "deepseek-v4-pro"
        assert records[0]["model"] == "deepseek-api/deepseek-v4-pro"
        assert records[0]["cost_usd"] > 0
        assert records[0]["error"] is None
        assert DEEPSEEK_LINE in capsys.readouterr().err.splitlines()

    def test_complete_with_tools_on_fast_answers_on_deepseek_flash(self, tmp_path: Path,
                                                                   monkeypatch: pytest.MonkeyPatch, capsys):
        self._setup(tmp_path, monkeypatch)
        fake, _ = _claude_run(_claude_error_stdout(LIMIT_TEXT, status=None), returncode=1)
        calls: list = []
        call = SimpleNamespace(id="c9", type="function",
                               function=SimpleNamespace(name="lookup", arguments='{"q": "ACME"}'))
        answer = _mock_response("", prompt_tokens=100, completion_tokens=20, total_tokens=120,
                                tool_calls=[call])
        with patch(POST, side_effect=_go_down(calls, answer)):
            with patch(RUN, side_effect=fake):
                with patch(WHICH, return_value="/usr/bin/claude"):
                    resp = complete_with_tools([{"role": "user", "content": "find"}],
                                               tools=[TOOL_LOOKUP], alias="fast")
        ds = calls[1]
        assert ds["model"] == "deepseek-flash"
        assert ds["api_base"] == "https://api.deepseek.com/v1"
        assert ds["tools"] == [TOOL_LOOKUP] and ds["tool_choice"] == "auto"
        assert resp.model == "deepseek-api/deepseek-flash"
        assert resp.choices[0].message.tool_calls[0].function.name == "lookup"
        assert DEEPSEEK_LINE in capsys.readouterr().err.splitlines()

    @pytest.mark.parametrize("result,status", [
        ("You've hit your limit · resets 5pm", None),
        ("Request rejected", 429),
        ("Claude usage limit reached. Your limit will reset at 5pm.", None),
    ])
    def test_limit_signals_raise_claude_limit_reached(self, result, status):
        assert issubclass(ClaudeLimitReached, LLMError)
        fake, _ = _claude_run(_claude_error_stdout(result, status=status), returncode=1)
        with patch(RUN, side_effect=fake):
            with patch(WHICH, return_value="/usr/bin/claude"):
                with pytest.raises(ClaudeLimitReached):
                    _complete_via_claude([{"role": "user", "content": "hi"}])

    def test_sign_in_expired_does_not_reach_deepseek(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        self._setup(tmp_path, monkeypatch)
        fake, _ = _claude_run(_claude_error_stdout("Invalid API key", status=401), returncode=1)
        calls: list = []
        with patch(POST, side_effect=_go_down(calls, _mock_response("x"))):
            with patch(RUN, side_effect=fake):
                with patch(WHICH, return_value="/usr/bin/claude"):
                    with pytest.raises(LLMError, match="sign-in has expired") as exc:
                        complete([{"role": "user", "content": "hi"}], alias="smart")
        assert len(calls) == 1
        assert "claude auth login" in str(exc.value)
        assert "Go API unavailable" in str(exc.value)

    def test_timeout_does_not_reach_deepseek(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        self._setup(tmp_path, monkeypatch)

        def timeout(*args, **kwargs):
            raise subprocess.TimeoutExpired(cmd="claude", timeout=300)

        calls: list = []
        with patch(POST, side_effect=_go_down(calls, _mock_response("x"))):
            with patch(RUN, side_effect=timeout):
                with patch(WHICH, return_value="/usr/bin/claude"):
                    with pytest.raises(LLMError, match="timed out"):
                        complete([{"role": "user", "content": "hi"}], alias="smart")
        assert len(calls) == 1

    def test_limit_without_deepseek_key_raises_and_names_it(self, tmp_path: Path,
                                                            monkeypatch: pytest.MonkeyPatch, capsys):
        self._setup(tmp_path, monkeypatch)
        monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
        fake, _ = _claude_run(_claude_error_stdout(LIMIT_TEXT, status=429), returncode=1)
        calls: list = []
        with patch(POST, side_effect=_go_down(calls, _mock_response("x"))):
            with patch(RUN, side_effect=fake):
                with patch(WHICH, return_value="/usr/bin/claude"):
                    with pytest.raises(LLMError, match="no DeepSeek key"):
                        complete([{"role": "user", "content": "hi"}], alias="smart")
        assert len(calls) == 1
        assert DEEPSEEK_LINE not in capsys.readouterr().err

    def test_switch_off_never_calls_claude_or_deepseek_for_tools(self, tmp_path: Path,
                                                                 monkeypatch: pytest.MonkeyPatch):
        self._setup(tmp_path, monkeypatch, mode="0")
        hits: list[str] = []

        def never(*args, **kwargs):
            hits.append("called")
            raise AssertionError("switch is off")

        calls: list = []
        with patch(POST, side_effect=_go_down(calls, _mock_response("x"))):
            with patch(RUN, side_effect=never):
                with patch(WHICH, side_effect=never):
                    with pytest.raises(LLMError, match="Go API unavailable"):
                        complete_with_tools([{"role": "user", "content": "hi"}],
                                            tools=[TOOL_LOOKUP], alias="smart")
        assert hits == []
        assert len(calls) == 1

    def test_public_deepseek_key_reader_is_exported(self):
        from agentkit.llm import get_personal_deepseek_key
        from agentkit.llm._litellm import _get_personal_deepseek_key
        assert get_personal_deepseek_key is _get_personal_deepseek_key

    def test_personal_key_reads_auth_block_then_env(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        from agentkit.llm._litellm import _get_personal_deepseek_key
        auth = tmp_path / "auth.json"
        monkeypatch.setattr("agentkit.llm._litellm._AUTH_PATH", auth)
        monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-env")
        assert _get_personal_deepseek_key() == "sk-env"
        auth.write_text(json.dumps({"deepseek": {"key": "sk-block"}}))
        assert _get_personal_deepseek_key() == "sk-block"
        monkeypatch.delenv("DEEPSEEK_API_KEY")
        auth.write_text("{}")
        assert _get_personal_deepseek_key() is None

    def test_usage_sums_cached_prompt_tokens(self, monkeypatch: pytest.MonkeyPatch):
        fake, _ = _claude_run(_claude_json("ok", prompt=10, cache_create=2, cache_read=3, output=5))
        with patch("agentkit.llm._litellm.subprocess.run", side_effect=fake):
            with patch("agentkit.llm._litellm.shutil.which", return_value="/usr/bin/claude"):
                resp = _complete_via_claude([{"role": "user", "content": "hi"}])
        assert resp.usage.prompt_tokens == 15
        assert resp.usage.completion_tokens == 5
        assert resp.usage.total_tokens == 20
        assert resp.model == "claude/claude-haiku-5-5"

    def test_several_messages_become_user_and_assistant_blocks(self, monkeypatch: pytest.MonkeyPatch):
        fake, seen = _claude_run(_claude_json("ok"))
        with patch("agentkit.llm._litellm.subprocess.run", side_effect=fake):
            with patch("agentkit.llm._litellm.shutil.which", return_value="/usr/bin/claude"):
                _complete_via_claude([
                    {"role": "user", "content": "first"},
                    {"role": "assistant", "content": "second"},
                    {"role": "user", "content": "third"},
                ])
        assert seen["input"] == "User: first\n\nAssistant: second\n\nUser: third"

    def test_single_user_message_is_sent_as_is(self, monkeypatch: pytest.MonkeyPatch):
        fake, seen = _claude_run(_claude_json("ok"))
        with patch("agentkit.llm._litellm.subprocess.run", side_effect=fake):
            with patch("agentkit.llm._litellm.shutil.which", return_value="/usr/bin/claude"):
                _complete_via_claude([{"role": "user", "content": "just this"}])
        assert seen["input"] == "just this"
        assert "Answer the request." in seen["cmd"][seen["cmd"].index("--system-prompt") + 1]

    def test_json_mode_adds_the_json_instruction(self, monkeypatch: pytest.MonkeyPatch):
        fake, seen = _claude_run(_claude_json("{}"))
        with patch("agentkit.llm._litellm.subprocess.run", side_effect=fake):
            with patch("agentkit.llm._litellm.shutil.which", return_value="/usr/bin/claude"):
                _complete_via_claude([{"role": "user", "content": "hi"}], json_mode=True)
        system = seen["cmd"][seen["cmd"].index("--system-prompt") + 1]
        assert "one JSON value" in system

    def test_local_bin_claude_used_when_not_on_path(self, tmp_path: Path,
                                                     monkeypatch: pytest.MonkeyPatch):
        exe = tmp_path / ".local" / "bin" / "claude"
        exe.parent.mkdir(parents=True)
        exe.write_text("#!/bin/sh\n")
        monkeypatch.setenv("HOME", str(tmp_path))
        fake, seen = _claude_run(_claude_json("ok"))
        with patch("agentkit.llm._litellm.shutil.which", return_value=None):
            with patch("agentkit.llm._litellm.subprocess.run", side_effect=fake):
                _complete_via_claude([{"role": "user", "content": "hi"}])
        assert seen["cmd"][0] == str(exe)

    def test_missing_claude_raises(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setenv("HOME", str(tmp_path))
        with patch("agentkit.llm._litellm.shutil.which", return_value=None):
            with pytest.raises(LLMError, match="claude command not found"):
                _complete_via_claude([{"role": "user", "content": "hi"}])


class TestBuildKwargsIgnoresPersonalDeepSeekKey:
    def test_build_kwargs_ignores_a_personal_deepseek_key(self, tmp_path: Path,
                                                          monkeypatch: pytest.MonkeyPatch):
        monkeypatch.delenv("OPENCODE_API_KEY", raising=False)
        monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-personal")
        auth = tmp_path / "auth.json"
        auth.write_text(json.dumps({"deepseek": {"key": "sk-personal"}}))
        monkeypatch.setattr("agentkit.llm._litellm._AUTH_PATH", auth)
        with pytest.raises(LLMError):
            _build_completion_kwargs(
                model="deepseek/deepseek-v4-flash",
                alias="fast",
                messages=[{"role": "user", "content": "x"}],
                max_tokens=100,
                temperature=0.5,
            )


@pytest.fixture(autouse=True)
def _no_real_sleep(monkeypatch: pytest.MonkeyPatch):
    """No test may really sleep: the waiting tests replace time.sleep with the fake clock.
    AGENTKIT_LLM_FALLBACK is unset here, so the default is what each test sees."""
    def refuse(seconds):
        raise AssertionError(f"a test tried to sleep {seconds} s")
    monkeypatch.setattr("agentkit.llm._litellm.time.sleep", refuse)
    monkeypatch.delenv("AGENTKIT_LLM_FALLBACK", raising=False)


class FakeClock:
    """Stands in for time.time and time.sleep: a sleep advances the clock at once."""

    def __init__(self) -> None:
        self.now = 1_000_000.0
        self.sleeps: list[float] = []

    def time(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> FakeClock:
    fake = FakeClock()
    monkeypatch.setattr("agentkit.llm._litellm.time.time", fake.time)
    monkeypatch.setattr("agentkit.llm._litellm.time.sleep", fake.sleep)
    return fake


def _claude_replies(*replies):
    """Each `claude -p` call gets the next (stdout, returncode) pair, in order."""
    seen: dict[str, Any] = {"calls": 0}

    def fake_run(cmd, **kwargs):
        stdout, returncode = replies[seen["calls"]]
        seen["calls"] += 1
        return SimpleNamespace(returncode=returncode, stdout=stdout, stderr="")

    return fake_run, seen


def _go_down_billing_refused(calls: list):
    """A _post_completion stand-in: Go is down; any call to the DeepSeek API fails the test."""
    def fake(**kwargs):
        calls.append(kwargs)
        if kwargs["api_base"].startswith("https://api.deepseek.com"):
            raise AssertionError("the DeepSeek API was called without approval")
        raise RuntimeError("Go API unavailable")
    return fake


def _no_deepseek_call(calls: list) -> bool:
    return all(not c["api_base"].startswith("https://api.deepseek.com") for c in calls)


class TestClaudeLimitWaits:
    def _setup(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, value: str | None) -> None:
        monkeypatch.setenv("OPENCODE_API_KEY", "sk-go")
        monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-personal")
        monkeypatch.delenv("DEEPSEEK_API_BASE", raising=False)
        monkeypatch.setattr("agentkit.llm._litellm._AUTH_PATH", tmp_path / "nonexistent.json")
        if value is not None:
            monkeypatch.setenv("AGENTKIT_LLM_FALLBACK", value)

    def test_default_waits_until_haiku_answers_and_never_bills(self, tmp_path: Path,
                                                               monkeypatch: pytest.MonkeyPatch,
                                                               clock: FakeClock, capsys):
        self._setup(tmp_path, monkeypatch, None)
        limit = _claude_error_stdout(LIMIT_TEXT, status=429)
        fake, seen = _claude_replies((limit, 1), (limit, 1), (_claude_json("from haiku"), 0))
        calls: list = []
        with patch(POST, side_effect=_go_down_billing_refused(calls)):
            with patch(RUN, side_effect=fake):
                with patch(WHICH, return_value="/usr/bin/claude"):
                    out = complete([{"role": "user", "content": "hi"}], alias="smart")
        assert out == "from haiku"
        assert seen["calls"] == 3
        assert clock.sleeps == [600, 600]
        assert _no_deepseek_call(calls)
        lines = capsys.readouterr().err.splitlines()
        assert [line for line in lines if line.startswith("agentkit: Claude's usage limit is reached")] == [WAIT_LINE]
        assert LIFTED_LINE in lines

    @pytest.mark.parametrize("value", [None, "", "1", "true", "haiku", "deepseek-please"])
    def test_any_other_value_waits(self, value, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                   clock: FakeClock):
        self._setup(tmp_path, monkeypatch, value)
        fake, _ = _claude_replies((_claude_error_stdout(LIMIT_TEXT, status=429), 1),
                                  (_claude_json("from haiku"), 0))
        calls: list = []
        with patch(POST, side_effect=_go_down_billing_refused(calls)):
            with patch(RUN, side_effect=fake):
                with patch(WHICH, return_value="/usr/bin/claude"):
                    out = complete([{"role": "user", "content": "hi"}], alias="smart")
        assert out == "from haiku"
        assert clock.sleeps == [600]
        assert _no_deepseek_call(calls)

    @pytest.mark.parametrize("value", ["deepseek", " DeepSeek "])
    def test_approved_value_bills_deepseek_at_once_without_waiting(self, value, tmp_path: Path,
                                                                   monkeypatch: pytest.MonkeyPatch,
                                                                   clock: FakeClock, capsys):
        self._setup(tmp_path, monkeypatch, value)
        fake, seen = _claude_replies((_claude_error_stdout(LIMIT_TEXT, status=429), 1))
        calls: list = []
        with patch(POST, side_effect=_go_down(calls, _mock_response("from deepseek"))):
            with patch(RUN, side_effect=fake):
                with patch(WHICH, return_value="/usr/bin/claude"):
                    out = complete([{"role": "user", "content": "hi"}], alias="smart")
        assert out == "from deepseek"
        assert seen["calls"] == 1
        assert clock.sleeps == []
        assert calls[1]["api_base"] == "https://api.deepseek.com/v1"
        assert DEEPSEEK_LINE in capsys.readouterr().err.splitlines()

    def test_complete_with_tools_default_waits_and_never_bills(self, tmp_path: Path,
                                                               monkeypatch: pytest.MonkeyPatch,
                                                               clock: FakeClock):
        self._setup(tmp_path, monkeypatch, None)
        fake, _ = _claude_replies(
            (_claude_error_stdout(LIMIT_TEXT, status=429), 1),
            (_claude_structured({"text": "", "tool_calls": [{"name": "lookup", "arguments": {"q": "x"}}]}), 0),
        )
        calls: list = []
        with patch(POST, side_effect=_go_down_billing_refused(calls)):
            with patch(RUN, side_effect=fake):
                with patch(WHICH, return_value="/usr/bin/claude"):
                    resp = complete_with_tools([{"role": "user", "content": "x"}],
                                               tools=[TOOL_LOOKUP], alias="fast")
        assert resp.choices[0].message.tool_calls[0].function.name == "lookup"
        assert clock.sleeps == [600]
        assert _no_deepseek_call(calls)

    def test_wait_ends_after_eight_days_with_both_failures(self, tmp_path: Path,
                                                           monkeypatch: pytest.MonkeyPatch,
                                                           clock: FakeClock):
        self._setup(tmp_path, monkeypatch, None)
        fake, _ = _claude_run(_claude_error_stdout(LIMIT_TEXT, status=429), returncode=1)
        calls: list = []
        with patch(POST, side_effect=_go_down_billing_refused(calls)):
            with patch(RUN, side_effect=fake):
                with patch(WHICH, return_value="/usr/bin/claude"):
                    with pytest.raises(LLMError, match="8 days") as exc:
                        complete([{"role": "user", "content": "hi"}], alias="smart")
        assert "OpenCode Go failed" in str(exc.value)
        assert "Claude Haiku fallback failed" in str(exc.value)
        assert clock.sleeps == [600] * (8 * 24 * 3600 // 600)
        assert _no_deepseek_call(calls)

    def test_another_failure_while_waiting_raises_and_stays_off_deepseek(self, tmp_path: Path,
                                                                         monkeypatch: pytest.MonkeyPatch,
                                                                         clock: FakeClock):
        self._setup(tmp_path, monkeypatch, None)
        fake, _ = _claude_replies(
            (_claude_error_stdout(LIMIT_TEXT, status=429), 1),
            (_claude_error_stdout("Request rejected", status=None), 1),
        )
        calls: list = []
        with patch(POST, side_effect=_go_down_billing_refused(calls)):
            with patch(RUN, side_effect=fake):
                with patch(WHICH, return_value="/usr/bin/claude"):
                    with pytest.raises(LLMError, match="Claude Haiku fallback failed") as exc:
                        complete([{"role": "user", "content": "hi"}], alias="smart")
        assert clock.sleeps == [600]
        assert "DeepSeek" not in str(exc.value)
        assert _no_deepseek_call(calls)

    @pytest.mark.parametrize("value", [None, "1", "haiku"])
    def test_deepseek_helper_refuses_without_approval_before_reading_the_key(
        self, value, monkeypatch: pytest.MonkeyPatch
    ):
        if value is not None:
            monkeypatch.setenv("AGENTKIT_LLM_FALLBACK", value)

        def key_read():
            raise AssertionError("the DeepSeek key was read without approval")

        monkeypatch.setattr("agentkit.llm._litellm.get_personal_deepseek_key", key_read)
        with patch(POST, side_effect=AssertionError("the DeepSeek API was called")):
            with pytest.raises(LLMError, match="AGENTKIT_LLM_FALLBACK=deepseek"):
                _complete_via_deepseek("deepseek/deepseek-v4-pro", [{"role": "user", "content": "hi"}],
                                       max_tokens=10, temperature=0.3)


class TestOtherLimitsAreNotTheUsageLimit:
    @pytest.mark.parametrize("text", ["Context limit reached", "Budget limit reached ($1)"])
    def test_another_limit_never_reaches_the_billed_api(self, text: str, monkeypatch: pytest.MonkeyPatch):
        fake, _ = _claude_run(_claude_json(text, is_error=True), returncode=1)
        with patch("agentkit.llm._litellm.subprocess.run", side_effect=fake):
            with patch("agentkit.llm._litellm.shutil.which", return_value="/usr/bin/claude"):
                with pytest.raises(LLMError) as exc:
                    _complete_via_claude([{"role": "user", "content": "hi"}])
        assert type(exc.value) is LLMError


class TestRequestHeaders:
    def test_headers_identify_client_and_session(self):
        headers = _build_headers("sk-test")
        assert headers["Authorization"] == "Bearer sk-test"
        assert headers["User-Agent"].startswith("agentkit/")
        assert headers["x-opencode-session"].startswith("ses_")

    def test_session_id_honours_env_override(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setenv("OPENCODE_SESSION_ID", "ses_custom")
        assert _build_headers("sk")["x-opencode-session"] == "ses_custom"


class TestBuildCompletionKwargs:
    def test_lm_studio_override(self):
        kwargs = _build_completion_kwargs(
            model="openai/local-model",
            alias="local",
            messages=[{"role": "user", "content": "x"}],
            max_tokens=100,
            temperature=0.5,
        )
        assert kwargs["api_base"] == "http://localhost:1234/v1"

    def test_json_mode(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setenv("OPENCODE_API_KEY", "sk-test")
        kwargs = _build_completion_kwargs(
            model="test/model",
            alias="fast",
            messages=[{"role": "user", "content": "x"}],
            max_tokens=100,
            temperature=0.5,
            json_mode=True,
        )
        assert kwargs["response_format"] == {"type": "json_object"}

    def test_go_key_sets_api_base(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setenv("OPENCODE_API_KEY", "sk-go")
        kwargs = _build_completion_kwargs(
            model="deepseek/deepseek-v4-flash",
            alias="fast",
            messages=[{"role": "user", "content": "x"}],
            max_tokens=100,
            temperature=0.5,
        )
        assert kwargs["api_key"] == "sk-go"
        assert "go/v1" in kwargs["api_base"]

    def test_raises_when_no_key(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.delenv("OPENCODE_API_KEY", raising=False)
        monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
        monkeypatch.setattr("agentkit.llm._litellm._AUTH_PATH", tmp_path / "nonexistent.json")
        with pytest.raises(Exception):
            _build_completion_kwargs(
                model="deepseek/deepseek-v4-flash",
                alias="fast",
                messages=[{"role": "user", "content": "x"}],
                max_tokens=100,
                temperature=0.5,
            )


class TestResponseCost:
    def test_returns_float(self):
        with patch("agentkit.llm._litellm._estimate_cost", return_value=0.05):
            assert response_cost_usd(None) == 0.05

    def test_returns_zero_on_error(self):
        with patch("agentkit.llm._litellm._estimate_cost", side_effect=Exception("nope")):
            assert response_cost_usd(None) == 0.0


class TestPublicAuthReaders:
    def test_public_names_are_the_private_impls(self):
        from agentkit.llm import get_go_api_key
        from agentkit.llm._litellm import _get_go_api_key
        assert get_go_api_key is _get_go_api_key


def test_read_stream_assembles_content_tool_calls_and_usage() -> None:
    from agentkit.llm._litellm import _read_stream, _wrap_response
    lines = [
        b'data: {"id":"r1","choices":[{"index":0,"delta":{"role":"assistant","content":"Hel"}}]}\n',
        b"\n",
        b'data: {"id":"r1","choices":[{"index":0,"delta":{"content":"lo"}}]}\n',
        b'data: {"id":"r1","choices":[{"index":0,"delta":{"tool_calls":[{"index":0,"id":"c1","function":{"name":"get","arguments":"{\\"a\\""}}]}}]}\n',
        b'data: {"id":"r1","choices":[{"index":0,"delta":{"tool_calls":[{"index":0,"function":{"arguments":":1}"}}]},"finish_reason":"tool_calls"}]}\n',
        b'data: {"id":"r1","choices":[],"usage":{"prompt_tokens":5,"completion_tokens":7,"total_tokens":12}}\n',
        b"data: [DONE]\n",
    ]
    resp = _wrap_response(_read_stream(lines))
    msg = resp.choices[0].message
    assert msg.content == "Hello"
    assert msg.tool_calls[0].id == "c1" and msg.tool_calls[0].function.name == "get"
    assert msg.tool_calls[0].function.arguments == '{"a":1}'
    assert resp.choices[0].finish_reason == "tool_calls"
    assert resp.usage.total_tokens == 12
