"""Supervised motor test (V-03) for a Vernie lying on its back. This moves real motors.

Run with python -m poly_robotics.motor_bench, by the person beside the robot. It is kept
out of the diagnostic CLI. Only this and lost_link_test, which asks the same questions, arm movement.
"""

import argparse
import asyncio
import json
import secrets
import sys
import uuid
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta, timezone
from typing import Any

from .adapter import PhysicalAdapter
from .ble import ProbeError
from .contract import ActionRequest, ActionResult, Availability, DriverError, Status
from .drivers.bleak_link import BleakHubLink
from .drivers.lego_boost import BUILDS, CONFIRMATION_PHRASE, HubLink, LegoBoostDriver, SupervisedLiveMode
from .mobility import MOBILITY
from .telemetry import find_hub

Ask = Callable[[str], Awaitable[str]]

SPEED_PERCENT = 10
DURATION_MS = 500
STOP_TEST_DURATION_MS = 1000
STOP_AFTER_SECONDS = 0.3
# Lying on its back reads about -90 degrees of pitch.
ON_BACK = range(-120, -59)
MIN_TURN_DEGREES = 10
STILL_WITHIN_DEGREES = 2

CONDITIONS = (
    "Is the robot on its back, with both tracks clear of the table, cables, hair and fingers?",
    "Is it steady, so it cannot roll or slide off the table?",
    "Can you reach the green button at once, to switch the hub off if anything looks wrong?",
)
# name, operation, direction, expected signs of the left and right track
MOVES = (
    ("forward", "drive", "forward", (1, 1)),
    ("reverse", "drive", "reverse", (-1, -1)),
    ("tracks opposite ways, as in a left turn", "turn", "left", (-1, 1)),
    ("tracks opposite ways, as in a right turn", "turn", "right", (1, -1)),
)


class BenchStopped(RuntimeError):
    """The test ended early. The reason is short and safe to show."""


def _discard_early_keys() -> None:
    """Forget what was typed before a question, so an early Enter cannot answer it."""
    try:
        import msvcrt
    except ImportError:
        import termios
        termios.tcflush(sys.stdin, termios.TCIFLUSH)
    else:
        while msvcrt.kbhit():
            msvcrt.getwch()


async def ask_in_terminal(text: str) -> str:
    _discard_early_keys()
    return await asyncio.to_thread(input, text)


async def _yes(ask: Ask, question: str) -> bool:
    return (await ask(f"{question} [y/n]: ")).strip().casefold() in ("y", "yes")


async def supervise(ask: Ask) -> SupervisedLiveMode:
    """Questions for the person beside the robot. Software cannot check the answers.

    The code differs on every run, so prepared input does not arm movement.
    """
    for question in CONDITIONS:
        if not await _yes(ask, question):
            raise BenchStopped("condition_not_met")
    expected = f"{CONFIRMATION_PHRASE} {secrets.randbelow(9000) + 1000}"
    typed = await ask(f'Type "{expected}" to allow short movements for five minutes: ')
    if typed.strip() != expected:
        raise BenchStopped("phrase_not_typed")
    return SupervisedLiveMode(operator_present=True, hardware_secured=True, stop_ready=True,
                              phrase=CONFIRMATION_PHRASE, valid_seconds=300)


class Bench:
    def __init__(self, driver: LegoBoostDriver, ask: Ask) -> None:
        self._driver = driver
        self._adapter = PhysicalAdapter(driver)
        self._ask = ask
        self.steps: list[dict[str, Any]] = []

    async def run(self) -> None:
        for name, operation, direction, signs in MOVES:
            await self._move(name, operation, direction, signs)
        await self._stop_test()

    async def _read(self, quantity: str) -> float:
        observation = await self._driver.observe(quantity)
        if observation.status is not Availability.AVAILABLE:
            raise BenchStopped(f"{quantity}_{observation.reason}")
        return observation.value

    async def _counters(self) -> tuple[float, float]:
        return await self._read("left_rotation"), await self._read("right_rotation")

    async def _ready(self, what: str) -> None:
        answer = await self._ask(f"\nNext: {what}. Press Enter to run it, or type q to finish: ")
        if answer.strip():
            raise BenchStopped("ended_by_operator")
        # Checked after Enter, right before moving: the robot may have been set upright meanwhile.
        if await self._read("pitch") not in ON_BACK:
            raise BenchStopped("robot_is_not_on_its_back")

    def _request(self, operation: str, direction: str, duration_ms: int) -> ActionRequest:
        now = datetime.now(timezone.utc)
        return ActionRequest(
            str(uuid.uuid4()), "bench-operator", "motor-bench", self._driver.identity.device_id, MOBILITY,
            operation, now, now + timedelta(seconds=5),
            {"direction": direction, "speed_percent": SPEED_PERCENT, "duration_ms": duration_ms})

    async def _settled(self) -> tuple[tuple[float, float], bool]:
        """Counters after moving, and whether they have stopped changing."""
        await asyncio.sleep(0.3)
        first = await self._counters()
        await asyncio.sleep(0.3)
        last = await self._counters()
        return last, all(abs(a - b) <= STILL_WITHIN_DEGREES for a, b in zip(first, last))

    def _record(self, name: str, result: ActionResult) -> dict[str, Any]:
        """Keep the step before anything else can fail."""
        step = {"step": name, "result": result.status.value, "reason": result.reason, "passed": False}
        self.steps.append(step)
        return step

    async def _measure(self, step: dict[str, Any], before: tuple[float, float]) -> tuple[float, ...]:
        after, still = await self._settled()
        turned = tuple(b - a for a, b in zip(before, after))
        step.update(turned_degrees=list(turned), still_afterwards=still)
        return turned

    async def _finish(self, step: dict[str, Any], passed: bool, question: str) -> None:
        if not step["still_afterwards"]:
            await self._adapter.stop()
            raise BenchStopped("still_moving_after_the_end")
        step["operator_saw_it"] = await _yes(self._ask, question)
        step["passed"] = passed and step["operator_saw_it"]
        if not step["passed"]:
            raise BenchStopped("step_did_not_pass")

    async def _move(self, name: str, operation: str, direction: str, signs: tuple[int, int]) -> None:
        await self._ready(f"{name}, {SPEED_PERCENT} percent for {DURATION_MS / 1000} seconds")
        before = await self._counters()
        result = await self._adapter.execute(self._request(operation, direction, DURATION_MS))
        step = self._record(name, result)
        turned = await self._measure(step, before)
        as_expected = all(t * sign >= MIN_TURN_DEGREES for t, sign in zip(turned, signs))
        # On its back, seen from its head, a track driving forward has its upper side moving away.
        left, right = ("away from" if sign > 0 else "toward" for sign in signs)
        await self._finish(step, result.status is Status.COMPLETED and as_expected,
                           f"Stand at its head, looking toward its feet. Did the upper side of the track on your left "
                           f"move {left} you, and on your right {right} you, then both stop?")

    async def _stop_test(self) -> None:
        await self._ready(f"a {STOP_TEST_DURATION_MS / 1000} second forward run that is stopped early")
        before = await self._counters()
        loop = asyncio.get_running_loop()
        self._driver.motion_started.clear()  # Still set by the previous step.
        moving = asyncio.create_task(self._adapter.execute(
            self._request("drive", "forward", STOP_TEST_DURATION_MS)))
        started = asyncio.create_task(self._driver.motion_started.wait())
        try:
            await asyncio.wait({moving, started}, return_when=asyncio.FIRST_COMPLETED)
            if not self._driver.motion_started.is_set():
                raise BenchStopped((await moving).reason or "did_not_start")
            await asyncio.sleep(STOP_AFTER_SECONDS)
            asked = loop.time()
            await self._adapter.stop()
            sent = loop.time()
            result = await moving
        finally:
            started.cancel()
            if not moving.done():
                moving.cancel()  # The adapter brakes before this ends.
                await asyncio.gather(moving, return_exceptions=True)
        step = self._record("stop early", result)
        step["stop_messages_accepted_after_ms"] = round((sent - asked) * 1000)
        turned = await self._measure(step, before)
        # Full-length travel, judged from the shorter forward run at the same speed.
        full = [t * STOP_TEST_DURATION_MS / DURATION_MS for t in self.steps[0]["turned_degrees"]]
        step["share_of_full_travel"] = [round(t / f, 2) for t, f in zip(turned, full)]
        stopped_early = (all(share < 0.8 for share in step["share_of_full_travel"])
                         and all(abs(t) > STILL_WITHIN_DEGREES for t in turned))
        await self._finish(step, result.status is Status.STOPPED and stopped_early, "Did both tracks stop early?")


async def run_bench(find_link: Callable[[], Awaitable[HubLink]], ask: Ask, **driver_options: Any) -> dict[str, Any]:
    # Questions first: an idle hub can switch itself off while they are answered.
    live = await supervise(ask)
    link = await find_link()
    driver = LegoBoostDriver("lego-boost-1", link, live=live, mounting=BUILDS["vernie"], **driver_options)
    bench = Bench(driver, ask)
    reason = None
    await driver.connect()
    try:
        await bench.run()
    except BenchStopped as stopped:
        reason = str(stopped)
    except DriverError as error:
        reason = error.reason
    except Exception as error:
        reason = type(error).__name__
    finally:
        # Ends the permission to move, and brakes if anything was ever sent.
        try:
            await driver.disconnect()
        except Exception as error:
            problem = error.reason if isinstance(error, DriverError) else type(error).__name__
            reason = f"{reason}_then_{problem}" if reason else problem
    return {"status": "pass" if reason is None else "ended_early", "reason": reason, "test": "V-03",
            "assumed_build": "vernie", "firmware": driver.firmware, "speed_percent": SPEED_PERCENT,
            "steps": bench.steps}


async def _main(args: argparse.Namespace) -> dict[str, Any]:
    from bleak import BleakClient, BleakScanner

    async def find_link() -> HubLink:
        print("Looking for the hub. Press its green button now if the light is off.")
        hub = await find_hub(8, BleakScanner, args.address)
        return BleakHubLink(hub.device, BleakClient)
    return await run_bench(find_link, ask_in_terminal)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m poly_robotics.motor_bench",
                                     description="Supervised motor test. This moves real motors.")
    parser.add_argument("--address", help="Explicit BLE address or device UUID from scan")
    args = parser.parse_args(argv)
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        print("Motor test not run: a person must run it in a terminal, without pipes or redirection.",
              file=sys.stderr)
        return 1
    try:
        report = asyncio.run(_main(args))
    except (ProbeError, BenchStopped) as error:
        print(f"Motor test not run: {error}", file=sys.stderr)
        return 1
    except DriverError as error:
        print(f"Motor test failed: {error.reason}. If anything is moving, press the green button.", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("Canceled. If anything is moving, press the green button.", file=sys.stderr)
        return 130
    except Exception as error:
        print(f"Motor test failed: {type(error).__name__}. If anything is moving, press the green button.",
              file=sys.stderr)
        return 1
    print(json.dumps(report, indent=2))
    if report["status"] != "pass":
        print("The test ended early. If anything is moving, press the green button.", file=sys.stderr)
    return 0 if report["status"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
