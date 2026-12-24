"""Local diagnostic CLI. No motor, firmware, cloud, or vault operations."""

import argparse
import asyncio
import json
import math
import sys
from pathlib import Path

from .ble import ProbeError, discover, inspect, resembles_move_hub, select_candidate
from .ccp.client import DEFAULT_URL, ConnectorError, http_channel
from .ccp.demo import load_credentials, registrations, run_demo
from .contract import DriverError
from .drivers.bleak_link import BleakHubLink
from .drivers.lego_boost import BUILDS
from .mounting_check import check_mounting
from .telemetry import find_hub, read_hub


def positive_duration(value: str) -> float:
    try:
        seconds = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("enter a number from 1 to 60") from exc
    if not math.isfinite(seconds) or not 1 <= seconds <= 60:
        raise argparse.ArgumentTypeError("enter a number from 1 to 60")
    return seconds


def sample_count(value: str) -> int:
    if not value.isascii() or not value.isdigit() or not 1 <= int(value) <= 100:
        raise argparse.ArgumentTypeError("enter a whole number from 1 to 100")
    return int(value)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Poly robotics BLE diagnostics")
    sub = parser.add_subparsers(dest="command", required=True)
    scan = sub.add_parser("scan", help="List likely LEGO Powered Up hubs")
    probe = sub.add_parser("probe", help="Connect, inspect and disconnect; no writes")
    sensors = sub.add_parser("sensors", help="List attached parts and read sensors; cannot move motors")
    mounting = sub.add_parser("mounting", help="Guided check of hub and track mounting; you move the robot by hand")
    for command in (scan, probe, sensors, mounting):
        command.add_argument("--scan-seconds", type=positive_duration, default=10)
    for command in (probe, sensors, mounting):
        command.add_argument("--address", help="Explicit BLE address or device UUID from scan")
        command.add_argument("--connect-timeout", type=positive_duration, default=20)
    sensors.add_argument("--build", choices=sorted(BUILDS), help="What the hub is built into; needed for lean")
    sensors.add_argument("--samples", type=sample_count, default=1)
    sensors.add_argument("--interval", type=positive_duration, default=1, help="Seconds between samples")
    demo = sub.add_parser("ccp-demo", help="Show simulated robots to a CCP host in mock mode; no Bluetooth")
    demo.add_argument("--url", default=DEFAULT_URL, help="CCP host on this computer")
    source = demo.add_mutually_exclusive_group(required=True)
    source.add_argument("--credentials", type=Path, help="Folder where the CCP host wrote the client credentials")
    source.add_argument("--show-registrations", action="store_true", help="Print what to pass to the host's --register")
    return parser


async def run(args: argparse.Namespace, scanner, client_factory) -> dict:
    if args.command in ("sensors", "mounting"):
        hub = await find_hub(args.scan_seconds, scanner, args.address)
        if args.command == "mounting":
            return await check_mounting(BleakHubLink(hub.device, client_factory, args.connect_timeout))
        return await read_hub(hub, client_factory, args.connect_timeout, args.samples, args.interval, args.build)

    candidates = await discover(args.scan_seconds, scanner)
    if args.command == "scan":
        return {
            "status": "complete",
            "candidates": [
                c.summary() for c in candidates if resembles_move_hub(c)
            ],
        }

    target = select_candidate(candidates, args.address)
    return await inspect(target, client_factory, args.connect_timeout)


def ccp_demo(args: argparse.Namespace) -> int:
    if args.show_registrations:
        print("\n".join(registrations()))
        return 0
    try:
        result = asyncio.run(run_demo(http_channel(args.url), load_credentials(args.credentials)))
    except ConnectorError as exc:
        print(f"CCP demo failed: {exc.code}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2))
    return 0 if result["status"] == "complete" else 1


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "ccp-demo":
        return ccp_demo(args)
    try:
        from bleak import BleakClient, BleakScanner
    except ImportError:
        print("Install dependencies first: python -m pip install -e .", file=sys.stderr)
        return 2
    try:
        result = asyncio.run(run(args, BleakScanner, BleakClient))
    except ProbeError as exc:
        print(f"Probe failed: {exc}", file=sys.stderr)
        return 1
    except DriverError as exc:
        print(f"Hub operation failed: {exc.reason}", file=sys.stderr)
        if exc.reason == "hub_closed_connection":
            print("The hub accepted the connection, then ended it. Try fresh batteries, and if the "
                  "computer lists the hub as a paired device, remove it: pairing is not needed.",
                  file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("Canceled.", file=sys.stderr)
        return 130
    except Exception as exc:
        # Avoid printing potentially private addresses or system details.
        print(f"Bluetooth operation failed: {type(exc).__name__}. "
              "Check power, radio, permissions and competing connections.",
              file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2))
    return 0
