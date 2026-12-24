"""Shows CCP noticing simulated robots and their parts come and go. No hardware is involved."""

from pathlib import Path
from typing import Any

from ..drivers.simulated import SimulatedDriver, SyntheticTrackBase
from ..mobility import CAPABILITIES, MOBILITY
from .client import Channel, ConnectorClient, ConnectorError, Credential, load_credential
from .device import SimulatedDeviceConnector

# Only these answers mean CCP denied permission. Any other error proves nothing.
PERMISSION_DENIALS = frozenset({"outside_session_scope", "authorization_not_established"})

ROBOT, TRACK, OBSERVER = "poly-sim-robot", "poly-sim-track", "poly-observer"


def registrations() -> list[str]:
    """What the vault owner passes to the CCP host with --register, one for each client."""
    ids = ";".join(c.id for c in CAPABILITIES)
    device = "kind=device,actor=External System,principal=local-owner"
    return [
        f"id={ROBOT},{device},declarable={ids}",
        f"id={TRACK},{device},declarable={ids}",
        f"id={OBSERVER},kind=application,actor=External System,principal=local-owner,"
        f"operations=capability.discover,discoverable={ids}",
    ]


def load_credentials(folder: Path) -> dict[str, Credential]:
    return {name: load_credential(folder / f"{name}.credential.json") for name in (ROBOT, TRACK, OBSERVER)}


async def run_demo(channel: Channel, credentials: dict[str, Credential]) -> dict[str, Any]:
    observer = ConnectorClient(channel, credentials[OBSERVER])
    steps: list[dict[str, Any]] = []
    previous: set[str] = set()

    def look(event: str) -> None:
        nonlocal previous
        seen = {c.id.removeprefix("cap-physical-") for c in observer.discover()}
        steps.append({"event": event, "ccp_sees": sorted(seen),
                      "appeared": sorted(seen - previous), "gone": sorted(previous - seen)})
        previous = seen

    robot, track = SimulatedDriver(ROBOT), SyntheticTrackBase(TRACK)
    robot_link = SimulatedDeviceConnector(robot, ConnectorClient(channel, credentials[ROBOT]))
    track_link = SimulatedDeviceConnector(track, ConnectorClient(channel, credentials[TRACK]))
    observer.open_session()
    try:
        look("no robot connected")
        await robot.connect()
        await robot_link.sync()
        look("robot connected")
        robot.detached = {"distance_ahead", "surface_color"}
        await robot_link.sync()
        look("color and distance sensor unplugged")
        robot.detached = set()
        await robot_link.sync()
        look("sensor plugged back in")
        try:
            observer.invoke(MOBILITY, "drive", {"direction": "forward", "speed_percent": 10, "duration_ms": 200},
                            "made-up-grant", "made-up-decision")
            refusal = "NOT REFUSED"
        except ConnectorError as error:
            if error.code not in PERMISSION_DENIALS:
                raise
            refusal = error.code
        robot.lose_link()
        await robot_link.sync()
        look("contact with the robot lost")
        await robot_link.close()
        await track.connect()
        await track_link.sync()
        look("a different body connected instead")
        await track_link.close()
        look("no robot connected")
    finally:
        for link in (robot_link, track_link):
            await _quietly_close(link)
        observer.close_session()
    return {
        "status": "complete" if refusal != "NOT REFUSED" else "failed",
        "test": "V-05 (declaring capabilities only)",
        "synthetic": True,
        "steps": steps,
        "request_to_drive_without_permission": refusal,
        "simulated_movements": robot.motions_started + track.motions_started,
    }


async def _quietly_close(link: SimulatedDeviceConnector) -> None:
    try:
        await link.close()
    except ConnectorError:
        pass  # Already closing; the host ends an idle session by itself.
