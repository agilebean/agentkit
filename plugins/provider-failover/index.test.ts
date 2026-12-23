import { describe, expect, test } from "bun:test"
import plugin, { FALLBACK_AFTER, FALLBACK_AFTER_TIMEOUT, TURN_END, isConnectionFailure, isQuotaFailure, isTimeoutFailure, stillOnFallback, waitedFor } from "./index"

describe("failure class", () => {
  test("a socket reset on the transport is the class that moves the session", () => {
    expect(
      isConnectionFailure({
        type: "provider.transport",
        message:
          "ECONNRESET: The socket connection was closed unexpectedly. For more information, pass `verbose: true` in the second argument to fetch()",
      }),
    ).toBe(true)
  })

  test("a header timeout is not a connection failure, and is a timeout", () => {
    const header = { type: "provider.transport", message: "Timed out waiting for response headers" }
    expect(isConnectionFailure(header)).toBe(false)
    expect(isTimeoutFailure(header)).toBe(true)
  })

  test("a response-data timeout is the class measured on 2026-11-29", () => {
    const data = { type: "provider.transport", message: "Timed out waiting for response data" }
    expect(isTimeoutFailure(data)).toBe(true)
    expect(isConnectionFailure(data)).toBe(false)
  })

  test("a reset is not a timeout", () => {
    expect(isTimeoutFailure({ type: "provider.transport", message: "ECONNRESET: The socket connection was closed unexpectedly." })).toBe(false)
  })

  test("a request the provider rejected is not", () => {
    expect(isConnectionFailure({ type: "provider.invalid-request", message: "ECONNRESET reported upstream" })).toBe(false)
  })
})

describe("budget", () => {
  test("four attempts is the 2 + 4 + 8 s of the runner's first three gaps", () => {
    expect(waitedFor(FALLBACK_AFTER)).toBe(14_000)
  })
})

describe("restore guard", () => {
  test("only a session still on the fallback model is pulled back", () => {
    expect(stillOnFallback({ providerID: "opencode", id: "deepseek-v4.1-flash-free" })).toBe(true)
    expect(stillOnFallback({ providerID: "opencode-go", id: "deepseek-v4.1-flash" })).toBe(false)
    expect(stillOnFallback({ providerID: "opencode", id: "deepseek-v4-pro" })).toBe(false)
    expect(stillOnFallback({ providerID: "deepseek", id: "deepseek-v4-pro" })).toBe(false)
    expect(stillOnFallback(undefined)).toBe(false)
  })

  test("a session an older version left on the deepseek fallback is still recognised", () => {
    expect(stillOnFallback({ providerID: "deepseek", id: "deepseek-flash" })).toBe(true)
  })
})

// The hooks run against a stub, so the switch, the stored record and the
// restore are exercised without a server.
const harness = () => {
  const calls: Array<{ op: string; input: unknown }> = []
  const storage = new Map<string, unknown>()
  const hooks: Record<string, (input: unknown) => Promise<void> | void> = {}
  let model: { providerID: string; id: string; variant?: string } | undefined = {
    providerID: "opencode-go",
    id: "deepseek-v4.1-flash",
    variant: "high",
  }
  const ctx = {
    storage: {
      get: async (k: string) => storage.get(k),
      set: async (k: string, v: unknown) => void storage.set(k, v),
      remove: async (k: string) => void storage.delete(k),
      scan: async ({ prefix }: { prefix: string }) => ({
        entries: [...storage.entries()].filter(([k]) => k.startsWith(prefix)).map(([key, value]) => ({ key, value })),
      }),
    },
    session: {
      hook: async (name: string, callback: (input: unknown) => Promise<void> | void) => {
        hooks[name] = callback
        return { dispose: async () => undefined }
      },
      get: async () => ({ model }),
      switchModel: async ({ model: next }: { model: typeof model }) => {
        calls.push({ op: "switch", input: next })
        model = next
      },
    },
    event: { subscribe: async function* () {} },
  }
  return { ctx, hooks, calls, storage, model: () => model }
}

const reset = (message: string) => ({ type: "provider.transport", message })
const retry = (h: ReturnType<typeof harness>, sessionID = "ses_test") => ({
  sessionID,
  agent: "build",
  model: { providerID: "opencode-go", id: "deepseek-v4.1-flash", variant: "high" },
  error: reset("ECONNRESET: The socket connection was closed unexpectedly."),
  attempt: 1,
  decision: { retry: true, delay: 2000 } as { retry: boolean; delay?: number },
})

describe("failover", () => {
  test("four resets move the session to the free OpenCode model and the next attempt waits 1 s", async () => {
    const h = harness()
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    await plugin.setup(h.ctx as any)
    const input = retry(h)
    for (let i = 0; i < 3; i++) {
      input.decision = { retry: true, delay: 2000 }
      await h.hooks.retry(input)
    }
    expect(h.calls).toHaveLength(0)
    await h.hooks.retry(input)
    expect(h.calls).toHaveLength(1)
    expect(h.calls[0].input).toEqual({ providerID: "opencode", id: "deepseek-v4.1-flash-free", variant: "high" })
    expect(input.decision).toEqual({ retry: true, delay: 1000 })
    expect(h.storage.size).toBe(1)
  })

  test("one response timeout moves the session, without waiting for four", async () => {
    const h = harness()
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    await plugin.setup(h.ctx as any)
    expect(FALLBACK_AFTER_TIMEOUT).toBe(1)
    const input = { ...retry(h), error: { type: "provider.transport", message: "Timed out waiting for response data" } }
    await h.hooks.retry(input)
    expect(h.calls).toHaveLength(1)
    expect(h.calls[0].input).toEqual({ providerID: "opencode", id: "deepseek-v4.1-flash-free", variant: "high" })
    expect(input.decision).toEqual({ retry: true, delay: 1000 })
  })

  test("the turn returning to idle puts the session back on the gateway", async () => {
    const h = harness()
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    const cleanup = await plugin.setup(h.ctx as any)
    const input = retry(h)
    for (let i = 0; i < 4; i++) await h.hooks.retry(input)
    expect(h.model()?.providerID).toBe("opencode")
    await h.ctx.storage.set("agentkit.provider-failover:ses_test", { from: { providerID: "opencode-go", id: "deepseek-v4.1-flash", variant: "high" }, at: 1 })
    await h.hooks.prompt({ sessionID: "ses_test", messageID: "m", prompt: { text: "" }, delivery: "queue" })
    expect(h.model()).toEqual({ providerID: "opencode-go", id: "deepseek-v4.1-flash", variant: "high" })
    expect(h.storage.size).toBe(0)
    await cleanup?.()
  })

  test("a model chosen during the fallback turn is left alone", async () => {
    const h = harness()
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    await plugin.setup(h.ctx as any)
    const input = retry(h)
    for (let i = 0; i < 4; i++) await h.hooks.retry(input)
    await h.ctx.session.switchModel({ model: { providerID: "opencode", id: "deepseek-v4-pro" } })
    const switches = h.calls.length
    await h.hooks.prompt({ sessionID: "ses_test", messageID: "m", prompt: { text: "" }, delivery: "queue" })
    expect(h.calls.length).toBe(switches)
    expect(h.model()).toEqual({ providerID: "opencode", id: "deepseek-v4-pro" })
  })

  test("a steer inside the fallback turn does not pull the session back", async () => {
    const h = harness()
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    await plugin.setup(h.ctx as any)
    const input = retry(h)
    for (let i = 0; i < 4; i++) await h.hooks.retry(input)
    const switches = h.calls.length
    await h.hooks.prompt({ sessionID: "ses_test", messageID: "m", prompt: { text: "" }, delivery: "steer" })
    expect(h.calls.length).toBe(switches)
  })
})


test("a spent gateway quota moves the session on its first failure", () => {
  expect(isQuotaFailure({ type: "provider.quota", message: "Go usage limit exceeded" })).toBe(true)
  expect(isQuotaFailure({ type: "provider.transport", message: "ECONNRESET" })).toBe(false)
  expect(isConnectionFailure({ type: "provider.quota", message: "Go usage limit exceeded" })).toBe(false)
})


// opencode v2.0.32 ends a turn with session.execution.* and never sends
// session.idle (traced on the live service, 2026-11-28).
describe("turn end", () => {
  test("every way a turn ends restores, and the deprecated idle event is kept", () => {
    for (const type of ["succeeded", "failed", "interrupted"]) expect(TURN_END.has(`session.execution.${type}`)).toBe(true)
    expect(TURN_END.has("session.idle")).toBe(true)
    expect(TURN_END.has("session.execution.started")).toBe(false)
  })

  test("a turn that ends with session.execution.succeeded puts the session back on the gateway", async () => {
    const h = harness()
    let release: () => void = () => undefined
    const turnEnded = new Promise<void>((resolve) => (release = resolve))
    const ctx = {
      ...h.ctx,
      event: {
        subscribe: async function* () {
          await turnEnded
          yield { type: "session.execution.succeeded", data: { sessionID: "ses_test" } }
        },
      },
    }
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    const cleanup = await plugin.setup(ctx as any)
    const input = retry(h)
    for (let i = 0; i < 4; i++) await h.hooks.retry(input)
    expect(h.model()?.providerID).toBe("opencode")
    release()
    for (let i = 0; i < 50 && h.model()?.providerID !== "opencode-go"; i++) await new Promise((r) => setTimeout(r, 10))
    expect(h.model()).toEqual({ providerID: "opencode-go", id: "deepseek-v4.1-flash", variant: "high" })
    expect(h.storage.size).toBe(0)
    await cleanup?.()
  })
})

test("an ended subscription moves the session like a spent quota", () => {
  expect(
    isQuotaFailure({
      type: "provider.auth",
      message: "An active OpenCode Go subscription is required to use OpenCode Go models.",
    }),
  ).toBe(true)
  expect(
    isQuotaFailure({ type: "provider.auth", message: "The OpenCode Go subscription has ended." }),
  ).toBe(true)
})

describe("subscription end", () => {
  test("an ended subscription moves the session on its first failure", async () => {
    const h = harness()
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    await plugin.setup(h.ctx as any)
    const input = {
      ...retry(h),
      error: {
        type: "provider.auth",
        message: "An active OpenCode Go subscription is required to use OpenCode Go models.",
      },
    }
    await h.hooks.retry(input)
    expect(h.calls).toHaveLength(1)
    expect(h.calls[0].input).toEqual({ providerID: "opencode", id: "deepseek-v4.1-flash-free", variant: "high" })
    expect(input.decision).toEqual({ retry: true, delay: 1000 })
  })

  test("a session an older version left on the deepseek fallback is restored", async () => {
    const h = harness()
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    await plugin.setup(h.ctx as any)
    await h.ctx.session.switchModel({ model: { providerID: "deepseek", id: "deepseek-flash", variant: "high" } })
    await h.ctx.storage.set("agentkit.provider-failover:ses_old", {
      from: { providerID: "opencode-go", id: "deepseek-v4.1-flash", variant: "high" },
      at: 1,
    })
    await h.hooks.prompt({ sessionID: "ses_old", messageID: "m", prompt: { text: "" }, delivery: "queue" })
    expect(h.model()).toEqual({ providerID: "opencode-go", id: "deepseek-v4.1-flash", variant: "high" })
    expect(h.storage.size).toBe(0)
  })
})
