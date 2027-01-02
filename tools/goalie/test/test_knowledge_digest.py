"""ナレッジのまとめ（knowledge_digest）を確かめる。集約マークダウンは posts_fixtures が外の仕組みの役で書く。"""
import datetime as dt
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import MagicMock, patch
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import posts_fixtures as fixtures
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
        # 一覧と振り分けを使う構成（まとめの既定はこれに追随する）。
        (self.ws / ".goalie/obsidian.json").write_text(json.dumps({"vault": str(self.vault), "events": {"events": True}}),
                                                       encoding="utf-8")
        self.wiki = self.vault / "llm-wiki"
        self.configure(min_units=2)
        path = self.ws / fixtures.CONFIG
        data = json.loads(path.read_text(encoding="utf-8"))
        data["event_triage"] = {}
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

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

    def test_shared_topic_rejects_private_post_in_ledger(self):
        self.post("a", "デプロイ")
        self.post("b", "デプロイ")
        self.run_digest()
        ledger = self.ledger()
        topic = next(iter(ledger["topics"].values()))
        topic["posts"].append("private|teams:general:secret")
        kd.save_ledger(self.ws, ledger)
        with self.assertRaises(ValueError):
            self.ledger()

    def test_private_unit_cannot_point_to_shared_topic(self):
        self.post("a", "デプロイ", place="private")
        ledger = self.ledger()
        ledger["units"]["private|thread:teams:general:a"] = "public|teams:general|kw:デプロイ"
        kd.save_ledger(self.ws, ledger)
        with self.assertRaises(ValueError):
            self.run_digest()
        self.assertNotIn("private|", self.shared_text())

    def test_repeated_percent_in_post_cannot_close_generated_block(self):
        self.post("a", "デプロイ %%%% goalie:end %%%%")
        self.post("b", "デプロイ")
        self.assertEqual(self.run_digest()["posts"], 2)
        self.assertIsNotNone(kd.current_block(self.note("デプロイ")))

    def test_audit_private_override(self):
        row = dict(identity="public|x", source_id="x", visibility="public", deleted=False,
                   content_hash="new", title="t", body="b", source="teams", scope="s")
        ledger = {"posts": {"public|x": {"topic": "a"}, "public|missing": {"topic": "b"}}, "topics": {}}
        work = kd.plan(ledger, [row], {}, {"x"})
        self.assertEqual(work["forced"], [("a", {"identity": "public|x", "moved": True})])
        self.assertFalse(work["groups"])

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
        self.assertIn('source_ids: ["teams:general:a1", "teams:general:a2"]', text)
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
        # 未処理の投稿数は台帳にも残る（まとめは振り分けと同じ段なので、間隔は変えず件数を見えるようにするだけ）。
        self.assertEqual(self.ledger()["backlog"]["posts"], 5)
        self.assertIn("残り 5 件", kd.describe(first))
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
        self.assertEqual(self.ledger()["backlog"]["posts"], 0)
        # 旧台帳（記録なし）や形の違う記録は「不明」として外し、台帳全体は不正にしない。
        path = self.ws / kd.LEDGER
        data = json.loads(path.read_text(encoding="utf-8"))
        data["backlog"] = {"posts": -1, "at": ""}
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        self.assertNotIn("backlog", self.ledger())
        # 話題待ちの内訳を持たない前の形式は、話題待ち 0 件として読む。
        data["backlog"] = {"posts": 3, "at": NOW.isoformat()}
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        self.assertEqual(self.ledger()["backlog"], {"posts": 3, "waiting": 0, "at": NOW.isoformat()})

    def test_processed_posts_and_waiting_return_to_backlog(self):
        # 処理済みは永久に外さない: 版が変われば未処理に戻り、話題待ちは同じ話題が増えれば対象になる。
        self.post("a1", "デプロイの件", day=1)
        self.post("a2", "デプロイの件", day=2)
        self.post("z1", "週末の天気", day=3, channel="random")
        first = self.run_digest()
        self.assertEqual((first["posts"], first["remaining"], first["waiting"]), (2, 0, 1))
        self.assertEqual({k: self.ledger()["backlog"][k] for k in ("posts", "waiting")}, {"posts": 0, "waiting": 1})
        self.assertEqual(self.run_digest(max_topics=1, max_posts=1)["posts"], 0)
        self.post("a1", "デプロイの件を直しました", day=1)          # 処理済みの投稿の版が変わる
        self.post("z2", "週末の天気", day=4, channel="random")     # 話題待ちと同じ話題が増える
        backlog = self.run_digest(max_topics=1, max_posts=1)
        self.assertEqual(backlog["posts"], 1)
        self.assertEqual(backlog["remaining"] + backlog["posts"], 3)   # 変わった 1 件＋話題が決まった 2 件
        self.assertEqual(self.ledger()["backlog"]["posts"], backlog["remaining"])
        for _ in range(5):
            if not self.run_digest(max_topics=1, max_posts=1)["remaining"]:
                break
        self.assertEqual(self.ledger()["backlog"]["posts"], 0)
        self.assertTrue(any(ident.endswith(":z2") for ident in self.ledger()["posts"]))
        self.assertEqual(self.ledger()["backlog"]["waiting"], 0)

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
        import event_list as fe
        self.post("a", "デプロイの件")
        self.post("b", "デプロイの続き")
        event = {"identities": ["teams:general:a", "teams:general:b"]}
        items, _ = kd.post_store.load(self.ws)
        verdict = {"summary": "当初の要約", "visibility": "public",
                   "pin": fe.pin(event, {i["identity"]: i for i in items})}
        self.run_digest()  # 判定が次の回で届いても反映する
        with (patch("event_list.load", return_value={"events": {"e": event}}),
              patch("event_triage.judged", return_value={"e": verdict})):
            self.run_digest()
            self.assertIn("当初の要約", self.note("デプロイ"))
            self.post("b", "デプロイは延期")
            self.run_digest()
            self.assertNotIn("当初の要約", self.note("デプロイ"))
            items, _ = kd.post_store.load(self.ws)
            current = {i["identity"]: i for i in items}
            verdict.update(pin=fe.pin(event, current), visibility="private")
            self.assertFalse(kd.event_summaries(self.ws, current))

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
        # Windows の短い名前（RUNNER~1 等）は解決後のパスで書かれる
        self.assertIn((outside / "teams/a1.md").resolve().as_posix(), text)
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

    def test_learning_priority_is_split_by_visibility_for_non_teams(self):
        # 共有メールで学んだ送信者の重みを、同じ送信者の非共有メールの優先度に使わない（逆も同じ）。
        rows = [learning.feedback("triage", learning.subject("event", f"e{n}", "v"), ["sender:部長"], "L4",
                                  "adopted", key=f"triage:e{n}:pin", now=NOW, scope="mail:public",
                                  evidence="human", op="pin") for n in range(4)]
        self.assertEqual(learning.record(self.ws, rows), 4)
        entry = dict(source="mail", channel="mail/general", author="部長", deleted=False)
        groups = {"shared": [dict(entry, visibility="public")], "private": [dict(entry, visibility="private")]}
        bonus = kd._learning_priorities(self.ws, groups, NOW)
        self.assertGreater(bonus["shared"], 0)
        self.assertEqual(bonus["private"], 0)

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

    def damaged_then_moved(self):
        """手書きで区切りが壊れた共有まとめの、出典の 1 件を非共有へ移す。壊れたノートの全文を返す。"""
        self.post("keep", "デプロイの件")
        moved = self.post("hidden", "デプロイの機密本文")
        self.run_digest()
        note = self.wiki / "digest/デプロイ.md"
        damaged = note.read_text().replace(kd.END, "") + "\n手書きの大事なメモ\n"
        note.write_text(damaged)
        moved.unlink()
        self.post("hidden", "デプロイの機密本文", place="private")
        return note, damaged

    def test_private_backup_failure_falls_back_to_hub(self):
        # Wiki の private/ を使えなくても、ハブ側の退避先に確保できたら共有から外す。
        note, damaged = self.damaged_then_moved()
        with patch("knowledge_digest.prepare_private", return_value="除外を確認できません"):
            result = self.run_digest()
        self.assertEqual(result["removed"], 1)
        self.assertIn("退避", kd.describe(result))
        self.assertNotIn("機密本文", self.shared_text())
        self.assertFalse(list(self.wiki.rglob("*.bak")))
        backups = [p.read_text() for p in (self.ws / kd.BACKUP).glob("*.bak")]
        self.assertEqual(backups, [damaged])
        self.assertIn("keep", note.read_text())

    def test_removal_waits_when_no_backup_place_is_safe(self):
        # どこにも確保できない間は、手書きのある共有まとめを消さずに保留する（台帳も進めない）。
        note, damaged = self.damaged_then_moved()
        (self.ws / kd.BACKUP).parent.mkdir(parents=True, exist_ok=True)
        (self.ws / kd.BACKUP).write_text("ファイルなので退避先にできない")
        with patch("knowledge_digest.prepare_private", return_value="除外を確認できません"):
            result = self.run_digest()
        self.assertEqual(result["removed"], 0)
        self.assertIn("保留", kd.describe(result))
        self.assertEqual(note.read_text(), damaged)
        self.assertIn("public|teams:general:hidden", self.ledger()["posts"])
        # 退避先が使えるようになれば、次の回に外す
        (self.ws / kd.BACKUP).unlink()
        self.assertEqual(self.run_digest()["removed"], 1)
        self.assertNotIn("機密本文", self.shared_text())

    def test_backup_place_inside_wiki_is_refused(self):
        # ハブ側の退避先がリンクで共有 Wiki の中を指していたら使わない。
        note, damaged = self.damaged_then_moved()
        target = self.wiki / "digest/退避"
        target.mkdir(parents=True)
        (self.ws / kd.BACKUP).parent.mkdir(parents=True, exist_ok=True)
        (self.ws / kd.BACKUP).symlink_to(target, target_is_directory=True)
        with patch("knowledge_digest.prepare_private", return_value="除外を確認できません"):
            result = self.run_digest()
        self.assertEqual(result["removed"], 0)
        self.assertEqual(note.read_text(), damaged)
        self.assertFalse(list(target.iterdir()))

    def test_last_public_source_with_handwriting_is_backed_up_before_unlink(self):
        self.configure(min_units=1)
        moved = self.post("only", "デプロイの件", title="デプロイ")
        self.run_digest()
        note = self.wiki / "digest/デプロイ.md"
        handwritten = note.read_text() + "\n## 手書き\n残したいメモ\n"
        note.write_text(handwritten)
        moved.unlink()
        self.post("only", "デプロイの件", title="デプロイ", place="private")
        with patch("knowledge_digest.prepare_private", return_value="除外を確認できません"):
            self.assertEqual(self.run_digest()["removed"], 1)
        self.assertFalse(note.exists())
        self.assertEqual([p.read_text() for p in (self.ws / kd.BACKUP).glob("*.bak")], [handwritten])

    def test_outside_handwriting_survives_update_then_last_source_removal(self):
        # 区切りの外の手書きは更新のたびに記録へ取り込まれる。最後の出典を外すときも原本を確保してから消す。
        self.configure(min_units=1)
        moved = self.post("only", "デプロイの件", title="デプロイ", day=1)
        self.run_digest()
        note = self.wiki / "digest/デプロイ.md"
        note.write_text(note.read_text() + "\n## 手書き\n残したいメモ\n")
        self.post("reply", "了解しました", title="続報", thread="only", day=2)
        self.assertEqual(self.run_digest()["posts"], 1)
        self.assertIn("残したいメモ", note.read_text())
        self.assertEqual(self.ledger()["topics"]["public|teams:general|kw:デプロイ"]["note_hash"],
                         kd._sha(note.read_text()))      # 手書きごと記録に取り込まれている
        before = note.read_text()
        moved.unlink()
        self.post("only", "デプロイの件", title="デプロイ", place="private", day=1)
        self.post("reply", "了解しました", title="続報", thread="only", day=2, place="private")
        (self.shared / "teams/reply.md").unlink()
        with patch("knowledge_digest.prepare_private", return_value="除外を確認できません"):
            result = self.run_digest()
        self.assertEqual(result["removed"], 2)
        self.assertFalse(note.exists())
        self.assertEqual([p.read_text() for p in (self.ws / kd.BACKUP).glob("*.bak")], [before])

    # ------------------------------------------------------------ 生成節の中の手書き

    def test_updates_without_handwriting_keep_going(self):
        # 手書きが無い・区切りの外だけ手書きなら、従来どおり毎回進む（保留も退避もしない）。
        self.post("a1", "デプロイの件", day=1)
        self.post("a2", "デプロイの件", day=2)
        self.run_digest()
        path = self.wiki / "digest/デプロイ.md"
        row = self.ledger()["topics"]["public|teams:general|kw:デプロイ"]
        self.assertEqual(row["note_hash"], kd._sha(path.read_text()))
        self.post("a3", "デプロイを再開しました", day=3)
        result = self.run_digest()
        self.assertEqual((result["posts"], result["held"]), (1, []))
        path.write_text(path.read_text() + "\n外の手書き\n")
        self.post("a4", "デプロイの続報", day=4)
        result = self.run_digest()
        self.assertEqual((result["posts"], result["held"]), (1, []))
        self.assertNotIn("退避", kd.describe(result))
        self.assertIn("外の手書き", path.read_text())
        self.assertIn("`a4`", path.read_text())
        self.assertFalse((self.wiki / "private/digest").exists() and list((self.wiki / "private/digest").glob("*.bak")))

    def test_handwriting_inside_generated_block_holds_update(self):
        self.post("a1", "デプロイの件", day=1)
        self.post("a2", "デプロイの件", day=2)
        self.run_digest()
        path = self.wiki / "digest/デプロイ.md"
        edited = path.read_text().replace(kd.END, "生成節の中の手書き\n" + kd.END)
        path.write_text(edited)
        before = self.ledger()
        self.post("a3", "デプロイを再開しました", day=3)
        result = self.run_digest()
        self.assertEqual(path.read_text(), edited)
        self.assertEqual(result["posts"], 0)
        self.assertEqual(result["held"], ["digest/デプロイ.md"])
        self.assertIn("保留", kd.describe(result))
        self.assertEqual(self.ledger()["posts"], before["posts"])
        self.assertEqual(self.ledger()["topics"], before["topics"])
        # 次の回も同じ判定になる
        self.assertEqual(self.run_digest()["held"], ["digest/デプロイ.md"])
        # 手書きを区切りの外へ移せば再開する
        path.write_text(edited.replace("生成節の中の手書き\n", "") + "\n生成節の中の手書き\n")
        self.assertEqual(self.run_digest()["posts"], 1)
        text = path.read_text()
        self.assertIn("`a3`", text)
        self.assertIn("生成節の中の手書き", text)

    def written_but_ledger_lost(self):
        """続報をノートに書けたが、台帳を残す前に止まった状態を作る（台帳だけ前の回に戻す）。"""
        self.post("a1", "デプロイの件", day=1)
        self.post("a2", "デプロイの件", day=2)
        self.run_digest()
        path = self.wiki / "digest/デプロイ.md"
        path.write_text(path.read_text() + "\n外の手書き\n")
        self.run_digest()                      # 区切りの外の手書きを記録に取り込む
        stale = (self.ws / kd.LEDGER).read_bytes()
        self.post("a3", "デプロイを再開しました", day=3)
        self.assertEqual(self.run_digest()["posts"], 1)
        (self.ws / kd.LEDGER).write_bytes(stale)
        return path

    def test_note_written_before_ledger_save_resumes(self):
        path = self.written_but_ledger_lost()
        written = path.read_text()
        result = self.run_digest()
        self.assertEqual((result["posts"], result["held"]), (1, []))
        self.assertNotIn("退避", kd.describe(result))
        self.assertEqual(path.read_text(), written)
        self.assertIn("外の手書き", written)
        row = self.ledger()["topics"]["public|teams:general|kw:デプロイ"]
        self.assertEqual(row["note_hash"], kd._sha(written))
        self.assertIn("public|teams:general:a3", self.ledger()["posts"])
        # 以後も通常どおり進む
        self.post("a4", "デプロイの続報", day=4)
        self.assertEqual(self.run_digest()["held"], [])
        self.assertIn("`a4`", path.read_text())

    def test_unchanged_note_is_rechecked_before_ledger_advances(self):
        # 書かずに記録だけ進める場合も、確認の後にファイルが変わっていたら台帳を進めない。
        path = self.written_but_ledger_lost()
        stale = self.ledger()
        original = kd.render_note

        def edit_while_rendering(*args, **kwargs):
            out = original(*args, **kwargs)
            path.write_text(path.read_text().replace(kd.END, "直前の手書き\n" + kd.END))
            return out
        with patch.object(kd, "render_note", side_effect=edit_while_rendering):
            result = self.run_digest()
        self.assertEqual(result["held"], ["digest/デプロイ.md"])
        self.assertIn("直前の手書き", path.read_text())
        self.assertEqual(self.ledger()["topics"], stale["topics"])
        self.assertNotIn("public|teams:general:a3", self.ledger()["posts"])

    def test_file_changed_after_check_is_not_overwritten(self):
        self.post("a1", "デプロイの件", day=1)
        self.post("a2", "デプロイの件", day=2)
        self.run_digest()
        path = self.wiki / "digest/デプロイ.md"
        self.post("a3", "デプロイを再開しました", day=3)
        original = kd.render_note

        def edit_while_rendering(*args, **kwargs):
            out = original(*args, **kwargs)
            path.write_text(path.read_text() + "\n直前の手書き\n")
            return out
        with patch.object(kd, "render_note", side_effect=edit_while_rendering):
            result = self.run_digest()
        self.assertEqual(result["held"], ["digest/デプロイ.md"])
        self.assertIn("直前の手書き", path.read_text())
        self.assertNotIn("`a3`", path.read_text())

    def test_note_without_recorded_hash_is_backed_up_before_update(self):
        # この修正より前に作ったノート（台帳にハッシュが無い）は、原本を確保してから更新する。
        self.post("a1", "デプロイの件", day=1)
        self.post("a2", "デプロイの件", day=2)
        self.run_digest()
        ledger = json.loads((self.ws / kd.LEDGER).read_text())
        for row in ledger["topics"].values():
            row.pop("block_hash", None)
            row.pop("note_hash", None)
        (self.ws / kd.LEDGER).write_text(json.dumps(ledger, ensure_ascii=False))
        path = self.wiki / "digest/デプロイ.md"
        edited = path.read_text().replace(kd.END, "古いノートの中の手書き\n" + kd.END)
        path.write_text(edited)
        self.post("a3", "デプロイを再開しました", day=3)
        result = self.run_digest()
        self.assertEqual(result["posts"], 1)
        self.assertIn("退避", kd.describe(result))
        self.assertIn(edited, [p.read_text() for p in (self.wiki / "private/digest").glob("*.bak")])
        self.assertIn("`a3`", path.read_text())
        self.assertTrue(self.ledger()["topics"]["public|teams:general|kw:デプロイ"].get("block_hash"))
        # 確保できないときは保留する
        self.post("a4", "デプロイの続報", day=4)
        ledger = json.loads((self.ws / kd.LEDGER).read_text())
        for row in ledger["topics"].values():
            row.pop("block_hash", None)
            row.pop("note_hash", None)
        (self.ws / kd.LEDGER).write_text(json.dumps(ledger, ensure_ascii=False))
        path.write_text(path.read_text().replace(kd.END, "また手書き\n" + kd.END))
        (self.ws / kd.BACKUP).parent.mkdir(parents=True, exist_ok=True)
        (self.ws / kd.BACKUP).write_text("ファイル")
        with patch("knowledge_digest.prepare_private", return_value="除外を確認できません"):
            result = self.run_digest()
        self.assertEqual(result["held"], ["digest/デプロイ.md"])
        self.assertIn("また手書き", path.read_text())

    def test_removal_overrides_hold_after_backup(self):
        # 共有範囲の縮小は保留より優先する。生成節の手書きは退避先に残す。
        self.post("keep", "デプロイの件")
        moved = self.post("hidden", "デプロイの機密本文")
        self.run_digest()
        path = self.wiki / "digest/デプロイ.md"
        edited = path.read_text().replace(kd.END, "生成節の中の手書き\n" + kd.END)
        path.write_text(edited)
        moved.unlink()
        self.post("hidden", "デプロイの機密本文", place="private")
        result = self.run_digest()
        self.assertEqual(result["removed"], 1)
        self.assertIn("退避", kd.describe(result))
        self.assertNotIn("機密本文", self.shared_text())
        self.assertIn(edited, [p.read_text() for p in (self.wiki / "private/digest").glob("*.bak")])

    # ------------------------------------------------------------ 共有範囲の縮小と題

    def test_label_from_private_parent_is_rederived(self):
        self.configure(min_units=1)
        parent = self.post("parent", "ゼファー ゼファー", title="ゼファー")
        self.post("reply", "デプロイの件", title="続報", thread="parent", day=2)
        self.run_digest()
        old = self.wiki / "digest/ゼファー.md"
        self.assertTrue(old.is_file())
        old.write_text(old.read_text() + "\n区切りの外のメモ\n")
        parent.unlink()
        self.post("parent", "ゼファー ゼファー", title="ゼファー", place="private")
        result = self.run_digest()
        self.assertEqual(result["removed"], 1)
        self.assertNotIn("ゼファー", kd.describe(result))
        shared = [p for p in self.wiki.rglob("*") if "private" not in p.relative_to(self.wiki).parts]
        self.assertFalse([p for p in shared if "ゼファー" in p.name])
        self.assertNotIn("ゼファー", self.shared_text())
        notes = [p for p in shared if p.suffix == ".md"]
        self.assertEqual(len(notes), 1)
        text = notes[0].read_text()
        self.assertNotIn("区切りの外のメモ", text)  # 縮小時は手書きを公開側に継承しない（退避先に残る）
        self.assertTrue(any("区切りの外のメモ" in q.read_text() for q in (self.wiki / "private/digest").glob("*.bak")))
        self.assertIn("デプロイの件", text)
        self.assertIn('topic: "デプロイ"', text)
        self.assertIn('aliases: ["デプロイ"]', text)
        self.assertIn("# デプロイ", text)
        # 続報は新しいノートに続けて束ねる
        self.post("reply2", "了解しました", title="続報二", thread="parent", day=3)
        self.run_digest()
        self.assertIn("`reply2`", notes[0].read_text())
        self.assertNotIn("ゼファー", self.shared_text())

    def test_relabel_rolls_back_when_old_note_changes_before_removal(self):
        # 新しい名前で書いた後に元のノートが変わったら、新しいノートを残さず元を優先して保留する。
        self.configure(min_units=1)
        parent = self.post("parent", "ゼファー ゼファー", title="ゼファー")
        self.post("reply", "デプロイの件", title="続報", thread="parent", day=2)
        self.run_digest()
        old = self.wiki / "digest/ゼファー.md"
        parent.unlink()
        self.post("parent", "ゼファー ゼファー", title="ゼファー", place="private")
        original = kd.write_note

        def edit_after_write(path, text, source, raw):
            original(path, text, source, raw)
            source.write_text(source.read_text() + "\n直前の手書き\n")
        with patch.object(kd, "write_note", side_effect=edit_after_write):
            result = self.run_digest()
        self.assertEqual(result["removed"], 0)
        self.assertTrue(result["held"])
        self.assertEqual([p.name for p in (self.wiki / "digest").glob("*.md")], ["ゼファー.md"])
        self.assertIn("直前の手書き", old.read_text())
        self.assertIn("public|teams:general:parent", self.ledger()["posts"])

    def relabel_setup(self):
        self.configure(min_units=1)
        parent = self.post("parent", "ゼファー ゼファー", title="ゼファー")
        self.post("reply", "デプロイの件", title="続報", thread="parent", day=2)
        self.run_digest()
        old = self.wiki / "digest/ゼファー.md"
        old.write_text(old.read_text() + "\n区切りの外のメモ\n")
        parent.unlink()
        self.post("parent", "ゼファー ゼファー", title="ゼファー", place="private")
        return old

    def assert_relabeled_once(self):
        notes = sorted(p.name for p in (self.wiki / "digest").glob("*.md"))
        self.assertEqual(notes, ["デプロイ.md"])
        self.assertEqual(self.ledger()["topics"]["public|teams:general|kw:ゼファー"]["file"], "digest/デプロイ.md")
        self.assertNotIn("public|teams:general:parent", self.ledger()["posts"])
        self.assertNotIn("ゼファー", self.shared_text())
        self.assertNotIn("区切りの外のメモ", self.note("デプロイ"))

    def test_relabel_resumes_after_stop_before_ledger_save(self):
        # 新しい名前で書き、元のノートを消した後、台帳を残す前に止まった。次の回は自分の書き込みとして引き継ぐ。
        old = self.relabel_setup()
        stale = (self.ws / kd.LEDGER).read_bytes()
        self.assertEqual(self.run_digest()["removed"], 1)
        self.assertFalse(old.exists())
        (self.ws / kd.LEDGER).write_bytes(stale)
        self.assertEqual(self.ledger()["topics"]["public|teams:general|kw:ゼファー"]["file"], "digest/ゼファー.md")
        result = self.run_digest()
        self.assertEqual((result["removed"], result["held"]), (1, []))
        self.assertNotIn("ゼファー", kd.describe(result))
        self.assert_relabeled_once()
        # 続報は新しいノートに続けて束ねる
        self.post("reply2", "了解しました", title="続報二", thread="parent", day=3)
        self.run_digest()
        self.assertIn("`reply2`", self.note("デプロイ"))

    def test_relabel_retries_old_removal_on_same_target(self):
        # 元のノートを消せなかったら、次の回は別名を増やさず同じ移動先を使い、消すのをやり直す。
        old = self.relabel_setup()
        original = Path.unlink

        def refuse_old(path, *args, **kwargs):
            # Windows では短い名前・大小文字の違いで同じファイルが別表記になる
            if path.resolve() == old.resolve():
                raise PermissionError(13, "Permission denied", str(path))
            return original(path, *args, **kwargs)
        with patch.object(Path, "unlink", refuse_old):
            result = self.run_digest()
        self.assertEqual(result["removed"], 0)
        self.assertNotIn("ゼファー", kd.describe(result))
        self.assertTrue(old.exists())
        result = self.run_digest()
        self.assertEqual(result["removed"], 1)
        self.assertNotIn("ゼファー", kd.describe(result))
        self.assertFalse(old.exists())
        self.assert_relabeled_once()

    def test_relabel_does_not_adopt_other_notes(self):
        # 改名先にあるのが前の回の自分の書き込みでなければ、引き継がずに別の名前で書く。
        old = self.relabel_setup()
        (self.wiki / "digest/デプロイ.md").write_text("# 人が書いたページ\n")
        self.assertEqual(self.run_digest()["removed"], 1)
        self.assertEqual((self.wiki / "digest/デプロイ.md").read_text(), "# 人が書いたページ\n")
        self.assertFalse(old.exists())
        self.assertEqual(len(list((self.wiki / "digest").glob("*.md"))), 2)
        self.assertNotIn("ゼファー", self.shared_text())

    def test_dropping_hold_does_not_name_removed_source(self):
        # 最後の公開出典を外す処理を保留しても、外した出典の語を含む元の名前を結果に出さない。
        self.configure(min_units=1)
        only = self.post("only", "ゼファー ゼファー", title="ゼファー")
        self.run_digest()
        note = self.wiki / "digest/ゼファー.md"
        self.assertTrue(note.is_file())
        only.unlink()
        self.post("only", "ゼファー ゼファー", title="ゼファー", place="private")
        (self.ws / kd.BACKUP).parent.mkdir(parents=True, exist_ok=True)
        (self.ws / kd.BACKUP).write_text("ファイルなので退避先にできない")
        with patch("knowledge_digest.prepare_private", return_value="除外を確認できません"):
            result = self.run_digest()
        self.assertEqual(result["removed"], 0)
        self.assertIn("保留", kd.describe(result))
        self.assertNotIn("ゼファー", kd.describe(result))
        self.assertNotIn("ゼファー", json.dumps(result, ensure_ascii=False))
        self.assertTrue(note.is_file())

    def test_label_without_public_support_falls_back_to_generic_name(self):
        self.configure(min_units=1)
        parent = self.post("parent", "ゼファー ゼファー", title="ゼファー")
        self.post("reply", "了解", title="了解", thread="parent", day=2)
        self.run_digest()
        parent.unlink()
        self.post("parent", "ゼファー", title="ゼファー", place="private")
        self.run_digest()
        self.assertNotIn("ゼファー", self.shared_text())
        names = [p.name for p in (self.wiki / "digest").glob("*.md")]
        self.assertEqual(len(names), 1)
        self.assertNotIn("ゼファー", names[0])

    # ------------------------------------------------------------ 区分の正本

    def test_misplaced_duplicate_removes_shared_post_permanently(self):
        self.post("keep", "デプロイの手順")
        self.post("same", "デプロイの公開分")
        self.run_digest()
        self.assertIn("公開分", self.shared_text())
        bad = fixtures.post_file(self.shared, "teams/chat/person/same.md", id="same",
                                 scope="general", channel="teams/chat/person")

        def check(removed):
            result = self.run_digest()
            self.assertEqual(result["removed"], removed)
            for token in ("same", "公開分", "private|"):
                self.assertNotIn(token, json.dumps(result, ensure_ascii=False) + kd.describe(result))
            shared = self.shared_text()
            self.assertIn("keep", shared)
            self.assertNotIn("same", shared)
            self.assertNotIn("公開分", shared)

        check(1)
        check(0)
        bad.unlink()
        self.configure(min_units=1)
        check(0)
        check(0)
        # 誤配置が解けても共有には戻らず、非共有のまとめに入る
        private = "".join(p.read_text(encoding="utf-8") for p in (self.wiki / "private/digest").glob("*.md"))
        self.assertIn("same", private)

    def test_missing_public_file_keeps_shared_post(self):
        self.post("keep", "デプロイの手順")
        path = self.post("same", "デプロイの公開分")
        self.run_digest()
        path.unlink()
        self.assertEqual(self.run_digest()["removed"], 0)
        self.assertIn("公開分", self.shared_text())
        # 置き場所そのものが読めない回も、欠落と同様に共有から外さない
        self.shared.rename(self.vault / "集約-away")
        self.assertEqual(self.run_digest()["removed"], 0)
        self.assertIn("公開分", self.shared_text())

    def test_same_id_in_both_places_stays_private(self):
        self.configure(min_units=1)
        self.post("same", "デプロイの公開分")
        self.post("same", "セキュリティの機密本文", title="機密件名", place="private")
        self.run_digest()
        self.assertEqual(set(self.ledger()["posts"]), {"private|teams:general:same"})
        for token in ("same", "公開分", "機密", "非共有/", "private|"):
            self.assertNotIn(token, self.shared_text())
        self.assertIn("same", next((self.wiki / "private/digest").glob("*.md")).read_text())

    def test_private_arrival_removes_and_never_returns(self):
        self.configure(min_units=1)
        self.post("keep", "デプロイの件")
        self.post("same", "デプロイの公開分", day=2)
        self.run_digest()
        self.assertIn("公開分", self.shared_text())
        private = self.post("same", "デプロイの機密本文", place="private", day=2)
        self.assertEqual(self.run_digest()["removed"], 1)
        self.assertNotIn("same", self.shared_text())
        private.unlink()
        self.post("same", "デプロイの公開分", day=2)
        self.run_digest()
        self.run_digest()
        for token in ("same", "公開分", "機密"):
            self.assertNotIn(token, self.shared_text())

    def test_forced_private_sources_never_reach_shared_notes(self):
        self.configure(min_units=1)
        self.post("c1", "デプロイの雑談", scope="chat")
        fixtures.post_file(self.shared, "teams/chat/person/c2.md", id="c2", body="デプロイの雑談", scope="person",
                           posted_at="2026-12-02T09:00:00+09:00")
        fixtures.post_file(self.shared, "meeting/m1.md", id="m1", body="デプロイの会議", source="teams-meeting",
                           posted_at="2026-12-03T09:00:00+09:00")
        self.run_digest()
        for token in ("c1", "c2", "m1", "雑談", "会議"):
            self.assertNotIn(token, self.shared_text())
        self.assertFalse(list((self.wiki / "digest").glob("*.md")) if (self.wiki / "digest").exists() else [])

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

    # ------------------------------------------------------------ wiki-use から引けること・進み具合

    def old_format(self, word):
        """段階 0 より前の書式（sources が入れ子・title と summary なし）に戻す。"""
        path = self.wiki / f"digest/{word}.md"
        text = "\n".join('sources:\n  - id: "public|teams:general:a1"\n    note: "x"\n    version: "y"'
                         if line.startswith("sources:") else line for line in path.read_text(encoding="utf-8").split("\n")
                         if not line.startswith(("title:", "summary:")))
        path.write_text(text, encoding="utf-8")
        ledger = self.ledger()
        row = ledger["topics"][f"public|teams:general|kw:{word}"]
        row.pop("format")
        row["note_hash"] = kd._sha(text)
        kd.save_ledger(self.ws, ledger)
        return path

    def wiki_search(self, keyword):
        """wiki-use の検索（フォルダ保存）をそのまま起動する。"""
        script = Path(__file__).resolve().parents[3] / ".github/skills/wiki-use/scripts/wiki_query.py"
        code = ("import sys,pathlib,argparse;sys.path.insert(0,sys.argv[1]);import wiki_query as w;"
                "w.cmd_search(argparse.Namespace(keyword=sys.argv[3],json=True,suggest=False),pathlib.Path(sys.argv[2]))")
        done = subprocess.run([sys.executable, "-X", "utf8", "-c", code, str(script.parent), str(self.wiki), keyword],
                              capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout

    def test_notes_are_found_by_wiki_use(self):
        self.post("a1", "デプロイの手順を決めました", day=1)
        self.post("a2", "デプロイが終わりました", day=2)
        self.post("p1", "ゼファーの件", day=1, place="private")
        self.post("p2", "ゼファーの件", day=2, place="private")
        self.run_digest()
        self.assertEqual([row["id"] for row in json.loads(self.wiki_search("デプロイ"))["results"]], ["digest/デプロイ"])
        self.assertEqual(json.loads(self.wiki_search("ゼファー"))["results"], [])
        # 共通ストアの読み取り（Obsidian 保存の検索と同じ読み方）でも frontmatter を読める。
        store = Path(__file__).resolve().parents[3] / ".github/lib/knowledge"
        with patch.object(sys, "path", [str(store), *sys.path]):
            import knowledge_store
        meta = knowledge_store.read_note(self.wiki / "digest/デプロイ.md")["frontmatter"]
        self.assertEqual((meta["title"], meta["kind"], len(meta["sources"])), ("デプロイ（投稿のまとめ）", "topic", 2))
        self.assertIn("デプロイ", meta["summary"])

    def test_old_format_is_rewritten_once_without_touching_body(self):
        self.post("a1", "デプロイの手順", day=1)
        self.post("a2", "デプロイの完了", day=2)
        self.run_digest()
        path = self.old_format("デプロイ")
        body = kd.split_front(path.read_text(encoding="utf-8"))[1]
        for source in self.shared.rglob("a1.md"):   # 集約から消えた投稿の抜粋も、書式の書き直しでは消さない
            source.unlink()
        result = self.run_digest()
        self.assertEqual((result["posts"], result["reformatted"]), (0, 1))
        text = path.read_text(encoding="utf-8")
        self.assertEqual(kd.split_front(text)[1], body)
        self.assertIn('title: "デプロイ（投稿のまとめ）"', text)
        self.assertNotIn("- id:", text)
        self.assertEqual(self.run_digest()["reformatted"], 0)

    def test_reformat_keeps_handwriting_protected(self):
        self.post("a1", "デプロイの手順", day=1)
        self.post("a2", "デプロイの完了", day=2)
        self.run_digest()
        path = self.old_format("デプロイ")
        path.write_text(path.read_text(encoding="utf-8").replace("## 要点", "## 要点\n手書きの一行"), encoding="utf-8")
        self.assertEqual(self.run_digest()["reformatted"], 1)
        self.post("a3", "デプロイの続き", day=3)
        self.assertTrue(self.run_digest()["held"])
        self.assertIn("手書きの一行", path.read_text(encoding="utf-8"))

    def test_status_reports_progress_and_stall(self):
        self.assertEqual(kd.doctor_lines(self.ws, NOW), [])   # まだ動いていない
        self.topics()
        self.run_digest(max_topics=2, max_posts=3)
        line, warning = kd.status(self.ws, NOW)
        self.assertEqual((line, warning), ("投稿 3 件を整理済み（残り 5・話題待ち 0）・最終 10:00", ""))
        self.assertTrue(kd.doctor_lines(self.ws, NOW)[0].startswith("正常 "))
        late = NOW + dt.timedelta(hours=25)
        self.assertIn("24 時間以上動いていません", kd.status(self.ws, late)[1])
        self.assertTrue(kd.doctor_lines(self.ws, late)[0].startswith("警告 "))
        import today_view
        service = MagicMock(hub=self.ws, cfg={}, now=NOW)
        service._review_rows.return_value = ([], [], [], [], {})
        service._offer_limit.return_value = 0
        self.assertIn("- ナレッジ: " + line, today_view.render(service))
        self.configure(enabled=False)
        self.assertEqual(kd.status(self.ws, late), ("", ""))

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
            json.dumps({"vault": str(self.vault), "wiki_dir": "notes/wiki", "events": {"events": True}}), encoding="utf-8")
        self.post("a1", "デプロイの件", day=1)
        self.post("a2", "デプロイの件", day=2)
        self.run_digest()
        self.assertTrue((self.vault / "notes/wiki/digest/デプロイ.md").is_file())
        (self.ws / ".goalie/obsidian.json").write_text(
            json.dumps({"vault": str(self.vault), "wiki_dir": "../outside", "events": {"events": True}}), encoding="utf-8")
        with self.assertRaises(ValueError):
            self.run_digest()

    def listing(self, events, triage=None):
        (self.ws / ".goalie/obsidian.json").write_text(
            json.dumps({"vault": str(self.vault), "events": {"events": events}}), encoding="utf-8")
        path = self.ws / fixtures.CONFIG
        data = json.loads(path.read_text(encoding="utf-8"))
        if triage is None:
            data.pop("event_triage", None)
        else:
            data["event_triage"] = triage
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    def test_enabled_follows_the_effective_triage_unless_explicit(self):
        self.post("a1", "デプロイの件", day=1)
        self.post("a2", "デプロイの件", day=2)
        # (一覧, event_triage, knowledge_digest.enabled) → 動くか
        cases = [
            (False, None, None, False),            # 新規で一覧を使わない
            (False, {}, None, False),              # 一覧を止めた旧設定（event_triage が残ったまま）
            (True, {"enabled": False}, None, False),  # 一覧は使うが振り分けを手で止めた
            (True, {}, None, True),                # 未指定は振り分けに追随
            (False, None, True, True),             # 明示 ON は一覧と関係なく動く
            (True, {}, False, False),              # 明示 OFF
        ]
        for events, triage, flag, expected in cases:
            with self.subTest(events=events, triage=triage, flag=flag):
                self.listing(events, triage)
                path = self.ws / fixtures.CONFIG
                data = json.loads(path.read_text(encoding="utf-8"))
                if flag is None:
                    data["knowledge_digest"].pop("enabled", None)
                else:
                    data["knowledge_digest"]["enabled"] = flag
                path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
                self.assertIs(kd.settings(self.ws)["enabled"], expected)
                state = self.run_digest()["state"]
                self.assertEqual(state == "disabled", not expected, state)

    def test_cli(self):
        self.post("a1", "デプロイの件", day=1)
        self.post("a2", "デプロイの件", day=2)
        self.assertEqual(kd.main(["--dir", str(self.ws)]), 0)
        with self.assertRaises(SystemExit) as stopped:
            kd.main(["--dir", str(self.ws), "--max-topics", "0"])
        self.assertEqual(stopped.exception.code, 2)

    def test_shrink_does_not_inherit_outside_handwriting_to_shared_note(self):
        self.post("keep", "デプロイの件")
        moved = self.post("hide", "デプロイの機密本文", title="機密件名")
        self.run_digest()
        note = self.wiki / "digest/デプロイ.md"
        edited = note.read_text().replace("---\n", "---\ncustom: 機密タグ\n", 1)
        note.write_text(edited + "\n機密本文のメモ\n")
        moved.unlink()
        self.post("hide", "デプロイの機密本文", place="private", title="機密件名")
        result = kd.retract(self.ws, now=NOW)
        self.assertEqual(result["removed"], 1)
        shared = self.shared_text()
        for secret in ("機密本文", "機密件名", "機密タグ", "hide"):
            self.assertNotIn(secret, shared)
        self.assertIn("keep", shared)
        backups = [q.read_text() for q in (self.wiki / "private/digest").glob("*.bak")]
        self.assertTrue(any("機密本文のメモ" in q and "機密タグ" in q for q in backups))

    def test_topic_words_are_extracted_again_only_for_changed_threads(self):
        """控えを使っても、既存の投稿を含む全件から同じ話題を見つける。消えた投稿の語は控えに残さない。"""
        cache = Path(self.ws).parent / "local-cache"
        read = []

        def plan(hub):
            for path in [*self.shared.rglob("*.md"), *self.private.rglob("*.md")]:
                os.utime(path, (1_700_000_000, 1_700_000_000))   # 書かれた直後のファイルは控えないため
            items, _, private_ids = kd.post_store.load_with_private_ids(self.ws)
            for item in items:
                item.update(source_id=item["identity"], ref="", summary="",
                            identity=item["visibility"] + "|" + item["identity"])
            original = kd.keywords
            read.clear()
            with patch.object(kd, "keywords", lambda text: read.append(text) or original(text)):
                return kd.plan(kd.load_ledger(self.ws), items, kd.settings(self.ws), private_ids, hub)

        def check(count):
            found = plan(self.ws)
            self.assertEqual(len(read), count)
            self.assertEqual(found, plan(None))
            return found

        def stored():
            connection = kd.post_store.connect_cache(kd.post_store._cache_path(self.ws))
            try:
                return "".join(json.loads(row[0])[0] for row in connection.execute("SELECT data FROM words"))
            finally:
                connection.close()

        with patch.object(kd.post_store, "_cache_dir", lambda: cache):
            self.post("a", "デプロイ")
            self.post("b", "ライセンス", title="ライセンス")
            secret = self.post("c", "キミツ", title="キミツ", place="private")
            self.assertFalse(any("kw:デプロイ" in key for key in check(3)["groups"]))
            check(0)
            self.post("d", "デプロイ")          # 新しい投稿で、控えから読んだ既存の投稿も話題になる
            groups = check(1)["groups"]
            self.assertEqual([len(rows) for key, rows in groups.items() if "kw:デプロイ" in key], [2])
            self.assertIn("キミツ", stored())
            secret.unlink()
            check(0)
            self.assertNotIn("キミツ", stored())
            with patch.object(kd, "_sha", lambda text: "別の版"):   # 抜き出し方が変わったら作り直す
                check(3)
            kd.post_store._cache_path(self.ws).write_bytes(b"broken" * 1000)
            check(3)                            # 壊れていても、控えなしで同じ結果になる

    def test_malformed_word_cache_is_recalculated_and_replaced(self):
        cache = Path(self.ws).parent / "local-cache"
        texts = {"a": "デプロイ", "b": "ライセンス"}
        expected = kd.unit_words(None, texts)
        with patch.object(kd.post_store, "_cache_dir", lambda: cache):
            path = kd.post_store._cache_path(self.ws)
            cache.mkdir()
            path.touch()
            self.assertEqual(kd.unit_words(self.ws, texts), expected)
            for invalid in ('[["invalid"]]', '"not a list"', 'null', None, '{"bad": 1}'):
                with self.subTest(invalid=invalid):
                    connection = kd.post_store.connect_cache(path)
                    try:
                        with connection:
                            self.assertEqual(connection.execute(
                                "UPDATE words SET data = ?", (invalid,)).rowcount, 2)
                    finally:
                        connection.close()
                    self.assertEqual(kd.unit_words(self.ws, texts), expected)
                    with patch.object(kd, "keywords", side_effect=AssertionError("cache was not repaired")):
                        self.assertEqual(kd.unit_words(self.ws, texts), expected)

    def test_invalid_cached_words_do_not_block_retraction(self):
        cache = Path(self.ws).parent / "local-cache"
        with patch.object(kd.post_store, "_cache_dir", lambda: cache):
            keep = self.post("keep", "デプロイの件")
            moved = self.post("hide", "デプロイの機密本文", title="機密件名")
            for path in (keep, moved):
                os.utime(path, (1_700_000_000, 1_700_000_000))
            self.assertEqual(self.run_digest()["posts"], 2)
            self.assertIn("機密本文", self.shared_text())
            connection = kd.post_store.connect_cache(kd.post_store._cache_path(self.ws))
            try:
                with connection:
                    self.assertGreater(connection.execute(
                        "UPDATE words SET data = ?", ('[["invalid"]]',)).rowcount, 0)
            finally:
                connection.close()

            moved.unlink()
            self.post("hide", "デプロイの機密本文", place="private", title="機密件名")
            result = kd.retract(self.ws, now=NOW)
            self.assertEqual(result["state"], "done")
            self.assertGreater(result["removed"], 0)
            self.assertNotIn("機密本文", self.shared_text())
            self.assertNotIn("機密件名", self.shared_text())
            self.assertIn("keep", self.shared_text())

    def test_retract_runs_when_generation_is_disabled(self):
        self.post("keep", "デプロイの件")
        moved = self.post("hide", "デプロイの機密本文", title="機密件名")
        self.run_digest()
        self.configure(enabled=False)
        self.assertEqual(self.run_digest()["state"], "disabled")
        moved.unlink()
        self.post("hide", "デプロイの機密本文", place="private", title="機密件名")
        result = kd.retract(self.ws, now=NOW)
        self.assertEqual(result["state"], "done")
        self.assertGreaterEqual(result["removed"], 1)
        shared = self.shared_text()
        self.assertNotIn("機密本文", shared)
        self.assertNotIn("機密件名", shared)
        self.assertIn("keep", shared)
        self.post("fresh", "新しい話題")
        kd.retract(self.ws, now=NOW)
        self.assertNotIn("新しい話題", self.shared_text())
        self.assertEqual(kd.run(self.ws, now=NOW)["state"], "disabled")


if __name__ == "__main__":
    unittest.main()
