"""Moltbook を偽の兄弟スクリプトに置き換えて連邦検索を検証する。"""

import json
import subprocess
from unittest.mock import patch

from test_store_backend import IsolatedLtm, recall_memory, memory_utils


class RecallFederateTests(IsolatedLtm):
    def setUp(self):
        super().setUp()
        self.legacy(1, "認証のローカル記憶")
        self.enterContext(patch.object(memory_utils, "get_skill_dir", return_value=str(self.root / "ltm-use")))
        self.script = self.root / "moltbook-use/scripts/moltbook.py"
        self.args = ("認証", "--federate", "--no-track", "--no-hybrid")

    def test_text_and_json(self):
        self.script.parent.mkdir(parents=True)
        self.script.write_text(
            "import json, sys\n"
            "assert sys.argv[1:] == ['search', '--query', '認証', '--json']\n"
            "print(json.dumps({'results': [{'title': '共有の認証知見'}]}))\n",
            encoding="utf-8",
        )
        output, _ = self.run_main(recall_memory, *self.args)
        self.assertLess(output.index("認証のローカル記憶"), output.index("Moltbook（共有）"))
        self.assertIn("共有の認証知見", output)
        output, _ = self.run_main(recall_memory, *self.args, "--json")
        data = json.loads(output)
        self.assertEqual(data["results"][0]["title"], "認証のローカル記憶")
        self.assertEqual(data["federated"]["source"], "Moltbook（共有）")
        self.assertEqual(data["federated"]["results"][0]["title"], "共有の認証知見")

    def test_missing_and_failed_search_keep_local_results(self):
        failures = (None, "raise SystemExit(2)", "print('not JSON')")
        for source in failures:
            with self.subTest(source=source):
                if source:
                    self.script.parent.mkdir(parents=True, exist_ok=True)
                    self.script.write_text(source, encoding="utf-8")
                output, errors = self.run_main(recall_memory, *self.args, "--json")
                data = json.loads(output)
                self.assertTrue(data["results"])
                self.assertNotIn("federated", data)
                self.assertEqual(errors.count("[WARN] Moltbook（共有）"), 1)
        with patch.object(recall_memory.subprocess, "run", side_effect=subprocess.TimeoutExpired("test", 15)):
            output, errors = self.run_main(recall_memory, *self.args, "--json")
        self.assertTrue(json.loads(output)["results"])
        self.assertIn("タイムアウト", errors)

    def test_ids_skip_federation_in_text_and_json(self):
        args = ("--ids", "mem-20261201-001", *self.args[1:])
        with patch.object(recall_memory, "federated_search", return_value=[]) as search:
            output, _ = self.run_main(recall_memory, *args)
            self.assertIn("認証のローカル記憶", output)
            self.assertNotIn("Moltbook（共有）", output)
            output, _ = self.run_main(recall_memory, *args, "--json")
            data = json.loads(output)
            self.assertEqual(data["results"][0]["title"], "認証のローカル記憶")
            self.assertNotIn("federated", data)
        search.assert_not_called()
