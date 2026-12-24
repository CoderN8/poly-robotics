"""The write filter: what may be sent to a hub, checked against bytes from the public protocol."""

import unittest

from poly_robotics.drivers import lwp
from poly_robotics.drivers.lwp import Write, classify


class FilterTests(unittest.TestCase):
    def test_reading_messages_are_telemetry(self):
        for text in ("0500010305", "0500010605", "0a004102010100000000", "0500210200"):
            with self.subTest(text=text):
                self.assertIs(classify(bytes.fromhex(text)), Write.TELEMETRY)

    def test_every_output_command_byte_is_never_telemetry(self):
        # 0x81 is the only message type that drives an output. Try all ports and subcommands.
        for port in range(256):
            for sub in range(256):
                for tail in (b"", b"\x64", b"\x00\x64", b"\xe8\x03\x64\x64\x64\x7f\x03"):
                    body = bytes((0x81, port, 0x11, sub)) + tail
                    message = bytes((len(body) + 2, 0)) + body
                    self.assertIsNot(classify(message), Write.TELEMETRY)

    def test_only_exact_known_messages_of_other_types_pass(self):
        allowed = lwp._PROPERTY_REQUESTS | lwp._MODE_SELECTIONS | lwp._VALUE_REQUESTS
        for good in allowed:
            for index in range(len(good)):
                for value in range(256):
                    changed = good[:index] + bytes((value,)) + good[index + 1:]
                    if changed not in allowed:
                        self.assertIsNot(classify(changed), Write.TELEMETRY)

    def test_firmware_shutdown_and_malformed_messages_are_forbidden(self):
        for text in ("", "04000201", "04000202", "0900100000000000 00", "0500010105", "0600010141 41"):
            with self.subTest(text=text):
                self.assertIs(classify(bytes.fromhex(text)), Write.FORBIDDEN)

    def test_motion_is_bounded(self):
        self.assertIs(classify(lwp.timed_drive(1000, 20, -20)), Write.MOTION)
        for duration, a, b in ((1001, 20, 20), (0, 20, 20), (500, 21, 21), (500, 20, 10), (500, 0, 0)):
            with self.subTest(duration=duration, a=a, b=b):
                self.assertIs(classify(lwp.timed_drive(duration, a, b)), Write.FORBIDDEN)

    def test_parse_ignores_malformed(self):
        for text in ("", "05", "ff0045 0001", "05004500", "0501450001"):
            self.assertEqual(lwp.parse(bytes.fromhex(text)), ())


if __name__ == "__main__":
    unittest.main()
