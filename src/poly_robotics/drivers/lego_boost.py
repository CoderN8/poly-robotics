"""LEGO BOOST Move Hub driver. Reads telemetry; moves only in supervised live mode.

Every message to the hub passes through _GuardedLink, which sends only recognized
messages and refuses motor messages unless a person armed supervised live mode.
"""

import asyncio
import struct
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol

from . import lwp
from .orientation import Orientation, Vector
from ..contract import (
    Availability, AvailabilityStatement, Clock, Connection, DeviceIdentity, DriverError, DriverKind, Effect,
    Limits, Motion, MotionLimits, MotionReport, Observation, Status,
)
from ..mobility import QUANTITIES

CONFIRMATION_PHRASE = "I AM WATCHING THE ROBOT"
# Each brake message has its own limit, so one that hangs cannot use up the time of the others.
# All three together must stay below the adapter's stop limit of 2 seconds.
BRAKE_SECONDS = 0.6
# How long a brake message waits its turn behind another message before it is sent anyway.
BRAKE_QUEUE_SECONDS = 0.2
# How long a stop waits for a movement message that is still on its way, to brake again behind it.
LATE_MOTION_SECONDS = 1.0


class HubLink(Protocol):
    """A connected message channel to one hub, chosen by a person. Tests use a fake."""

    async def open(self, on_message: Callable[[bytes], None], on_lost: Callable[[], None]) -> None: ...

    async def send(self, message: bytes) -> None: ...

    async def close(self) -> None: ...


class SupervisedLiveMode:
    """Short-lived permission from the person beside the robot. Never created by default."""

    def __init__(self, *, operator_present: bool, hardware_secured: bool, stop_ready: bool,
                 phrase: str, clock: Clock | None = None, valid_seconds: int = 120) -> None:
        if not (operator_present is True and hardware_secured is True and stop_ready is True):
            raise ValueError("every supervision condition must be confirmed")
        if phrase != CONFIRMATION_PHRASE:
            raise ValueError("the confirmation phrase does not match")
        if not 0 < valid_seconds <= 300:
            raise ValueError("supervision lasts at most 300 seconds")
        self._clock = clock or Clock()
        self._until: datetime | None = self._clock.now() + timedelta(seconds=valid_seconds)
        # Also counted without the computer's clock, which can be set back.
        self._deadline = time.monotonic() + valid_seconds

    def allows_motion(self) -> bool:
        return (self._until is not None and self._clock.now() < self._until
                and time.monotonic() < self._deadline)

    def end(self) -> None:
        self._until = None


@dataclass(frozen=True)
class Mounting:
    """How the motors and sensor are mounted. An assumption by the operator; nothing detects it."""

    left_port: str = "A"
    forward_sign: int = 1
    orientation: Orientation | None = None  # None until measured with the mounting check.

    def __post_init__(self) -> None:
        if self.left_port not in ("A", "B") or self.forward_sign not in (1, -1):
            raise ValueError("left_port is A or B and forward_sign is 1 or -1")


# Measured on one assembled robot of each build. Check again after rebuilding. The left port
# comes from rolling one track by hand; no turn on the ground has confirmed it yet.
BUILDS = {
    "vernie": Mounting(left_port="A", forward_sign=1, orientation=Orientation(up="-y", forward="+z", left="-x")),
}


class _GuardedLink:
    """The only way to the hub. One message at a time, in order."""

    def __init__(self, link: HubLink, live: SupervisedLiveMode | None) -> None:
        self.__link = link
        self._live = live
        self._order = asyncio.Lock()
        self._motion: asyncio.Task | None = None

    @property
    def motion_on_its_way(self) -> asyncio.Task | None:
        """The movement message whose write has not finished. The hub may still act on it."""
        return self._motion if self._motion is not None and not self._motion.done() else None

    async def open(self, on_message, on_lost) -> None:
        await self.__link.open(on_message, on_lost)

    async def close(self) -> None:
        try:
            await self.__link.close()
        finally:
            if self._motion is not None:
                self._motion.cancel()

    async def brake(self, message: bytes) -> None:
        """Send a brake message, even if an earlier message is stuck and never finishes."""
        if lwp.classify(message) is not lwp.Write.STOP:
            raise DriverError("message_not_allowed")
        if self._live is None:
            raise DriverError("supervised_live_mode_not_armed")
        try:
            async with asyncio.timeout(BRAKE_QUEUE_SECONDS):
                await self._order.acquire()
        except TimeoutError:
            await self.__link.send(message)
            return
        try:
            await self.__link.send(message)
        finally:
            self._order.release()

    async def send(self, message: bytes, still_wanted: Callable[[], bool] = lambda: True) -> None:
        async with self._order:
            # Checked here, after waiting, so nothing can change between the check and the write.
            kind = lwp.classify(message)
            if kind is lwp.Write.FORBIDDEN:
                raise DriverError("message_not_allowed")
            if kind is not lwp.Write.TELEMETRY and self._live is None:
                raise DriverError("supervised_live_mode_not_armed")
            if kind is lwp.Write.MOTION and not self._live.allows_motion():
                raise DriverError("supervised_live_mode_ended")
            if kind is lwp.Write.MOTION and self.motion_on_its_way is not None:
                raise DriverError("earlier_motion_unfinished")
            if not still_wanted():
                raise DriverError("stopped_before_start")
            if kind is not lwp.Write.MOTION:
                await self.__link.send(message)
                return
            # Giving up on this write does not recall it, so it stays known until it really ends.
            self._motion = asyncio.create_task(self.__link.send(message))
            self._motion.add_done_callback(lambda task: task.cancelled() or task.exception())
            await asyncio.shield(self._motion)


_VISION_NOTE = "Uncalibrated steps, nominally about an inch each. Depends on surface and light."
_SPEC: dict[str, tuple[str, str, Limits]] = {
    "distance_ahead": ("vision sensor", "sensor steps", Limits(0, 10, 1, note=_VISION_NOTE)),
    "surface_color": ("vision sensor", "color class", Limits(note="Class chosen by the sensor; light dependent.")),
    "pitch": ("built-in tilt sensor", "degrees", Limits(-180, 180, 1, note="From gravity; positive leans forward. Wrong while accelerating.")),
    "roll": ("built-in tilt sensor", "degrees", Limits(-180, 180, 1, note="From gravity; positive leans to its right. Wrong while accelerating.")),
    "left_rotation": ("built-in motor counter", "degrees", Limits(note="Zero point is arbitrary. Not a distance.")),
    "right_rotation": ("built-in motor counter", "degrees", Limits(note="Zero point is arbitrary. Not a distance.")),
    "battery_level": ("hub battery property", "percent", Limits(0, 100, 1, note="The hub's own estimate.")),
    "battery_voltage": ("built-in voltage sensor", "volts", Limits(0, 9.6, note="Nominal scaling, not calibrated.")),
}
_COLORS = {0: "black", 1: "pink", 2: "purple", 3: "blue", 4: "light blue", 5: "cyan", 6: "green",
           7: "yellow", 8: "orange", 9: "red", 10: "white", 255: "none"}


class LegoBoostDriver:
    motion_limits = MotionLimits(lwp.LIVE_MAX_SPEED, lwp.LIVE_MAX_DURATION_MS)

    def __init__(self, device_id: str, link: HubLink, *, live: SupervisedLiveMode | None = None,
                 mounting: Mounting = Mounting(), clock: Clock | None = None,
                 reply_seconds: float = 2.0, settle_seconds: float = 1.0) -> None:
        self.identity = DeviceIdentity(device_id, "LEGO BOOST Move Hub (as stated by the operator)", DriverKind.LIVE)
        self.firmware: str | None = None
        self._live = live
        self._link = _GuardedLink(link, live)
        self._mounting = mounting
        self._clock = clock or Clock()
        self._reply_seconds = reply_seconds
        self._settle_seconds = settle_seconds
        self._connection = Connection.DISCONNECTED
        self._reading = asyncio.Lock()
        self._stops = 0
        self._motion_sent = False
        self._late_brake: asyncio.Task | None = None
        self._late_motion: asyncio.Task | None = None  # The movement it brakes behind.
        # Set once the current movement has been cleared to be sent to the hub.
        self.motion_started = asyncio.Event()
        self._forget()

    def _forget(self) -> None:
        """Drop everything learned from a connection, so nothing stale survives it."""
        self._attached: dict[int, lwp.Attached] = {}
        self._modes: dict[int, int] = {}
        self._waiting: list[tuple[Callable[[lwp.Incoming], bool], asyncio.Future]] = []

    @property
    def connection(self) -> Connection:
        return self._connection

    async def connect(self) -> None:
        if self._connection is Connection.CONNECTED:
            raise DriverError("already_connected")
        self._forget()
        self.firmware = None
        await self._link.open(self._on_message, self._on_lost)
        self._connection = Connection.CONNECTED
        try:
            # The hub announces what is attached by itself, shortly after connecting.
            await asyncio.sleep(self._settle_seconds)
            try:
                reply = await self._ask(lwp.request_property(lwp.PROPERTY_FIRMWARE),
                                        _is_property(lwp.PROPERTY_FIRMWARE))
                self.firmware = lwp.firmware_version(reply.payload)
            except DriverError:
                self.firmware = None
        except BaseException:
            await self.disconnect()
            raise

    async def disconnect(self) -> None:
        if self._live is not None:
            self._live.end()  # Braking is still possible after this.
        try:
            if self._motion_sent and self._connection is Connection.CONNECTED:
                await self.stop()  # Limits its own time.
        finally:
            self._release("device_not_connected")
            self._forget()
            if self._connection is Connection.CONNECTED:
                self._connection = Connection.DISCONNECTED
            await self._link.close()

    def _on_lost(self) -> None:
        if self._connection is not Connection.CONNECTED:
            return
        self._connection = Connection.LOST
        if self._live is not None:
            self._live.end()  # After a lost link a person must arm it again.
        self._release("link_lost")
        self._forget()

    def _release(self, reason: str) -> None:
        for _, future in self._waiting:
            if not future.done():
                future.set_exception(DriverError(reason))

    def _on_message(self, message: bytes) -> None:
        for item in lwp.parse(bytes(message)):
            if isinstance(item, lwp.Attached):
                self._modes.pop(item.port, None)
                if item.io_type is None:
                    self._attached.pop(item.port, None)
                else:
                    self._attached[item.port] = item
            for wanted, future in list(self._waiting):
                if not future.done() and wanted(item):
                    future.set_result(item)

    async def _ask(self, message: bytes, wanted: Callable[[lwp.Incoming], bool], seconds: float | None = None,
                   still_wanted: Callable[[], bool] = lambda: True):
        """Send one message and wait for its answer or an error about that command."""
        command = message[2]
        future = asyncio.get_running_loop().create_future()
        entry = (lambda item: wanted(item) or _is_error(item, command), future)
        self._waiting.append(entry)
        try:
            async with asyncio.timeout(seconds or self._reply_seconds):
                await self._link.send(message, still_wanted)
                item = await future
        except TimeoutError:
            raise DriverError("no_reply") from None
        finally:
            if entry in self._waiting:
                self._waiting.remove(entry)
            if future.done() and not future.cancelled():
                future.exception()  # Mark as seen if the send itself failed.
        if isinstance(item, lwp.CommandError):
            raise DriverError("device_rejected")
        return item

    def _vision_port(self) -> int | None:
        return next((p for p in (lwp.PORT_C, lwp.PORT_D)
                     if p in self._attached and self._attached[p].io_type == lwp.IO_VISION), None)

    def _port_for(self, quantity: str) -> int | None:
        left = lwp.PORT_A if self._mounting.left_port == "A" else lwp.PORT_B
        right = lwp.PORT_B if left == lwp.PORT_A else lwp.PORT_A
        port, io_type = {
            "distance_ahead": (self._vision_port(), lwp.IO_VISION),
            "surface_color": (self._vision_port(), lwp.IO_VISION),
            "pitch": (lwp.PORT_TILT, lwp.IO_TILT),
            "roll": (lwp.PORT_TILT, lwp.IO_TILT),
            "left_rotation": (left, lwp.IO_INTERNAL_MOTOR),
            "right_rotation": (right, lwp.IO_INTERNAL_MOTOR),
            "battery_voltage": (lwp.PORT_VOLTAGE, lwp.IO_VOLTAGE),
        }[quantity]
        attached = self._attached.get(port) if port is not None else None
        return port if attached is not None and attached.io_type == io_type else None

    def attached_parts(self) -> list[dict[str, str]]:
        """What the hub says is plugged in. It cannot say what a part is mounted on."""
        names = {lwp.IO_VISION: "vision sensor", lwp.IO_EXTERNAL_MOTOR: "external motor",
                 lwp.IO_INTERNAL_MOTOR: "built-in motor", lwp.IO_TILT: "tilt sensor",
                 lwp.IO_VOLTAGE: "voltage sensor"}
        return [{"port": f"0x{p:02x}", "part": names.get(a.io_type, f"not used here (type 0x{a.io_type:02x})")}
                for p, a in sorted(self._attached.items())]

    def mobility(self) -> AvailabilityStatement:
        def no(reason: str) -> AvailabilityStatement:
            return AvailabilityStatement(Availability.UNAVAILABLE, self._clock.now(), reason)

        if self._connection is not Connection.CONNECTED:
            return no("device_not_connected")
        if self._live is None:
            return no("supervised_live_mode_not_armed")
        if not self._live.allows_motion():
            return no("supervised_live_mode_ended")
        pair = self._attached.get(lwp.PORT_AB)
        if (self._port_for("left_rotation") is None or self._port_for("right_rotation") is None
                or pair is None or pair.pair != (lwp.PORT_A, lwp.PORT_B)):
            return no("drive_motors_not_reported")
        return AvailabilityStatement(Availability.AVAILABLE, self._clock.now())

    def sensing(self) -> dict[str, AvailabilityStatement]:
        now = self._clock.now()
        if self._connection is not Connection.CONNECTED:
            return {q: AvailabilityStatement(Availability.UNAVAILABLE, now, "device_not_connected")
                    for q in QUANTITIES}

        def state(quantity: str) -> AvailabilityStatement:
            if quantity != "battery_level" and self._port_for(quantity) is None:
                return AvailabilityStatement(Availability.UNAVAILABLE, now, "not_attached")
            if quantity in ("pitch", "roll") and self._mounting.orientation is None:
                return AvailabilityStatement(Availability.UNAVAILABLE, now, "mounting_not_measured")
            return AvailabilityStatement(Availability.AVAILABLE, now)

        return {q: state(q) for q in QUANTITIES}

    async def acceleration(self) -> Vector:
        """Raw gravity reading on the hub's own x, y and z. Used to find out how it is mounted."""
        async with self._reading:
            if self._port_for("pitch") is None:
                raise DriverError("not_attached")
            return _vector(await self._sample(lwp.PORT_TILT, lwp.MODE_TILT_ACCELERATION))

    async def observe(self, quantity: str) -> Observation:
        source, unit, limits = _SPEC[quantity]
        statement = self.sensing()[quantity]
        value, reason, status = None, statement.reason, statement.status
        if status is Availability.AVAILABLE:
            try:
                async with self._reading:
                    value = await self._read(quantity)
            except DriverError as error:
                reason = error.reason
            if value is None:
                status = Availability.UNKNOWN
                reason = reason or "implausible_reading"
        return Observation(quantity, source, self.identity.device_id, DriverKind.LIVE, status,
                           self._clock.now(), value, unit if value is not None else None,
                           limits=limits, reason=reason)

    async def _read(self, quantity: str) -> float | str | None:
        if quantity == "battery_level":
            reply = await self._ask(lwp.request_property(lwp.PROPERTY_BATTERY), _is_property(lwp.PROPERTY_BATTERY))
            return reply.payload[0] if len(reply.payload) == 1 and reply.payload[0] <= 100 else None
        port = self._port_for(quantity)
        if port is None:
            raise DriverError("not_attached")
        if quantity in ("pitch", "roll"):
            gravity = _vector(await self._sample(port, lwp.MODE_TILT_ACCELERATION))
            orientation = self._mounting.orientation
            return orientation.pitch(gravity) if quantity == "pitch" else orientation.roll(gravity)
        mode = {"distance_ahead": lwp.MODE_VISION_DISTANCE, "surface_color": lwp.MODE_VISION_COLOR,
                "battery_voltage": lwp.MODE_VOLTAGE}.get(quantity, lwp.MODE_MOTOR_ANGLE)
        return _decode(quantity, await self._sample(port, mode))

    async def _sample(self, port: int, mode: int) -> bytes:
        if self._modes.get(port) != mode:
            await self._ask(lwp.select_mode(port, mode),
                            lambda i: isinstance(i, lwp.ModeSet) and (i.port, i.mode) == (port, mode))
            self._modes[port] = mode
        reply = await self._ask(lwp.request_value(port), lambda i: isinstance(i, lwp.Value) and i.port == port)
        return reply.payload

    async def move(self, motion: Motion, may_start: Callable[[], bool] = lambda: True) -> MotionReport:
        stops = self._stops
        too_late = sent = False
        self.motion_started.clear()
        before = [await self.observe(q) for q in ("left_rotation", "right_rotation")]
        sign = self._mounting.forward_sign * motion.speed_percent
        left, right = motion.left * sign, motion.right * sign
        speeds = (left, right) if self._mounting.left_port == "A" else (right, left)
        message = lwp.timed_drive(motion.duration_ms, *speeds)

        def go() -> bool:
            # Called right before the write: the readings above and other messages take time.
            nonlocal too_late, sent
            if self._stops != stops:
                return False
            if not may_start():
                too_late = True
                return False
            sent = self._motion_sent = True
            self.motion_started.set()
            return True

        try:
            feedback = await self._ask(
                message,
                lambda i: isinstance(i, lwp.Feedback) and i.port == lwp.PORT_AB and (i.finished or i.discarded),
                motion.duration_ms / 1000 + self._reply_seconds, go)
        except DriverError as error:
            if too_late:
                return MotionReport(Status.REFUSED, Effect.NONE, "not_current", tuple(before))
            if error.reason == "stopped_before_start":
                return MotionReport(Status.STOPPED, Effect.NONE, error.reason, tuple(before))
            if not sent:
                return MotionReport(Status.REFUSED, Effect.NONE, error.reason, tuple(before))
            raise  # It may be moving: the adapter stops it and reports the outcome as unknown.
        after = [await self.observe(q) for q in ("left_rotation", "right_rotation")]
        seen = (*before, *after)
        if self._stops != stops or feedback.discarded:
            return MotionReport(Status.STOPPED, Effect.PHYSICAL, "stopped", seen)
        # Finished means the hub says so. Only a person can confirm what the robot did.
        return MotionReport(Status.COMPLETED, Effect.PHYSICAL, None, seen)

    async def stop(self) -> None:
        """Brake now, and again behind a movement message that is still on its way.

        Raises DriverError unless both are done. The hub's own timer is the second line.
        """
        self._stops += 1
        motion = self._link.motion_on_its_way
        if motion is not None and motion is not self._late_motion:
            # Its own task, so it still brakes if whoever asked for the stop gives up waiting.
            self._late_motion = motion
            self._late_brake = asyncio.create_task(self._brake_after(motion))
        problem = await self._send_brakes()
        if motion is not None:
            done, _ = await asyncio.wait({self._late_brake}, timeout=LATE_MOTION_SECONDS)
            # The brakes behind the movement are the ones that count.
            problem = self._late_brake.result() if done else DriverError("stop_not_confirmed")
        if isinstance(problem, DriverError):
            raise problem
        if problem is not None:
            raise DriverError("stop_not_sent") from None

    async def _brake_after(self, motion: asyncio.Task) -> Exception | None:
        await asyncio.wait({motion})
        return await self._send_brakes()

    async def _send_brakes(self) -> Exception | None:
        """Send every brake message, even if one fails or hangs. Returns the last problem."""
        problem: Exception | None = None
        for message in lwp.brake_messages():
            try:
                async with asyncio.timeout(BRAKE_SECONDS):
                    await self._link.brake(message)
            except TimeoutError:
                problem = DriverError("stop_not_confirmed")
            except Exception as error:
                problem = error
        return problem


def _is_property(prop: int) -> Callable[[lwp.Incoming], bool]:
    return lambda item: isinstance(item, lwp.Property) and item.prop == prop


def _is_error(item: lwp.Incoming, command: int) -> bool:
    return isinstance(item, lwp.CommandError) and item.command == command and item.code != 0x01


def _vector(payload: bytes) -> Vector:
    if len(payload) != 3:
        raise DriverError("implausible_reading")
    return struct.unpack("<bbb", payload)


def _decode(quantity: str, payload: bytes) -> float | str | None:
    """Turn raw bytes into a value, or None if the size or range is not credible."""
    if quantity in ("left_rotation", "right_rotation"):
        return struct.unpack("<i", payload)[0] if len(payload) == 4 else None
    if quantity == "battery_voltage":
        # Nominal full scale of the hub's voltage converter, as used by other open LEGO libraries.
        return round(struct.unpack("<H", payload)[0] * 9.6 / 3893, 2) if len(payload) == 2 else None
    if len(payload) != 1:
        return None
    if quantity == "surface_color":
        return _COLORS.get(payload[0])
    return payload[0] if payload[0] <= 10 else None
