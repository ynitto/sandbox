from dataclasses import replace
from approval import Approved, Deps, Err, Ok, Pending, RequestId, UserId, workflow


def test_workflow() -> None:
    pending = Pending(RequestId("r"), UserId("a"))
    actor = UserId("b")
    expected = Approved(pending.request_id, pending.applicant, actor, 100)
    saved: list[Approved] = []

    def save(value: Approved) -> bool:
        saved.append(value)
        return True

    deps = Deps(lambda user, key: True, lambda key: pending, lambda: 100, save)
    assert workflow(" ", actor, deps) == Err("invalid_id")
    assert workflow(123, actor, deps) == Err("invalid_id")
    denied = replace(deps, can_approve=lambda user, key: False)
    assert workflow("r", actor, denied) == Err("forbidden")
    assert workflow("r", actor, replace(deps, load=lambda key: None)) == Err("missing")
    assert workflow("r", actor, replace(deps, load=lambda key: expected)) == Err("conflict")
    assert workflow("r", pending.applicant, deps) == Err("self_approval")
    assert not saved
    race = replace(deps, save_if_pending=lambda value: False)
    assert workflow("r", actor, race) == Err("conflict")
    assert workflow(" r ", actor, deps) == Ok(expected)
    assert saved == [expected]


if __name__ == "__main__":
    test_workflow()
