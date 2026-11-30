import { beforeEach, describe, expect, test } from "bun:test"
import { existsSync, mkdtempSync, readFileSync, writeFileSync } from "node:fs"
import { tmpdir } from "node:os"
import { join } from "node:path"
import plugin, { DONE, gateOnTurnEnd, lengthOnContext } from "./index.ts"

// The real gate runs on these: the plugin is only the trigger, so its tests are
// the round trip through scripts/reply_gate.py --opencode. The reply rules
// themselves are tested in tests/test_reply_gate.py.
const BAD = "- **No gate on chat replies.** So the shape is: two sessions."
const GOOD = "The clinic opens at 9 on Monday. You still need the referral."
const MARK = "agentkit.reply-gate"

let log = ""
beforeEach(() => {
  log = join(mkdtempSync(join(tmpdir(), "reply-gate-")), "log.jsonl")
  process.env.REPLY_GATE_LOG = log
  delete process.env.REPLY_GATE_SCRIPT
  delete process.env.REPLY_LENGTH_SCRIPT
  delete process.env.LENGTH_COUNT
})
const records = () => (existsSync(log) ? readFileSync(log, "utf8").trim().split("\n").map((l) => JSON.parse(l)) : [])

type Message = { id: string; type: string; text?: string; content?: Array<{ type: string; text?: string }>; metadata?: Record<string, unknown> }
const user = (id: string, text: string, metadata?: Record<string, unknown>): Message => ({ id, type: "user", text, metadata })
const tool = (id: string): Message => ({ id, type: "assistant", content: [{ type: "tool" }] })
const said = (id: string, text: string): Message => ({ id, type: "assistant", content: [{ type: "text", text }] })

const harness = (messages: Message[], info: { parentID?: string } = {}) => {
  const prompts: Array<{ sessionID: string; text: string; metadata?: Record<string, unknown> }> = []
  const hooks: Array<{ name: string; cb: unknown }> = []
  const ctx = {
    state: { messages, info },
    session: {
      get: async () => ctx.state.info,
      context: async () => ctx.state.messages as unknown[],
      hook: async (name: string, cb: unknown) => {
        hooks.push({ name, cb })
        return { dispose: async () => undefined }
      },
      prompt: async (input: { sessionID: string; text: string; metadata?: Record<string, unknown> }) => {
        prompts.push(input)
        return { id: "msg_prompt" }
      },
    },
  }
  return { ctx, prompts, hooks }
}

describe("send once", () => {
  test("a flagged reply goes back once, with the gate's reason and mark", async () => {
    const h = harness([user("u1", "Is it due?"), said("a1", BAD), { id: "idle", type: "idle" }])
    const onTurnEnd = gateOnTurnEnd(h.ctx)
    expect(await onTurnEnd("ses_1")).toBe("sent")
    expect(await onTurnEnd("ses_1")).toBe("passed")
    expect(h.prompts).toHaveLength(1)
    expect(h.prompts[0].text).toContain("bold lead-in")
    expect(h.prompts[0].metadata).toEqual({ [MARK]: { for: "a1" } })
    expect(records()).toHaveLength(1)
    expect(records()[0]).toMatchObject({ harness: "opencode", session: "ses_1", message: "a1", blocked: true })
  })

  test("the rewrite answers the marked prompt and is never sent back", async () => {
    const h = harness([user("u1", "Is it due?"), said("a1", BAD), user("u2", "The reply gate ...", { [MARK]: { for: "a1" } }), said("a2", BAD)])
    expect(await gateOnTurnEnd(h.ctx)("ses_1")).toBe("passed")
    expect(h.prompts).toHaveLength(0)
    expect(records()[0]).toMatchObject({ message: "a2", second_pass: true, blocked: false })
  })

  test("two instances on one turn send the reply back once", async () => {
    // The server-wide event stream reaches the instance of every open folder (2026-11-28).
    const h = harness([user("u1", "Is it due?"), said("a1", BAD)])
    const results = await Promise.all([gateOnTurnEnd(h.ctx)("ses_1"), gateOnTurnEnd(h.ctx)("ses_1")])
    expect(results.sort()).toEqual(["passed", "sent"])
    expect(h.prompts).toHaveLength(1)
    expect(records()).toHaveLength(1)
  })

  test("a clean reply passes and nothing is sent", async () => {
    const h = harness([user("u1", "Is it due?"), said("a1", GOOD)])
    expect(await gateOnTurnEnd(h.ctx)("ses_1")).toBe("passed")
    expect(h.prompts).toHaveLength(0)
    expect(records()[0]).toMatchObject({ message: "a1", blocked: false, flags: 0 })
  })

  test("a subagent's session and a turn with no text are left alone", async () => {
    const sub = harness([user("u1", "x"), said("a1", BAD)], { parentID: "ses_parent" })
    expect(await gateOnTurnEnd(sub.ctx)("ses_child")).toBe("passed")
    const silent = harness([user("u1", "x"), tool("a1")])
    expect(await gateOnTurnEnd(silent.ctx)("ses_1")).toBe("passed")
    expect(sub.prompts.length + silent.prompts.length).toBe(0)
    expect(records()).toHaveLength(0)
  })
})

describe("fail open", () => {
  test("a missing gate is logged and nothing is sent", async () => {
    process.env.REPLY_GATE_SCRIPT = join(tmpdir(), "no-such-reply-gate.py")
    const h = harness([user("u1", "x"), said("a1", BAD)])
    expect(await gateOnTurnEnd(h.ctx)("ses_1")).toBe("error")
    expect(h.prompts).toHaveLength(0)
    expect(records()[0]).toMatchObject({ source: "plugin", session: "ses_1" })
    expect(records()[0].error).toContain("gate exit 2")
  })

  test("a claim folder that cannot be written sends nothing", async () => {
    const file = join(mkdtempSync(join(tmpdir(), "reply-gate-")), "not-a-folder")
    writeFileSync(file, "")
    process.env.REPLY_GATE_LOG = join(file, "log.jsonl")
    const h = harness([user("u1", "x"), said("a1", BAD)])
    expect(await gateOnTurnEnd(h.ctx)("ses_1")).toBe("error")
    expect(h.prompts).toHaveLength(0)
  })

  test("a failed read of the session is logged and nothing is sent", async () => {
    const h = harness([])
    h.ctx.session.context = async () => {
      throw new Error("server gone")
    }
    expect(await gateOnTurnEnd(h.ctx)("ses_1")).toBe("error")
    expect(h.prompts).toHaveLength(0)
    expect(records()[0]).toMatchObject({ source: "plugin", session: "ses_1", error: "server gone" })
  })

  test("a failed send is logged, and the reply is not sent at a later turn end", async () => {
    const h = harness([user("u1", "x"), said("a1", BAD)])
    let calls = 0
    h.ctx.session.prompt = async () => {
      calls++
      throw new Error("prompt refused")
    }
    const onTurnEnd = gateOnTurnEnd(h.ctx)
    expect(await onTurnEnd("ses_1")).toBe("error")
    expect(await onTurnEnd("ses_1")).toBe("passed")
    expect(calls).toBe(1)
    expect(records().at(-1)).toMatchObject({ source: "plugin", error: "prompt refused" })
  })
})

// The length hook: the line goes into the last user message before the model
// sees it, once per message, and never into the gate's own prompt.
type Part = { type: string; text?: string }
type Turn = { role: string; content: Part[] }
const turn = (text: string): Turn => ({ role: "user", content: [{ type: "text", text }] })
const answer = (text: string): Turn => ({ role: "assistant", content: [{ type: "text", text }] })
const lastText = (m: Turn) => m.content.filter((p) => p.type === "text").at(-1)?.text

describe("reply length", () => {
  test("the line is appended to the last user message", async () => {
    const message = turn("Is it due?")
    await lengthOnContext()({ messages: [message, answer("Checking.")] })
    expect(message.content).toHaveLength(2)
    expect(lastText(message)).toContain("[reply_length,")
    expect(lastText(message)).toContain("~100 words as a guide")
  })

  test("the gate's own prompt gets no line", async () => {
    const message = turn("The reply gate (agentkit scripts/reply_gate.py, core 4) found these in the reply you just sent:")
    await lengthOnContext()({ messages: [message] })
    expect(message.content).toHaveLength(1)
  })

  test("a tool loop of many steps spawns the length once and appends the same line", async () => {
    const dir = mkdtempSync(join(tmpdir(), "reply-length-"))
    const script = join(dir, "length.py")
    writeFileSync(script, 'import os, sys\nopen(os.environ["LENGTH_COUNT"], "a").write("x\\n")\nsys.stdout.write("[reply_length, counted.]\\n")\n')
    process.env.REPLY_LENGTH_SCRIPT = script
    process.env.LENGTH_COUNT = join(dir, "count.txt")
    const message = turn("Is it due?")
    const cb = lengthOnContext()
    await cb({ messages: [message] })
    await cb({ messages: [message, answer("Checking.")] })
    await cb({ messages: [message, answer("Done.")] })
    expect(readFileSync(process.env.LENGTH_COUNT, "utf8").trim().split("\n")).toHaveLength(1)
    expect(message.content.filter((p) => p.text === "[reply_length, counted.]")).toHaveLength(1)
  })

  test("a missing length script appends nothing and is logged", async () => {
    process.env.REPLY_LENGTH_SCRIPT = join(tmpdir(), "no-such-reply-length.py")
    const message = turn("Is it due?")
    await lengthOnContext()({ messages: [message] })
    expect(message.content).toHaveLength(1)
    expect(records()[0]).toMatchObject({ source: "plugin" })
    expect(records()[0].error).toContain("length:")
  })
})

test("setup gates the reply when the turn succeeds, not on the deprecated idle event", async () => {
  const run = async (type: string) => {
    const h = harness([user("u1", "x"), said(`a_${type}`, BAD)])
    const ctx = { ...h.ctx, event: { subscribe: async function* () { yield { type, data: { sessionID: "ses_1" } } } } }
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    const cleanup = await plugin.setup(ctx as any)
    for (let i = 0; i < 25 && h.prompts.length === 0; i++) await new Promise((r) => setTimeout(r, 20))
    await cleanup?.()
    return h.prompts.length
  }
  expect(await run("session.idle")).toBe(0)
  expect(await run(DONE)).toBe(1)
})
