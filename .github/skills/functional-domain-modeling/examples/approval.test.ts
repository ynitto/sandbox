import { parseRequestId, parseUserId, workflow } from "./approval"
import type { Approved, Deps, Pending } from "./approval"

function check(condition: boolean): void {
  if (!condition) throw new Error("approval test failed")
}

async function testWorkflow(): Promise<void> {
  const id = parseRequestId("r")
  const applicant = parseUserId("a")
  const actor = parseUserId("b")
  if (!id.ok || !applicant.ok || !actor.ok) throw new Error("invalid fixture")
  const pending: Pending = {
    kind: "pending", requestId: id.value, applicant: applicant.value,
  }
  const reviewer = actor.value
  const saved: Approved[] = []
  const deps: Deps = {
    canApprove: async () => true,
    load: async key => key === pending.requestId ? pending : null,
    clockMs: () => 100,
    saveIfPending: async value => { saved.push(value); return true },
  }
  async function failure(raw: unknown, overrides: Partial<Deps> = {}) {
    const result = await workflow(raw, reviewer,
      { ...deps, ...overrides })
    if (result.ok) throw new Error("expected failure")
    return result.error
  }
  check(await failure(" ") === "invalid_id")
  check(await failure(123) === "invalid_id")
  check(await failure("r", { canApprove: async () => false }) === "forbidden")
  check(await failure("other") === "missing")
  const self = await workflow("r", applicant.value, deps)
  check(!self.ok && self.error === "self_approval")
  check(saved.length === 0)
  check(await failure("r", { saveIfPending: async () => false }) === "conflict")
  const result = await workflow(" r ", actor.value, deps)
  if (!result.ok) throw new Error(result.error)
  const approved = result.value
  check(approved.approvedBy === actor.value && approved.approvedAtMs === 100)
  check(approved.requestId === id.value && approved.applicant === applicant.value)
  check(saved.length === 1 && saved[0] === approved)
  check(await failure("r", { load: async () => approved }) === "conflict")
  check(saved.length === 1)
}

void testWorkflow()
