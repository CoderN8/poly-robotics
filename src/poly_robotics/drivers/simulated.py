"""Two simulated bases that share an interface and little else. No hardware is reachable."""

import asyncio
from collections.abc import Callable, Mapping

from ..contract import (
    Availability, AvailabilityStatement, Clock, Connection, DeviceIdentity, DriverError, DriverKind, Effect,
    Limits, Motion, MotionLimits, MotionReport, Observation, Status,
)
from ..mobility import QUANTITIES


class _SimulatedBase:
    """Connection, timing and fault injection common to simulated bases."""

    motion_limits = MotionLimits(30, 2000)
    model = ""
    # quantity -> (source, unit, limits)
    sensors: Mapping[str, tuple[str, str, Limits]] = {}

    def __init__(self, device_id: str, clock: Clock | None = None) -> None:
        self.identity = DeviceIdentity(device_id, self.model, DriverKind.SIMULATED)
        self._clock = clock or Clock()
        self._connection = Connection.DISCONNECTED
        self._interrupt = asyncio.Event()
        self.detached: set[str] = set()
        self.motions_started = 0
        self.stops = 0

    @property
    def connection(self) -> Connection:
        return self._connection

    async def connect(self) -> None:
        self._connection = Connection.CONNECTED

    async def disconnect(self) -> None:
        self._interrupt.set()
        self._connection = Connection.DISCONNECTED

    def lose_link(self) -> None:
        """Fault injection: the link drops without warning."""
        self._connection = Connection.LOST
        self._interrupt.set()

    def mobility(self) -> AvailabilityStatement:
        if self._connection is not Connection.CONNECTED:
            return AvailabilityStatement(Availability.UNAVAILABLE, self._clock.now(), "device_not_connected")
        return AvailabilityStatement(Availability.AVAILABLE, self._clock.now())

    def sensing(self) -> dict[str, AvailabilityStatement]:
        now = self._clock.now()
        if self._connection is not Connection.CONNECTED:
            return {q: AvailabilityStatement(Availability.UNAVAILABLE, now, "device_not_connected")
                    for q in QUANTITIES}
        return {
            q: AvailabilityStatement(Availability.AVAILABLE, now)
            if q in self.sensors and q not in self.detached
            else AvailabilityStatement(Availability.UNAVAILABLE, now, "not_attached")
            for q in QUANTITIES
        }

    async def observe(self, quantity: str) -> Observation:
        statement = self.sensing()[quantity]
        if statement.status is not Availability.AVAILABLE:
            return Observation(quantity, "none", self.identity.device_id, DriverKind.SIMULATED,
                               statement.status, statement.observed_at, reason=statement.reason)
        source, unit, limits = self.sensors[quantity]
        return Observation(quantity, source, self.identity.device_id, DriverKind.SIMULATED,
                           Availability.AVAILABLE, self._clock.now(), self._value(quantity), unit, limits=limits)

    async def move(self, motion: Motion, may_start: Callable[[], bool] = lambda: True) -> MotionReport:
        if self._connection is not Connection.CONNECTED:
            raise DriverError("device_not_connected")
        if not may_start():
            return MotionReport(Status.REFUSED, Effect.NONE, "not_current")
        self._interrupt = asyncio.Event()
        self.motions_started += 1
        started = self._clock.now()
        interrupted = await self._clock.wait(self._interrupt, motion.duration_ms / 1000)
        self._advance(motion, (self._clock.now() - started).total_seconds())
        if self._connection is not Connection.CONNECTED:
            return MotionReport(Status.OUTCOME_UNKNOWN, Effect.SIMULATED, "link_lost_during_motion")
        if interrupted:
            return MotionReport(Status.STOPPED, Effect.SIMULATED, "stopped")
        return MotionReport(Status.COMPLETED, Effect.SIMULATED)

    async def stop(self) -> None:
        self.stops += 1
        self._interrupt.set()

    def _value(self, quantity: str) -> float | str:
        raise NotImplementedError

    def _advance(self, motion: Motion, seconds: float) -> None:
        raise NotImplementedError


class SimulatedDriver(_SimulatedBase):
    """A two-motor base with rotation counters and a coarse forward distance sensor."""

    model = "simulated two-motor base"
    _LIMIT = Limits(note="Synthetic value; says nothing about real hardware.")
    sensors = {
        "distance_ahead": ("simulated range sensor", "sensor steps", Limits(0, 10, 1, note="Synthetic, uncalibrated.")),
        "surface_color": ("simulated range sensor", "color class", _LIMIT),
        "pitch": ("simulated tilt sensor", "degrees", _LIMIT),
        "roll": ("simulated tilt sensor", "degrees", _LIMIT),
        "left_rotation": ("simulated left motor", "degrees", _LIMIT),
        "right_rotation": ("simulated right motor", "degrees", _LIMIT),
        "battery_level": ("simulated battery", "percent", Limits(0, 100, 1, note="Synthetic.")),
        "battery_voltage": ("simulated battery", "volts", _LIMIT),
    }
    # Made-up full speed, only to make the counters move.
    _DEGREES_PER_SECOND = 1000

    def __init__(self, device_id: str = "simulated-base-1", clock: Clock | None = None) -> None:
        super().__init__(device_id, clock)
        self.values: dict[str, float | str] = {
            "distance_ahead": 8, "surface_color": "none", "pitch": 0, "roll": 0,
            "left_rotation": 0, "right_rotation": 0, "battery_level": 80, "battery_voltage": 7.2,
        }

    def _value(self, quantity: str) -> float | str:
        return self.values[quantity]

    def _advance(self, motion: Motion, seconds: float) -> None:
        turned = round(self._DEGREES_PER_SECOND * motion.speed_percent / 100 * seconds)
        self.values["left_rotation"] += motion.left * turned
        self.values["right_rotation"] += motion.right * turned


class SyntheticTrackBase(_SimulatedBase):
    """A different body: slower, position-based, metric range sensor, no rotation counters."""

    model = "synthetic track base"
    motion_limits = MotionLimits(20, 1500)
    sensors = {
        "distance_ahead": ("synthetic time-of-flight sensor", "millimetres", Limits(30, 2000, 1, note="Synthetic.")),
        "battery_level": ("synthetic power board", "percent", Limits(0, 100, 5, note="Synthetic.")),
    }

    def __init__(self, device_id: str = "synthetic-track-1", clock: Clock | None = None) -> None:
        super().__init__(device_id, clock)
        self.travel_mm = 0.0
        self.heading_degrees = 0.0

    def _value(self, quantity: str) -> float | str:
        return 65 if quantity == "battery_level" else max(30, 900 - self.travel_mm)

    def _advance(self, motion: Motion, seconds: float) -> None:
        amount = motion.speed_percent * seconds
        if motion.left == motion.right:
            self.travel_mm += motion.left * amount * 2
        else:
            self.heading_degrees += motion.left * amount


# The connector accepts exactly these classes. Subclasses and look-alikes are refused.
SIMULATED_DRIVERS: tuple[type, ...] = (SimulatedDriver, SyntheticTrackBase)
