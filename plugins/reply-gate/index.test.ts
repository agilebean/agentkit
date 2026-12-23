import { beforeEach, describe, expect, test } from "bun:test"
import { spawnSync } from "node:child_process"
import { existsSync, mkdtempSync, readFileSync, writeFileSync } from "node:fs"
import { tmpdir } from "node:os"
import { join } from "node:path"
import plugin, { DONE, gateOnTurnEnd } from "./index.ts"

// The real gate runs on these: the plugin is only the trigger, so its tests are
// the round trip through scripts/reply_gate.py --opencode. The wording rules
// themselves are tested in tests/test_reply_gate.py, and the commit check's in
// tests/test_commit_check.py.
const BAD = "- **No gate on chat replies.** So the shape is: two sessions."
const GOOD = "The clinic opens at 9 on Monday. You still need the referral."

let log = ""
beforeEach(() => {
  log = join(mkdtempSync(join(tmpdir(), "reply-gate-")), "log.jsonl")
  process.env.REPLY_GATE_LOG = log
  process.env.COMMIT_CHECK_HOME = mkdtempSync(join(tmpdir(), "commit-check-"))
  process.env.COMMIT_CHECK_PROJECTS = process.env.COMMIT_CHECK_HOME
  delete process.env.REPLY_GATE_SCRIPT
})
const records = () => (existsSync(log) ? readFileSync(log, "utf8").trim().split("\n").map((l) => JSON.parse(l)) : [])

type Message = { id: string; type: string; text?: string; content?: Array<Record<string, unknown>>; time?: { created: number }; metadata?: Record<string, unknown> }
const user = (id: string, text: string, metadata?: Record<string, unknown>): Message => ({ id, type: "user", text, metadata })
const tool = (id: string): Message => ({ id, type: "assistant", content: [{ type: "tool" }] })
const said = (id: string, text: string): Message => ({ id, type: "assistant", content: [{ type: "text", text }] })

type Prompt = { sessionID: string; text: string; metadata?: Record<string, unknown> }
const harness = (messages: Message[], info: { parentID?: string; location?: { directory: string } } = {}) => {
  const sent: Prompt[] = []
  const ctx = {
    state: { messages, info },
    session: {
      get: async () => ctx.state.info,
      context: async () => ctx.state.messages as unknown[],
      prompt: async (input: Prompt) => void sent.push(input),
    },
  }
  return { ctx, sent }
}

describe("log only", () => {
  test("a flagged reply is logged and nothing is sent", async () => {
    const h = harness([user("u1", "Is it due?"), said("a1", BAD), { id: "idle", type: "idle" }])
    expect(await gateOnTurnEnd(h.ctx)("ses_1")).toBe("passed")
    expect(h.sent).toHaveLength(0)
    expect(records()).toHaveLength(1)
    expect(records()[0]).toMatchObject({ harness: "opencode", session: "ses_1", message: "a1" })
    expect(records()[0].flags).toBeGreaterThanOrEqual(2)
  })

  test("a clean reply is logged with no hits", async () => {
    const h = harness([user("u1", "Is it due?"), said("a1", GOOD)])
    expect(await gateOnTurnEnd(h.ctx)("ses_1")).toBe("passed")
    expect(records()[0]).toMatchObject({ message: "a1", flags: 0 })
  })

  test("two instances on one turn log the reply once", async () => {
    // The server-wide event stream reaches the instance of every open folder.
    const h = harness([user("u1", "Is it due?"), said("a1", BAD)])
    const results = await Promise.all([gateOnTurnEnd(h.ctx)("ses_1"), gateOnTurnEnd(h.ctx)("ses_1")])
    expect(results).toEqual(["passed", "passed"])
    expect(records()).toHaveLength(1)
  })

  test("a subagent's session and a turn with no text are left alone", async () => {
    const sub = harness([user("u1", "x"), said("a1", BAD)], { parentID: "ses_parent" })
    expect(await gateOnTurnEnd(sub.ctx)("ses_child")).toBe("passed")
    const silent = harness([user("u1", "x"), tool("a1")])
    expect(await gateOnTurnEnd(silent.ctx)("ses_1")).toBe("passed")
    expect(records()).toHaveLength(0)
  })
})

describe("the commit check", () => {
  // A repository with one edit of this session's, made before Chaehan's last message.
  const open = () => {
    const directory = mkdtempSync(join(tmpdir(), "commit-check-repo-"))
    spawnSync("git", ["init", "-q", directory])
    writeFileSync(join(directory, "RULES.md"), "one\n")
    const now = Date.now()
    const edit = {
      type: "tool", name: "write", state: { status: "completed", input: { path: "RULES.md" } },
      time: { ran: now - 9_000, completed: now - 8_000 },
    }
    return harness([
      { ...user("u1", "Reword it."), time: { created: now - 10_000 } },
      { id: "a1", type: "assistant", content: [edit] },
      said("a2", GOOD),
      { ...user("u2", "Not now"), time: { created: now - 1_000 } },
      said("a3", GOOD),
    ], { location: { directory } })
  }

  test("an open edit is sent into the session once, and its answer is not checked", async () => {
    const h = open()
    const results = await Promise.all([gateOnTurnEnd(h.ctx)("ses_1"), gateOnTurnEnd(h.ctx)("ses_1")])
    expect(results.sort()).toEqual(["passed", "sent"])
    expect(h.sent).toHaveLength(1)
    expect(h.sent[0].sessionID).toBe("ses_1")
    expect(h.sent[0].text).toContain(": RULES.md\n")
    h.ctx.state.messages.push({ ...user("u3", h.sent[0].text, h.sent[0].metadata), time: { created: Date.now() } }, said("a4", GOOD))
    expect(await gateOnTurnEnd(h.ctx)("ses_1")).toBe("passed")
    expect(h.sent).toHaveLength(1)
  })

  test("a prompt opencode refuses is logged and the session goes on", async () => {
    const h = open()
    h.ctx.session.prompt = async () => {
      throw new Error("session busy")
    }
    expect(await gateOnTurnEnd(h.ctx)("ses_1")).toBe("error")
    expect(records().at(-1)).toMatchObject({ source: "plugin", session: "ses_1", error: "session busy" })
  })
})

describe("fail open", () => {
  test("a missing gate is logged and the session goes on", async () => {
    process.env.REPLY_GATE_SCRIPT = join(tmpdir(), "no-such-reply-gate.py")
    const h = harness([user("u1", "x"), said("a1", BAD)])
    expect(await gateOnTurnEnd(h.ctx)("ses_1")).toBe("error")
    expect(records()[0]).toMatchObject({ source: "plugin", session: "ses_1" })
    expect(records()[0].error).toContain("gate exit")
  })

  test("a claim folder that cannot be written logs nothing and reports an error", async () => {
    const file = join(mkdtempSync(join(tmpdir(), "reply-gate-")), "not-a-folder")
    writeFileSync(file, "")
    process.env.REPLY_GATE_LOG = join(file, "log.jsonl")
    const h = harness([user("u1", "x"), said("a1", BAD)])
    expect(await gateOnTurnEnd(h.ctx)("ses_1")).toBe("error")
  })

  test("a failed read of the session is logged and the session goes on", async () => {
    const h = harness([])
    h.ctx.session.context = async () => {
      throw new Error("server gone")
    }
    expect(await gateOnTurnEnd(h.ctx)("ses_1")).toBe("error")
    expect(records()[0]).toMatchObject({ source: "plugin", session: "ses_1", error: "server gone" })
  })
})

test("setup logs the reply when the turn succeeds, not on the deprecated idle event", async () => {
  const run = async (type: string) => {
    const h = harness([user("u1", "x"), said(`a_${type}`, BAD)])
    const ctx = { ...h.ctx, event: { subscribe: async function* () { yield { type, data: { sessionID: "ses_1" } } } } }
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    const cleanup = await plugin.setup(ctx as any)
    for (let i = 0; i < 25 && records().length === 0; i++) await new Promise((r) => setTimeout(r, 20))
    await cleanup?.()
    return records().length
  }
  expect(await run("session.idle")).toBe(0)
  expect(await run(DONE)).toBe(1)
})
