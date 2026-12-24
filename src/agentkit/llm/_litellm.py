"""Cloud LLM abstraction via direct HTTP to OpenAI-compatible endpoints.

All endpoints (opencode go proxy, LM Studio) speak the OpenAI chat
completions API format, so litellm's multi-provider normalization is not
needed. Uses stdlib urllib.request instead. When OpenCode Go fails or has no
key, the cloud route falls back to Claude Haiku through the Claude Code
command line on Chaehan's Claude plan, never through an Anthropic API key.
When Claude's usage limit is reached, the call waits until the limit lifts.
The DeepSeek API with Chaehan's own key bills per call, so it answers only in
a run that Chaehan approved with AGENTKIT_LLM_FALLBACK=deepseek.
AGENTKIT_LLM_FALLBACK=0 turns the chain off.

For local MLX models see ``agentkit.llm.mlx``.
"""
from __future__ import annotations

import http.client
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable

from agentkit.core import LLMError

# ---------------------------------------------------------------------------
# Default model aliases (overridable per project)
# ---------------------------------------------------------------------------

DEFAULT_MODEL_ALIASES: dict[str, str] = {
    "fast": "deepseek/deepseek-v4-flash",
    "smart": "deepseek/deepseek-v4-pro",
    "local": "openai/local-model",
    "local_smart": "openai/local-model",
}

# Aliases routed through OpenCode Go API (OpenAI-compatible endpoint)
_GO_API_ALIASES = frozenset({"fast", "smart"})

# LM Studio defaults for local aliases
_LM_STUDIO_BASE_URL = os.environ.get("LM_STUDIO_BASE_URL", "http://localhost:1234/v1")
_LOCAL_MODEL_DEFAULT = "mlx-community/Qwen3.5-4B-MLX-4bit"

# Claude Code fallback on Chaehan's Claude plan (no Anthropic API key)
CLAUDE_FALLBACK_MODEL = "claude-haiku-5-5"
_CLAUDE_TIMEOUT_S = 300
# The Claude Code sandbox reaches the network only through the proxy variables:
# without them `claude` hung until the 300 s limit (2 s with them, measured
# 2026-12-24). ANTHROPIC_* stays out so no API key can bill a call.
_CLAUDE_ENV_KEYS = (
    "HOME", "USER", "LOGNAME", "SHELL", "PATH", "LANG", "TMPDIR", "TERM",
    "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "ALL_PROXY",
    "https_proxy", "http_proxy", "no_proxy", "all_proxy",
    "NODE_EXTRA_CA_CERTS", "SSL_CERT_FILE",
)
_IMAGE_MEDIA_TYPES = ("image/png", "image/jpeg", "image/gif", "image/webp")

# ---------------------------------------------------------------------------
# Auth resolution
# ---------------------------------------------------------------------------

_AUTH_PATH = Path.home() / ".local" / "share" / "opencode" / "auth.json"


def _read_auth_json() -> dict:
    if not _AUTH_PATH.is_file():
        return {}
    try:
        return json.loads(_AUTH_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def _get_go_api_key() -> str | None:
    """Return the OpenCode Go API subscription key, or ``None`` if unavailable.

    Priority:
    1. ``OPENCODE_API_KEY`` env var
    2. auth.json -> ``opencode``, ``opencode-go``, ``zen``, ``opencode-zen`` blocks
    """
    key = os.environ.get("OPENCODE_API_KEY", "").strip()
    if key:
        return key

    data = _read_auth_json()
    for block in ("opencode", "opencode-go", "zen", "opencode-zen"):
        entry = data.get(block)
        if isinstance(entry, dict):
            k = entry.get("key") or entry.get("apiKey")
            if isinstance(k, str) and k.strip():
                return k.strip()
    return None


# Public alias (consumers import this instead of re-implementing auth readers)
get_go_api_key = _get_go_api_key


def _get_personal_deepseek_key() -> str | None:
    """Return Chaehan's own DeepSeek API key, or ``None`` if unavailable.

    Priority: auth.json -> ``deepseek`` -> ``key``, then the ``DEEPSEEK_API_KEY`` env var.
    """
    entry = _read_auth_json().get("deepseek")
    if isinstance(entry, dict):
        k = entry.get("key")
        if isinstance(k, str) and k.strip():
            return k.strip()
    return os.environ.get("DEEPSEEK_API_KEY", "").strip() or None


# Public alias, as for get_go_api_key
get_personal_deepseek_key = _get_personal_deepseek_key


# ---------------------------------------------------------------------------
# Model alias resolution
# ---------------------------------------------------------------------------

def resolve_model(
    alias: str,
    *,
    aliases: dict[str, str] | None = None,
) -> str:
    """Resolve a model alias to a provider model ID.

    Environment variable ``{ALIAS.upper()}_MODEL`` overrides the alias lookup.
    If *aliases* is provided it is used instead of ``DEFAULT_MODEL_ALIASES``.
    """
    alias_map = aliases or DEFAULT_MODEL_ALIASES
    env_key = f"{alias.upper()}_MODEL"
    env_val = os.environ.get(env_key, "").strip()
    if env_val:
        return env_val
    return alias_map.get(alias, alias)


# ---------------------------------------------------------------------------
# HTTP transport (mockable seam)
# ---------------------------------------------------------------------------

_HTTP_TIMEOUT_S = 120  # per read: with streaming, the longest gap between two chunks

# Stream every request. A non-streamed answer sends no byte until the model has
# finished, and the Claude Code sandbox proxy cut such answers after minutes of
# silence (IncompleteRead, 2026-11-05). AGENTKIT_LLM_STREAM=0 turns it off.
_STREAM = os.environ.get("AGENTKIT_LLM_STREAM", "1") != "0"

# OpenCode Go (https://opencode.ai/docs/go/) sits behind Cloudflare and rejects
# generic HTTP-library user agents (urllib's default yields ``403 error code: 1010``).
# The docs require a self-identifying client UA plus a stable ``x-opencode-session``
# per conversation for routing and prompt caching.
_USER_AGENT = "agentkit/1.0"
_PROCESS_SESSION_ID = "ses_" + uuid.uuid4().hex[:24]


def _session_id() -> str:
    """Return a stable OpenCode session id.

    Honours ``OPENCODE_SESSION_ID`` when set; otherwise uses a per-process id so
    all calls from one run share a session without a caller-managed conversation.
    """
    sid = os.environ.get("OPENCODE_SESSION_ID", "").strip()
    return sid or _PROCESS_SESSION_ID


def _build_headers(api_key: str) -> dict[str, str]:
    """Build request headers, including the Go-required UA and session id."""
    return {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {api_key}",
        "User-Agent": _USER_AGENT,
        "x-opencode-session": _session_id(),
    }


def _strip_provider_prefix(model: str) -> str:
    """Strip litellm-style provider prefix (e.g. 'deepseek/deepseek-v4-flash' -> 'deepseek-v4-flash')."""
    if "/" in model:
        return model.split("/", 1)[1]
    return model


def _wrap_tool_calls(tool_calls: list | None) -> list:
    if not tool_calls:
        return []
    result = []
    for tc in tool_calls:
        if isinstance(tc, dict):
            fn = tc.get("function", {})
            result.append(SimpleNamespace(
                id=tc.get("id", ""),
                type=tc.get("type", "function"),
                function=SimpleNamespace(
                    name=fn.get("name", ""),
                    arguments=fn.get("arguments", ""),
                ),
            ))
        else:
            result.append(tc)
    return result


def _wrap_response(data: dict) -> SimpleNamespace:
    """Wrap OpenAI JSON response in SimpleNamespace for attribute access."""
    choices = []
    for c in data.get("choices", []):
        msg = c.get("message", {})
        message = SimpleNamespace(
            role=msg.get("role", "assistant"),
            content=msg.get("content"),
            tool_calls=_wrap_tool_calls(msg.get("tool_calls")),
        )
        choices.append(SimpleNamespace(
            message=message,
            finish_reason=c.get("finish_reason"),
            index=c.get("index", 0),
        ))

    usage_data = data.get("usage") or {}
    usage = SimpleNamespace(
        prompt_tokens=usage_data.get("prompt_tokens", 0),
        completion_tokens=usage_data.get("completion_tokens", 0),
        total_tokens=usage_data.get("total_tokens", 0),
    )

    return SimpleNamespace(choices=choices, usage=usage, id=data.get("id", ""))


def _read_stream(lines: Any) -> dict:
    """Assemble a streamed chat completion (server-sent events) into the non-streamed JSON shape.

    The answer arrives as many small chunks, so bytes flow while the model
    reasons, and a proxy that cuts an idle connection never sees one.
    """
    content: list[str] = []
    tools: dict[int, dict] = {}
    finish, usage, rid = None, None, ""
    for raw in lines:
        line = (raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw).strip()
        if not line.startswith("data:"):
            continue
        payload = line[5:].strip()
        if payload == "[DONE]":
            break
        chunk = json.loads(payload)
        rid = chunk.get("id") or rid
        usage = chunk.get("usage") or usage
        for c in chunk.get("choices") or []:
            delta = c.get("delta") or {}
            if delta.get("content"):
                content.append(delta["content"])
            for tc in delta.get("tool_calls") or []:
                slot = tools.setdefault(tc.get("index", 0), {"id": "", "type": "function",
                                                            "function": {"name": "", "arguments": ""}})
                slot["id"] = tc.get("id") or slot["id"]
                fn = tc.get("function") or {}
                slot["function"]["name"] += fn.get("name") or ""
                slot["function"]["arguments"] += fn.get("arguments") or ""
            finish = c.get("finish_reason") or finish
    message: dict[str, Any] = {"role": "assistant", "content": "".join(content) if content else None}
    if tools:
        message["tool_calls"] = [tools[i] for i in sorted(tools)]
    return {"id": rid, "choices": [{"index": 0, "message": message, "finish_reason": finish}], "usage": usage or {}}


def _post_completion(**kwargs: Any) -> SimpleNamespace:
    """Make an OpenAI-compatible chat completion HTTP request.

    This is the mockable seam for tests. Returns a SimpleNamespace wrapping
    the JSON response with attribute access for .choices, .usage, etc.
    """
    api_base = kwargs.pop("api_base", "https://api.openai.com/v1")
    api_key = kwargs.pop("api_key", "")

    request_model = kwargs.get("model", "")
    kwargs["model"] = _strip_provider_prefix(request_model)

    url = f"{api_base.rstrip('/')}/chat/completions"
    if _STREAM:
        kwargs["stream"] = True
        kwargs.setdefault("stream_options", {"include_usage": True})
    body = json.dumps(kwargs).encode("utf-8")
    headers = _build_headers(api_key)

    req = urllib.request.Request(url, data=body, headers=headers, method="POST")

    try:
        with urllib.request.urlopen(req, timeout=_HTTP_TIMEOUT_S) as resp:
            if "text/event-stream" in resp.headers.get("Content-Type", ""):
                data = _read_stream(resp)
            else:
                data = json.loads(resp.read().decode("utf-8"))
    except http.client.IncompleteRead as e:
        raise RuntimeError(f"Connection cut mid-response after {len(e.partial)} bytes") from e
    except urllib.error.HTTPError as e:
        error_body = e.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {e.code}: {error_body}") from e
    except urllib.error.URLError as e:
        raise RuntimeError(f"Connection failed: {e.reason}") from e

    response = _wrap_response(data)
    response.model = request_model
    return response


# ---------------------------------------------------------------------------
# Cost estimation
# ---------------------------------------------------------------------------

# USD per million tokens: (input_price, output_price).
# Add entries here as needed; unknown models default to 0.0.
_PRICING: dict[str, tuple[float, float]] = {
    "deepseek-api/deepseek-flash": (0.15, 0.60),
    "deepseek-api/deepseek-v4-pro": (0.435, 0.87),
}


def _estimate_cost(model: str, usage: Any) -> float:
    """Estimate USD cost from token counts and model pricing."""
    if usage is None:
        return 0.0
    pricing = _PRICING.get(model)
    if pricing is None:
        return 0.0
    try:
        input_per_token = pricing[0] / 1_000_000
        output_per_token = pricing[1] / 1_000_000
        prompt = getattr(usage, "prompt_tokens", 0) or 0
        completion = getattr(usage, "completion_tokens", 0) or 0
        return float(prompt * input_per_token + completion * output_per_token)
    except Exception:
        return 0.0


# ---------------------------------------------------------------------------
# Core completion
# ---------------------------------------------------------------------------

LogFn = Callable[[dict[str, Any]], None]


def _is_cloud_route(alias: str, model: str) -> bool:
    return alias in _GO_API_ALIASES or "deepseek" in model.lower()


def _strip_json_fence(text: str) -> str:
    """Strip one surrounding ``` or ```json fence."""
    s = text.strip()
    m = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", s, flags=re.S | re.I)
    return m.group(1).strip() if m else s


def _claude_part_text(part: Any) -> str:
    if isinstance(part, str):
        return part
    if not isinstance(part, dict) or part.get("type") != "text":
        kind = part.get("type") if isinstance(part, dict) else type(part).__name__
        raise LLMError(
            f"the Claude Haiku fallback takes text only, not a content part of type {kind!r}"
        )
    return str(part.get("text") or "")


def _claude_content_text(content: Any) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n\n".join(_claude_part_text(p) for p in content)
    raise LLMError(
        f"the Claude Haiku fallback takes text only, not content of type {type(content).__name__}"
    )


def _has_non_text_part(content: Any) -> bool:
    if not isinstance(content, list):
        return False
    for part in content:
        if isinstance(part, str):
            continue
        if isinstance(part, dict) and part.get("type") == "text":
            continue
        return True
    return False


def _stream_part(part: Any) -> dict[str, Any]:
    if isinstance(part, str):
        return {"type": "text", "text": part}
    if not isinstance(part, dict):
        raise LLMError(
            "the Claude Haiku fallback takes text, image and PDF parts only, "
            f"not {type(part).__name__}"
        )
    if part.get("type") == "text":
        return {"type": "text", "text": str(part.get("text") or "")}
    if part.get("type") == "image_url":
        image = part.get("image_url")
        url = image.get("url") if isinstance(image, dict) else image if isinstance(image, str) else None
        if not isinstance(url, str) or not url.startswith("data:"):
            raise LLMError(
                f"the Claude Haiku fallback takes a data URL for image_url, not {url!r}"
            )
        header, sep, data = url.partition(",")
        if not sep:
            raise LLMError("the Claude Haiku fallback takes a base64 data URL for image_url")
        fields = header[len("data:"):].split(";")
        media_type = fields[0].strip().lower()
        if "base64" not in [f.strip().lower() for f in fields[1:]]:
            raise LLMError("the Claude Haiku fallback takes a base64 data URL for image_url")
        source = {"type": "base64", "media_type": media_type, "data": data}
        if media_type == "application/pdf":
            return {"type": "document", "source": source}
        if media_type in _IMAGE_MEDIA_TYPES:
            return {"type": "image", "source": source}
        raise LLMError(
            "the Claude Haiku fallback takes only PDF, PNG, JPEG, GIF or WebP data URLs, "
            f"not {media_type!r}"
        )
    raise LLMError(
        "the Claude Haiku fallback takes text, image and PDF parts only, "
        f"not a part of type {part.get('type')!r}"
    )


def _stream_content(content: Any) -> list[dict[str, Any]]:
    if content is None:
        return []
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    if isinstance(content, list):
        return [_stream_part(p) for p in content]
    raise LLMError(
        "the Claude Haiku fallback takes text, image and PDF parts only, "
        f"not content of type {type(content).__name__}"
    )


class ClaudeLimitReached(LLMError):
    """Claude's usage limit on the plan is reached. The call waits for it to lift; only a run
    approved with AGENTKIT_LLM_FALLBACK=deepseek sends it to the DeepSeek API instead.
    ``claude_text`` is Claude's own text for the limit."""

    def __init__(self, message: str, claude_text: str = "") -> None:
        super().__init__(message)
        self.claude_text = claude_text


# The text Claude Code prints when the limit is reached; `claude -p` exits with code 1 then.
_CLAUDE_LIMIT_TEXT = re.compile(r"hit your .{0,20}limit|usage limit reached", re.IGNORECASE)
_DEEPSEEK_NOTICE = ("agentkit: Claude's usage limit is reached; answering on the DeepSeek API, "
                    "which bills per call")
_DEEPSEEK_BASE = "https://api.deepseek.com/v1"
# A limit waits: one try every _LIMIT_RETRY_S, for at most _LIMIT_MAX_WAIT_S of wall-clock
# time (a week is the longest limit Claude sets, and the Mac may sleep meanwhile).
_LIMIT_RETRY_S = 600
_LIMIT_MAX_WAIT_S = 8 * 24 * 3600


def _tool_field(obj: Any, key: str, default: Any = None) -> Any:
    """A key of a dict, or an attribute of an object: tool calls arrive as either."""
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _call_lines(tool_calls: Any) -> list[str]:
    lines = []
    for tc in tool_calls or []:
        fn = _tool_field(tc, "function")
        name = _tool_field(fn, "name") or ""
        args = _tool_field(fn, "arguments")
        if not isinstance(args, str):
            args = json.dumps(args if args is not None else {}, ensure_ascii=False)
        lines.append(f"[called tool {name} with {args}]")
    return lines


def _claude_chat(messages: list[dict[str, Any]]) -> list[tuple[str, Any, list[str]]]:
    """The conversation without its system messages, as (label, content, call lines).

    A tool result is labelled with its tool's name: its own `name`, else the name of
    the call whose id it answers, else "tool".
    """
    names: dict[str, str] = {}
    chat: list[tuple[str, Any, list[str]]] = []
    for m in messages:
        role = str(m.get("role", "user"))
        content = m.get("content")
        calls = m.get("tool_calls") or []
        for tc in calls:
            fn = _tool_field(tc, "function")
            names[str(_tool_field(tc, "id") or "")] = str(_tool_field(fn, "name") or "")
        if role == "tool":
            name = m.get("name") or names.get(str(m.get("tool_call_id") or "")) or "tool"
            chat.append((f"Tool result ({name})", content, []))
        else:
            label = "User" if role == "user" else "Assistant" if role == "assistant" else role.capitalize()
            chat.append((label, content, _call_lines(calls)))
    return chat


def _plain_block(label: str, content: Any, lines: list[str]) -> str:
    body = _claude_content_text(content)
    if not lines:
        return f"{label}: {body}"
    head = f"{label}: {body}" if body else f"{label}:"
    return "\n".join([head, *lines])


def _media_parts(label: str, content: Any, lines: list[str], labelled: bool) -> list[dict[str, Any]]:
    parts: list[dict[str, Any]] = [{"type": "text", "text": f"{label}:"}] if labelled else []
    parts.extend(_stream_content(content))
    if lines:
        parts.append({"type": "text", "text": "\n".join(lines)})
    return parts


def _tool_spec(tool: Any) -> dict[str, Any]:
    """The function part of an OpenAI tool definition ({"type": "function", "function": {...}})."""
    if isinstance(tool, dict):
        return tool.get("function", tool)
    return {}


def _offered_tools(tools: list[dict[str, Any]], tool_choice: Any) -> list[dict[str, Any]]:
    if isinstance(tool_choice, dict):
        wanted = (tool_choice.get("function") or {}).get("name")
        chosen = [t for t in tools if _tool_spec(t).get("name") == wanted]
        if not chosen:
            raise LLMError(f"tool_choice names the tool {wanted!r}, which is not among the tools offered")
        return chosen
    return list(tools)


def _tool_schema(offered: list[dict[str, Any]], tool_choice: Any) -> dict[str, Any]:
    """The JSON schema `claude -p --json-schema` must answer with: a text and the calls to run."""
    variants = []
    for tool in offered:
        fn = _tool_spec(tool)
        variants.append({
            "type": "object",
            "properties": {
                "name": {"type": "string", "enum": [str(fn.get("name", ""))]},
                "arguments": fn.get("parameters") or {"type": "object"},
            },
            "required": ["name", "arguments"],
            "additionalProperties": False,
        })
    item = variants[0] if len(variants) == 1 else {"anyOf": variants}
    calls: dict[str, Any] = {"type": "array", "items": item}
    if tool_choice == "required" or isinstance(tool_choice, dict):
        calls["minItems"] = 1
    return {
        "type": "object",
        "properties": {"text": {"type": "string"}, "tool_calls": calls},
        "required": ["text", "tool_calls"],
    }


def _tool_instructions(offered: list[dict[str, Any]]) -> str:
    listing = "\n".join(
        f"- {_tool_spec(t).get('name')}: {_tool_spec(t).get('description') or 'no description'}"
        for t in offered
    )
    return (
        "Tools for this request:\n" + listing + "\n\n"
        "These tools are run by the caller. To use one, put its name and arguments into "
        "tool_calls and leave text empty. When the task calls for a tool, use it and do not "
        "write the same thing as text. When no tool is needed, put the whole answer into text "
        "and leave tool_calls empty."
    )


def _tool_call_dicts(raw: Any) -> list[dict[str, Any]]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise LLMError("the Claude Haiku fallback returned tool_calls that are not a list")
    calls = []
    for c in raw:
        name = c.get("name") if isinstance(c, dict) else None
        if not isinstance(name, str) or not name:
            raise LLMError(f"the Claude Haiku fallback returned a tool call without a name: {str(c)[:200]}")
        args = c.get("arguments")
        if args is None:
            args = {}
        if not isinstance(args, str):
            args = json.dumps(args, ensure_ascii=False)
        calls.append({
            "id": "call_" + uuid.uuid4().hex[:24],
            "type": "function",
            "function": {"name": name, "arguments": args},
        })
    return calls


def _claude_usage(usage: Any) -> SimpleNamespace:
    usage = usage or {}

    def _int(value: Any) -> int:
        try:
            return int(value or 0)
        except (TypeError, ValueError):
            return 0

    prompt = (_int(usage.get("input_tokens")) + _int(usage.get("cache_creation_input_tokens"))
              + _int(usage.get("cache_read_input_tokens")))
    output = _int(usage.get("output_tokens"))
    return SimpleNamespace(prompt_tokens=prompt, completion_tokens=output, total_tokens=prompt + output)


def _claude_response(content: str | None, tool_calls: list[dict[str, Any]], usage: SimpleNamespace) -> SimpleNamespace:
    message = SimpleNamespace(role="assistant", content=content, tool_calls=_wrap_tool_calls(tool_calls))
    return SimpleNamespace(
        choices=[SimpleNamespace(message=message,
                                 finish_reason="tool_calls" if tool_calls else "stop", index=0)],
        usage=usage,
        model=f"claude/{CLAUDE_FALLBACK_MODEL}",
        id="",
    )


def _complete_via_claude(
    messages: list[dict[str, Any]],
    *,
    json_mode: bool = False,
    tools: list[dict[str, Any]] | None = None,
    tool_choice: Any = "auto",
) -> SimpleNamespace:
    """Complete through `claude -p` on the Claude plan, never an Anthropic API key.

    With tools, and a tool_choice other than "none", Claude answers in a JSON schema:
    a text and the tool calls that the caller runs.
    """
    binary = shutil.which("claude")
    if not binary:
        candidate = Path.home() / ".local" / "bin" / "claude"
        if candidate.exists():
            binary = str(candidate)
    if not binary:
        raise LLMError("claude command not found")

    system_parts: list[str] = []
    chat_messages: list[dict[str, Any]] = []
    for m in messages:
        if str(m.get("role", "user")) == "system":
            system_parts.append(_claude_content_text(m.get("content")))
        else:
            chat_messages.append(m)
    chat = _claude_chat(chat_messages)
    has_media = any(_has_non_text_part(content) for _, content, _ in chat)

    use_tools = bool(tools) and tool_choice != "none"
    offered = _offered_tools(tools or [], tool_choice) if use_tools else []

    system = "\n\n".join(p for p in system_parts if p).strip()
    if not system:
        system = "Answer the request."
    if json_mode:
        system += (
            "\n\nAnswer with one JSON value and nothing else: no code fence, no commentary."
        )
    if use_tools:
        system += "\n\n" + _tool_instructions(offered)

    if has_media:
        content_list: list[dict[str, Any]] = []
        labelled = len(chat) > 1 or (len(chat) == 1 and chat[0][0] != "User")
        for label, content, lines in chat:
            content_list.extend(_media_parts(label, content, lines, labelled))
        prompt: Any = json.dumps(
            {"type": "user", "message": {"role": "user", "content": content_list}},
            ensure_ascii=False,
        ) + "\n"
    elif len(chat) == 1 and chat[0][0] == "User":
        prompt = _claude_content_text(chat[0][1])
    else:
        prompt = "\n\n".join(_plain_block(label, content, lines) for label, content, lines in chat)

    cmd = [
        binary,
        "-p",
        "--model", CLAUDE_FALLBACK_MODEL,
        "--tools", "",
        "--strict-mcp-config",
        "--disable-slash-commands",
        "--setting-sources=",
        "--no-session-persistence",
    ]
    if has_media:
        cmd += ["--input-format", "stream-json", "--verbose", "--output-format", "stream-json"]
    else:
        cmd += ["--output-format", "json"]
    cmd += ["--system-prompt", system]
    if use_tools:
        cmd += ["--json-schema", json.dumps(_tool_schema(offered, tool_choice), ensure_ascii=False)]
    # Only these variables reach the command, so no ANTHROPIC_API_KEY can bill a call.
    env = {k: os.environ[k] for k in _CLAUDE_ENV_KEYS if k in os.environ}
    workdir = tempfile.mkdtemp(prefix="agentkit-claude-")
    try:
        proc = subprocess.run(
            cmd,
            input=prompt,
            capture_output=True,
            text=True,
            cwd=workdir,
            env=env,
            timeout=_CLAUDE_TIMEOUT_S,
        )
    except subprocess.TimeoutExpired as e:
        raise LLMError(
            f"the Claude Haiku fallback timed out after {_CLAUDE_TIMEOUT_S} s"
        ) from e
    except OSError as e:
        raise LLMError(f"the Claude Haiku fallback could not start: {e}") from e
    finally:
        shutil.rmtree(workdir, ignore_errors=True)

    stdout = proc.stdout or ""
    stderr = proc.stderr or ""
    data: dict[str, Any] | None = None
    result_text = ""
    if has_media:
        for raw in stdout.splitlines():
            line = raw.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if isinstance(obj, dict) and obj.get("type") == "result":
                data = obj
                result_text = str(obj.get("result") or "")
    else:
        try:
            parsed = json.loads(stdout)
            if isinstance(parsed, list):
                parsed = parsed[-1] if parsed else None
            if isinstance(parsed, dict):
                data = parsed
                result_text = str(parsed.get("result") or "")
            else:
                raise ValueError("not a JSON object")
        except (ValueError, TypeError):
            data = None

    def detail() -> str:
        return (result_text or stderr or stdout)[:300]

    # `claude -p` exits with code 1 and still prints this JSON, so the limit and the
    # sign-in checks come before the exit code.
    if data is not None and data.get("is_error"):
        status = data.get("api_error_status")
        if status in (429, "429") or _CLAUDE_LIMIT_TEXT.search(result_text):
            raise ClaudeLimitReached(
                f"the Claude Haiku fallback reached Claude's usage limit: {detail()}",
                claude_text=detail(),
            )
        if status in (401, "401"):
            raise LLMError(
                "the Claude Haiku fallback failed: Claude's sign-in has expired (HTTP 401). "
                "A sandboxed command cannot renew it: one `claude -p` call outside the sandbox "
                "renews it, or else run `claude auth login`."
            )
    if proc.returncode != 0:
        raise LLMError(f"the Claude Haiku fallback failed (exit {proc.returncode}): {detail()}")
    if data is None:
        raise LLMError(f"the Claude Haiku fallback returned unparsable output: {detail()}")
    if data.get("is_error"):
        raise LLMError(f"the Claude Haiku fallback errored: {detail()}")

    usage = _claude_usage(data.get("usage"))
    if use_tools:
        obj = data.get("structured_output")
        if not isinstance(obj, dict):
            try:
                obj = json.loads(result_text)
            except ValueError:
                obj = None
        if not isinstance(obj, dict):
            raise LLMError(f"the Claude Haiku fallback returned no tool answer: {detail()}")
        text = str(obj.get("text") or "")
        return _claude_response(text or None, _tool_call_dicts(obj.get("tool_calls")), usage)

    content = _strip_json_fence(result_text) if json_mode else result_text
    return _claude_response(content, [], usage)


def _complete_via_deepseek(
    model: str,
    messages: list[dict[str, Any]],
    *,
    max_tokens: int,
    temperature: float,
    json_mode: bool = False,
    tools: list[dict[str, Any]] | None = None,
    tool_choice: Any = None,
    **extra: Any,
) -> SimpleNamespace:
    """Answer on the DeepSeek API with Chaehan's own key. It bills per call, so it runs only
    in a run that Chaehan approved with AGENTKIT_LLM_FALLBACK=deepseek. Nothing else calls it."""
    _require_deepseek_approval()
    key = get_personal_deepseek_key()
    if not key:
        raise LLMError(
            "no DeepSeek key: set DEEPSEEK_API_KEY, or add a 'deepseek' block with a 'key' "
            "to ~/.local/share/opencode/auth.json"
        )
    # The direct API lists two models: the pro one for the smart alias, flash for the rest.
    api_model = "deepseek-v4-pro" if "pro" in _strip_provider_prefix(model).lower() else "deepseek-flash"
    kwargs: dict[str, Any] = {
        "model": api_model,
        "messages": messages,
        "max_tokens": max_tokens,
        "temperature": temperature,
        **extra,
    }
    if json_mode:
        kwargs["response_format"] = {"type": "json_object"}
    if tools:
        kwargs["tools"] = tools
        kwargs["tool_choice"] = tool_choice if tool_choice is not None else "auto"
    kwargs["api_base"] = os.environ.get("DEEPSEEK_API_BASE") or _DEEPSEEK_BASE
    kwargs["api_key"] = key
    print(_DEEPSEEK_NOTICE, file=sys.stderr)
    resp = _post_completion(**kwargs)
    resp.model = f"deepseek-api/{api_model}"
    return resp


def _deepseek_approved() -> bool:
    """True when Chaehan approved the billed DeepSeek API for this run."""
    return os.environ.get("AGENTKIT_LLM_FALLBACK", "").strip().lower() == "deepseek"


def _require_deepseek_approval() -> None:
    """The gate in front of the billed DeepSeek API; every call to it passes here first."""
    if not _deepseek_approved():
        raise LLMError(
            "the DeepSeek API bills per call and needs Chaehan's approval: "
            "AGENTKIT_LLM_FALLBACK=deepseek"
        )


def _wait_for_claude(claude: Callable[[], Any], go_exc: Exception, limit: ClaudeLimitReached) -> Any:
    """Wait for Claude's usage limit to lift, one try every _LIMIT_RETRY_S, and return the
    first answer. Another failure, or the end of _LIMIT_MAX_WAIT_S, raises LLMError."""
    print(
        f"agentkit: Claude's usage limit is reached ({limit.claude_text}); waiting until it "
        "lifts, one try every 10 minutes. The DeepSeek API bills per call and runs only when "
        "Chaehan approves it.",
        file=sys.stderr,
    )
    started = time.time()
    while True:
        time.sleep(_LIMIT_RETRY_S)
        try:
            answer = claude()
        except ClaudeLimitReached as again:
            if time.time() - started >= _LIMIT_MAX_WAIT_S:
                raise LLMError(
                    f"OpenCode Go failed: {go_exc}; Claude Haiku fallback failed: {again}; "
                    "Claude's usage limit did not lift within 8 days"
                ) from again
            continue
        except Exception as exc:
            raise LLMError(
                f"OpenCode Go failed: {go_exc}; Claude Haiku fallback failed: {exc}"
            ) from exc
        print("agentkit: Claude's usage limit has lifted", file=sys.stderr)
        return answer


def _answer_after_go_failed(
    go_exc: Exception,
    *,
    claude: Callable[[], Any],
    deepseek: Callable[[], Any],
) -> Any:
    """The fallback chain after OpenCode Go failed: Claude Haiku, then the DeepSeek API.

    AGENTKIT_LLM_FALLBACK "0" stops at Go. A usage limit of Claude makes the call wait
    until the limit lifts; only a run approved with AGENTKIT_LLM_FALLBACK=deepseek
    sends it to DeepSeek instead. Any other Claude failure raises at once.
    """
    if os.environ.get("AGENTKIT_LLM_FALLBACK", "").strip().lower() == "0":
        raise LLMError(str(go_exc)) from go_exc
    try:
        return claude()
    except ClaudeLimitReached as limit:
        if not _deepseek_approved():
            return _wait_for_claude(claude, go_exc, limit)
        try:
            return deepseek()
        except Exception as ds_exc:
            raise LLMError(
                f"OpenCode Go failed: {go_exc}; Claude Haiku fallback failed: {limit}; "
                f"DeepSeek API failed: {ds_exc}"
            ) from ds_exc
    except Exception as claude_exc:
        raise LLMError(
            f"OpenCode Go failed: {go_exc}; Claude Haiku fallback failed: {claude_exc}"
        ) from claude_exc


def complete(
    messages: list[dict[str, Any]],
    alias: str = "smart",
    *,
    max_tokens: int = 2000,
    temperature: float = 0.3,
    json_mode: bool = False,
    aliases: dict[str, str] | None = None,
    log_fn: LogFn | None = None,
    **extra_kwargs: Any,
) -> str:
    """Send a chat completion request. Returns the response text.

    Cloud models answer through the OpenCode Go subscription. When Go refuses or has
    no key, the chain is Claude Haiku (`claude -p` on the Claude plan). When Claude's
    usage limit is reached, the call waits until it lifts, one try every 10 minutes.
    The DeepSeek API with Chaehan's own key bills per call, so it answers only in a run
    approved with AGENTKIT_LLM_FALLBACK=deepseek. AGENTKIT_LLM_FALLBACK "0" turns the
    chain off. Local aliases never fall back.

    Args:
        messages: Chat messages in OpenAI format.
        alias: Model alias (``fast``, ``smart``, ``local``, etc.).
        max_tokens: Maximum tokens to generate.
        temperature: Sampling temperature (0.0-1.0).
        json_mode: If True, request JSON object response format.
        aliases: Override ``DEFAULT_MODEL_ALIASES`` per project.
        log_fn: Optional callback ``log_fn(record)`` called after completion.
        **extra_kwargs: Passed directly to the API as JSON body fields.

    Returns:
        Generated text string.

    Raises:
        LLMError: On any HTTP or auth failure.
    """
    model = resolve_model(alias, aliases=aliases)
    t0 = time.perf_counter()
    error_msg: str | None = None
    answering_model = model
    resp: Any = None

    try:
        if _is_cloud_route(alias, model):
            try:
                kwargs = _build_completion_kwargs(
                    model=model,
                    alias=alias,
                    messages=messages,
                    max_tokens=max_tokens,
                    temperature=temperature,
                    json_mode=json_mode,
                    **extra_kwargs,
                )
                resp = _post_completion(**kwargs)
            except Exception as go_exc:
                # Test suites of the repositories that use agentkit reached the real
                # Haiku through unmocked calls on 2026-12-24; AGENTKIT_LLM_FALLBACK=0
                # keeps them off it and raises the OpenCode Go error alone.
                resp = _answer_after_go_failed(
                    go_exc,
                    claude=lambda: _complete_via_claude(messages, json_mode=json_mode),
                    deepseek=lambda: _complete_via_deepseek(
                        model, messages, max_tokens=max_tokens, temperature=temperature,
                        json_mode=json_mode, **extra_kwargs,
                    ),
                )
        else:
            kwargs = _build_completion_kwargs(
                model=model,
                alias=alias,
                messages=messages,
                max_tokens=max_tokens,
                temperature=temperature,
                json_mode=json_mode,
                **extra_kwargs,
            )
            resp = _post_completion(**kwargs)

        answering_model = str(getattr(resp, "model", "") or model)
        content = str(resp.choices[0].message.content or "")
        if not content.strip():
            finish = getattr(resp.choices[0], "finish_reason", None)
            raise LLMError(
                f"LLM returned no content (finish_reason={finish!r}). "
                "If the model is a reasoning model, raise max_tokens so reasoning "
                "and the answer both fit in the output budget."
            )
    except Exception as e:
        error_msg = str(e)
        raise LLMError(error_msg) from e
    finally:
        if log_fn:
            duration_ms = (time.perf_counter() - t0) * 1000
            usage: dict[str, int] = {}
            cost = 0.0
            if error_msg is None:
                try:
                    usage = {
                        "prompt_tokens": getattr(resp.usage, "prompt_tokens", 0) or 0,
                        "completion_tokens": getattr(resp.usage, "completion_tokens", 0) or 0,
                        "total_tokens": getattr(resp.usage, "total_tokens", 0) or 0,
                    }
                except Exception:
                    pass
                try:
                    cost = (
                        0.0
                        if answering_model.startswith("claude/")
                        else _estimate_cost(answering_model, resp.usage)
                    )
                except Exception:
                    pass
            log_fn(
                {
                    "alias": alias,
                    "model": answering_model,
                    "input_tokens": usage.get("prompt_tokens", 0),
                    "output_tokens": usage.get("completion_tokens", 0),
                    "cost_usd": cost,
                    "duration_ms": duration_ms,
                    "error": error_msg,
                }
            )

    return content


def complete_with_tools(
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    tool_choice: str = "auto",
    alias: str = "smart",
    *,
    max_tokens: int = 2000,
    temperature: float = 0.3,
    aliases: dict[str, str] | None = None,
    log_fn: LogFn | None = None,
    **extra_kwargs: Any,
) -> Any:
    """Send a chat completion request with tool definitions.

    Returns the response object (SimpleNamespace with .choices, .usage, .model).
    Cloud aliases follow the same chain as `complete`: OpenCode Go, then Claude
    Haiku, which waits out Claude's usage limit; the DeepSeek API answers only in a
    run approved with AGENTKIT_LLM_FALLBACK=deepseek. Haiku answers the tools as a
    JSON schema and returns the calls in the same shape as the API does.

    Args:
        messages: Chat messages in OpenAI format.
        tools: List of OpenAI function tool definitions.
        tool_choice: ``"auto"``, ``"none"``, ``"required"``, or a specific tool dict.
        alias: Model alias.
        max_tokens: Maximum tokens to generate.
        temperature: Sampling temperature.
        aliases: Override ``DEFAULT_MODEL_ALIASES``.
        log_fn: Optional callback.
        **extra_kwargs: Passed to the API as JSON body fields.

    Returns:
        Response object with the message's text and tool calls.
    """
    model = resolve_model(alias, aliases=aliases)

    try:
        if _is_cloud_route(alias, model):
            try:
                kwargs = _build_completion_kwargs(
                    model=model,
                    alias=alias,
                    messages=messages,
                    max_tokens=max_tokens,
                    temperature=temperature,
                    **extra_kwargs,
                )
                kwargs["tools"] = tools
                kwargs["tool_choice"] = tool_choice
                return _post_completion(**kwargs)
            except Exception as go_exc:
                return _answer_after_go_failed(
                    go_exc,
                    claude=lambda: _complete_via_claude(
                        messages, tools=tools, tool_choice=tool_choice,
                    ),
                    deepseek=lambda: _complete_via_deepseek(
                        model, messages, max_tokens=max_tokens, temperature=temperature,
                        tools=tools, tool_choice=tool_choice, **extra_kwargs,
                    ),
                )
        kwargs = _build_completion_kwargs(
            model=model,
            alias=alias,
            messages=messages,
            max_tokens=max_tokens,
            temperature=temperature,
            **extra_kwargs,
        )
        kwargs["tools"] = tools
        kwargs["tool_choice"] = tool_choice
        return _post_completion(**kwargs)
    except Exception as e:
        raise LLMError(str(e)) from e


def response_cost_usd(response: Any) -> float:
    """Estimate USD cost of a completion response."""
    try:
        model = getattr(response, "model", "")
        usage = getattr(response, "usage", None)
        return _estimate_cost(model, usage)
    except Exception:
        return 0.0


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _build_completion_kwargs(
    *,
    model: str,
    alias: str,
    messages: list[dict[str, Any]],
    max_tokens: int,
    temperature: float,
    json_mode: bool = False,
    **extra: Any,
) -> dict[str, Any]:
    kwargs: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "max_tokens": max_tokens,
        "temperature": temperature,
        **extra,
    }

    if json_mode:
        kwargs["response_format"] = {"type": "json_object"}

    # LM Studio local models
    if alias in ("local", "local_smart"):
        kwargs["api_base"] = _LM_STUDIO_BASE_URL
        kwargs["api_key"] = os.environ.get("LM_STUDIO_API_KEY", "lm-studio")
        return kwargs

    # Cloud models via the OpenCode Go API subscription
    if _is_cloud_route(alias, model):
        go_key = _get_go_api_key()
        if not go_key:
            raise LLMError(
                "No OpenCode Go API key found. Add it under the 'opencode', 'opencode-go', "
                "'zen' or 'opencode-zen' block in ~/.local/share/opencode/auth.json, or set "
                "OPENCODE_API_KEY."
            )
        kwargs["api_key"] = go_key
        kwargs["api_base"] = os.environ.get(
            "OPENCODE_API_BASE", "https://opencode.ai/zen/go/v1"
        )
        return kwargs

    return kwargs
