"""ステートマシンを指名した依頼を、マシンの 1 ステートずつ Luna に渡す（Luna 向けの段階 2 の残り）。

マシンが正本。goalie は statemachine-use の next_state.py で開始ステート・アクション文・遷移を出し、
自分では遷移を作らない。Luna には「いまのステートでやること・答えの形・報告コマンド」だけを渡す。

決まり（2026-12-26 にくもじろう・もふおと合意）:
- 名前を指名して定義が見つからない・statemachine-use が無いか古いときは、通常の依頼に戻さず確認待ちにする
  （工程を飛ばさない）。
- 開始時にマシンの名前・定義のパス・定義一式のハッシュ・実行 ID を固定し、定義フォルダを受け箱へ写して
  写しで回す。定義が参照するファイル（action_file など）は定義フォルダの中の実体だけ（外・リンクは拒否）。
  提示・判定・報告の前ごとに、写しと元の定義が固定したハッシュのままか確かめ、変わっていたら止める。
- 次のステートへの入場（選択肢の生成・判定だけのステートの判定）が済むまで報告の受領を確定しない。
  途中で止まったら、同じ報告の送り直しで同じステートの入場からやり直す。
- 遷移は報告の目印ごとに 1 回だけ（同じ報告の送り直しでは進まない）。
- 機械で決まる条件（condition_rule）は先に決める。決まらない分岐は、Luna の「結果」と判定 AI の独立した
  答え（Luna の結論を見せない）を比べ、一致で遷移。割れたら根拠を足す手を 1 回だけ出し、なお割れたら
  両者の判断と根拠を残して確認待ち。判定 AI の確度不足・一致する遷移が無い（NONE）も確認待ち。
- 判定だけのステートは判定 AI だけで決める。判定 AI が無いとき、Luna が定義の短い生成用の文で 1 語答えるのは
  そのステートに judge_required: false と明示したときだけ。true か未指定なら確認待ち。
- judge_required: true の作業のステートも、判定 AI が無ければ Luna に渡す前に確認待ち。
- 必須の入力が依頼文に無ければ推測せず確認待ち。手の上限を超えたら確認待ち。

検査（check）を宣言したステートは、Luna の報告のあと goalie が実行する（check_gate）。人がウィザードの
「検査の承認」で承認した版の定義だけ（実効権限 = 承認 ∩ 最新の policy）。承認が無い・変わった・deny に当たる・
起動できない・時間切れは確認待ち。落ちたら check_retries まで同じステートをやり直し、尽きたら
check_on_exhausted（escalate は確認待ち、error は失敗、continue は「未合格のまま続行」と記録して進む）。
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import stat
import subprocess
import sys
import uuid
from pathlib import Path

SCRIPT = "statemachine-use/scripts/next_state.py"
MAX_STEPS = 30            # マシンの max_steps より小さければこちら
CALL_TIMEOUT = 60
JUDGE_TIMEOUT = 120
OUTPUT_LIMIT = 6000       # 1 ステートの出力として持つ量（判定・次のアクションの {{last_output}} に使う）
UNKNOWN = "0"             # 「分からない」の選択肢
RESULT_LINE = re.compile(r"^\s*結果\s*[:：]\s*(\d+)\s*(?:根拠\s*[:：]\s*(.*))?$")


class MachineError(Exception):
    """マシンを回せない（定義・スキルの呼び出しの失敗）。人に知らせて止める理由になる。"""


class DefinitionChanged(MachineError):
    """固定した定義（写しか元）が変わった。"""


from check_gate import GateError  # noqa: E402  検査を実行してよいと言えない（確認待ちの理由）


# ---------------------------------------------------------------- 定義の場所と固定
def find_workflow(box: Path, to: str, name: str) -> "Path | None":
    """依頼が指名したマシンの workflow.yaml。作業フォルダの .statemachine と、共通フォルダ（auto_routing.statemachines）。"""
    import runner

    roots = [Path(to) / ".statemachine"] if to else []
    try:
        store = (runner.load_targets(box).get("auto_routing") or {}).get("statemachines")
    except (OSError, ValueError, AttributeError):
        store = None
    if isinstance(store, str) and store.strip():
        roots.append(Path(store))
    try:   # 受け箱の索引（route-sync）に載った共通フォルダのマシン（索引のフォルダを登録の起点にする）
        index = json.loads((box / runner.route_sync.INDEX_NAME).read_text(encoding="utf-8-sig"))
        for item in (index.get("machines") if isinstance(index, dict) else None) or []:
            if (isinstance(item, dict) and item.get("name") == name and isinstance(item.get("folder"), str)
                    and isinstance(item.get("path"), str) and Path(item["path"]) == Path(item["folder"]) / name):
                roots.append(Path(item["folder"]))
    except (OSError, ValueError, AttributeError):
        pass
    if not re.fullmatch(r"[^\\/:*?\"<>|\x00]+", name) or name in (".", ".."):
        return None
    for root in roots:
        # 登録の起点（.statemachine・共通フォルダ）から workflow.yaml まで、どの要素もリンクでない実体か
        chain = (root, root / name, root / name / "workflow.yaml")
        if all(_plain(part) for part in chain) and chain[-1].is_file():
            return chain[-1].absolute()
    return None


def _link(path: Path) -> bool:
    return path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction())


def _plain(path: Path) -> bool:
    """リンク（symlink・junction などの再解析ポイント）でない実体か（無ければ False）。"""
    import runner

    return runner.route_sync.plain_path(path, lambda mode: stat.S_ISDIR(mode) or stat.S_ISREG(mode))


def definition_files(workflow: Path, references: list) -> list:
    """版に入れるファイル（workflow.yaml と参照ファイル）の定義フォルダからの相対パス。"""
    names = {workflow.name, *[str(ref).replace("\\", "/").strip() for ref in references]}
    return sorted(name[2:] if name.startswith("./") else name for name in names)


def definition_digest(workflow: Path, files: list) -> str:
    """定義一式（workflow.yaml と参照ファイル）のハッシュ。無い・リンクを通るファイルがあれば MachineError。"""
    folder = workflow.parent
    digest = hashlib.sha256()
    for name in files:
        current = folder
        for part in [p for p in name.split("/") if p not in ("", ".")]:
            current = current / part
            if not _plain(current):
                raise MachineError(f"マシンの定義のファイルが無いか、リンクを通っています: {name}")
        digest.update(name.encode() + b"\0")
        digest.update(current.read_bytes() + b"\0")
    return digest.hexdigest()


def _check_references(root: Path, references: list) -> None:
    """定義が読み込むファイルが、定義フォルダの中のリンクでない実体か。違えば MachineError。"""
    real_root = root.resolve(strict=True)
    for ref in references:
        if not isinstance(ref, str) or not ref.strip():
            raise MachineError("マシンの定義に空の参照ファイルがあります")
        parts = re.split(r"[\\/]", ref)
        if Path(ref).is_absolute() or re.match(r"^[A-Za-z]:", ref.strip()) or ".." in parts or ref.strip().startswith(("/", "\\")):
            raise MachineError(f"マシンの定義が定義フォルダの外のファイルを参照しています: {ref}")
        path = root / ref
        chain = [path, *[parent for parent in path.parents if parent != root and parent.is_relative_to(root)]]
        if any(_link(part) for part in chain):
            raise MachineError(f"マシンの定義が参照するファイルにリンクがあります: {ref}")
        if not path.is_file() or not path.resolve(strict=True).is_relative_to(real_root):
            raise MachineError(f"マシンの定義が参照するファイルが定義フォルダの中にありません: {ref}")


def snapshot_dir(box: Path, job_id: str) -> Path:
    import runner

    return box / runner.STEPS_DIR / f"{job_id}.machine"


def _snapshot(box: Path, job_id: str, workflow: Path, files: list, digest: str) -> Path:
    """版に入れるファイルだけを受け箱へ写す（以後の呼び出しは写しを読む）。写しのハッシュが合わなければ MachineError。"""
    target = snapshot_dir(box, job_id)
    if target.exists():
        shutil.rmtree(target)
    for name in files:
        destination = target / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes((workflow.parent / name).read_bytes())
    copied = target / workflow.name
    if definition_digest(copied, files) != digest:
        raise DefinitionChanged("写している間にステートマシンの定義が変わりました")
    return copied.absolute()


def _verify(data: dict) -> None:
    """写しと元の定義が固定したハッシュのままか。違えば DefinitionChanged。"""
    cfg = data["config"]["machine"]
    try:
        same = all(definition_digest(Path(cfg[key]), cfg["files"]) == cfg["digest"] for key in ("workflow", "source"))
    except (OSError, MachineError, KeyError):
        same = False
    if not same:
        raise DefinitionChanged("作業中にステートマシンの定義が変わりました")


# ---------------------------------------------------------------- next_state.py と判定 AI
def _script(box: Path) -> "Path | None":
    import runner

    return runner.installed_skill(box, SCRIPT)


def runner_env(script: Path) -> dict:
    """next_state.py の起動の環境変数（runner.run_skill と同じ最小の形。PYTHONPATH などは継承しない）。"""
    import runner

    return runner.skill_env(script)


def call(box: Path, workflow: Path, *args: str, context: "dict | None" = None) -> "tuple[int, str]":
    """next_state.py を呼ぶ。（終了コード, 標準出力）。起動できなければ MachineError。"""
    import runner

    script = _script(box)
    if script is None:
        raise MachineError("statemachine-use が入っていません")
    # 起動先（workflow のフォルダ）がスキルの置き場の中にある・置き場を含むなら動かさない
    problem = runner.skill_place_problem(runner.skill_home(box).absolute() / "skills", [workflow.parent])
    if problem:
        raise MachineError(f"next_state.py を実行しません（{problem}）")
    argv = [sys.executable, str(script), str(workflow), *args, "--strict-refs"]
    if context is not None:
        argv += ["--context", json.dumps(context, ensure_ascii=False)]
    try:
        done = subprocess.run(argv, capture_output=True, timeout=CALL_TIMEOUT, stdin=subprocess.DEVNULL,
                              cwd=str(workflow.parent), env=runner_env(script))
    except (OSError, subprocess.SubprocessError) as error:
        raise MachineError(f"next_state.py を実行できません（{error}）") from None
    out = done.stdout.decode("utf-8", errors="replace").strip()
    if done.returncode not in (0, 3, 4):
        err = done.stderr.decode("utf-8", errors="replace").strip().splitlines()
        raise MachineError(f"next_state.py が失敗しました（{(err or ['終了コード ' + str(done.returncode)])[-1][:200]}）")
    return done.returncode, out


def call_json(box: Path, workflow: Path, *args: str, context: "dict | None" = None) -> dict:
    code, out = call(box, workflow, *args, context=context)
    try:
        data = json.loads(out)
    except ValueError:
        raise MachineError(f"next_state.py の出力を読めません（{' '.join(args)}）") from None
    if not isinstance(data, dict):
        raise MachineError("next_state.py の出力が JSON オブジェクトではありません")
    data["_code"] = code
    return data


def judge_available() -> bool:
    """agent-herd の判定 AI が設定済みか（statemachine-use の judge_bridge.judge_configured と同じ確かめ方）。"""
    exe = shutil.which("agent-herd")
    if not exe:
        return False
    try:
        done = subprocess.run([exe, "config", "--check", "judge"], capture_output=True, timeout=20,
                              stdin=subprocess.DEVNULL)
        info = json.loads(done.stdout.decode("utf-8", errors="replace").strip() or "{}")
    except (OSError, subprocess.SubprocessError, ValueError):
        return False
    return done.returncode == 0 and isinstance(info, dict) and info.get("mode") == "pinned"


def run_judge(questions: dict, text: str) -> "str | None":
    """agent-herd judge の標準出力（{"answers": …}）。使えない・失敗なら None。"""
    exe = shutil.which("agent-herd")
    if not exe:
        return None
    try:
        done = subprocess.run([exe, "judge", "--questions", json.dumps(questions, ensure_ascii=False)],
                              input=text.encode("utf-8"), capture_output=True, timeout=JUDGE_TIMEOUT)
    except (OSError, subprocess.SubprocessError):
        return None
    out = done.stdout.decode("utf-8", errors="replace").strip()
    return out if done.returncode in (0, 1) and out else None


# ---------------------------------------------------------------- 渡された入力
def input_problem(declared: list, given: dict) -> str:
    """依頼と一緒に渡された入力が宣言に合わない理由。合えば空。"""
    decl = {i["key"]: i for i in declared if i.get("key")}
    unknown = sorted(set(given) - set(decl))
    if unknown:
        return f"マシンの宣言に無い入力があります: {'・'.join(unknown)}"
    for key, value in given.items():
        if isinstance(value, bool) or not isinstance(value, (str, int, float)):
            return f"入力 {key} は文字列か数値で書きます"
        options = decl[key].get("options")
        if options and str(value).strip() and str(value).strip() not in options:
            return f"入力 {key} は {' か '.join(options)} のどれかにします"
    missing = [str(i.get("label") or key) for key, i in decl.items()
               if i.get("required", True) is not False and i.get("default") in (None, "")
               and not str(given.get(key, "")).strip()]
    return f"必須の入力（{'・'.join(missing)}）がありません" if missing else ""


def check_inputs(box: Path, to: str, name: str, given: dict) -> None:
    """提出時に、渡された入力をいまの定義の宣言と照らす。合わなければ MachineError。"""
    workflow = find_workflow(box, to, name)
    if workflow is None:
        raise MachineError(f"ステートマシン {name} の定義が見つかりません")
    problem = input_problem(call_json(box, workflow, "--states").get("inputs") or [], given)
    if problem:
        raise MachineError(problem)


# ---------------------------------------------------------------- 始める
def start(box: Path, job_id: str, to: str, meta: dict) -> "dict | None":
    """1 ステートずつの記録を作る。None なら従来の 1 通で渡す（検査のあるマシン）。

    名前を指名して定義が見つからない・壊れている・statemachine-use が無いか古いときは、止まった記録を作る
    （工程を飛ばさない）。
    """
    import runner

    name = meta["machine"]
    data = {"version": 2, "kind": "machine", "job_id": job_id, "dir": to, "at": 2, "config": {},
            "words": [], "references": "", "searches": {}, "check": None, "check_tries": 0, "check_output": "",
            "outcome": None, "work": "", "artifacts": [], "record": "なし（ステートマシンの依頼）",
            "times": {"2": runner._now_iso()}, "ticket": None, "accepted": [], "reply": False,
            "machine": {"name": name, "phase": "state", "state": None, "n": 0, "inputs": {}, "history": [],
                        "last_output": "", "choices": [], "luna": None, "judge": None, "evidence": False}}
    if meta.get("machine_only") and runner.steps_config(box, to) is None:
        return _stopped(box, data, "machine-target", "登録先が変更されたため、1 ステートずつ実行できません")
    old = f"statemachine-use が入っていないか古いため、指名されたステートマシン {name} を 1 ステートずつ回せません"
    if _script(box) is None:
        return _stopped(box, data, "machine-skill", old)
    workflow = find_workflow(box, to, name)
    if workflow is None:
        return _stopped(box, data, "machine-missing", f"指名されたステートマシン {name} の定義が見つかりません")
    try:
        shape = call_json(box, workflow, "--states")   # 参照ファイルは next_state.py が読む前に確かめる（--strict-refs）
    except MachineError as error:
        if "--states" in str(error) or "unrecognized" in str(error):
            return _stopped(box, data, "machine-skill", old)
        return _stopped(box, data, "machine-invalid", str(error))
    except OSError as error:
        return _stopped(box, data, "machine-invalid", f"マシンの定義を読めません（{error}）")
    if not isinstance(shape.get("references"), list):
        return _stopped(box, data, "machine-skill", old)
    try:
        _check_references(workflow.parent, shape["references"])
        files = definition_files(workflow, shape["references"])
        digest = definition_digest(workflow, files)
        copied = _snapshot(box, job_id, workflow, files, digest)
        if definition_digest(workflow, files) != digest:
            raise DefinitionChanged("写している間にステートマシンの定義が変わりました")
    except (OSError, MachineError) as error:
        return _stopped(box, data, "machine-invalid", str(error) if isinstance(error, MachineError)
                        else f"マシンの定義を写せません（{error}）")
    data["config"] = {"machine": {"name": name, "workflow": str(copied), "source": str(workflow), "digest": digest, "files": files,
                                  "run_id": uuid.uuid4().hex, "judge": judge_available()},
                      "max_steps": min(MAX_STEPS, int(shape.get("max_steps") or MAX_STEPS))}
    machine = data["machine"]
    machine["state"] = shape["initial_state"]
    machine["judge_only"] = {s["id"]: bool(s.get("judge_only")) for s in shape.get("states", [])}
    machine["terminal"] = {s["id"]: bool(s.get("terminal")) for s in shape.get("states", [])}
    machine["judge_required"] = {s["id"]: s.get("judge_required") for s in shape.get("states", [])}
    machine["checked"] = sorted(s["id"] for s in shape.get("states", []) if s.get("check"))
    machine["check_tries"], machine["check_runs"], machine["check_note"] = {}, [], ""
    if machine["checked"]:
        _sync_exception_note(box, data)   # 詳細ノートのチェック（例外登録・却下・取り消し）を取り込む
        for state in machine["checked"]:   # 検査のあるマシンは、始める前に承認を確かめる（途中まで進めてから止めない）
            try:
                _check_condition(box, data, state)
            except GateError as error:
                _record_block(box, data, state, error)
                return _stopped(box, data, "machine-check-unapproved", str(error))
            except MachineError as error:
                return _stopped(box, data, "machine-check-unapproved", str(error))
    inputs = shape.get("inputs") or []
    machine["input_decl"] = [{"key": i.get("key"), "label": i.get("label") or i.get("key"),
                              "required": i.get("required", True) is not False} for i in inputs if i.get("key")]
    given = meta.get("inputs")
    if given is not None:   # 提出後に定義が変わることがあるので、固定した版の宣言ともう一度照らす
        problem = input_problem(inputs, given) if isinstance(given, dict) else "渡された入力を読めません"
        if problem:
            return _stopped(box, data, "machine-inputs", problem)
        try:
            machine["inputs"] = call_json(box, copied, "--inputs", context=given).get("values") or {}
        except MachineError as error:
            return _stopped(box, data, "machine-inputs", str(error))
    if machine["input_decl"] and given is None:
        machine["phase"] = "inputs"
    else:
        machine["entering"] = True
    runner.save_steps(box, job_id, data)
    if machine["phase"] == "state":
        _enter_safely(box, data)
    return runner.load_steps(box, job_id)


def _target_name(box: Path, to: str) -> str:
    import runner

    return next((name for name, folder in runner.targets(box).items() if runner.norm(folder) == runner.norm(to)), "")


def _check_spec(box: Path, data: dict, state: str) -> dict:
    spec = call_json(box, _workflow(data), "--state", state, "--state-check")
    if not isinstance(spec.get("check"), dict):
        raise MachineError(f"ステート {state} の検査の宣言を読めません")
    return spec


def _exception_proposer(box: Path, data: dict):
    """詳細ノートの例外登録用に、このマシンの承認の案を作る関数（対象が合わないブロックは None）。

    ウィザード（system_setup.check_candidates）と同じ材料（マシン名・定義の出所と版・振り先・作業先・
    検査のあるステート全部）で案を作るので、ブロックに入れる指紋とウィザードで見せる指紋は一致する。"""
    import check_gate

    cfg = data["config"]["machine"]
    target = _target_name(box, data["dir"])

    def proposer(block: dict):
        if (block.get("machine", cfg["name"]) != cfg["name"] or block.get("source") != cfg["source"]
                or block.get("files_digest") != cfg["digest"] or block.get("target") != target):
            return None
        checks = {state: _check_spec(box, data, state)["check"]
                  for state in data["machine"].get("checked") or []}
        return check_gate.propose(box, machine=cfg["name"], source=cfg["source"],
                                  files_digest=cfg["digest"], target=target,
                                  workdir=Path(data["dir"]), checks=checks)

    return proposer


def _sync_exception_note(box: Path, data: dict) -> None:
    """詳細ノート（非共有）のチェック（申請・却下・取り消し）を取り込む。ここでは例外を確定しない。

    失敗しても本来の照合は止めない。"""
    try:
        import execution_exceptions

        execution_exceptions.sync_note(box.parent, box, _exception_proposer(box, data))
    except Exception:
        pass


def _record_block(box: Path, data: dict, state: str, error: GateError) -> None:
    """実行ブロックを台帳に集約記録し、詳細ノートを更新する。失敗しても確認待ち遷移は壊さない。"""
    try:
        import execution_exceptions

        cfg = data["config"]["machine"]
        try:
            check = _check_spec(box, data, state)["check"]
            argv = [str(check.get("command") or ""), *[str(a) for a in check.get("args") or []]]
        except Exception:
            argv = []
        target = _target_name(box, data["dir"])
        try:   # 止まったときの承認の案の実効指紋（申請・確定はこれと一致するときだけ通す）
            fingerprint = execution_exceptions.proposal_fingerprint(_exception_proposer(box, data)(
                {"machine": cfg["name"], "source": cfg["source"], "files_digest": cfg["digest"],
                 "target": target}))
        except Exception:
            fingerprint = ""
        execution_exceptions.record_block(
            box, machine=cfg["name"], target=target, state=state,
            source=cfg["source"], files_digest=cfg["digest"], argv=argv,
            reason_code=getattr(error, "code", "blocked"), reason=str(error),
            visibility="private", job_id=data.get("job_id", ""), stopped=True, workdir=data["dir"],
            fingerprint=fingerprint)
        execution_exceptions.write_note(box.parent, box)
    except Exception:
        pass


def _check_condition(box: Path, data: dict, state: str) -> "tuple[dict, dict]":
    """（検査の宣言, 実行条件）。承認 ∩ 最新の policy を通らなければ GateError。"""
    import check_gate
    import execution_exceptions

    cfg = data["config"]["machine"]
    spec = _check_spec(box, data, state)
    target = _target_name(box, data["dir"])
    approval = check_gate.find_approval(box, cfg["source"], cfg["digest"], target)
    if approval is None:
        if check_gate.find_expired_exception(box, cfg["source"], cfg["digest"], target):
            raise check_gate.GateError(f"ステートマシン {cfg['name']} の検査の例外登録は期限切れです"
                                       "（確認待ちに戻ります。詳細ノートで申請し直せます）", "exception-expired")
        raise check_gate.GateError(f"ステートマシン {cfg['name']} の検査はこの版で承認されていません"
                                   "（ウィザードの「検査の承認」で承認するか、詳細ノートで例外登録を申請して"
                                   "ウィザードで確定します）", "unapproved")
    # 例外登録の承認は区分（不明は非共有）と版も実行直前に再照合する。
    condition = check_gate.effective(
        box, approval, state, spec["check"], target, Path(data["dir"]), visibility="private",
        version=execution_exceptions.version_of(cfg["source"], cfg["digest"], target))
    try:   # 通った対象のブロックは解消済みに（「今日」の要確認を残さない）
        execution_exceptions.resolve_blocks(box, source=cfg["source"], files_digest=cfg["digest"],
                                            target=target, state=state)
    except Exception:
        pass
    return spec, condition


def _enter_safely(box: Path, data: dict) -> dict:
    """報告の外での入場（始めるとき・入場が途中で止まった後の step）。回せなければ止める。"""
    try:
        return _enter(box, data)
    except DefinitionChanged as error:
        return _stop(box, data, "", "machine-changed", str(error))
    except MachineError as error:
        return _stop(box, data, "", "machine-error", str(error))


def _stopped(box: Path, data: dict, reason: str, detail: str) -> dict:
    import runner

    data["machine"]["stopped"] = {"reason": reason, "detail": detail}
    runner.save_steps(box, data["job_id"], data)
    runner.flag_job(box, data["job_id"], reason, detail)
    return data


# ---------------------------------------------------------------- 渡す文
def _context(box: Path, data: dict) -> dict:
    import runner

    machine = data["machine"]
    body = runner._job_body(box, data["job_id"]) or ""
    check = machine.get("check_ctx") if (machine.get("check_ctx") or {}).get("state") == machine.get("state") else None
    extra = {k: v for k, v in (check or {}).items() if k != "state"}
    # ponytail: 値は next_state.py の引数で渡す。Windows は 1 回 32,767 字までで、超えると人の確認で止まる。
    # 長い結果はファイルで受け渡す。足りなくなったら next_state.py に標準入力の口を足す。
    return {**machine.get("inputs", {}), "input": body, "last_output": machine.get("last_output", ""),
            **machine.get("outputs", {}), **extra}


def _keep_output(machine: dict, output: str) -> None:
    """ステートの output_key の名前で出力を残す（以後のアクション・遷移・判定で使う）。"""
    if machine.get("output_key"):
        machine.setdefault("outputs", {})[machine["output_key"]] = output


def _workflow(data: dict) -> Path:
    return Path(data["config"]["machine"]["workflow"])


def _choices(box: Path, data: dict) -> list:
    """いまのステートから出る遷移のうち、機械で決まらないかもしれないもの（Luna に番号で答えさせる）。"""
    machine = data["machine"]
    ctx = {**_context(box, data), "last_output": ""}
    if machine.get("output_key"):
        ctx[machine["output_key"]] = ""   # これから書く出力。前に通ったときの値で決まる・決まらないを見ない
    # 検査のあるステートは、検査の結果（check_ok・check_status・check_output）で決まる分岐を Luna に聞かない。
    # 検査が通った・落ちたのどちらでも機械で決まらない分岐だけを選択肢にする。
    contexts = ([{**ctx, "check_ok": ok, "check_status": status, "check_output": ""}
                 for ok, status in (("true", "0"), ("false", "1"))]
                if machine["state"] in machine.get("checked", []) else [ctx])
    pending: dict = {}
    for each in contexts:
        auto = call_json(box, _workflow(data), "--state", machine["state"], "--auto-eval", context=each)
        if auto.get("auto_advance"):
            continue
        for c in auto.get("conditions", []):
            if c.get("needs_llm_eval"):
                pending.setdefault(c["index"], {"index": c["index"],
                                                "text": c.get("outcome") or c.get("condition") or c.get("to")})
    return [pending[index] for index in sorted(pending)]


def step_text(box: Path, data: dict, base: str, token_arg: str, note: str = "", python: str = "python") -> str:
    import report_ticket
    import runner

    job_id, machine = data["job_id"], data["machine"]
    if machine.get("stopped"):
        return (f"この依頼（{job_id}）は人の確認が必要です: {machine['stopped']['detail']}。"
                "直したり送り直したりせず、このセッションはここで終わります。\n")
    if data["at"] > len(runner.STEP_NAMES):
        return f"この依頼は終わりました（{job_id}）。このセッションはここで終わります。\n"
    try:
        _verify(data)   # 提示の前に、固定した版のままか確かめる
    except DefinitionChanged as error:
        _stopped(box, data, "machine-changed", str(error))
        return step_text(box, data, base, token_arg, note, python)
    if machine.get("entering"):
        record = report_ticket.lookup(box, data.get("ticket") or "")
        if record and record.get("pending"):
            command = runner.report_command(base, data["ticket"], token_arg=token_arg)
            return ("前の報告の処理が途中で止まりました（次のステートへの入場の前）。"
                    f"答えのファイルを変えずに、次を実行します。{runner.REPORT_ALONE}\n" f"  {command}\n")
        _enter_safely(box, data)   # 始めるときの入場が途中で止まっていた
        data = runner.load_steps(box, job_id) or data
        if data["machine"].get("entering"):
            return f"この依頼（{job_id}）を進められません。このセッションはここで終わります。\n"
        return step_text(box, data, base, token_arg, note, python)
    ticket = runner.step_ticket(box, data)
    answer = report_ticket.answer_file(box, job_id, ticket).resolve()
    command = runner.report_command(base, ticket, token_arg=token_arg)
    name = machine["name"]
    lines = [note] if note else []
    if machine["phase"] == "inputs":
        lines += [f"[入力] ステートマシン {name} を始める前に、入力の値を依頼文から書き出します。推測で埋めません。"
                  "依頼文に無い値は空のままにします。",
                  *[f"  {i['key']}: {i['label']}{'（必須）' if i['required'] else ''}" for i in machine["input_decl"]],
                  f"{answer} に 1 行 1 つ「キー: 値」で書きます。{runner.REPORT_ENCODING}"]
    else:
        n = machine["n"] + 1
        try:
            action = call_json(box, _workflow(data), "--state", machine["state"], "--state-action",
                               context=_context(box, data))
        except MachineError as error:
            return f"この依頼（{job_id}）を進められません: {error}。このセッションはここで終わります。\n"
        head = f"[{n}] ステート {machine['state']}" + (f"（{action.get('description')}）" if action.get("description") else "")
        if machine["phase"] == "evidence":
            luna, judge = machine["luna"], machine["judge"]
            lines += [f"{head} の結果の根拠を足します。あなたの答えは「{luna['text']}」、"
                      f"判定 AI の答えは「{judge['text']}」で、分かれました。",
                      "確かめた事実（読んだファイル、出力、依頼文の該当箇所）を書き、もう一度結果を選びます。"
                      "結論を変えてもかまいません。"]
        else:
            lines += [head, action.get("action") or "（このステートのアクション文はありません。依頼文に沿って進めます）"]
            retry = action.get("effect_retry")
            verify = action.get("effect_verify")
            if isinstance(verify, str) and verify.strip():
                if retry == "never":
                    lines += [f"実行前に {verify} を読み、現在の状態を控えます。実行は1回だけ。"
                              f"実行後に {verify} を読み直し、変わっていなければ押し直さず、"
                              "実行回数・読み直した状態・入力値を報告に書いて止めます。"]
                elif retry == "once_after_verify":
                    lines += [f"実行前に {verify} を読み、現在の状態を控えます。"
                              f"実行後に {verify} を読み直し、変わっていなければ同じ入力でもう1回だけ実行し、"
                              "それでも変わらなければ、実行回数・読み直した状態・入力値を報告に書いて止めます。"]
        if machine["state"] in machine.get("checked", []) and machine["phase"] == "state":
            lines += ["報告のあと、goalie がこのステートの検査を実行します。通らなければ、出力を付けてこの手をやり直します。"]
            if machine.get("check_note"):
                lines += [f"前の結果は検査に落ちました（{machine['check_tries'].get(machine['state'], 0)} 回目）。"
                          "検査の出力の末尾:", *[f"  | {line}" for line in machine["check_note"].splitlines()[-20:]]]
        validator = action.get("output_validator") or ""
        first = (f"1 行目は {validator.split(':', 1)[1].replace(',', ' か ')} のどれか" if validator.startswith("startswith:")
                 else "1 行目から、このステートの出力")
        lines += [f"結果を {answer} に書きます。{runner.REPORT_ENCODING}", f"  {first}"]
        choices = machine.get("choices") or []
        if choices and machine["phase"] in ("state", "evidence"):
            lines += ["  最後の行: 結果: <番号> 根拠: <1 文>（番号は次のどれか。決められなければ 0）",
                      *[f"    {i + 1}. {c['text']}" for i, c in enumerate(choices)]]
    lines += [f"書いたら次を実行します。{runner.REPORT_ALONE}", f"  {command}"]
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- 報告を受ける
def parse(box: Path, job_id: str):
    """報告の答えの書式を確かめる。違えば FormatError（直す点）。"""
    import report_ticket
    import runner

    def parse_content(content: str) -> dict:
        data = runner.load_steps(box, job_id) or {}
        machine = data.get("machine") or {}
        text = content.replace("\r\n", "\n").strip()
        if not text:
            raise report_ticket.FormatError("答えが空です")
        if machine.get("phase") == "inputs":
            values = {}
            keys = {i["key"] for i in machine.get("input_decl", [])}
            for line in text.splitlines():
                key, sep, value = line.partition(":") if ":" in line else line.partition("：")
                if sep and key.strip() in keys and value.strip():
                    values[key.strip()] = value.strip()
            return {"inputs": values}
        lines = text.splitlines()
        choice, reason = None, ""
        if machine.get("choices"):
            match = RESULT_LINE.match(lines[-1])
            if not match:
                raise report_ticket.FormatError("最後の行を「結果: <番号> 根拠: <1 文>」にします")
            choice, reason = str(int(match[1])), (match[2] or "").strip()   # 全角や 00 も同じ番号にする
            if int(choice) > len(machine["choices"]):
                raise report_ticket.FormatError(f"結果の番号は 0〜{len(machine['choices'])} のどれかにします")
            lines = lines[:-1]
        output = "\n".join(lines).strip()
        if not output and machine.get("phase") == "state":
            raise report_ticket.FormatError("1 行目からこのステートの出力を書きます")
        if machine.get("phase") == "state" and data.get("config", {}).get("machine"):
            try:
                error = _validator_error(box, data, output)
            except MachineError:
                error = ""   # 定義を読めないときは受けてから止める（apply が理由を残す）
            if error:
                raise report_ticket.FormatError(error)
        return {"output": output[:OUTPUT_LIMIT], "choice": choice, "reason": reason[:300]}

    return parse_content


def _validator_error(box: Path, data: dict, output: str) -> str:
    action = call_json(box, _workflow(data), "--state", data["machine"]["state"], "--state-action",
                       context=_context(box, data))
    validator = action.get("output_validator") or ""
    if validator.startswith("startswith:") and output:
        allowed = [v.strip() for v in validator.split(":", 1)[1].split(",") if v.strip()]
        first = output.splitlines()[0].strip()
        if allowed and not any(first.startswith(v) for v in allowed):
            return f"1 行目は {' か '.join(allowed)} で始めます"
    return ""


def apply_report(box: Path, job_id: str, token: str, ticket: str):
    """（apply, applied）。step のロックの中で呼ばれる（_report_step）。"""
    import report_ticket
    import runner

    def apply(parsed: dict) -> dict:
        found = runner._step_job(box, job_id, token)
        data = runner._step_data(box, job_id, ticket, (2,))
        machine = data["machine"]
        if found is None:
            if runner._applied_by(box, job_id, "record", ticket, ("done",)):
                runner._finish_cleanup(box, job_id)   # この報告で完了を記録した直後に止まっていた
                data["at"] = len(runner.STEP_NAMES) + 1
                _accept(data, ticket)
                runner.save_steps(box, job_id, data)
                return {"status": "done", "message": f"この依頼は終わりました（{job_id}）。このセッションはここで終わります。"}
            return {"status": "already", "message": f"{job_id} は別の経路で終わっています。このセッションはここで終わります。"}
        if machine.get("stopped"):
            return _stop_receipt(data)
        if "give_up" in parsed:
            return _stop(box, data, ticket, "machine-format", parsed["give_up"])
        try:
            _verify(data)
            if machine.get("entering"):   # 前の送信で次のステートへの入場の前に止まった。入場からやり直す
                return _enter(box, data, ticket, found, token)
            if machine["phase"] == "inputs":
                return _take_inputs(box, data, ticket, parsed["inputs"], found, token)
            return _advance(box, data, ticket, parsed, found, token)
        except DefinitionChanged as error:
            return _stop(box, data, ticket, "machine-changed", str(error))
        except MachineError as error:
            return _stop(box, data, ticket, "machine-error", str(error))
        except (ValueError, runner.FinishLockError) as error:   # 完了の記録の前に止まった（状態は変えていない）
            raise report_ticket.Refused("invalid", f"完了を記録できませんでした: {error}") from None
        # OSError は処理中のまま残す（同じ内容の送り直しで再開する）

    return apply, runner._step_applied(box, job_id, ticket)


def _accept(data: dict, ticket: str) -> None:
    if ticket and ticket not in data.get("accepted", []):
        data["accepted"] = [*data.get("accepted", []), ticket]


def _stop(box: Path, data: dict, ticket: str, reason: str, detail: str) -> dict:
    import runner

    _accept(data, ticket)
    data["machine"].pop("entering", None)
    data["machine"]["stopped"] = {"reason": reason, "detail": detail}
    runner.save_steps(box, data["job_id"], data)
    runner.flag_job(box, data["job_id"], reason, detail)
    return _stop_receipt(data)


def _stop_receipt(data: dict) -> dict:
    return {"status": "stopped", "message": f"この依頼は人の確認が必要です: {data['machine']['stopped']['detail']}。"
                                            "このセッションはここで終わります。"}


def _take_inputs(box: Path, data: dict, ticket: str, values: dict, found, token: str = "") -> dict:
    import runner

    machine = data["machine"]
    code, out = call(box, _workflow(data), "--inputs", context=values)
    try:
        resolved = json.loads(out)
    except ValueError:
        raise MachineError("入力の確認の出力を読めません") from None
    if code == 4 or resolved.get("missing"):
        labels = {i["key"]: i["label"] for i in machine["input_decl"]}
        missing = "・".join(labels.get(k, k) for k in resolved.get("missing", []))
        return _stop(box, data, ticket, "machine-inputs", f"必須の入力（{missing}）が依頼文にありません（推測で埋めません）")
    machine["inputs"] = {k: v for k, v in (resolved.get("values") or {}).items() if isinstance(v, (str, int, float))}
    machine["phase"] = "state"
    machine["entering"] = True   # 入場が済むまで受領を確定しない
    runner.save_steps(box, data["job_id"], data)
    return _enter(box, data, ticket, found, token)


def _transition(box: Path, data: dict, parsed: dict) -> "tuple[str | None, str]":
    """（次のステート, 止める理由）。次のステートが None なら止める。"""
    machine = data["machine"]
    workflow, state = _workflow(data), machine["state"]
    _verify(data)   # 判定の前に、固定した版のままか確かめる
    first = parsed["output"].splitlines()[0].strip() if parsed["output"] else ""
    ctx = {**_context(box, data), "last_output": first}
    auto = call_json(box, workflow, "--state", state, "--auto-eval", context=ctx)
    if auto.get("auto_advance"):
        return auto["next_state"], ""
    if auto.get("resolved") is not None:
        resolved = auto["resolved"]
        return (None, f"ステート {state} から進める遷移がありません") if resolved == "NONE" else (resolved, "")
    choices = machine.get("choices") or []
    pick = parsed.get("choice")
    luna_next = None
    if pick and pick != UNKNOWN and choices:
        index = choices[int(pick) - 1]["index"]
        _, out = call(box, workflow, "--state", state, "--eval", json.dumps({str(index): True}), context=ctx)
        luna_next = out.strip() if out.strip() not in ("", "NONE") else None
    if not data["config"]["machine"].get("judge"):
        if luna_next is None:
            return None, f"ステート {state} の結果を決められませんでした（Luna の答え: 分からない）"
        return luna_next, ""
    # 判定 AI は Luna の結論（結果の行）を見ずに、出力と根拠の材料だけから独立に判定する。
    material = parsed["output"] + (f"\n\n根拠:\n{parsed['evidence']}" if parsed.get("evidence") else "")
    raw = run_judge(auto.get("judge_questions") or {}, material)
    judge_next = None
    if raw:
        code, out = call(box, workflow, "--state", state, "--judge-answers", raw, context=ctx)
        judge_next = out.strip() if code == 0 and out.strip() not in ("", "NONE") else None
    machine["luna"] = {"next": luna_next, "text": _choice_text(choices, pick), "reason": parsed.get("reason", "")}
    machine["judge"] = {"next": judge_next, "text": judge_next or "決めていない（確度不足）"}
    if luna_next is not None and luna_next == judge_next:
        return luna_next, ""
    if not machine.get("evidence"):
        return "", ""   # 根拠を足す手を 1 回だけ出す
    return None, (f"ステート {state} の結果が分かれました（Luna: {machine['luna']['text']}・根拠「{machine['luna']['reason']}」、"
                  f"判定 AI: {machine['judge']['text']}）")


def _run_check(box: Path, data: dict, ticket: str, parsed: dict, found, token: str = "") -> "dict | None":
    """Luna の報告のあとに検査を実行する。None なら遷移へ進む。それ以外はこの報告の結末。"""
    import check_gate
    import runner

    machine, state = data["machine"], data["machine"]["state"]
    done = machine.get("check_result") or {}
    if done.get("ticket") == ticket and done.get("state") == state:
        return _act_on_check(box, data, ticket, done, found, token)   # この報告で実行済み。もう一度は動かさない
    if (machine.get("check_pending") or {}).get("ticket") == ticket:
        # 前の送信で検査を動かし、結果を保存する前に止まった。成否が分からないので通過にも再実行にもしない
        machine.pop("check_pending", None)
        return _stop(box, data, ticket, "machine-check-unknown",
                     f"ステート {state} の検査の結果を保存する前に止まりました（成否不明。もう一度は実行しません）")
    _sync_exception_note(box, data)   # 詳細ノートのチェック（例外登録・却下・取り消し）を取り込む
    try:
        spec, condition = _check_condition(box, data, state)   # 実行の直前にも照合する
    except GateError as error:
        _record_block(box, data, state, error)
        return _stop(box, data, ticket, "machine-check-blocked", str(error))
    machine["check_pending"] = {"ticket": ticket, "state": state, "at": runner._now_iso()}
    runner.save_steps(box, data["job_id"], data)   # 実行の前に、動かすことを残す
    result = check_gate.run(condition, Path(data["dir"]), lock=box / check_gate.LOCK_NAME,
                            recheck=lambda: _check_condition(box, data, state)[1])   # 写した後、起動の直前にもう一度
    if result.get("exception_id"):
        try:   # 例外で実行した記録を台帳に残す
            import execution_exceptions

            cfg = data["config"]["machine"]
            execution_exceptions.record_execution(
                box, exception_id=result["exception_id"], approval_id=result.get("approval_id") or "",
                machine=cfg["name"], target=_target_name(box, data["dir"]), state=state,
                status=result.get("status") or "")
            execution_exceptions.write_note(box.parent, box)
        except Exception:
            pass
    if result.get("status") == "not_run":
        _record_block(box, data, state, GateError(result.get("output") or "検査未実施", "blocked"))
    record = _record_check(machine, spec, state, ticket, result)
    machine.pop("check_pending", None)
    runner.save_steps(box, data["job_id"], data)   # 結果と扱いをこの報告の目印に固定する（1 回の保存で）
    return _act_on_check(box, data, ticket, record, found, token)


def _record_check(machine: dict, spec: dict, state: str, ticket: str, result: dict) -> dict:
    """検査の結果を記録し、扱い（pass・retry・continue・error・escalate・not_run）を決める。保存は呼び出し側。"""
    import runner

    output = result.get("output") or ""
    tries = machine["check_tries"].get(state, 0) + (result["status"] == "failed")
    run = {"state": state, "at": runner._now_iso(), "try": tries,
           **{k: v for k, v in result.items() if k != "output"}, "output": output[-1500:]}
    if result["status"] == "passed":
        decision = "pass"
    elif result["status"] == "not_run":
        decision = "not_run"
    elif tries <= int(spec.get("check_retries") or 0):
        decision = "retry"
    else:
        decision = {"continue": "continue", "error": "error"}.get(str(spec.get("check_on_exhausted") or ""), "escalate")
    if decision == "continue":
        run["note"] = "未合格のまま続行"
    if result["status"] == "failed":
        machine["check_tries"][state] = tries
    machine["check_runs"].append(run)
    machine["check_note"] = output if decision == "retry" else ""
    machine["check_ctx"] = {"state": state, "check_ok": "true" if result["status"] == "passed" else "false",
                            "check_status": str(result["exit"]) if result.get("exit") is not None else "error",
                            "check_output": output.strip().splitlines()[0][:300] if output.strip() else ""}
    record = {"ticket": ticket, "state": state, "decision": decision, "tries": tries,
              "output": output[-1500:], "status": result["status"]}
    machine["check_result"] = record
    return record


def _act_on_check(box: Path, data: dict, ticket: str, record: dict, found, token: str = "") -> "dict | None":
    """固定した扱いに従う。None なら遷移へ進む（検査の結果は遷移の材料にもなる）。"""
    import runner

    machine, state, decision = data["machine"], record["state"], record["decision"]
    if decision in ("pass", "continue"):
        return None
    if decision == "not_run":
        return _stop(box, data, ticket, "machine-check-not-run",
                     f"ステート {state} の検査を実行できませんでした（検査未実施: {record['output'][:200]}）")
    if decision == "retry":
        _accept(data, ticket)
        runner.save_steps(box, data["job_id"], data)
        return {"status": "check_failed", "message": f"ステート {state} の検査に落ちました。直してこの手をやり直します。"}
    if decision == "error":
        machine["history"].append({"state": state, "output": "検査が通りませんでした"})
        _accept(data, ticket)
        return _finish(box, data, f"FAILED ステート {state} の検査が {record['tries']} 回とも通りませんでした\n"
                                  f"{record['output']}", found, token)
    return _stop(box, data, ticket, "machine-check-failed",
                 f"ステート {state} の検査が {record['tries']} 回とも通りませんでした")


def _choice_text(choices: list, pick) -> str:
    if not pick or pick == UNKNOWN or not choices:
        return "分からない"
    return choices[int(pick) - 1]["text"]


def _advance(box: Path, data: dict, ticket: str, parsed: dict, found, token: str = "") -> dict:
    import runner

    machine = data["machine"]
    if machine["phase"] == "evidence":
        parsed = {**parsed, "evidence": parsed["output"], "output": machine["last_full"]}
    else:
        machine["last_full"] = parsed["output"]
    state = machine["state"]
    if machine["terminal"].get(state):
        machine["history"].append({"state": state, "output": parsed["output"].splitlines()[0][:200] if parsed["output"] else ""})
        _accept(data, ticket)
        return _finish(box, data, parsed["output"], found, token)
    if state in machine.get("checked", []) and machine["phase"] == "state":
        outcome = _run_check(box, data, ticket, parsed, found, token)
        if outcome is not None:
            return outcome
    _keep_output(machine, parsed["output"])
    next_state, reason = _transition(box, data, parsed)
    if next_state == "":
        machine["phase"], machine["evidence"] = "evidence", True
        _accept(data, ticket)
        runner.save_steps(box, data["job_id"], data)
        return {"status": "evidence", "message": "結果が判定 AI と分かれました。根拠を足します。"}
    if next_state is None:
        return _stop(box, data, ticket, "machine-undecided", reason)
    first = parsed["output"].splitlines()[0][:200] if parsed["output"] else ""
    machine["history"].append({"state": state, "output": first, "to": next_state,
                               "luna": (machine.get("luna") or {}).get("text"), "judge": (machine.get("judge") or {}).get("text")})
    machine.update(state=next_state, last_output=first, phase="state", evidence=False, luna=None, judge=None,
                   check_ctx=None)
    machine["n"] += 1
    if machine["n"] >= data["config"]["max_steps"]:
        return _stop(box, data, ticket, "machine-steps", f"手の上限（{data['config']['max_steps']}）に達しました")
    machine["entering"] = True   # 入場（選択肢の生成・判定だけのステート）が済むまで受領を確定しない
    runner.save_steps(box, data["job_id"], data)
    return _enter(box, data, ticket, found, token)


def _enter(box: Path, data: dict, ticket: str = "", found=None, token: str = "") -> dict:
    """次のステートに入る。判定だけのステートは判定 AI で決め、出力の要らない終端は完了する。"""
    import runner

    machine = data["machine"]
    judge = data["config"]["machine"].get("judge")
    for _ in range(data["config"].get("max_steps", MAX_STEPS)):
        state = machine["state"]
        _verify(data)   # 提示・判定の前に、固定した版のままか確かめる
        action = call_json(box, _workflow(data), "--state", state, "--state-action", context=_context(box, data))
        machine["output_key"] = action.get("output_key") or ""
        if action.get("terminal") and not action.get("action"):
            machine["history"].append({"state": state})
            machine.pop("entering", None)
            _accept(data, ticket)
            return _finish(box, data, machine.get("last_full", ""), found, token)
        required = action.get("judge_required")
        if not judge and action.get("judge_only") and required is not False:
            detail = (f"ステート {state} は判定 AI が必須ですが、判定 AI が設定されていません" if required
                      else f"判定だけのステート {state} に judge_required の指定がありません。判定 AI 無しで"
                           "答えてよいなら false、判定 AI が必須なら true を定義に書きます")
            return _stop(box, data, ticket, "machine-judge", detail)
        if not judge and required is True:
            return _stop(box, data, ticket, "machine-judge",
                         f"ステート {state} は判定 AI が必須ですが、判定 AI が設定されていません")
        if action.get("judge_only") and judge:
            spec = call_json(box, _workflow(data), "--state", state, "--state-judge")
            judged = _judge_state(spec, _context(box, data))
            if judged is None:
                return _stop(box, data, ticket, "machine-undecided", f"判定 AI がステート {state} を決めませんでした")
            _keep_output(machine, judged)
            nxt, reason = _transition(box, data, {"output": judged, "choice": None})
            if not nxt:
                return _stop(box, data, ticket, "machine-undecided", reason or f"ステート {state} から進めません")
            machine["history"].append({"state": state, "output": judged, "to": nxt, "judge": judged})
            machine.update(state=nxt, last_output=judged, last_full=judged)
            machine["n"] += 1
            if machine["n"] >= data["config"]["max_steps"]:
                return _stop(box, data, ticket, "machine-steps", f"手の上限（{data['config']['max_steps']}）に達しました")
            continue
        machine["choices"] = [] if action.get("terminal") else _choices(box, data)
        machine.pop("entering", None)
        _accept(data, ticket)   # 入場が済んでから受領を確定する（この保存と一緒に）
        data["at"] = 2
        runner.save_steps(box, data["job_id"], data)
        return {"status": "worked", "message": f"ステート {state} に進みました。"}
    return _stop(box, data, ticket, "machine-steps", "手の上限に達しました")


def _judge_state(spec: dict, ctx: dict) -> "str | None":
    """判定だけのステートを判定 AI で決める（statemachine-use の judge_state_output と同じ読み方）。

    判定 AI の失敗・読めない答え・選択肢に無い答えは None（確認待ち）。確度不足の答え（unsure）とは分ける。"""
    judge = spec.get("judge") or {}
    text = re.sub(r"\{\{([^}]+)\}\}", lambda m: str(ctx.get(m[1].strip(), m[0])), str(judge.get("input") or ""))
    raw = run_judge(spec.get("question") or {}, text)
    try:
        answer = (json.loads(raw or "{}").get("answers") or {}).get("answer") or {}
        picked, confidence = str(answer.get("choice") or ""), float(answer.get("confidence") or 0)
    except (ValueError, TypeError, AttributeError):
        return None
    keys = [str(k) for k in (judge.get("choices") or {})] if isinstance(judge.get("choices"), dict) \
        else [str(c[0]) for c in judge.get("choices") or []]
    if not math.isfinite(confidence) or (picked != "other" and picked not in keys):
        return None
    if picked == "other" or confidence < float(judge.get("min_confidence") or 0):
        return judge.get("unsure") or None
    return picked


def _finish(box: Path, data: dict, output: str, found, token: str = "") -> dict:
    """終端に着いた。通ったステートの列を残して完了を記録する。"""
    import runner

    machine = data["machine"]
    path = " → ".join(h["state"] for h in machine["history"])
    first = output.splitlines()[0].strip() if output else ""
    data["outcome"] = "failed" if first.upper().startswith("FAILED") else "ok"
    data["work"] = (output or "（最後のステートの出力なし）") + f"\n\nステートマシン {machine['name']}: {path}"
    for run in machine.get("check_runs") or []:
        status = {"passed": "通過", "failed": "不合格", "not_run": "未実施"}.get(run.get("status"), run.get("status"))
        data["work"] += (f"\n検査 {run['state']}: {status}" + (f"（{run['note']}）" if run.get("note") else "")
                         + f" 規則 {run.get('rule_id')}・規則ハッシュ {str(run.get('rule_hash'))[:12]}・"
                         f"policy {run.get('policy_version')}・承認 {str(run.get('approval_id'))[:12]}")
    data["check"] = None
    if found is None:
        found = runner._step_job(box, data["job_id"], token)
    outcome = runner._complete_steps(box, data["job_id"], data, found[1], found[0], token, data.get("ticket") or "")
    if outcome == "retry":
        runner.save_steps(box, data["job_id"], data)
        return {"status": "retry", "message": f"{data['job_id']} は証拠が不足したため再試行待ちです。このセッションはここで終わります。"}
    data["at"] = len(runner.STEP_NAMES) + 1
    runner.save_steps(box, data["job_id"], data)
    return {"status": data["outcome"], "message": f"この依頼は終わりました（{data['job_id']}）。このセッションはここで終わります。"}
