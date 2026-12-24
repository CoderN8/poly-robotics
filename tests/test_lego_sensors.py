"""Driver, Bluetooth link and sensors command against a synthetic hub. No radio is used."""

import asyncio
import json
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from poly_robotics.adapter import PhysicalAdapter
from poly_robotics.ble import LEGO_SERVICE, ProbeError
from poly_robotics.cli import build_parser, run
from poly_robotics.contract import ActionRequest, DriverError, Effect, Motion, Status
from poly_robotics.drivers import lwp
from poly_robotics.drivers.bleak_link import BleakHubLink
from poly_robotics.drivers.lego_boost import (
    BUILDS, CONFIRMATION_PHRASE, LegoBoostDriver, Mounting, SupervisedLiveMode,
)
from poly_robotics.drivers.orientation import Orientation
from poly_robotics.mobility import MOBILITY
from poly_robotics.mounting_check import check_mounting
from poly_robotics.telemetry import find_hub, read_sensors

ADDRESS = "02:00:00:00:00:01"  # Synthetic, locally administered.
FAST = {"settle_seconds": 0, "reply_seconds": 0.05}


class SyntheticHub:
    """Answers protocol messages like a Move Hub, as a fake Bleak client."""

    parts = {0x00: 0x27, 0x01: 0x27, 0x02: 0x25, 0x3A: 0x28, 0x3C: 0x14}

    def __init__(self, device=None, disconnected_callback=None, timeout=None):
        self.lost = disconnected_callback
        self.is_connected = False
        self.written, self.modes, self.silent = [], {}, False
        self.values = {(0x02, 1): b"\x07", (0x02, 0): b"\x09", (0x00, 2): b"\x68\x01\0\0",
                       (0x01, 2): b"\xff\xff\xff\xff", (0x3A, 4): bytes((0, 0xC0, 0)), (0x3C, 0): b"\x35\x0f"}

    async def connect(self):
        self.is_connected = True

    async def disconnect(self):
        self.is_connected = False
        self.lost(self)

    def drop(self):
        self.is_connected = False
        self.lost(self)

    def say(self, *body):
        self.notify(None, bytearray((len(body) + 2, 0, *body)))

    async def start_notify(self, characteristic, callback):
        assert characteristic == lwp.LEGO_CHARACTERISTIC
        self.notify = callback
        for port, kind in self.parts.items():
            self.say(0x04, port, 1, kind, 0, *bytes(8))
        self.say(0x04, 0x10, 2, 0x27, 0, 0, 1)

    async def write_gatt_char(self, characteristic, message, response):
        self.written.append(bytes(message))
        if self.silent:
            return
        kind, first = message[2], message[3]
        if kind == 0x01:
            self.say(0x01, first, 0x06, *(b"\x5a" if first == 0x06 else b"\x17\x02\x00\x20"))
        elif kind == 0x41:
            self.modes[first] = message[4]
            self.say(0x47, first, message[4], 1, 0, 0, 0, 0)
        elif kind == 0x21:
            self.say(0x45, first, *self.values[first, self.modes[first]])


class NoVision(SyntheticHub):
    parts = {k: v for k, v in SyntheticHub.parts.items() if v != 0x25}


def linked(hub_type=SyntheticHub):
    made = []

    def factory(*args, **kwargs):
        made.append(hub_type(*args, **kwargs))
        return made[-1]
    return BleakHubLink(object(), factory), made


class SensorTests(unittest.IsolatedAsyncioTestCase):
    async def test_all_readings_and_only_telemetry_written(self):
        link, made = linked()
        mounting = Mounting(orientation=Orientation("-y", "+z", "+x"))
        report = await read_sensors(link, 2, 0, mounting=mounting, **FAST)
        self.assertEqual({q: r.get("value") for q, r in report["samples"][1].items()}, {
            "distance_ahead": 7, "surface_color": "red", "pitch": 0, "roll": 0,
            "left_rotation": 360, "right_rotation": -1, "battery_level": 90, "battery_voltage": 9.6})
        self.assertEqual(report["firmware"], "2.0.00.0217")
        self.assertEqual(report["mobility"], "supervised_live_mode_not_armed")
        self.assertTrue(made[0].written)
        self.assertEqual({lwp.classify(m) for m in made[0].written}, {lwp.Write.TELEMETRY})
        self.assertFalse(made[0].is_connected)

    async def test_missing_sensor_is_unavailable_not_zero(self):
        report = await read_sensors(linked(NoVision)[0], 1, 0, **FAST)
        reading = report["samples"][0]["distance_ahead"]
        self.assertEqual((reading["status"], reading["reason"]), ("unavailable", "not_attached"))
        self.assertNotIn("value", reading)

    async def test_lean_is_unavailable_until_mounting_is_measured(self):
        report = await read_sensors(linked()[0], 1, 0, **FAST)
        self.assertEqual(report["samples"][0]["pitch"]["reason"], "mounting_not_measured")

    async def test_mounting_check(self):
        link, made = linked()
        # What the person does before each Enter: tilt readings and motor counters.
        steps = iter([{}, {(0x3A, 4): bytes((0, 0xC9, 0xE0))}, {(0x3A, 4): bytes((0xE0, 0xC9, 0))},
                      {(0x00, 2): (460).to_bytes(4, "little")}, {(0x01, 2): (-91).to_bytes(4, "little", signed=True)}])

        async def ask(text):
            made[0].values.update(next(steps))
        report = await check_mounting(link, ask, **FAST)
        self.assertEqual(report["orientation"], {"up": "-y", "forward": "+z", "left": "+x"})
        self.assertEqual(report["lean_degrees"]["leaning_forward"], {"pitch": 30, "roll": 0})
        self.assertEqual(report["lean_degrees"]["leaning_left"], {"pitch": 0, "roll": -30})
        self.assertEqual(report["tracks"], {"left": "forward_counts_up", "right": "forward_counts_down"})
        self.assertEqual({lwp.classify(m) for m in made[0].written}, {lwp.Write.TELEMETRY})
        self.assertFalse(made[0].is_connected)

    def test_vernie_matches_the_measured_poses(self):
        vernie = BUILDS["vernie"].orientation
        for gravity, pitch, roll in (((1, -63, 4), -4, -1), ((1, -58, -27), 25, -1), ((29, -57, 4), -4, -27)):
            self.assertEqual((vernie.pitch(gravity), vernie.roll(gravity)), (pitch, roll))

    async def test_motor_messages_never_reach_an_unarmed_hub(self):
        link, made = linked()
        driver = LegoBoostDriver("test-hub", link, **FAST)
        await driver.connect()
        report = await driver.move(Motion(1, 1, 10, 200))
        self.assertIs(report.status, Status.REFUSED)
        with self.assertRaises(DriverError):
            await driver.stop()
        await driver.disconnect()
        self.assertFalse([m for m in made[0].written if m[2] == 0x81])

    async def test_request_that_expires_during_the_readings_never_starts(self):
        class SlowReadings(SyntheticHub):
            async def write_gatt_char(self, characteristic, message, response):
                if message[2] == 0x81:
                    self.written.append(bytes(message))
                    self.say(0x82, message[3], 0x0A)
                    return
                await asyncio.sleep(0.03)
                await super().write_gatt_char(characteristic, message, response)

        async def drive(valid_seconds):
            link, made = linked(SlowReadings)
            live = SupervisedLiveMode(operator_present=True, hardware_secured=True, stop_ready=True,
                                      phrase=CONFIRMATION_PHRASE)
            adapter = PhysicalAdapter(LegoBoostDriver("test-hub", link, live=live, settle_seconds=0, reply_seconds=1))
            await adapter.connect()
            now = datetime.now(timezone.utc)
            result = await adapter.execute(ActionRequest(
                "r1", "actor", "consumer", "test-hub", MOBILITY, "drive", now, now + timedelta(seconds=valid_seconds),
                {"direction": "forward", "speed_percent": 10, "duration_ms": 100}))
            motions = [m for m in made[0].written if lwp.classify(m) is lwp.Write.MOTION]
            await adapter.disconnect()
            return result, len(motions)

        late, motions = await drive(0.05)
        self.assertEqual((late.status, late.reason, late.effect, motions),
                         (Status.REFUSED, "not_current", Effect.NONE, 0))
        in_time, motions = await drive(5)
        self.assertEqual((in_time.status, motions), (Status.COMPLETED, 1))

    async def test_unplugged_silent_and_lost(self):
        link, made = linked()
        driver = LegoBoostDriver("test-hub", link, **FAST)
        await driver.connect()
        made[0].say(0x04, 0x02, 0)
        self.assertEqual((await driver.observe("distance_ahead")).reason, "not_attached")
        made[0].silent = True
        silent = await driver.observe("battery_level")
        self.assertEqual((silent.value, silent.reason), (None, "no_reply"))
        made[0].drop()
        self.assertEqual(driver.connection.value, "lost")
        self.assertEqual((await driver.observe("pitch")).reason, "device_not_connected")
        self.assertEqual(driver.attached_parts(), [])
        await driver.disconnect()

    async def test_failed_subscription_disconnects(self):
        class Broken(SyntheticHub):
            async def start_notify(self, *args):
                raise OSError("synthetic")
        link, made = linked(Broken)
        with self.assertRaises(OSError):
            await read_sensors(link, 1, 0, **FAST)
        self.assertFalse(made[0].is_connected)

    async def test_hub_that_hangs_up_is_reported_as_such(self):
        class HangsUp(SyntheticHub):
            async def start_notify(self, *args):
                self.drop()
                raise OSError("synthetic")
        with self.assertRaises(DriverError) as caught:
            await read_sensors(linked(HangsUp)[0], 1, 0, **FAST)
        self.assertEqual(caught.exception.reason, "hub_closed_connection")


class CommandTests(unittest.IsolatedAsyncioTestCase):
    @staticmethod
    def scanner(*rounds):
        remaining = list(rounds)

        class Scanner:
            @staticmethod
            async def discover(**kwargs):
                return {a: (SimpleNamespace(name="LEGO Move Hub", address=a),
                            SimpleNamespace(local_name="LEGO Move Hub", service_uuids=[LEGO_SERVICE], rssi=-50))
                        for a in remaining.pop(0)}
        return Scanner

    async def test_command_retries_scan_and_hides_address(self):
        args = build_parser().parse_args(["sensors", "--build", "vernie"])
        report = await run(args, self.scanner([], [ADDRESS]), SyntheticHub)
        self.assertEqual(report["status"], "complete")
        self.assertEqual(report["samples"][0]["pitch"]["value"], 0)
        self.assertNotIn(ADDRESS, json.dumps(report))

    async def test_gives_up_after_three_and_never_guesses(self):
        with self.assertRaises(ProbeError):
            await find_hub(1, self.scanner([], [], []), None)
        with self.assertRaisesRegex(ProbeError, "Multiple"):
            await find_hub(1, self.scanner([ADDRESS, "02:00:00:00:00:02"]), None)


if __name__ == "__main__":
    unittest.main()
