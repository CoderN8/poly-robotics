"""Keeps CCP's view of one simulated robot true: what it can do now, and nothing more."""

import asyncio

from ..adapter import PhysicalAdapter
from ..contract import Availability, CapabilityRef, Clock, Driver
from ..drivers.simulated import SIMULATED_DRIVERS
from .client import ConnectorClient, ConnectorError


class SimulatedDeviceConnector:
    """Declares a simulated robot's available capabilities. Refuses every other driver.

    The protocol carries declarations only when a session opens, so a change opens a
    new session, which replaces the old one. CCP cannot send this client a command.
    """

    def __init__(self, driver: Driver, client: ConnectorClient, clock: Clock | None = None) -> None:
        if type(driver) not in SIMULATED_DRIVERS:
            raise ConnectorError("only_simulated_robots_are_allowed")
        self.adapter = PhysicalAdapter(driver, clock)
        self._client = client
        self._declared: frozenset[CapabilityRef] | None = None

    def available(self) -> frozenset[CapabilityRef]:
        return frozenset(s.capability for s in self.adapter.capabilities()
                         if s.availability.status is Availability.AVAILABLE)

    async def sync(self) -> bool:
        """Tell CCP if anything changed, else keep the session alive. True if it was told anew."""
        now = self.available()
        if self._client.has_session and now == self._declared:
            try:
                await asyncio.to_thread(self._client.heartbeat)
                return False
            except ConnectorError as error:
                if error.code != "session_invalid":
                    raise
        self._declared = None
        await asyncio.to_thread(self._client.open_session, sorted(now, key=lambda c: c.id))
        self._declared = now
        return True

    async def close(self) -> None:
        self._declared = None
        await asyncio.to_thread(self._client.close_session)
