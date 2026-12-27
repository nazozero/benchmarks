"""Regression tests for verdicts, observation windows and recovery histories."""

import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from correctness import __main__ as runner
from correctness import negative, storage
from correctness.harness import CASES, Unverified
from correctness.wire import ReplyError, eq


class NegativeChecks(unittest.TestCase):
    def test_rejection_must_match_and_preserve_state(self):
        observe = Mock()
        client = Mock(side_effect=ReplyError("WRONGTYPE not a list"))
        negative.reject(client, "LLEN k", "WRONGTYPE", observe)
        observe.assert_called_once_with()
        client.check.assert_called_once_with("PING", b"PONG")
        for reply, error in [
            (ReplyError("ERR unknown command 'LLEN'"), ReplyError),
            (
                ReplyError("ERR unknown subcommand or wrong number of arguments"),
                Unverified,
            ),
            (ReplyError("WRONGTYPE_OTHER"), AssertionError),
            (ReplyError("ERR bad command"), AssertionError),
            (None, AssertionError),
        ]:
            observe.reset_mock()
            client.side_effect = reply
            with self.subTest(reply=reply), self.assertRaises(error):
                negative.reject(client, "LLEN k", "WRONGTYPE", observe)
            observe.assert_called_once_with()
        client.side_effect = ReplyError("WRONGTYPE wrong value")
        observe.side_effect = AssertionError("lost key")
        with self.assertRaisesRegex(AssertionError, "lost key"):
            negative.reject(client, "LLEN k", "WRONGTYPE", observe)

    def test_arity_accepts_specific_missing_argument_but_not_missing_data(self):
        client = Mock()
        for message in ("ERR missing FIELDS argument", "ERR wrong number of arguments"):
            client.side_effect = ReplyError(message)
            negative.reject(client, "HSETEX", negative.ARITY, Mock())
        client.side_effect = ReplyError("ERR missing key")
        with self.assertRaises(AssertionError):
            negative.reject(client, "HSETEX", negative.ARITY, Mock())

    def test_reader_detects_ttl_and_content_changes(self):
        data = {"GET k": b"original", "GET witness": b"intact"}
        ttl = {"k": 60000, "witness": 60000}
        reader = Mock(side_effect=lambda _, key: ttl[key])
        reader.check.side_effect = lambda request, want: eq(data[request], want)
        t = SimpleNamespace(db=Mock(), client=lambda: reader)
        with patch.object(negative.time, "monotonic", return_value=1):
            observe = negative.guard(t, *negative.STRING)
            for ttl["k"] in (-2, -1, 20000, 61000):
                with self.assertRaises(AssertionError):
                    observe()
            ttl["k"] = 60000
            data["GET k"] = b"changed"
            with self.assertRaises(AssertionError):
                observe()

    def test_expiry_requires_a_bracket(self):
        for times, values, failure in [
            ([0.19, 0.191, 0.201, 0.202], [b"x", None], None),
            ([0.11, 0.12], [None], AssertionError),
            ([0.01, 0.02, 0.21, 0.22], [b"x", None], Unverified),
            ([0.355, 0.36], [b"x"], AssertionError),
            ([0.19, 0.191, 0.201, 0.36], [b"x", None], Unverified),
        ]:
            with self.subTest(times=times), patch.object(negative, "time") as clock:
                clock.monotonic.side_effect = times
                args = (Mock(side_effect=values), b"x", 0, 0.2)
                if failure:
                    with self.assertRaises(failure):
                        negative.timed_expiry(*args)
                else:
                    self.assertEqual(negative.timed_expiry(*args), 0.202)

    def test_wait_durations_and_late_consumer(self):
        for case, index, expected in [
            ("blpop", 2, ["0.08", "0.2", "0.45"]),
            ("xread", 2, ["80", "200", "450"]),
        ]:
            fixture = Mock()
            client = fixture.client.return_value
            client.recv.return_value = None
            run = CASES["blocking.timeout-" + case][0]
            with patch("correctness.blocking.time") as clock:
                clock.monotonic.side_effect = [0, 0.08, 1, 1.2, 2, 2.45]
                run(fixture)
                self.assertEqual(
                    [call.args[index] for call in client.send.call_args_list], expected
                )
                self.assertEqual(client.check.call_count, 3)
                self.assertEqual(fixture.db.check.call_count, 2)
                for elapsed in (0.03, 0.45):
                    clock.monotonic.side_effect = [0, elapsed]
                    with self.assertRaises(AssertionError):
                        run(fixture)

    def test_only_negative_coverage_is_partial(self):
        entry = dict(name="negative.arity-get", status="PASS", exercised=["GET"])
        self.assertEqual(runner.command_status("GET", [entry]), "PARTIAL")
        control = dict(entry, name="command.string")
        self.assertEqual(runner.command_status("GET", [entry, control]), "PASS")
        self.assertEqual(
            {k for k in CASES if k.startswith("tls.")}, {"tls.classic", "tls.hybrid"}
        )

    def test_transaction_prefix(self):
        for mode, values, error in [
            ("always", [b"16"] * 3, None),
            ("always", [b"15"] * 3, AssertionError),
            ("everysec", [None] * 3, Unverified),
            ("no", [b"7"] * 3, Unverified),
            ("everysec", [b"8", b"7", b"8"], AssertionError),
            ("no", [b"16", b"16", b"17"], AssertionError),
        ]:
            with (
                self.subTest(mode=mode, values=values),
                patch.object(storage, "after_crash"),
            ):
                t = Mock()
                t.node.return_value.db.side_effect = values
                fn = CASES["storage.crash-prefix-" + mode][0]
                if error:
                    with self.assertRaises(error):
                        fn(t)
                else:
                    self.assertEqual(fn(t)["transactions"], 16)

    def test_explicit_sync_is_required_for_async_recovery(self):
        for mode in ("everysec", "no"):
            t = Mock()
            t.node.return_value.lab.options.profile = {"storage": {}}
            with (
                self.assertRaises(Unverified),
                patch.object(storage, "after_crash") as restart,
            ):
                CASES["storage.crash-expiry-" + mode][0](t)
            restart.assert_not_called()

    def test_presets_expose_both_sync_contracts(self):
        from correctness.profiles import preset, storage_status

        for name in ("nazo", "redis", "valkey", "kividb"):
            cfg = preset(name)["storage"]
            for mode in ("always", "everysec"):
                self.assertIsNone(storage_status(cfg, "crash-synced-" + mode))
        self.assertEqual(
            storage_status({"modes": {"always": []}}, "crash-expiry-no")[0],
            "UNVERIFIED",
        )
