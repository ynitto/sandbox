"""next_state.py の引数契約テスト。

現行契約（--context / --auto-eval / --eval）と、旧ハーネス互換レイヤー
（--list-conditions / --evals / --last-output / --output KEY=VALUE）の両方が
同じ遷移を出すことを確認する。fork 先の旧ハーネスはまだ旧引数で呼ぶ。
"""
import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "next_state.py"

WORKFLOW = """
name: triage
initial_state: classify
states:
  classify:
    output_key: kind
  bug:
    terminal: true
  feature:
    terminal: true
  ask:
    terminal: true
transitions:
  - from: classify
    to: bug
    condition_rule: "startswith:last_output:BUG"
    priority: 1
  - from: classify
    to: feature
    condition_rule: "startswith:kind:FEATURE"
    priority: 2
  - from: classify
    to: ask
    condition: "{{last_output}} が判断できない場合"
    priority: 3
"""


@pytest.fixture(scope="module")
def workflow(tmp_path_factory):
    path = tmp_path_factory.mktemp("statemachine") / "workflow.yaml"
    path.write_text(WORKFLOW, encoding="utf-8")
    return str(path)


def run(*args):
    result = subprocess.run([sys.executable, str(SCRIPT), *args],
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


# ── 現行契約: --context / --auto-eval / --eval ────────────────────────

def test_auto_eval_resolves_without_llm(workflow):
    listed = json.loads(run(workflow, "--state", "classify", "--auto-eval",
                            "--context", json.dumps({"last_output": "BUG in login"})))
    assert listed["resolved"] == "bug"
    assert listed["conditions"][0]["auto_result"] is True
    assert listed["conditions"][0]["needs_llm_eval"] is False


def test_auto_eval_uses_output_key_from_context(workflow):
    listed = json.loads(run(workflow, "--state", "classify", "--auto-eval",
                            "--context", json.dumps({"last_output": "FEATURE req",
                                                     "kind": "FEATURE req"})))
    assert listed["resolved"] == "feature"


def test_auto_eval_leaves_llm_condition_unresolved(workflow):
    listed = json.loads(run(workflow, "--state", "classify", "--auto-eval",
                            "--context", json.dumps({"last_output": "???",
                                                     "kind": "???"})))
    assert listed["resolved"] is None
    pending = [c for c in listed["conditions"] if c["needs_llm_eval"]]
    assert [c["to"] for c in pending] == ["ask"]


def test_auto_eval_renders_condition_template(workflow):
    listed = json.loads(run(workflow, "--state", "classify", "--auto-eval",
                            "--context", json.dumps({"last_output": "???",
                                                     "kind": "???"})))
    assert listed["conditions"][2]["condition"] == "??? が判断できない場合"


def test_eval_decides_with_context(workflow):
    assert run(workflow, "--state", "classify", "--eval", '{"2": true}',
               "--context", json.dumps({"last_output": "???", "kind": "???"})) == "ask"


def test_eval_is_overridden_by_condition_rule(workflow):
    assert run(workflow, "--state", "classify", "--eval", '{"2": true}',
               "--context", json.dumps({"last_output": "BUG"})) == "bug"


def test_rejects_non_object_context(workflow):
    result = subprocess.run(
        [sys.executable, str(SCRIPT), workflow, "--state", "classify",
         "--auto-eval", "--context", '["last_output"]'],
        capture_output=True, text=True)
    assert result.returncode == 1
    assert "JSON オブジェクト" in result.stderr


# ── 無条件トランジション: auto_advance ────────────────────────────────

CHAIN = """
initial_state: fetch
states:
  fetch: {}
  parse: {}
  done:
    terminal: true
transitions:
  - from: fetch
    to: parse
  - from: parse
    to: done
    condition_rule: "startswith:last_output:OK"
    priority: 1
  - from: parse
    to: fetch
    priority: 2
"""


@pytest.fixture(scope="module")
def chain(tmp_path_factory):
    path = tmp_path_factory.mktemp("chain") / "workflow.yaml"
    path.write_text(CHAIN, encoding="utf-8")
    return str(path)


def test_auto_advance_omits_conditions(chain):
    listed = json.loads(run(chain, "--state", "fetch", "--auto-eval",
                            "--context", json.dumps({"last_output": "なんでもよい"})))
    assert listed["auto_advance"] is True
    assert listed["next_state"] == "parse"
    assert "conditions" not in listed


def test_auto_advance_state_decides_without_eval(chain):
    assert run(chain, "--state", "fetch", "--eval", "{}") == "parse"


def test_unconditional_fallback_needs_no_llm(chain):
    """後続の無条件トランジションは前段が偽のときのフォールバックとして解決する。"""
    listed = json.loads(run(chain, "--state", "parse", "--auto-eval",
                            "--context", json.dumps({"last_output": "RETRY"})))
    assert "auto_advance" not in listed
    assert listed["resolved"] == "fetch"
    assert [c["needs_llm_eval"] for c in listed["conditions"]] == [False, False]
    assert run(chain, "--state", "parse", "--eval", "{}",
               "--context", json.dumps({"last_output": "RETRY"})) == "fetch"


def test_earlier_rule_wins_over_unconditional_fallback(chain):
    listed = json.loads(run(chain, "--state", "parse", "--auto-eval",
                            "--context", json.dumps({"last_output": "OK"})))
    assert listed["resolved"] == "done"
    assert run(chain, "--state", "parse", "--eval", "{}",
               "--context", json.dumps({"last_output": "OK"})) == "done"


# ── 組み込み変数 today / now ──────────────────────────────────────────

DATED = """
initial_state: report
states:
  report: {}
  done:
    terminal: true
transitions:
  - from: report
    to: done
    condition: "{{today}} / {{now}} の日報として成立している"
"""


@pytest.fixture(scope="module")
def dated(tmp_path_factory):
    path = tmp_path_factory.mktemp("dated") / "workflow.yaml"
    path.write_text(DATED, encoding="utf-8")
    return str(path)


def test_today_and_now_expand_without_being_passed(dated):
    today = __import__("datetime").date.today().isoformat()
    listed = json.loads(run(dated, "--state", "report", "--auto-eval",
                            "--context", json.dumps({"last_output": "書いた"})))
    condition = listed["conditions"][0]["condition"]
    assert condition.startswith(f"{today} / {today}")
    assert "{{" not in condition


def test_context_can_override_today(dated):
    listed = json.loads(run(dated, "--state", "report", "--auto-eval",
                            "--context", json.dumps({"last_output": "書いた",
                                                     "today": "2000-01-01"})))
    assert listed["conditions"][0]["condition"].startswith("2000-01-01 / ")


# ── 旧ハーネス互換: --list-conditions / --evals / --last-output / --output ──

def test_legacy_list_conditions_still_resolves(workflow):
    listed = json.loads(run(workflow, "--state", "classify", "--list-conditions",
                            "--last-output", "BUG in login"))
    assert listed["resolved"] == "bug"


def test_legacy_output_pair_feeds_condition_rule(workflow):
    assert run(workflow, "--state", "classify", "--evals", "{}",
               "--last-output", "FEATURE req", "--output", "kind=FEATURE req") == "feature"


def test_legacy_evals_decide_llm_condition(workflow):
    assert run(workflow, "--state", "classify", "--evals", '{"2": true}',
               "--last-output", "???", "--output", "kind=???") == "ask"


# ── 統合規則: --context が基準、旧引数は不足値の補完 ──────────────────

def test_context_wins_over_legacy_last_output(workflow):
    assert run(workflow, "--state", "classify", "--eval", "{}",
               "--last-output", "BUG",
               "--context", json.dumps({"last_output": "FEATURE", "kind": "FEATURE"})
               ) == "feature"


def test_legacy_fills_key_missing_from_context(workflow):
    assert run(workflow, "--state", "classify", "--eval", "{}",
               "--output", "kind=FEATURE req",
               "--context", json.dumps({"last_output": "unclear"})) == "feature"


# ── --state-action: 外部ハーネスが 1 ステートずつ渡す文 ────────────────

def test_state_action_renders_the_action_and_its_contract(tmp_path):
    path = tmp_path / "workflow.yaml"
    path.write_text(
        "name: act\ninitial_state: write\nstates:\n"
        "  write:\n    description: 書く\n    action: \"{{topic}} について書く\"\n"
        "    output_validator: \"startswith:OK,FAILED\"\n"
        "  done:\n    terminal: true\n    action: 仕上げる\n"
        "transitions:\n  - from: write\n    to: done\n    condition: \"\"\n",
        encoding="utf-8")
    data = json.loads(run(str(path), "--state", "write", "--state-action",
                          "--context", '{"topic":"検索"}'))
    assert data["action"] == "検索 について書く"
    assert data["output_validator"] == "startswith:OK,FAILED"
    assert data["terminal"] is False and data["judge_only"] is False
    done = json.loads(run(str(path), "--state", "done", "--state-action"))
    assert done["terminal"] is True and done["action"] == "仕上げる"


def test_states_lists_the_shape_of_the_definition(tmp_path):
    path = tmp_path / "workflow.yaml"
    path.write_text(WORKFLOW, encoding="utf-8")
    data = json.loads(run(str(path), "--states"))
    assert data["initial_state"] == "classify"
    assert {s["id"]: s["terminal"] for s in data["states"]} == {
        "classify": False, "bug": True, "feature": True, "ask": True}
    assert all(s["check"] is False for s in data["states"])


# ── judge_required と参照ファイル: 外部ハーネスが版を固定し、判定 AI 抜きで進めない口 ──────

def test_states_lists_references_and_judge_required(tmp_path):
    (tmp_path / "actions").mkdir()
    (tmp_path / "actions" / "work.md").write_text("作業する", encoding="utf-8")
    (tmp_path / "cond.md").write_text("終わった", encoding="utf-8")
    path = tmp_path / "workflow.yaml"
    path.write_text(
        "name: refs\ninitial_state: work\nstates:\n"
        "  work:\n    judge_required: true\n"
        "  kind:\n    judge:\n      question: どれか\n      choices: {A: a, B: b}\n    judge_required: false\n"
        "  done:\n    terminal: true\n"
        "transitions:\n  - from: work\n    to: kind\n    condition_file: cond.md\n"
        "  - from: kind\n    to: done\n    condition_rule: \"startswith:last_output:A\"\n"
        "  - from: kind\n    to: done\n    condition_rule: \"startswith:last_output:B\"\n",
        encoding="utf-8")
    data = json.loads(run(str(path), "--states"))
    assert data["references"] == ["actions/work.md", "cond.md"]
    assert {s["id"]: s["judge_required"] for s in data["states"]} == {"work": True, "kind": False, "done": None}
    action = json.loads(run(str(path), "--state", "work", "--state-action"))
    assert action["judge_required"] is True and action["action"] == "作業する"


def test_judge_required_must_be_a_real_boolean(tmp_path):
    from scripts.engine import load_workflow, validate_workflow

    path = tmp_path / "workflow.yaml"
    path.write_text(
        "name: strict\ninitial_state: work\nstates:\n"
        "  work:\n    action: 作業する\n    judge_required: \"yes\"\n"
        "  done:\n    terminal: true\n"
        "transitions:\n  - from: work\n    to: done\n    condition: \"\"\n",
        encoding="utf-8")
    errors = validate_workflow(load_workflow(path))
    assert any("judge_required は true か false" in e for e in errors)


def test_strict_refs_refuses_outside_and_linked_files_before_reading(tmp_path):
    from scripts.engine import UnsafeReference, load_workflow

    root = tmp_path / "m"
    root.mkdir()
    (tmp_path / "outside.md").write_text("外の文", encoding="utf-8")
    path = root / "workflow.yaml"
    body = ("name: refs\ninitial_state: work\nstates:\n  work:\n    action_file: {ref}\n"
            "  done:\n    terminal: true\ntransitions:\n  - from: work\n    to: done\n    condition: \"\"\n")
    path.write_text(body.format(ref="../outside.md"), encoding="utf-8")
    assert load_workflow(path).states["work"].action == "外の文"   # 既定は従来どおり
    with pytest.raises(UnsafeReference):
        load_workflow(path, strict_references=True)
    out = subprocess.run([sys.executable, str(SCRIPT), str(path), "--states", "--strict-refs"],
                         capture_output=True, text=True, encoding="utf-8")
    assert out.returncode == 1 and "外のファイル" in out.stderr and "外の文" not in out.stdout
    try:
        (root / "linked.md").symlink_to(tmp_path / "outside.md")
    except (OSError, NotImplementedError):
        pytest.skip("リンクを作れない")
    path.write_text(body.format(ref="linked.md"), encoding="utf-8")
    with pytest.raises(UnsafeReference):
        load_workflow(path, strict_references=True)


@pytest.mark.parametrize("retry,verify,field", [
    ("always", "一覧", "effect_retry"),
    (True, "一覧", "effect_retry"),
    (None, "一覧", "effect_retry"),
    ("never", None, "effect_verify"),
    ("once_after_verify", None, "effect_verify"),
    ("never", "", "effect_verify"),
    ("once_after_verify", "   ", "effect_verify"),
    ("never", 42, "effect_verify"),
])
def test_invalid_effect_retry(tmp_path, retry, verify, field):
    from scripts.engine import load_workflow, validate_workflow

    path = tmp_path / "workflow.yaml"
    fields = f"effect_retry: {json.dumps(retry)}"
    if verify is not None:
        fields += f"\n    effect_verify: {json.dumps(verify, ensure_ascii=False)}"
    path.write_text(WORKFLOW.replace("output_key: kind", fields), encoding="utf-8")
    wf = load_workflow(path)
    error = wf.states["classify"].effect_retry_error
    assert field in error and error in validate_workflow(wf)
    result = subprocess.run([sys.executable, str(SCRIPT), str(path), "--states"],
                            capture_output=True, text=True)
    assert result.returncode != 0 and error in result.stderr


@pytest.mark.parametrize("retry", ["never", "once_after_verify", ""])
def test_effect_retry_payload(tmp_path, retry):
    from scripts.engine import load_workflow, validate_workflow

    path = tmp_path / "workflow.yaml"
    fields = f"effect_retry: {retry}\n    effect_verify: 登録一覧" if retry else "output_key: kind"
    path.write_text(WORKFLOW.replace("output_key: kind", fields), encoding="utf-8")
    wf = load_workflow(path)
    assert not validate_workflow(wf)
    state = wf.states["classify"]
    assert state.effect_retry == retry
    assert state.effect_verify == ("登録一覧" if retry else "")
    for flag in ("--state-action", "--state-check"):
        payload = json.loads(run(str(path), "--state", "classify", flag))
        if retry:
            assert payload["effect_retry"] == retry
            assert payload["effect_verify"] == "登録一覧"
        else:
            assert "effect_retry" not in payload and "effect_verify" not in payload


@pytest.mark.parametrize("fields", [
    "effect_verify: 登録一覧",
    "effect_retry: never\n    effect_verify: 登録一覧\n    check_retries: 1",
    "effect_retry: once_after_verify\n    effect_verify: 登録一覧\n    max_retries: 1",
    "effect_retry: never\n    effect_verify: \"一覧\\n詳細\"",
])
def test_effect_retry_conflicts_and_lone_verify(tmp_path, fields):
    from scripts.engine import load_workflow, validate_workflow
    path = tmp_path / "workflow.yaml"
    path.write_text(WORKFLOW.replace("output_key: kind", fields), encoding="utf-8")
    assert validate_workflow(load_workflow(path))
    for flag in ("--state-action", "--state-check"):
        result = subprocess.run([sys.executable, str(SCRIPT), str(path),
                                 "--state", "classify", flag],
                                capture_output=True, text=True)
        assert result.returncode != 0
