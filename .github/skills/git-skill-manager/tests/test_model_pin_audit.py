"""model_pin_audit.py の CLI テスト。"""
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
from model_pin_audit import main


AGENT = ".github/agents/test.agent.md"
PROMPT = ".github/prompts/test.prompt.md"
SETTINGS = ".github/copilot/settings.json"
TODAY = "2026-12-07"


def write_file(root, path, content):
    target = root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    return target


def run_audit(root, *args):
    return main([str(root), "--today", TODAY, *args])


@pytest.mark.parametrize("model", ["Claude Fable 5", "claude-fable-5", "CLAUDE__FABLE  5"])
def test_scalar_pin(tmp_path, capsys, model):
    write_file(tmp_path, AGENT, f'---\nmodel: "{model}" # 固定モデル\n---\n')
    assert run_audit(tmp_path) == 1
    out = capsys.readouterr().out
    assert f"{AGENT}:2 {model}" in out
    assert "2026-12-14" in out
    assert "Claude Fable 5.2" in out


def test_alternative_and_markdown_body_do_not_match(tmp_path):
    write_file(tmp_path, AGENT, "---\nmodel: Claude Fable 5.2\n---\nmodel: Claude Fable 5\n")
    write_file(tmp_path, PROMPT, "# 本文\n---\nmodel: Claude Fable 5\n---\n")
    assert run_audit(tmp_path) == 0


@pytest.mark.parametrize(
    ("frontmatter", "expected_line"),
    [
        ("models: ['Unknown, fallback', 'Claude Fable 5']", 2),
        ("model:\n  - Unknown\n  - 'Claude Fable 5' # 固定モデル", 4),
        ("models:\n- Unknown\n- Claude Fable 5", 4),
    ],
)
def test_model_lists(tmp_path, capsys, frontmatter, expected_line):
    write_file(tmp_path, PROMPT, f"---\n{frontmatter}\n---\n")
    assert run_audit(tmp_path, "--json") == 1
    findings = json.loads(capsys.readouterr().out)["findings"]
    assert [(item["line"], item["model"]) for item in findings] == [(expected_line, "Claude Fable 5")]


@pytest.mark.parametrize(
    ("specification", "line", "model"),
    [("model: New Model\n", 3, "New Model"), ("models: []\n", 2, None), ("", 2, None)],
)
def test_required_without_fallback(tmp_path, capsys, specification, line, model):
    write_file(tmp_path, AGENT, f"---\nmodel-policy: 'required'\n{specification}---\n")
    assert run_audit(tmp_path, "--json") == 1
    assert json.loads(capsys.readouterr().out) == {
        "findings": [{
            "path": AGENT,
            "line": line,
            "model": model,
            "reason": "required_without_fallback",
            "deprecation_date": None,
            "alternative": None,
        }],
    }


def test_required_with_fallback(tmp_path):
    write_file(tmp_path, AGENT, "---\nmodelPolicy: required\nmodels: [New Model, Other Model]\n---\n")
    assert run_audit(tmp_path) == 0


def test_required_with_duplicate_pins_has_no_fallback(tmp_path, capsys):
    write_file(tmp_path, AGENT, "---\nmodel-policy: required\nmodels: [New Model, new_model]\n---\n")
    assert run_audit(tmp_path, "--json") == 1
    findings = json.loads(capsys.readouterr().out)["findings"]
    assert [(item["line"], item["model"], item["reason"]) for item in findings] == [
        (3, "New Model", "required_without_fallback"),
    ]


def test_required_and_deprecated_are_reported_in_order(tmp_path, capsys):
    write_file(tmp_path, AGENT, "---\nmodel-policy: required\nmodel: Grok 4.6\n---\n")
    assert run_audit(tmp_path, "--json") == 1
    findings = json.loads(capsys.readouterr().out)["findings"]
    assert [(item["line"], item["reason"]) for item in findings] == [
        (3, "deprecated"),
        (3, "required_without_fallback"),
    ]


@pytest.mark.parametrize("extension", ["yml", "yaml"])
def test_workflow_pins(tmp_path, capsys, extension):
    path = f".github/workflows/test.{extension}"
    write_file(
        tmp_path, path,
        "env:\n"
        "  COPILOT_MODEL: Gemini 3.8 Flash # YAML のスカラー\n"
        "steps:\n"
        "  - run: copilot --model 'Claude Fable 5' --verbose\n"
        "  - run: copilot --model=grok-4.6\n"
        '  - run: COPILOT_MODEL="Kimi K3" copilot\n'
        "  - run: copilot --model ${{ inputs.model }}\n"
        '  - run: COPILOT_MODEL="${{ inputs.model }}" copilot\n'
        "  # - run: copilot --model=claude-fable-5\n",
    )
    assert run_audit(tmp_path, "--json") == 1
    findings = json.loads(capsys.readouterr().out)["findings"]
    assert [(item["path"], item["line"], item["model"]) for item in findings] == [
        (path, 2, "Gemini 3.8 Flash"),
        (path, 4, "Claude Fable 5"),
        (path, 5, "grok-4.6"),
        (path, 6, "Kimi K3"),
    ]
    assert findings[-1]["alternative"] is None


@pytest.mark.parametrize(
    "content",
    [
        '{\n  "model": "Claude Fable 5"\n}\n',
        '{\n  "model": "Claude Fable 5",\n}\n',
        '{\n  "m\\u006fdel":\n    "Claude Fable \\u0035"\n}\n',
    ],
)
def test_settings_and_json_shape(tmp_path, capsys, content):
    write_file(tmp_path, SETTINGS, content)
    assert run_audit(tmp_path, "--json") == 1
    assert json.loads(capsys.readouterr().out) == {
        "findings": [{
            "path": SETTINGS,
            "line": 2,
            "model": "Claude Fable 5",
            "reason": "deprecated",
            "deprecation_date": "2026-12-14",
            "alternative": "Claude Fable 5.2",
        }],
    }


@pytest.mark.parametrize(("today", "days", "exit_code"), [
    (TODAY, "6", 0),
    (TODAY, "7", 1),
    ("2026-12-14", "0", 1),
    ("2026-12-15", "0", 1),
])
def test_cutoff(tmp_path, today, days, exit_code):
    write_file(tmp_path, AGENT, "---\nmodel: Claude Fable 5\n---\n")
    assert main([str(tmp_path), "--today", today, "--within-days", days]) == exit_code


def test_empty_repository(tmp_path, capsys):
    assert run_audit(tmp_path) == 0
    assert "検出事項なし" in capsys.readouterr().out


@pytest.mark.parametrize("args", [
    ["--today", "2026-02-30"],
    ["--within-days", "-1"],
    ["--within-days", "invalid"],
])
def test_invalid_arguments(tmp_path, capsys, args):
    assert main([str(tmp_path), *args]) == 2
    assert capsys.readouterr().err


@pytest.mark.parametrize("content", [None, "{", '{"deprecations": []}'])
def test_deprecations_errors(tmp_path, capsys, content):
    table = tmp_path / "table.json"
    if content is not None:
        table.write_text(content, encoding="utf-8")
    assert run_audit(tmp_path, "--deprecations", str(table)) == 2
    assert str(table) in capsys.readouterr().err


def test_unclosed_frontmatter_keeps_pins_and_required_policy(tmp_path, capsys):
    write_file(tmp_path, AGENT, "---\nmodel-policy: required\nmodel: Claude Fable 5")
    assert run_audit(tmp_path, "--json") == 1
    findings = json.loads(capsys.readouterr().out)["findings"]
    assert [(item["line"], item["reason"]) for item in findings] == [
        (3, "deprecated"),
        (3, "required_without_fallback"),
    ]


def test_indented_frontmatter_keys(tmp_path, capsys):
    write_file(tmp_path, AGENT, "---\n  modelPolicy: required\n  model: Claude Fable 5\n---\n")
    assert run_audit(tmp_path, "--json") == 1
    findings = json.loads(capsys.readouterr().out)["findings"]
    assert [(item["line"], item["reason"]) for item in findings] == [
        (3, "deprecated"),
        (3, "required_without_fallback"),
    ]


@pytest.mark.parametrize("indicator", ["|", ">", "|-"])
def test_frontmatter_skips_block_scalar(tmp_path, capsys, indicator):
    write_file(
        tmp_path, AGENT,
        f"---\nmodel-policy: required\nmodel: {indicator}\n  model: Claude Fable 5\n---\n",
    )
    assert run_audit(tmp_path, "--json") == 1
    findings = json.loads(capsys.readouterr().out)["findings"]
    assert [(item["line"], item["model"], item["reason"]) for item in findings] == [
        (2, None, "required_without_fallback"),
    ]


def test_settings_use_parsed_values(tmp_path, capsys):
    write_file(
        tmp_path, SETTINGS,
        '{\n'
        '  "model": "Claude Fable 5",\n'
        '  "model": null,\n'
        '  "nested": [{"model": {"name": "Claude Fable 5"}},\n'
        '             {"model": "Grok 4.6"},\n'
        '             {"model": "Grok 4.6"}]\n'
        '}\n',
    )
    assert run_audit(tmp_path, "--json") == 1
    findings = json.loads(capsys.readouterr().out)["findings"]
    assert [(item["line"], item["model"]) for item in findings] == [
        (5, "Grok 4.6"),
        (6, "Grok 4.6"),
    ]


@pytest.mark.parametrize("cross_entry_collision", [False, True])
def test_normalized_deprecation_keys(tmp_path, capsys, cross_entry_collision):
    entry = {
        "model": "Claude Fable 5",
        "aliases": ["CLAUDE__FABLE-5"],
        "alternative": None,
        "deprecation_date": TODAY,
    }
    entries = [entry]
    if cross_entry_collision:
        entries.append({**entry, "model": "Other", "aliases": ["claude-fable-5"]})
    table = write_file(tmp_path, "table.json", json.dumps({
        "source": "test", "updated": TODAY, "deprecations": entries,
    }))
    write_file(tmp_path, AGENT, "---\nmodel: Claude Fable 5\n---\n")
    assert run_audit(tmp_path, "--json", "--deprecations", str(table)) == (
        2 if cross_entry_collision else 1
    )
    result = json.loads(capsys.readouterr().out)
    if cross_entry_collision:
        assert result["findings"] == []
        assert "廃止表の形式エラー" in result["error"]
        assert "claude-fable-5" in result["error"]
    else:
        assert [item["model"] for item in result["findings"]] == ["Claude Fable 5"]


def test_target_files_skip_directories(tmp_path):
    for path in (AGENT, PROMPT, SETTINGS, ".github/workflows/test.yml"):
        (tmp_path / path).mkdir(parents=True)
    assert run_audit(tmp_path) == 0


@pytest.mark.parametrize("value", ["$MODEL", "$(pick_model)", '"$MODEL"'])
def test_workflow_skips_shell_expansions(tmp_path, value):
    write_file(
        tmp_path, ".github/workflows/test.yml",
        f"env:\n  COPILOT_MODEL: {value}\n"
        f"steps:\n  - run: COPILOT_MODEL={value} copilot --model {value}\n",
    )
    table = write_file(tmp_path, "table.json", json.dumps({
        "source": "test", "updated": TODAY,
        "deprecations": [
            {"model": model, "aliases": [], "alternative": None, "deprecation_date": TODAY}
            for model in ("$MODEL", "$(pick_model)")
        ],
    }))
    assert run_audit(tmp_path, "--deprecations", str(table)) == 0


@pytest.mark.parametrize("args", [
    ["--within-days", "invalid"],
    ["--today", "invalid"],
    ["--deprecations", "missing-table.json"],
])
def test_json_errors(tmp_path, capsys, args):
    assert main([str(tmp_path), *args, "--json"]) == 2
    result = json.loads(capsys.readouterr().out)
    assert result == {"error": result["error"], "findings": []}
    assert isinstance(result["error"], str) and result["error"]


def test_gitlab_code_quality_reports_valid_locations_and_stable_fingerprints(tmp_path, capsys):
    body = "model-policy: required\nmodels:\n  - Claude Fable 5\n  - claude-fable-5\n"
    path = write_file(tmp_path, AGENT, f"---\n{body}---\n")
    assert run_audit(tmp_path, "--gitlab-code-quality") == 1
    report = json.loads(capsys.readouterr().out)
    assert [item["check_name"] for item in report] == [
        "model-pin-audit.deprecated", "model-pin-audit.deprecated", "model-pin-audit.required_without_fallback",
    ]
    assert [item["location"] for item in report] == [
        {"path": AGENT, "lines": {"begin": line}} for line in (4, 5, 4)
    ]
    assert [item["severity"] for item in report] == ["major", "major", "minor"]
    assert "2026-12-14" in report[0]["description"]
    fingerprints = [item["fingerprint"] for item in report]
    assert len(set(fingerprints)) == 3
    assert all(len(bytes.fromhex(value)) == 32 for value in fingerprints)

    path.write_text(f"---\n# 説明を追加\n\n{body}---\n", encoding="utf-8")
    assert run_audit(tmp_path, "--gitlab-code-quality") == 1
    shifted = json.loads(capsys.readouterr().out)
    assert [item["location"]["lines"]["begin"] for item in shifted] == [6, 7, 6]
    assert [item["fingerprint"] for item in shifted] == fingerprints


def test_gitlab_code_quality_only_emits_array_on_successful_audit(tmp_path, capsys):
    assert run_audit(tmp_path, "--gitlab-code-quality") == 0
    assert json.loads(capsys.readouterr().out) == []
    assert run_audit(tmp_path, "--gitlab-code-quality", "--deprecations", str(tmp_path / "missing")) == 2
    result = capsys.readouterr()
    assert result.out == ""
    assert result.err
    assert run_audit(tmp_path, "--gitlab-code-quality", "--json") == 2
    assert capsys.readouterr().err
