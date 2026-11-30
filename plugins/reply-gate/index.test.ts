import { beforeEach, describe, expect, test } from "bun:test"
import { existsSync, mkdtempSync, readFileSync, writeFileSync } from "node:fs"
import { tmpdir } from "node:os"
import { join } from "node:path"
import plugin, { DONE, gateOnTurnEnd } from "./index.ts"

// The real gate runs on these: the plugin is only the trigger, so its tests are
// the round trip through scripts/reply_gate.py --opencode. The wording rules
// themselves are tested in tests/test_reply_gate.py.
const BAD = "- **No gate on chat replies.** So the shape is: two sessions."
const GOOD = "The clinic opens at 9 on Monday. You still need the referral."

let log = ""
beforeEach(() => {
  log = join(mkdtempSync(join(tmpdir(), "reply-gate-")), "log.jsonl")
  process.env.REPLY_GATE_LOG = log
  delete process.env.REPLY_GATE_SCRIPT
})
const records = () => (existsSync(log) ? readFileSync(log, "utf8").trim().split("\n").map((l) => JSON.parse(l)) : [])

type Message = { id: string; type: string; text?: string; content?: Array<{ type: string; text?: string }>; metadata?: Record<string, unknown> }
const user = (id: string, text: string, metadata?: Record<string, unknown>): Message => ({ id, type: "user", text, metadata })
const tool = (id: string): Message => ({ id, type: "assistant", content: [{ type: "tool" }] })
const said = (id: string, text: string): Message => ({ id, type: "assistant", content: [{ type: "text", text }] })

const harness = (messages: Message[], info: { parentID?: string } = {}) => {
  const ctx = {
    state: { messages, info },
    session: {
      get: async () => ctx.state.info,
      context: async () => ctx.state.messages as unknown[],
    },
  }
  return { ctx }
}

describe("log only", () => {
  test("a flagged reply is logged and nothing is sent", async () => {
    const h = harness([user("u1", "Is it due?"), said("a1", BAD), { id: "idle", type: "idle" }])
    expect(await gateOnTurnEnd(h.ctx)("ses_1")).toBe("passed")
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
