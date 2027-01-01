"""goalie-mr-review-agent の投稿。終わったレビューの指摘（findings.json）を、確かめてから GitLab に書く。

書くのはこのプログラムだけで、レビューするセッションには GitLab のトークンを渡さない。指摘の文は、他人が書いた
コードを読んだセッションの出力なので、信用せずに扱う: どの MR に書くかは自分の控え（state_dir）だけで決め、
文の中のクイックアクション（行頭の /merge など）・印・メンションは効かない形にする。
"""
from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import json
import os
import re
import sqlite3
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
MODES = ("none", "draft", "comment")
SEVERITY = {"critical": "重大", "warning": "警告", "suggestion": "提案"}
WAIT_DAYS = 7          # 結果が出ないレビューの投稿を待つ日数
KEEP_DAYS = 365        # 書いた指摘の控えを残す日数
MAX_FINDINGS = 50
MAX_TEXT = 2000        # 1 つの欄の長さ
MARK = re.compile(r'<!-- goalie-mr-review key="(\w+)" place="(\w+)" review="(\w+)" -->\s*\Z')
CODE = re.compile(r"(?<!`)`[^`]+`(?!`)")


def _load_gitlab():
    """gitlab-mr-review-agent の GitLab の口と行の計算を使う。入れた環境では、インストーラが lib/ に置く。"""
    for path in (HERE / "lib" / "gitlab_mr.py", HERE.parent / "gitlab-mr-review-agent" / "gitlab_mr.py"):
        if path.is_file():
            spec = importlib.util.spec_from_file_location("goalie_mr_gitlab", path)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            return module
    raise ImportError("gitlab_mr.py がありません。install.py install --agent goalie-mr-review-agent で入れ直してください")


gitlab = _load_gitlab()


class NotPostable(Exception):
    """待っても投稿できるようにならない。控えから外す。"""


# ---------------------------------------------------------------------------
# 控え（セッションが書けるフォルダには置かない）
# ---------------------------------------------------------------------------

@contextlib.contextmanager
def only_one(state_dir: Path):
    """同時に 1 つだけ動かす。取れなければ False。プロセスが落ちれば OS が外す。"""
    state_dir.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(str(state_dir / "goalie-mr.lock"), timeout=0, isolation_level=None)
    try:
        try:
            db.execute("BEGIN EXCLUSIVE")
        except sqlite3.OperationalError:
            yield False
            return
        yield True
    finally:
        db.close()


class Ledger:
    """投稿を待つレビューと、書いた指摘。書いた指摘は、人が消した下書きを作り直さないためにも残す。"""

    def __init__(self, state_dir: Path):
        self.path = state_dir / "goalie-mr-posts.json"
        self.data = json.loads(self.path.read_text(encoding="utf-8")) if self.path.exists() else {"waiting": [], "posted": {}}
        limit = time.time() - KEEP_DAYS * 86400
        self.data["posted"] = {k: v for k, v in self.data["posted"].items() if v and v[-1]["at"] >= limit}

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=str(self.path.parent))
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(self.data, f, ensure_ascii=False, indent=1)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self.path)

    def wait_for(self, entry: dict) -> None:
        """同じ MR の前のレビューは、もう投稿しない。"""
        self.data["waiting"] = [w for w in self.data["waiting"]
                                if (w["project"].casefold(), w["iid"]) != (entry["project"].casefold(), entry["iid"])]
        self.data["waiting"].append({**entry, "at": time.time()})
        self.save()

    def drop(self, entry: dict) -> None:
        self.data["waiting"] = [w for w in self.data["waiting"] if w["job"] != entry["job"]]
        self.save()

    def posted(self, entry: dict) -> list[dict]:
        return self.data["posted"].setdefault(f"{entry['project'].casefold()}!{entry['iid']}", [])


# ---------------------------------------------------------------------------
# 指摘
# ---------------------------------------------------------------------------

def _sha(*parts: str) -> str:
    return hashlib.sha256("\0".join(parts).encode("utf-8")).hexdigest()[:16]


def review_id(job: str) -> str:
    return _sha(job)


def place_of(text: str, path: str, line: int) -> str:
    """指す行と前後 1 行の中身。上に行が足されて番号がずれても、同じ場所だと分かる。"""
    lines = text.split("\n")
    return _sha(path, *(x.strip() for x in lines[max(line - 2, 0):line + 1]))


def read_findings(path: Path, head: str) -> list:
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        raise NotPostable("指摘のファイルがありません") from None
    except (OSError, ValueError) as e:
        raise NotPostable(f"指摘のファイルを読めません: {e}") from e
    if not isinstance(data, dict) or not isinstance(data.get("findings"), list):
        raise NotPostable("指摘のファイルの形が違います")
    if data.get("head") != head:
        raise NotPostable("指摘のファイルの対象コミットが、渡したコミットと違います")
    if len(data["findings"]) > MAX_FINDINGS:
        raise NotPostable(f"指摘が {MAX_FINDINGS} 件を超えています")
    return data["findings"]


def problem_with(finding) -> str:
    if not isinstance(finding, dict):
        return "指摘の形が違います"
    if not all(isinstance(finding.get(k), str) and finding[k].strip() for k in ("path", "problem", "evidence", "fix")):
        return "path・problem・evidence・fix のどれかがありません"
    if type(finding.get("line")) is not int or finding["line"] < 1:
        return "行番号がありません"
    return "" if finding.get("severity") in SEVERITY else "重さが決まった語ではありません"


def plain(text: str) -> str:
    """1 行の文にする。クイックアクションは行頭でしか効かないので、欄の名前の後ろに置く 1 行なら動かない。"""
    text = " ".join(text.split())[:MAX_TEXT]

    def harmless(part: str) -> str:
        return part.replace("&", "&amp;").replace("<", "&lt;").replace("@", "@\u2060")

    if "\\`" in text:                       # コードの範囲を見誤るかもしれないので、全部を地の文として扱う
        return harmless(text)
    out, at = [], 0
    for code in CODE.finditer(text):
        out += [harmless(text[at:code.start()]), code[0]]
        at = code.end()
    return "".join([*out, harmless(text[at:])])


def body_of(finding: dict, head: str, key: str, place: str, review: str) -> str:
    return (f"**{SEVERITY[finding['severity']]}**: {plain(finding['problem'])}\n\n"
            f"- 根拠: {plain(finding['evidence'])}\n"
            f"- 直し方: {plain(finding['fix'])}\n\n"
            f"自動レビュー（対象コミット {head[:8]}）\n\n"
            f'<!-- goalie-mr-review key="{key}" place="{place}" review="{review}" -->')


# ---------------------------------------------------------------------------
# GitLab
# ---------------------------------------------------------------------------

def _drafts(gl, iid: int) -> list[dict]:
    return gl.get_all(f"/merge_requests/{iid}/draft_notes")


def existing_comments(gl, iid: int) -> list[dict]:
    """レビューの前に渡す、いまあるコメント。人の指摘と重ねないための資料。"""
    out = []
    for d in gl.discussions(iid):
        for n in d.get("notes") or []:
            if not n.get("system"):
                pos = n.get("position") or {}
                out.append({"path": pos.get("new_path"), "line": pos.get("new_line"), "resolved": bool(n.get("resolved")),
                            "text": MARK.sub("", str(n.get("body") or "")).strip()[:600]})
    for n in _drafts(gl, iid):
        pos = n.get("position") or {}
        out.append({"path": pos.get("new_path"), "line": pos.get("new_line"), "resolved": False,
                    "text": MARK.sub("", str(n.get("note") or "")).strip()[:600]})
    return out[-200:]


def _marks(gl, iid: int) -> list[dict]:
    bodies = [n.get("note") for n in _drafts(gl, iid)]                       # 下書きは自分のものだけが返る
    me = gl.me()                             # 印を信じるのは自分のものだけ。ほかの人が印をまねて指摘を止められないように
    bodies += [n.get("body") for d in gl.discussions(iid) for n in (d.get("notes") or [])[:1]
               if (n.get("author") or {}).get("id") == me]
    return [dict(zip(("key", "place", "review"), m.groups())) for b in bodies if (m := MARK.search(str(b or "")))]


def _check_current(gl, entry: dict) -> dict:
    mr = gl.mr(entry["iid"])
    if mr.get("state") != "opened":
        raise NotPostable("MR はもう開いていません")
    if mr.get("sha") != entry["head"]:
        raise NotPostable("レビューのあとにコミットが変わりました")
    if (mr.get("diff_refs") or {}).get("head_sha") != entry["head"]:
        raise gitlab.GitLabError("GitLab が MR の差分をまだ用意していません")
    return mr


def post(gl, ledger: Ledger, entry: dict, mode: str, show) -> list[dict]:
    """1 件のレビューの指摘を書く。show(path) は対象コミットのファイルの中身。指摘ごとの結果を返す。"""
    findings = read_findings(Path(entry["run_dir"]) / "findings.json", entry["head"])
    if not findings:
        return []
    iid, review, head = entry["iid"], review_id(entry["job"]), entry["head"]
    _check_current(gl, entry)
    diffs = gl.mr_diffs(iid)
    known = [*ledger.posted(entry), *_marks(gl, iid)]
    mr = _check_current(gl, entry)           # 差分を読んでいる間にコミットが積まれていないこと
    results = []

    def note(finding, outcome: str) -> None:
        where = finding if isinstance(finding, dict) else {}
        results.append({"path": where.get("path"), "line": where.get("line"), "result": outcome})

    for finding in findings:
        wrong = problem_with(finding)
        if wrong:
            note(finding, f"投稿しない: {wrong}")
            continue
        path, line = finding["path"], finding["line"]
        position = gitlab.position_for(mr, diffs, path, line)
        if position is None:
            note(finding, "投稿しない: 行が MR の差分にありません")
            continue
        key, place = _sha(head, path, str(line), finding["problem"]), place_of(show(path), path, line)
        if any(k["key"] == key or (k["place"] == place and k["review"] != review) for k in known):
            note(finding, "投稿しない: 同じ指摘を既に書いています")
            continue
        text = body_of(finding, head, key, place, review)
        target, field = ("draft_notes", "note") if mode == "draft" else ("discussions", "body")
        try:
            gl.call("POST", f"/merge_requests/{iid}/{target}", body={field: text, "position": position})
        except gitlab.GitLabError as e:
            if e.status not in (400, 422):
                raise                        # 届いたか分からない。次の起動で GitLab の側の印を見て決める
            note(finding, f"投稿できない: {e}")
            continue
        mark = {"key": key, "place": place, "review": review, "at": time.time()}
        ledger.posted(entry).append(mark)
        ledger.save()
        known.append(mark)
        note(finding, "下書きにしました" if mode == "draft" else "コメントしました")
    return results


def outcome_of(box: Path, job: str) -> str:
    """goalie の結果の 1 行目。まだ終わっていなければ空。"""
    try:
        with (box / "results" / f"{job}.md").open(encoding="utf-8-sig") as f:
            return f.readline().strip().removeprefix("status:").strip()
    except FileNotFoundError:
        return ""


def post_finished(ledger: Ledger, box: Path, mode_of, connect, show, log) -> int:
    """終わったレビューを投稿する。GitLab に届かなければ控えに残し、次の起動でやり直す。失敗の件数を返す。"""
    failed = 0
    for entry in list(ledger.data["waiting"]):
        name = f"{entry['project']}!{entry['iid']}"
        status, mode = outcome_of(box, entry["job"]), mode_of(entry["project"])
        try:
            if mode == "none":
                raise NotPostable("投稿しない設定になりました")
            if not status:
                if time.time() - entry["at"] > WAIT_DAYS * 86400:
                    raise NotPostable(f"{WAIT_DAYS} 日待っても結果が出ませんでした")
                continue
            if status != "ok":
                raise NotPostable("レビューが終えられていません")
            results = post(connect(entry["project"]), ledger, entry, mode, lambda path: show(entry, path))
        except NotPostable as e:
            log(f"{name}: 投稿しません。{e}")
            ledger.drop(entry)
            continue
        except Exception as e:  # noqa: BLE001  1 件の失敗で、ほかの投稿と新しいレビューの受け渡しを止めない
            failed += 1
            if time.time() - entry["at"] > WAIT_DAYS * 86400:
                log(f"{name}: {WAIT_DAYS} 日続けて投稿できなかったので、やめます: {e}")
                ledger.drop(entry)
                continue
            log(f"{name}: 投稿できませんでした。次の起動でやり直します: {e}")
            continue
        ledger.drop(entry)
        for r in results:
            log(f"{name}: {r['path']}:{r['line']} {r['result']}")
        if not results:
            log(f"{name}: 指摘が無いので、投稿するものはありません")
    return failed
