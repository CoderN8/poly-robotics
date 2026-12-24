"""The few LEGO Wireless Protocol 3 messages this project uses, and the write filter.

Written from the public protocol description:
https://lego.github.io/lego-ble-wireless-protocol-docs/
"""

import struct
from dataclasses import dataclass
from enum import StrEnum

LEGO_CHARACTERISTIC = "00001624-1212-efde-1623-785feabcd123"

PORT_A, PORT_B, PORT_C, PORT_D = 0x00, 0x01, 0x02, 0x03
PORT_AB, PORT_TILT, PORT_VOLTAGE = 0x10, 0x3A, 0x3C

IO_VOLTAGE, IO_VISION, IO_EXTERNAL_MOTOR, IO_INTERNAL_MOTOR, IO_TILT = 0x14, 0x25, 0x26, 0x27, 0x28

PROPERTY_FIRMWARE, PROPERTY_BATTERY = 0x03, 0x06

MODE_MOTOR_ANGLE = 0x02
MODE_TILT_ACCELERATION = 0x04
MODE_VOLTAGE = 0x00
MODE_VISION_COLOR, MODE_VISION_DISTANCE = 0x00, 0x01

# Port and mode pairs that may be selected for reading. None drives an output.
_READABLE = {
    (PORT_A, MODE_MOTOR_ANGLE), (PORT_B, MODE_MOTOR_ANGLE),
    (PORT_TILT, MODE_TILT_ACCELERATION), (PORT_VOLTAGE, MODE_VOLTAGE),
    (PORT_C, MODE_VISION_COLOR), (PORT_C, MODE_VISION_DISTANCE),
    (PORT_D, MODE_VISION_COLOR), (PORT_D, MODE_VISION_DISTANCE),
}

_BRAKE = 127
_NOW_WITH_FEEDBACK = 0x11
_POWER_CAP = 50

# Hard ceilings for real hardware, below the vocabulary's own bounds.
LIVE_MAX_SPEED, LIVE_MAX_DURATION_MS = 20, 1000


class Write(StrEnum):
    """What a message would do if sent. Everything not recognized is forbidden."""

    TELEMETRY = "telemetry"
    MOTION = "motion"
    STOP = "stop"
    FORBIDDEN = "forbidden"


def _message(*body: int) -> bytes:
    return bytes((len(body) + 2, 0, *body))


def request_property(prop: int) -> bytes:
    return _message(0x01, prop, 0x05)


def select_mode(port: int, mode: int) -> bytes:
    """Choose what a port reports, with automatic updates off: readings are asked for one by one."""
    return _message(0x41, port, mode, 1, 0, 0, 0, 0)


def request_value(port: int) -> bytes:
    return _message(0x21, port, 0x00)


def timed_drive(duration_ms: int, speed_a: int, speed_b: int) -> bytes:
    """Run both drive motors for a time the hub itself counts, then brake."""
    return _message(0x81, PORT_AB, _NOW_WITH_FEEDBACK, 0x0A,
                    *struct.pack("<HbbBBB", duration_ms, speed_a, speed_b, _POWER_CAP, _BRAKE, 0))


def brake_messages() -> tuple[bytes, ...]:
    """Brake the pair, then each motor, in case the hub ignores one form."""
    return (
        _message(0x81, PORT_AB, _NOW_WITH_FEEDBACK, 0x02, _BRAKE, _BRAKE),
        _message(0x81, PORT_A, _NOW_WITH_FEEDBACK, 0x51, 0x00, _BRAKE),
        _message(0x81, PORT_B, _NOW_WITH_FEEDBACK, 0x51, 0x00, _BRAKE),
    )


_STOPS = frozenset(brake_messages())
_PROPERTY_REQUESTS = frozenset(request_property(p) for p in (PROPERTY_FIRMWARE, PROPERTY_BATTERY))
_MODE_SELECTIONS = frozenset(select_mode(port, mode) for port, mode in _READABLE)
_VALUE_REQUESTS = frozenset(request_value(port) for port, _ in _READABLE)


def classify(message: bytes) -> Write:
    """Compare a message with the exact ones allowed. There is no general motor write."""
    if message in _PROPERTY_REQUESTS or message in _MODE_SELECTIONS or message in _VALUE_REQUESTS:
        return Write.TELEMETRY
    if message in _STOPS:
        return Write.STOP
    if len(message) == 13 and message[2] == 0x81:
        duration, speed_a, speed_b = struct.unpack_from("<Hbb", message, 6)
        if (
            message == timed_drive(duration, speed_a, speed_b)
            and 0 < duration <= LIVE_MAX_DURATION_MS
            and 0 < abs(speed_a) <= LIVE_MAX_SPEED
            and abs(speed_a) == abs(speed_b)
        ):
            return Write.MOTION
    return Write.FORBIDDEN


@dataclass(frozen=True)
class Attached:
    port: int
    io_type: int | None  # None when detached
    pair: tuple[int, int] | None = None


@dataclass(frozen=True)
class Property:
    prop: int
    payload: bytes


@dataclass(frozen=True)
class ModeSet:
    port: int
    mode: int


@dataclass(frozen=True)
class Value:
    port: int
    payload: bytes


@dataclass(frozen=True)
class Feedback:
    port: int
    flags: int

    @property
    def discarded(self) -> bool:
        return bool(self.flags & 0x04)

    @property
    def finished(self) -> bool:
        return bool(self.flags & 0x02) and not self.flags & 0x01


@dataclass(frozen=True)
class CommandError:
    command: int
    code: int  # 0x01 is an acknowledgement, not an error


Incoming = Attached | Property | ModeSet | Value | Feedback | CommandError


def parse(message: bytes) -> tuple[Incoming, ...]:
    """Decode one message from the hub. Anything malformed or unknown yields nothing."""
    if len(message) < 4 or message[0] != len(message) or message[1] != 0:
        return ()
    kind, body = message[2], bytes(message[3:])
    if kind == 0x01 and len(body) > 2 and body[1] == 0x06:
        return (Property(body[0], body[2:]),)
    if kind == 0x04 and len(body) >= 2:
        port, event = body[0], body[1]
        if event == 0 and len(body) == 2:
            return (Attached(port, None),)
        if event == 1 and len(body) == 12:
            return (Attached(port, body[2] | body[3] << 8),)
        if event == 2 and len(body) == 6:
            return (Attached(port, body[2] | body[3] << 8, (body[4], body[5])),)
    if kind == 0x05 and len(body) == 2:
        return (CommandError(body[0], body[1]),)
    if kind == 0x45 and len(body) > 1:
        return (Value(body[0], body[1:]),)
    if kind == 0x47 and len(body) == 7:
        return (ModeSet(body[0], body[1]),)
    if kind == 0x82 and len(body) % 2 == 0:
        return tuple(Feedback(body[i], body[i + 1]) for i in range(0, len(body), 2))
    return ()


def firmware_version(payload: bytes) -> str | None:
    if len(payload) != 4:
        return None
    build, fix, top = payload[1] << 8 | payload[0], payload[2], payload[3]
    return f"{top >> 4 & 7}.{top & 15}.{fix:02x}.{build:04x}"
