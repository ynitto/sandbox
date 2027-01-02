"""Discovery の収集、評価、採否、登録を確認する。"""
import contextlib
import datetime as dt
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import discovery
import goalie
import posts_fixtures as fixtures
from registration import register as register_configured


NOW = dt.datetime(2026, 11, 24, 12, tzinfo=dt.timezone.utc)


class DiscoveryTests(unittest.TestCase):
    def test_audit_vault(self):
        import posts
        vault = self.root / "vault"
        hidden = ["llm-wiki/Private/a.md", "private/digest/b.md", "c.md", "agent/d.md"]
        for name in hidden:
            header = "---\nvisibility: private\n---\n" if name == "c.md" else ""
            self.write("vault/" + name, header + "#hidden [[open]]")
        self.write("vault/open.md", "---\nupdated: 2020-01-01\n---\n#hidden")
        calls = []

        def run(args, **kwargs):
            calls.append(args[2])
            data = {"search": hidden, "tags": [{"tag": "#hidden", "count": 5}],
                    "properties": {}, "backlinks": hidden}
            output = "\n".join(hidden + ["open.md"]) if args[2] == "orphans" else json.dumps(data[args[2]])
            return subprocess.CompletedProcess(args, 0, output)
        for options in ({"mode": "files"}, {"vault_name": "Demo", "runner": run}):
            with self.subTest(options=options):
                rows = discovery.vault([vault], NOW, **options)
                self.assertEqual([(Path(r["source_path"]).name, r["kind"], r.get("visibility")) for r in rows],
                                 [("open.md", "vault_orphan", "public")])
        self.assertIn("backlinks", calls)
        old = dict(rows[0], source_path=str(vault / hidden[0]))
        old.pop("visibility")
        candidates = [*rows, old]
        ids = {discovery.item_signal_id(row) for row in candidates}
        discovery.merge_index(self.goal, {"vault": {discovery.path_key(vault): ids}}, candidates, NOW)
        config = {"collectors": {"vault": {"enabled": True, "paths": [vault]}}}
        prompt, mapping = discovery.evaluation_material(self.goal, config, set(), 5)
        self.assertEqual(set(mapping), {"open.md"})
        self.assertNotRegex(prompt, "Private|hidden|a\\.md")

        self.assertFalse(posts.allowed(self.goal, old))
        with patch.object(discovery, "active_signals", return_value=[old]):
            self.assertIsNone(discovery.evaluation_material(self.goal, {}, set(), 5))

    def test_root_key_matches_resolved_path_key(self):
        root = self.root / "real"
        root.mkdir()
        alias = self.root / "alias"
        alias.symlink_to(root, target_is_directory=True)
        self.assertEqual(discovery._root_key(alias), discovery.path_key(root))
        self.assertEqual(discovery._root_key(alias / "missing"), discovery.path_key(root / "missing"))

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.goal = self.root / "goal"
        self.write("goal/state.json", "{}")

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def json(self, name, value):
        return self.write(name, json.dumps(value, ensure_ascii=False))

    def jsonl(self, name, values):
        return self.write(name, "".join(json.dumps(value) + "\n" for value in values))

    def kinds(self, collect, *paths, **kwargs):
        return {row["kind"] for row in collect(list(paths), NOW, **kwargs)}

    def harvest(self, now=NOW):
        with contextlib.redirect_stderr(io.StringIO()) as err:
            code = goalie.main(["posts", "harvest", "--dir", str(self.goal), "--now", str(now.timestamp())])
        return code, err.getvalue()

    def policy(self, collectors=None):
        return self.json("goal/policy.json", {"discovery": {"enabled": True, "collectors": collectors or {}}})

    def test_semantic_tokens(self):
        self.assertEqual(discovery._semantic_tokens("Build_42, 日次集計！あ ＡＢ１２"),
                         ["build_42", "日次", "次集", "集計", "あ", "ａｂ", "ｂ１", "１２"])

    def test_semantic_similarity(self):
        first = "日次集計の設計に着手する"
        rephrased = "日次集計の設計を始める"
        unrelated = "庭の花に水をやる"
        rows = [{"kind": "plan", "summary": summary, "locations": []}
                for summary in (first, rephrased, unrelated)]
        idf, _ = discovery.semantic_vectors(rows)
        self.assertEqual(discovery.semantic_similarity(first, first, idf), 1.0)
        unrelated_score = discovery.semantic_similarity(first, unrelated, idf)
        self.assertLess(unrelated_score, 0.3)
        self.assertGreater(discovery.semantic_similarity(first, rephrased, idf), unrelated_score)
        self.assertEqual(discovery.semantic_vectors([]), ({}, []))

    def test_semantic_search_orders_ties_and_excludes_zero_scores(self):
        rows = [{"id": ident, "kind": "plan", "summary": summary, "locations": []}
                for ident, summary in [("b", "daily report"), ("c", "garden flowers"), ("a", "daily report")]]
        results = discovery.semantic_search(rows, "daily report")
        self.assertEqual([row["id"] for row, _ in results], ["a", "b"])
        self.assertEqual(results, discovery.semantic_search(reversed(rows), "daily report"))
        self.assertEqual(results[:1], discovery.semantic_search(rows, "daily report", limit=1))

    def test_evaluation_reads_legacy_signal_without_count_or_last_seen(self):
        source = self.write("plans/legacy.md", "# Source")
        root = source.parent
        config = discovery.parse_policy({"discovery": {"enabled": True, "collectors": {
            "plans": {"paths": [str(root)]},
        }}}, self.goal)
        ident = discovery.signal_id(str(source), "plan")
        signals = self.jsonl("goal/.goalie/discovery/signals.jsonl", [{
            "id": ident, "kind": "plan", "source_path": str(source), "summary": "legacy plan",
            "locations": [], "first_seen": NOW.isoformat(),
        }])
        self.json("goal/.goalie/discovery/coverage.json", {
            "signals_sha256": hashlib.sha256(signals.read_bytes()).hexdigest(),
            "roots": {"plans": {discovery.path_key(root): {"active": True, "signal_ids": [ident]}}},
        })
        prompt, mapping = discovery.evaluation_material(self.goal, config, set(), 5)
        self.assertIn("plan / legacy.md /  / 1 / legacy plan", prompt)
        self.assertEqual(mapping["legacy.md"][0]["signal_id"], ident)

    def test_evaluation_semantic_expansion_and_grouping_keep_individual_sources(self):
        primary_summary = "daily report totals dashboard"
        candidates = [
            ("primary.md", "plan", primary_summary, ["report", "review"]),
            *[(f"other{i}.md", "plan", f"topic{i}", []) for i in range(19)],
        ]
        extras = [
            ("grouped.md", "review", primary_summary, ["report", "review"]),
            ("related.md", "plan", "daily report totals invoice", ["report"]),
            ("unrelated.md", "plan", "garden flowers", []),
            ("missing.md", "plan", primary_summary, ["report", "review"]),
        ]
        root = self.root / "plans"
        config = discovery.parse_policy({"discovery": {"enabled": True, "collectors": {
            "plans": {"paths": [str(root)]},
        }}}, self.goal)
        rows = []
        for name, kind, summary, locations in candidates + extras:
            path = self.write(f"plans/{name}", "# Source")
            rows.append({"kind": kind, "summary": summary, "locations": locations, "source_path": str(path)})

        def merge(items, now):
            ids = {discovery.signal_id(row["source_path"], row["kind"]) for row in items}
            discovery.merge_index(self.goal, {"plans": {discovery.path_key(root): ids}}, items, now)

        merge(rows[:20], NOW)
        prompt, mapping = discovery.evaluation_material(self.goal, config, set(), 5)
        ordered = sorted(rows[:20], key=lambda row: discovery.signal_id(row["source_path"], row["kind"]))
        expected = [" / ".join((row["kind"], Path(row["source_path"]).name, ", ".join(row["locations"]),
                                "1", row["summary"])) for row in ordered]
        self.assertEqual(prompt, discovery.EVALUATION_PROMPT.format(signals="\n".join(expected), remaining=5))
        self.assertEqual(list(mapping), [Path(row["source_path"]).name for row in ordered])

        merge(rows, NOW + dt.timedelta(minutes=1))
        (root / "missing.md").unlink()
        material = discovery.evaluation_material(self.goal, config, set(), 5)
        self.assertEqual(material, discovery.evaluation_material(self.goal, config, set(), 5))
        prompt, mapping = material
        self.assertIn(f"plan+review / primary.md + grouped.md / report, review / 3 / {primary_summary}\n", prompt)
        self.assertIn("plan / related.md / report / 1 / daily report totals invoice\n", prompt)
        self.assertEqual(set(mapping), {name for name, *_ in candidates + extras[:2]})
        for label in ("primary.md", "grouped.md", "related.md"):
            self.assertTrue(discovery.current_source(config, mapping[label][0], unchanged=True))

        kept = {mapping[label][0]["signal_id"] for label in ("primary.md", "grouped.md")}
        excluded = {row["id"] for row in discovery.active_signals(self.goal)} - kept
        prompt, mapping = discovery.evaluation_material(self.goal, config, excluded, 5)
        expected = (f"plan / primary.md / report, review / 2 / {primary_summary}\n"
                    f"review / grouped.md / report, review / 1 / {primary_summary}")
        self.assertEqual(prompt, discovery.EVALUATION_PROMPT.format(signals=expected, remaining=5))
        self.assertEqual(list(mapping), ["primary.md", "grouped.md"])

    def test_defaults_and_invalid_policy(self):
        config = discovery.parse_policy({}, self.goal)
        self.assertFalse(config["enabled"])
        self.assertEqual(config["proposals_per_day"], 5)
        self.assertEqual(config["max_pending"], 0)
        self.assertEqual(config["auto_execute"], [])
        self.assertEqual(config["require_approval"], ["medium以上", "external"])
        self.assertEqual({name for name, source in config["collectors"].items() if source["enabled"]},
                         {"goalie", "plans", "skill_feedback"})
        self.assertEqual(config["collectors"]["goalie"]["paths"], [self.goal])
        self.assertEqual(self.harvest()[0], 0)
        self.assertFalse((self.goal / ".goalie").exists())
        for change in (None, {"enabled": 1}, {"proposals_per_day": True}, {"proposals_per_day": -1},
                       {"max_pending": -1}, {"max_pending": True}, {"max_pending": 1.5},
                       {"auto_execute": ["unknown"]}, {"require_approval": [False]},
                       {"collectors": {"unknown": {}}}, {"collectors": {"plans": {"paths": "./"}}},
                       {"collectors": {"vault": {"mode": "wrong"}}}, {"routine_dir": []}):
            with self.subTest(change=change):
                self.json("goal/policy.json", {"discovery": change})
                self.assertEqual(self.harvest()[0], 2)
        (self.goal / "state.json").unlink()
        self.assertEqual(self.harvest()[0], 2)

    def test_agent_records_thresholds_and_safe_locations(self):
        note = self.write("goal/notes/today.md", "- [x] closed\n- [ ] confidential-text\n")
        runs = []
        for i, code in enumerate((1, 0, 0), 1):
            runs.append({"kind": "run", "action": "run", "proposal": {"name": "daily"}, "code": code, "at": i,
                         "output": "confidential-text"})
            self.json(f"goal/.goalie/runs/daily/r{i}.json", {"mode": "run", "ok": code == 0, "finished": i})
        self.json("goal/.goalie/runs/daily/r4.json", {"mode": "trial", "ok": False, "finished": 4})
        self.jsonl("goal/journal.jsonl", runs)
        self.json("goal/.goalie/routines-review.json", {"findings": [{"action": "queued", "kind": "ignored"}]})
        self.assertEqual(self.kinds(discovery.goalie, self.goal), {"open_note"})
        runs.extend([{"kind": "run", "action": "run", "target": "other", "code": 1},
                     {"kind": "run", "action": "run", "proposal": {"name": "daily"}, "code": 1, "at": 4},
                     {"kind": "run", "action": "run", "proposal": {"name": "daily"}, "code": 1, "at": 5}])
        self.jsonl("goal/journal.jsonl", runs)
        for i in (5, 6):
            self.json(f"goal/.goalie/runs/daily/r{i}.json", {"mode": "run", "ok": False, "finished": i})
        self.json("goal/.goalie/routines-review.json", {"findings": [
            {"action": "needs_review", "kind": "contradiction", "machine": "daily", "runs": ["r5", "r6"],
             "detail": "confidential-text"},
        ]})
        rows = discovery.goalie([self.goal], NOW)
        self.assertEqual({r["kind"] for r in rows}, {"open_note", "repeated_action_failure", "routine_failure", "routine_review"})
        self.assertEqual([Path(r["source_path"]).stem for r in rows if r["kind"] == "routine_failure"], ["r5", "r6"])
        self.assertIn("contradiction / daily / r5 / r6", [r["locations"][0] for r in rows])
        self.assertNotIn("confidential-text", str(rows))
        note.write_text("- [x] completed", encoding="utf-8")
        self.assertNotIn("open_note", self.kinds(discovery.goalie, self.goal))

    def test_broken_review_preserves_other_collected_signals(self):
        self.write("goal/notes/today.md", "- [ ] open\n")
        for report in ("{", "[]", '{"findings": null}'):
            self.write("goal/.goalie/routines-review.json", report)
            self.assertEqual(self.kinds(discovery.goalie, self.goal), {"open_note"})
        self.json("goal/.goalie/routines-review.json", {"findings": [
            None, {"action": "needs_review", "kind": "contradiction", "runs": None},
        ]})
        rows = discovery.goalie([self.goal], NOW)
        self.assertEqual({row["kind"] for row in rows}, {"open_note", "routine_review"})

    def test_plans_require_an_explicit_current_state(self):
        for name, text in {
            "a": "# Plan\n\n> 状態：設計済み・未実装\n",
            "b": "**状態: 未着手**\n",
            "c": "状態: 未着手（中止）\n",
            "d": "状態: 設計案\n## 未着手\n",
            "e": "# Plan\n" + "\n" * 20 + "状態: 未着手",
            "f": "状態: 未着手\n状態: 完了\n",
        }.items():
            self.write(f"repo/docs/plans/section/{name}.md", text)
        self.write("repo/README.md", "状態: 未着手")
        rows = discovery.plans([self.root / "repo"], NOW)
        self.assertEqual([Path(r["source_path"]).stem for r in rows], ["a", "b"])

    def test_feedback_digest_threshold_pending_and_streak(self):
        def entry(day, verdict, **extra):
            return {"timestamp": f"2026-11-{day:02d}T00:00:00Z", "verdict": verdict, "note": "secret-note", **extra}

        registry = self.json("skill-registry.json", {"installed_skills": [
            {"name": "below", "feedback_history": [entry(1, "broken"), entry(2, "ok")]},
            {"name": "threshold", "feedback_history": [entry(i, "broken") for i in (1, 2, 3)]},
            {"name": "pending", "pending_refinement": True},
            {"name": "streak", "feedback_history": [entry(i, "needs-improvement", refined=True) for i in (2, 1)]},
            {"name": "one", "feedback_history": [entry(1, "needs-improvement")]},
        ]})
        rows = discovery.skill_feedback([registry], NOW)
        self.assertEqual(len(rows), 1)
        self.assertEqual([loc.split(" / ")[0] for loc in rows[0]["locations"]], ["pending", "streak", "threshold"])
        self.assertNotIn("secret-note", str(rows))
        with patch.object(discovery.digest_module(), "default_registry_path", return_value=registry):
            sources = discovery.parse_policy({"discovery": {"enabled": True}}, self.goal)["collectors"]
        self.assertEqual(sources["skill_feedback"]["paths"], [registry])

    def test_session_and_prompt_thresholds_across_provider_roots(self):
        prompt = self.write("snippets/answer.txt", "private    request\n")
        self.write("snippets/.github/skills/myskill/SKILL.md", "---\nname: myskill\naliases: [private request]\n---\n# Skill")
        self.jsonl("copilot/test/events.jsonl", [
            {"type": "session.start", "data": {"sessionId": "cp"}},
            {"type": "user.message", "data": {"content": "private request"}},
            {"type": "user.message", "data": {"content": "private  request"}},
            {"type": "tool.execution_complete", "data": {"success": False, "toolName": "reader", "error": {"code": "E1"}}},
        ])
        self.jsonl("codex/rollout-test.jsonl", [
            {"type": "session_meta", "payload": {"id": "cx"}},
            {"type": "event_msg", "payload": {"type": "user_message", "message": "private\nrequest"}},
            {"type": "event_msg", "payload": {"type": "tool_error", "tool_name": "reader", "error_code": "E1"}},
        ])
        self.jsonl("unknown/unknown.jsonl", [{"role": "user", "content": "private request"}])
        sources = [self.root / provider for provider in ("copilot", "codex", "unknown")]
        self.assertEqual(self.kinds(discovery.session_logs, *sources), set())
        self.assertEqual(self.kinds(discovery.prompt_assets, prompt, session_paths=sources), set())
        self.jsonl("claude/cc.jsonl", [
            {"type": "user", "sessionId": "cc", "message": {"role": "user", "content": [{"type": "text", "text": "private request"}]}},
            {"type": "tool_error", "sessionId": "cc", "toolName": "reader", "errorCode": "E1"},
        ])
        sources.append(self.root / "claude")
        self.assertEqual(self.kinds(discovery.session_logs, *sources), {"repeated_request", "repeated_session_error"})
        rows = discovery.prompt_assets([self.root / "snippets"], NOW, session_paths=sources)
        self.assertEqual(len(rows), 5)
        self.assertEqual({r["kind"] for r in rows}, {"reused_prompt"})
        self.assertTrue(all("skill:myskill" in r["locations"] for r in rows))
        self.assertNotIn("private request", str(rows))

    def test_knowledge_retro_memory_and_moltbook_thresholds(self):
        doc = self.write("docs/ref.md", "[ok](good.md#h)\n[external](https://example.com/404)\n"
                         "[b](a%20b.md)\n見直し期限: 2026-12-02\n")
        self.write("docs/good.md", "# h")
        self.assertEqual(self.kinds(discovery.knowledge, doc), {"broken_doc_link"})
        doc.write_text("[ok](good.md)\n見直し期限: 2026-11-23\n", encoding="utf-8")
        self.assertEqual(self.kinds(discovery.knowledge, doc), {"doc_review_due"})
        self.write("retro/one.md", "## Try\n- [ ] open\n## Other\n- [ ] skip\n問題 ID: P-1 未解決\n")
        self.write("retro/two.md", "問題 ID: P-1 完了\n")
        self.assertEqual(self.kinds(discovery.codd_retro, self.root / "retro"), {"open_retro_action"})
        self.write("retro/two.md", "問題 ID: P-1 未解決\n")
        rows = discovery.codd_retro([self.root / "retro"], NOW)
        self.assertEqual(sum(r["kind"] == "repeat_retro_issue" for r in rows), 2)

        self.json("memory/first.json", {"id": "m1", "ratings": ["good"], "key": "timezone", "value": "UTC",
                                        "review_due": "2026-11-24"})
        self.json("memory/second.json", {"id": "m2", "ratings": ["bad"], "key": "timezone", "value": "Other",
                                         "status": "archived"})
        self.assertEqual(self.kinds(discovery.ltm_use, self.root / "memory"), set())
        self.json("memory/second.json", {"id": "m1", "ratings": ["bad"], "review_due": "2026-11-23"})
        self.json("memory/third.json", {"id": "m3", "key": "timezone", "value": "Other"})
        rows = discovery.ltm_use([self.root / "memory"], NOW)
        self.assertEqual(sum(r["kind"] == "memory_conflict" for r in rows), 3)
        self.assertEqual(sum(r["kind"] == "memory_review_due" for r in rows), 1)
        self.assertNotIn("Other", str(rows))
        page = self.write("moltbook/topic.md", "## 無関係\n- [ ] skip\n## 適用候補\n- [x] done\n")
        self.assertEqual(self.kinds(discovery.moltbook, page), set())
        self.write("moltbook/topic.md", "## 次の作業\n- [ ] open\n## 無関係\n- [ ] skip\n")
        self.assertEqual(discovery.moltbook([page], NOW)[0]["locations"], ["L2"])

    def test_knowledge_deadlines_soon_and_due(self):
        def rows(text):
            doc.write_text(text, encoding="utf-8")
            return {r["kind"]: r["locations"] for r in discovery.knowledge([doc], NOW)}

        doc = self.write("docs/plan.md", "")
        # 見直し期限: 当日と 7 日後は予告、8 日後は対象外、前日は経過。
        self.assertEqual(rows("見直し期限: 2026-11-24\n- 見直し期限: 2026-12-01\n見直し期限: 2026-12-02\n"),
                         {"doc_review_soon": ["L1 / 2026-11-24 / あと0日", "L2 / 2026-12-01 / あと7日"]})
        self.assertEqual(rows("見直し期限: 2026-11-23\n"), {"doc_review_due": ["L1 / 2026-11-23"]})

        found = rows(
            "- 期限: 2026-11-30 ｜ リード: 10日 ｜ 申請を出す\n"   # リード内
            "- 期限: 2026-12-01 | 提出\n"                          # 既定リード 7 日の境目
            "- 期限: 2026-12-02 ｜ 半角も全角も\n"                 # 8 日後で対象外
            "- 期限: 2026-12-10 | リード: 3日 | 遠い\n"
            "- 期限: 2026-11-20 ｜ リード: 1日 ｜ 遅れ\n"          # 超過
            "- ~~期限: 2026-11-20 ｜ 済み~~\n"                    # 取り消し線
            "~~見直し期限: 2026-11-25~~\n"
            "- 期限: 2026-02-30 ｜ 不正な日付\n"
            "- 期限: 2026-11-25\n"                                # 内容とリードの省略
            "```\n- 期限: 2026-11-25\n```\n")
        self.assertEqual(found, {
            "doc_deadline_soon": ["L1 / 2026-11-30 / あと6日", "L2 / 2026-12-01 / あと7日",
                                  "L9 / 2026-11-25 / あと1日"],
            "doc_deadline_due": ["L5 / 2026-11-20 / 4日超過"],
        })
        self.assertNotIn("申請", str(discovery.knowledge([doc], NOW)))

    def test_knowledge_deadlines_skip_completed_checkboxes(self):
        doc = self.write("docs/checklist.md",
                         "- [x] 期限: 2026-11-23 | 完了\n"
                         "* [X] **期限**：2026-11-25 ｜ 完了\n"
                         "- [ ] 期限: 2026-11-23 | 未完了\n"
                         "- 期限: 2026-11-25 | 未完了\n")
        rows = {r["kind"]: r["locations"] for r in discovery.knowledge([doc], NOW)}
        self.assertEqual(rows, {
            "doc_deadline_due": ["L3 / 2026-11-23 / 1日超過"],
            "doc_deadline_soon": ["L4 / 2026-11-25 / あと1日"],
        })

    def test_knowledge_handles_long_lead_times(self):
        doc = self.write("docs/plan.md",
                         f"- 期限: 2026-12-02 | リード: {'9' * 5000}日\n"
                         f"- 期限: 2026-12-02 | リード: {'０' * 5000}７日\n")
        self.assertEqual([row["locations"] for row in discovery.knowledge([doc], NOW)],
                         [["L1 / 2026-12-02 / あと8日"]])

    def test_git_thresholds_through_read_only_command_double(self):
        root = self.root / "repo"
        self.write("repo/change.md", "plain")
        self.write("repo/todo.md", "# TODO detail\n")
        self.write("repo/changelog/unreleased/piece.md", "- [ ] follow up")
        commits, days = 9, 89

        def run(folder, command, *args):
            self.assertEqual(folder, root)
            if command == "rev-parse":
                return os.fsencode(root) + b"\n"
            if command == "ls-files":
                return b"change.md\0todo.md\0changelog/unreleased/piece.md\0"
            rev = b"a" * 40
            if command == "blame":
                at = int((NOW - dt.timedelta(days=days)).timestamp())
                return rev + f" 1 1 1\ncommitter-time {at}\n\tTODO\n".encode()
            self.assertEqual(command, "log")
            recent = int((NOW - dt.timedelta(days=30)).timestamp())
            expired = recent - 1
            fields = [f"{i:040x} {recent}\0\nchange.md\0" for i in range(commits)]
            fields.append(f"{999:040x} {expired}\0\nchange.md\0")
            return "\0".join(fields).encode()

        with patch.object(discovery, "_git", side_effect=run):
            self.assertEqual(self.kinds(discovery.git_todo, root), {"changelog_followup"})
            commits, days = 10, 90
            self.assertEqual(self.kinds(discovery.git_todo, root), {"change_hotspot", "old_todo", "changelog_followup"})

    def test_vault_direct_thresholds_links_ambiguity_and_no_writes(self):
        vault = self.root / "vault"
        old = (NOW.date() - dt.timedelta(days=180)).isoformat()
        self.write("vault/project.md", f"---\nupdated: {old}\ntags: [common]\n---\n# Project")
        self.write("vault/2026-11-01.md", "- [ ] task  secret\n| [[project\\|別名]] |\n#common")
        self.write("vault/2026-11-02.md", "- [ ] task secret\n[project](project.md)\n#common")
        self.write("vault/x/duplicate.md", "# Common name\n#common")
        self.write("vault/y/duplicate.md", "# Common name")
        self.write("vault/link.md", "[[duplicate]]")
        self.write("vault/orphan.md", "# orphan")

        def snapshot():
            return {p: p.read_bytes() for p in vault.rglob("*.md")}

        before = snapshot()
        rows = discovery.vault([vault], NOW, mode="files")
        self.assertEqual({r["kind"] for r in rows}, {"vault_orphan"})
        self.assertNotIn("duplicate.md", str(rows))
        self.assertEqual(snapshot(), before)
        self.write("vault/2026-11-03.md", "- [ ] task secret\n[[project#Heading|Alias]]\n#common")
        before = snapshot()
        rows = discovery.vault([vault], NOW, mode="files")
        for kind, count in (("stale_linked_note", 1), ("repeated_daily_task", 3), ("vault_tag_cluster", 5)):
            self.assertEqual(sum(r["kind"] == kind for r in rows), count)
        self.assertEqual(snapshot(), before)
        self.assertNotIn("task secret", str(rows))
        date = (NOW.date() - dt.timedelta(days=179)).isoformat()
        self.write("vault/project.md", f"---\nupdated: {date}\n---")
        self.assertNotIn("stale_linked_note", self.kinds(discovery.vault, vault, mode="files"))

    def test_vault_cli_success_empty_malformed_and_timeout(self):
        vault = self.root / "vault"
        for i in range(1, 4):
            path = self.write(f"vault/2026-11-0{i}.md", "- [ ] task")
            os.utime(path, (NOW.timestamp(), NOW.timestamp()))
        before = {p: p.read_bytes() for p in vault.iterdir()}
        fail, empty = None, False
        fallbacks, commands = [], []

        def run(args, **kwargs):
            self.assertEqual(args[:2], ["obsidian", "vault=Work Notes"])
            self.assertEqual(kwargs["timeout"], 15)
            command = args[2]
            commands.append(command)
            if command == "search" and fail == "timeout":
                raise subprocess.TimeoutExpired(args, 15)
            if command == "search" and fail == "malformed":
                return subprocess.CompletedProcess(args, 0, "{secret")
            if command == "search" and fail == "missing":
                raise FileNotFoundError("private")
            if command == "search" and fail == "nonzero":
                return subprocess.CompletedProcess(args, 7, "", "private")
            if command == "search":
                value = [] if empty else [{"path": p.name} for p in before] + ["../external.md"]
                out = json.dumps(value)
            else:
                out = {"orphans": "", "properties": "{}", "tags": "[]", "backlinks": "[]"}[command]
            return subprocess.CompletedProcess(args, 0, out)

        def collect():
            return discovery.vault([vault], NOW, vault_name="Work Notes", runner=run,
                                   on_fallback=lambda root, reason: fallbacks.append(reason))

        self.assertEqual([r["kind"] for r in collect()], ["repeated_daily_task"] * 3)
        self.assertTrue({"search", "orphans", "tags", "properties"} <= set(commands))
        empty = True
        self.assertEqual(collect(), [])
        self.assertEqual(fallbacks, [])
        for fail in ("malformed", "timeout", "missing", "nonzero"):
            self.assertIn("vault_orphan", {r["kind"] for r in collect()})
            self.assertNotIn("secret", fallbacks[-1])
            self.assertNotIn("private", fallbacks[-1])
        self.assertEqual(len(fallbacks), 4)
        self.assertEqual({p: p.read_bytes() for p in vault.iterdir()}, before)

    def test_vault_cli_backlinks_are_distinct_and_fallback_is_journaled(self):
        vault = self.root / "vault"
        old = (NOW.date() - dt.timedelta(days=180)).isoformat()
        project = self.write("vault/project.md", f"---\nupdated: {old}\ntags: [common]\n---")
        for i in range(4):
            path = self.write(f"vault/ref-{i}.md", "#common")
            os.utime(path, (NOW.timestamp(), NOW.timestamp()))
        before = {path: path.read_bytes() for path in vault.iterdir()}
        third = False

        def run(args, **kwargs):
            values = {"search": [], "tags": [{"tag": "#common", "count": 5}], "properties": {}}
            command = args[2]
            if command == "backlinks":
                self.assertIn("path=project.md", args)
                values[command] = ["ref-0.md", "ref-0.md", "ref-1.md", "../outside.md"]
                if third:
                    values[command].append("ref-2.md")
            output = "ref-3.md\n" if command == "orphans" else json.dumps(values[command])
            return subprocess.CompletedProcess(args, 0, output)

        options = {"vault_name": "Work Notes", "runner": run}
        self.assertEqual(self.kinds(discovery.vault, vault, **options), {"vault_tag_cluster", "vault_orphan"})
        third = True
        rows = discovery.vault([vault], NOW, **options)
        self.assertEqual([r["source_path"] for r in rows if r["kind"] == "stale_linked_note"],
                         [discovery.path_key(project)])
        self.assertEqual(sum(r["kind"] == "vault_tag_cluster" for r in rows), 5)

        self.policy({"skill_feedback": {"enabled": False},
                     "vault": {"enabled": True, "vault": "Work Notes", "paths": ["../vault"]}})
        with patch.object(discovery.subprocess, "run", side_effect=FileNotFoundError):
            self.assertEqual(self.harvest()[0], 0)
        journal = json.loads((self.goal / "journal.jsonl").read_text(encoding="utf-8"))
        self.assertEqual((journal["collector"], journal["result"]), ("vault", "fallback"))
        self.assertEqual({path: path.read_bytes() for path in vault.iterdir()}, before)

    def test_partial_failure_within_one_collector_keeps_other_root_active(self):
        self.write("good/one.md", "状態: 未着手")
        self.write("bad/two.md", "状態: 未着手")
        self.policy({"goalie": {"enabled": False}, "skill_feedback": {"enabled": False},
                     "plans": {"paths": ["../good", "../bad"]}})
        self.assertEqual(self.harvest()[0], 0)
        prior = {Path(row["source_path"]).name: row for row in discovery.active_signals(self.goal)}
        read = discovery.read_text

        def restricted(path):
            if path.name == "two.md":
                raise PermissionError("secret-note")
            return read(path)

        with patch.object(discovery, "read_text", side_effect=restricted):
            code, err = self.harvest()
        self.assertEqual(code, 1)
        self.assertIn("bad", err)
        self.assertNotIn("secret-note", err)
        active = discovery.active_signals(self.goal)
        self.assertEqual([row["id"] for row in active], [prior["one.md"]["id"]])
        self.assertEqual(active[0]["count"], 2)

    def test_harvest_skips_legacy_work_directory_and_keeps_other_goals(self):
        self.write("legacy/.dot/routines-review.json", "{}")
        note = self.write("goal/notes/today.md", "- [ ] open")
        self.policy({"goalie": {"paths": ["../legacy", "."]},
                     "skill_feedback": {"enabled": False}})

        code, err = self.harvest()

        self.assertEqual(code, 1)
        self.assertIn(".dot フォルダが残っています。.goalie に名前変更してください", err)
        self.assertFalse((self.root / "legacy" / ".goalie").exists())
        self.assertEqual([row["source_path"] for row in discovery.active_signals(self.goal)],
                         [discovery.path_key(note)])

        index = self.goal / ".goalie/discovery"
        coverage = json.loads((index / "coverage.json").read_bytes())
        roots = coverage["roots"]["goalie"]
        self.assertEqual(roots[discovery.path_key(self.root / "legacy")],
                         {"active": False, "signal_ids": []})
        self.assertIs(roots[discovery.path_key(self.goal)]["active"], True)

    def test_index_merge_dedup_resolves_and_preserves_failed_coverage(self):
        note = self.write("goal/notes/today.md", "- [ ] one\n- [ ] two\n")
        plan = self.write("plans/one.md", "状態: 未着手\n")
        self.policy({"goalie": {"paths": [".", "."]}, "plans": {"paths": ["../plans"]},
                     "skill_feedback": {"enabled": False}})
        index = self.goal / ".goalie/discovery"
        self.assertEqual(self.harvest()[0], 0)
        first = {row["kind"]: row for row in discovery.active_signals(self.goal)}
        expected = discovery.path_key(note) + "\0open_note"
        self.assertEqual(first["open_note"]["id"], hashlib.sha256(expected.encode()).hexdigest())
        self.assertEqual(first["open_note"]["locations"], ["L1", "L2"])

        note.write_text("- [x] one\n- [ ] two", encoding="utf-8")
        plan.unlink()
        plan.parent.rename(self.root / "plans-gone")
        later = NOW + dt.timedelta(days=1)
        code, err = self.harvest(later)
        self.assertEqual(code, 1)
        self.assertIn("plans", err)
        active = discovery.active_signals(self.goal)
        self.assertEqual(len(active), 1)
        self.assertEqual(active[0]["id"], first["open_note"]["id"])
        self.assertEqual(active[0]["count"], 2)
        self.assertEqual(active[0]["first_seen"], first["open_note"]["first_seen"])
        self.assertEqual(active[0]["last_seen"], later.astimezone().isoformat(timespec="seconds"))
        self.assertEqual(active[0]["locations"], ["L2"])
        coverage = json.loads((index / "coverage.json").read_bytes())
        raw = (index / "signals.jsonl").read_bytes()
        self.assertEqual(coverage["signals_sha256"], hashlib.sha256(raw).hexdigest())
        self.assertEqual(coverage["roots"]["plans"][discovery.path_key(plan.parent)],
                         {"active": False, "signal_ids": [first["unstarted_plan"]["id"]]})
        journal = (self.goal / "journal.jsonl").read_text(encoding="utf-8")
        self.assertEqual(json.loads(journal)["result"], "failed")
        (index / "signals.jsonl").write_bytes(raw + b"\n")
        self.assertEqual(discovery.active_signals(self.goal), [])

        plan.parent.mkdir()
        note.write_text("- [x] two", encoding="utf-8")
        self.assertEqual(self.harvest(later)[0], 0)
        self.assertEqual(discovery.active_signals(self.goal), [])
        self.assertEqual(len((index / "signals.jsonl").read_text(encoding="utf-8").splitlines()), 2)

    def test_posts_root_comes_only_from_goalie_json(self):
        source = discovery.parse_policy({}, self.goal)["collectors"]["posts"]
        self.assertEqual((source["enabled"], source["paths"]), (False, []))
        on = {"discovery": {"collectors": {"posts": {"enabled": True}}}}
        self.assertEqual(discovery.parse_policy(on, self.goal)["collectors"]["posts"]["paths"], [])
        with self.assertRaisesRegex(discovery.DiscoveryConfigError, "posts.public"):
            discovery.parse_policy({"discovery": {"collectors": {"posts": {"paths": ["../inbox"]}}}}, self.goal)
        root = (self.root / "inbox").resolve()
        private = (self.root / "private-inbox").resolve()
        fixtures.configure(self.goal, public=[root], private=[private])
        self.assertEqual(discovery.parse_policy(on, self.goal)["collectors"]["posts"]["paths"], [root, private])
        self.write("goal/.goalie/config/goalie.json", '{"posts": []}')
        with self.assertRaises(discovery.DiscoveryConfigError):
            discovery.parse_policy(on, self.goal)
        # 無効のときは壊れた設定を読まない。
        self.assertEqual(discovery.parse_policy({}, self.goal)["collectors"]["posts"]["paths"], [])

    def test_saved_post_source_requires_current_enabled_root(self):
        root = (self.root / "inbox").resolve()
        fixtures.post_file(root, "a.md", id="a")
        collector = {"enabled": True, "paths": [root]}
        config = {"collectors": {"posts": collector}}
        source = {"source_path": str(root / "a.md"), "signal_id": "old",
                  "roots": [{"collector": "info_intake", "root": discovery.path_key(root)}]}
        self.assertTrue(discovery.current_source(config, source, unchanged=False))
        collector["enabled"] = False
        self.assertFalse(discovery.current_source(config, source, unchanged=False))
        collector.update(enabled=True, paths=[self.root])
        self.assertFalse(discovery.current_source(config, source, unchanged=False))

    def test_posts_due_assigned_and_unanswered(self):
        root = self.root / "inbox"
        for name, external_id, extra in (
            ("teams/a.md", "soon", {"due_at": "2026-11-26"}),
            ("mail/x/b.md", "late", {"due_at": "2026-11-01T09:00:00+09:00"}),
            ("c.md", "later", {"due_at": "2026-12-10"}),
            ("d.md", "mine", {"assignee": "self", "needs_reply": "true"}),
            ("e.md", "closed", {"assignee": "self", "status": "done"}),
        ):
            fixtures.post_file(root, name, id=external_id, title=f"件名{external_id}", posted_at="2026-11-01T09:00:00+09:00",
                               **extra)
        with self.assertRaises(ValueError):
            discovery.posts([root], NOW)
        fixtures.configure(self.goal, public=[root])
        rows = discovery.posts([root], NOW, self.goal)
        self.assertEqual(sorted((row["identity_key"], row["kind"]) for row in rows), [
            ("teams:general:late", "post_due_soon"), ("teams:general:mine", "post_assigned"),
            ("teams:general:mine", "post_unanswered"), ("teams:general:soon", "post_due_soon"),
        ])
        soon = next(row for row in rows if row["identity_key"] == "teams:general:soon")
        self.assertIn("件名soon", soon["summary"])
        self.assertIn("teams:general:soon", soon["summary"])
        self.assertEqual(soon["locations"], ["teams:general:soon"])

    def test_private_signal_is_local_unless_explicitly_allowed(self):
        root = self.root / "private"
        path = fixtures.configure(self.goal, private=[root])
        fixtures.post_file(root, "dm.md", id="m", assignee="self", title="非共有の題")
        policy = self.policy({"posts": {"enabled": True}, "skill_feedback": {"enabled": False}})
        config = discovery.parse_policy(json.loads(policy.read_text(encoding="utf-8")), self.goal)
        self.assertEqual(self.harvest()[0], 0)
        [signal] = discovery.active_signals(self.goal)
        self.assertEqual(signal["visibility"], "private")
        self.assertIsNone(discovery.evaluation_material(self.goal, config, set(), 1))
        data = json.loads(path.read_text(encoding="utf-8"))
        data["posts"]["allow_private_copilot"] = True
        path.write_text(json.dumps(data), encoding="utf-8")
        prompt, mapping = discovery.evaluation_material(self.goal, config, set(), 1)
        self.assertIn("非共有の題", prompt)
        self.assertEqual(mapping["dm.md"][0]["visibility"], "private")
        self.assertEqual(mapping["dm.md"][0]["content_hash"], signal["content_hash"])

    def test_mixed_posts_settings(self):
        for key in ("enabled", "harvest"):
            collectors = {"info_intake": {key: False}, "posts": {"enabled": True, "harvest": True}}
            config = discovery.parse_policy({"discovery": {"collectors": collectors}}, self.goal)
            self.assertFalse(config["collectors"]["posts"][key])
            self.assertTrue(collectors["posts"][key])

    def test_post_hash_compatibility(self):
        for suffix in ("assigned", "due_soon", "unanswered", "events"):
            old = {"identity_key": "teams:general:m1", "kind": "info_" + suffix}
            new = dict(old, kind="post_" + suffix)
            self.assertEqual(discovery.item_signal_id(new), discovery.item_signal_id(old))
            self.assertEqual(discovery.signal_id(self.goal, new["kind"]), discovery.signal_id(self.goal, old["kind"]))
        old = {"identity_key": "teams:general:m1", "kind": "post_feed"}
        new = dict(old, kind="post_event")
        self.assertEqual(discovery.item_signal_id(new), discovery.item_signal_id(old))
        self.assertEqual(discovery.signal_id(self.goal, new["kind"]), discovery.signal_id(self.goal, old["kind"]))

    def test_posts_signal_survives_moving_the_file(self):
        root = (self.root / "inbox").resolve()
        fixtures.configure(self.goal, public=[root])
        # 移動だけを検証する。題と channel を省くとファイル名・フォルダが変わり、同じ版の内容が競合する。
        path = fixtures.post_file(root, "teams/a.md", id="m1", assignee="self", title="担当", channel="teams/general",
                                  posted_at="2026-11-01T09:00:00+09:00")
        self.policy({"posts": {"enabled": True}, "skill_feedback": {"enabled": False}})
        self.assertEqual(self.harvest()[0], 0)
        [first] = [row for row in discovery.active_signals(self.goal) if row["kind"] == "post_assigned"]
        old_id = discovery.item_signal_id(dict(first, kind="info_assigned"))
        self.assertEqual(first["id"], old_id)
        config = discovery.parse_policy({"discovery": {"enabled": True, "collectors": {"posts": {"enabled": True}}}}, self.goal)
        self.assertIsNone(discovery.evaluation_material(self.goal, config, {old_id}, 1))
        moved = root / "archive/2026/renamed.md"
        moved.parent.mkdir(parents=True)
        path.rename(moved)
        self.assertEqual(self.harvest(NOW + dt.timedelta(days=1))[0], 0)
        [second] = [row for row in discovery.active_signals(self.goal) if row["kind"] == "post_assigned"]
        self.assertEqual(second["id"], first["id"])
        self.assertEqual(second["count"], 2)
        self.assertEqual(second["source_path"], discovery.path_key(moved))
        # identity_key を持たない既存の候補は従来どおりパスで決まる。
        legacy = discovery.candidate("open_note", path, ["L1"], "x")
        self.assertEqual(discovery.item_signal_id(legacy), discovery.signal_id(path, "open_note"))

    def test_root_escape_hidden_credentials_and_binary_are_excluded(self):
        outside = self.write("outside.md", "- [ ] outside")
        note = self.write("goal/notes/a.md", "- [ ] normal")
        self.write("goal/notes/credentials.md", "- [ ] credential")
        self.write("goal/notes/.private.md", "- [ ] hidden")
        self.write("goal/notes/image.md", "").write_bytes(b"- [ ] binary\0")
        self.write("goal/.goalie/discovery/private.md", "- [ ] output")
        try:
            (note.parent / "external.md").symlink_to(outside)
            (note.parent / "alias.md").symlink_to(note)
            (note.parent / "discovery").symlink_to(self.goal / ".goalie/discovery", target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("シンボリックリンクを作成できない")
        rows = discovery.goalie([self.goal], NOW)
        self.assertEqual([r["source_path"] for r in rows], [discovery.path_key(note)])
        self.assertEqual(discovery.signal_id(note, "open_note"),
                         discovery.signal_id(note.parent / "alias.md", "open_note"))

    def test_policy_changes_lock_conflict_and_save_failure(self):
        self.policy({"skill_feedback": {"enabled": False}})
        self.write("goal/notes/a.md", "- [ ] open")
        collect = discovery.harvest_sources

        def changed(config, now):
            result = collect(config, now)
            self.json("goal/policy.json", {"discovery": {"enabled": False}})
            return result

        with patch.object(discovery, "harvest_sources", side_effect=changed):
            self.assertEqual(self.harvest()[0], 1)
        self.assertFalse((self.goal / ".goalie/discovery/signals.jsonl").exists())
        self.policy({"skill_feedback": {"enabled": False}})
        with patch.object(goalie, "locked", side_effect=goalie.Busy):
            self.assertEqual(self.harvest()[0], 3)
        with patch.object(discovery, "_atomic_pair", side_effect=OSError("disk")):
            self.assertEqual(self.harvest()[0], 1)
        self.assertEqual(self.harvest()[0], 0)


class DiscoveryActTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.goal = self.root / "goal"
        self.sources = self.root / "sources"
        self.sources.mkdir()
        self.goals = self.root / "goals"
        self.goals.mkdir()
        self.ts = NOW.timestamp()
        goalie.init_goal(self.goal, "goal", self.ts)
        self.folder = discovery.index_dir(self.goal)
        self.policy = {"proactive_per_day": 3, "proactive_idle_min": 0, "discovery": {
            "enabled": True, "goal_root": str(self.goals),
            "collectors": {"plans": {"paths": [str(self.sources)]}, "skill_feedback": {"enabled": False}},
        }}
        self.save_policy()
        self.idle()

    def save_policy(self):
        goalie.write_json(self.goal / "policy.json", self.policy)

    def idle(self):
        state = goalie.load_state(self.goal)
        state.update(last_wake=goalie.iso(self.ts - 60), last_wake_ts=self.ts - 60, inflight=None)
        goalie.save_state(self.goal, state)

    def call(self, command, ts=None, goal=None, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            argv = ["posts" if command == "harvest" else "goal", command, "--dir", str(goal or self.goal)]
            if command in ("tick", "act", "harvest"):
                argv += ["--now", str(self.ts if ts is None else ts)]
            self.assertEqual(goalie.main([*argv, *args]), 0)
        return out.getvalue()

    def harvest(self, *names):
        for name in names:
            (self.sources / name).write_text("# 設計\n\n状態: 設計済み・未実装\n\nSECRET ORIGINAL\n", encoding="utf-8")
        self.call("harvest")

    def evaluate(self):
        self.assertEqual(self.call("tick"), "wake: proactive\n")
        return goalie.read_json(self.folder / "evaluation.json", {})

    def finish_evaluation(self, status="ok"):
        box = self.goal / goalie.JOB_BOX
        name = dt.datetime.fromtimestamp(self.ts + 1).strftime("%Y%m%d-%H%M%S%f") + "-abcdef-goalie.md"
        done = box / "done" / name
        done.parent.mkdir(parents=True, exist_ok=True)
        done.touch()
        if status is not None:
            result = box / "results" / name
            result.parent.mkdir(parents=True, exist_ok=True)
            result.write_text(f"status: {status}\n", encoding="utf-8")

    def outbox(self, evaluation, filename="01.json", goal=None, **change):
        label = next(iter(evaluation["sources"]))
        prop = {"kind": "propose", "title": "集計を実装する",
                "why": f"{label} の設計が未実装", "sources": [label], "size": "small",
                "risk": "readonly", "suggested_route": "goal", **change}
        path = (goal or self.goal) / "outbox" / filename
        goalie.write_json(path, prop)
        return path, prop

    def decision(self, proposal, status):
        proposal.update(status=status, decision={"at": goalie.iso(self.ts), "by": "tester", "reason": "確認済み"})
        goalie.write_json(self.folder / "proposals" / f'{proposal["id"]}.json', proposal)

    def history(self):
        return list(goalie.json_lines(self.folder / "history.jsonl"))

    def proposals(self, operation, *args):
        with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err:
            code = goalie.main(["proposal", operation, "--dir", str(self.goal), *args])
        return code, out.getvalue(), err.getvalue()

    def test_proposals_list_filters_and_order(self):
        self.assertEqual(self.proposals("list", "--json"), (0, "[]\n", ""))
        for ident, status, received in (
            ("p9", "pending", "2026-11-24T12:00:00+00:00"),
            ("p2", "pending", "2026-11-24T21:00:00+09:00"),
            ("p1", "pending", "2026-11-24T11:00:00+00:00"),
            ("p3", "approved", "2026-11-24T13:00:00+00:00"),
            ("p4", "rejected", "2026-11-24T10:00:00+00:00"),
        ):
            goalie.write_json(self.folder / "proposals" / f"{ident}.json", {
                "id": ident, "status": status, "received_at": received, "title": "集計する",
                "size": "small", "risk": "readonly", "suggested_route": "goal",
            })
        for options, expected in (
            ((), ["p2", "p9", "p1"]),
            (("--status", "approved"), ["p3"]),
            (("--status", "rejected"), ["p4"]),
            (("--status", "all"), ["p3", "p2", "p9", "p1", "p4"]),
        ):
            with self.subTest(options=options):
                code, out, err = self.proposals("list", "--json", *options)
                self.assertEqual((code, err), (0, ""))
                self.assertEqual([row["id"] for row in json.loads(out)], expected)
        code, out, err = self.proposals("list")
        self.assertEqual((code, err), (0, ""))
        header, first, *_ = out.splitlines()
        self.assertEqual(header.split(), ["ID", "状態", "規模", "リスク", "ルート", "題名"])
        self.assertEqual(first.split(), ["p2", "pending", "small", "readonly", "goal", "集計する"])

    def test_proposals_show_missing_and_queue_read_failure(self):
        code, out, err = self.proposals("show", "p999")
        self.assertEqual((code, out), (1, ""))
        self.assertIn("p999", err)
        path = self.folder / "proposals" / "p999.json"
        path.parent.mkdir(parents=True)
        path.write_text("{", encoding="utf-8")
        for options in (("list", "--json"), ("show", "p999")):
            code, out, err = self.proposals(*options)
            self.assertEqual((code, out), (1, ""))
            self.assertTrue(err)

    def test_proposals_decision_validation_and_replay(self):
        for ident, operation, status, opposite in (
            ("p1", "approve", "approved", "reject"),
            ("p2", "reject", "rejected", "approve"),
        ):
            with self.subTest(operation=operation):
                path = self.folder / "proposals" / f"{ident}.json"
                pending = {"id": ident, "status": "pending", "decision": None}
                goalie.write_json(path, pending)
                self.assertEqual(self.proposals(operation, ident, "--reason", " \t　")[0], 2)
                with goalie.locked(self.goal), patch.object(goalie, "LOCK_WAIT_SEC", 0):
                    self.assertEqual(self.proposals(operation, ident, "--reason", "確認済み")[0], 3)
                with patch.object(goalie.os, "replace", side_effect=OSError("保存失敗")):
                    code, _, err = self.proposals(operation, ident, "--reason", "確認済み")
                    self.assertEqual(code, 1)
                    self.assertIn("保存失敗", err)
                self.assertEqual(goalie.read_json(path, None), pending)
                with patch.object(goalie, "now_ts", return_value=self.ts), patch.object(
                        goalie.getpass, "getuser", return_value="tester"):
                    self.assertEqual(self.proposals(operation, ident, "--reason", " 確認済み ")[0], 0)
                record = {**pending, "status": status, "decision": {
                    "at": goalie.iso(self.ts), "by": "tester", "reason": "確認済み",
                }}
                self.assertEqual(goalie.read_json(path, None), record)
                with patch.object(goalie, "now_ts", return_value=self.ts + 60):
                    code, out, err = self.proposals(operation, ident, "--reason", "別の理由")
                self.assertEqual((code, err), (0, ""))
                for value in record["decision"].values():
                    self.assertIn(value, out)
                self.assertEqual(self.proposals(opposite, ident, "--reason", "別の判断")[0], 1)
                self.assertEqual(goalie.read_json(path, None), record)

    def test_proposals_show_evidence_and_registration_wait(self):
        self.policy["discovery"].pop("goal_root")
        self.save_policy()
        self.harvest("plan.md", "other.md")
        evaluation = self.evaluate()
        self.finish_evaluation()
        self.outbox(evaluation, sources=["plan.md", "other.md"], why="plan.md と other.md の候補")
        self.call("act")
        proposal, = goalie.proposal_queue(self.goal)
        ident = proposal["id"]
        self.assertEqual(self.proposals("approve", ident, "--reason", "内容を確認した")[0], 0)
        self.call("act")
        proposal, = goalie.proposal_queue(self.goal)
        self.assertIn("goal_root", proposal["registration_reason"])
        code, out, err = self.proposals("show", ident)
        self.assertEqual((code, err), (0, ""))
        for value in (proposal["why"], "small", "readonly", "goal", "approved", "内容を確認した",
                      "登録待ち", proposal["registration_reason"]):
            self.assertIn(value, out)
        self.assertEqual(len(proposal["evidence"]), 2)
        for source in proposal["evidence"]:
            self.assertIn(source["source_path"], out)
            for location in source["locations"]:
                self.assertIn(location, out)
        code, out, err = self.proposals("show", ident, "--json")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(json.loads(out), proposal)

    def test_regular_wake_and_evaluation_prompt(self):
        self.harvest("plan.md")
        goalie.write_json(self.goal / "inbox" / "event.json", {"text": "通常の出来事"})
        self.assertEqual(self.call("tick"), "wake: events\n")
        self.assertFalse((self.folder / "evaluation.json").exists())
        goalie.write_json(self.goal / "outbox" / "note.json", {"kind": "note", "body": "通常回"})
        self.call("act")
        evaluation = self.evaluate()
        prompt = (self.goal / ".goalie/prompt.md").read_text(encoding="utf-8")
        self.assertIn("unstarted_plan / plan.md", prompt)
        self.assertIn("5 件まで", prompt)
        for instruction in (
            "routine: 繰り返し発生し、手順・入力・完了条件・例外を定型化できる仕事",
            "既存ステートマシンの再利用、作成、改善",
            "goal: 継続的に進める仕事", "one-shot: 一回限りの仕事",
            "title と why にマシンの目的、入力、完了条件、例外",
            "その名前と改善理由", "既存マシンの失敗や要見直しは改善提案",
        ):
            self.assertIn(instruction, prompt)
        self.assertNotIn("evaluation_id", prompt)
        self.assertNotIn("SECRET ORIGINAL", prompt)
        self.assertNotIn(str(self.sources), prompt)
        self.assertEqual(goalie.load_state(self.goal)["inflight"]["evaluation_id"], evaluation["id"])
        self.assertEqual(goalie.load_state(self.goal)["proactive"], {goalie.today(self.ts): 1})

    def test_evaluation_gates(self):
        self.harvest("plan.md")
        hour = dt.datetime.fromtimestamp(self.ts).hour
        for key, value in (("proactive_per_day", 0), ("quiet_hours", f"{hour}:00-{(hour + 1) % 24}:00"),
                           ("wake_per_day", 1)):
            with self.subTest(key=key):
                state = goalie.load_state(self.goal)
                state["wakes"] = {goalie.today(self.ts): 1}
                goalie.save_state(self.goal, state)
                self.policy[key] = value
                self.save_policy()
                self.assertEqual(self.call("tick"), "")
                self.policy.pop(key)
                self.policy["proactive_per_day"] = 3
                self.save_policy()
        self.policy["discovery"]["proposals_per_day"] = 0
        self.save_policy()
        self.assertEqual(self.call("tick"), "")
        self.policy["discovery"]["proposals_per_day"] = 5
        self.save_policy()
        with (self.folder / "signals.jsonl").open("ab") as stream:
            stream.write(b"\n")
        self.assertEqual(self.call("tick"), "")
        self.assertFalse((self.folder / "evaluation.json").exists())

    def test_denials_and_acceptance(self):
        self.harvest("gone.md", "unreadable.md", "valid.md", "changed.md")
        evaluation = self.evaluate()
        self.finish_evaluation()
        (self.sources / "gone.md").unlink()
        unreadable = self.sources / "unreadable.md"
        if os.name == "nt":
            unreadable.unlink()
            unreadable.mkdir()
        else:
            unreadable.chmod(0)
        (self.sources / "changed.md").write_text("replacement", encoding="utf-8")
        for i, source in enumerate(("gone.md", "unreadable.md", "changed.md", "missing.md", "https://invalid.test")):
            self.outbox(evaluation, f"{i:02}.json", sources=[source], why=f"{source} の候補")
        self.outbox(evaluation, "05.json", why="出典の表記がない候補")
        self.outbox(evaluation, "06.json", size=[])
        self.outbox(evaluation, "07.json", kind="note")
        self.outbox(evaluation, "08.json", sources=["valid.md", "gone.md"], why="valid.md と gone.md")
        _, prop = self.outbox(evaluation, "09.json", sources=["valid.md"], why="valid.md の候補")
        self.assertNotIn("evaluation_id", prop)
        self.call("act")
        rows = list(goalie.json_lines(self.goal / "journal.jsonl"))
        self.assertEqual([row["result"] for row in rows if row["kind"] == "proposal"],
                         ["denied"] * 9 + ["accepted"])
        self.assertEqual(len(list((self.goal / ".goalie/outbox-done").glob("*.json"))), 10)
        proposal, = goalie.proposal_queue(self.goal)
        self.assertEqual(proposal["status"], "pending")
        self.assertIsNone(proposal["decision"])
        self.outbox(evaluation, "99.json")
        self.call("act")
        self.assertEqual(list(goalie.json_lines(self.goal / "journal.jsonl"))[-1]["result"], "denied")

    def test_midnight_and_outbox_retry(self):
        self.policy["discovery"]["proposals_per_day"] = 2
        self.save_policy()
        self.harvest("first.md", "second.md", "third.md")
        goalie.write_json(self.folder / "proposals" / "prior.json",
                       {"id": "prior", "received_at": goalie.iso(self.ts), "status": "rejected", "signal_ids": []})
        evaluation = self.evaluate()
        self.finish_evaluation()
        self.assertEqual(evaluation["remaining"], 1)
        for i, label in enumerate(evaluation["sources"]):
            self.outbox(evaluation, f"{i:02}.json", sources=[label], why=f"{label} の候補")
        tomorrow = self.ts + 86400
        replace = os.replace

        def crash(src, dst):
            if Path(src).parent == self.goal / "outbox":
                raise OSError("stopped before archive")
            return replace(src, dst)

        with patch.object(goalie.os, "replace", side_effect=crash), self.assertRaises(OSError):
            self.call("act", tomorrow)
        self.call("act", tomorrow)
        first, = [row for row in goalie.proposal_queue(self.goal) if row["id"] != "prior"]
        self.assertEqual(first["received_at"], goalie.iso(tomorrow))
        self.assertEqual(len(goalie.proposal_queue(self.goal)), 2)

    def test_mailbox_outcomes_and_late_result(self):
        self.harvest("plan.md")
        self.evaluate()
        box = self.goal / goalie.JOB_BOX

        def job_name(ts):
            return dt.datetime.fromtimestamp(ts).strftime("%Y%m%d-%H%M%S%f") + "-abcdef-goalie"

        withdrawn = box / "tmp" / (job_name(self.ts + 1) + ".withdrawn.md")
        withdrawn.parent.mkdir(parents=True)
        withdrawn.touch()
        self.call("act", self.ts + 2)
        row = list(goalie.json_lines(self.goal / "journal.jsonl"))[-1]
        self.assertEqual((row["result"], row["code"]), ("evaluation-failed", 3))

        self.ts += 60
        evaluation = self.evaluate()
        name = job_name(self.ts + 1) + ".md"
        running = box / "running" / name
        running.parent.mkdir()
        running.touch()
        self.call("act", self.ts + 5401)
        self.assertEqual(goalie.load_state(self.goal)["inflight"]["evaluation_id"], evaluation["id"])
        self.call("tick", self.ts + 5402)
        self.assertEqual(goalie.load_state(self.goal)["inflight"]["evaluation_id"], evaluation["id"])

        done = box / "done" / name
        done.parent.mkdir()
        result = box / "results" / name
        result.parent.mkdir()
        result.write_text("status: ok\n", encoding="utf-8")
        running.rename(done)
        self.call("act", self.ts + 5403)
        self.assertIsNone(goalie.load_state(self.goal)["inflight"])
        self.assertEqual(list(goalie.json_lines(self.goal / "journal.jsonl"))[-1]["result"], "empty")

    def test_evaluation_without_result_cannot_submit_proposal(self):
        self.harvest("plan.md")
        evaluation = self.evaluate()
        self.finish_evaluation(status=None)
        path, _ = self.outbox(evaluation)
        self.call("act")
        self.assertEqual(goalie.proposal_queue(self.goal), [])
        self.assertFalse(path.exists())
        self.assertIsNone(goalie.load_state(self.goal)["inflight"])
        row = list(goalie.json_lines(self.goal / "journal.jsonl"))[-1]
        self.assertEqual((row["result"], row["why"]), ("denied", "評価の終了コードが確認できない"))

    def test_empty_outbox_with_unknown_evaluation_result(self):
        self.harvest("plan.md")
        evaluation = self.evaluate()
        self.call("act")
        self.assertIsNone(goalie.load_state(self.goal)["inflight"])
        row = list(goalie.json_lines(self.goal / "journal.jsonl"))[-1]
        self.assertEqual((row["evaluation_id"], row["result"], row["code"]),
                         (evaluation["id"], "evaluation-unknown", None))

    def test_corrupt_queue_files_do_not_block_tick_or_act(self):
        self.harvest("plan.md")
        folder = self.folder / "proposals"
        partial = {"id": "partial", "status": "approved", "received_at": goalie.iso(self.ts)}
        goalie.write_json(folder / "partial.json", partial)
        goalie.write_json(folder / "incomplete.json", {"id": "incomplete", "status": "pending"})
        goalie.write_json(folder / "bad-date.json", {**partial, "id": "bad-date", "received_at": "invalid"})
        goalie.write_json(folder / "scalar.json", [])
        (folder / "broken.json").write_text("{", encoding="utf-8")
        self.assertEqual(goalie.proposal_queue(self.goal), [partial])
        evaluation = self.evaluate()
        self.finish_evaluation()
        self.outbox(evaluation)
        self.call("act")
        self.assertEqual(sorted(row["status"] for row in goalie.proposal_queue(self.goal)), ["approved", "pending"])

    def test_tick_journal_classifies_discovery_error_without_exception_text(self):
        with patch.object(discovery, "evaluation_material", side_effect=PermissionError("PRIVATE PATH")):
            self.assertEqual(self.call("tick"), "")
        journal = (self.goal / "journal.jsonl").read_text(encoding="utf-8")
        self.assertNotIn("PRIVATE PATH", journal)
        row = json.loads(journal.splitlines()[-1])
        self.assertEqual((row["result"], row["why"]), ("discovery-error", "読み書きの権限がありません"))

    def test_evaluation_hook(self):
        self.harvest("plan.md")
        self.evaluate()
        state = goalie.load_state(self.goal)
        policy = {"tools": {"allow": ["view", "web_fetch"], "web_allow": ["*"], "shell": "allow"}}

        def decide(name, **args):
            return goalie.decide(self.goal, self.goal, {"toolName": name, "toolArgs": args}, state, policy)

        for name, args in (("view", {"path": str(self.sources / "plan.md")}), ("view", {"path": "goal.md"}),
                           ("view", {"path": ".goalie/discovery/evaluation.json"}), ("view", {"path": "."}),
                           ("web_fetch", {"url": "https://example.test"}), ("write", {"path": "notes/log.md"}),
                           ("shell", {"command": "python -c pass"})):
            with self.subTest(name=name, args=args):
                self.assertIsNotNone(decide(name, **args))
        self.assertIsNone(decide("write", path="outbox/01.json"))
        self.assertIsNone(decide("view", path=".goalie/prompt.md"))
        script = Path(goalie.__file__).resolve().parent / "runner.py"
        command = f'python "{script}" next --dir "{self.goal}"'
        self.assertIsNone(decide("shell", command=command))
        self.assertIsNotNone(decide("shell", command=command + ' --box "/outside"'))
        running = self.goal / goalie.JOB_BOX / "running"
        running.mkdir(parents=True)
        for job_id, allowed in (("20261124-eval-dot", False), ("20261124-eval-goalie", True)):
            with self.subTest(job_id=job_id):
                (running / f"{job_id}.md").touch()
                command = f'python "{script}" done --dir "{self.goal}" --id {job_id} --status ok'
                self.assertEqual(decide("shell", command=command) is None, allowed)

    def test_evaluation_job_command_entry_points(self):
        goalie_script = Path(goalie.__file__).resolve()
        runner = goalie_script.with_name("runner.py")
        job_id = "20261124-eval-goalie"
        running = self.goal / goalie.JOB_BOX / "running"
        running.mkdir(parents=True)
        (running / f"{job_id}.md").touch()
        args = f'--dir "{self.goal}"'
        done = f'python "{goalie_script}" job done {args} --id {job_id} --status ok'
        for command, allowed in (
            (f'python "{goalie_script}" job next {args}', True),
            (done, True),
            (f'python "{goalie_script}" job dispatched {args} --id {job_id} --until 0 --chunk 0 --python python --stale 7200', True),
            (f'python "{goalie_script}" job finish {args} --id {job_id} --status ok', True),
            (done + ' --artifact "outbox/final report.txt" --artifact notes/summary.md', True),
            (done + ' --artifact ../outside.txt', False),
            (done + ' --artifact', False),
            (done + ' --artifact ""', False),
            (done + ' --artifact --artifact', False),
            (done + ' --status failed', False),
            (f'python "{goalie_script}" job next {args} --artifact notes/summary.md', False),
            (f'python "{goalie_script}" next {args}', False),
            (f'python "{runner}" job next {args}', False),
        ):
            with self.subTest(command=command):
                self.assertEqual(goalie.evaluation_job_command(self.goal, self.goal, command, {}), allowed)

    def test_decision_goal_retry_and_results(self):
        self.harvest("yes.md", "no.md")
        evaluation = self.evaluate()
        self.finish_evaluation()
        self.outbox(evaluation, "yes.json", sources=["yes.md"], why="yes.md の候補")
        self.outbox(evaluation, "no.json", sources=["no.md"], why="no.md の候補")
        self.call("act")
        for proposal in goalie.proposal_queue(self.goal):
            if proposal["sources"] == ["yes.md"]:
                approved = proposal
                self.assertEqual(self.proposals("approve", proposal["id"], "--reason", "確認済み")[0], 0)
            else:
                rejected = proposal
                self.assertEqual(self.proposals("reject", proposal["id"], "--reason", "確認済み")[0], 0)
        register = goalie.register_discovery

        def crash(*args):
            register(*args)
            raise KeyboardInterrupt

        with patch.object(goalie, "register_discovery", side_effect=crash), self.assertRaises(KeyboardInterrupt):
            self.call("act")
        self.call("act")
        self.call("act")
        target, = self.goals.iterdir()
        self.assertEqual(target.name, approved["id"])
        self.assertEqual([row["event"] for row in self.history() if row["proposal_id"] == approved["id"]],
                         ["decision", "registered"])
        self.assertEqual([row["event"] for row in self.history() if row["proposal_id"] == rejected["id"]], ["decision"])
        state = goalie.load_state(target)
        self.assertEqual(state["status"], "active")
        self.assertEqual(self.call("tick", self.ts, target), "wake: start\n")
        checks = self.root / "checks"
        checks.mkdir()
        for outcome in ("progress", "pending", "success"):
            policy = goalie.load_policy(target)
            if outcome == "pending":
                policy["done_check"] = []
            else:
                script = checks / "done.py"
                script.write_text(f"raise SystemExit({1 if outcome == 'progress' else 0})\n", encoding="utf-8")
                policy["done_check"] = [sys.executable, str(script)]
            goalie.write_json(target / "policy.json", policy)
            if outcome != "pending":
                register_configured(target, "done_check")   # 人の明示登録（ウィザードで y と同じ）
            goalie.write_json(target / "outbox" / "done.json", {"kind": "done"})
            self.call("act", self.ts, target)
            self.call("act")
            self.assertEqual(self.history()[-1]["status"], outcome)
            self.assertEqual(self.history()[-1]["proposal_id"], approved["id"])
        self.call("act")
        self.assertEqual(len([row for row in self.history() if row["event"] == "result"]), 3)

    def test_routine_uses_existing_creation_and_records_linked_runs(self):
        worker = self.root / "worker"
        goalie.init_goal(worker, "worker", self.ts)
        sm = self.root / "skills/statemachine-use/scripts/next_state.py"
        sm.parent.mkdir(parents=True)
        sm.touch()
        goalie.write_json(worker / "policy.json", {"routines": {"skills_dirs": [str(self.root / "skills")]}})
        self.policy["discovery"]["routine_dir"] = str(worker)
        self.save_policy()
        self.harvest("plan.md")
        evaluation = self.evaluate()
        self.finish_evaluation()
        self.outbox(evaluation, suggested_route="routine")
        self.call("act")
        proposal, = goalie.proposal_queue(self.goal)
        self.decision(proposal, "approved")
        self.call("act")
        self.call("act")
        proposal, = goalie.proposal_queue(self.goal)
        ref = proposal["execution_ref"]
        state = goalie.load_state(worker)
        job = state["routine"]
        self.assertEqual((job["mode"], job["id"]), ("create", ref["job_id"]))
        self.assertEqual(len(list((worker / "inbox").glob("*.json"))), 1)
        (Path(job["draft"]) / "workflow.yaml").write_text("states: {}", encoding="utf-8")
        goalie.write_json(worker / "outbox" / "created.json", {"kind": "routine", "action": "created", "id": job["id"]})
        with patch.object(goalie.routines, "dry_run", return_value=(True, "")), patch.object(
                goalie.routines, "describe", return_value={"inputs": {}}):
            self.call("act", self.ts, worker)
        trial = goalie.load_state(worker)["routine"]
        self.assertEqual(trial["mode"], "trial")
        goalie.write_json(worker / "outbox" / "result.json",
                       {"kind": "routine", "action": "result", "id": trial["id"], "ok": True})
        self.call("act", self.ts, worker)
        self.call("act")
        self.assertEqual(self.history()[-1]["status"], "progress")
        self.assertEqual(self.history()[-1]["execution_ref"]["run_id"], trial["id"])
        for escalate in (True, False):
            state = goalie.load_state(worker)
            job = goalie.routines.new_job(state, "run", self.ts, name=ref["machine"], path=str(worker),
                                       discovery_id=proposal["id"], discovery_job=ref["job_id"])
            goalie.save_state(worker, state)
            goalie.write_json(worker / "outbox" / "result.json",
                           {"kind": "routine", "action": "result", "id": job["id"], "ok": True, "escalate": escalate})
            self.call("act", self.ts, worker)
            self.call("act")
            self.assertEqual(self.history()[-1]["status"], "failed" if escalate else "success")
            self.assertEqual(self.history()[-1]["proposal_id"], proposal["id"])

    def test_receipt_recounts_destination_day_and_limits_outbox_replay(self):
        self.policy["discovery"]["proposals_per_day"] = 2
        self.save_policy()
        self.harvest("a.md", "b.md", "c.md")
        evaluation = self.evaluate()
        self.finish_evaluation()
        tomorrow = self.ts + 86400
        goalie.write_json(self.folder / "proposals/prior.json", {
            "id": "prior", "received_at": goalie.iso(tomorrow), "status": "rejected", "signal_ids": [],
        })
        for i, label in enumerate(evaluation["sources"]):
            self.outbox(evaluation, f"{i}.json", sources=[label], why=f"{label} の候補")
        self.call("act", tomorrow)
        self.assertEqual(evaluation["remaining"], 2)
        self.assertEqual(len(goalie.proposal_queue(self.goal)), 2)
        self.call("act", tomorrow)
        self.assertEqual(len(goalie.proposal_queue(self.goal)), 2)

    def test_goal_overlap_delivers_one_inbox_event(self):
        self.harvest("plan.md")
        target = self.goals / "existing"
        goalie.init_goal(target, "existing", self.ts)
        (target / "goal.md").write_text(f'出典 `{self.sources / "plan.md"}`', encoding="utf-8")
        evaluation = self.evaluate()
        self.finish_evaluation()
        self.outbox(evaluation)
        self.call("act")
        proposal, = goalie.proposal_queue(self.goal)
        self.assertEqual(proposal["append_target"]["dir"], str(target))
        self.decision(proposal, "approved")
        with goalie.locked(target):
            self.call("act")
        pending, = goalie.proposal_queue(self.goal)
        self.assertIn("使用中", pending["registration_reason"])
        self.call("act")
        self.call("act")
        event, = (target / "inbox").glob("*.json")
        self.assertEqual(goalie.read_json(event, {})["proposal_id"], proposal["id"])
        self.assertEqual(list(self.goals.iterdir()), [target])
        self.assertEqual(self.call("tick", self.ts, target), "wake: start,events\n")
        goalie.write_json(target / "outbox" / "done.json", {"kind": "done"})
        self.call("act", self.ts, target)
        self.call("act")
        self.assertEqual(self.history()[-1]["status"], "pending")

    def test_existing_routine_checks_version_approval_and_tracks_real_run(self):
        worker = self.root / "worker"
        goalie.init_goal(worker, "worker", self.ts)
        sm = self.root / "skills/statemachine-use/scripts/next_state.py"
        sm.parent.mkdir(parents=True)
        sm.touch()
        goalie.write_json(worker / "policy.json", {"routines": {"skills_dirs": [str(self.root / "skills")]}})
        self.policy["discovery"]["routine_dir"] = str(worker)
        self.save_policy()
        self.harvest("plan.md")
        machine = worker / ".statemachine" / "daily"
        machine.mkdir(parents=True)
        (machine / "workflow.yaml").write_text("states: {}", encoding="utf-8")
        goalie.routines.save_registry(worker, {"daily": {"source_paths": [str(self.sources / "plan.md")]}})
        evaluation = self.evaluate()
        self.finish_evaluation()
        self.outbox(evaluation, suggested_route="routine")
        self.call("act")
        proposal, = goalie.proposal_queue(self.goal)
        self.assertEqual(proposal["append_target"]["machine"], "daily")
        self.decision(proposal, "approved")
        with patch.object(goalie.routines, "read_workflow", return_value={}):
            self.call("act")
            state = goalie.load_state(worker)
            approval, = state["approvals"]
            self.assertEqual(approval["action"], "routine.approve")
            self.assertNotIn("routine", state)
            self.call("act")
            self.assertEqual(len(goalie.load_state(worker)["approvals"]), 1)
            for status in ("rejected", "expired"):
                with self.subTest(status=status):
                    approval["status"] = status
                    goalie.save_state(worker, state)
                    self.call("act")
                    previous_id = approval["id"]
                    previous_count = len(state["approvals"])
                    state = goalie.load_state(worker)
                    self.assertEqual(len(state["approvals"]), previous_count + 1)
                    approval = state["approvals"][-1]
                    self.assertNotEqual(approval["id"], previous_id)
                    self.assertEqual(approval["status"], "pending")
            approval["status"] = "approved"
            goalie.save_state(worker, state)
            self.call("act", self.ts, worker)
            self.call("act")
        job = goalie.load_state(worker)["routine"]
        self.assertEqual((job["mode"], job["name"]), ("run", "daily"))
        goalie.write_json(worker / "outbox" / "result.json",
                       {"kind": "routine", "action": "result", "id": job["id"], "ok": True})
        self.call("act", self.ts, worker)
        self.call("act")
        self.assertEqual(self.history()[-1]["status"], "success")
        self.assertEqual(self.history()[-1]["execution_ref"]["run_id"], job["id"])

    def test_candidate_order_and_root_collisions(self):
        other = self.root / "other"
        other.mkdir()
        self.policy["discovery"]["collectors"]["plans"]["paths"].append(str(other))
        self.save_policy()
        (other / "plan.md").write_text("状態: 未着手\n", encoding="utf-8")
        self.harvest("plan.md", "first.md")
        (other / "plan.md").unlink()
        (self.sources / "plan.md").unlink()
        self.harvest("first.md")
        (self.sources / "plan.md").write_text("状態: 未着手\n", encoding="utf-8")
        (other / "plan.md").write_text("状態: 未着手\n", encoding="utf-8")
        self.call("harvest")
        evaluation = self.evaluate()
        labels = list(evaluation["sources"])
        self.assertEqual(labels[0], "first.md")
        self.assertEqual(len(labels), 3)
        self.assertTrue(all(label.startswith("root-") and label.endswith("/plan.md") for label in labels[1:]))
        self.assertEqual({evaluation["sources"][label][0]["source_path"] for label in labels[1:]},
                         {discovery.path_key(self.sources / "plan.md"), discovery.path_key(other / "plan.md")})

    def test_propose_without_matching_evaluation_is_denied(self):
        self.harvest("plan.md")
        evaluation = self.evaluate()
        self.finish_evaluation()
        goalie.write_json(self.folder / "evaluation.json", {**evaluation, "id": "another"})
        self.outbox(evaluation)
        self.call("act")
        self.assertEqual(goalie.proposal_queue(self.goal), [])
        row = list(goalie.json_lines(self.goal / "journal.jsonl"))[-1]
        self.assertEqual(row["result"], "denied")
        self.assertEqual(row["why"], "対応する評価資料がありません")


class DiscoveryPhase2Tests(unittest.TestCase):
    setUp = DiscoveryActTests.setUp
    save_policy = DiscoveryActTests.save_policy
    idle = DiscoveryActTests.idle
    call = DiscoveryActTests.call
    harvest = DiscoveryActTests.harvest
    evaluate = DiscoveryActTests.evaluate
    finish_evaluation = DiscoveryActTests.finish_evaluation
    outbox = DiscoveryActTests.outbox
    history = DiscoveryActTests.history
    proposals = DiscoveryActTests.proposals

    def receive(self, *, size="small", risk="readonly", **settings):
        self.policy["discovery"].update(settings)
        self.save_policy()
        self.harvest("plan.md")
        evaluation = self.evaluate()
        self.finish_evaluation()
        self.outbox(evaluation, size=size, risk=risk)
        self.call("act")
        proposal, = goalie.proposal_queue(self.goal)
        return proposal

    def receipts(self):
        return [row for row in goalie.json_lines(self.goal / "journal.jsonl") if row["kind"] == "proposal"]

    def assert_pending(self, proposal):
        self.assertEqual(proposal["status"], "pending")
        self.assertIsNone(proposal["decision"])
        self.assertNotIn("auto", self.receipts()[-1])

    def test_readonly_is_approved_and_registered_by_next_act(self):
        proposal = self.receive(auto_execute=["readonly"])
        self.assertEqual(proposal["status"], "approved")
        self.assertEqual(proposal["decision"]["by"], "policy")
        self.assertEqual(proposal["decision"]["at"], goalie.iso(self.ts))
        self.assertIn("auto_execute", proposal["decision"]["reason"])
        receipt, = self.receipts()
        self.assertEqual(receipt["auto"], "readonly")
        self.assertEqual(self.history(), [])

        self.call("act")
        self.assertTrue((self.goals / proposal["id"] / "state.json").is_file())
        decision, = [row for row in self.history() if row["event"] == "decision"]
        self.assertEqual(decision["proposal_id"], proposal["id"])
        self.assertEqual(decision["status"], "approved")
        self.assertEqual(decision["decision"], proposal["decision"])

    def test_current_policy_can_require_manual_approval_before_registration(self):
        proposal = self.receive(size="medium", auto_execute=["readonly"], require_approval=[])
        self.policy["discovery"]["require_approval"] = ["medium以上"]
        self.save_policy()
        self.call("act")
        queued, = goalie.proposal_queue(self.goal)
        self.assertEqual(queued["status"], "pending")
        self.assertFalse((self.goals / proposal["id"]).exists())
        self.assertEqual(self.proposals("approve", "discovery:" + proposal["id"], "--reason", "確認済み")[0], 0)
        self.assertEqual(self.proposals("approve", proposal["id"], "--reason", "確認済み")[0], 0)
        self.call("act")
        self.call("act")
        self.assertTrue((self.goals / proposal["id"] / "state.json").is_file())
        self.assertEqual(sum(row.get("proposal_id") == proposal["id"] and row.get("event") == "decision"
                             for row in self.history()), 1)

    def test_small_local_write_is_approved(self):
        proposal = self.receive(risk="local-write", auto_execute=["small/local-write"])
        self.assertEqual(proposal["status"], "approved")
        self.assertEqual(self.receipts()[-1]["auto"], "small/local-write")

    def test_medium_readonly_needs_approval(self):
        self.assert_pending(self.receive(size="medium", auto_execute=["readonly"]))

    def test_large_readonly_needs_approval(self):
        self.assert_pending(self.receive(size="large", auto_execute=["readonly"]))

    def test_small_external_stays_pending(self):
        self.assert_pending(self.receive(risk="external", auto_execute=["readonly", "small/local-write"]))

    def test_medium_local_write_does_not_match(self):
        self.assert_pending(self.receive(size="medium", risk="local-write",
                                         auto_execute=["small/local-write"], require_approval=[]))

    def test_default_auto_execute_leaves_readonly_pending(self):
        self.assert_pending(self.receive())

    def test_medium_readonly_is_approved_without_approval_rules(self):
        proposal = self.receive(size="medium", auto_execute=["readonly"], require_approval=[])
        self.assertEqual(proposal["status"], "approved")

    def test_max_pending_allows_auto_approval_at_capacity(self):
        self.policy["discovery"].update(max_pending=1, auto_execute=["readonly"])
        self.save_policy()
        self.harvest("a.md", "b.md", "c.md")
        evaluation = self.evaluate()
        self.finish_evaluation()
        for i, label in enumerate(("a.md", "b.md", "c.md")):
            self.outbox(evaluation, f"{i:02}.json", sources=[label], why=f"{label} の候補",
                        size="medium" if i < 2 else "small")
        self.call("act")

        first, second, third = self.receipts()
        self.assertEqual(first["result"], "accepted")
        self.assertEqual((second["result"], second["why"]), ("denied", "承認待ちの提案が上限（1件）に達しています"))
        self.assertEqual((third["result"], third["auto"]), ("accepted", "readonly"))
        self.assertEqual({row["sources"][0]: row["status"] for row in goalie.proposal_queue(self.goal)},
                         {"a.md": "pending", "c.md": "approved"})
        self.assertEqual(len(list((self.folder / "proposals").glob("*.json"))), 2)

    def test_pending_is_unlimited_by_default(self):
        self.harvest("a.md", "b.md", "c.md")
        evaluation = self.evaluate()
        self.finish_evaluation()
        for i, label in enumerate(evaluation["sources"]):
            self.outbox(evaluation, f"{i:02}.json", sources=[label], why=f"{label} の候補")
        self.call("act")
        self.assertEqual([row["status"] for row in goalie.proposal_queue(self.goal)], ["pending"] * 3)

    def test_auto_approval_consumes_daily_quota(self):
        self.policy["discovery"].update(auto_execute=["readonly"], proposals_per_day=2)
        self.save_policy()
        self.harvest("a.md", "b.md")
        evaluation = self.evaluate()
        self.assertEqual(evaluation["remaining"], 2)
        self.policy["discovery"]["proposals_per_day"] = 1
        self.save_policy()
        self.finish_evaluation()
        self.outbox(evaluation, "01.json", sources=["a.md"], why="a.md の候補")
        self.outbox(evaluation, "02.json", sources=["b.md"], why="b.md の候補")
        self.call("act")

        proposal, = goalie.proposal_queue(self.goal)
        self.assertEqual(proposal["status"], "approved")
        first, second = self.receipts()
        self.assertEqual((first["result"], first["auto"]), ("accepted", "readonly"))
        self.assertEqual((second["result"], second["why"]), ("denied", "提案の受付枠を使い切りました"))


if __name__ == "__main__":
    unittest.main()
