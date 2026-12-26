"""A guided check of how the hub and tracks are mounted. A person moves the robot; it never does."""

import asyncio
import statistics
from collections.abc import Awaitable, Callable
from typing import Any

from .contract import Availability, DriverError
from .drivers.lego_boost import HubLink, LegoBoostDriver
from .drivers.orientation import MountingError, Vector, derive

Ask = Callable[[str], Awaitable[None]]
MIN_TURN_DEGREES = 15


async def ask_in_terminal(text: str) -> None:
    await asyncio.to_thread(input, text)


async def _pose(driver: LegoBoostDriver) -> Vector:
    samples = [await driver.acceleration() for _ in range(5)]
    return tuple(round(statistics.median(axis)) for axis in zip(*samples))


async def _counters(driver: LegoBoostDriver) -> tuple[float, float]:
    readings = [await driver.observe(q) for q in ("left_rotation", "right_rotation")]
    for reading in readings:
        if reading.status is not Availability.AVAILABLE:
            raise DriverError(reading.reason or "no_reading")
    return readings[0].value, readings[1].value


async def check_mounting(link: HubLink, ask: Ask = ask_in_terminal, **driver_options: Any) -> dict[str, Any]:
    driver = LegoBoostDriver("lego-boost-1", link, live=None, **driver_options)
    await driver.connect()
    try:
        await ask("\nStay behind the robot, facing the same way as it, so that its left is your left.\n"
                  "1/5  Stand the robot upright and still on a flat surface. Press Enter: ")
        rest = await _pose(driver)
        await ask("2/5  Lean it FORWARD (face toward the floor) about 30 degrees and hold. Press Enter: ")
        forward = await _pose(driver)
        await ask("3/5  Lean it to ITS OWN LEFT about 30 degrees and hold. Press Enter: ")
        left = await _pose(driver)
        start = await _counters(driver)
        await ask("4/5  Turn its LEFT track by hand in the driving-forward direction, then press Enter\n"
                  "     (do not force it; just press Enter if it resists): ")
        after_left = await _counters(driver)
        await ask("5/5  Now the same with its RIGHT track, then press Enter: ")
        after_right = await _counters(driver)
    finally:
        await driver.disconnect()

    report: dict[str, Any] = {
        "status": "complete",
        "test": "V-02",
        "gravity": {"rest": rest, "leaning_forward": forward, "leaning_left": left},
        "track_change_degrees": {
            "left_track_turned": {"left": after_left[0] - start[0], "right": after_left[1] - start[1]},
            "right_track_turned": {"left": after_right[0] - after_left[0], "right": after_right[1] - after_left[1]},
        },
    }
    turns = report["track_change_degrees"]
    report["tracks"] = {
        side: _track(turns[f"{side}_track_turned"][side], turns[f"{side}_track_turned"][other])
        for side, other in (("left", "right"), ("right", "left"))
    }
    try:
        orientation = derive(rest, forward, left)
    except MountingError as error:
        report |= {"status": "unclear", "reason": str(error)}
    else:
        report["orientation"] = {"up": orientation.up, "forward": orientation.forward, "left": orientation.left}
        report["lean_degrees"] = {
            name: {"pitch": orientation.pitch(pose), "roll": orientation.roll(pose)}
            for name, pose in (("rest", rest), ("leaning_forward", forward), ("leaning_left", left))
        }
    return report


def _track(own: float, other: float) -> str:
    if max(abs(own), abs(other)) < MIN_TURN_DEGREES:
        return "did_not_turn"
    if abs(other) >= abs(own):
        return "other_counter_moved"
    return "forward_counts_up" if own > 0 else "forward_counts_down"
