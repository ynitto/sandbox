"""申請の承認。リポジトリは検証済みの状態を返す。時刻は Unix ミリ秒。"""
from collections.abc import Callable
from dataclasses import dataclass
from typing import Generic, Literal, NewType, TypeVar, assert_never

T = TypeVar("T")
E = TypeVar("E")


@dataclass(frozen=True)
class Ok(Generic[T]):
    value: T


@dataclass(frozen=True)
class Err(Generic[E]):
    error: E


RequestId = NewType("RequestId", str)
UserId = NewType("UserId", str)


def parse_request_id(raw: object) -> Ok[RequestId] | Err[Literal["invalid_id"]]:
    if not isinstance(raw, str) or not raw.strip():
        return Err("invalid_id")
    return Ok(RequestId(raw.strip()))


@dataclass(frozen=True)
class Pending:
    request_id: RequestId
    applicant: UserId


@dataclass(frozen=True)
class Approved:
    request_id: RequestId
    applicant: UserId
    approved_by: UserId
    approved_at_ms: int


Request = Pending | Approved


def approve(
    pending: Pending, actor: UserId, now_ms: int
) -> Ok[Approved] | Err[Literal["self_approval"]]:
    if actor == pending.applicant:
        return Err("self_approval")
    return Ok(Approved(pending.request_id, pending.applicant, actor, now_ms))


@dataclass(frozen=True)
class Deps:
    can_approve: Callable[[UserId, RequestId], bool]
    load: Callable[[RequestId], Request | None]
    clock_ms: Callable[[], int]
    # 同一 ID かつ申請中の行だけを原子的に更新する。更新 0 件なら False。
    save_if_pending: Callable[[Approved], bool]


Failure = Literal["invalid_id", "forbidden", "missing", "conflict", "self_approval"]


def workflow(raw: object, actor: UserId, deps: Deps) -> Ok[Approved] | Err[Failure]:
    parsed = parse_request_id(raw)
    if isinstance(parsed, Err):
        return Err(parsed.error)
    if not deps.can_approve(actor, parsed.value):
        return Err("forbidden")
    current = deps.load(parsed.value)
    if current is None:
        return Err("missing")
    if isinstance(current, Approved):
        return Err("conflict")
    if isinstance(current, Pending):
        result = approve(current, actor, deps.clock_ms())
        if isinstance(result, Err):
            return Err(result.error)
        if not deps.save_if_pending(result.value):
            return Err("conflict")
        return result
    assert_never(current)
