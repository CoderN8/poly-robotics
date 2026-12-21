"""Discovery and non-actuating inspection of LEGO Powered Up BLE hubs."""

from dataclasses import dataclass
from typing import Any

# LEGO Wireless Protocol, section 3: LEGO-specific GATT service.
LEGO_SERVICE = "00001623-1212-efde-1623-785feabcd123"


class ProbeError(RuntimeError):
    """A hub could not be safely identified or inspected."""


@dataclass(frozen=True)
class Candidate:
    name: str
    address: str
    rssi: int | None
    advertised_lego_service: bool
    device: Any

    def summary(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "address": self.address,
            "rssi_dbm": self.rssi,
            "advertised_lego_service": self.advertised_lego_service,
        }


def identify(device: Any, advertisement: Any) -> Candidate:
    name = advertisement.local_name or device.name or ""
    service_uuids = advertisement.service_uuids or []
    is_lego = LEGO_SERVICE in {str(uuid).lower() for uuid in service_uuids}
    return Candidate(name, device.address, advertisement.rssi, is_lego, device)


def resembles_move_hub(candidate: Candidate) -> bool:
    # The service is shared by Powered Up devices, so it is a candidate,
    # not proof of the exact model. The operator must verify the hub.
    name = candidate.name.casefold()
    return (
        candidate.advertised_lego_service
        or "move hub" in name
        or "lego boost" in name
        or name == "boost"
    )


async def discover(scan_seconds: float, scanner: Any) -> list[Candidate]:
    discovered = await scanner.discover(
        timeout=scan_seconds, return_adv=True
    )
    return [identify(device, adv) for device, adv in discovered.values()]


def select_candidate(
    devices: list[Candidate], address: str | None = None
) -> Candidate:
    if address is not None:
        matches = [d for d in devices if d.address.casefold() == address.casefold()]
    else:
        matches = [d for d in devices if resembles_move_hub(d)]

    if not matches:
        raise ProbeError(
            "No matching hub found. Check its power, Bluetooth, "
            "and competing phone/tablet sessions; then scan again."
        )
    if len(matches) != 1:
        raise ProbeError(
            "Multiple possible hubs found. Run scan, identify the intended "
            "hub, and repeat probe with --address."
        )
    return matches[0]


async def inspect(candidate: Candidate, client_factory: Any, timeout: float) -> dict:
    """Establish and close a BLE connection; never write a GATT characteristic."""
    async with client_factory(candidate.device, timeout=timeout) as client:
        if not client.is_connected:
            raise ProbeError("The hub did not establish a BLE connection.")

        services = list(client.services)
        service_ids = sorted(str(service.uuid).lower() for service in services)
        lego = next((service for service in services
                     if str(service.uuid).lower() == LEGO_SERVICE), None)
        if lego is None:
            raise ProbeError("The connected device does not expose the LEGO GATT service.")

        characteristics = [
            {"uuid": str(char.uuid).lower(), "properties": sorted(char.properties)}
            for char in lego.characteristics
        ]

    if client.is_connected:
        raise ProbeError("The BLE connection did not close cleanly.")

    return {
        "status": "pass",
        "test": "V-01",
        "device_name": candidate.name,
        "connected": True,
        "disconnected": True,
        "lego_service_present": True,
        "services": service_ids,
        "lego_characteristics": characteristics,
        "characteristic_writes": 0,
        "note": "This confirms BLE/GATT connectivity, not exact hub identity, sensor availability, or movement.",
    }
