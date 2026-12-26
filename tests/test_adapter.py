"""The adapter against simulated robots: what is refused, bounded, stopped and reported."""

import asyncio
import unittest
from datetime import datetime, timedelta, timezone

from poly_robotics.adapter import PhysicalAdapter
from poly_robotics.contract import ActionRequest, Availability, DriverError, Effect, Status
from poly_robotics.drivers.simulated import SimulatedDriver, SyntheticTrackBase
from poly_robotics.mobility import CAPABILITIES, MOBILITY, SENSING, STATUS

DRIVE = {"direction": "forward", "speed_percent": 10, "duration_ms": 100}


def request(operation="drive", capability=MOBILITY, parameters=None, request_id="r1", device_id="simulated-base-1",
            age=0.0, life=5.0):
    issued = datetime.now(timezone.utc) - timedelta(seconds=age)
    return ActionRequest(request_id, "actor", "consumer", device_id, capability, operation, issued,
                         issued + timedelta(seconds=life), DRIVE if parameters is None else parameters)


class AdapterTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.driver = SimulatedDriver()
        self.adapter = PhysicalAdapter(self.driver)
        await self.adapter.connect()

    async def test_refused_requests_never_move(self):
        cases = {
            "wrong_device": request(device_id="other"),
            "unknown_capability": request(capability=type(MOBILITY)("cap-physical-mobility", "9.0.0")),
            "unknown_operation": request("read", MOBILITY, {"quantity": "pitch"}),
            "wrong_capability": request("read", SENSING["pitch"], {"quantity": "roll"}),
            "parameters_do_not_match_operation": request(parameters=DRIVE | {"port": 1}),
            "speed_percent_out_of_bounds": request(parameters=DRIVE | {"speed_percent": 31}),
            "duration_ms_out_of_bounds": request(parameters=DRIVE | {"duration_ms": 2001}),
            "direction_not_allowed": request(parameters=DRIVE | {"direction": "up"}),
            "not_current": request(age=6),
            "valid_for_too_long": request(life=11),
            "malformed_request": request(request_id=""),
        }
        for reason, bad in cases.items():
            with self.subTest(reason=reason):
                result = await self.adapter.execute(bad)
                self.assertEqual((result.status, result.reason, result.effect), (Status.REFUSED, reason, Effect.NONE))
        self.assertEqual(self.driver.motions_started, 0)

    async def test_drive_runs_once_however_often_it_is_sent(self):
        drive = request()
        first, again = await self.adapter.execute(drive), await self.adapter.execute(drive)
        self.assertEqual((first.status, first.effect, first.replayed), (Status.COMPLETED, Effect.SIMULATED, False))
        self.assertTrue(again.replayed)
        changed = await self.adapter.execute(request(parameters=DRIVE | {"speed_percent": 20}))
        self.assertEqual(changed.reason, "request_id_reused")
        self.assertEqual(self.driver.motions_started, 1)

    async def test_stop_interrupts_and_works_when_late(self):
        moving = asyncio.create_task(self.adapter.execute(request(parameters=DRIVE | {"duration_ms": 2000})))
        await asyncio.sleep(0.05)
        self.assertEqual((await self.adapter.execute(request(request_id="r2"))).reason, "already_moving")
        stopped = await self.adapter.execute(request("stop", parameters={}, request_id="r3", age=60))
        self.assertIs(stopped.status, Status.COMPLETED)
        self.assertIs((await asyncio.wait_for(moving, 1)).status, Status.STOPPED)

    async def test_lost_link_is_unknown_and_does_not_resume(self):
        moving = asyncio.create_task(self.adapter.execute(request(parameters=DRIVE | {"duration_ms": 2000})))
        await asyncio.sleep(0.05)
        self.driver.lose_link()
        self.assertIs((await asyncio.wait_for(moving, 1)).status, Status.OUTCOME_UNKNOWN)
        await self.adapter.connect()
        self.assertEqual(self.driver.motions_started, 1)

    async def test_driver_that_hangs_or_fails_is_stopped(self):
        async def hang(motion, may_start):
            await asyncio.sleep(30)

        async def fail(motion, may_start):
            raise DriverError("synthetic")
        adapter = PhysicalAdapter(self.driver, motion_margin_seconds=0.05)
        for number, (move, reason) in enumerate(((hang, "no_confirmation_in_time"), (fail, "synthetic"))):
            self.driver.move = move
            result = await adapter.execute(request(request_id=f"x{number}"))
            self.assertEqual((result.status, result.reason), (Status.OUTCOME_UNKNOWN, reason))
            self.assertEqual(self.driver.stops, number + 1)

    async def test_each_sensor_is_its_own_capability(self):
        def available():
            return {s.capability for s in self.adapter.capabilities()
                    if s.availability.status is Availability.AVAILABLE}
        self.assertEqual(available(), set(CAPABILITIES))
        self.driver.detached = {"distance_ahead"}
        self.assertEqual(available(), set(CAPABILITIES) - {SENSING["distance_ahead"]})
        missing = await self.adapter.execute(request("read", SENSING["distance_ahead"], {"quantity": "distance_ahead"}))
        self.assertEqual((missing.status, missing.reason), (Status.FAILED, "not_attached"))
        self.driver.lose_link()
        self.assertEqual(available(), {STATUS})

    async def test_other_body_same_requests_own_limits(self):
        track = SyntheticTrackBase()
        adapter = PhysicalAdapter(track)
        await adapter.connect()
        ok = await adapter.execute(request(device_id="synthetic-track-1"))
        fast = await adapter.execute(request(device_id="synthetic-track-1", request_id="r2",
                                             parameters=DRIVE | {"speed_percent": 25}))
        self.assertEqual((ok.status, fast.reason), (Status.COMPLETED, "beyond_device_limits"))
        self.assertEqual((ok.request_id, fast.request_id), ("r1", "r2"))
        # A request made for the old body does not carry over to its replacement.
        self.assertEqual((await adapter.execute(request(request_id="r3"))).reason, "wrong_device")
        self.assertEqual(track.motions_started, 1)


if __name__ == "__main__":
    unittest.main()
