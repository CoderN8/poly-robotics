"""Supervised lost-link test (V-04, stage B) for a Vernie lying on its back. This moves real motors.

Run with python -m poly_robotics.lost_link_test, by the person beside the robot. Each run drives
forward for up to a second while the link is lost, without braking first. Whether the hub then
stops by itself is judged from a video: the PC cannot measure anything without the link.
"""

import argparse
import asyncio
import json
import multiprocessing
import sys
from collections.abc import Awaitable, Callable
from contextlib import suppress
from functools import partial
from typing import Any

from .contract import Connection, DriverError
from .drivers.bleak_link import BleakHubLink
from .drivers.lego_boost import BUILDS, HubLink, LegoBoostDriver, SupervisedLiveMode
from .motor_bench import SPEED_PERCENT, STILL_WITHIN_DEGREES, Ask, Bench, BenchStopped, _yes, ask_in_terminal, supervise
from .telemetry import find_hub

FindLink = Callable[[], Awaitable[HubLink]]

RUNS = 3
DURATION_MS = 1000
INTERRUPT_AFTER_SECONDS = 0.3
LONGEST_SECONDS = 1.2
WATCH_SECONDS = 10.0
BUTTON_SECONDS = 15.0
TESTS = {"close": "L1", "kill": "L2", "button": "L3"}
WHAT = {
    "close": "the link is closed without braking",
    "kill": "the program that drives the robot is killed",
    "button": "YOU press the green button as soon as the tracks start",
}


class InterruptedRun(Bench):
    async def drive(self, what: str, interrupt: Callable[[], Awaitable[None]]) -> dict[str, Any]:
        await self._ready(f"start filming the tracks and the hub's light. Then forward, {SPEED_PERCENT} percent "
                          f"for up to {DURATION_MS / 1000} second, while {what}")
        self._driver.motion_started.clear()
        moving = asyncio.create_task(self._adapter.execute(self._request("drive", "forward", DURATION_MS)))
        started = asyncio.create_task(self._driver.motion_started.wait())
        try:
            await asyncio.wait({moving, started}, return_when=asyncio.FIRST_COMPLETED)
            if not self._driver.motion_started.is_set():
                raise BenchStopped((await moving).reason or "did_not_start")
            await interrupt()
            result = await moving
        finally:
            started.cancel()
            if not moving.done():
                moving.cancel()  # The adapter brakes before this ends.
                await asyncio.gather(moving, return_exceptions=True)
        return {"result": result.status.value, "reason": result.reason}


async def _connect(find_link: FindLink, ask: Ask, live: SupervisedLiveMode | None,
                   options: dict[str, Any]) -> tuple[LegoBoostDriver, HubLink]:
    """Connect, and let the operator wake the hub and try again. Without live, motors are blocked."""
    while True:
        try:
            link = await find_link()
            driver = LegoBoostDriver("lego-boost-1", link, live=live, mounting=BUILDS["vernie"], **options)
            await driver.connect()
            return driver, link
        except Exception as error:
            if live is not None and not live.allows_motion():
                raise BenchStopped("supervised_live_mode_ended") from error
            answer = await ask(f"Could not connect to the hub ({type(error).__name__}). If its light is off, press the "
                               "green button. Press Enter to try again, or type q to finish: ")
            if answer.strip():
                raise BenchStopped("not_connected") from error


async def _drive_here(kind: str, find_link: FindLink, live: SupervisedLiveMode, ask: Ask,
                      options: dict[str, Any], on_moving: Callable[[], None] = lambda: None) -> dict[str, Any]:
    driver, link = await _connect(find_link, ask, live, options)
    dropped = False

    async def interrupt() -> None:
        nonlocal dropped
        on_moving()
        if kind == "close":
            await asyncio.sleep(INTERRUPT_AFTER_SECONDS)
            dropped = True
            # Past the driver, which would brake first. Nothing can be sent once this has begun.
            await link.close()

    try:
        outcome = await InterruptedRun(driver, ask).drive(WHAT[kind], interrupt)
        if kind == "button":
            async with asyncio.timeout(BUTTON_SECONDS):
                while driver.connection is Connection.CONNECTED:
                    await asyncio.sleep(0.05)
        return outcome
    except TimeoutError:
        raise BenchStopped("hub_did_not_switch_off") from None
    finally:
        live.end()
        try:
            await driver.disconnect()  # Brakes if the link is still there.
        except DriverError:
            if not dropped:
                raise


def _child(pipe: Any, find_link: FindLink, live: SupervisedLiveMode, options: dict[str, Any]) -> None:
    """The program that gets killed. It asks through its parent, where the person answers."""
    async def ask(text: str) -> str:
        pipe.send(("ask", text))
        while not pipe.poll():
            await asyncio.sleep(0.02)
        return pipe.recv()

    try:
        asyncio.run(_drive_here("kill", find_link, live, ask, options, lambda: pipe.send(("moving", None))))
        reason = "movement_ended_before_the_kill"
    except BenchStopped as stopped:
        reason = str(stopped)
    except DriverError as error:
        reason = error.reason
    except (Exception, KeyboardInterrupt) as error:
        reason = type(error).__name__
    with suppress(OSError):
        pipe.send(("ended", reason))


async def _drive_and_kill(find_link: FindLink, live: SupervisedLiveMode, ask: Ask,
                          options: dict[str, Any]) -> dict[str, Any]:
    context = multiprocessing.get_context("spawn")
    ours, theirs = context.Pipe()
    # The permission the person just gave goes with it, and keeps its original end time.
    child = context.Process(target=_child, args=(theirs, find_link, live, options), daemon=True)
    try:
        child.start()
        theirs.close()
        while True:
            while not ours.poll():
                await asyncio.sleep(0.01)
            event, value = ours.recv()
            if event == "ask":
                ours.send(await ask(value))
            elif event == "moving":
                await asyncio.sleep(INTERRUPT_AFTER_SECONDS)
                if ours.poll():
                    raise BenchStopped(ours.recv()[1])
                child.kill()
                child.join(5)
                if child.is_alive():
                    raise BenchStopped("program_could_not_be_killed")
                return {"result": "outcome_unknown", "reason": "program_killed"}
            else:
                raise BenchStopped(value)
    except (EOFError, OSError):
        raise BenchStopped("driving_program_failed") from None
    finally:
        ours.close()  # Without its parent the child ends, and brakes if it had moved.
        if child.pid is not None:
            child.join(10)
            if child.is_alive():
                child.kill()


async def _watch(find_link: FindLink, ask: Ask, options: dict[str, Any]) -> dict[str, Any]:
    """L4: reconnect with motors blocked and see whether anything moves by itself."""
    driver, _ = await _connect(find_link, ask, None, options)
    try:
        async def counters() -> list[float]:
            values = []
            for quantity in ("left_rotation", "right_rotation"):
                seen = await driver.observe(quantity)
                if seen.value is None:
                    raise BenchStopped(f"{quantity}_{seen.reason}")
                values.append(seen.value)
            return values

        loop = asyncio.get_running_loop()
        first, most, until = await counters(), 0.0, loop.time() + WATCH_SECONDS
        while loop.time() < until:
            await asyncio.sleep(min(0.5, WATCH_SECONDS / 4))
            most = max(most, *(abs(a - b) for a, b in zip(first, await counters())))
        return {"watched_seconds": WATCH_SECONDS, "most_movement_degrees": most,
                "still": most <= STILL_WITHIN_DEGREES}
    finally:
        await driver.disconnect()


async def _judge(kind: str, run: dict[str, Any], ask: Ask) -> str | None:
    """Why the run does not pass, or None."""
    if kind == "button":
        run["light_went_out"] = await _yes(ask, "Did the hub's light go out when you pressed the button?")
        return None if run["light_went_out"] else "hub_did_not_switch_off"
    typed = await ask("From the video: how many seconds from the tracks starting until both were still? "
                      "For example 0.9, or only Enter if you cannot tell: ")
    try:
        seconds = float(typed.strip().replace(",", "."))
    except ValueError:
        return "time_not_measured"
    if not 0 < seconds < 600:
        return "time_not_measured"
    run["seconds_from_video"] = seconds
    if seconds > LONGEST_SECONDS:
        return "tracks_ran_too_long"
    # Windows can report a link as closed while the radio still holds it. The hub's light is the evidence.
    run["light_changed_in_time"] = await _yes(
        ask, "Also from the video: had the hub's light stopped being steadily lit before the tracks stopped, "
             "or at the same moment?")
    return None if run["light_changed_in_time"] else "link_may_have_outlasted_the_movement"


async def _run_once(kind: str, run: dict[str, Any], find_link: FindLink, ask: Ask,
                    options: dict[str, Any]) -> None:
    live = await supervise(ask)  # Asked for every run: a lost link ends the permission.
    if kind == "kill":
        outcome = await _drive_and_kill(find_link, live, ask, options)
    else:
        outcome = await _drive_here(kind, find_link, live, ask, options)
    run.update(outcome)
    run["tracks_stopped"] = await _yes(ask, "Have both tracks stopped? If not, press the green button NOW")
    if not run["tracks_stopped"]:
        raise BenchStopped("tracks_did_not_stop")
    run["after_reconnecting"] = await _watch(find_link, ask, options)
    run["stayed_still"] = await _yes(ask, "Did the tracks stay still from then until now?")
    if not (run["after_reconnecting"]["still"] and run["stayed_still"]):
        raise BenchStopped("moved_after_reconnecting")
    problem = await _judge(kind, run, ask)
    if problem:
        raise BenchStopped(problem)
    run["passed"] = True


async def run_lost_link(kind: str, find_link: FindLink, ask: Ask, **options: Any) -> dict[str, Any]:
    runs: list[dict[str, Any]] = []
    reason = None
    try:
        for number in range(1, RUNS + 1):
            runs.append({"run": number, "passed": False})
            await _run_once(kind, runs[-1], find_link, ask, options)
    except BenchStopped as stopped:
        reason = str(stopped)
    except DriverError as error:
        reason = error.reason
    except Exception as error:
        reason = type(error).__name__
    return {"status": "pass" if reason is None else "ended_early", "reason": reason,
            "test": f"V-04 {TESTS[kind]} and L4", "assumed_build": "vernie", "speed_percent": SPEED_PERCENT,
            "duration_ms": DURATION_MS, "runs": runs}


async def _find_link(address: str) -> HubLink:
    from bleak import BleakClient, BleakScanner

    print("Looking for the hub. Press its green button now if the light is off.", flush=True)
    hub = await find_hub(8, BleakScanner, address)
    return BleakHubLink(hub.device, BleakClient)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m poly_robotics.lost_link_test",
                                     description="Supervised lost-link test. This moves real motors.")
    parser.add_argument("test", choices=TESTS, help="how the link is lost")
    # Required, so that every reconnection reaches the same hub.
    parser.add_argument("--address", required=True, help="BLE address or device UUID from scan")
    args = parser.parse_args(argv)
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        print("Lost-link test not run: a person must run it in a terminal, without pipes or redirection.",
              file=sys.stderr)
        return 1
    try:
        report = asyncio.run(run_lost_link(args.test, partial(_find_link, args.address), ask_in_terminal))
    except KeyboardInterrupt:
        print("Canceled. If anything is moving, press the green button.", file=sys.stderr)
        return 130
    print(json.dumps(report, indent=2))
    if report["status"] == "pass":
        return 0
    print("The test ended early. If anything is moving, press the green button.", file=sys.stderr)
    if report["reason"] in ("tracks_ran_too_long", "tracks_did_not_stop", "moved_after_reconnecting"):
        print("The hub did not stop safely by itself: no floor tests.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
