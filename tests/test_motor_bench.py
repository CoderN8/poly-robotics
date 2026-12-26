"""The supervised motor test against a synthetic hub. No radio or motor is used."""

import asyncio
import io
import struct
import unittest
from contextlib import redirect_stderr
from unittest import mock

from poly_robotics import cli, motor_bench
from poly_robotics.drivers import lwp
from poly_robotics.drivers.bleak_link import BleakHubLink
from poly_robotics.drivers.lego_boost import CONFIRMATION_PHRASE
from poly_robotics.motor_bench import BenchStopped, run_bench
from test_lego_motion import MotorHub

# Raw gravity: 0x3F is 63 and 0xC1 is -63, on the hub's x, y and z.
ON_BACK, ON_FACE, UPRIGHT = bytes((0, 0, 0x3F)), bytes((0, 0, 0xC1)), bytes((1, 0xC1, 4))
FAST = {"settle_seconds": 0, "reply_seconds": 0.3}


class LyingHub(MotorHub):
    gravity = ON_BACK
    degrees_per_second = 3000  # Well past the least turn that passes, even if a timer is a little early.

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.values[0x3A, 4] = self.gravity


class BenchTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.hubs = []
        self.asked = []
        for name, value in {"DURATION_MS": 100, "STOP_TEST_DURATION_MS": 400, "STOP_AFTER_SECONDS": 0.05}.items():
            original = getattr(motor_bench, name)
            setattr(motor_bench, name, value)
            self.addCleanup(setattr, motor_bench, name, original)

    def link(self, hub_type=LyingHub):
        def factory(*args, **kwargs):
            self.hubs.append(hub_type(*args, **kwargs))
            return self.hubs[-1]

        async def find_link():
            return BleakHubLink(object(), factory)
        return find_link

    def answers(self, **changes):
        """Yes to everything, except questions containing a given word."""
        async def ask(text):
            self.asked.append(text)
            for word, answer in changes.items():
                if word in text:
                    return answer() if callable(answer) else answer
            return text.split('"')[1] if "Type" in text else "y" if "[y/n]" in text else ""
        return ask

    def motions(self):
        return self.hubs[0].of_kind(lwp.Write.MOTION) if self.hubs else []

    async def test_full_run_passes(self):
        report = await run_bench(self.link(), self.answers(), **FAST)
        self.assertEqual((report["status"], report["reason"]), ("pass", None))
        self.assertEqual([s["result"] for s in report["steps"]], ["completed"] * 4 + ["stopped"])
        self.assertEqual(len(self.motions()), 5)
        self.assertIsNone(self.hubs[0].running)
        self.assertFalse(self.hubs[0].is_connected)

    async def test_vernie_turns_left_by_driving_port_b_forward(self):
        # Port A is its left track: rolling only that track by hand moved only counter A.
        await run_bench(self.link(), self.answers(), **FAST)
        speeds = [struct.unpack("bb", bytes(m[8:10])) for m in self.motions()]
        self.assertEqual(speeds, [(10, 10), (-10, -10), (-10, 10), (10, -10), (10, 10)])

    async def test_no_connection_without_every_confirmation(self):
        for changes in ({"back": "n"}, {"steady": ""}, {"green": "no"}, {"Type": "yes"}, {"Type": CONFIRMATION_PHRASE}):
            with self.subTest(changes=changes), self.assertRaises(BenchStopped):
                await run_bench(self.link(), self.answers(**changes), **FAST)
        self.assertEqual(self.hubs, [])

    async def test_robot_not_on_its_back_never_moves(self):
        for pose in (UPRIGHT, ON_FACE):
            class Posed(LyingHub):
                gravity = pose
            self.hubs.clear()
            with self.subTest(pose=pose):
                report = await run_bench(self.link(Posed), self.answers(), **FAST)
                self.assertEqual((report["reason"], self.motions()), ("robot_is_not_on_its_back", []))

    async def test_set_upright_between_steps_stops_there(self):
        def stand_up():
            self.hubs[0].values[0x3A, 4] = UPRIGHT
            return ""
        report = await run_bench(self.link(), self.answers(**{"Next: reverse": stand_up}), **FAST)
        self.assertEqual((report["reason"], len(self.motions())), ("robot_is_not_on_its_back", 1))

    async def test_operator_can_finish_or_disagree(self):
        report = await run_bench(self.link(), self.answers(**{"Next: reverse": "q"}), **FAST)
        self.assertEqual((report["reason"], len(self.motions())), ("ended_by_operator", 1))
        self.hubs.clear()
        report = await run_bench(self.link(), self.answers(**{"track on your left": "n"}), **FAST)
        self.assertEqual((report["reason"], len(self.motions())), ("step_did_not_pass", 1))
        self.assertFalse(report["steps"][0]["passed"])

    async def test_wrong_direction_fails_whatever_the_operator_says(self):
        class Reversed(LyingHub):
            degrees_per_second = -1000
        report = await run_bench(self.link(Reversed), self.answers(), **FAST)
        self.assertEqual((report["reason"], len(self.motions())), ("step_did_not_pass", 1))

    async def test_drifting_motor_is_braked(self):
        class Drifting(LyingHub):
            async def write_gatt_char(self, characteristic, message, response):
                if message[2] == 0x21 and message[3] == 0x00 and self.of_kind(lwp.Write.MOTION):
                    self.values[0x00, 2] = (self.counts()[0] + 9).to_bytes(4, "little")
                await super().write_gatt_char(characteristic, message, response)
        report = await run_bench(self.link(Drifting), self.answers(), **FAST)
        self.assertEqual(report["reason"], "still_moving_after_the_end")
        self.assertTrue(self.hubs[0].of_kind(lwp.Write.STOP))

    async def test_lost_link_keeps_the_step_it_interrupted(self):
        class Dropping(LyingHub):
            async def write_gatt_char(self, characteristic, message, response):
                await super().write_gatt_char(characteristic, message, response)
                if lwp.classify(message) is lwp.Write.MOTION:
                    self.running[2].cancel()
                    self.drop()
        report = await run_bench(self.link(Dropping), self.answers(), **FAST)
        self.assertEqual((report["status"], len(self.motions())), ("ended_early", 1))
        self.assertEqual([(s["result"], s["passed"]) for s in report["steps"]], [("outcome_unknown", False)])

    async def test_failed_brake_at_the_end_keeps_the_report(self):
        def break_brakes():
            self.hubs[0].broken_writes = 3
            return "q"
        report = await run_bench(self.link(), self.answers(**{"Next: reverse": break_brakes}), **FAST)
        self.assertEqual(report["reason"], "ended_by_operator_then_stop_not_sent")
        self.assertTrue(report["steps"][0]["passed"])
        self.assertFalse(self.hubs[0].is_connected)

    async def test_hanging_brake_does_not_block_disconnection(self):
        class Hanging(LyingHub):
            async def write_gatt_char(self, characteristic, message, response):
                if lwp.classify(message) is lwp.Write.STOP:
                    await asyncio.sleep(30)
                await super().write_gatt_char(characteristic, message, response)
        report = await asyncio.wait_for(
            run_bench(self.link(Hanging), self.answers(**{"Next: reverse": "q"}), **FAST), 5)
        self.assertEqual(report["reason"], "ended_by_operator_then_stop_not_confirmed")

    async def test_stop_test_needs_some_movement(self):
        def block_tracks():
            self.hubs[0].degrees_per_second = 0
            return ""
        report = await run_bench(self.link(), self.answers(**{"stopped early": block_tracks}), **FAST)
        self.assertEqual((report["reason"], report["steps"][-1]["passed"]), ("step_did_not_pass", False))

    def test_prepared_input_is_refused_before_anything_else(self):
        with mock.patch("sys.stdin", io.StringIO("y\ny\ny\n")), mock.patch.object(motor_bench, "_main") as run:
            with redirect_stderr(io.StringIO()):
                self.assertEqual(motor_bench.main([]), 1)
        run.assert_not_called()

    def test_diagnostic_cli_has_no_motor_command(self):
        for word in ("motor", "motor_bench", "drive", "move"):
            with self.subTest(word=word), self.assertRaises(SystemExit):
                cli.build_parser().parse_args([word])


if __name__ == "__main__":
    unittest.main()
