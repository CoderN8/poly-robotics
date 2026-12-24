"""The semantic vocabulary: a few bounded movements and readings, and nothing else.

There is deliberately no operation for a motor, port, power level or raw message.
"""

from collections.abc import Mapping
from dataclasses import asdict, dataclass
from typing import Any

from .contract import CapabilityRef, Motion

MOBILITY = CapabilityRef("cap-physical-mobility", "0.1.0")
STATUS = CapabilityRef("cap-physical-status", "0.1.0")

# Speed is a share of the device's own maximum: wheel size and gearing are unknown,
# so no distance, angle or metric speed is promised.
MIN_SPEED, MAX_SPEED = 5, 30
MIN_DURATION_MS, MAX_DURATION_MS = 100, 2000

QUANTITIES: dict[str, str] = {
    "distance_ahead": "Reading of a sensor assumed to face forward",
    "surface_color": "Color class seen by the same sensor",
    "pitch": "Tilt around the left-right axis",
    "roll": "Tilt around the front-back axis",
    "left_rotation": "Rotation counter of the left drive motor",
    "right_rotation": "Rotation counter of the right drive motor",
    "battery_level": "Remaining battery as the device reports it",
    "battery_voltage": "Supply voltage",
}


# One capability for each quantity, so a missing sensor is visible and each can be granted by itself.
SENSING: dict[str, CapabilityRef] = {
    quantity: CapabilityRef("cap-physical-sense-" + quantity.replace("_", "-"), "0.1.0") for quantity in QUANTITIES
}
CAPABILITIES: tuple[CapabilityRef, ...] = (MOBILITY, STATUS, *SENSING.values())


class InvalidRequest(ValueError):
    """The operation or its parameters are outside the vocabulary."""


@dataclass(frozen=True)
class IntegerRange:
    minimum: int
    maximum: int
    unit: str


@dataclass(frozen=True)
class Choice:
    values: tuple[str, ...]


@dataclass(frozen=True)
class Operation:
    name: str
    capability: CapabilityRef | None  # None: depends on the quantity, see SENSING.
    parameters: Mapping[str, IntegerRange | Choice]
    effect: str
    reversibility: str


_SPEED = IntegerRange(MIN_SPEED, MAX_SPEED, "percent of device maximum")
_DURATION = IntegerRange(MIN_DURATION_MS, MAX_DURATION_MS, "milliseconds")
_MOVES = (
    "Not reversible. An opposite movement only approximates the old position, "
    "and contact with a person or object cannot be undone."
)

OPERATIONS: dict[str, Operation] = {
    op.name: op
    for op in (
        Operation(
            "drive",
            MOBILITY,
            {"direction": Choice(("forward", "reverse")), "speed_percent": _SPEED, "duration_ms": _DURATION},
            "physical_motion",
            _MOVES,
        ),
        Operation(
            "turn",
            MOBILITY,
            {"direction": Choice(("left", "right")), "speed_percent": _SPEED, "duration_ms": _DURATION},
            "physical_motion",
            _MOVES,
        ),
        Operation("stop", MOBILITY, {}, "ends_motion", "Safe to repeat. Does not resume what it stopped."),
        Operation("status", STATUS, {}, "none", "Nothing to reverse."),
        Operation("read", None, {"quantity": Choice(tuple(QUANTITIES))}, "none", "Nothing to reverse."),
    )
}


def operations_of(capability: CapabilityRef) -> tuple[str, ...]:
    if capability in SENSING.values():
        return ("read",)
    return tuple(op.name for op in OPERATIONS.values() if op.capability == capability)


def check_parameters(operation: str, parameters: Mapping[str, Any]) -> None:
    """Refuse anything missing, extra, mistyped or out of bounds. Never clamps."""
    expected = OPERATIONS[operation].parameters
    if set(parameters) != set(expected):
        raise InvalidRequest("parameters_do_not_match_operation")
    for name, rule in expected.items():
        value = parameters[name]
        if isinstance(rule, Choice):
            if not isinstance(value, str) or value not in rule.values:
                raise InvalidRequest(f"{name}_not_allowed")
        elif type(value) is not int or not rule.minimum <= value <= rule.maximum:
            raise InvalidRequest(f"{name}_out_of_bounds")


def required_capability(operation: str, parameters: Mapping[str, Any]) -> CapabilityRef:
    """The capability a request with checked parameters must name."""
    return OPERATIONS[operation].capability or SENSING[parameters["quantity"]]


def to_motion(operation: str, parameters: Mapping[str, Any]) -> Motion:
    left, right = {
        ("drive", "forward"): (1, 1),
        ("drive", "reverse"): (-1, -1),
        ("turn", "left"): (-1, 1),
        ("turn", "right"): (1, -1),
    }[operation, parameters["direction"]]
    return Motion(left, right, parameters["speed_percent"], parameters["duration_ms"])


def describe() -> dict[str, Any]:
    """The vocabulary as plain data, for people and for the command line."""
    return {
        "operations": [asdict(op) for op in OPERATIONS.values()],
        "quantities": {q: {"meaning": text, "capability": asdict(SENSING[q])} for q, text in QUANTITIES.items()},
    }
