"""内部依頼の送信前の記録と受け箱の照合を確かめる。"""
import datetime as dt
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE)]

import event_triage as ft
import internal_transport as transport
import runner


class TransportTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.hub = Path(directory.name)
        self.box = runner.box_of(self.hub)
        runner.ensure_box(self.box)
        self.job = runner.new_job_id(ft.LABEL)
        self.pending = {"job_id": self.job}
        self.request = self.box / "pending" / f"{self.job}.md"
        self.result = self.box / "results" / f"{self.job}.md"

    def test_save_before_guard_and_submit(self):
        ledger = {}
        steps = []

        def record(step):
            steps.append((step, ledger["pending"].copy()))

        def guard():
            record("guard")
            return {"shared": False}

        with mock.patch.object(runner, "submit", side_effect=lambda *a, **kw: record("submit")) as send:
            transport.submit(self.hub, ledger, self.pending, "prompt", ft.LABEL, ft.STAGE,
                             save_ledger=lambda hub, data: record("save"), intake_guard=guard)
        self.assertEqual(steps, [(step, {"job_id": self.job, "sending": True}) for step in ("save", "guard", "submit")])
        send.assert_called_once_with(self.box, "prompt", ft.LABEL, stage=ft.STAGE, job_id=self.job,
                                     intake_guard={"shared": False})
        self.assertEqual(ledger["pending"], {"job_id": self.job})

    def collect(self, overdue=True, held=None):
        return transport.collect(self.hub, self.pending, ft.LABEL, overdue=lambda: overdue, held=held)

    def test_missing_job_and_interrupted_send(self):
        self.assertEqual(self.collect()[0], "expired")
        self.pending["sending"] = True
        self.assertEqual(self.collect()[0], "unsent")
        self.result.write_text("status: failed", encoding="utf-8")
        self.assertEqual(self.collect()[0], "failed")
        self.assertNotIn("sending", self.pending)
        self.result.write_text("status: ok\n回答", encoding="utf-8")
        self.assertEqual(self.collect(), ("ok", "回答"))
        with mock.patch.object(runner, "posts_unsent", return_value=True):
            self.assertEqual(self.collect()[0], "unsent")

    def test_wait_until_withdrawal_confirmed(self):
        self.request.touch()
        self.result.touch()
        with mock.patch("job_sweep.withdraw_unsent", side_effect=[False, True]):
            self.assertEqual(self.collect()[0], "waiting")
            self.assertEqual(self.collect()[0], "unsent")

    def test_replacement(self):
        rows = [{"identity": "a"}]
        candidate = [{"event": "e"}]
        select = mock.call.select(rows)
        withdraw = mock.call.withdraw(self.hub, self.box, self.job, ft.LABEL)
        for inputs, chosen, withdrawn, expected, calls in (
            ([], candidate, True, None, []),
            (rows, None, True, None, [select]),
            (rows, [], True, None, [select]),
            (rows, candidate, False, None, [select, withdraw]),
            (rows, candidate, True, candidate, [select, withdraw]),
        ):
            with self.subTest(inputs=inputs, chosen=chosen, withdrawn=withdrawn):
                actions = mock.Mock()
                actions.select.return_value = chosen
                actions.withdraw.return_value = withdrawn
                with mock.patch("job_sweep.replacement_inputs", return_value=inputs), \
                        mock.patch("job_sweep.withdraw_unsent", actions.withdraw):
                    result = transport.replacement(self.hub, self.pending, ft.LABEL, actions.select)
                self.assertIs(result, expected)
                self.assertEqual(actions.mock_calls, calls)

    def test_send_error_keeps_sending(self):
        for step in ("guard", "submit"):
            with self.subTest(step=step), mock.patch.object(runner, "submit") as send:
                ledger = {}
                guard = mock.Mock(return_value={})
                failing = guard if step == "guard" else send
                failing.side_effect = RuntimeError
                with self.assertRaises(RuntimeError):
                    transport.submit(self.hub, ledger, self.pending, "prompt", ft.LABEL, ft.STAGE,
                                     save_ledger=mock.Mock(), intake_guard=guard)
                self.assertIs(ledger["pending"]["sending"], True)
                if step == "guard":
                    send.assert_not_called()
                else:
                    send.assert_called_once()

    def test_wait_without_withdrawal(self):
        self.request.touch()
        held = mock.Mock(return_value=True)
        with mock.patch("job_sweep.withdraw_unsent") as withdraw:
            self.assertEqual(self.collect(overdue=False)[0], "waiting")
            self.assertEqual(self.collect(held=held)[0], "waiting")
            held.assert_called_once_with(self.box, self.job)
            self.request.rename(self.box / "running" / self.request.name)
            self.assertEqual(self.collect()[0], "waiting")
            withdraw.assert_not_called()

    def test_request_confirms_send(self):
        self.pending["sending"] = True
        self.request.touch()
        self.assertEqual(self.collect(overdue=False)[0], "waiting")
        self.assertNotIn("sending", self.pending)

    def test_ignore_symlink_result(self):
        target = self.hub / "answer.md"
        target.write_text("status: ok\n回答", encoding="utf-8")
        self.result.symlink_to(target)
        self.assertEqual(self.collect(), ("expired", ""))

    def test_triage_counts_expired_and_failed(self):
        event = {"event": "e", "input_digest": "d"}
        ledger = {"attempts": {}}
        now = dt.datetime(2026, 1, 2, tzinfo=dt.timezone.utc)
        for count, state in enumerate(("expired", "failed"), 1):
            ledger["pending"] = dict(self.pending, batch_id="b", submitted_at=now.isoformat(), events=[event])
            if state == "failed":
                self.result.write_text("status: failed", encoding="utf-8")
            with mock.patch.object(ft.posts, "guard_snapshot"), mock.patch.object(ft, "_check", return_value="ok"):
                result = ft.collect(self.hub, ledger, now)
            self.assertEqual(result["state"], state)
            self.assertEqual(ledger["attempts"], {"e:d": count})
            self.assertIsNone(ledger["pending"])
