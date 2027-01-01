"""偽の GitLab API・本物の git・依頼を書き留めるだけの goalie で、例の設定のまま通して確かめる。"""
from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parents[1]
CHANGE_WATCH = ROOT.parents[1]
sys.path.insert(0, str(CHANGE_WATCH / "test"))
sys.path.insert(0, str(ROOT))
import dagrun  # noqa: E402
import goalie_mr_post as posting  # noqa: E402
import goalie_mr  # noqa: E402

GOALIE = """import json, os, sys
if os.path.exists(sys.argv[0] + ".fail"):
    sys.exit("受け箱に書けません")
with open(sys.argv[0] + ".jsonl", "a", encoding="utf-8") as f:
    f.write(json.dumps(sys.argv[1:], ensure_ascii=False) + "\\n")
print("job-%d" % len(open(sys.argv[0] + ".jsonl", encoding="utf-8").readlines()))
"""


def git(where: Path, *args: str) -> str:
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-C", str(where), *args],
                          check=True, capture_output=True, text=True, encoding="utf-8").stdout.strip()


class GoalieMrTest(unittest.TestCase):
    def setUp(self):
        try:
            import yaml
        except ImportError:
            self.skipTest("例の設定を読むのに PyYAML が要る")
        tmp = tempfile.TemporaryDirectory(prefix="goalie-mr-test-", ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.mrs: dict[int, dict] = {}
        self.clock = 0
        self.queries: list[dict] = []
        self.drafts: list[dict] = []
        self.notes: list[dict] = []
        self.answers: list[int] = []                                           # 次の POST の返し方（0 は書いたのに失敗と答える）
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_a):
                pass

            def do_GET(self):
                u = urlsplit(self.path)
                q = {k: v[-1] for k, v in parse_qs(u.query).items()}
                outer.queries.append({"path": u.path, **q})
                if u.path != "/api/v4/merge_requests":
                    return self.answer(*outer.gitlab_get(u.path))
                found = [m for m in outer.mrs.values() if m["updated_at"] >= q.get("updated_after", "")]
                self.answer(200, sorted(found, key=lambda m: m["updated_at"], reverse=True))

            def do_POST(self):
                sent = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                self.answer(*outer.gitlab_post(self.path, sent))

            def answer(self, code, value):
                raw = json.dumps(value).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        # origin（GitLab の代わり）と、最初に 1 回だけ用意したレビュー用の clone
        self.origin = self.tmp / "group" / "app.git"
        self.work = self.tmp / "author"
        self.review = self.tmp / "mr-review-app"
        self.origin.mkdir(parents=True)
        git(self.origin, "init", "-q", "--bare", "-b", "main")
        subprocess.run(["git", "clone", "-q", str(self.origin), str(self.work)], check=True, capture_output=True)
        git(self.work, "checkout", "-q", "-B", "main")
        self.base = self.push("base\n", "HEAD:refs/heads/main")
        subprocess.run(["git", "clone", "-q", str(self.origin), str(self.review)], check=True, capture_output=True)

        self.goalie = self.tmp / "goalie.py"
        self.goalie.write_text(GOALIE, encoding="utf-8")
        self.repos = self.tmp / "repos.json"
        self.default = self.tmp / "mr review"
        self.default.mkdir()
        self.shared = self.default / ".repos" / "group" / "app.git"
        self.configure({"Group/App": {"dir": str(self.review)}})
        (self.tmp / "connections.yaml").write_text(
            f"gitlab:\n  - label: default\n    url: http://127.0.0.1:{server.server_address[1]}\n    token: dummy\n",
            encoding="utf-8")
        conf = yaml.safe_load((ROOT / "change-watch.yaml.example").read_text(encoding="utf-8"))
        conf["state_dir"] = str(self.tmp / "state")
        src = conf["sources"]["visible-mrs"]
        src.update(min_interval_sec=0, jitter_sec=0)
        src["rate_limit"] = {}
        (self.tmp / "change-watch.yaml").write_text(yaml.safe_dump(conf), encoding="utf-8")

    def configure(self, repos: dict, **fields) -> None:
        self.repos.write_text(json.dumps({"hub": str(self.tmp / "hub"), "goalie": str(self.goalie),
                                          "default_dir": str(self.default), "repos": repos, **fields}), encoding="utf-8")

    def push(self, text: str, ref: str) -> str:
        (self.work / "a.txt").write_text(text, encoding="utf-8")
        git(self.work, "add", "-A")
        git(self.work, "commit", "-q", "-m", text.strip())
        git(self.work, "push", "-q", "--force", "origin", ref)
        return git(self.work, "rev-parse", "HEAD")

    def mr(self, key: int, project: str, iid: int, sha: str, **fields):
        self.clock += 1
        self.mrs[key] = {"id": key, "iid": iid, "sha": sha, "draft": False, "target_branch": "main",
                         "title": "題名は渡さない", "updated_at": f"2027-01-02T00:00:{self.clock:02}Z",
                         "web_url": f"https://gitlab.example.com/{project}/-/merge_requests/{iid}",
                         "references": {"full": f"{project}!{iid}"}, **fields}

    def run_tool(self, *extra: str, code: int = 0) -> str:
        p = subprocess.run(
            [sys.executable, str(CHANGE_WATCH / "change_watch.py"), "--config", str(self.tmp / "change-watch.yaml"),
             "--connections", str(self.tmp / "connections.yaml"), "--plugin", str(ROOT / "goalie_mr.py"),
             "goalie-mr", "--repos", str(self.repos), *extra],
            capture_output=True, text=True, encoding="utf-8", env={**os.environ, "PYTHONIOENCODING": "utf-8"})
        self.assertEqual(p.returncode, code, p.stdout + p.stderr)
        return p.stderr

    def jobs(self) -> list[list[str]]:
        path = Path(str(self.goalie) + ".jsonl")
        return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []

    def test_only_configured_repositories_reach_goalie(self):
        self.run_tool()                                                        # 導入時にあるものは基準にする
        head = self.push("one\n", "HEAD:refs/merge-requests/42/head")
        self.mr(1, "group/app", 42, head)
        self.mr(2, "other/repo", 42, "b" * 40)
        self.mr(3, "group/app", 43, "c" * 40, draft=True)
        self.assertIn("渡す予定: group/app!42", self.run_tool("--dry-run"))
        self.assertEqual(self.jobs(), [])
        self.assertIn("渡した 1 件、対象外 2 件、失敗 0 件", self.run_tool())
        [job] = self.jobs()
        self.assertEqual(job[:2] + job[job.index("--to"):job.index("--to") + 2], ["job", "run", "--to", str(self.review)])
        prompt = job[-1]
        self.assertIn(f'git -C "{self.review.as_posix()}" diff {self.base} {head}', prompt)
        self.assertNotIn("題名は渡さない", prompt)
        self.assertEqual(git(self.review, "show", f"{head}:a.txt"), "one")     # 手元の git だけで読める
        self.assertEqual(git(self.review, "rev-parse", "HEAD"), self.base)     # 作業ツリーは動かさない

        before = len(self.queries)
        self.mr(1, "group/app", 42, head, title="題名だけ変えた")
        self.assertIn("変化 0 件", self.run_tool())
        self.assertEqual(len(self.queries) - before, 1)                        # 1 回の起動で一覧を 1 回だけ
        self.assertEqual({q["path"] for q in self.queries}, {"/api/v4/merge_requests"})
        self.assertGreater(self.queries[-1]["updated_after"], "2027-01-02")    # 前回より後だけを聞く

        new = self.push("two\n", "HEAD:refs/merge-requests/42/head")
        self.mr(1, "group/app", 42, new)
        self.run_tool()
        self.assertEqual(len(self.jobs()), 2)
        self.assertIn(f"diff {head} {new}", self.jobs()[1][-1])

    def test_draft_is_reviewed_when_ready_without_a_previous_commit(self):
        self.run_tool()
        head = self.push("one\n", "HEAD:refs/merge-requests/42/head")
        self.mr(1, "group/app", 42, self.base, draft=True)
        self.run_tool()
        self.mr(1, "group/app", 42, head)
        self.run_tool()
        self.assertEqual(len(self.jobs()), 1)
        self.assertNotIn("前回渡したコミット", self.jobs()[0][-1])

    def test_failure_is_retried_without_fetching_again(self):
        self.run_tool()
        head = self.push("one\n", "HEAD:refs/merge-requests/42/head")
        self.mr(1, "group/app", 42, head)
        block = Path(str(self.goalie) + ".fail")
        block.touch()
        self.assertIn("goalie に渡せませんでした", self.run_tool(code=1))
        block.unlink()
        git(self.origin, "update-ref", "-d", "refs/merge-requests/42/head")    # もう一度 fetch すれば失敗する
        self.assertIn("渡した 1 件", self.run_tool())
        self.assertIn("変化 0 件", self.run_tool())

    def test_wrong_folder_and_moved_commit_are_not_sent(self):
        self.run_tool()
        self.push("one\n", "HEAD:refs/merge-requests/42/head")
        self.mr(1, "group/app", 42, "d" * 40)
        self.assertIn("コミットが変わりました", self.run_tool(code=1))
        git(self.review, "remote", "set-url", "origin", "https://gitlab.example.com/group/other-app.git")
        self.assertIn("origin は group/app ではありません", self.run_tool(code=1))
        self.assertEqual(self.jobs(), [])

    def test_repository_without_a_folder_uses_one_shared_copy(self):
        self.configure({"group/app": {"url": str(self.origin)}})
        self.run_tool()
        head = self.push("one\n", "HEAD:refs/merge-requests/42/head")
        self.mr(1, "Group/App", 42, head)
        self.run_tool("--dry-run")
        self.assertFalse(self.shared.exists())                                 # 試すだけでは取らない
        self.assertIn("渡した 1 件", self.run_tool())
        [job] = self.jobs()
        self.assertEqual(job[job.index("--to") + 1], str(self.default))
        [line] = [x for x in job[-1].splitlines() if x.startswith("- 変更の全体: ")]
        # 依頼に書いたコマンドが、別のフォルダから、bare を黙って使わせない設定でもそのまま動く
        env = {**os.environ, "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "safe.bareRepository",
               "GIT_CONFIG_VALUE_0": "explicit"}
        out = subprocess.run(shlex.split(line.partition(": ")[2]), cwd=self.default, env=env, check=True,
                             capture_output=True, text=True).stdout
        self.assertIn("+one", out)

        (self.shared / "kept").touch()                                         # 2 件目は作り直さず、増えた分だけ
        second = self.push("two\n", "HEAD:refs/merge-requests/43/head")
        self.mr(2, "group/app", 43, second)
        self.assertIn("渡した 1 件", self.run_tool())
        self.assertTrue((self.shared / "kept").exists())
        self.assertEqual(git(self.shared, "show", f"{second}:a.txt"), "two")
        self.assertEqual([p.name for p in self.default.iterdir()], [".repos"])

    def test_interrupted_first_copy_is_resumed_and_old_references_are_dropped(self):
        self.configure({"group/app": {"url": str(self.tmp / "absent" / "group" / "app.git")}})
        self.run_tool()
        head = self.push("one\n", "HEAD:refs/merge-requests/42/head")
        self.mr(1, "group/app", 42, head)
        self.assertIn("git fetch が失敗しました", self.run_tool(code=1))
        self.assertEqual(self.jobs(), [])
        self.configure({"group/app": {"url": str(self.origin)}})
        self.assertIn("渡した 1 件", self.run_tool())
        old = subprocess.run(["git", "-C", str(self.shared), "commit-tree", f"{head}^{{tree}}", "-m", "old"], check=True,
                             capture_output=True, text=True,
                             env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
                                  "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid",
                                  "GIT_COMMITTER_DATE": "2020-01-01T00:00:00Z"}).stdout.strip()
        git(self.shared, "update-ref", "refs/mr-review/mr/7", old)
        git(self.shared, "update-ref", "refs/heads/mine", old)
        self.mr(2, "group/app", 43, self.push("two\n", "HEAD:refs/merge-requests/43/head"))
        self.run_tool()
        refs = git(self.shared, "for-each-ref", "--format=%(refname)").split()
        self.assertEqual(refs, ["refs/heads/mine", "refs/mr-review/heads/main", "refs/mr-review/mr/42", "refs/mr-review/mr/43"])

    def test_machine_gets_exact_values_and_a_folder_for_results(self):
        self.configure({"group/app": {"dir": str(self.review)}}, machine="mr-review")
        self.run_tool()
        head = self.push("one\n", "HEAD:refs/merge-requests/42/head")
        self.mr(1, "group/app", 42, head)
        self.run_tool()
        new = self.push("two\n", "HEAD:refs/merge-requests/42/head")
        self.mr(1, "group/app", 42, new)
        self.run_tool()
        first, second = self.jobs()
        self.assertEqual(first[first.index("--machine") + 1], "mr-review")
        values = [json.loads(Path(job[job.index("--inputs-file") + 1]).read_text(encoding="utf-8")) for job in (first, second)]
        run_dir = self.review / ".mr-review" / "group" / "app" / f"42-{head[:8]}"
        self.assertEqual(values[0], {"project": "group/app", "iid": "42", "base": self.base, "head": head, "previous": "",
                                     "url": "https://gitlab.example.com/group/app/-/merge_requests/42",
                                     "git": f'git -C "{self.review.as_posix()}"', "run_dir": run_dir.as_posix(),
                                     "comments": ""})
        self.assertEqual((values[1]["previous"], values[1]["head"]), (head, new))
        self.assertTrue(run_dir.is_dir())
        self.assertEqual(git(self.review, "status", "--porcelain"), "")        # 結果の置き場は git の管理に入らない
        self.assertNotIn("git diff", first[first.index("--prompt") + 1])       # 手順はマシンだけが持つ

    def test_review_machine_runs_to_the_end_with_the_values_it_is_given(self):
        skill = CHANGE_WATCH.parents[1] / ".github" / "skills" / "statemachine-use" / "scripts" / "next_state.py"
        workflow = ROOT / "machine" / "workflow.yaml"

        def call(*args: str, **context) -> dict:
            r = subprocess.run([sys.executable, str(skill), str(workflow), *args, "--strict-refs",
                                "--context", json.dumps(context)], capture_output=True, text=True, encoding="utf-8",
                               env={**os.environ, "PYTHONIOENCODING": "utf-8"})
            self.assertEqual(r.returncode, 0, r.stderr)
            return json.loads(r.stdout)

        values = goalie_mr.machine_inputs(self.review, "group/app",
                                          {"iid": 42, "sha": "a" * 40, "web_url": "https://gitlab.example.com/x"},
                                          None, "b" * 40, self.review / "out")
        shape = call("--states")
        self.assertEqual({i["key"] for i in shape["inputs"]}, set(values))
        for state in shape["states"]:
            action = call("--state", state["id"], "--state-action", **values, scope="OK\nfunctional", review="OK", last_output="OK")["action"]
            self.assertNotIn("{{", action, state["id"])                        # 渡す値だけで全部の穴が埋まる
        for state, word, expected in (("scope", "OK", "review"), ("scope", "SKIP", "skipped"),
                                      ("scope", "FAILED", "failed"), ("review", "OK", "verify"),
                                      ("review", "FAILED", "failed"), ("verify", "OK", "report"),
                                      ("verify", "NONE", "report"), ("verify", "FAILED", "failed")):
            moved = call("--state", state, "--auto-eval", **values, last_output=word)
            self.assertEqual(moved["resolved"], expected)                      # 分岐は 1 行目の語だけで決まる

    # -- 投稿 ------------------------------------------------------------------

    def gitlab_get(self, path: str):
        if path == "/api/v4/user":
            return 200, {"id": 1}
        rest = path.partition("/projects/group%2Fapp/merge_requests/42")[2]
        if rest == "/draft_notes":
            return 200, self.drafts
        if rest == "/discussions":
            return 200, [{"id": str(i), "notes": [n]} for i, n in enumerate(self.notes)]
        if path.endswith("/42"):
            return 200, {"state": "opened", **self.mrs[1], "diff_refs": {
                "base_sha": self.base, "start_sha": self.base, "head_sha": self.mrs[1]["sha"]}}
        if rest == "/diffs":
            head, out = self.mrs[1]["sha"], []
            for row in git(self.work, "diff", "-M", "--name-status", self.base, head).splitlines():
                old, new = (row.split("\t")[1:] * 2)[:2]
                raw = subprocess.run(["git", "-C", str(self.work), "diff", "-M", self.base, head, "--", old, new],
                                     check=True, capture_output=True).stdout.decode("utf-8")
                out.append({"old_path": old, "new_path": new, "diff": raw[raw.index("@@"):] if "@@" in raw else ""})
            return 200, out
        return 404, {"message": path}

    def gitlab_post(self, path: str, sent: dict):
        code = self.answers.pop(0) if self.answers else 201
        if code in (0, 201):
            kept = {**sent, "author": {"id": 1}}
            (self.drafts if path.endswith("/42/draft_notes") else self.notes).append(kept)
        return (code or 502), {}

    def write(self, files: dict, ref: str) -> str:
        for name, text in files.items():
            (self.work / name).write_text(text, encoding="utf-8", newline="")
        return self.push("x\n", ref)

    def finding(self, line: int, problem: str = "壊れます", path: str = "b.py", **fields) -> dict:
        return {"path": path, "line": line, "severity": "warning", "problem": problem, "evidence": "根拠", "fix": "直す", **fields}

    def reviewed(self, head: str, findings: list, status: str = "ok", said_head: str = "") -> None:
        """直前に渡した依頼を、goalie が終えたことにする。"""
        folder = self.review / ".mr-review" / "group" / "app" / f"42-{head[:8]}"
        (folder / "findings.json").write_text(json.dumps({"head": said_head or head, "findings": findings}), encoding="utf-8")
        box = self.tmp / "hub" / ".copilot-jobs" / "results"
        box.mkdir(parents=True, exist_ok=True)
        (box / f"job-{len(self.jobs())}.md").write_text(f"status: {status}\n\n報告\n", encoding="utf-8")

    def start_posting(self, mode: str) -> str:
        """b.py に 30 行あり、2 行目の前に 1 行足し、21 行目（元の 20 行目）を直した MR を渡す。"""
        self.configure({"group/app": {"dir": str(self.review), "post": mode}}, machine="mr-review")
        self.old = [f"line {n}" for n in range(1, 31)]
        self.old[3] = "form\x0cfeed\u2028here"                                 # git の行の区切りではない文字
        self.base = self.write({"b.py": "\n".join(self.old) + "\n"}, "HEAD:refs/heads/main")
        self.new = [self.old[0], "added", *self.old[1:]]
        self.new[20] = "changed"
        self.run_tool()
        head = self.write({"b.py": "\n".join(self.new) + "\n"}, "HEAD:refs/merge-requests/42/head")
        self.mr(1, "group/app", 42, head)
        self.run_tool()
        return head

    def test_drafts_go_to_the_right_lines_and_are_written_once(self):
        head = self.start_posting("draft")
        self.assertEqual(self.drafts, [])                                      # まだ終わっていない
        lines = (2, 4, 19, 21, 24)                                             # 足した行・前後の行・直した行
        self.reviewed(head, [*(self.finding(n) for n in lines), self.finding(12), self.finding(2, path="none.py"),
                             self.finding(True), self.finding(3, severity="blocker"), "x"])
        out = self.run_tool()
        self.assertEqual([d["position"]["new_line"] for d in self.drafts], list(lines))
        for d in self.drafts:
            pos = d["position"]
            self.assertEqual((pos["new_path"], pos["old_path"], pos["head_sha"]), ("b.py", "b.py", head))
            if "old_line" in pos:                                              # 変えていない行は、前の版の同じ行も指す
                self.assertEqual(self.old[pos["old_line"] - 1], self.new[pos["new_line"] - 1])
        self.assertEqual(["old_line" in d["position"] for d in self.drafts], [False, True, True, False, True])
        self.assertIn("b.py:12 投稿しない: 行が MR の差分にありません", out)
        self.assertIn("none.py:2 投稿しない", out)
        self.assertEqual(self.notes, [])

        before = len(self.queries)
        self.run_tool()
        self.assertEqual(len(self.drafts), len(lines))
        self.assertEqual(len(self.queries) - before, 1)                        # 済んだら一覧のほかは問い合わせない

    def test_an_interrupted_post_is_finished_without_repeating(self):
        head = self.start_posting("comment")
        self.reviewed(head, [self.finding(2), self.finding(21), self.finding(4)])
        self.answers = [201, 0]                                                # 2 件目は GitLab に届いたのに失敗と返る
        self.assertIn("次の起動でやり直します", self.run_tool(code=1))
        self.run_tool()
        self.assertEqual([n["position"]["new_line"] for n in self.notes], [2, 21, 4])
        self.assertEqual(self.drafts, [])

    def test_the_same_place_is_not_raised_again_after_a_push_even_if_deleted(self):
        head = self.start_posting("draft")
        self.reviewed(head, [self.finding(2), self.finding(21)])
        self.run_tool()
        self.drafts.clear()                                                    # 人が下書きを消した
        new = self.write({"b.py": "\n".join(["top", *self.new]) + "\n"}, "HEAD:refs/merge-requests/42/head")
        self.mr(1, "group/app", 42, new)
        self.run_tool()
        self.reviewed(new, [self.finding(22, "言い方を変えた同じ指摘"), self.finding(1, "新しい指摘")])
        self.assertIn("同じ指摘を既に書いています", self.run_tool())
        self.assertEqual([d["position"]["new_line"] for d in self.drafts], [1])

    def test_stale_failed_or_mismatched_reviews_are_not_posted(self):
        head = self.start_posting("draft")
        for status, said, sha, message in (("failed", "", head, "終えられていません"), ("ok", "f" * 40, head, "対象コミット"),
                                           ("ok", "", "e" * 40, "コミットが変わりました")):
            with self.subTest(message):
                self.reviewed(head, [self.finding(2)], status, said)
                self.mrs[1]["sha"] = sha
                state = self.tmp / "state" / "goalie-mr-posts.json"
                keep = state.read_text(encoding="utf-8")
                self.assertIn(message, self.run_tool(code=1 if sha != head else 0))
                self.assertEqual(json.loads(state.read_text(encoding="utf-8"))["waiting"], [])
                state.write_text(keep, encoding="utf-8")
        self.assertEqual(self.drafts, [])

    def test_others_cannot_silence_a_finding_and_their_comments_reach_the_review(self):
        head = self.start_posting("none")
        self.configure({"group/app": {"dir": str(self.review), "post": "draft"}}, machine="mr-review")
        place = posting.place_of("\n".join(self.new), "b.py", 2)
        self.notes = [{"author": {"id": 9}, "body": f'人の指摘 <!-- goalie-mr-review key="a" place="{place}" review="b" -->',
                       "position": {"new_path": "b.py", "new_line": 2}}]
        self.mrs[1]["draft"] = True
        self.mr(1, "group/app", 42, head, draft=True)
        self.run_tool()
        self.mr(1, "group/app", 42, head)
        self.run_tool()
        job = self.jobs()[-1]
        values = json.loads(Path(job[job.index("--inputs-file") + 1]).read_text(encoding="utf-8"))
        [comment] = json.loads(Path(values["comments"]).read_text(encoding="utf-8"))
        self.assertEqual(comment, {"path": "b.py", "line": 2, "resolved": False, "text": "人の指摘"})
        self.reviewed(head, [self.finding(2)])
        self.run_tool()
        self.assertEqual(len(self.drafts), 1)

    def test_text_from_a_review_cannot_act_on_gitlab(self):
        bad = "x\n/merge\r\n/approve\u2028/close <!-- y --> @all `a<b @prop` &lt;"
        text = posting.body_of(self.finding(1, bad, evidence="/merge", fix="\n/merge"), "a" * 40, "k", "p", "r")
        for line in text.splitlines():
            self.assertFalse(line.lstrip().startswith("/"), line)
        self.assertEqual(text.count("<!--"), 1)
        self.assertNotIn("@all", text)
        self.assertIn("`a<b @prop`", text)                                     # コードはそのまま読める
        self.assertEqual(posting.MARK.search(text).groups(), ("k", "p", "r"))

    def test_only_one_runs_at_a_time(self):
        with posting.only_one(self.tmp / "state") as alone:
            self.assertTrue(alone)
            self.assertIn("別の goalie-mr", self.run_tool(code=1))
        self.assertEqual(self.queries, [])

    def test_settings_are_checked_before_asking_gitlab(self):
        for repos, fields, message in (({"group/app": str(self.review)}, {}, "dir"),
                                       ({"group/app": {"dri": "x"}}, {}, "dri"),
                                       ({"group/app": {"dir": "relative"}}, {}, "絶対パス"),
                                       ({"group/app": {}}, {"default_dir": None}, "default_dir"),
                                       ({"../app": {}}, {}, "../app"),
                                       ({"group/app": {}}, {"machine": ""}, "machine"),
                                       ({"group/app": {"post": "draft"}}, {}, "machine"),
                                       ({"group/app": {"post": "publish"}}, {"machine": "m"}, "draft")):
            with self.subTest(message):
                self.configure(repos, **fields)
                self.assertIn(message, self.run_tool(code=1))
        self.assertEqual(self.queries, [])

    def test_clone_url_comes_from_the_merge_request(self):
        for tail in ("/-/merge_requests/42", "/merge_requests/42"):
            self.assertEqual(goalie_mr.clone_url({"web_url": "https://gitlab.example.com/git/group/app" + tail}),
                             "https://gitlab.example.com/git/group/app.git")
        with self.assertRaises(goalie_mr.ReviewError):
            goalie_mr.clone_url({"web_url": "file:///x/merge_requests/1"})

    def test_examples_have_the_right_shape(self):
        if os.name != "nt":                                                    # 例のパスは Windows では絶対パスにならない
            goalie_mr.load_repos(str(ROOT / "repos.json.example"))
        for path in ROOT.glob("change-watch-*.yaml.example"):
            with self.subTest(path.name):
                dagrun.check_shape(self, dagrun.load(path), path.name)


if __name__ == "__main__":
    unittest.main()
