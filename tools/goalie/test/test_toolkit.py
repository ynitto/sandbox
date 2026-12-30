"""外部スキル・ツールの案内: 入っているものだけを、使う場面と一緒に受け箱の手順文へ載せる。"""

from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import runner as job  # noqa: E402
import toolkit  # noqa: E402


def call(*argv: str) -> "tuple[int, str, str]":
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = (job.main if argv[0] != "system" else __import__("goalie").main)(list(argv))
    return code, out.getvalue(), err.getvalue()


class Home(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.home = self.root / "copilot"
        self.home.mkdir()
        self.path = []                                   # PATH にあるコマンドの名前
        which = patch.object(toolkit.shutil, "which", lambda name: f"/bin/{name}" if name in self.path else None)
        which.start()
        self.addCleanup(which.stop)

    def skill(self, *names: str) -> None:
        for name in names:
            (self.home / "skills" / name).mkdir(parents=True, exist_ok=True)
            (self.home / "skills" / name / "SKILL.md").write_text(f"---\nname: {name}\n---\n", encoding="utf-8")


class ToolkitTest(Home):
    def test_nothing_installed_gives_no_guidance(self):
        (self.home / "skills" / "drawio").mkdir(parents=True)   # SKILL.md の無いフォルダは入っていない扱い
        self.assertEqual(toolkit.installed(self.home), [])
        self.assertEqual(toolkit.guidance(self.home), "")

    def test_only_installed_tools_are_listed_with_their_use(self):
        self.skill("drawio", "yomiyasu", "caveman")
        self.path.append("rtk")
        text = toolkit.guidance(self.home)
        self.assertIn("場面に合えば指示を待たずに使い", text)
        self.assertIn("- 図: drawio（構成図", text)
        self.assertIn("- 日本語の推敲: yomiyasu（", text)
        self.assertIn("利用者向けの文には使わない", text)           # caveman は内部メモだけ
        self.assertIn("rtk を前置する", text)
        self.assertIn("決まりが無ければしません", text)             # 外へ書く操作は手順の決まりが優先
        for name in ("playwright-cli", "graphify", "obsidian", "ponytail", "defuddle"):
            self.assertNotIn(name, text)

    def test_obsidian_skills_share_one_line(self):
        self.skill("obsidian-markdown", "json-canvas", "obsidian-cli")
        lines = [line for line in toolkit.guidance(self.home).splitlines() if line.startswith("- ")]
        self.assertEqual(len(lines), 1)
        self.assertTrue(lines[0].startswith("- Obsidian: obsidian-markdown（"))
        self.assertIn("json-canvas（", lines[0])
        self.assertIn("obsidian-cli（", lines[0])
        self.assertNotIn("obsidian-bases", lines[0])

    def test_every_installer_item_is_known(self):
        names = [name for _, name, _, _ in toolkit.TOOLS]
        self.assertEqual(len(names), len(set(names)))
        for name in ("caveman", "yomiyasu", "drawio", "obsidian-markdown", "obsidian-bases", "json-canvas",
                     "obsidian-cli", "obsidian-headless", "defuddle", "knap", "playwright-cli", "graphify",
                     "rtk", "ponytail"):
            self.assertIn(name, names)

    def test_ponytail_is_found_as_kiro_steering_or_copilot_plugin(self):
        self.assertNotIn("ponytail", toolkit.installed(self.home))
        (self.home / "steering").mkdir()
        (self.home / "steering" / "ponytail.md").write_text("x", encoding="utf-8")
        self.assertIn("ponytail", toolkit.installed(self.home))
        (self.home / "steering" / "ponytail.md").unlink()
        (self.home / "installed-plugins" / "marketplace" / "ponytail").mkdir(parents=True)
        self.assertIn("ponytail", toolkit.installed(self.home))

    def test_deep_plugin_folders_are_not_searched(self):
        (self.home / "installed-plugins" / "a" / "b" / "c" / "ponytail").mkdir(parents=True)
        self.assertNotIn("ponytail", toolkit.installed(self.home))


class PromptTest(Home):
    def setUp(self):
        super().setUp()
        self.hub, self.dest = self.root / "hub", self.root / "app"
        for folder in (self.hub, self.dest):
            folder.mkdir()
        home = patch.object(job, "skill_home", lambda box: self.home)
        home.start()
        self.addCleanup(home.stop)
        self.box = self.hub / job.BOX_NAME
        self.assertEqual(call("system", "targets", "add", "--dir", str(self.hub), "--to", str(self.dest), "--name", "app")[0], 0)

    def next(self) -> str:
        return call("next", "--dir", str(self.hub))[1]

    def test_direct_and_dispatched_jobs_carry_the_guidance_before_the_request(self):
        self.skill("drawio", "playwright-cli")
        data = json.loads((self.box / job.TARGETS).read_text(encoding="utf-8"))
        data["targets"]["app"]["steps"] = False   # 1 手ずつ渡す形では 2 手目に載せる（下のテスト）
        data["hub_steps"] = False   # ハブ自身の作業も同じ
        (self.box / job.TARGETS).write_text(json.dumps(data), encoding="utf-8")
        for to in (None, self.dest):
            with self.subTest(to=to):
                job.submit(self.box, "構成を図にしてください", to=str(to) if to else "")
                text = self.next()
                self.assertIn("- 図: drawio（", text)
                self.assertIn("- Web 画面: playwright-cli（", text)
                self.assertLess(text.index("drawio（"), text.index("--- 依頼 ---"))
                self.assertLess(text.index("persona-use"), text.index("drawio（"))
                if to:
                    job_id = text.split("依頼 ", 1)[1].split(" ", 1)[0]
                    self.assertEqual(call("dispatched", "--dir", str(self.hub), "--id", job_id)[0], 0)

    def test_without_tools_the_prompt_is_unchanged(self):
        job.submit(self.box, "README を直す")
        self.assertNotIn("外部スキル・ツール", self.next())

    def test_small_models_get_the_guidance_at_the_work_step(self):
        self.skill("yomiyasu")
        data = json.loads((self.box / job.TARGETS).read_text(encoding="utf-8"))
        data["targets"]["app"]["steps"] = {}
        (self.box / job.TARGETS).write_text(json.dumps(data), encoding="utf-8")
        job_id = job.submit(self.box, "README を直す", to=str(self.dest))
        handed = self.next().split("--- 渡す依頼 ---", 1)[1]
        self.assertNotIn("yomiyasu", handed)                      # 1 手目（検索）には載せない
        self.assertEqual(call("dispatched", "--dir", str(self.hub), "--id", job_id)[0], 0)
        code, out, err = call("step", "--dir", str(self.hub), "--id", job_id, "--at", "1", "--words", "README")
        self.assertEqual(code, 0, err)
        self.assertIn("[2/3 実行]", out)
        self.assertIn("- 日本語の推敲: yomiyasu（", out)


if __name__ == "__main__":
    unittest.main()
