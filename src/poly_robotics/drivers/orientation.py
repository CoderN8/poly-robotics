"""How a hub sits in the robot, and how far the robot leans, from gravity readings.

At rest an accelerometer reads about one g along the direction that points up.
"""

import math
from dataclasses import dataclass

Vector = tuple[int, int, int]
_AXES = "xyz"
# Weaker readings than this (nominally half a g) mean the robot is falling or the data is wrong.
MIN_MAGNITUDE = 32


class MountingError(ValueError):
    """The poses do not show clearly how the hub is mounted."""


def _along(vector: Vector, axis: str) -> int:
    return vector[_AXES.index(axis[1])] * (1 if axis[0] == "+" else -1)


@dataclass(frozen=True)
class Orientation:
    """Which hub axis points up, forward and to the robot's own left, such as "-y"."""

    up: str
    forward: str
    left: str

    def __post_init__(self) -> None:
        axes = (self.up, self.forward, self.left)
        if any(len(a) != 2 or a[0] not in "+-" or a[1] not in _AXES for a in axes) or len({a[1] for a in axes}) != 3:
            raise ValueError("up, forward and left must be three different signed axes")

    def pitch(self, gravity: Vector) -> int | None:
        """Degrees leaning forward (positive) or back. None if it cannot be told."""
        return _angle(-_along(gravity, self.forward), _along(gravity, self.up))

    def roll(self, gravity: Vector) -> int | None:
        """Degrees leaning to its own right (positive) or left. None if it cannot be told."""
        return _angle(_along(gravity, self.left), _along(gravity, self.up))


def _angle(sideways: int, up: int) -> int | None:
    # Leaning far over on the other axis leaves too little here to measure.
    return round(math.degrees(math.atan2(sideways, up))) if math.hypot(sideways, up) >= MIN_MAGNITUDE else None


def derive(rest: Vector, leaning_forward: Vector, leaning_left: Vector) -> Orientation:
    """Work out the mounting from three held poses. Raises MountingError rather than guess."""
    size = math.hypot(*rest)
    if size < MIN_MAGNITUDE:
        raise MountingError("reading_too_weak")
    up = max(range(3), key=lambda i: abs(rest[i]))
    if abs(rest[up]) < 0.85 * size:
        raise MountingError("hub_not_square_or_robot_not_level")

    def lowered(pose: Vector, reason: str) -> str:
        """The axis that went down when leaning toward it."""
        change = {i: pose[i] - rest[i] for i in range(3) if i != up}
        most, other = sorted(change, key=lambda i: abs(change[i]), reverse=True)
        if abs(change[most]) < 0.15 * size or abs(change[most]) < 2 * abs(change[other]):
            raise MountingError(reason)
        return ("-" if change[most] > 0 else "+") + _AXES[most]

    forward = lowered(leaning_forward, "forward_lean_not_clear")
    left = lowered(leaning_left, "left_lean_not_clear")
    if forward[1] == left[1]:
        raise MountingError("both_leans_on_one_axis")
    return Orientation(("+" if rest[up] > 0 else "-") + _AXES[up], forward, left)
