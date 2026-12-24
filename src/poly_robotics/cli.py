"""Read-only local CLI. No motor, firmware, cloud, or vault operations."""

import argparse
import asyncio
import json
import math
import sys

from .ble import ProbeError, discover, inspect, resembles_move_hub, select_candidate


def positive_duration(value: str) -> float:
    try:
        seconds = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("enter a number from 1 to 60") from exc
    if not math.isfinite(seconds) or not 1 <= seconds <= 60:
        raise argparse.ArgumentTypeError("enter a number from 1 to 60")
    return seconds


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Poly robotics BLE diagnostics")
    sub = parser.add_subparsers(dest="command", required=True)
    scan = sub.add_parser("scan", help="List likely LEGO Powered Up hubs")
    probe = sub.add_parser("probe", help="Connect, inspect and disconnect; no writes")
    for command in (scan, probe):
        command.add_argument("--scan-seconds", type=positive_duration, default=10)
    probe.add_argument("--address", help="Explicit BLE address or device UUID from scan")
    probe.add_argument("--connect-timeout", type=positive_duration, default=20)
    return parser


async def run(args: argparse.Namespace, scanner, client_factory) -> dict:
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


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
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
