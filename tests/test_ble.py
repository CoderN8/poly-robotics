import asyncio
import unittest
from types import SimpleNamespace

from poly_robotics.ble import (
    LEGO_SERVICE, ProbeError, discover, identify,
    inspect, resembles_move_hub, select_candidate,
)


def advertised(name, address, service_uuids=None, rssi=-55):
    return (
        SimpleNamespace(name=name, address=address),
        SimpleNamespace(local_name=name, service_uuids=service_uuids or [], rssi=rssi),
    )


class FakeClient:
    """Synthetic test only; exposes no hardware API."""
    def __init__(self, device, timeout, service_uuid=LEGO_SERVICE):
        self.device = device
        self.timeout = timeout
        self.is_connected = False
        self.exited = False
        self.services = [SimpleNamespace(
            uuid=service_uuid,
            characteristics=[SimpleNamespace(uuid="test-characteristic", properties=["notify"])],
        )]

    async def __aenter__(self):
        self.is_connected = True
        return self

    async def __aexit__(self, *args):
        self.is_connected = False
        self.exited = True


class DiscoveryTests(unittest.TestCase):
    def test_name_and_service_matching(self):
        hub = identify(*advertised("LEGO Move Hub", "A"))
        renamed = identify(*advertised("custom name", "B", [LEGO_SERVICE.upper()]))
        unrelated = identify(*advertised("Boost headphones", "C"))
        self.assertTrue(resembles_move_hub(hub))
        self.assertTrue(resembles_move_hub(renamed))
        self.assertFalse(resembles_move_hub(unrelated))

    def test_select_exactly_one_or_explicit_address(self):
        hub = identify(*advertised("LEGO Move Hub", "A"))
        second = identify(*advertised("LEGO Move Hub", "B"))
        self.assertIs(select_candidate([hub]), hub)
        self.assertIs(select_candidate([hub, second], "b"), second)
        with self.assertRaises(ProbeError):
            select_candidate([hub, second])
        with self.assertRaises(ProbeError):
            select_candidate([])
        with self.assertRaises(ProbeError):
            select_candidate([hub], "unknown")

    def test_discovery_uses_advertising_data(self):
        class FakeScanner:
            @staticmethod
            async def discover(**kwargs):
                self.assertEqual(kwargs, {"timeout": 10, "return_adv": True})
                return {"A": advertised("LEGO Move Hub", "A")}
        self.assertEqual(asyncio.run(discover(10, FakeScanner))[0].address, "A")


class ProbeTests(unittest.TestCase):
    def setUp(self):
        self.hub = identify(*advertised("LEGO Move Hub", "A"))
        self.clients = []

    def factory(self, device, timeout):
        client = FakeClient(device, timeout)
        self.clients.append(client)
        return client

    def test_connect_inspect_disconnect(self):
        report = asyncio.run(inspect(self.hub, self.factory, 10))
        self.assertEqual(report["status"], "pass")
        self.assertEqual(report["characteristic_writes"], 0)
        self.assertTrue(self.clients[0].exited)
        self.assertNotIn("address", report)

    def test_disconnect_failure_is_not_reported_as_pass(self):
        class StuckClient(FakeClient):
            async def __aexit__(self, *args):
                self.exited = True
        with self.assertRaisesRegex(ProbeError, "did not close cleanly"):
            asyncio.run(inspect(self.hub, StuckClient, 10))

    def test_missing_service_fails_and_disconnects(self):
        def factory(device, timeout):
            client = FakeClient(device, timeout, "not-lego")
            self.clients.append(client)
            return client
        with self.assertRaises(ProbeError):
            asyncio.run(inspect(self.hub, factory, 10))
        self.assertTrue(self.clients[0].exited)


if __name__ == "__main__":
    unittest.main()
