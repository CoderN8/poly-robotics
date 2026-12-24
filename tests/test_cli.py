import asyncio
import unittest
from argparse import ArgumentTypeError
from types import SimpleNamespace

from poly_robotics.cli import build_parser, positive_duration, run
from poly_robotics.ble import LEGO_SERVICE


class CliTests(unittest.TestCase):
    def test_duration_validation(self):
        self.assertEqual(positive_duration("10"), 10)
        for invalid in ("0", "-1", "nan", "inf", "61", "abc"):
            with self.subTest(invalid=invalid), self.assertRaises(ArgumentTypeError):
                positive_duration(invalid)

    def test_scan_excludes_unrelated_devices_and_does_not_connect(self):
        class Scanner:
            @staticmethod
            async def discover(**kwargs):
                def adv(name, addr, services):
                    return (SimpleNamespace(name=name, address=addr),
                            SimpleNamespace(local_name=name, service_uuids=services, rssi=-50))
                return {
                    "A": adv("LEGO Move Hub", "A", [LEGO_SERVICE]),
                    "B": adv("unrelated", "B", []),
                }
        def no_connect(*args, **kwargs):
            raise AssertionError("scan must not connect")
        result = asyncio.run(run(build_parser().parse_args(["scan"]), Scanner, no_connect))
        self.assertEqual([item["address"] for item in result["candidates"]], ["A"])


if __name__ == "__main__":
    unittest.main()
