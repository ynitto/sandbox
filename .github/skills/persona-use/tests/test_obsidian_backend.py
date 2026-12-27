"""Persona's three profile files and pending observations stay private in the Vault."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


class PersonaObsidianTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.agent = self.root / ".copilot"
        self.scripts = self.agent / "skills/persona-use/scripts"
        shutil.copytree(Path(__file__).resolve().parents[1] / "scripts", self.scripts,
                        ignore=shutil.ignore_patterns("__pycache__"))
        self.registry = self.agent / "skill-registry.json"
        self.vault = self.root / "vault"
        self.vault.mkdir()
        self.wiki = self.vault / "notes/wiki"
        self.persona = self.wiki / "private/persona"
        self.register({"backend": "obsidian", "persona_home": str(self.root / "stale")})

    def register(self, persona):
        self.registry.write_text(json.dumps({"skill_configs": {
            "persona-use": persona,
            "obsidian-use": {"vault": str(self.vault), "wiki_dir": "notes/wiki"},
        }}), encoding="utf-8")

    def call(self, script, *args):
        return subprocess.run([sys.executable, str(self.scripts / script), *args],
                              capture_output=True, text=True, encoding="utf-8")

    @unittest.skipUnless(shutil.which("git"), "Git が必要")
    def test_initialize_update_load_and_ignore(self):
        subprocess.run(["git", "init", "-q", str(self.vault)], check=True)
        first = self.call("init_persona.py", "--non-interactive")
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertTrue((self.persona / "profile.md").is_file())
        self.assertFalse((self.root / "stale").exists())
        registry = json.loads(self.registry.read_text(encoding="utf-8"))
        self.assertEqual(registry["skill_configs"]["persona-use"]["persona_home"], str(self.persona))
        obs = self.call("update_persona.py", "--log", "dummy preference", "--date", "2026-12-24")
        self.assertEqual(obs.returncode, 0, obs.stderr)
        log = self.persona / "2026-12-24-update.md"
        self.assertIn("dummy preference", log.read_text(encoding="utf-8"))
        result = self.call("load_persona.py", "--read-only")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(log.exists())
        for p in (self.persona / "profile.md", log):
            code = subprocess.run(["git", "-C", str(self.vault), "check-ignore", "-q",
                                   str(p.relative_to(self.vault))]).returncode
            self.assertEqual(code, 0)

    def test_standalone_switch_requires_migration_when_old_data_exists(self):
        old = self.root / "old"
        old.mkdir()
        (old / "profile.md").write_text("legacy", encoding="utf-8")
        self.register({"persona_home": str(old)})
        before = self.registry.read_bytes()
        result = self.call("init_persona.py", "--non-interactive", "--backend", "obsidian")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("移行", result.stderr)
        self.assertEqual(self.registry.read_bytes(), before)
        self.assertEqual((old / "profile.md").read_text(encoding="utf-8"), "legacy")

    @unittest.skipUnless(shutil.which("git"), "Git が必要")
    def test_tracked_persona_is_not_overwritten(self):
        subprocess.run(["git", "init", "-q", str(self.vault)], check=True)
        self.persona.mkdir(parents=True)
        profile = self.persona / "profile.md"
        profile.write_text("original", encoding="utf-8")
        subprocess.run(["git", "-C", str(self.vault), "add", str(profile)], check=True)
        result = self.call("init_persona.py", "--non-interactive", "--reset")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(profile.read_text(encoding="utf-8"), "original")

    def test_invalid_obsidian_config(self):
        registry = json.loads(self.registry.read_text(encoding="utf-8"))
        registry["skill_configs"]["obsidian-use"] = None
        self.registry.write_text(json.dumps(registry), encoding="utf-8")
        for args in (("init_persona.py", "--non-interactive"), ("load_persona.py", "--read-only"),
                     ("update_persona.py", "--log", "dummy"), ("batch_update_persona.py",)):
            with self.subTest(args=args):
                result = self.call(*args)
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn("Traceback", result.stderr)
                self.assertIn("obsidian-use", result.stderr)

    def test_persona_settings_alone_are_enough(self):
        self.registry.write_text("{}", encoding="utf-8")
        result = self.call("init_persona.py", "--non-interactive", "--backend", "obsidian",
                           "--vault", str(self.vault), "--wiki-dir", "own")
        self.assertEqual(result.returncode, 0, result.stderr)
        target = self.vault / "own/private/persona"
        self.assertTrue((target / "profile.md").is_file())
        configs = json.loads(self.registry.read_text(encoding="utf-8"))["skill_configs"]
        self.assertEqual(configs, {"persona-use": {"backend": "obsidian", "vault": str(self.vault),
                                                   "wiki_dir": "own", "persona_home": str(target)}})
        self.assertEqual(self.call("load_persona.py", "--read-only").returncode, 0)

    def test_own_vault_takes_precedence(self):
        own = self.root / "own"
        own.mkdir()
        self.register({"backend": "obsidian", "vault": str(own)})
        result = self.call("persona_utils.py", "config")
        self.assertIn(str(own / "llm-wiki/private/persona"), result.stdout, result.stderr)

    def test_date_cannot_escape_persona(self):
        self.persona.mkdir(parents=True)
        result = self.call("update_persona.py", "--log", "dummy", "--date", "../escape")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.persona.parent / "escape-update.md").exists())


if __name__ == "__main__":
    unittest.main()
