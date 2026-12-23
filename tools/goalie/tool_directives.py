"""Resolve explicit tool requests against existing permissions and verify observations."""
from collections import Counter, defaultdict
import datetime as dt
import difflib
import hashlib
import json
from pathlib import Path

import layout
import re
import subprocess

import routines

LEVELS = ("auto", "ask", "deny")
CATALOG = "tool-catalog.json"
LOCAL = "tool-catalog.local.json"
LOG = ".goalie/tool-directives.jsonl"


def load(path):
    return json.loads(path.read_text(encoding="utf-8-sig")) if path.is_file() else {}


STOP_WORDS = set("""
する ため こと もの 場合 必要 確認 対応 処理 実行 作成 取得 設定 情報 機能 方法 内容 結果 対象 利用 使用
提供 管理 支援 自動 手動 など スキル ツール ユーザー
the and for from with this that when use using skill tool user to of in on is or an as by
""".split())
TOKEN = re.compile(r"[ァ-ヺー]+|[一-龯々]+|[a-zA-Z][a-zA-Z0-9]*(?:[-_][a-zA-Z0-9]+)*")
QUOTED = re.compile(r"""[「『“"'‘`]([^」』”"'’`\r\n]{2,40})[」』”"'’`]""")


def skill_description(header):
    """Read a scalar or indented description without requiring a YAML parser."""
    front = re.match(r"\A---[ \t]*\n(.*?)^---[ \t]*$", header, re.M | re.S)
    if front:
        field = re.search(r"^description:[ \t]*([^\n]*(?:\n[ \t]+[^\n]*)*)", front[1], re.M)
        if field:
            value = re.sub(r"^[>|][-+]?", "", field[1]).strip()
            if value:
                return value.strip("\"'")
        header = header[front.end():]
    return "\n".join([line for line in header.splitlines() if line.strip()][:3])


def derived_keywords(*sources):
    counts = Counter()

    def add(word):
        word = word.strip().lower()
        if 2 <= len(word) <= 40 and word.isprintable() and word not in STOP_WORDS:
            counts[word] += 1

    for source in sources:
        if not isinstance(source, str):
            continue
        for phrase in QUOTED.findall(source):
            add(phrase)
        for token in TOKEN.findall(source):
            add(token)
            parts = re.split(r"[-_]|(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", token)
            if len(parts) > 1:
                for part in parts:
                    add(part)
    return sorted(counts, key=lambda word: (-counts[word], -len(word)))[:12]


def keyword_hits(item, text):
    # A quoted phrase and its component words cannot count the same span twice.
    hits = []
    for word in sorted(item.get("derived_keywords", []), key=len, reverse=True):
        if word not in text:
            continue
        pattern = re.escape(word)
        if word.isascii():
            pattern = r"(?<![a-z0-9])" + pattern + r"(?![a-z0-9])"
        match = re.search(pattern, text)
        if match:
            hits.append(word)
            text = text[:match.start()] + "\0" + text[match.end():]
    return hits


def catalog(box, targets, index):
    import runner
    items = []
    rules = load(Path(__file__).resolve().parent / "setup_assets/discipline/discipline.rules.json")
    for target, spec in targets.items():
        if not isinstance(spec, dict) or not spec.get("dir"):
            continue
        folder = Path(spec["dir"])
        if not folder.is_absolute() or not folder.is_dir():
            continue
        policy = load(folder / "policy.json")

        def add(kind, name, ref, permission, detect=(), description="", **extra):
            if permission not in LEVELS or not re.fullmatch(r"[\w.-]+", name):
                return
            title = name if kind == "cli" else extra.get("title", "")
            items.append(dict(kind=kind, name=name, qualified_name=f"{target}/{name}",
                              targets=[target], permission=permission, usage_ref=str(ref),
                              detect=list(detect), aliases=[], triggers=[],
                              derived_keywords=derived_keywords(title, description),
                              **extra))

        for name, command in policy.get("commands", {}).items():
            run = command.get("run", []) if isinstance(command, dict) else []
            if not isinstance(run, list) or not run or not all(isinstance(arg, str) for arg in run):
                continue
            exe = next((Path(arg).name for arg in run if arg.endswith((".py", ".ps1", ".sh"))), Path(run[0]).name)
            args = command.get("dry_run_args")
            if not isinstance(args, list) or not all(isinstance(arg, str) and arg for arg in args):
                args = []
            # Bind approval to the registered command without copying its arguments into the job.
            signature = hashlib.sha256(json.dumps(run).encode()).hexdigest()
            add("cli", name, f"policy.json#commands.{name}", command.get("level", "ask"),
                command.get("detect", [r"(?<![\w.-])" + re.escape(exe) + r"(?=[\s\"']|$)"]),
                dry_run="args" if args else None, dry_run_args=args, signature=signature,
                description=command.get("description"))
        machines = {m["name"]: m for m in index.get("machines", [])
                    if target in m.get("targets", [target]) and m.get("folder") in
                    [str(p) for p in routines.sources(folder, policy)]}
        machines.update({m["name"]: m for m in routines.catalog(folder, policy)})
        for name, machine in machines.items():
            add("statemachine", name, Path(machine["path"]) / "workflow.yaml",
                "auto" if machine.get("status") == "ready" else "ask",
                dry_run="trial", title=machine.get("title", ""), description=machine.get("description"))
        dirs = set(routines.skills_dirs(policy))
        dirs.update(Path(s["dir"]) for s in index.get("skills_dirs", [])
                    if Path(s["dir"]).is_relative_to(folder))
        dirs.add(folder / ".github/skills")
        home = Path.home() / ".copilot"
        if (home / "skill-registry.json").is_file():
            registry = load(home / "skill-registry.json")
            if isinstance(registry.get("skill_configs", {}), dict):
                dirs.add(home / "skills")
        seen = set()
        for directory in sorted(dirs):
            for path in sorted(directory.glob("*/SKILL.md")):
                header = path.read_text(encoding="utf-8-sig")[:4096]
                match = re.search(r"^name:\s*([\w.-]+)", header, re.M)
                name = match[1] if match else path.parent.name
                if name in seen:
                    continue
                seen.add(name)
                patterns = rules.get("knowledge", {}).get(name, {})
                add("skill", name, path, "ask" if name in routines.settings(policy).get("write_skills", []) else "auto",
                    patterns.get("search", []) + patterns.get("record", []), description=skill_description(header))
    for machine in index.get("machines", []):
        name = machine["name"]
        if not any(i["kind"] == "statemachine" and i["name"] == name for i in items):
            items.append(dict(kind="statemachine", name=name, qualified_name=machine["qualified_name"],
                              targets=list(targets), usage_ref=str(Path(machine["path"]) / "workflow.yaml"),
                              permission="ask", detect=[], dry_run="trial", title=machine.get("title", ""),
                              derived_keywords=derived_keywords(machine.get("title"), machine.get("description"))))
    if not items and not (box / CATALOG).exists():
        return
    for item in items:
        if item["kind"] in ("skill", "statemachine"):
            item["content_hash"] = content_hash(item)
    rev = hashlib.sha256(json.dumps(items, sort_keys=True).encode()).hexdigest()[:16]
    data = dict(rev=rev, items=items)
    if load(box / CATALOG) != data:
        runner.write_export_json(box / CATALOG, data)


def entries(box):
    data = load(box / CATALOG)
    overrides = load(box / LOCAL).get("items", [])
    for item in data.get("items", []):
        for change in overrides:
            if change.get("name") != item["name"] or change.get("kind", item["kind"]) != item["kind"]:
                continue
            if "derived_keywords" in change:
                keep = change["derived_keywords"]
                if not isinstance(keep, list):
                    raise ValueError("derived_keywords は残す語の配列です")
                item["derived_keywords"] = [w for w in item.get("derived_keywords", []) if w in keep]
            if change.get("remove"):
                item["permission"] = "deny"
            level = change.get("permission", "auto")
            if level not in LEVELS:
                raise ValueError(f"{LOCAL} の permission は auto・ask・deny のいずれかです（{item['name']}）")
            if LEVELS.index(level) > LEVELS.index(item["permission"]):
                item["permission"] = level
            for key in ("aliases", "triggers", "detect"):
                if key in change:
                    item[key] = change[key]
        if not isinstance(item.get("detect", []), list):
            raise ValueError("detect は正規表現の配列です")
        for pattern in item.get("detect", []):
            try:
                re.compile(pattern)
            except (re.error, TypeError) as error:
                raise ValueError("ツールの観測条件が不正です") from error
        yield dict(item, catalog_rev=data.get("rev"))


def extract(text, items):
    names = sorted({name for item in items for name in [item["name"], *item.get("aliases", [])]},
                   key=len, reverse=True)
    verb = r"\s*(?:を使って|を回して|(?:スキル|マシン)で|で(?:やって|作って|調べて|[^。\n]{0,30}引いて))"
    known = "|".join(map(re.escape, names))
    pattern = re.compile(r"(?<![a-zA-Z0-9_.-])(" + (known + "|" if known else "") +
                         r"[a-zA-Z0-9_.-]+|[一-龥ァ-ヶー]+)" + verb)
    for line in text.splitlines():
        line = line.strip()
        explicit = re.match(r"^(use|prefer):\s*(\S+)", line)
        dry = line.endswith(("（試運転）", "(試運転)"))
        if explicit:
            name = explicit[2].removesuffix("（試運転）").removesuffix("(試運転)")
            for alias in names:
                if explicit[2] != alias and line.partition(":")[2].strip().startswith(alias + " "):
                    name = alias
                    break
            yield name, explicit[1] == "use", dry, "explicit", line
        else:
            for match in pattern.finditer(line):
                yield match[1], True, dry, "natural", match[0]


def rows(path):
    """Skip a torn line left by an interrupted append; later records must stay readable."""
    for number, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and isinstance(row.get("name"), str) and isinstance(row.get("outcome"), str):
            yield number, row


def history(box):
    path = layout.at(box.parent, LOG)
    if path.is_file():
        for _, row in rows(path):
            yield row


def resolve(box, target, text, *, approved=None, strict=False):
    """strict: an unknown natural-language name waits for the person (Vault notes can be resent).

    Teams, CLI and routed jobs have no resend step, so an unknown natural phrase there is not a directive.
    """
    envelope = re.search(r"^--- 依頼本文（request_id: [^\n]+?） ---\n(.*)^--- 依頼本文ここまで（request_id:", text, re.M | re.S)
    if envelope:
        text = envelope[1]
    items = list(entries(box))
    directives = []
    for name, required, dry, source, phrase in extract(text, items):
        matches = [i for i in items if name in (i["name"], i.get("qualified_name"),
                   i["kind"] + "/" + i["name"], *i.get("aliases", []))]
        available = [i for i in matches if target in i["targets"]]
        if not matches and source == "natural" and not strict:
            continue
        if not matches:
            near = difflib.get_close_matches(name, [i["name"] for i in items])
            return [], f"{name} は見つかりません。候補 " + "、".join(near)
        if not available:
            return [], f"{name} の振り先 " + "、".join(t for i in matches for t in i["targets"])
        if len(available) != 1:
            return [], "種類を指定してください " + "、".join(i["kind"] + "/" + i["name"] for i in available)
        item = available[0]
        if item["permission"] == "deny":
            return [], name + " は禁止されています"
        if item["permission"] == "ask" and source == "natural" and approved is None and not strict:
            # Keep ordinary Teams/CLI prose without injecting an unapproved tool.
            continue
        if dry and not item.get("dry_run"):
            return [], name + " は試運転できません"
        if required and not execution_version(item):
            return [], name + " の実行に必要な版を確認してください"
        if item["permission"] == "ask" and not (approved and approved(item)):
            return [], name + " は既存の承認手続きが必要です"
        directives.append(dict(item, required=required, dry_run=dry, source=source, text=phrase,
                               matched_keywords=keyword_hits(item, text.lower())))
    if directives:
        if len(injection(directives).encode()) > 2048:
            return [], "ツール指示を分けて送ってください"
        return directives, ""
    return [], suggest(box, target, text, items)


def content_hash(item):
    try:
        path = Path(item["usage_ref"])
        if not path.is_file():
            return None
        if item["kind"] == "statemachine":
            return routines.digest(path.parent)
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except (KeyError, TypeError, OSError):
        return None


def execution_version(item):
    value = item.get("signature" if item["kind"] == "cli" else "content_hash")
    return value if isinstance(value, str) and value.strip() else None


def candidate(item, target=None):
    """種類・完全名・版の識別子。版不明なら未評価。"""
    kind = item["kind"]
    name = item.get("qualified_name") or item["name"]
    # CLI の argv と skill の SKILL.md は実行前の照合用。配布物全体の版を保証しない。
    version = execution_version(item) if kind == "statemachine" else None
    if version is None:
        return None
    targets = item.get("targets", [])
    if target is None:
        target = item.get("target") or (targets[0] if len(targets) == 1 else name.partition("/")[0])
    digest = hashlib.sha256(json.dumps([target, kind, name, "definition", version]).encode()).hexdigest()
    return f"{kind}:{digest}"


def context(target, source="", shape="", triggers=(), correction=None, keywords=()):
    """ツール選択の特徴。依頼文の本文は入れず、振り先・指示の出所・依頼の形（ハッシュ）・目録のトリガー語句・抽出語・
    名前らしい言い直しだけにする。"""
    import learning
    pairs = [("target", target or ""), ("origin", source), ("shape", shape)]
    pairs += [("trigger", phrase) for phrase in triggers]
    if isinstance(correction, str) and re.fullmatch(r"[\w.-]{1,40}", correction):
        pairs.append(("correction", correction))
    pairs += [("kw", word) for word in keywords]
    return learning.features(pairs)


def suggest(box, target, text, items):
    """手登録の一致を優先し、なければ抽出語 2 語以上の一致で候補を 1 行示す。指示には格上げしない。

    権限で絞った後（振り先から使える・deny でない）の候補だけを、Phase 1 では目録順に表示する。
    学習を解禁するまで順位と根拠表示には使わない。"""
    import learning
    eligible = [i for i in items if target in i["targets"] and i["permission"] != "deny"]
    matched = []
    for item in eligible:
        phrases = [t for t in item.get("triggers", []) if isinstance(t, str) and t and t in text]
        if phrases:
            matched.append((item, phrases))
    lower = text.lower()
    if not matched:
        matched = [(i, []) for i in eligible if len(keyword_hits(i, lower)) >= 2]
    if not matched:
        return ""
    hub = box.parent
    ordered = [item for item, _ in matched]
    why = ""
    if learning.APPLY_AUTOMATION and all(map(candidate, ordered)) and learning.enabled(hub, "tool_selection"):
        agg = learning.aggregate(learning.load(hub), "tool_selection", dt.datetime.now().astimezone(), scope=target)
        phrases = sorted({p for _, found in matched for p in found})
        shape = hashlib.sha256(re.sub(r"\d+", "#", text).encode("utf-8")).hexdigest()[:16]
        by_name = {candidate(item): item for item in ordered}
        keywords = sorted({word for item in ordered for word in keyword_hits(item, lower)})
        ranked = learning.rank(agg, list(by_name), context(target, "natural", shape, phrases, keywords=keywords))
        ordered = [by_name[row["candidate"]] for row in ranked]
        if ranked[0]["score"] > 0:
            why = learning.explain(ranked[0]["basis"], OUTCOME_WORDS)
    best = ordered[0]
    ident = candidate(best, target)
    past = [r["outcome"] for r in history(box) if ident and r.get("candidate") == ident and r.get("target") == target
            and r["outcome"] not in ("不明", "試運転")][-10:]
    rate = f"（直近 {past.count('成功')}/{len(past)}）" if past else ""
    line = f"候補 use: {best['name']}{rate}"
    if why:
        line += f" 根拠 {why}"
    others = [item["name"] for item in ordered[1:4]]
    if others:
        line += " ほかに " + "、".join(others)
    return line


OUTCOMES = {"成功": "success", "失敗": "failure", "証拠なし": "no_evidence", "不明": "unknown", "試運転": "trial"}
OUTCOME_WORDS = {"success": "成功", "failure": "失敗", "no_evidence": "証拠なし", "adopted": "採用",
                 "rejected": "却下", "corrected": "修正"}


def learn(box, job, attempt, index, item, target, outcome, now):
    """ツールの実行結果を共通の学習台帳にも書く（job・試行・指示の番号で冪等。既存の成否台帳はそのまま）。"""
    import learning
    hub = box.parent
    if not learning.enabled(hub, "tool_selection") or outcome not in OUTCOMES:
        return 0
    ident = candidate(item, target)
    if ident is None:
        return 0
    known = []
    if item.get("trigger") or item.get("matched_keywords"):
        try:
            known = [i for i in entries(box) if target in i["targets"]
                     and i["permission"] != "deny" and candidate(i, target) == ident]
        except (OSError, ValueError):
            known = []
    try:
        row = learning.feedback(
            "tool_selection", learning.subject("job", str(job), attempt=attempt if type(attempt) is int else None),
            item_features(item, target, known),
            ident, OUTCOMES[outcome], scope=target or "", evidence="execution",
            key=f"tool:{job}:{attempt}:{index}", now=now)
    except ValueError:
        return 0
    row["qualified_name"] = item.get("qualified_name") or item["name"]
    return learning.record(hub, [row])


def item_features(item, target, known):
    """指示 1 件の特徴。トリガーと kw は現行目録（known）の語句と一致したものだけで、本文は入れない。"""
    trigger_text = item.get("trigger") if isinstance(item.get("trigger"), str) else ""
    matched = item.get("matched_keywords") if isinstance(item.get("matched_keywords"), list) else []
    triggers = sorted({t for i in known for t in i.get("triggers", []) if isinstance(t, str) and t and t in trigger_text})
    keywords = set()
    for entry in known:
        keywords.update(keyword_hits(entry, trigger_text.lower()))
        keywords.update(w for w in entry.get("derived_keywords", []) if w in matched)
    return context(target, item.get("source", ""), item.get("shape", ""), triggers, item.get("correction"),
                   sorted(keywords))


# 人が書いた指示の重み（learning.MAX_WEIGHT 以内）。必須の use: を推奨の prefer: より重くする。
HUMAN_OPS = {("explicit", True): ("use", 2), ("explicit", False): ("prefer", 1), ("natural", True): ("name", 1)}


def adopt(box, job, directives, target, now):
    """受け付けた依頼に人が書いたツール指示を、人の採用（evidence=human）として共通の学習台帳に書く。

    直前に「候補 use:」を示していれば（item["suggested"]）、同じツールなら提示の採用、別のツールなら提示の修正
    （元の候補に負、指示したツールに正）として書く。提示を無視しただけの依頼は指示が無いので何も書かない。
    鍵は job と指示の番号で、再投入しても二重に数えない。版を特定できるステートマシンだけを記録する（learn と同じ）。
    """
    import learning
    hub = box.parent
    if not directives or not learning.enabled(hub, "tool_selection"):
        return 0
    try:
        current = [i for i in entries(box) if target in i["targets"] and i["permission"] != "deny"]
    except (OSError, ValueError):
        return 0
    rows = []
    for index, item in enumerate(directives, 1):
        op, weight = HUMAN_OPS.get((item.get("source"), bool(item.get("required"))), (None, 0))
        if op is None:
            continue
        ident = candidate(item, target)
        suggested = item.get("suggested")
        shown = [i for i in current if isinstance(suggested, str) and i["name"] == suggested]
        shown_ident = candidate(shown[0], target) if len(shown) == 1 else None
        if shown_ident and shown_ident != ident:
            outcome, base, fixed, op = "corrected", shown_ident, ident or "", "fix"
        elif ident:
            outcome, base, fixed = "adopted", ident, ""
            op = "adopt" if shown_ident == ident else op
        else:
            continue
        known = [i for i in current if candidate(i, target) in (base, fixed)]
        try:
            row = learning.feedback(
                "tool_selection", learning.subject("job", str(job)), item_features(item, target, known),
                base, outcome, scope=target or "", evidence="human", corrected_to=fixed, op=op, weight=weight,
                key=f"tool:{job}:human:{index}", now=now)
        except ValueError:
            continue
        source = shown[0] if outcome == "corrected" else item
        row["qualified_name"] = source.get("qualified_name") or source["name"]
        rows.append(row)
    return learning.record(hub, rows) if rows else 0


def injection(items):
    lines = ["[指示されたツール] 代替禁止。使えない場合は --status failed と理由を報告。",
             "報告に指示ごとに「ツール: 名前」を1行記載。推奨を省く場合は理由も記載。"]
    for item in items:
        action = {"statemachine": "statemachine-use で終端まで", "skill": "SKILL.md を参照",
                  "cli": "policy の commands 経由"}[item["kind"]]
        if item["dry_run"] and item["kind"] == "statemachine":
            action = "業務係の試運転モードのみ。外部書き込みスキル禁止"
        elif item["dry_run"]:
            action += " 試運転のみ・外部書き込み禁止 " + " ".join(item.get("dry_run_args") or [])
        lines.append(f"- {'必須' if item['required'] else '推奨'}: {item['name']}（{item['kind']}）{action} {item.get('usage_ref','')}")
    return "\n".join(lines)


def diff(folder):
    if folder and (Path(folder) / ".git").exists():
        try:
            return subprocess.run(["git", "diff", "--stat"], cwd=folder, capture_output=True, timeout=5,
                                  encoding="utf-8", errors="replace").stdout[:4096]
        except (OSError, subprocess.TimeoutExpired):
            pass
    return ""


def verify(box, job, meta, status, report, artifacts):
    import runner
    mark = runner.own_mark(box, job, meta)
    attempt = meta.get("attempt", 1)
    ledgers = []
    if mark:
        mark_data = load(mark[0])
        for path in mark[1].glob("*.json"):
            row = load(path)
            if row.get("job_id") == job and row.get("attempt", 1) == attempt:
                if mark_data.get("explicit_bind"):
                    import discipline
                    state = runner.discipline_state(box)
                    key = mark[1].name
                    if (row.get("explicit_bind") is not True or state is None
                            or not discipline.binding_matches(state, key, mark_data, row.get("session", ""))):
                        continue
                ledgers.append(row)
    files = {}
    for name in artifacts:
        path = Path(name)
        if path.is_absolute() and path.is_file() and path.stat().st_size <= runner.ARTIFACT_FILE_BYTES:
            files[name] = hashlib.sha256(path.read_bytes()).hexdigest()
    missing, summary = [], []
    stamp = dt.datetime.now().astimezone().isoformat()
    log = layout.at(box.parent, LOG)
    log.parent.mkdir(parents=True, exist_ok=True)
    existing = {(r.get("job"), r.get("attempt"), r.get("index")) for r in history(box)}
    for n, item in enumerate(meta["tool_directives"], 1):
        name = item["name"]
        proof = []
        for ledger in ledgers:
            if item["kind"] == "statemachine":
                machine = ledger.get("machines", {}).get(name, {})
                if machine.get("terminal"):
                    proof.append(machine)
            else:
                proof.extend(e for e in ledger.get("tool_evidence", []) if e["name"] == name and e["ok"])
        stated = re.search(r"^ツール[:：][ \t]*" + re.escape(name) + r"(?=[\s（(]|$)", report, re.M)
        outcome = "失敗" if status != "ok" else "成功" if proof and stated else "証拠なし"
        if status == "ok" and any(a["kind"] == "tool-unusable" for ledger in ledgers for a in ledger.get("acks", [])):
            outcome = "証拠なし"
        if outcome == "証拠なし" and item["required"]:
            missing.append(name)
        elif not item["required"] and not proof:
            outcome = "不明"
        dest = Path("evidence") / job / f"{attempt}-{n}.json"
        runner.write_export_json(box / dest, dict(name=name, proof=proof, artifacts=files,
                                 before=meta.get("before"), after=diff(meta.get("to")), at=stamp))
        summary.append(f"- ツール: {name} {outcome} · {dest.as_posix()}")
        learn(box, job, attempt, n, item, meta.get("target_name"), "試運転" if item["dry_run"] else outcome,
              dt.datetime.fromisoformat(stamp))
        if (job, attempt, n) not in existing:
            record = dict(job=job, attempt=attempt, index=n, name=name, kind=item["kind"], text=item["text"],
                          candidate=candidate(item, meta.get("target_name")), qualified_name=item.get("qualified_name") or name,
                          correction=item.get("correction"), trigger=item.get("trigger"),
                          shape=item.get("shape", ""), source=item["source"], target=meta.get("target_name"), lane="通常", at=stamp,
                          outcome="試運転" if item["dry_run"] else outcome)
            with log.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(record, ensure_ascii=False) + "\n")
            config = load(layout.place(box.parent, "obsidian.json"))
            if config.get("knowledge_log") and record["outcome"] == "成功":
                target_log = Path(config["knowledge_log"])
                if target_log.name == "log.md" and target_log.parent.name == "meta" and target_log.is_file():
                    with target_log.open("a", encoding="utf-8") as stream:
                        stream.write(f"- {stamp} tool-directive: {name} 成功\n")
    if missing:
        report = "指示されたツールを使った証拠がありません " + "、".join(missing)
        status = "failed"
    return status, report + "\n\n## 作業の記録\n" + "\n".join(summary), missing


def signals(path):
    recent, repeats, changes = defaultdict(list), defaultdict(list), defaultdict(list)
    jobs = defaultdict(list)
    for number, row in rows(path):
        if "job" not in row:
            continue
        if row["outcome"] in ("試運転", "不明"):
            continue
        name = row["name"]
        recent[name].append((number, row["outcome"] == "成功"))
        jobs[row["job"], row.get("attempt", 1)].append((number, row))
        if row["outcome"] == "成功":
            for key in ("correction", "trigger"):
                phrase = row.get(key)
                if phrase and re.fullmatch(r"[\w .-]{1,40}", phrase) and phrase != name:
                    changes[key, name, phrase].append(number)
    for group in jobs.values():
        if all(r["outcome"] == "成功" for _, r in group):
            names = "、".join(sorted(r["name"] for _, r in group))
            repeats[names, group[0][1].get("shape", "")].append(group[0][0])
    for (names, shape), lines in repeats.items():
        if len(lines) >= 3:
            yield "routine", names + shape, f"{names} の同じ形式での成功が {len(lines)} 回。業務化を検討", lines
    for (kind, name, phrase), lines in changes.items():
        if len(lines) >= 3:
            label = "別名" if kind == "correction" else "トリガー語句"
            yield kind, name + phrase, f"「{phrase}」を {name} の{label}にする", lines
    for name, entries in recent.items():
        if len(entries) >= 10 and sum(ok for _, ok in entries[-10:]) < 5:
            yield "improve", name, f"{name} の直近10回の成功率が50%未満。改善を検討", [n for n, _ in entries[-10:]]


def propose_changes(hub, config, candidates, stamp, remaining):
    """A deterministic proposal owns only one literal alias or trigger, never a permission."""
    import runner
    if not config["collectors"]["tool_directives"]["enabled"]:
        return
    queue = hub / ".goalie/discovery/proposals"
    for signal in candidates:
        match = re.fullmatch(r"tool_directive_(correction|trigger)_[a-f0-9]{12}", signal["kind"])
        if not match or remaining <= 0 or Path(signal["source_path"]) != layout.at(hub, LOG):
            continue
        title = signal["summary"]
        parsed = re.fullmatch(r"「([\w .-]{1,40})」を ([\w.-]+) の(別名|トリガー語句)にする", title)
        if not parsed:
            continue
        field = "aliases" if match[1] == "correction" else "triggers"
        change = dict(name=parsed[2], field=field, phrase=parsed[1])
        pid = "p" + hashlib.sha256(title.encode()).hexdigest()[:32]
        path = queue / f"{pid}.json"
        if not path.exists():
            import discovery
            sid = discovery.signal_id(signal["source_path"], signal["kind"])
            runner.write_export_json(path, dict(id=pid, title=title, status="pending", revision=1, size="small",
                                     suggested_route="one-shot", risk="local-write", received_at=stamp,
                                     why="同じツールで3回以上成功。承認すると目録のローカル設定に追加します。",
                                     signal_ids=[sid], evidence=[dict(signal, change=change)], tool_change=True),
                                     create=True)
            remaining -= 1


def apply_change(hub, row):
    import runner
    change = row["evidence"][0]["change"]
    field, name, phrase = change["field"], change["name"], change["phrase"]
    label = {"aliases": "別名", "triggers": "トリガー語句"}[field]
    if row["title"] != f"「{phrase}」を {name} の{label}にする" or not re.fullmatch(r"[\w .-]{1,40}", phrase):
        raise ValueError("目録変更の承認内容が一致しません")
    box = hub / runner.BOX_NAME
    path = box / LOCAL
    data = load(path)
    items = data.setdefault("items", [])
    item = next((i for i in items if i["name"] == name), None)
    if item is None:
        item = {"name": name}
        items.append(item)
    values = item.setdefault(field, [])
    if phrase not in values:
        values.append(phrase)
        runner.write_export_json(path, data)


def still_permitted(box, meta):
    """A queued job must not retain revoked access or a replaced machine definition."""
    current = list(entries(box))
    folder = Path(meta.get("to") or box.parent)
    policy = load(folder / "policy.json")
    for directive in meta["tool_directives"]:
        name, kind = directive["name"], directive["kind"]
        matching = [i for i in current if i["kind"] == kind and i["name"] == name
                    and meta.get("target_name") in i["targets"]]
        if len(matching) != 1 or matching[0]["permission"] != directive["permission"]:
            return False
        version = execution_version(directive)
        if not version or version != execution_version(matching[0]):
            return False
        if (directive.get("qualified_name") or name) != (matching[0].get("qualified_name") or name):
            return False
        if kind in ("skill", "statemachine") and directive.get("content_hash") != content_hash(matching[0]):
            return False
        if kind == "cli":
            spec = policy.get("commands", {}).get(name, {})
            signature = hashlib.sha256(json.dumps(spec.get("run")).encode()).hexdigest()
            level = spec.get("level", "ask")
            if (signature != directive["signature"] or level not in LEVELS
                    or LEVELS.index(level) > LEVELS.index(directive["permission"])):
                return False
            if directive["dry_run"] and spec.get("dry_run_args") != directive["dry_run_args"]:
                return False
        if kind == "statemachine":
            machine = routines.find_entry(folder, policy, name)
            if not machine or machine.get("status") != "ready":
                return False
        if (kind == "skill" and directive["permission"] == "auto"
                and name in routines.settings(policy).get("write_skills", [])):
            return False
    return True
