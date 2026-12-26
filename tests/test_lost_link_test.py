"""The supervised lost-link test against synthetic hubs. No radio or motor is used."""

import asyncio
import io
import os
import tempfile
import unittest
from contextlib import redirect_stderr
from functools import partial
from pathlib import Path
from unittest import mock

from poly_robotics import cli, lost_link_test
from poly_robotics.ble import ProbeError
from poly_robotics.drivers import lwp
from poly_robotics.drivers.bleak_link import BleakHubLink
from poly_robotics.lost_link_test import run_lost_link
from test_motor_bench import FAST, UPRIGHT, LyingHub


class LoggingHub(LyingHub):
    """Writes every message to a file at once, so the record outlives a killed program."""

    log = None

    async def write_gatt_char(self, characteristic, message, response):
        with open(self.log, "a", encoding="ascii") as file:
            file.write(f"{os.getpid()} {bytes(message).hex()}\n")
        await super().write_gatt_char(characteristic, message, response)


class RefusingHub(LoggingHub):
    async def write_gatt_char(self, characteristic, message, response):
        await super().write_gatt_char(characteristic, message, response)
        if lwp.classify(message) is lwp.Write.MOTION:
            self.running[2].cancel()
            self.running = None
            self.say(0x05, 0x81, 0x06)


async def logged_link(hub_type, log):
    """At module level, so the killed program can import it."""
    def factory(*args, **kwargs):
        hub = hub_type(*args, **kwargs)
        hub.log = log
        return hub
    return BleakHubLink(object(), factory)


class LostLinkTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.hubs, self.asked = [], []
        for name, value in {"DURATION_MS": 300, "INTERRUPT_AFTER_SECONDS": 0.05, "WATCH_SECONDS": 0.1,
                            "BUTTON_SECONDS": 0.2}.items():
            patch = mock.patch.object(lost_link_test, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def link(self, *hub_types):
        """The given hub types in turn, then plain ones."""
        kinds = list(hub_types)

        def factory(*args, **kwargs):
            self.hubs.append((kinds.pop(0) if kinds else LyingHub)(*args, **kwargs))
            return self.hubs[-1]

        async def find_link():
            return BleakHubLink(object(), factory)
        return find_link

    def answers(self, **changes):
        async def ask(text):
            self.asked.append(text)
            for word, answer in changes.items():
                if word in text:
                    return answer() if callable(answer) else answer
            if "Type" in text:
                return text.split('"')[1]
            return "y" if "[y/n]" in text else "0.9" if "how many seconds" in text else ""
        return ask

    def press_button(self):
        """The hub switches off shortly after the operator starts the movement."""
        asyncio.get_running_loop().call_later(0.1, self.hubs[-1].drop)
        return ""

    def written(self, kind):
        return [len(hub.of_kind(kind)) for hub in self.hubs]

    async def test_closed_link_sends_no_brake_and_nothing_after_reconnecting(self):
        report = await run_lost_link("close", self.link(), self.answers(), **FAST)
        self.assertEqual((report["status"], report["reason"]), ("pass", None))
        self.assertEqual([r["result"] for r in report["runs"]], ["outcome_unknown"] * 3)
        # A driving connection, then one with motors blocked, three times.
        self.assertEqual(self.written(lwp.Write.MOTION), [1, 0] * 3)
        self.assertEqual(self.written(lwp.Write.STOP), [0] * 6)
        self.assertFalse(any(hub.is_connected for hub in self.hubs))

    async def test_every_run_needs_new_permission(self):
        await run_lost_link("close", self.link(), self.answers(), **FAST)
        phrases = [text for text in self.asked if "Type" in text]
        self.assertEqual(len(phrases), 3)
        report = await run_lost_link("close", self.link(), self.answers(Type="yes"), **FAST)
        self.assertEqual((report["reason"], len(self.hubs)), ("phrase_not_typed", 6))

    async def test_robot_not_on_its_back_never_moves(self):
        class Standing(LyingHub):
            gravity = UPRIGHT
        report = await run_lost_link("close", self.link(Standing), self.answers(), **FAST)
        self.assertEqual((report["reason"], self.written(lwp.Write.MOTION)), ("robot_is_not_on_its_back", [0]))

    async def test_only_a_measured_short_time_with_the_link_gone_passes(self):
        for answer, reason in (("1.3", "tracks_ran_too_long"), ("", "time_not_measured"), ("0", "time_not_measured"),
                               ("nan", "time_not_measured"), ("fast", "time_not_measured")):
            with self.subTest(answer=answer):
                report = await run_lost_link("close", self.link(), self.answers(seconds=answer), **FAST)
                self.assertEqual((report["reason"], len(report["runs"])), (reason, 1))
                self.assertFalse(report["runs"][0]["passed"])
        report = await run_lost_link("close", self.link(), self.answers(steadily="n"), **FAST)
        self.assertEqual(report["reason"], "link_may_have_outlasted_the_movement")

    async def test_tracks_that_keep_running_end_the_test_at_once(self):
        report = await run_lost_link("close", self.link(), self.answers(NOW="n"), **FAST)
        self.assertEqual((report["reason"], len(self.hubs)), ("tracks_did_not_stop", 1))

    async def test_movement_after_reconnecting_fails(self):
        class Creeping(LyingHub):
            async def write_gatt_char(self, characteristic, message, response):
                if message[2] == 0x21 and message[3] == 0x00:
                    self.values[0x00, 2] = (self.counts()[0] + 5).to_bytes(4, "little")
                await super().write_gatt_char(characteristic, message, response)
        report = await run_lost_link("close", self.link(LyingHub, Creeping), self.answers(), **FAST)
        self.assertEqual(report["reason"], "moved_after_reconnecting")
        self.assertEqual(self.written(lwp.Write.MOTION), [1, 0])
        report = await run_lost_link("close", self.link(), self.answers(**{"stay still": "n"}), **FAST)
        self.assertEqual(report["reason"], "moved_after_reconnecting")

    async def test_reconnecting_can_be_tried_again_or_given_up(self):
        find, calls = self.link(), []

        async def sleepy():
            calls.append(1)
            if len(calls) == 2:
                raise ProbeError("synthetic")
            return await find()
        with mock.patch.object(lost_link_test, "RUNS", 1):
            report = await run_lost_link("close", sleepy, self.answers(), **FAST)
            self.assertEqual((report["status"], len(calls)), ("pass", 3))
            calls.clear()
            report = await run_lost_link("close", sleepy, self.answers(**{"Could not": "q"}), **FAST)
        self.assertEqual(report["reason"], "not_connected")

    async def test_button_run_passes_when_the_hub_switches_off(self):
        report = await run_lost_link("button", self.link(), self.answers(**{"Next": self.press_button}), **FAST)
        self.assertEqual((report["status"], report["reason"]), ("pass", None))
        self.assertEqual(self.written(lwp.Write.MOTION), [1, 0] * 3)
        self.assertFalse(any("how many seconds" in text for text in self.asked))

    async def test_button_that_is_not_pressed_ends_with_brakes(self):
        report = await run_lost_link("button", self.link(), self.answers(), **FAST)
        self.assertEqual(report["reason"], "hub_did_not_switch_off")
        self.assertEqual((self.written(lwp.Write.STOP), self.hubs[0].is_connected), ([3], False))

    async def killed(self, hub_type):
        with tempfile.TemporaryDirectory() as folder:
            log = Path(folder, "log")
            with mock.patch.object(lost_link_test, "RUNS", 1), \
                    mock.patch.object(lost_link_test, "INTERRUPT_AFTER_SECONDS", 0.2):
                report = await run_lost_link("kill", partial(logged_link, hub_type, str(log)), self.answers(), **FAST)
            lines = [line.split() for line in log.read_text(encoding="ascii").splitlines()]
        return report, [(int(pid), lwp.classify(bytes.fromhex(message))) for pid, message in lines]

    async def test_killed_program_never_brakes(self):
        # The killed program is a real, separate process; only its hub is synthetic.
        report, writes = await self.killed(LoggingHub)
        self.assertEqual((report["status"], report["reason"]), ("pass", None))
        self.assertEqual(report["runs"][0]["reason"], "program_killed")
        driving = [kind for pid, kind in writes if pid != os.getpid()]
        self.assertEqual((driving.count(lwp.Write.MOTION), driving[-1]), (1, lwp.Write.MOTION))
        self.assertEqual({kind for pid, kind in writes if pid == os.getpid()}, {lwp.Write.TELEMETRY})

    async def test_refused_movement_is_not_counted_as_a_kill(self):
        report, _ = await self.killed(RefusingHub)
        self.assertEqual((report["status"], report["runs"][0]["passed"]), ("ended_early", False))
        self.assertNotIn("result", report["runs"][0])

    def test_needs_a_terminal_and_an_address(self):
        with mock.patch("sys.stdin", io.StringIO("y\n")), mock.patch.object(lost_link_test, "run_lost_link") as run, \
                redirect_stderr(io.StringIO()):
            self.assertEqual(lost_link_test.main(["close", "--address", "synthetic"]), 1)
            with self.assertRaises(SystemExit):
                lost_link_test.main(["close"])
            with self.assertRaises(SystemExit):
                cli.build_parser().parse_args(["lost_link_test"])
        run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
