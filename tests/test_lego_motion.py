"""The LEGO driver's movement and stop code against a synthetic hub. No radio or motor is used."""

import asyncio
import struct
import unittest
from datetime import datetime, timedelta, timezone

from poly_robotics.adapter import PhysicalAdapter
from poly_robotics.contract import ActionRequest, Clock, Connection, DriverError, Effect, Motion, Status
from poly_robotics.drivers import lwp
from poly_robotics.drivers.bleak_link import BleakHubLink
from poly_robotics.drivers.lego_boost import CONFIRMATION_PHRASE, LegoBoostDriver, Mounting, SupervisedLiveMode
from poly_robotics.mobility import MOBILITY
from test_lego_sensors import SyntheticHub

BRAKES = list(lwp.brake_messages())


class MotorHub(SyntheticHub):
    """Runs timed drives like a hub: counts, brakes itself at the end, and reports."""

    degrees_per_second = 1000
    answers_motion = True

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.values = dict(self.values) | {(0x00, 2): bytes(4), (0x01, 2): bytes(4)}
        self.running = None
        self.broken_writes = 0

    def of_kind(self, kind):
        return [m for m in self.written if lwp.classify(m) is kind]

    def counts(self):
        return tuple(struct.unpack("<i", self.values[port, 2])[0] for port in (0, 1))

    def _end(self, flags):
        started, speeds, timer = self.running
        self.running = None
        timer.cancel()
        seconds = asyncio.get_running_loop().time() - started
        for port, speed in enumerate(speeds):
            moved = round(self.degrees_per_second * speed / 100 * seconds)
            self.values[port, 2] = struct.pack("<i", self.counts()[port] + moved)
        if self.is_connected and self.answers_motion:
            self.say(0x82, 0x10, flags)

    async def write_gatt_char(self, characteristic, message, response):
        if message[2] != 0x81:
            return await super().write_gatt_char(characteristic, message, response)
        self.written.append(bytes(message))
        if message in BRAKES:
            if self.broken_writes:
                self.broken_writes -= 1
                raise OSError("synthetic")
            if self.running:
                self._end(0x04)
            return
        duration, a, b = struct.unpack_from("<Hbb", message, 6)
        loop = asyncio.get_running_loop()
        self.running = (loop.time(), (a, b), loop.call_later(duration / 1000, lambda: self._end(0x0A)))
        if self.answers_motion:
            self.say(0x82, 0x10, 0x01)


def armed(**kwargs):
    return SupervisedLiveMode(operator_present=True, hardware_secured=True, stop_ready=True,
                              phrase=CONFIRMATION_PHRASE, **kwargs)


def request(operation="drive", direction="forward", speed=10, duration=100, request_id="r1"):
    now = datetime.now(timezone.utc)
    parameters = {} if operation == "stop" else {
        "direction": direction, "speed_percent": speed, "duration_ms": duration}
    return ActionRequest(request_id, "actor", "consumer", "test-hub", MOBILITY, operation, now,
                         now + timedelta(seconds=5), parameters)


class MotionTests(unittest.IsolatedAsyncioTestCase):
    async def start(self, hub_type=MotorHub, live=None, margin=0.4, **kwargs):
        made = []

        def factory(*args, **options):
            made.append(hub_type(*args, **options))
            return made[-1]
        self.live = live or armed()
        self.driver = LegoBoostDriver("test-hub", BleakHubLink(object(), factory), live=self.live,
                                      settle_seconds=0, reply_seconds=0.1, **kwargs)
        self.adapter = PhysicalAdapter(self.driver, motion_margin_seconds=margin)
        await self.adapter.connect()
        self.hubs = made
        return made[0]

    async def moving(self, duration=1000):
        task = asyncio.create_task(self.adapter.execute(request(duration=duration)))
        await asyncio.wait_for(self.driver.motion_started.wait(), 1)
        await asyncio.sleep(0.05)
        return task

    async def test_directions_reach_the_right_motors(self):
        cases = {("drive", "forward"): (10, 10), ("drive", "reverse"): (-10, -10),
                 ("turn", "left"): (-10, 10), ("turn", "right"): (10, -10)}
        for mounting, arrange in ((Mounting(), lambda left, right: (left, right)),
                                  (Mounting("B", -1), lambda left, right: (-right, -left))):
            hub = await self.start(mounting=mounting)
            for number, ((operation, direction), sides) in enumerate(cases.items()):
                with self.subTest(mounting=mounting, operation=operation, direction=direction):
                    before = len(hub.of_kind(lwp.Write.MOTION))
                    result = await self.adapter.execute(request(operation, direction, request_id=f"r{number}"))
                    self.assertEqual((result.status, result.effect), (Status.COMPLETED, Effect.PHYSICAL))
                    sent = hub.of_kind(lwp.Write.MOTION)[before:]
                    self.assertEqual(sent, [lwp.timed_drive(100, *arrange(*sides))])
            await self.adapter.disconnect()

    async def test_stop_mid_motion_brakes_every_way(self):
        hub = await self.start()
        task = await self.moving()
        await self.adapter.stop()
        result = await asyncio.wait_for(task, 0.5)
        self.assertEqual((result.status, result.effect), (Status.STOPPED, Effect.PHYSICAL))
        self.assertEqual(hub.of_kind(lwp.Write.STOP), BRAKES)
        self.assertIsNone(hub.running)

    async def test_one_failed_brake_does_not_skip_the_others(self):
        hub = await self.start()
        task = await self.moving()
        hub.broken_writes = 1
        with self.assertRaisesRegex(DriverError, "stop_not_sent"):
            await self.adapter.stop()
        self.assertEqual(hub.of_kind(lwp.Write.STOP), BRAKES)
        self.assertIsNone(hub.running)
        await task

    async def test_one_hanging_brake_does_not_block_the_others(self):
        for hanging in range(3):
            class Hanging(MotorHub):
                async def write_gatt_char(self, characteristic, message, response):
                    if message == BRAKES[hanging]:
                        await asyncio.sleep(30)
                    await super().write_gatt_char(characteristic, message, response)
            with self.subTest(hanging=hanging):
                hub = await self.start(Hanging)
                task = await self.moving()
                # Through the adapter, so its own limit must leave time for all three.
                with self.assertRaisesRegex(DriverError, "stop_not_confirmed"):
                    await self.adapter.stop()
                self.assertEqual(hub.of_kind(lwp.Write.STOP), BRAKES[:hanging] + BRAKES[hanging + 1:])
                self.assertIsNone(hub.running)
                self.assertIs((await asyncio.wait_for(task, 0.5)).status, Status.STOPPED)

    async def test_every_brake_is_tried_when_all_hang(self):
        tried = []

        class Hanging(MotorHub):
            async def write_gatt_char(self, characteristic, message, response):
                if message in BRAKES:
                    tried.append(message)
                    await asyncio.sleep(30)
                await super().write_gatt_char(characteristic, message, response)
        await self.start(Hanging)
        with self.assertRaisesRegex(DriverError, "stop_not_confirmed"):
            await self.adapter.stop()
        self.assertEqual(tried, BRAKES)

    async def test_stuck_message_does_not_hold_back_the_brakes(self):
        class Stuck(MotorHub):
            async def write_gatt_char(self, characteristic, message, response):
                await super().write_gatt_char(characteristic, message, response)
                if lwp.classify(message) is lwp.Write.MOTION:
                    await asyncio.sleep(30)  # The hub acts on it, but the write never finishes.
        hub = await self.start(Stuck)
        task = await self.moving()
        stopping = asyncio.create_task(self.adapter.stop())
        await asyncio.sleep(0.75)  # Before the hub would end the run itself.
        self.assertEqual(hub.of_kind(lwp.Write.STOP), BRAKES)
        self.assertIsNone(hub.running)
        # The write is still open, so the hub might act on it again.
        with self.assertRaisesRegex(DriverError, "stop_not_confirmed"):
            await stopping
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    def late_hub(self, seconds):
        class Late(MotorHub):
            async def write_gatt_char(self, characteristic, message, response):
                if lwp.classify(message) is lwp.Write.MOTION:
                    await asyncio.sleep(seconds)  # Stalls before it reaches the hub.
                await super().write_gatt_char(characteristic, message, response)
        return Late

    def assert_braked_after_the_motion(self, hub):
        sent = [m for m in hub.written if lwp.classify(m) is not lwp.Write.TELEMETRY]
        motions = [i for i, m in enumerate(sent) if lwp.classify(m) is lwp.Write.MOTION]
        self.assertEqual(len(motions), 1)
        self.assertEqual(sent[:3], BRAKES)  # Straight away.
        self.assertEqual(sent[motions[0] + 1:][-3:], BRAKES)
        self.assertIsNone(hub.running)

    async def test_stop_is_confirmed_only_after_a_late_motion_is_braked(self):
        hub = await self.start(self.late_hub(1))
        task = await self.moving()
        await self.adapter.stop()
        self.assert_braked_after_the_motion(hub)
        self.assertIsNot((await task).status, Status.COMPLETED)

    async def test_very_late_motion_is_unconfirmed_but_still_braked(self):
        hub = await self.start(self.late_hub(2.1), margin=3)
        task = await self.moving()
        with self.assertRaisesRegex(DriverError, "stop_not_confirmed"):
            await self.adapter.stop()
        self.assertEqual(hub.of_kind(lwp.Write.MOTION), [])
        await asyncio.sleep(1)
        self.assert_braked_after_the_motion(hub)
        self.assertIsNot((await task).status, Status.COMPLETED)

    async def test_cancelled_motion_that_arrives_late_is_braked(self):
        hub = await self.start(self.late_hub(0.8))
        task = await self.moving()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assert_braked_after_the_motion(hub)

    async def test_no_second_motion_while_one_is_still_on_its_way(self):
        hub = await self.start(self.late_hub(0.7))
        first = asyncio.create_task(self.driver.move(Motion(1, 1, 10, 100)))
        await asyncio.wait_for(self.driver.motion_started.wait(), 1)
        first.cancel()
        await asyncio.gather(first, return_exceptions=True)
        second = await self.driver.move(Motion(1, 1, 10, 100))
        self.assertEqual((second.status, second.reason), (Status.REFUSED, "earlier_motion_unfinished"))
        await self.driver.stop()
        self.assert_braked_after_the_motion(hub)

    async def test_silent_hub_is_braked_and_reported_unknown(self):
        class Silent(MotorHub):
            answers_motion = False
        hub = await self.start(Silent)
        result = await self.adapter.execute(request())
        self.assertEqual((result.status, result.effect), (Status.OUTCOME_UNKNOWN, Effect.UNKNOWN))
        self.assertEqual(hub.of_kind(lwp.Write.STOP), BRAKES)

    async def test_cancelling_brakes_before_it_ends(self):
        hub = await self.start()
        task = await self.moving()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(hub.of_kind(lwp.Write.STOP), BRAKES)
        self.assertIsNone(hub.running)

    async def test_disconnecting_mid_motion_brakes_first(self):
        hub = await self.start()
        task = await self.moving()
        await self.adapter.disconnect()
        await task
        self.assertTrue(hub.of_kind(lwp.Write.STOP))
        self.assertIsNone(hub.running)
        self.assertFalse(hub.is_connected)

    async def test_lost_link_ends_permission_and_nothing_resumes(self):
        hub = await self.start()
        task = await self.moving()
        hub.drop()
        result = await asyncio.wait_for(task, 1)
        self.assertEqual((result.status, result.reason), (Status.OUTCOME_UNKNOWN, "link_lost_and_stop_not_confirmed"))
        self.assertIs(self.driver.connection, Connection.LOST)
        await self.adapter.disconnect()
        await self.adapter.connect()
        again = await self.adapter.execute(request(request_id="r2"))
        self.assertEqual((again.status, again.reason), (Status.REFUSED, "supervised_live_mode_ended"))
        self.assertEqual(self.hubs[1].of_kind(lwp.Write.MOTION), [])

    async def test_ended_supervision_blocks_motion_but_not_stop(self):
        class Later(Clock):
            ahead = timedelta(0)

            def now(self):
                return super().now() + self.ahead
        clock = Later()
        hub = await self.start(live=armed(clock=clock, valid_seconds=60))
        clock.ahead = timedelta(seconds=61)
        self.assertIs((await self.adapter.execute(request())).status, Status.REFUSED)
        # Even past the adapter, the driver refuses.
        self.assertIs((await self.driver.move(Motion(1, 1, 10, 100))).status, Status.REFUSED)
        self.assertEqual(hub.of_kind(lwp.Write.MOTION), [])
        await self.adapter.stop()
        self.assertEqual(hub.of_kind(lwp.Write.STOP), BRAKES)

    async def test_live_ceilings(self):
        hub = await self.start()
        for number, limits in enumerate(({"speed": 21}, {"duration": 1001})):
            result = await self.adapter.execute(request(request_id=f"r{number}", **limits))
            self.assertEqual((result.status, result.reason), (Status.REFUSED, "beyond_device_limits"))
        self.assertIs((await self.driver.move(Motion(1, 1, 21, 100))).status, Status.REFUSED)
        self.assertEqual(hub.of_kind(lwp.Write.MOTION), [])


if __name__ == "__main__":
    unittest.main()
