"""Read a connected hub's parts and sensors. Never arms supervised live mode, so it cannot move."""

import asyncio
from typing import Any

from .ble import Candidate, ProbeError, discover, select_candidate
from .contract import Clock, Observation
from .drivers.bleak_link import BleakHubLink
from .drivers.lego_boost import BUILDS, HubLink, LegoBoostDriver, Mounting
from .mobility import QUANTITIES

SCAN_ATTEMPTS = 3


async def find_hub(scan_seconds: float, scanner: Any, address: str | None) -> Candidate:
    """Scan again if nothing matched: a hub that is on can miss one scan. Never guesses between hubs."""
    for attempt in range(1, SCAN_ATTEMPTS + 1):
        candidates = await discover(scan_seconds, scanner)
        try:
            return select_candidate(candidates, address)
        except ProbeError as error:
            if attempt == SCAN_ATTEMPTS or "Multiple" in str(error):
                raise
    raise AssertionError("unreachable")


def _plain(observation: Observation) -> dict[str, Any]:
    result: dict[str, Any] = {
        "status": observation.status.value,
        "observed_at": observation.observed_at.isoformat(timespec="milliseconds"),
        "source": observation.source,
    }
    if observation.value is None:
        result["reason"] = observation.reason
    else:
        result |= {"value": observation.value, "unit": observation.unit, "limits": observation.limits.note}
    return result


async def read_sensors(link: HubLink, samples: int, interval_seconds: float,
                       device_id: str = "lego-boost-1", **driver_options: Any) -> dict[str, Any]:
    driver = LegoBoostDriver(device_id, link, live=None, clock=Clock(), **driver_options)
    await driver.connect()
    try:
        readings = []
        for index in range(samples):
            if index:
                await asyncio.sleep(interval_seconds)
            readings.append({q: _plain(await driver.observe(q)) for q in QUANTITIES})
        report = {
            "status": "complete",
            "test": "V-02",
            "device_id": device_id,
            "firmware": driver.firmware,
            "attached_parts": driver.attached_parts(),
            "mobility": driver.mobility().reason,
            "connection_after_reading": driver.connection.value,
            "samples": readings,
        }
    finally:
        await driver.disconnect()
    return report


async def read_hub(candidate: Candidate, client_factory: Any, timeout: float,
                   samples: int, interval_seconds: float, build: str | None = None) -> dict[str, Any]:
    link = BleakHubLink(candidate.device, client_factory, timeout)
    mounting = BUILDS[build] if build else Mounting()
    return {"assumed_build": build} | await read_sensors(link, samples, interval_seconds, mounting=mounting)
