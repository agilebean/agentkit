// reply-gate: opencode's trigger for agentkit's reply gate (scripts/reply_gate.py,
// core 4). The gate itself is that one Python file for both harnesses: which
// reply is read, which replies are left alone, the check, the one rewrite, the
// claim that gates a reply once, and the log. Claude Code calls it from a Stop
// hook in ~/.claude/settings.json; opencode loads no Claude Code hooks, so this
// plugin calls it here, and does only what needs opencode's API.
//
// When a turn succeeds (`session.execution.succeeded`; `session.idle` is
// deprecated in opencode's schema and v2.0.32 never emits it), the plugin
// passes the session's messages to `reply_gate.py --opencode`. Exit 2 carries
// the prompt to send back, its text and metadata, and the plugin sends it into
// the same session. Exit 0 sends nothing. Exit 1 is an error the gate has
// logged. Every turn end is handed over without a wait, so one session's gate
// run never holds up another session's event.
//
// The plugin fails open. What the gate cannot log itself (the gate missing, a
// timeout, a failed read or send) is logged here to the gate's log,
// ~/.cache/agentkit/reply-gate/log.jsonl, and nothing is sent.
//
// A one-shot `opencode run --standalone` stops its private server about 50 ms
// after the reply, before the gate has run, so the gate acts only where the
// server outlives the turn: the background service, the TUI and OpenChamber.

import { Plugin } from "@opencode/plugin"
import { spawn } from "node:child_process"
import { appendFileSync, mkdirSync } from "node:fs"
import { homedir } from "node:os"
import { dirname, join } from "node:path"
import { fileURLToPath } from "node:url"

/** The event that ends a turn that succeeded. */
export const DONE = "session.execution.succeeded"
const TIMEOUT_MS = 20_000

// $HOME first: the runtime caches homedir(), and the gate (Python) reads $HOME too.
const home = () => process.env.HOME || homedir()
const gateScript = () =>
  process.env.REPLY_GATE_SCRIPT || fileURLToPath(new URL("../../scripts/reply_gate.py", import.meta.url))
const logPath = () => process.env.REPLY_GATE_LOG || join(home(), ".cache/agentkit/reply-gate/log.jsonl")
const python = () => process.env.REPLY_GATE_PYTHON || "python3"

type GateResult = { code: number | null; out: string; err: string }

/** One run of `reply_gate.py --opencode`: the session on stdin, the decision in the exit code. */
function runGate(input: string): Promise<GateResult> {
  return new Promise((resolve, reject) => {
    const child = spawn(python(), [gateScript(), "--opencode"], { stdio: ["pipe", "pipe", "pipe"] })
    let out = ""
    let err = ""
    const timer = setTimeout(() => {
      child.kill("SIGKILL")
      reject(new Error(`gate timed out after ${TIMEOUT_MS} ms`))
    }, TIMEOUT_MS)
    child.stdout.on("data", (d) => (out += d))
    child.stderr.on("data", (d) => (err += d))
    child.on("error", (error) => {
      clearTimeout(timer)
      reject(error)
    })
    child.on("close", (code) => {
      clearTimeout(timer)
      resolve({ code, out, err })
    })
    child.stdin.on("error", () => undefined)
    child.stdin.end(input)
  })
}

function logError(record: Record<string, unknown>): void {
  try {
    const path = logPath()
    mkdirSync(dirname(path), { recursive: true })
    const time = new Date().toISOString().slice(0, 19)
    appendFileSync(path, JSON.stringify({ time, harness: "opencode", source: "plugin", ...record }) + "\n")
  } catch {
    // a log failure must never break a session
  }
}

const message = (error: unknown) => (error instanceof Error ? error.message : String(error))

type Ctx = {
  session: {
    get(input: { sessionID: string }): Promise<{ parentID?: string } | undefined>
    context(input: { sessionID: string }): Promise<unknown[]>
    prompt(input: { sessionID: string; text: string; metadata?: Record<string, unknown> }): Promise<unknown>
  }
}

/** The turn-end handler: hand the session to the gate and send back what it returns. */
export function gateOnTurnEnd(ctx: Ctx) {
  return async (sessionID: string): Promise<"sent" | "passed" | "error"> => {
    try {
      const info = await ctx.session.get({ sessionID })
      const messages = (await ctx.session.context({ sessionID })) ?? []
      const result = await runGate(JSON.stringify({ session: sessionID, parent: info?.parentID ?? null, messages }))
      if (result.code === 0) return "passed"
      if (result.code === 1) return "error"
      let back: { text?: string; metadata?: Record<string, unknown> } | undefined
      try {
        back = result.code === 2 ? JSON.parse(result.out) : undefined
      } catch {
        back = undefined
      }
      if (!back?.text) {
        logError({ session: sessionID, error: `gate exit ${result.code}: ${(result.err || result.out).trim().slice(0, 300)}` })
        return "error"
      }
      await ctx.session.prompt({ sessionID, text: back.text, metadata: back.metadata })
      return "sent"
    } catch (error) {
      logError({ session: sessionID, error: message(error).slice(0, 300) })
      return "error"
    }
  }
}

export default Plugin.define({
  id: "agentkit.reply-gate",
  async setup(ctx) {
    const stop = new AbortController()
    const onTurnEnd = gateOnTurnEnd(ctx as unknown as Ctx)

    void (async () => {
      try {
        for await (const event of ctx.event.subscribe({ signal: stop.signal })) {
          if (event.type !== DONE) continue
          const sessionID = (event as { data?: { sessionID?: string } }).data?.sessionID
          if (sessionID) void onTurnEnd(sessionID)
        }
      } catch (error) {
        if (!stop.signal.aborted) logError({ error: `event stream ended: ${message(error)}` })
      }
    })()

    return () => {
      stop.abort()
    }
  },
})
