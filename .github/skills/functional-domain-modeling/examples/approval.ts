// リポジトリは検証済みの状態を返す。時刻は Unix ミリ秒。
declare const brand: unique symbol
type Id<K extends string> = string & { readonly [brand]: K }
export type RequestId = Id<"RequestId">
export type UserId = Id<"UserId">

type Result<T, E> =
  | Readonly<{ ok: true; value: T }>
  | Readonly<{ ok: false; error: E }>

export function parseRequestId(raw: unknown): Result<RequestId, "invalid_id"> {
  if (typeof raw !== "string" || !raw.trim()) {
    return { ok: false, error: "invalid_id" }
  }
  return { ok: true, value: raw.trim() as RequestId }
}

export function parseUserId(raw: unknown): Result<UserId, "invalid_user"> {
  if (typeof raw !== "string" || !raw.trim()) {
    return { ok: false, error: "invalid_user" }
  }
  return { ok: true, value: raw.trim() as UserId }
}

export type Pending = Readonly<{
  kind: "pending"
  requestId: RequestId
  applicant: UserId
}>

export type Approved = Readonly<{
  kind: "approved"
  requestId: RequestId
  applicant: UserId
  approvedBy: UserId
  approvedAtMs: number
}>

type Request = Pending | Approved

export function approve(
  pending: Pending, actor: UserId, nowMs: number,
): Result<Approved, "self_approval"> {
  if (actor === pending.applicant) {
    return { ok: false, error: "self_approval" }
  }
  return { ok: true, value: {
    kind: "approved",
    requestId: pending.requestId,
    applicant: pending.applicant,
    approvedBy: actor,
    approvedAtMs: nowMs,
  } }
}

export type Deps = Readonly<{
  canApprove: (actor: UserId, id: RequestId) => Promise<boolean>
  load: (id: RequestId) => Promise<Request | null>
  clockMs: () => number
  // 同一 ID かつ申請中の行だけを原子的に更新する。更新 0 件なら false。
  saveIfPending: (value: Approved) => Promise<boolean>
}>

type Failure = "invalid_id" | "forbidden" | "missing" | "conflict" | "self_approval"

export async function workflow(
  raw: unknown, actor: UserId, deps: Deps,
): Promise<Result<Approved, Failure>> {
  const parsed = parseRequestId(raw)
  if (!parsed.ok) return parsed
  if (!await deps.canApprove(actor, parsed.value)) {
    return { ok: false, error: "forbidden" }
  }
  const current = await deps.load(parsed.value)
  if (current === null) return { ok: false, error: "missing" }
  switch (current.kind) {
    case "approved":
      return { ok: false, error: "conflict" }
    case "pending": {
      const result = approve(current, actor, deps.clockMs())
      if (!result.ok) return result
      if (!await deps.saveIfPending(result.value)) {
        return { ok: false, error: "conflict" }
      }
      return result
    }
    default:
      return current satisfies never
  }
}
