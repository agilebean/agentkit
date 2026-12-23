"""Tests for agentkit.llm._litellm — alias resolution + auth fallback + HTTP transport (no live API)."""
from __future__ import annotations

import json
import os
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
    _build_completion_kwargs,
    _build_headers,
    _complete_via_claude,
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

    def test_complete_with_tools_without_go_key_raises(self, tmp_path: Path,
                                                       monkeypatch: pytest.MonkeyPatch):
        self._no_go_key(tmp_path, monkeypatch)
        with patch("agentkit.llm._litellm.subprocess.run",
                   side_effect=AssertionError("no Claude for tools")):
            with pytest.raises(LLMError, match="tool"):
                complete_with_tools(
                    [{"role": "user", "content": "x"}],
                    tools=[{"type": "function", "function": {"name": "t"}}],
                    alias="fast",
                )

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


class TestNoPersonalDeepSeekRoute:
    def test_removed_from_module_and_package(self):
        import agentkit.llm as llm
        import agentkit.llm._litellm as lit
        assert not hasattr(lit, "_get_personal_deepseek_key")
        assert not hasattr(lit, "get_personal_deepseek_key")
        assert not hasattr(llm, "get_personal_deepseek_key")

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
