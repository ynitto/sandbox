from __future__ import annotations

import argparse
from collections import Counter
from contextlib import contextmanager, suppress
from datetime import datetime, timezone
from fnmatch import fnmatchcase
import hashlib
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
from typing import NamedTuple
import urllib.error
import urllib.parse
import urllib.request
import uuid

from proposals import ProposalQueue, proposal_digest, proposal_from_result
from safe_outputs import EXIT_CODE as SAFE_OUTPUT_EXIT_CODE, PendingWrite, SafeOutputs


HERE = Path(__file__).resolve().parent
SPECIALISTS = {
    "design": "デザイン",
    "enhancement": "機能改修",
    "feature": "新機能",
    "bugfix": "バグ・FIX",
    "quality": "品質",
}
STAGES = {"implement", "review", "fix", "proposal"}
PROGRESS = (
    "factory:implementing", "factory:mr-open", "factory:in-review",
    "factory:reviewed", "factory:failed",
)


class ConfigError(Exception):
    pass


class GitLabError(Exception):
    pass


class GitError(Exception):
    pass


class GoalieError(Exception):
    pass


class GoalieUsageError(GoalieError):
    pass


CHANGE_WATCH_SOURCES = ("issues", "merge_requests")


def _gitlab_url(values):
    gitlab_url = values.get("gitlab_url", os.environ.get("GITLAB_URL"))
    if not isinstance(gitlab_url, str) or not gitlab_url.strip():
        raise ConfigError(
            "gitlab_url が未設定です。factory.json の gitlab_url か環境変数 GITLAB_URL を設定してください"
        )
    gitlab_url = gitlab_url.strip()
    try:
        parsed_url = urllib.parse.urlparse(gitlab_url)
        valid_url = parsed_url.scheme in {"http", "https"} and bool(parsed_url.hostname)
    except ValueError:
        valid_url = False
    if not valid_url:
        raise ConfigError("gitlab_url にはホストを含む HTTP または HTTPS の URL を指定してください")
    return gitlab_url


def _change_watch_config(section, repos):
    """factory.json の change_watch。GitLab の読み取りと書き込みを change-watch に任せるときに書く。"""
    if section is None:
        return None
    if not isinstance(section, dict):
        raise ConfigError("change_watch はオブジェクトで指定してください")
    unknown = set(section) - {"command", "config", "connections", "sources", "ci_max_age_sec"}
    if unknown:
        raise ConfigError(f"change_watch に不明な項目があります: {', '.join(sorted(unknown))}")
    command = section.get("command")
    if isinstance(command, str):
        command = [command]
    if not isinstance(command, list) or not command or any(
        not isinstance(part, str) or not part.strip() for part in command
    ):
        raise ConfigError("change_watch.command は change-watch を起動するコマンド（文字列か文字列の配列）が必要です")
    for key in ("config", "connections"):
        if not isinstance(section.get(key), str) or not section[key].strip():
            raise ConfigError(f"change_watch.{key} は空でない文字列が必要です")
    sources = section.get("sources")
    if sources is None:
        if len(repos) != 1:
            raise ConfigError("リポジトリが複数あるときは change_watch.sources にリポジトリごとの取得元を指定してください")
        sources = {repos[0]: {"issues": "factory-issues", "merge_requests": "factory-mrs"}}
    if not isinstance(sources, dict) or set(sources) != set(repos) or any(
        not isinstance(names, dict) or set(names) != set(CHANGE_WATCH_SOURCES)
        or any(not isinstance(name, str) or not name.strip() for name in names.values())
        for names in sources.values()
    ):
        raise ConfigError("change_watch.sources は対象リポジトリごとに issues と merge_requests の取得元名が必要です")
    max_age = section.get("ci_max_age_sec", 240)
    if type(max_age) not in (int, float) or max_age < 0 or not math.isfinite(max_age):
        raise ConfigError("change_watch.ci_max_age_sec は 0 以上の数が必要です")
    return {"command": command, "config": section["config"], "connections": section["connections"],
            "sources": sources, "ci_max_age_sec": max_age}


class Config:
    def __init__(self, values: dict, fingerprint: str | None = None):
        if not isinstance(values, dict):
            raise ConfigError("設定は JSON オブジェクトで指定してください")
        repos = values.get("repositories")
        if not isinstance(repos, list) or not repos or any(
            not isinstance(repo, str)
            or "/" not in repo
            or any(segment in {".", ".."} or not re.fullmatch(r"[A-Za-z0-9_.-]+", segment)
                   for segment in repo.split("/"))
            for repo in repos
        ):
            raise ConfigError("repositories は group/project 形式の空でない配列が必要です")
        names = [repo.rsplit("/", 1)[-1].lower() for repo in repos]
        if len(names) != len(set(names)):
            raise ConfigError("repositories のリポジトリ名が重複しています")
        for key in ("label", "work_root", "goalie_py", "journal"):
            if not isinstance(values.get(key), str) or not values[key].strip():
                raise ConfigError(f"{key} は空でない文字列が必要です")
        if values["label"].lower() in PROGRESS:
            raise ConfigError("label には進捗ラベルと異なる名前を指定してください")
        for key in ("poll_interval_sec", "job_timeout_sec"):
            number = values.get(key)
            if type(number) not in (int, float) or number <= 0 or (
                isinstance(number, float) and not math.isfinite(number)
            ):
                raise ConfigError(f"{key} は正の数が必要です")
        if type(values.get("max_concurrent")) is not int or values["max_concurrent"] < 1:
            raise ConfigError("max_concurrent は 1 以上の整数が必要です")
        for key in ("review", "fix"):
            section = values.get(key)
            if not isinstance(section, dict) or type(section.get("enabled")) is not bool:
                raise ConfigError(f"{key}.enabled は真偽値が必要です")
        fix_max_rounds = values["fix"].get("max_rounds", 3)
        if type(fix_max_rounds) is not int or not 1 <= fix_max_rounds <= 3:
            raise ConfigError("fix.max_rounds は 1〜3 の整数が必要です")
        work_dirs = values.get("work_dirs", {})
        if not isinstance(work_dirs, dict) or any(
            key not in repos or not isinstance(path, str) or not path.strip()
            for key, path in work_dirs.items()
        ):
            raise ConfigError("work_dirs は対象リポジトリから作業フォルダへの対応が必要です")
        self.change_watch = _change_watch_config(values.get("change_watch"), repos)
        # change-watch を使うときは、接続先は change-watch の接続設定が持つ。
        self.gitlab_url = None if self.change_watch is not None else _gitlab_url(values)
        try:
            self.safe_outputs = SafeOutputs(values.get("safe_outputs", {}), repos)
        except ValueError as error:
            raise ConfigError(str(error)) from error
        self.repositories = repos
        self.label = values["label"]
        self.work_root = Path(values["work_root"])
        self.goalie_py = Path(values["goalie_py"])
        self.journal = Path(values["journal"])
        timeouts = values.get("stage_timeout_sec", {})
        if not isinstance(timeouts, dict) or set(timeouts) - STAGES or any(
            type(seconds) not in (int, float) or seconds <= 0
            or (isinstance(seconds, float) and not math.isfinite(seconds))
            for seconds in timeouts.values()
        ):
            raise ConfigError("stage_timeout_sec は工程ごとに正の秒数を指定してください")
        self.stage_timeouts = dict.fromkeys(STAGES, values["job_timeout_sec"]) | timeouts
        merge = values.get("merge", {})
        if not isinstance(merge, dict) or merge.get("mode", "manual") not in ("auto", "manual"):
            raise ConfigError('merge.mode は "auto" または "manual" が必要です')
        self.merge_mode = merge.get("mode", "manual")
        self.sensitive_paths = merge.get("sensitive_paths", [])
        if not isinstance(self.sensitive_paths, list) or any(
            not isinstance(pattern, str) or any(part in ("", ".", "..") for part in pattern.split("/"))
            or "\\" in pattern for pattern in self.sensitive_paths
        ):
            raise ConfigError("merge.sensitive_paths はリポジトリ相対の glob 配列が必要です")
        proposals = values.get("proposals", {})
        if not isinstance(proposals, dict):
            raise ConfigError("proposals はオブジェクトが必要です")
        self.proposal_limit = proposals.get("max_per_day", 0)
        directory = proposals.get("approval_dir")
        if type(self.proposal_limit) is not int or self.proposal_limit < 0:
            raise ConfigError("proposals.max_per_day は 0 以上の整数が必要です")
        if ((directory is not None or self.proposal_limit)
                and (not isinstance(directory, str) or not directory.strip())):
            raise ConfigError("proposals.approval_dir に承認専用の goalie フォルダを指定してください")
        self.proposal_queue = ProposalQueue(Path(directory).resolve()) if directory else None
        self.poll_interval_sec = values["poll_interval_sec"]
        self.max_concurrent = values["max_concurrent"]
        self.review_enabled = values["review"]["enabled"]
        self.fix_enabled = values["fix"]["enabled"]
        self.fix_max_rounds = fix_max_rounds
        self.work_dirs = work_dirs
        resolved_dirs = [os.path.normcase(self.work_dir(repo)) for repo in repos]
        if len(resolved_dirs) != len(set(resolved_dirs)):
            raise ConfigError("リポジトリの作業フォルダが重複しています")
        self.fingerprint = fingerprint or hashlib.sha256(
            json.dumps(values, sort_keys=True).encode()
        ).hexdigest()

    @classmethod
    def load(cls, path: Path) -> Config:
        try:
            raw = path.read_bytes()
            values = json.loads(raw)
        except (OSError, UnicodeError, ValueError) as error:
            raise ConfigError(f"設定を読み込めません: {path}") from error
        return cls(values, hashlib.sha256(raw).hexdigest())

    def work_dir(self, repo: str) -> Path:
        default = self.work_root / repo.rsplit("/", 1)[-1]
        return Path(self.work_dirs.get(repo, default)).resolve()


class Runner:
    def run(self, argv: list[str], cwd: Path | None = None, keep_token: bool = False) -> tuple[int, str, str]:
        env = {**os.environ, "GH_PROMPT_DISABLED": "1", "GIT_TERMINAL_PROMPT": "0"}
        # トークンはコントローラー自身の API 呼び出し専用で、Copilot アプリ側には渡さない。
        # change-watch は接続設定の ${GITLAB_TOKEN} から読むことがあるので、keep_token のときだけ残す。
        if not keep_token:
            env.pop("GITLAB_TOKEN", None)
            env.pop("GL_TOKEN", None)
        result = subprocess.run(
            argv, cwd=cwd, capture_output=True, encoding="utf-8", errors="replace",
            env=env,
        )
        return result.returncode, result.stdout, result.stderr


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class UrllibTransport:
    def __init__(self, gitlab_url, token):
        self.base_url = gitlab_url.rstrip("/") + "/api/v4"
        self.token = token
        self.opener = urllib.request.build_opener(_NoRedirect())

    def request(self, method, path, params=None, json_body=None):
        url = self.base_url + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        headers = {"PRIVATE-TOKEN": self.token, "Accept": "application/json"}
        data = None
        if json_body is not None:
            data = json.dumps(json_body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        try:
            request = urllib.request.Request(url, data=data, headers=headers, method=method)
            with self.opener.open(request, timeout=30) as response:
                return json.load(response)
        except urllib.error.HTTPError as error:
            error.close()
            raise GitLabError(f"GitLab API が HTTP {error.code} を返しました") from None
        except (OSError, ValueError):
            raise GitLabError("GitLab API への接続または応答の解析に失敗しました") from None


def pipeline_state(mr):
    status = ((mr or {}).get("head_pipeline") or {}).get("status")
    # GitLab のマージ条件では skipped パイプラインはマージを妨げない。
    if status in {"success", "skipped"}:
        return "success"
    if status in {"failed", "canceled"}:
        return "failure"
    return "pending"


def normalize_issue(issue):
    return {"number": issue["iid"], "title": issue["title"], "body": issue["description"] or "",
            "labels": [{"name": name} for name in issue["labels"]], "updatedAt": issue["updated_at"]}


def normalize_mr(mr):
    draft = mr.get("draft")
    if draft is None:
        draft = mr.get("work_in_progress")
    return {"number": mr["iid"], "url": mr["web_url"], "headRefOid": mr["sha"],
            "state": "OPEN", "isDraft": bool(draft)}


def render_diff(mr):
    if mr.get("overflow") or any(change.get("too_large") for change in mr["changes"]):
        raise GitLabError("差分が大きすぎて取得できません")
    return "".join(
        f'diff --git a/{change["old_path"]} b/{change["new_path"]}\n'
        + (change["diff"].rstrip("\n") + "\n" if change["diff"] else "")
        for change in mr["changes"]
    )


def matches_path(path, pattern):
    def match(parts, globs):
        if not globs:
            return not parts
        if globs[0] == "**":
            return any(match(parts[index:], globs[1:]) for index in range(len(parts) + 1))
        return bool(parts and fnmatchcase(parts[0], globs[0]) and match(parts[1:], globs[1:]))
    return match(path.split("/"), pattern.split("/"))


class GitLabWrites:
    def create_proposal_issue(self, repo, proposal, label):
        ident = proposal["id"]
        if self.safe_outputs is not None:
            self.safe_outputs.check("create_proposal_issue", repo, ident)
        marker = f"<!-- factory:proposal={ident} -->"
        for page in range(1, 51):
            issues = self._factory_request("GET", repo, "/issues", query={
                "search": ident, "in": "description", "per_page": 100, "page": page,
            })
            for issue in issues:
                if marker in (issue.get("description") or "").splitlines():
                    return issue["iid"]
            if len(issues) < 100:
                break
        else:
            raise GitLabError("提案 Issue の既存確認に失敗しました")
        body = {"title": proposal["title"], "description": f'{proposal["why"]}\n\n{marker}',
                "labels": label}
        return self._factory_request("POST", repo, "/issues", body=body)["iid"]

    def is_merged(self, repo, number, sha):
        with suppress(GitLabError):
            mr = self._factory_request("GET", repo, f"/merge_requests/{number}", kind="merge_requests")
            return mr.get("state") == "merged" and mr.get("sha") == sha
        return False

    def merge_if_eligible(self, repo, number, sha, patterns):
        path = f"/merge_requests/{number}"

        def get_mr(endpoint):
            return self._factory_request("GET", repo, path + endpoint, kind="merge_requests")

        mr = get_mr("")
        if mr.get("state") == "merged" and mr.get("sha") == sha:
            return None
        if mr.get("sha") != sha or mr.get("state") != "opened":
            return "MR の状態または head が変わりました"
        pipeline = mr.get("head_pipeline") or {}
        if pipeline.get("sha") != sha or pipeline.get("status") != "success":
            return "対象 head で CI の成功を確認できません"
        if mr.get("draft", mr.get("work_in_progress")):
            return "MR が Draft です"
        project = self._factory_request("GET", repo, "")
        if (project.get("merge_method") not in ("ff", "rebase_merge")
                or project.get("automatic_rebase_enabled", False)
                or project.get("allow_merge_on_skipped_pipeline", False)
                or project.get("only_allow_merge_if_pipeline_succeeds") is not True):
            return "GitLab 側で最新ブランチと CI 成功を強制できる設定を確認できません"
        target = mr.get("target_branch")
        if (not isinstance(target, str) or not target or not project.get("id")
                or mr.get("source_project_id") != project["id"] or mr.get("target_project_id") != project["id"]):
            return "同一プロジェクト内の対象ブランチを確認できません"
        branch_path = "/repository/branches/" + urllib.parse.quote(target, safe="")
        changes = get_mr("/changes") if patterns else mr
        refs = changes.get("diff_refs") or {}
        branch = self._factory_request("GET", repo, branch_path)
        target_sha = (branch.get("commit") or {}).get("id")
        if not target_sha or refs.get("head_sha") != sha or refs.get("base_sha") != target_sha:
            return "対象ブランチの最新コミットを取り込んだ差分を確認できません"
        if patterns:
            paths = changes.get("changes")
            if changes.get("overflow") is not False or not isinstance(paths, list) or any(
                change.get("too_large") or not all(isinstance(change.get(key), str) and change[key]
                                                  for key in ("old_path", "new_path"))
                for change in paths
            ):
                return "変更ファイルをすべて確認できません"
            if any(matches_path(change[key], pattern) for change in paths
                   for key in ("old_path", "new_path") for pattern in patterns):
                return "要確認ファイルが変更されています"
        current = get_mr("")
        pipeline = current.get("head_pipeline") or {}
        if (current.get("state") != "opened" or current.get("sha") != sha
                or current.get("target_branch") != target or pipeline.get("sha") != sha
                or pipeline.get("status") != "success"):
            return "マージ直前に MR または CI の状態が変わりました"
        if self.safe_outputs is not None:
            try:
                self.safe_outputs.check("merge_mr", repo, number)
            except PendingWrite:
                return "safe_outputs で自動マージが許可されていません"
        merged = self._factory_request("PUT", repo, path + "/merge",
                                       body={"sha": sha}, kind="merge_requests")
        return None if merged.get("state") == "merged" else "GitLab がマージ完了を返しませんでした"


class GitLabClient(GitLabWrites):
    def __init__(self, transport, safe_outputs=None):
        self.transport = transport
        self.safe_outputs = safe_outputs

    def _project_path(self, repo):
        return "/projects/" + urllib.parse.quote(repo, safe="")

    def _factory_request(self, method, repo, path, body=None, query=None, kind="issues"):
        return self.transport.request(method, self._project_path(repo) + path,
                                      params=query, json_body=body)

    def _get_all(self, path, params=None):
        per_page = 100
        items = []
        for page in range(1, 51):
            batch = self.transport.request(
                "GET", path, params={**(params or {}), "per_page": per_page, "page": page},
            )
            items.extend(batch)
            if len(batch) < per_page:
                break
        return items

    def list_factory_issues(self, repo, label):
        issues = self._get_all(self._project_path(repo) + "/issues",
                               params={"labels": label, "state": "opened"})
        return [normalize_issue(issue) for issue in issues]

    def set_progress_label(self, repo, number, progress):
        if progress is not None and progress not in PROGRESS:
            raise ValueError("不明な進捗ラベル")
        path = f"{self._project_path(repo)}/issues/{number}"
        current = self.transport.request("GET", path)["labels"]
        labels = [label for label in current if label not in PROGRESS or label == progress]
        if progress is not None and progress not in labels:
            labels.append(progress)
        if labels != current:
            self.transport.request("PUT", path, json_body={"labels": ",".join(labels)})

    def comment_issue(self, repo, number, body):
        if self.safe_outputs is not None:
            self.safe_outputs.check("comment_issue", repo, number)
        self.transport.request("POST", f"{self._project_path(repo)}/issues/{number}/notes",
                               json_body={"body": body})

    def comment_mr(self, repo, number, body):
        if self.safe_outputs is not None:
            self.safe_outputs.check("comment_mr", repo, number)
        self.transport.request("POST", f"{self._project_path(repo)}/merge_requests/{number}/notes",
                               json_body={"body": body})

    def mr_comment_exists(self, repo, number, marker):
        notes = self._get_all(f"{self._project_path(repo)}/merge_requests/{number}/notes")
        return any(marker in (note.get("body") or "") for note in notes)

    def find_review_comment(self, repo, mr, sha):
        notes = self._get_all(f"{self._project_path(repo)}/merge_requests/{mr}/notes")
        for note in notes:
            body = note.get("body") or ""
            if "<!-- factory:review " in body and f"sha={sha} -->" in body:
                return body
        return None

    def find_mr_by_head(self, repo, branch):
        mrs = self._get_all(self._project_path(repo) + "/merge_requests",
                            params={"source_branch": branch, "state": "opened"})
        mr = next((mr for mr in mrs if mr["state"] == "opened"), None)
        return None if mr is None else normalize_mr(mr)

    def mr_head_sha(self, repo, number, fresh=False):
        return self.transport.request("GET", f"{self._project_path(repo)}/merge_requests/{number}")["sha"]

    def mr_checks_state(self, repo, number, fresh=False):
        mr = self.transport.request("GET", f"{self._project_path(repo)}/merge_requests/{number}")
        return pipeline_state(mr)

    def mr_diff(self, repo, number):
        mr = self.transport.request("GET", f"{self._project_path(repo)}/merge_requests/{number}/changes")
        return render_diff(mr)

    def create_draft_mr(self, repo, head, title, body, label, *, draft=True):
        if draft and not title.startswith("Draft:"):
            title = f"Draft: {title}"
        mr = self.transport.request("POST", self._project_path(repo) + "/merge_requests",
                                    json_body={"source_branch": head, "target_branch": self.default_branch(repo),
                                               "title": title, "description": body, "labels": label})
        return mr["iid"]

    def default_branch(self, repo):
        return self.transport.request("GET", self._project_path(repo))["default_branch"]


class ChangeWatchGitLabClient(GitLabWrites):
    """GitLab の読み取りと書き込みを change-watch に任せる。

    Issue と MR の一覧は change-watch の取得元の姿（問い合わせの予定・間隔・失敗の待ちは change-watch の設定が決め、
    同じ取得元を見るほかのワークフローと問い合わせを分け合う）。MR の CI は取得元の item（MR 1 件）を ci_max_age_sec の
    あいだ使い回す。書き込みは change-watch call で同じ接続・同じ要求の間隔で送り、応答を取得元の姿に入れる（--record）。"""

    def __init__(self, runner, settings, label, safe_outputs=None):
        self.runner = runner
        self.safe_outputs = safe_outputs
        self.base = [*settings["command"], "--config", settings["config"],
                     "--connections", settings["connections"]]
        self.sources = settings["sources"]
        self.ci_max_age = settings["ci_max_age_sec"]
        self.label = label
        self.labels = {}
        self.default_branches = {}

    def _run(self, *args, parse=True):
        code, out, err = self.runner.run([*self.base, *args], keep_token=True)
        if code != 0:
            lines = [line for line in (err or "").splitlines() if line.strip()]
            detail = lines[-1][:300] if lines else ""
            raise GitLabError(f"change-watch {args[0]} が終了コード {code} で終わりました: {detail}".rstrip(": "))
        if not parse:
            return None
        out = (out or "").strip()
        if not out:
            return None
        try:
            return json.loads(out)
        except ValueError:
            raise GitLabError(f"change-watch {args[0]} の出力を解析できません") from None

    def _source(self, repo, kind):
        return self.sources[repo][kind]

    def _project(self, repo):
        return "/api/v4/projects/" + urllib.parse.quote(repo, safe="")

    def _call(self, method, repo, path, body=None, query=None, kind="issues", record=False):
        args = ["call", method, self._project(repo) + path, "--source", self._source(repo, kind)]
        for key, value in (query or {}).items():
            args += ["--query", f"{key}={value}"]
        if record:
            args.append("--record")
        if body is None:
            return self._run(*args)
        # 本文（レビュー結果など）はコマンド行の長さの上限を超えうるので、ファイルで渡す。
        handle, name = tempfile.mkstemp(prefix="factory-", suffix=".json")
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as stream:
                json.dump(body, stream, ensure_ascii=False)
            return self._run(*args, "--json-file", name)
        finally:
            with suppress(OSError):
                os.unlink(name)

    def _factory_request(self, method, repo, path, body=None, query=None, kind="issues"):
        return self._call(method, repo, path, body=body, query=query, kind=kind,
                          record=(method == "POST" and path == "/issues"))

    def list_factory_issues(self, repo, label):
        records = self._run("get", "--source", self._source(repo, "issues")) or []
        issues = [issue for issue in records
                  if issue.get("state") == "opened" and label in (issue.get("labels") or [])]
        for issue in issues:
            self.labels[(repo, issue["iid"])] = list(issue["labels"])
        return [normalize_issue(issue) for issue in issues]

    def set_progress_label(self, repo, number, progress):
        if progress is not None and progress not in PROGRESS:
            raise ValueError("不明な進捗ラベル")
        current = self.labels.get((repo, number))
        if current is not None:
            wanted = [label for label in current if label not in PROGRESS or label == progress]
            if progress is not None and progress not in wanted:
                wanted.append(progress)
            if wanted == current:
                return
        # 付け外しだけを送る。手元の姿が古くても、人が付けたほかのラベルを上書きしない。
        body = {"remove_labels": ",".join(label for label in PROGRESS if label != progress)}
        if progress is not None:
            body["add_labels"] = progress
        issue = self._call("PUT", repo, f"/issues/{number}", body=body, record=True)
        if isinstance(issue, dict) and isinstance(issue.get("labels"), list):
            self.labels[(repo, number)] = list(issue["labels"])

    def comment_issue(self, repo, number, body):
        if self.safe_outputs is not None:
            self.safe_outputs.check("comment_issue", repo, number)
        self._call("POST", repo, f"/issues/{number}/notes", body={"body": body})

    def comment_mr(self, repo, number, body):
        if self.safe_outputs is not None:
            self.safe_outputs.check("comment_mr", repo, number)
        self._call("POST", repo, f"/merge_requests/{number}/notes", body={"body": body}, kind="merge_requests")

    def _notes(self, repo, number):
        for page in range(1, 51):
            notes = self._call("GET", repo, f"/merge_requests/{number}/notes",
                               query={"per_page": 100, "page": page}, kind="merge_requests") or []
            yield from notes
            if len(notes) < 100:
                return

    def mr_comment_exists(self, repo, number, marker):
        return any(marker in (note.get("body") or "") for note in self._notes(repo, number))

    def find_review_comment(self, repo, mr, sha):
        for note in self._notes(repo, mr):
            body = note.get("body") or ""
            if "<!-- factory:review " in body and f"sha={sha} -->" in body:
                return body
        return None

    def find_mr_by_head(self, repo, branch):
        records = self._run("get", "--source", self._source(repo, "merge_requests")) or []
        mr = next((mr for mr in records
                   if mr.get("source_branch") == branch and mr.get("state") == "opened"), None)
        return None if mr is None else normalize_mr(mr)

    def _mr(self, repo, number, fresh):
        if fresh:
            # 投稿直前の照合では、通信失敗時に古い姿を返す item を使わない。
            mr = self._call("GET", repo, f"/merge_requests/{number}", kind="merge_requests")
        else:
            mr = self._run("item", "--source", self._source(repo, "merge_requests"), str(number),
                           "--max-age", str(self.ci_max_age))
        if not isinstance(mr, dict):
            raise GitLabError(f"MR !{number} を取得できません")
        return mr

    def mr_head_sha(self, repo, number, fresh=False):
        return self._mr(repo, number, fresh)["sha"]

    def mr_checks_state(self, repo, number, fresh=False):
        return pipeline_state(self._mr(repo, number, fresh))

    def mr_diff(self, repo, number):
        return render_diff(self._call("GET", repo, f"/merge_requests/{number}/changes", kind="merge_requests"))

    def create_draft_mr(self, repo, head, title, body, label, *, draft=True):
        if draft and not title.startswith("Draft:"):
            title = f"Draft: {title}"
        mr = self._call("POST", repo, "/merge_requests", kind="merge_requests", record=True,
                        body={"source_branch": head, "target_branch": self.default_branch(repo),
                              "title": title, "description": body, "labels": label})
        return mr["iid"]

    def default_branch(self, repo):
        if repo not in self.default_branches:
            self.default_branches[repo] = self._call("GET", repo, "")["default_branch"]
        return self.default_branches[repo]


class JobOutcome(NamedTuple):
    kind: str
    body: str = ""


class GoalieClient:
    def __init__(self, runner: Runner, goalie_py: Path):
        self.runner = runner
        self.goalie_py = goalie_py

    def submit(self, work_dir, prompt_file, name):
        try:
            code, stdout, _ = self.runner.run(
                [sys.executable, str(self.goalie_py), "job", "run", "--dir", str(work_dir),
                 "--prompt-file", str(prompt_file), "--name", name, "--no-wait"], None,
            )
        except OSError as error:
            raise GoalieError("goalie を起動できません") from error
        if code == 2:
            raise GoalieUsageError("goalie が終了コード 2 を返しました")
        if code:
            raise GoalieError(f"goalie が終了コード {code} を返しました")
        job_id = stdout.strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]+", job_id):
            raise GoalieError("goalie の出力から job_id を取得できません")
        return job_id

    def job_present(self, work_dir, job_id):
        box = work_dir / ".copilot-jobs"
        return any((box / state / f"{job_id}.md").is_file()
                   for state in ("pending", "running", "dispatched"))

    def find_job_by_name(self, work_dir, job_name, excluded_job_ids=()):
        box = work_dir / ".copilot-jobs"
        for state in ("pending", "running", "dispatched", "results", "done"):
            for path in (box / state).glob("*"):
                if (path.stem.endswith(f"-{job_name}") and path.stem not in excluded_job_ids
                        and path.is_file()):
                    try:
                        return path.stem, path.stat().st_mtime
                    except FileNotFoundError:
                        continue
        return None

    def poll_job(self, work_dir, job_id, submitted_at, timeout_sec, now):
        box = work_dir / ".copilot-jobs"
        filename = f"{job_id}.md"
        result = box / "results" / filename
        pending = box / "pending" / filename
        withdrawn = box / "tmp" / f"{job_id}.withdrawn.md"
        timed_out = now - submitted_at >= timeout_sec

        def read_result():
            try:
                lines = result.read_text(encoding="utf-8").splitlines()
            except FileNotFoundError:
                return None
            header = lines[0].strip() if lines else ""
            if header in ("status: ok", "status: failed"):
                return JobOutcome(header.split()[1], "\n".join(lines[2:]))
            return JobOutcome("missing" if timed_out else "pending")

        outcome = read_result()
        if outcome is not None:
            return outcome
        if pending.is_file():
            if not timed_out:
                return JobOutcome("pending")
            withdrawn.parent.mkdir(parents=True, exist_ok=True)
            try:
                pending.replace(withdrawn)
            except FileNotFoundError:
                # アプリが先に依頼を取得した場合は残りの状態を照合する。
                pass
            else:
                return JobOutcome("not_picked")
        if any((box / state / filename).is_file() for state in ("running", "dispatched")):
            return read_result() or JobOutcome("not_finished" if timed_out else "pending")
        return read_result() or JobOutcome("not_picked" if withdrawn.is_file() else "missing")


class GitClient:
    def __init__(self, runner: Runner, safe_outputs=None):
        self.runner = runner
        self.safe_outputs = safe_outputs

    def _run(self, work_dir, *args, allowed=(0,)):
        try:
            code, stdout, _ = self.runner.run(["git", *args], work_dir)
        except OSError as error:
            raise GitError(f"git {args[0]} を起動できません") from error
        if code not in allowed:
            raise GitError(f"git {args[0]} が終了コード {code} を返しました")
        return code, stdout

    def fetch(self, work_dir):
        self._run(work_dir, "fetch", "origin")

    def branch_exists(self, work_dir, branch):
        return self._run(work_dir, "show-ref", "--verify", "--quiet", f"refs/heads/{branch}",
                         allowed=(0, 1))[0] == 0

    def commits_ahead(self, work_dir, base, branch):
        return int(self._run(work_dir, "rev-list", "--count", f"{base}..{branch}")[1])

    def branch_head(self, work_dir, branch):
        return self._run(work_dir, "rev-parse", branch)[1].strip()

    def tracked_dirty(self, work_dir):
        return bool(self._run(work_dir, "status", "--porcelain", "--untracked-files=no")[1].strip())

    def push(self, work_dir, branch, *, repository=None):
        if self.safe_outputs is not None and self.safe_outputs.enabled:
            try:
                _, urls = self._run(work_dir, "remote", "get-url", "--push", "--all", "origin")
            except GitError:
                urls = ""
            self.safe_outputs.check("push", repository, branch, push_urls=urls.removesuffix("\n").split("\n"))
            ref = f"refs/heads/{branch}"
            self._run(work_dir, "-c", "remote.origin.mirror=false", "-c", "push.pushOption=",
                      "push", "-u", "--no-follow-tags", "--recurse-submodules=no", "origin", f"{ref}:{ref}")
        else:
            self._run(work_dir, "push", "-u", "origin", branch)


def iso_time(now):
    return datetime.fromtimestamp(now, timezone.utc).isoformat()


def label_names(issue):
    return {label["name"] for label in issue["labels"]}


def issue_progress(issue):
    names = label_names(issue)
    return next((label for label in PROGRESS if label in names), None)


def issue_branch(number):
    return f"factory/issue-{number}"


def parse_verdict(body):
    for line in body.splitlines():
        if (line.strip() == "FACTORY-VERDICT: major"
                or re.match(r"^\s*(?:[-*+]\s+|\d+[.)]\s+)?\[(?:重要|重大)\]", line)):
            return "major"
    return "clear"


def review_progress(verdict, specialists_complete):
    return "factory:reviewed" if verdict == "clear" and specialists_complete else "factory:failed"


def format_review_comment(run_id, sha, body):
    verdict = "重大な指摘あり" if parse_verdict(body) == "major" else "重大な指摘なし"
    report = "\n".join(line for line in body.splitlines()
                       if not line.lstrip().startswith("FACTORY-VERDICT:")).strip()
    return (f"<!-- factory:review run={run_id} sha={sha} -->\n"
            "## ファクトリーレビュー結果\n\n"
            f"対象リビジョン: `{sha}`\n判定: {verdict}\n\n{report}\n")


class Journal:
    def __init__(self, path, clock):
        self.path = path
        self.clock = clock
        self.events = []

    def load(self):
        try:
            raw = self.path.read_bytes()
        except FileNotFoundError:
            raw = b""
        self.events = [json.loads(line) for line in raw.splitlines() if line.strip()]

    def record(self, event, **fields):
        entry = dict(at=iso_time(self.clock()), repository=None, target_type=None, target=None,
                     transition="none", input_revision=None, run_id=None, job_name=None,
                     event=event, exit_code=None, reason=None, mr=None)
        entry.update(fields)
        with self.path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(entry, ensure_ascii=False) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        self.events.append(entry)
        return entry

    def unresolved(self):
        runs = {}
        for event in self.events:
            run_id = event["run_id"]
            if event["event"] == "run_started":
                runs[run_id] = event.copy()
            elif event["event"] == "job_submitted" and run_id in runs:
                runs[run_id].update(job_id=event["job_id"], submitted_at=event["submitted_at"])
            elif event["event"] == "job_finished":
                runs.pop(run_id, None)
        return list(runs.values())

    def last_for_key(self, key, events=None):
        return next((entry for entry in reversed(self.events)
                     if entry.get("idempotency_key") == key
                     and (events is None or entry["event"] in events)), None)

    def last_sha(self, repo, issue):
        for entry in reversed(self.events):
            if entry["repository"] != repo or entry.get("issue", entry["target"]) != issue:
                continue
            if entry["event"] in ("mr_created", "review_posted", "ci_failed", "ci_passed", "fix_applied"):
                return entry["input_revision"]
            if (entry["event"] == "job_finished" and entry["transition"] == "review"
                    and entry["reason"] not in ("stale_revision", "not_picked", "goalie_usage")):
                return entry["input_revision"]
        return None

    def fix_rounds(self, repo, issue):
        return sum(entry["event"] == "job_finished" and entry["transition"] == "fix"
                   and entry["repository"] == repo and entry.get("issue") == issue
                   and entry.get("exit_code") in (0, 1)
                   for entry in self.events)

    def held(self, fingerprint):
        latest = next((entry for entry in reversed(self.events)
                       if entry["event"] in ("hold_set", "hold_cleared")), None)
        return (latest is not None and latest["event"] == "hold_set"
                and (fingerprint is None or latest["config_fingerprint"] == fingerprint))


@contextmanager
def poll_lock(path, clock):
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        try:
            stat = path.stat()
        except FileNotFoundError:
            stat = None
        if stat is not None and clock() - stat.st_mtime <= 3600:
            yield False
            return
        try:
            if stat is not None and path.stat() == stat:
                path.unlink()
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileNotFoundError:
            with poll_lock(path, clock) as acquired:
                yield acquired
            return
        except FileExistsError:
            yield False
            return
    token = json.dumps({"pid": os.getpid(), "at": iso_time(clock()), "token": uuid.uuid4().hex})
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(token)
        yield True
    finally:
        try:
            if path.read_text(encoding="utf-8") == token:
                path.unlink()
        except FileNotFoundError:
            pass


class Controller:
    def __init__(self, config, gitlab, goalie, git, clock=time.time):
        self.config = config
        self.gitlab = gitlab
        self.goalie = goalie
        self.git = git
        self.clock = clock
        self.journal = Journal(config.journal, clock)

    def poll(self, *, propose=False):
        self.config.work_root.mkdir(parents=True, exist_ok=True)
        with poll_lock(self.config.work_root / "factory.lock", self.clock) as acquired:
            if not acquired:
                print("他の poll が実行中です")
                return
            self.journal.path.parent.mkdir(parents=True, exist_ok=True)
            self.journal.load()
            self.journal.record("cycle_started")
            code = 1
            run = None
            issue_context = {}
            try:
                if self.journal.held(None) and not self.journal.held(self.config.fingerprint):
                    self.journal.record("hold_cleared", reason="config_changed")
                recovered = set()
                for run in self.journal.unresolved():
                    if self._recover(run):
                        recovered.add((run["repository"], run["issue"]))
                run = None
                self._apply_proposal_decisions()
                for repo in self.config.repositories:
                    for issue in self.gitlab.list_factory_issues(repo, self.config.label):
                        if (repo, issue["number"]) not in recovered:
                            issue_context = {"repository": repo, "issue": issue["number"]}
                            self._advance(repo, issue)
                            issue_context = {}
                if propose:
                    self._start_proposal()
                code = 0
            except PendingWrite as error:
                code = SAFE_OUTPUT_EXIT_CODE
                fields = error.fields
                run = error.run or run
                context = ({key: run[key] for key in ("run_id", "job_name", "transition")}
                           if run else {})
                if run and "job_id" in run:
                    context["job_id"] = run["job_id"]
                key = ["safe_output", self.config.fingerprint, context.get("run_id"), *fields.values()]
                if not self.journal.last_for_key(key, {"safe_output_pending"}):
                    source = run or issue_context
                    if source.get("issue") is not None:
                        context["issue"] = source["issue"]
                    if not fields["repository"] and source:
                        fields = fields | {"repository": source.get("repository")}
                    self.journal.record("safe_output_pending", **fields, **context, exit_code=code,
                                        idempotency_key=key)
                raise
            except Exception as error:
                # 外部コマンドの出力、プロンプト、差分などはジャーナルに含めない。
                reason = str(error) if isinstance(error, (GitLabError, GitError, GoalieError)) else type(error).__name__
                self.journal.record("error", exit_code=1, reason=reason)
                raise
            finally:
                self.journal.record("cycle_finished", exit_code=code)

    def _run_event(self, event, run, **extra):
        fields = {key: run[key] for key in (
            "repository", "target_type", "target", "issue", "transition", "input_revision",
            "run_id", "job_name", "mr", "idempotency_key", "work_dir",
        )}
        for key in ("job_id", "specialist_review", "proposal_id", "role", "proposal_sequence"):
            if key in run:
                fields[key] = run[key]
        fields.update(extra)
        self.journal.record(event, **fields)

    def _label(self, repo, issue, progress, run=None):
        self.gitlab.set_progress_label(repo, issue, progress)
        if run is None:
            self.journal.record("label_changed", repository=repo, target_type="issue",
                                target=issue, label=progress)
        else:
            self._run_event("label_changed", run, label=progress)

    def _fail(self, repo, issue, message, run):
        self._label(repo, issue, "factory:failed", run)
        self.gitlab.comment_issue(repo, issue, message)

    def _recover(self, run):
        repo, issue = run["repository"], run["issue"]
        review = run["transition"] == "review"
        fix = run["transition"] == "fix"
        mr = run["mr"]
        work_dir = Path(run["work_dir"])
        if self._milestone(run, "hold_set"):
            self._report_goalie_usage(run)
            return True
        if "job_id" not in run:
            excluded_job_ids = {
                entry["job_id"] for entry in self.journal.events
                if entry["event"] == "job_submitted" and entry["run_id"] != run["run_id"]
                and entry["job_name"] == run["job_name"] and entry["work_dir"] == run["work_dir"]
            }
            found = self.goalie.find_job_by_name(work_dir, run["job_name"], excluded_job_ids)
            if found is None and run["transition"] == "proposal":
                self._run_event("job_finished", run, exit_code=1, reason="interrupted_before_submit")
                return True
            if found is None:
                reason = "interrupted_before_submit"
                self._fail(repo, issue, "ファクトリーの依頼投入が中断されました。受け箱を確認してください。", run)
                self._run_event("job_finished", run, exit_code=None if fix else 1, reason=reason)
                return True
            job_id, submitted_at = found
            run.update(job_id=job_id, submitted_at=submitted_at)
            self._run_event("job_submitted", run, submitted_at=submitted_at)

        outcome = self.goalie.poll_job(work_dir, run["job_id"],
                                       run["submitted_at"], self.config.stage_timeouts[run["transition"]], self.clock())
        kind = outcome.kind
        if kind == "pending":
            return False
        code = {"ok": 0, "failed": 1, "not_picked": 3, "not_finished": 4, "missing": None}[kind]
        reason = kind
        if run["transition"] == "proposal":
            if kind == "ok":
                reason = self._publish_proposal(run, outcome.body)
                code = 1 if reason == "invalid_proposal" else 0
            self._run_event("job_finished", run, exit_code=code, reason=reason)
            return True
        if kind == "ok":
            if review:
                saved = self._milestone(run, "review_posted")
                if saved:
                    verdict = saved["verdict"]
                    complete = saved.get("specialists_complete", False)
                else:
                    sha = run["input_revision"]
                    # 投稿の直前は、使い回した姿ではなくいまの MR で確かめる。
                    head = self.gitlab.mr_head_sha(repo, mr, fresh=True)
                    if head != sha:
                        self._label(repo, issue, "factory:mr-open", run)
                        self._run_event("job_finished", run, exit_code=code, reason="stale_revision")
                        return True
                    checks = self.gitlab.mr_checks_state(repo, mr, fresh=True)
                    if self.gitlab.mr_head_sha(repo, mr, fresh=True) != sha:
                        self._label(repo, issue, "factory:mr-open", run)
                        self._run_event("job_finished", run, exit_code=code, reason="stale_revision")
                        return True
                    if checks == "pending":
                        if self.clock() - run["submitted_at"] < self.config.stage_timeouts["review"]:
                            return False
                        self._fail(repo, issue, "レビュー投稿前の CI 待ちが時間上限に達しました。", run)
                        self._run_event("job_finished", run, exit_code=4, reason="ci_timeout")
                        return True
                    if checks == "failure":
                        self._ci_failed(repo, issue, mr, sha)
                        self._run_event("job_finished", run, exit_code=code, reason="ci_failed")
                        return True
                    comment = format_review_comment(run["run_id"], sha, outcome.body)
                    marker = comment.split("\n", 1)[0]
                    if not self.gitlab.mr_comment_exists(repo, mr, marker):
                        self.gitlab.comment_mr(repo, mr, comment)
                    verdict = parse_verdict(outcome.body)
                    sections = set(outcome.body.splitlines())
                    complete = (run.get("specialist_review") is True
                                and "FACTORY-VERDICT: clear" in sections
                                and all(f"### {role}" in sections for role in SPECIALISTS.values()))
                    self._run_event("review_posted", run, verdict=verdict, specialists_complete=complete)
                self._label(repo, issue, review_progress(verdict, complete), run)
            elif fix:
                reason = self._apply_fix(run)
            else:
                reason = self._apply_implementation(run)
        elif kind == "not_picked":
            progress = {"review": "factory:mr-open", "fix": "factory:failed"}.get(run["transition"])
            self._label(repo, issue, progress, run)
        elif kind == "failed":
            summary = outcome.body.strip()[:1000]
            task = {"review": "レビュー", "fix": "修正", "implement": "実装"}[run["transition"]]
            self._fail(repo, issue, f"ファクトリーの{task}に失敗しました。\n\n{summary}".rstrip(), run)
        else:
            self._fail(repo, issue,
                       "依頼が残っている可能性があるため再投入しません。受け箱を確認してください。", run)
        self._run_event("job_finished", run, exit_code=code, reason=reason)
        return True

    def _milestone(self, run, event):
        return next((entry for entry in reversed(self.journal.events)
                     if entry["run_id"] == run["run_id"] and entry["event"] == event), None)

    def _apply_implementation(self, run):
        repo, issue = run["repository"], run["issue"]
        if not self._milestone(run, "mr_created"):
            work_dir = Path(run["work_dir"])
            self.git.fetch(work_dir)
            branch = issue_branch(issue)
            failure = None
            if not self.git.branch_exists(work_dir, branch):
                failure = f"ブランチ `{branch}` が見つかりません。"
            elif self.git.commits_ahead(work_dir, f"origin/{self.gitlab.default_branch(repo)}", branch) <= 0:
                failure = f"ブランチ `{branch}` に既定ブランチより先のコミットがありません。"
            elif self.git.tracked_dirty(work_dir):
                failure = "追跡対象のファイルに未コミットの変更があります。"
            if failure:
                self._fail(repo, issue, f"実装成果の検証に失敗しました。{failure}", run)
                return "invalid_implementation"
            existing = self.gitlab.find_mr_by_head(repo, branch)
            if existing:
                mr = existing["number"]
            else:
                self.git.push(work_dir, branch, repository=repo)
                mr = self.gitlab.create_draft_mr(
                    repo, branch, f"Factory: #{issue}",
                    f"Closes #{issue}\n\n<!-- factory:issue={issue} -->\n", self.config.label,
                    **({"draft": False} if self.config.merge_mode == "auto" else {}),
                )
            sha = self.gitlab.mr_head_sha(repo, mr)
            self._run_event("mr_created", run, input_revision=sha, mr=mr)
        self._label(repo, issue, "factory:mr-open", run)
        return "ok"

    def _ci_failed(self, repo, issue, mr, sha):
        key = [repo, mr, "ci", sha]
        if not self.journal.last_for_key(key, {"ci_failed"}):
            note = f"コミット `{sha}` の CI チェックに失敗しました。"
            if self.config.merge_mode == "auto":
                marker = f"<!-- factory:merge-manual sha={sha} -->"
                if not self.gitlab.mr_comment_exists(repo, mr, marker):
                    self.gitlab.comment_mr(repo, mr, f"{marker}\n手動マージに回しました。{note}")
            else:
                self.gitlab.comment_mr(repo, mr, note)
            self.journal.record("ci_failed", repository=repo, target_type="mr", target=mr,
                                issue=issue, transition="ci", input_revision=sha, mr=mr,
                                idempotency_key=key)
        self._label(repo, issue, "factory:failed")

    def _apply_fix(self, run):
        repo, issue = run["repository"], run["issue"]
        if not self._milestone(run, "fix_applied"):
            work_dir = Path(run["work_dir"])
            branch = issue_branch(issue)
            self.git.fetch(work_dir)
            failure = None
            if not self.git.branch_exists(work_dir, branch):
                failure = f"ブランチ `{branch}` が見つかりません。"
            elif self.git.tracked_dirty(work_dir):
                failure = "追跡対象のファイルに未コミットの変更があります。"
            else:
                sha = self.git.branch_head(work_dir, branch)
                if sha == run["input_revision"]:
                    failure = f"ブランチ `{branch}` に新しいコミットがありません。"
            if failure:
                self._fail(repo, issue, f"修正成果の検証に失敗しました。{failure}", run)
                return "invalid_fix"
            self.git.push(work_dir, branch, repository=repo)
            self._run_event("fix_applied", run, input_revision=sha)
        self._label(repo, issue, "factory:mr-open", run)
        return "ok"

    def _advance_fix(self, repo, issue, mr, sha, work_dir, can_submit):
        number = issue["number"]
        key = [repo, mr, "fix", sha]
        if self.journal.last_for_key(key, {"fix_applied"}):
            self._start(repo, issue, "fix", sha, work_dir, mr)
        elif self.journal.fix_rounds(repo, number) >= self.config.fix_max_rounds:
            self._escalate_fix(repo, number, mr, sha)
        elif can_submit:
            finished = self.journal.last_for_key(key, {"job_finished"})
            if not finished or finished["reason"] in ("not_picked", "goalie_usage"):
                self._start(repo, issue, "fix", sha, work_dir, mr)

    def _escalate_fix(self, repo, issue, mr, sha):
        key = [repo, mr, "fix-escalation", sha]
        if self.journal.last_for_key(key, {"fix_escalated"}):
            return
        marker = f"<!-- factory:fix-escalated sha={sha} -->"
        if not self.gitlab.mr_comment_exists(repo, mr, marker):
            review = self.gitlab.find_review_comment(repo, mr, sha)
            if review is None:
                review = "レビュー結果を取得できませんでした。MR のレビューコメントを確認してください。"
            self.gitlab.comment_mr(
                repo, mr, f"{marker}\n## ファクトリーの修正を停止しました\n\n"
                f"往復回数が上限（{self.config.fix_max_rounds} 回）に達しました。"
                "自動修正を停止したため、人による対応をお願いします。\n\n"
                f"対象リビジョン: `{sha}`\n\n{review}",
            )
        self.journal.record("fix_escalated", repository=repo, target_type="mr", target=mr,
                            issue=issue, transition="fix", input_revision=sha, mr=mr,
                            idempotency_key=key)

    def _orphan_jobs(self):
        seen = set()
        for entry in self.journal.events:
            if entry["event"] != "job_finished" or entry["reason"] not in ("not_finished", "missing"):
                continue
            directory = Path(entry["work_dir"])
            key = (directory, entry["job_id"])
            if key not in seen and self.goalie.job_present(*key):
                seen.add(key)
                yield entry

    def _remaining_jobs(self, repo, issue):
        return any((entry["repository"], entry["issue"]) == (repo, issue)
                   for entry in self._orphan_jobs())

    def _can_submit(self, work_dir, unresolved):
        if self.journal.held(self.config.fingerprint):
            return False
        active = [*unresolved, *self._orphan_jobs()]
        return (len(active) < self.config.max_concurrent
                and all(Path(run["work_dir"]) != work_dir for run in active))

    def _specialist(self, role):
        return (HERE / "tasks" / f"{role}.md").read_text(encoding="utf-8").strip()

    def _start_proposal(self):
        queue = self.config.proposal_queue
        if not self.config.proposal_limit:
            return
        if not queue.initialized():
            raise ConfigError("承認用 goalie フォルダを初期化してください")
        starts = [entry for entry in self.journal.events
                  if entry["event"] == "run_started" and entry["transition"] == "proposal"]
        today = iso_time(self.clock())[:10]
        if sum(entry["at"][:10] == today for entry in starts) >= self.config.proposal_limit:
            return
        repositories = self.config.repositories
        roles = list(SPECIALISTS)
        unresolved = self.journal.unresolved()
        first = starts[-1]["proposal_sequence"] + 1 if starts else 0
        for index in range(first, first + len(repositories)):
            repo_index = index % len(repositories)
            repo = repositories[repo_index]
            work_dir = self.config.work_dir(repo)
            if self._can_submit(work_dir, unresolved):
                break
        else:
            return
        role = roles[(index // len(repositories) + repo_index) % len(roles)]
        run_id = uuid.uuid4().hex[:12]
        ident = f"pfactory{run_id}"
        requests = work_dir / ".factory" / "requests"
        requests.mkdir(parents=True, exist_ok=True)
        prompt = requests / f"{run_id}.md"
        template = (HERE / "tasks" / "proposal.md").read_text(encoding="utf-8")
        prompt.write_text(template.replace("{{REPO}}", repo).replace("{{SPECIALIST}}", self._specialist(role)),
                          encoding="utf-8")
        run = dict(repository=repo, target_type="proposal", target=ident, issue=None,
                   transition="proposal", input_revision=None, run_id=run_id, job_name=f"factory-{ident}",
                   mr=None, idempotency_key=[repo, ident], work_dir=str(work_dir), proposal_id=ident,
                   role=role, proposal_sequence=index)
        self._run_event("run_started", run)
        self._submit(run, prompt)

    def _publish_proposal(self, run, body):
        if self._milestone(run, "proposal_queued"):
            return "ok"
        queue = self.config.proposal_queue
        if queue is None:
            return "proposal_queue_disabled"
        try:
            row = proposal_from_result(body, run["proposal_id"], run["at"])
        except ValueError:
            return "invalid_proposal"
        if row is None:
            return "no_proposal"
        queue.publish(row)
        self._run_event("proposal_queued", run, proposal_hash=proposal_digest(row),
                        approval_dir=str(queue.directory))
        return "ok"

    def _proposal_records(self):
        queue = self.config.proposal_queue
        if queue is None:
            return
        completed = {entry["proposal_id"] for entry in self.journal.events
                     if entry["event"] == "proposal_issue_created"}
        for entry in self.journal.events:
            if (entry["event"] == "proposal_queued" and entry["proposal_id"] not in completed
                    and entry["approval_dir"] == str(queue.directory)):
                try:
                    row = queue.read(entry["proposal_id"])
                except (OSError, ValueError):
                    row = {}
                yield entry, row

    def _apply_proposal_decisions(self):
        for entry, row in self._proposal_records():
            repo = entry["repository"]
            if repo not in self.config.repositories or not isinstance(row, dict):
                continue
            decision = row.get("decision")
            if (row.get("status") != "approved" or row.get("auto") or not isinstance(decision, dict)
                    or not all(isinstance(decision.get(key), str) and decision[key].strip()
                               for key in ("at", "by", "reason"))
                    or proposal_digest(row) != entry["proposal_hash"]):
                continue
            number = self.gitlab.create_proposal_issue(repo, row, self.config.label)
            self._run_event("proposal_issue_created", entry, issue=number)

    def _automatic_merge(self, repo, issue, mr, sha):
        key = [repo, mr, "merge", sha]
        if self.journal.last_for_key(key, {"merge_succeeded", "merge_manual"}):
            return
        marker = f"<!-- factory:merge-manual sha={sha} -->"
        review = self.journal.last_for_key([repo, mr, "review", sha], {"review_posted"})
        noted = self.gitlab.mr_comment_exists(repo, mr, marker)
        if noted:
            reason = "既に手動マージへ引き継ぎ済みです"
        elif review and review["verdict"] == "major":
            reason = "[重要] のレビュー指摘が残っています"
        elif not (self.config.review_enabled and review and review.get("specialists_complete")):
            reason = "この head に対する5役のレビュー完了を確認できません"
        else:
            try:
                reason = self.gitlab.merge_if_eligible(repo, mr, sha, self.config.sensitive_paths)
            except GitLabError:
                if self.gitlab.is_merged(repo, mr, sha):
                    reason = None
                else:
                    reason = "GitLab API が確認またはマージを完了できませんでした"
        if reason and not noted:
            self.gitlab.comment_mr(repo, mr, f"{marker}\n手動マージに回しました。{reason}。")
        self.journal.record("merge_manual" if reason else "merge_succeeded", repository=repo,
                            target_type="mr", target=mr, issue=issue, mr=mr, transition="merge",
                            input_revision=sha, idempotency_key=key, reason=reason)

    def _advance(self, repo, issue):
        number = issue["number"]
        if self.config.label not in label_names(issue):
            return
        unresolved = self.journal.unresolved()
        if any((run["repository"], run["issue"]) == (repo, number) for run in unresolved):
            return
        progress = issue_progress(issue)
        work_dir = self.config.work_dir(repo)
        can_submit = self._can_submit(work_dir, unresolved)
        if progress in (None, "factory:implementing"):
            mr = self.gitlab.find_mr_by_head(repo, issue_branch(number))
            if mr:
                if not any(entry["event"] == "mr_created" and entry["repository"] == repo
                           and entry.get("issue", entry["target"]) == number
                           for entry in self.journal.events):
                    self.journal.record("mr_created", repository=repo, target_type="issue",
                                        target=number, issue=number, transition="implement",
                                        input_revision=mr["headRefOid"], mr=mr["number"])
                self._label(repo, number, "factory:mr-open")
            elif can_submit:
                self._start(repo, issue, "implement", issue["updatedAt"], work_dir)
            return
        if progress == "factory:in-review":
            self._label(repo, number, "factory:mr-open")
            return

        mr = self.gitlab.find_mr_by_head(repo, issue_branch(number))
        if not mr:
            if progress == "factory:mr-open":
                self.journal.record("mr_waiting", repository=repo, target_type="issue",
                                    target=number, reason="mr_not_found")
            return
        mr_number = mr["number"]
        if progress in ("factory:reviewed", "factory:failed"):
            previous = self.journal.last_sha(repo, number)
            sha = mr["headRefOid"]
            if sha != previous and not self._remaining_jobs(repo, number):
                self._label(repo, number, "factory:mr-open")
            elif sha == previous and progress == "factory:failed":
                latest = next((entry for entry in reversed(self.journal.events)
                               if entry["repository"] == repo and entry.get("issue") == number
                               and entry["input_revision"] == sha
                               and (entry["event"] in ("ci_failed", "review_posted")
                                    or (entry["event"] == "label_changed"
                                        and entry["transition"] == "review"
                                        and entry["label"] == "factory:failed"))), None)
                if (latest and latest["event"] == "ci_failed"
                        and self.gitlab.mr_checks_state(repo, mr_number) == "success"
                        and self.gitlab.mr_head_sha(repo, mr_number) == sha):
                    self.journal.record("ci_passed", repository=repo, target_type="mr",
                                        target=mr_number, issue=number, transition="ci",
                                        input_revision=sha, mr=mr_number)
                    self._label(repo, number, "factory:mr-open")
                elif self.config.fix_enabled and latest and latest["event"] != "ci_failed":
                    review = self.journal.last_for_key([repo, mr_number, "review", sha], {"review_posted"})
                    if review and review["verdict"] == "major" and review["run_id"] == latest["run_id"]:
                        self._advance_fix(repo, issue, mr_number, sha, work_dir, can_submit)
            if sha == previous and self.config.merge_mode == "auto":
                review_outcome = self.journal.last_for_key([repo, mr_number, "review", sha],
                                                           {"review_posted", "job_finished"})
                if progress == "factory:reviewed" or review_outcome:
                    self._automatic_merge(repo, number, mr_number, sha)
            return

        sha = self.gitlab.mr_head_sha(repo, mr_number)
        checks = self.gitlab.mr_checks_state(repo, mr_number)
        if checks == "pending" or self.gitlab.mr_head_sha(repo, mr_number) != sha:
            return
        if checks == "failure":
            self._ci_failed(repo, number, mr_number, sha)
        elif not self.config.review_enabled:
            self.journal.record("ci_passed", repository=repo, target_type="mr", target=mr_number,
                                issue=number, transition="ci", input_revision=sha, mr=mr_number)
            self._label(repo, number, "factory:reviewed")
        elif can_submit:
            self._start(repo, issue, "review", sha, work_dir, mr_number)

    def _start(self, repo, issue, transition, revision, work_dir, mr=None):
        number = issue["number"]
        review = transition == "review"
        fix = transition == "fix"
        target = mr if review or fix else number
        key = [repo, target, transition, revision]
        success_event = {"review": "review_posted", "fix": "fix_applied", "implement": "mr_created"}
        success = self.journal.last_for_key(key, {success_event[transition]})
        if success:
            progress = "factory:mr-open"
            if review:
                progress = review_progress(success["verdict"], success.get("specialists_complete", False))
            self._label(repo, number, progress)
            return
        run_id = uuid.uuid4().hex[:12]
        requests = work_dir / ".factory" / "requests"
        requests.mkdir(parents=True, exist_ok=True)
        variables = {"REPO": repo}
        if review:
            variables["SPECIALISTS"] = "\n\n".join(self._specialist(role) for role in SPECIALISTS)
            diff = requests / f"{run_id}-diff.patch"
            diff.write_text(self.gitlab.mr_diff(repo, mr), encoding="utf-8")
            if self.gitlab.mr_head_sha(repo, mr) != revision:
                diff.unlink()
                return
            variables.update(MR_NUMBER=str(mr), HEAD_SHA=revision,
                             DIFF_FILE=diff.relative_to(work_dir).as_posix())
            name = f"factory-review-{mr}"
            progress = "factory:in-review"
        elif fix:
            comment = self.gitlab.find_review_comment(repo, mr, revision)
            if comment is None:
                if not self.journal.last_for_key(key, {"fix_blocked"}):
                    self.gitlab.comment_issue(
                        repo, number,
                        f"対象 SHA `{revision}` のレビュー結果を MR !{mr} から取得できなかったため、"
                        "自動修正を開始できません。MR のレビューコメントを確認してください。",
                    )
                    self.journal.record("fix_blocked", repository=repo, target_type="mr", target=mr,
                                        issue=number, transition=transition, input_revision=revision,
                                        mr=mr, idempotency_key=key, reason="review_comment_not_found")
                return
            if self.gitlab.mr_head_sha(repo, mr) != revision:
                return
            review_file = requests / f"{run_id}-review.md"
            review_file.write_text(comment, encoding="utf-8")
            variables.update(ISSUE_NUMBER=str(number), MR_NUMBER=str(mr), HEAD_SHA=revision,
                             BRANCH=issue_branch(number), REVIEW_FILE=review_file.relative_to(work_dir).as_posix())
            name = f"factory-fix-{mr}"
        else:
            variables.update(ISSUE_NUMBER=str(number), ISSUE_TITLE=issue.get("title") or "",
                             ISSUE_BODY=issue.get("body") or "", BRANCH=issue_branch(number))
            name = f"factory-impl-{number}"
            progress = "factory:implementing"
        template = (HERE / "tasks" / f"{transition}.md").read_text(encoding="utf-8")
        prompt = requests / f"{run_id}.md"
        prompt.write_text(re.sub(r"\{\{([A-Z_]+)\}\}", lambda match: variables[match[1]], template),
                          encoding="utf-8")
        run = dict(repository=repo, target_type="mr" if review or fix else "issue", target=target,
                   issue=number, transition=transition, input_revision=revision, run_id=run_id,
                   job_name=name, mr=mr, idempotency_key=key, work_dir=str(work_dir))
        if review:
            run["specialist_review"] = True
        if not fix:
            self._label(repo, number, progress, run)
        self._run_event("run_started", run)
        self._submit(run, prompt)

    def _submit(self, run, prompt):
        submitted_at = self.clock()
        try:
            job_id = self.goalie.submit(Path(run["work_dir"]), prompt, run["job_name"])
        except GoalieUsageError:
            self._run_event("hold_set", run, exit_code=2, reason="goalie_usage",
                            config_fingerprint=self.config.fingerprint)
            try:
                self._report_goalie_usage(run)
            except PendingWrite as error:
                error.run = run
                raise
        else:
            self._run_event("job_submitted", run, job_id=job_id, submitted_at=submitted_at)

    def _report_goalie_usage(self, run):
        if self._milestone(run, "goalie_usage_reported"):
            self._run_event("job_finished", run, exit_code=2, reason="goalie_usage")
            return
        if run["transition"] == "proposal":
            self._run_event("job_finished", run, exit_code=2, reason="goalie_usage")
            return
        message = "goalie が終了コード 2 を返しました。設定が変わるまで新規依頼を保留します。"
        if self.config.safe_outputs.enabled:
            self.gitlab.comment_issue(run["repository"], run["issue"], message)
            self._run_event("goalie_usage_reported", run)
        self._run_event("job_finished", run, exit_code=2, reason="goalie_usage")
        if not self.config.safe_outputs.enabled:
            self.gitlab.comment_issue(run["repository"], run["issue"], message)

    def status(self):
        self.journal.load()
        held = self.journal.held(self.config.fingerprint)
        print(f"保留: {'あり' if held else 'なし'} / マージ: {self.config.merge_mode}")
        now = self.clock()
        unresolved = self.journal.unresolved()
        orphans = list(self._orphan_jobs())
        print(f"未解決の実行: {len(unresolved)} / 同時実行上限: {self.config.max_concurrent}")
        for run in unresolved:
            started = run.get("submitted_at", datetime.fromisoformat(run["at"]).timestamp())
            age = max(0, int(now - started))
            limit = self.config.stage_timeouts[run["transition"]]
            target = run.get("proposal_id") or f"#{run['issue']}"
            warning = "（時間上限超過）" if age >= limit else ""
            print(f"  {run['repository']} {target} {run['transition']} "
                  f"run={run['run_id']} job={run.get('job_id', '未記録')} {age}秒{warning}")
        for run in orphans:
            print(f"  残存ジョブ: {run['repository']} {run['transition']} job={run['job_id']}")
        last_cycle = next((entry for entry in reversed(self.journal.events)
                           if entry["event"] in ("cycle_started", "cycle_finished")), None)
        if last_cycle:
            age = max(0, int(now - datetime.fromisoformat(last_cycle["at"]).timestamp()))
            print(f"最終サイクル: {last_cycle['event']} / 終了コード {last_cycle['exit_code']} / {age}秒前")
            if age >= 2 * self.config.poll_interval_sec:
                print("  サイクルの進展がありません")
        else:
            print("最終サイクル: 実行記録なし")
        if self.config.proposal_queue:
            today = iso_time(now)[:10]
            count = sum(entry["event"] == "run_started" and entry["transition"] == "proposal"
                        and entry["at"][:10] == today for entry in self.journal.events)
            print(f"本日の提案依頼（UTC）: {count}/{self.config.proposal_limit}")
            records = Counter()
            for entry, row in self._proposal_records():
                if row is None:
                    state = "欠落"
                elif not isinstance(row, dict) or proposal_digest(row) != entry["proposal_hash"]:
                    state = "内容不一致または読み取り異常"
                else:
                    state = row.get("status", "異常")
                records[state] += 1
                if state != "rejected":
                    age = max(0, int(now - datetime.fromisoformat(entry["at"]).timestamp()))
                    print(f"  {entry['proposal_id']} {entry['repository']} {state} / {age}秒経過")
            print(f"  承認待ち: {records['pending']} / Issue 作成待ち: {records['approved']}")
        for repo in self.config.repositories:
            print(repo)
            for issue in self.gitlab.list_factory_issues(repo, self.config.label):
                if self.config.label not in label_names(issue):
                    continue
                number = issue["number"]
                age = ""
                with suppress(ValueError, TypeError):
                    updated = datetime.fromisoformat(issue["updatedAt"]).timestamp()
                    age = f" / 更新から {max(0, int(now - updated))}秒"
                print(f"  #{number} {issue['title']} [{', '.join(sorted(label_names(issue)))}]{age}")
                mr = self.gitlab.find_mr_by_head(repo, issue_branch(number))
                if mr:
                    mr_number = mr["number"]
                    checks = self.gitlab.mr_checks_state(repo, mr_number)
                    draft = "draft, " if mr["isDraft"] else ""
                    print(f"    MR !{mr_number} ({draft}{mr['state']}) {mr['headRefOid']} / CI {checks}")
                else:
                    print("    MR なし")
        print("直近のジャーナル:")
        for entry in self.journal.events[-10:]:
            details = " ".join(str(value) for value in (
                entry["repository"], entry["target"], entry["run_id"], entry["reason"],
            ) if value is not None)
            print(f"  {entry['at']} {entry['event']} {details}".rstrip())


def main(argv=None):
    parser = argparse.ArgumentParser(description="ソフトウェアファクトリーのコントローラー")
    commands = parser.add_subparsers(dest="command", required=True)
    init = commands.add_parser("init", help="設定の雛形を書く")
    init.add_argument("--force", action="store_true")
    poll = commands.add_parser("poll", aliases=["run-once"], help="1 サイクル実行する")
    propose = commands.add_parser("propose", help="照合と改善提案の定期実行")
    status = commands.add_parser("status", help="現在の状態を表示する")
    for command in (init, poll, propose, status):
        command.add_argument("--config", type=Path, default=HERE / "factory.json")
    args = parser.parse_args(argv)
    try:
        if args.command == "init":
            template = (HERE / "factory.example.json").read_bytes()
            try:
                with args.config.open("wb" if args.force else "xb") as stream:
                    stream.write(template)
            except FileExistsError as error:
                raise ConfigError(f"設定ファイルが既に存在します: {args.config}") from error
        else:
            config = Config.load(args.config)
            runner = Runner()
            if config.change_watch is not None:
                gitlab = ChangeWatchGitLabClient(runner, config.change_watch, config.label, config.safe_outputs)
            else:
                token = os.environ.get("GITLAB_TOKEN") or os.environ.get("GL_TOKEN")
                if not token:
                    raise ConfigError("環境変数 GITLAB_TOKEN または GL_TOKEN を設定してください")
                gitlab = GitLabClient(UrllibTransport(config.gitlab_url, token), config.safe_outputs)
            controller = Controller(config, gitlab, GoalieClient(runner, config.goalie_py),
                                    GitClient(runner, config.safe_outputs))
            if args.command == "status":
                controller.status()
            else:
                controller.poll(propose=args.command == "propose")
    except PendingWrite as error:
        print(error, file=sys.stderr)
        return SAFE_OUTPUT_EXIT_CODE
    except ConfigError as error:
        print(error, file=sys.stderr)
        return 2
    except (GitLabError, GitError, GoalieError) as error:
        print(error, file=sys.stderr)
        return 1
    except Exception as error:
        print(f"ファクトリーの実行に失敗しました ({type(error).__name__})", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
