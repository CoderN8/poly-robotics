"""Device-neutral types shared by every driver, the adapter and the connector.

Nothing here names a vendor. A capability statement says what a device can do now;
it is never permission to do it.
"""

import asyncio
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from enum import StrEnum
from typing import Any, Protocol


class Clock:
    """Real time. Tests replace it with a manual clock."""

    def now(self) -> datetime:
        return datetime.now(timezone.utc)

    async def wait(self, event: asyncio.Event, seconds: float) -> bool:
        """Wait for the event or the time limit. True if the event came first."""
        try:
            await asyncio.wait_for(event.wait(), seconds)
            return True
        except TimeoutError:
            return False


class DriverKind(StrEnum):
    SIMULATED = "simulated"
    LIVE = "live"


class Connection(StrEnum):
    DISCONNECTED = "disconnected"
    CONNECTED = "connected"
    LOST = "lost"


class Availability(StrEnum):
    AVAILABLE = "available"
    UNAVAILABLE = "unavailable"
    UNKNOWN = "unknown"


class Status(StrEnum):
    COMPLETED = "completed"
    STOPPED = "stopped"
    REFUSED = "refused"
    FAILED = "failed"
    OUTCOME_UNKNOWN = "outcome_unknown"


class Effect(StrEnum):
    """What the action did to the world, as far as the driver can tell."""

    NONE = "none"
    SIMULATED = "simulated"
    PHYSICAL = "physical"
    UNKNOWN = "unknown"


# Bluetooth addresses (Windows/Linux) and device UUIDs (macOS) are private.
_PRIVATE_ID = re.compile(
    r"(?:[0-9a-f]{2}[:_-]?){5}[0-9a-f]{2}|[0-9a-f]{8}(?:-?[0-9a-f]{4}){3}-?[0-9a-f]{12}", re.I
)


@dataclass(frozen=True)
class DeviceIdentity:
    """A locally chosen label, not proof of which hardware is attached."""

    device_id: str
    model: str
    kind: DriverKind

    def __post_init__(self) -> None:
        if not self.device_id or len(self.device_id) > 128:
            raise ValueError("device_id must have 1 to 128 characters")
        if _PRIVATE_ID.search(self.device_id):
            raise ValueError("device_id must be a chosen label, not a Bluetooth identifier")


@dataclass(frozen=True)
class CapabilityRef:
    id: str
    version: str


@dataclass(frozen=True)
class AvailabilityStatement:
    status: Availability
    observed_at: datetime
    reason: str | None = None


@dataclass(frozen=True)
class CapabilityStatement:
    """A device's claim about one capability version. It authorizes nothing."""

    capability: CapabilityRef
    operations: tuple[str, ...]
    availability: AvailabilityStatement


@dataclass(frozen=True)
class Limits:
    """Limits of a reading. measured is False until checked on real hardware."""

    minimum: float | None = None
    maximum: float | None = None
    resolution: float | None = None
    measured: bool = False
    note: str = ""


@dataclass(frozen=True)
class Observation:
    """One reading. value is None unless status is available."""

    quantity: str
    source: str
    device_id: str
    kind: DriverKind
    status: Availability
    observed_at: datetime
    value: float | str | None = None
    unit: str | None = None
    max_age_seconds: float = 2.0
    limits: Limits = field(default_factory=Limits)
    reason: str | None = None

    def is_fresh(self, now: datetime) -> bool:
        age = now - self.observed_at
        return (
            self.status is Availability.AVAILABLE
            and timedelta(0) <= age <= timedelta(seconds=self.max_age_seconds)
        )


@dataclass(frozen=True)
class ActionRequest:
    """A bounded request. Actor, consumer, device and capability are separate references."""

    request_id: str
    actor_id: str
    consumer_id: str
    device_id: str
    capability: CapabilityRef
    operation: str
    issued_at: datetime
    expires_at: datetime
    parameters: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ActionResult:
    request_id: str
    status: Status
    effect: Effect
    finished_at: datetime
    device_id: str
    kind: DriverKind
    reason: str | None = None
    observations: tuple[Observation, ...] = ()
    # True when this repeats the recorded result of a request that already ran.
    replayed: bool = False
    # Filled by the status operation only.
    connection: Connection | None = None
    capabilities: tuple[CapabilityStatement, ...] = ()


@dataclass(frozen=True)
class Motion:
    """A validated movement: signs of the left and right side, one speed, one duration."""

    left: int
    right: int
    speed_percent: int
    duration_ms: int


@dataclass(frozen=True)
class MotionReport:
    status: Status
    effect: Effect
    reason: str | None = None
    observations: tuple[Observation, ...] = ()


@dataclass(frozen=True)
class MotionLimits:
    max_speed_percent: int
    max_duration_ms: int


class DriverError(RuntimeError):
    """A driver could not do what was asked. reason is a short code, safe to share."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class Driver(Protocol):
    """What a replaceable device implements. No vendor type crosses this line."""

    identity: DeviceIdentity
    motion_limits: MotionLimits

    @property
    def connection(self) -> Connection: ...

    async def connect(self) -> None: ...

    async def disconnect(self) -> None: ...

    def mobility(self) -> AvailabilityStatement:
        """Whether movement is possible now, and why not."""

    def sensing(self) -> Mapping[str, AvailabilityStatement]:
        """Availability of each quantity in the vocabulary."""

    async def observe(self, quantity: str) -> Observation: ...

    async def move(self, motion: Motion, may_start: Callable[[], bool] = lambda: True) -> MotionReport:
        """Run one time-limited movement. A stop() issued meanwhile must end or prevent it.

        Ask may_start last, with nothing awaited between it and starting. If it says no,
        do not move and report the movement refused as not_current.
        """

    async def stop(self) -> None:
        """Stop all movement. Raises DriverError if the stop could not be sent."""
