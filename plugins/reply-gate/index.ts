// reply-gate: opencode's trigger for agentkit's reply gate (scripts/reply_gate.py,
// core 4) and for its reply budget (scripts/reply_budget.py). The gate itself
// is that one Python file for both harnesses: which reply is read, which
// replies are left alone, the check, the one rewrite, the claim that gates a
// reply once, and the log. Claude Code calls it from a Stop hook in
// ~/.claude/settings.json; opencode loads no Claude Code hooks, so this
// plugin calls it here, and does only what needs opencode's API.
//
// The budget goes in before the reply. The plugin registers a `context` hook,
// which opencode runs before every model call in the agent loop. It finds the
// last user message, asks `reply_budget.py --text` for the line that message
// earns, and appends it as a text part at the end of that message. The line is
// cached per message text, so a tool loop of many steps spawns Python once,
// and the same line is appended on every step so the prompt prefix stays
// identical between steps.
//
// When a turn succeeds (`session.execution.succeeded`; `session.idle` is
// deprecated in opencode's schema and v2.0.32 never emits it), the plugin
// passes the session's messages to `reply_gate.py --opencode`. Exit 2 carries
// the prompt to send back, its text and metadata, and the plugin sends it into
// the same session. Exit 0 sends nothing. Exit 1 is an error the gate has
// logged. Every turn end is handed over without a wait, so one session's gate
// run never holds up another session's event.
//
// The plugin fails open. What the gate or the budget cannot log itself (the
// script missing, a timeout, a failed read or send) is logged here to the gate's
// log, ~/.cache/agentkit/reply-gate/log.jsonl, and nothing is appended or sent.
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
const BUDGET_TIMEOUT_MS = 3_000
const BUDGET_START = "[Reply budget,"
const GATE_START = "The reply gate"

// $HOME first: the runtime caches homedir(), and the gate (Python) reads $HOME too.
const home = () => process.env.HOME || homedir()
const gateScript = () =>
  process.env.REPLY_GATE_SCRIPT || fileURLToPath(new URL("../../scripts/reply_gate.py", import.meta.url))
const budgetScript = () =>
  process.env.REPLY_BUDGET_SCRIPT || fileURLToPath(new URL("../../scripts/reply_budget.py", import.meta.url))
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

/** One run of `reply_budget.py --text`: the bare budget line, or "". */
function runBudget(text: string, before: string | null): Promise<string> {
  return new Promise((resolve, reject) => {
    const args = [budgetScript(), "--text"]
    if (before) args.push("--before", before)
    const child = spawn(python(), args, {
      stdio: ["pipe", "pipe", "pipe"],
      env: { ...process.env, REPLY_BUDGET_HARNESS: "opencode" },
    })
    let out = ""
    let err = ""
    const timer = setTimeout(() => {
      child.kill("SIGKILL")
      reject(new Error(`budget timed out after ${BUDGET_TIMEOUT_MS} ms`))
    }, BUDGET_TIMEOUT_MS)
    child.stdout.on("data", (d) => (out += d))
    child.stderr.on("data", (d) => (err += d))
    child.on("error", (error) => {
      clearTimeout(timer)
      reject(error)
    })
    child.on("close", (code) => {
      clearTimeout(timer)
      if (code) reject(new Error(`budget exit ${code}: ${(err || out).trim().slice(0, 200)}`))
      else resolve(out.trim())
    })
    child.stdin.on("error", () => undefined)
    child.stdin.end(text)
  })
}

// The Message shape from @opencode/ai: `role` and an array of parts, a text
// part carrying `text`. The parts are read-only as typed, so the append casts.
type TextPart = { type: string; text?: string }
type Message = { role: string; content: ReadonlyArray<TextPart> }
type SessionContext = { messages: ReadonlyArray<Message> }

/** The message's own text: its text parts, minus any budget line already appended. */
function textOf(message: Message): string {
  const parts = Array.isArray(message.content) ? (message.content as TextPart[]) : []
  return parts
    .filter((p) => p.type === "text" && typeof p.text === "string" && !p.text.startsWith(BUDGET_START))
    .map((p) => p.text as string)
    .join("\n")
    .trim()
}

/**
 * The before-the-reply handler: append the budget line to the last user
 * message. The line is cached per message text (and the message before a
 * continuation), so a tool loop of many steps spawns Python once and appends
 * the same line on every step.
 */
export function budgetOnContext() {
  const cache = new Map<string, Promise<string>>()
  const lineFor = (text: string, before: string | null): Promise<string> => {
    const key = `${before ?? ""}\u0000${text}`
    let line = cache.get(key)
    if (!line) {
      line = runBudget(text, before).catch((error) => {
        logError({ error: `budget: ${message(error)}`.slice(0, 300) })
        return ""
      })
      cache.set(key, line)
    }
    return line
  }
  return async (input: SessionContext): Promise<void> => {
    try {
      let i = input.messages.length - 1
      while (i >= 0 && input.messages[i].role !== "user") i--
      if (i < 0) return
      const message = input.messages[i]
      const text = textOf(message)
      if (!text || text.startsWith(GATE_START)) return
      let before: string | null = null
      for (let j = i - 1; j >= 0; j--) {
        if (input.messages[j].role !== "user") continue
        const earlier = textOf(input.messages[j])
        if (earlier && !earlier.startsWith(GATE_START)) before = earlier
        break
      }
      const line = await lineFor(text, before)
      if (!line) return
      const parts = message.content as TextPart[]
      if (parts.at(-1)?.text === line) return
      parts.push({ type: "text", text: line })
    } catch (error) {
      logError({ error: `budget: ${message(error)}`.slice(0, 300) })
    }
  }
}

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
    const onContext = budgetOnContext()
    try {
      await ctx.session.hook("context", onContext)
    } catch (error) {
      logError({ error: `context hook: ${message(error)}`.slice(0, 300) })
    }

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
