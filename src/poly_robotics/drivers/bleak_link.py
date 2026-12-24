"""The real Bluetooth channel to one LEGO hub. Carries messages and decides nothing.

Only the driver's guarded link may send through it: it filters what is sent.
"""

from collections.abc import Callable
from typing import Any

from ..contract import DriverError
from .lwp import LEGO_CHARACTERISTIC


class BleakHubLink:
    """A HubLink over Bleak, for a hub that a person or an exact match selected."""

    def __init__(self, device: Any, client_factory: Any, timeout: float = 20) -> None:
        self._device = device
        self._client_factory = client_factory
        self._timeout = timeout
        self._client: Any = None

    async def open(self, on_message: Callable[[bytes], None], on_lost: Callable[[], None]) -> None:
        if self._client is not None:
            raise DriverError("already_connected")
        client = self._client_factory(
            self._device, disconnected_callback=lambda _: on_lost(), timeout=self._timeout)
        self._client = client
        connected = False
        try:
            await client.connect()
            connected = True
            # Subscribing makes the hub announce its attached parts.
            await client.start_notify(LEGO_CHARACTERISTIC, lambda _, data: on_message(bytes(data)))
            if not client.is_connected:
                raise DriverError("link_lost")
        except BaseException as error:
            dropped = connected and not client.is_connected
            await self.close()
            if dropped and isinstance(error, Exception):
                raise DriverError("hub_closed_connection") from error
            raise

    async def send(self, message: bytes) -> None:
        if self._client is None or not self._client.is_connected:
            raise DriverError("device_not_connected")
        await self._client.write_gatt_char(LEGO_CHARACTERISTIC, message, response=True)

    async def close(self) -> None:
        client, self._client = self._client, None
        if client is not None:
            await client.disconnect()
