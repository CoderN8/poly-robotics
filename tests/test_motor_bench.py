"""The supervised motor test against a synthetic hub. No radio or motor is used."""

import unittest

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
            return CONFIRMATION_PHRASE if "Type" in text else "y" if "[y/n]" in text else ""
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

    async def test_no_connection_without_every_confirmation(self):
        for changes in ({"back": "n"}, {"steady": ""}, {"green": "no"}, {"Type": "yes"}):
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
        report = await run_bench(self.link(), self.answers(**{"Did its own left": "n"}), **FAST)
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

    def test_diagnostic_cli_has_no_motor_command(self):
        for word in ("motor", "motor_bench", "drive", "move"):
            with self.subTest(word=word), self.assertRaises(SystemExit):
                cli.build_parser().parse_args([word])


if __name__ == "__main__":
    unittest.main()
