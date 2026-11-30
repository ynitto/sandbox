"""状態イベントの再生と従来の状態ファイルからの移行を確かめる。"""

import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import goalie  # noqa: E402
import state_store  # noqa: E402


T0 = 1_800_000_000.0


def event(op, **fields):
    return {"v": 1, "at": goalie.iso(T0), "op": op, **fields}


class StateStoreTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d = Path(tmp.name)
        self.cache = self.d / "state.json"

    def test_reduce_is_deterministic_and_pure(self):
        events = [
            event("snapshot", state={"name": "前", "wakes": {"daily": 1}, "inflight": {}}),
            event("update", changes={"name": "現在"}, removed=["inflight"]),
            event("update", changes={"name": "無効"}, removed=[{}]),
            event("snapshot", state=[]),
        ]
        original = copy.deepcopy(events)
        expected = {"name": "現在", "wakes": {"daily": 1}}
        result = state_store.reduce_events(events)
        self.assertEqual(result, expected)
        result["wakes"]["daily"] = 2
        self.assertEqual(state_store.reduce_events(events), expected)
        self.assertEqual(events, original)
        self.assertIsNone(state_store.reduce_events([]))

    def test_record_save_replays_changes_and_removals(self):
        states = [
            {"name": "目標", "inflight": {}, "wakes": {"first": 1}},
            {"name": "目標", "wakes": {"second": 2}},
        ]
        with goalie.locked(self.d):
            for state in states:
                state_store.record_save(self.d, state, T0)
                self.cache.write_text(json.dumps(state), encoding="utf-8")
                self.assertEqual(state_store.rebuild(self.d), state)
            state_store.record_save(self.d, copy.deepcopy(states[-1]), T0)

        events, broken = state_store.read_events(self.d)
        self.assertEqual(broken, 0)
        self.assertEqual(events, [
            event("snapshot", state=states[0]),
            event("update", changes={"wakes": {"second": 2}}, removed=["inflight"]),
        ])

    def test_record_save_preserves_json_type_changes(self):
        with goalie.locked(self.d):
            goalie.save_state(self.d, {"value": {"nested": [True]}})
            goalie.save_state(self.d, {"value": {"nested": [1]}})

        self.assertIs(type(goalie.load_state(self.d)["value"]["nested"][0]), int)

    def test_legacy_cache_seeds_first_save_and_events_take_priority(self):
        legacy = {"name": "既存", "status": "active"}
        self.cache.write_text(json.dumps(legacy), encoding="utf-8")
        defaults = {"questions": [], "approvals": [], "held": []}
        self.assertEqual(state_store.read_events(self.d), ([], 0))
        self.assertEqual(goalie.load_state(self.d), {**legacy, **defaults})

        with goalie.locked(self.d):
            for status in ("paused", "active"):
                state = {**legacy, "status": status}
                goalie.save_state(self.d, state)
                self.assertEqual(json.loads(self.cache.read_text(encoding="utf-8")), state)
                self.assertEqual(state_store.rebuild(self.d), state)

        events, _ = state_store.read_events(self.d)
        self.assertEqual([item["op"] for item in events], ["snapshot", "update", "update"])
        self.assertEqual(events[0]["state"], legacy)
        self.cache.unlink()
        self.assertEqual(goalie.load_state(self.d), {**legacy, **defaults})

    def test_update_without_snapshot_falls_back_to_cache(self):
        cached = {"name": "既存", "status": "active", "questions": [], "approvals": [], "held": []}
        self.cache.write_text(json.dumps(cached), encoding="utf-8")
        path = state_store.events_path(self.d)
        path.parent.mkdir()
        update = event("update", changes={"status": "paused"}, removed=[])
        path.write_text(json.dumps(update) + "\n", encoding="utf-8")

        self.assertIsNone(state_store.rebuild(self.d))
        self.assertEqual(goalie.load_state(self.d), cached)

    def test_record_save_separates_unterminated_line(self):
        path = state_store.events_path(self.d)
        path.parent.mkdir()
        previous = {"seq": 1}
        snapshot = event("snapshot", state=previous)
        original = (json.dumps(snapshot) + "\n").encode("utf-8") + b'{"v":'
        path.write_bytes(original)
        self.cache.write_text(json.dumps(previous), encoding="utf-8")

        new_state = {"seq": 2}
        with goalie.locked(self.d):
            state_store.record_save(self.d, new_state, T0)

        update = event("update", changes={"seq": 2}, removed=[])
        self.assertEqual(path.read_bytes(), original + b"\n" + (json.dumps(update) + "\n").encode("utf-8"))
        self.assertEqual(state_store.read_events(self.d), ([snapshot, update], 1))
        self.assertEqual(state_store.rebuild(self.d), new_state)

    def test_corrupt_lines_and_unknown_ops(self):
        path = state_store.events_path(self.d)
        path.parent.mkdir()
        snapshot = event("snapshot", state={"status": "active"})
        unknown = event("unknown", state={"status": "paused"})
        path.write_bytes(
            (json.dumps(snapshot) + "\n" + json.dumps(unknown) + "\n").encode("utf-8")
            + b"[]\n\xff\n{"
        )
        self.assertEqual(state_store.read_events(self.d), ([snapshot, unknown], 3))
        self.assertEqual(state_store.rebuild(self.d), snapshot["state"])
        with goalie.locked(self.d):
            goalie.save_state(self.d, {"status": "done"})
        self.assertEqual(state_store.rebuild(self.d), {"status": "done"})
        self.assertEqual(state_store.read_events(self.d)[1], 3)

    def test_snapshot_replaces_update_after_threshold(self):
        with goalie.locked(self.d), patch.object(state_store, "SNAPSHOT_EVERY", 2):
            for seq in range(5):
                goalie.save_state(self.d, {"seq": seq})

        events, _ = state_store.read_events(self.d)
        self.assertEqual([item["op"] for item in events],
                         ["snapshot", "update", "update", "snapshot", "update"])
        self.assertEqual(events[3]["state"], {"seq": 3})
        self.assertEqual(state_store.rebuild(self.d), {"seq": 4})

    def test_save_repairs_stale_cache_after_interrupted_save(self):
        with goalie.locked(self.d):
            goalie.save_state(self.d, {"seq": 1})
            state_store.record_save(self.d, {"seq": 2, "inflight": {}}, T0)
            self.assertEqual(goalie.load_state(self.d)["seq"], 2)
            goalie.save_state(self.d, {"seq": 1})
        self.assertEqual(state_store.rebuild(self.d), {"seq": 1})


if __name__ == "__main__":
    unittest.main()
