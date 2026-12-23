"""旧版の補助スクリプトを保持したまま読み取りスクリプトだけ更新した場合の検証。"""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


class LegacyPersonaTest(unittest.TestCase):
    def test_reader_without_batch_update_function(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            reader = root / "load_persona.py"
            reader.write_bytes((Path(__file__).resolve().parents[1] / "scripts" / reader.name).read_bytes())
            (root / "batch_update_persona.py").write_text("def main(): pass\n", encoding="utf-8")
            (root / "persona_utils.py").write_text(
                "from pathlib import Path\n"
                "def load_config(): return {}\n"
                "def resolve_persona_home(config): return Path.cwd()\n", encoding="utf-8")
            (root / "profile.md").write_text("legacy profile", encoding="utf-8")
            for args in (["--read-only"], []):
                with self.subTest(args=args):
                    result = subprocess.run([sys.executable, str(reader), *args], cwd=root,
                                            capture_output=True, check=False)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertIn(b"legacy profile", result.stdout)
