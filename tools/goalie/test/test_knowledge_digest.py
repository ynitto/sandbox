"""ナレッジのまとめ（knowledge_digest）を確かめる。集約マークダウンは intake_fixtures が外の仕組みの役で書く。"""
import datetime as dt
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import intake_fixtures as fixtures
import knowledge_digest as kd
import learning

NOW = dt.datetime(2026, 12, 26, 10, 0, tzinfo=dt.timezone(dt.timedelta(hours=9)))
WORDS = ("デプロイ", "セキュリティ", "バックアップ", "ライセンス")


class DigestTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.ws, self.vault = root / "hub", root / "vault"
        self.shared, self.private = self.vault / "集約", self.vault / "非共有"
        for folder in (self.ws / ".goalie", self.vault, self.shared, self.private):
            folder.mkdir(parents=True)
        fixtures.configure(self.ws, public=[self.shared], private=[self.private])
        (self.ws / ".goalie/obsidian.json").write_text(json.dumps({"vault": str(self.vault)}), encoding="utf-8")
        self.wiki = self.vault / "llm-wiki"
        self.configure(min_units=2)

    def configure(self, **block):
        path = self.ws / fixtures.CONFIG
        data = json.loads(path.read_text(encoding="utf-8"))
        data.setdefault("knowledge_digest", {}).update(block)
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    def post(self, name, body, *, place="public", day=1, thread=None, **attrs):
        root = self.shared if place == "public" else self.private
        return fixtures.post_file(root, f"teams/{name}.md", id=name, body=body, visibility=place,
                                  posted_at=f"2026-12-{day:02d}T09:00:00+09:00", thread_id=thread or name,
                                  title=attrs.pop("title", name), **attrs)

    def run_digest(self, **options):
        return kd.run(self.ws, now=NOW, **options)

    def note(self, word, place="public"):
        folder = self.wiki / ("private/digest" if place == "private" else "digest")
        return (folder / f"{word}.md").read_text(encoding="utf-8")

    def shared_text(self):
        return "".join(p.read_text(encoding="utf-8") for p in self.wiki.rglob("*.md")
                       if "private" not in p.relative_to(self.wiki).parts)

    def ledger(self):
        return kd.load_ledger(self.ws)

    # ------------------------------------------------------------ 骨格・学習なし

    def test_builds_topic_skeleton_without_learning(self):
        self.post("a1", "デプロイの手順を決めました。明日デプロイします。", day=1, author="田中",
                  url="https://example.invalid/a1")
        self.post("a2", "デプロイが終わりました", day=2, author="佐藤")
        self.post("z1", "週末の天気", day=3, channel="random")
        result = self.run_digest()
        self.assertEqual((result["state"], result["posts"], result["waiting"]), ("done", 2, 1))
        self.assertFalse((self.ws / ".goalie/learning.jsonl").exists())   # 学習台帳なしで動く
        text = self.note("デプロイ")
        self.assertIn("generated_by: goalie", text)
        self.assertIn('id: "public|teams:general:a1"', text)
        self.assertIn("version: ", text)
        self.assertIn("updated_at: ", text)
        for part in ("# デプロイ", "## 要点", "## 時系列と出典", "書き手 2 人", "デプロイの手順を決めました。",
                     "[元の投稿](<https://example.invalid/a1>)", "`a2`"):
            self.assertIn(part, text)
        self.assertNotIn("週末", self.shared_text())   # 足切り: 1 回しか出ない話題はまとめない
        self.assertIn("/private/", (self.wiki / ".gitignore").read_text(encoding="utf-8"))
        # 変わらなければ書き直さない（開いたままのファイルを置き換えない）
        stamp = (self.wiki / "digest/デプロイ.md").stat().st_mtime_ns
        self.assertEqual(self.run_digest()["posts"], 0)
        self.assertEqual((self.wiki / "digest/デプロイ.md").stat().st_mtime_ns, stamp)

    def test_learning_disabled_gives_same_result(self):
        self.configure(min_units=2)
        path = self.ws / fixtures.CONFIG
        data = json.loads(path.read_text(encoding="utf-8"))
        data["learning"] = False
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        self.post("a1", "デプロイの件", day=1)
        self.post("a2", "デプロイの件", day=2)
        self.assertEqual(self.run_digest()["posts"], 2)
        self.assertIn("`a1`", self.note("デプロイ"))

    # ------------------------------------------------------------ 上限と継続

    def topics(self):
        for index, word in enumerate(WORDS):          # 古い話題から順に、どれも 2 スレッドずつ
            for n in (1, 2):
                self.post(f"{word}{n}", f"{word}の件です", day=index * 5 + n)

    def test_limits_and_continues_until_backlog_drains(self):
        self.topics()
        first = self.run_digest(max_topics=2, max_posts=3)
        # 枠の半分は新しい話題、残りは最も古い未処理の話題。投稿の枠はトピックに均等に配る。
        self.assertEqual(first["topics"], ["digest/ライセンス.md", "digest/デプロイ.md"])
        self.assertEqual((first["posts"], first["remaining"]), (3, 5))
        processed = len(self.ledger()["posts"])
        runs = 1
        while self.run_digest(max_topics=2, max_posts=3)["remaining"]:
            runs += 1
            self.assertGreater(len(self.ledger()["posts"]), processed)   # 続きから進む
            processed = len(self.ledger()["posts"])
            self.assertLess(runs, 5)
        for word in WORDS:
            text = self.note(word)
            self.assertIn(f"`{word}1`", text)
            self.assertIn(f"`{word}2`", text)
        self.assertEqual(self.run_digest()["posts"], 0)

    def test_new_posts_do_not_starve_old_topics(self):
        self.topics()
        seen = set()
        for day in range(3):
            # 毎回、新しい話題に続報が届いても、古い話題は後回しにならない
            self.post(f"新着{day}", "ライセンスの続報", day=25, thread="ライセンス1")
            result = self.run_digest(max_topics=2, max_posts=2)
            seen.update(result["topics"])
        self.assertIn("digest/デプロイ.md", seen)
        self.assertIn("digest/セキュリティ.md", seen)

    def test_single_slot_alternates_even_when_posts_limit_is_smaller(self):
        self.topics()
        self.assertEqual(self.run_digest(max_topics=1)["topics"], ["digest/ライセンス.md"])
        self.post("fresh", "ライセンスの続報", day=25, thread="ライセンス1")
        self.assertEqual(self.run_digest(max_topics=1)["topics"], ["digest/デプロイ.md"])
        self.assertEqual(self.run_digest(max_posts=1)["topics"], ["digest/ライセンス.md"])
        self.post("next", "ライセンスの続報", day=26, thread="ライセンス1")
        self.assertEqual(self.run_digest(max_posts=1)["topics"], ["digest/セキュリティ.md"])

    def test_source_scope_boundaries_include_discovery_and_thread_ids(self):
        for name, source, scope in [("a", "teams", "general"), ("b", "mail", "general"), ("c", "teams", "other")]:
            self.post(name, "デプロイの件", source=source, scope=scope, thread="same", title="連絡")
        self.assertEqual(self.run_digest()["waiting"], 3)
        self.configure(min_units=1)
        self.assertEqual(self.run_digest()["posts"], 3)
        topics = self.ledger()["topics"]
        self.assertEqual(len(topics), 3)
        self.assertEqual(len({t["file"] for t in topics.values()}), 3)
        for topic in topics.values():
            self.assertEqual(len(topic["posts"]), 1)

    def test_cross_topic_only_accepts_explicit_ids_and_visibility(self):
        self.configure(cross_topics=[{"visibility": "public", "alias": "配布計画",
                                      "ids": ["teams:general:a", "mail:other:b", "teams:general:secret"]}])
        self.post("a", "デプロイの件")
        self.post("b", "配布の件", source="mail", scope="other")
        self.post("secret", "非共有です", place="private")
        self.assertEqual(self.run_digest()["posts"], 2)
        self.post("c", "配布計画", thread="a")
        self.run_digest()
        text = self.note("配布計画")
        for fragment in ('aliases: ["配布計画"]', "teams:general:a", "mail:other:b"):
            self.assertIn(fragment, text)
        self.assertNotIn("secret", text)
        self.assertNotIn("teams:general:c", text)

    def test_summary_requires_current_version_and_matching_visibility(self):
        import feed_events as fe
        self.post("a", "デプロイの件")
        self.post("b", "デプロイの続き")
        event = {"identities": ["teams:general:a", "teams:general:b"]}
        items, _ = kd.intake.load(self.ws)
        verdict = {"summary": "当初の要約", "visibility": "public",
                   "pin": fe.pin(event, {i["identity"]: i for i in items})}
        self.run_digest()  # 判定が次の回で届いても反映する
        with (patch("feed_events.load", return_value={"events": {"e": event}}),
              patch("feed_triage.judged", return_value={"e": verdict})):
            self.run_digest()
            self.assertIn("当初の要約", self.note("デプロイ"))
            self.post("b", "デプロイは延期")
            self.run_digest()
            self.assertNotIn("当初の要約", self.note("デプロイ"))
            items, _ = kd.intake.load(self.ws)
            current = {i["identity"]: i for i in items}
            verdict.update(pin=fe.pin(event, current), visibility="private")
            self.assertFalse(kd.feed_summaries(self.ws, current))

    def test_vault_links_metadata_and_external_path(self):
        self.post("a1", "デプロイの件")
        self.post("a2", "デプロイの件")
        self.run_digest()
        text = self.note("デプロイ")
        for fragment in ('[[集約/teams/a1|a1]]', '[[集約/teams/a2|a2]]', 'tags: ["goalie/digest", "goalie/public"]',
                         'aliases: ["デプロイ"]', 'keywords: ["デプロイ"'):
            self.assertIn(fragment, text)
        outside = self.vault.parent / "external"
        self.shared.rename(outside)
        fixtures.configure(self.ws, public=[outside], private=[self.private])
        self.run_digest()
        text = self.note("デプロイ")
        self.assertIn((outside / "teams/a1.md").as_posix(), text)
        self.assertNotIn("[[", text)

    def test_private_failure_redacts_paths_and_retries(self):
        self.configure(min_units=1)
        self.post("secretID", "デプロイの件", place="private", title="部外秘")
        with patch.object(kd, "write_note", side_effect=OSError("secretID 部外秘 デプロイ.md")):
            result = self.run_digest()
        self.assertTrue(result["skipped"])
        for secret in ("secretID", "部外秘", "デプロイ", ".md"):
            self.assertNotIn(secret, str(result))
        self.assertFalse(self.ledger()["posts"])
        self.assertEqual(self.run_digest()["posts"], 1)

    def test_settings_fall_back_to_defaults(self):
        self.configure(max_topics=True, max_posts=0, min_units="3")
        conf = kd.settings(self.ws)
        self.assertEqual((conf["max_topics"], conf["max_posts"], conf["min_units"]),
                         (kd.MAX_TOPICS, kd.MAX_POSTS, kd.MIN_UNITS))

    # ------------------------------------------------------------ トピックの同一性・学習の補助

    def test_thread_stays_in_its_topic_across_runs(self):
        self.post("a1", "デプロイの件", day=1)
        self.post("a2", "デプロイの件", day=2)
        self.run_digest()
        # 同じスレッドの続報は、語が違っても同じトピックに束ねる
        self.post("a3", "了解です。明日見ます", day=3, thread="a1")
        self.assertEqual(self.run_digest()["topics"], ["digest/デプロイ.md"])
        self.assertIn("`a3`", self.note("デプロイ"))
        self.assertEqual(set(self.ledger()["topics"]), {"public|teams:general|kw:デプロイ"})

    def learn(self, sender):
        rows = [learning.feedback("triage", learning.subject("event", f"e{n}", "v"), [f"sender:{sender}"], "L4",
                                  "adopted", key=f"triage:e{n}:pin", now=NOW, scope="teams:channel",
                                  evidence="human", op="pin") for n in range(4)]
        self.assertEqual(learning.record(self.ws, rows), 4)

    def test_learning_only_reorders_the_fresh_slots(self):
        self.post("old1", "ライセンスの件", day=1, author="部長")
        self.post("old2", "ライセンスの件", day=2, author="部長")
        self.post("new1", "デプロイの件", day=10, author="同僚")
        self.post("new2", "デプロイの件", day=11, author="同僚")
        self.learn("部長")
        result = self.run_digest(max_topics=1)
        self.assertEqual(result["topics"], ["digest/ライセンス.md"])
        self.assertEqual(self.run_digest(max_topics=1)["topics"], ["digest/デプロイ.md"])

    def test_without_learning_fresh_slot_is_newest(self):
        self.post("old1", "ライセンスの件", day=1, author="部長")
        self.post("old2", "ライセンスの件", day=2, author="部長")
        self.post("new1", "デプロイの件", day=10, author="同僚")
        self.post("new2", "デプロイの件", day=11, author="同僚")
        self.assertEqual(self.run_digest(max_topics=1)["topics"], ["digest/デプロイ.md"])

    # ------------------------------------------------------------ 非共有

    def test_private_topics_are_isolated(self):
        self.post("p1", "デプロイの社外秘メモ", place="private", day=1)
        self.post("p2", "デプロイの社外秘メモ二", place="private", day=2)
        self.post("s1", "デプロイの件", day=3)
        self.post("s2", "デプロイの件", day=4)
        result = self.run_digest()
        self.assertEqual(sorted(result["topics"]), sorted(["digest/デプロイ.md", "（非共有）"]))
        private = self.note("デプロイ", "private")
        self.assertIn("visibility: private", private)
        self.assertIn("社外秘", private)
        shared = self.shared_text()
        self.assertIn("[[非共有/teams/p1|p1]]", private)
        self.assertIn("goalie/private", private)
        for secret in ("社外秘", "p1", "p2", "非共有/", "goalie/private"):
            self.assertNotIn(secret, shared)
        self.assertIn("/*", (self.wiki / "private/.gitignore").read_text(encoding="utf-8"))

    def test_post_moved_to_private_leaves_shared_note(self):
        self.post("a1", "デプロイの件", day=1)
        moved = self.post("a2", "デプロイの続き", day=2)
        self.run_digest()
        self.assertIn("`a2`", self.note("デプロイ"))
        moved.unlink()
        self.post("a2", "デプロイの続き", place="private", day=2, scope="general")
        result = self.run_digest(max_posts=1)
        self.assertEqual(result["removed"], 1)
        shared = self.shared_text()
        self.assertNotIn("teams:general:a2", shared)
        self.assertNotIn("`a2`", shared)
        self.assertNotIn("続き", shared)

    # ------------------------------------------------------------ 手書き・版・削除

    def test_forced_removal_rebuilds_damaged_shared_notes(self):
        for n, marker in enumerate(("generated_by: goalie", kd.BEGIN, kd.END)):
            with self.subTest(marker=marker):
                word = WORDS[n]
                name = f"secret{n}"
                self.post(f"keep{n}", word + "の件")
                path = self.post(name, word + "の機密本文", title="機密件名", url="https://example.invalid/hidden")
                self.run_digest()
                note = self.wiki / f"digest/{word}.md"
                damaged = note.read_text().replace(marker, "") + "手書き"
                note.write_text(damaged)
                if n == 2:
                    self.post(name, "", deleted="true")
                else:
                    path.unlink()
                    self.post(name, word + "の機密本文", place="private")
                result = self.run_digest(max_posts=1)
                self.assertEqual(result["removed"], 1)
                self.assertIn("警告", kd.describe(result))
                self.assertIn(damaged, [p.read_text() for p in (self.wiki / "private/digest").glob("*.bak")])
                for token in (name, "機密本文", "機密件名", "example.invalid/hidden"):
                    self.assertNotIn(token, self.shared_text())
                self.assertIn(f"keep{n}", note.read_text())
                self.assertEqual(self.run_digest()["removed"], 0)

    def test_private_backup_failure_does_not_block_removal(self):
        self.post("keep", "デプロイの件")
        moved = self.post("hidden", "デプロイの機密本文")
        self.run_digest()
        note = self.wiki / "digest/デプロイ.md"
        note.write_text(note.read_text().replace(kd.END, ""))
        moved.unlink()
        self.post("hidden", "デプロイの機密本文", place="private")
        with patch("knowledge_digest.prepare_private", return_value="除外を確認できません"):
            result = self.run_digest()
        self.assertEqual(result["removed"], 1)
        self.assertIn("退避に失敗", kd.describe(result))
        self.assertNotIn("機密本文", self.shared_text())
        self.assertFalse(list(self.wiki.rglob("*.bak")))

    def test_cross_changes_and_edits_wait_for_their_slot(self):
        self.configure(min_units=1)
        self.post("a", "デプロイの旧本文")
        self.run_digest()
        self.configure(cross_topics=[{"visibility": "public", "alias": "別名", "ids": ["teams:general:a"]}])
        self.post("a", "デプロイの新本文")
        self.post("b", "ライセンス", day=3)
        self.assertEqual(self.run_digest(max_topics=1)["remaining"], 1)
        self.assertIn("旧本文", self.note("デプロイ"))
        self.run_digest()
        self.assertIn("新本文", self.note("デプロイ"))
        self.assertNotIn("別名", self.shared_text())

    def test_same_id_in_both_places(self):
        self.configure(min_units=1)
        public = self.post("same", "デプロイの公開分")
        self.post("same", "セキュリティの機密本文", title="機密件名", place="private")
        self.assertEqual(self.run_digest()["posts"], 2)
        self.assertEqual(set(self.ledger()["posts"]), {"public|teams:general:same", "private|teams:general:same"})
        self.assertIn("公開分", self.shared_text())
        for token in ("private|", "機密", "非共有/"):
            self.assertNotIn(token, self.shared_text())
        self.assertIn("機密本文", next((self.wiki / "private/digest").glob("*.md")).read_text())
        self.assertEqual(self.run_digest()["posts"], 0)
        public.unlink()
        self.assertEqual(self.run_digest()["removed"], 1)
        self.assertNotIn("same", self.shared_text())

    def test_single_slot_skips_unwritable_oldest(self):
        self.configure(min_units=1)
        self.post("a", "デプロイ", day=1)
        self.post("b", "セキュリティ", day=2)
        self.post("c", "バックアップ", day=3)
        path = self.wiki / "digest/デプロイ.md"
        path.parent.mkdir(parents=True)
        path.write_text("手書き")
        self.run_digest(max_topics=1)
        self.post("d", "ライセンス", day=4)
        result = self.run_digest(max_posts=1)
        self.assertTrue(result["skipped"])
        self.assertEqual(result["topics"], ["digest/セキュリティ.md"])
        self.assertEqual(path.read_text(), "手書き")

    def test_learning_error_uses_newest(self):
        self.configure(min_units=1)
        self.post("a", "デプロイ")
        self.post("b", "セキュリティ", day=2)
        with patch("learning.load", side_effect=TypeError("broken")), patch("sys.stderr") as err:
            result = self.run_digest(max_topics=1)
        self.assertIn("学習", str(err.write.call_args_list))
        self.assertEqual(result["topics"], ["digest/セキュリティ.md"])

    def test_quoted_owner(self):
        for quote in ("'", '"'):
            old = kd.compose(None, [f"generated_by: {quote}goalie{quote}"], kd.BEGIN + kd.END)
            self.assertIn("新版", kd.compose(old, [], "新版"))

    def test_channel_threshold_is_normalized(self):
        self.post("a", "今日", channel="General")
        self.post("b", "明日", channel="GENERAL")
        self.assertEqual(self.run_digest()["posts"], 2)
        self.assertTrue(next(iter(self.ledger()["topics"])).endswith("|ch:general"))

    def test_keeps_handwritten_parts(self):
        self.post("a1", "デプロイの件", day=1)
        self.post("a2", "デプロイの件", day=2)
        self.run_digest()
        path = self.wiki / "digest/デプロイ.md"
        text = path.read_text(encoding="utf-8").replace('tags: ["goalie/digest", "goalie/public"]', "tags: [運用]")
        path.write_text("" + text + "\n## 手書きメモ\n本番は金曜に避ける\n", encoding="utf-8")
        self.post("a3", "デプロイを再開しました", day=3)
        self.run_digest()
        text = path.read_text(encoding="utf-8")
        for part in ("tags: [運用]", "## 手書きメモ", "本番は金曜に避ける", "`a3`", "デプロイを再開しました"):
            self.assertIn(part, text)
        self.assertEqual(text.count(kd.BEGIN), 1)
        self.assertEqual(text.count("tags:"), 1)

    def test_does_not_overwrite_files_it_did_not_make(self):
        (self.wiki / "digest").mkdir(parents=True)
        mine = self.wiki / "digest/デプロイ.md"
        mine.write_text("# 人が書いたページ\n", encoding="utf-8")
        self.post("a1", "デプロイの件", day=1)
        self.post("a2", "デプロイの件", day=2)
        result = self.run_digest()
        self.assertEqual(mine.read_text(encoding="utf-8"), "# 人が書いたページ\n")
        self.assertEqual(result["posts"], 0)
        self.assertTrue(result["skipped"])
        self.assertFalse(self.ledger()["posts"])   # 書けなかった分は次の回にやり直す

    def test_changed_version_is_reprocessed(self):
        self.post("a1", "デプロイの件", day=1)
        self.post("a2", "デプロイの件", day=2)
        self.run_digest()
        before = self.ledger()["posts"]["public|teams:general:a2"]["hash"]
        self.post("a2", "デプロイは延期になりました", day=2)
        result = self.run_digest()
        self.assertEqual(result["posts"], 1)
        self.assertNotEqual(self.ledger()["posts"]["public|teams:general:a2"]["hash"], before)
        self.assertIn("延期", self.note("デプロイ"))

    def test_deleted_post_leaves_sources(self):
        self.post("a1", "デプロイの件", day=1)
        self.post("a2", "デプロイの秘密の手順", day=2)
        self.post("a3", "デプロイの件", day=3)
        self.run_digest()
        self.post("a2", "", day=2, deleted="true")
        for n in range(4, 9):   # 上限を超える新着があっても、削除は待たない
            self.post(f"b{n}", "セキュリティの件", day=n)
        result = self.run_digest(max_topics=1, max_posts=1)
        self.assertEqual(result["removed"], 1)
        text = self.note("デプロイ")
        front = text.split("---")[1]
        self.assertIn("deleted_sources: 1", front)
        self.assertNotIn("teams:general:a2", text)
        self.assertNotIn("秘密の手順", text)
        self.assertIn("削除された投稿 1 件", text)

    # ------------------------------------------------------------ 動かない構成

    def test_disabled_or_without_vault(self):
        self.post("a1", "デプロイの件", day=1)
        self.configure(enabled=False)
        self.assertEqual(self.run_digest()["state"], "disabled")
        self.configure(enabled=True)
        (self.ws / ".goalie/obsidian.json").unlink()
        self.assertEqual(self.run_digest()["state"], "no-wiki")
        self.assertFalse(self.wiki.exists())

    def test_wiki_dir_comes_from_obsidian_config(self):
        (self.ws / ".goalie/obsidian.json").write_text(
            json.dumps({"vault": str(self.vault), "wiki_dir": "notes/wiki"}), encoding="utf-8")
        self.post("a1", "デプロイの件", day=1)
        self.post("a2", "デプロイの件", day=2)
        self.run_digest()
        self.assertTrue((self.vault / "notes/wiki/digest/デプロイ.md").is_file())
        (self.ws / ".goalie/obsidian.json").write_text(
            json.dumps({"vault": str(self.vault), "wiki_dir": "../outside"}), encoding="utf-8")
        with self.assertRaises(ValueError):
            self.run_digest()

    def test_cli(self):
        self.post("a1", "デプロイの件", day=1)
        self.post("a2", "デプロイの件", day=2)
        self.assertEqual(kd.main(["--dir", str(self.ws), "run"]), 0)
        self.assertEqual(kd.main(["--dir", str(self.ws), "run", "--max-topics", "0"]), 1)


if __name__ == "__main__":
    unittest.main()
