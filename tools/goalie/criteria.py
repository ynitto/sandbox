"""判断基準カード（1 基準 1 Markdown）の読み書き・承認の台帳・割れた組の検出。モデルは使わない。

カードは <ワークスペース>/criteria/<id>.md、承認の台帳は .goalie/criteria.json に置く。台帳には承認した
内容のハッシュを残し、本文が変わったら承認し直すまで使わない。カードの status 欄は人が読むための表示で、
使うかどうかは台帳だけで決める。仕様は docs/plans/2026-12-27-goalie-judgment-elicitation-design.md。
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import sys
import unicodedata
from pathlib import Path

import discovery

KIND = "judgment-criterion"
SECTIONS = ("条件", "例外", "根拠", "未確認")
STATUSES = ("hypothesis", "approved", "retired")
LABELS = {"hypothesis": "仮説", "approved": "承認済み", "retired": "不使用", "error": "読めません"}
PRIVATE_NOTE = "非共有の基準なので、非共有の仕事だけに載ります"
CARD_LIMIT = 2000        # 1 枚の文字数。承認した全文を依頼文に載せられる長さに抑える
PROMPT_LIMIT = 3
OVERRIDE_LIMIT = 2       # 従った推奨がこの件数だけ覆されたら使わない
SPLIT_MIN_SIMILARITY = 0.25   # 割れた組とみなす類似度の下限（実際の履歴を見て決め直す）
CARD_ID = re.compile(r"jc-[0-9a-f]{12}")


def config(policy: dict) -> tuple[bool, int]:
    """（使うか、依頼文に載せる件数）。形が違えば ValueError。"""
    raw = (policy.get("delegation") or {}).get("criteria", {})
    if not isinstance(raw, dict):
        raise ValueError("判断基準の設定（delegation.criteria）はオブジェクトで書きます")
    enabled, limit = raw.get("enabled", True), raw.get("prompt_limit", PROMPT_LIMIT)
    if not isinstance(enabled, bool):
        raise ValueError("判断基準の設定（delegation.criteria.enabled）は true か false で書きます")
    if type(limit) is not int or not 0 <= limit <= PROMPT_LIMIT:
        raise ValueError(f"判断基準の設定（delegation.criteria.prompt_limit）は 0〜{PROMPT_LIMIT} で書きます")
    return enabled, limit


def folder(ws: Path) -> Path:
    path = ws / "criteria"
    if path.is_symlink():
        raise ValueError(f"判断基準のフォルダにリンクは使えません: {path}")
    return path


def card_path(ws: Path, ident: str) -> Path:
    if not CARD_ID.fullmatch(ident):
        raise ValueError(f"判断基準の ID ではありません: {ident}")
    path = folder(ws) / f"{ident}.md"
    if path.is_symlink():
        raise ValueError(f"判断基準のカードにリンクは使えません: {path}")
    return path


def parse(text: str) -> dict:
    text = text.removeprefix("\ufeff")
    if len(text) > CARD_LIMIT:
        raise ValueError(f"判断基準は 1 枚 {CARD_LIMIT} 字までです（{len(text)} 字）")
    fields, end = discovery.frontmatter(text)
    if not end or fields.get("kind") != KIND:
        raise ValueError(f"判断基準のカードではありません（冒頭に kind: {KIND} が必要です）")
    card = {}
    for key in ("topic", "visibility", "decision"):
        value = fields.get(key)
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{key} を 1 行で書きます")
        card[key] = value.strip()
    if card["visibility"] not in ("public", "private"):
        raise ValueError("visibility は public か private にします")
    sections, title, name = {}, "", None
    for line in text.splitlines()[end:]:
        if line.startswith("## "):
            name = line[3:].strip()
            if name not in SECTIONS or name in sections:
                raise ValueError(f"見出しは {'・'.join(SECTIONS)} を 1 つずつ使います: {name}")
            sections[name] = []
        elif name is not None:
            sections[name].append(line.rstrip())
        elif line.startswith("# ") and not title:
            title = line[2:].strip()
        elif line.strip():
            raise ValueError(f"最初の見出しより前に本文があります: {line.strip()[:40]}")
    if not title:
        raise ValueError("「# 」で始まる題を書きます")
    if missing := [name for name in SECTIONS if name not in sections]:
        raise ValueError(f"見出しが足りません: {'・'.join(missing)}（分からないときは空にせず、そう書きます）")
    card["title"] = title
    card.update((name, "\n".join(sections[name]).strip()) for name in SECTIONS)
    if empty := [name for name in SECTIONS if not card[name]]:
        raise ValueError(f"{'・'.join(empty)} が空です（分からないときは、そう書きます）")
    return card


def digest(card: dict) -> str:
    raw = json.dumps(card, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def render(card: dict, ident: str, status: str) -> str:
    header = [f"kind: {KIND}", f"id: {ident}", f"status: {status}",
              *(f'{key}: "{card[key]}"' for key in ("topic", "visibility", "decision"))]
    body = [f"# {card['title']}"] + [f"\n## {name}\n{card[name]}" for name in SECTIONS]
    text = "\n".join(["---", *header, "---", *body]) + "\n"
    if parse(text) != card:
        raise ValueError("topic か decision に、そのまま保存できない文字（引用符など）があります")
    return text


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    if tmp.is_symlink():
        raise ValueError(f"一時ファイルにリンクは使えません: {tmp}")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def ledger_path(ws: Path) -> Path:
    return discovery.meta_path(ws) / "criteria.json"


def load_ledger(ws: Path) -> dict:
    return ledger_document(ws)["cards"]


def ledger_document(ws: Path) -> dict:
    """承認と、その前段の聞き取りを同じロックで更新する。旧形式は cards だけ。"""
    path = ledger_path(ws)
    if path.is_symlink():
        raise ValueError(f"判断基準の台帳にリンクは使えません: {path}")
    try:
        document = json.loads(path.read_text(encoding="utf-8-sig"))
        cards = document["cards"]
    except FileNotFoundError:
        return {"cards": {}}
    except (ValueError, KeyError, TypeError) as error:
        raise ValueError(f"判断基準の台帳を読めません: {path}") from error
    if not isinstance(cards, dict) or not all(
            isinstance(row, dict) and row.get("status") in STATUSES and isinstance(row.get("hash"), str)
            and _time(row.get("at")) is not None for row in cards.values()):
        raise ValueError(f"判断基準の台帳の形が違います: {path}")
    return document


def save_ledger(ws: Path, document: dict) -> None:
    _write(ledger_path(ws), json.dumps(document, ensure_ascii=False, indent=2) + "\n")


def _time(value) -> "dt.datetime | None":
    try:
        return dt.datetime.fromisoformat(value).astimezone()
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def add(ws: Path, text: str) -> str:
    """カードを仮説として取り込み、ID を返す。同じ内容なら同じ ID で、すでにあるファイルは変えない。"""
    card = parse(text)
    ident = "jc-" + digest(card)[:12]
    path = card_path(ws, ident)
    if not path.exists():
        _write(path, render(card, ident, "hypothesis"))
    return ident


def decide(ws: Path, ident: str, status: str, reason: str, by: str, at: str) -> None:
    path = card_path(ws, ident)
    document = ledger_document(ws)   # 聞き取りの記録も保持する
    ledger = document["cards"]
    card = read(path)
    text = render(card, ident, status)
    ledger[ident] = {"status": status, "hash": digest(card), "reason": reason, "by": by, "at": at}
    save_ledger(ws, document)
    _write(path, text)


def read(path: Path) -> dict:
    try:
        return parse(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ValueError(f"判断基準がありません: {path.stem}") from None
    except UnicodeDecodeError as error:
        raise ValueError(f"判断基準を UTF-8 として読めません: {path}") from error


def overrides(ident: str, entry: dict, judgments: list[dict]) -> list[dict]:
    """この基準の直近の承認後に覆された推奨。利用停止の判定と見直しで同じ条件を使う。"""
    if entry.get("status") != "approved":
        return []
    since = _time(entry["at"])
    return [item for item in judgments if ident in item["criteria"] and item["hit"] is False
            and (at := _time(item["at"])) is not None and at > since]


def rows(ws: Path, judgments: list[dict]) -> list[dict]:
    """全カードと、いま使えるか。壊れたカードは error とし、ほかのカードは続ける。"""
    ledger = load_ledger(ws)
    result = []
    for path in sorted(folder(ws).glob("jc-*.md")):
        ident = path.stem
        row = {"id": ident, "status": "error", "note": "", "misses": 0, "card": None}
        result.append(row)
        try:
            row["card"] = card = read(card_path(ws, ident))
        except (ValueError, OSError) as error:
            row["note"] = str(error)
            continue
        entry = ledger.get(ident) or {"status": "hypothesis"}
        row["status"] = entry["status"]
        if entry["status"] != "approved":
            continue
        row["misses"] = len(overrides(ident, entry, judgments))
        if entry["hash"] != digest(card):
            row.update(status="hypothesis", note="承認した後に内容が変わりました")
        elif row["misses"] >= OVERRIDE_LIMIT:
            row.update(status="hypothesis", note=f"この基準に従った推奨が {row['misses']} 件覆されたので止めています")
    return result


def select(ws: Path, judgments: list[dict], query: str, private: bool, limit: int, minimum: float) -> list[dict]:
    """依頼に似た承認済みのカード。非共有のカードは、非共有の仕事のときだけ選ぶ。"""
    usable = [row for row in rows(ws, judgments) if row["status"] == "approved"
              and (private or row["card"]["visibility"] == "public")]
    texts = [" ".join((row["card"]["topic"], row["card"]["title"], row["card"]["条件"])) for row in usable]
    idf, _ = discovery.semantic_vectors({"kind": "", "summary": text, "locations": []} for text in [query, *texts])
    scored = [(discovery.semantic_similarity(text, query, idf), row) for text, row in zip(texts, usable)]
    scored = sorted((item for item in scored if item[0] >= minimum), key=lambda item: (-item[0], item[1]["id"]))
    return [row for _, row in scored[:limit]]


def guidance_lines(card: dict) -> list[str]:
    """仕事の巡回と「今日」で、判断の適用条件と例外を同じ順に示す。"""
    return [f"  {name}: {' '.join(card[key].split())}" for name, key in
            (("条件", "条件"), ("判断", "decision"), ("例外", "例外"), ("未確認", "未確認"))]


def prompt_lines(selected: list[dict]) -> list[str]:
    out = ["", "## 承認済みの判断基準"]
    for row in selected:
        card = row["card"]
        out.append(f"- [{row['id']}] {card['title']}")
        out.extend(guidance_lines(card))
    return out + [
        "条件に当てはまり、例外に当たらないときだけ使ってください。未確認の点に触れるときは ask を出してください。",
        '基準に従った ask と act には "criteria": ["<ID>"] を付けてください。',
        "基準は act の承認段（auto / ask / deny）を変えません。",
    ]


def choice(row: dict) -> str:
    """比べられる形の判断。質問は選択肢のどれかに決まった回答だけを使う。"""
    if row["kind"] != "question":
        return row["decision"]
    answer = unicodedata.normalize("NFKC", str(row["decision"])).casefold().strip()
    found = [option for option in row["options"]
             if re.match(re.escape(unicodedata.normalize("NFKC", str(option)).casefold().strip())
                         + r"(?=$|[\s。、,.!?])", answer)]
    return max(found, key=len, default="")


def comparison_key(row: dict) -> tuple:
    return row["kind"], row["action"], row["visibility"], tuple(sorted(set(row["options"])))


def split_pairs(judgments: list[dict], limit: int = 20, minimum: float = SPLIT_MIN_SIMILARITY) -> list[dict]:
    """似た状況なのに判断が分かれた組。1 つの判断は、いちばん似た 1 組にだけ使う。"""
    groups = {}
    for row in judgments:
        text = " ".join(str(part) for part in (row["text"], row["detail"]) if part)
        answer = choice(row)
        if text.strip() and answer:
            groups.setdefault(comparison_key(row), []).append((text, answer, row))
    found = []
    for items in groups.values():
        _, vectors = discovery.semantic_vectors(
            {"kind": "", "summary": text, "locations": []} for text, _, _ in items)
        for i, (text, answer, row) in enumerate(items):
            for j in range(i + 1, len(items)):
                other_text, other_choice, other = items[j]
                if answer == other_choice or text == other_text:
                    continue
                score = discovery._semantic_cosine(vectors[i], vectors[j])
                if score >= minimum:
                    found.append({"score": score, "left": row, "right": other})
    found.sort(key=lambda pair: -pair["score"])
    pairs, used = [], set()
    for pair in found:
        keys = {(row["work"], row["kind"], row["id"]) for row in (pair["left"], pair["right"])}
        if not keys & used:
            used |= keys
            pairs.append(pair)
    return pairs[:limit]


def warn(error: Exception) -> None:
    print(f"goalie: 判断基準を載せずに続けます: {error}", file=sys.stderr)
