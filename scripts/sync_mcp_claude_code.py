#!/usr/bin/env python3
"""Give Claude Code every MCP server that opencode has (RULES.md rule 257).

The "mcp" block of ~/.config/opencode/opencode.jsonc is the one list of MCP
servers. Each server that is switched on is registered in Claude Code at user scope under
the same name, so a Claude Code session reaches the same tools as opencode.
A server Claude Code already has is left alone, and so is a remote server whose
URL a claude.ai connector already serves: the Evernote connector Chaehan
approved on 2026-12-10 is the same https://mcp.evernote.com/mcp, signed in
once for Claude Code and claude.ai. A server added here is signed in once in
Claude Code (`/mcp`).

Idempotent; link_claude_code.sh calls it. Override the file with OPENCODE_HOME.
"""
import json
import os
import re
import shutil
import subprocess
import sys


def opencode_servers(path):
    text = re.sub(r"^\s*//.*$", "", open(path).read(), flags=re.M)
    return json.loads(text).get("mcp", {})


def add_command(name, server):
    cmd = ["claude", "mcp", "add", "--scope", "user", name]
    if server.get("type") == "remote":
        cmd[5:5] = ["--transport", "http"]
        cmd.append(server["url"])
        for key, value in server.get("headers", {}).items():
            cmd += ["--header", f"{key}: {value}"]
        return cmd
    for key, value in server.get("environment", {}).items():
        cmd += ["-e", f"{key}={value}"]
    return cmd + ["--"] + list(server["command"])


def main():
    home = os.environ.get("OPENCODE_HOME", os.path.expanduser("~/.config/opencode"))
    path = os.path.join(home, "opencode.jsonc")
    if not os.path.isfile(path) or not shutil.which("claude"):
        print("mcp:      skipped (no opencode.jsonc or no claude CLI)")
        return 0
    listed = subprocess.run(["claude", "mcp", "list"], capture_output=True, text=True).stdout
    connector_urls = set(re.findall(r"^claude\.ai [^:]+: (\S+)", listed, flags=re.M))
    for name, server in opencode_servers(path).items():
        if server.get("enabled") is False:
            continue
        if server.get("url") in connector_urls:
            print(f"mcp:      {name} served by a claude.ai connector")
            continue
        known = subprocess.run(["claude", "mcp", "get", name], capture_output=True)
        if known.returncode == 0:
            print(f"mcp:      {name} already in Claude Code")
            continue
        added = subprocess.run(add_command(name, server), capture_output=True, text=True)
        if added.returncode != 0:
            print(f"mcp:      {name} not added: {added.stderr.strip() or added.stdout.strip()}",
                  file=sys.stderr)
            return 1
        print(f"mcp:      {name} added to Claude Code (user scope)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
