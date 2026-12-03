#!/usr/bin/env python3
"""Serve an OTA image locally and ask VeSync cloud to trigger upFirmware.

The cloud rejects custom/private URLs. The reliable trick is to send the
official fw.vesync.com URL and redirect the purifier's HTTP traffic to this
machine (see README, NAT/ARP setup). The device then downloads our image.

Required environment:
  VESYNC_USERNAME / VESYNC_PASSWORD  VeSync account (or VESYNC_EMAIL)
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import hashlib
import http.server
import json
import os
from pathlib import Path
import sys
import threading
from typing import Any

from pyvesync import VeSync

DEFAULT_URL = (
    "http://fw.vesync.com/WiFiBTOnboardingNotify_AirPurifier_Core300S_EU/"
    "mainFirmware/v2.0.00/Core300s_EU_ota_v2.0.00.rel.bin"
)


def credentials() -> tuple[str, str]:
    email = os.environ.get("VESYNC_USERNAME") or os.environ.get("VESYNC_EMAIL")
    password = os.environ.get("VESYNC_PASSWORD")
    if not email:
        if not sys.stdin.isatty():
            raise RuntimeError("missing VESYNC_USERNAME")
        email = input("VeSync e-mail: ").strip()
    if not password:
        if not sys.stdin.isatty():
            raise RuntimeError("missing VESYNC_PASSWORD")
        password = getpass.getpass("VeSync password: ")
    return email, password


class OTAHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _serve(self, body: bool) -> None:
        data = self.server.firmware_bytes  # type: ignore[attr-defined]
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if body:
            try:
                self.wfile.write(data)
            except BrokenPipeError:
                pass
        self.server.request_seen.set()  # type: ignore[attr-defined]

    def do_GET(self) -> None:  # noqa: N802
        self._serve(True)

    def do_HEAD(self) -> None:  # noqa: N802
        self._serve(False)

    def log_message(self, fmt: str, *args: Any) -> None:
        sys.stderr.write(
            f"[{self.log_date_time_string()}] {self.client_address[0]} "
            f"{self.command} {self.path} UA={self.headers.get('User-Agent')!r}\n"
        )


class OTAServer(http.server.ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address: tuple[str, int], firmware: bytes):
        super().__init__(address, OTAHandler)
        self.firmware_bytes = firmware
        self.request_seen = threading.Event()


async def trigger(args: argparse.Namespace) -> dict[str, Any]:
    email, password = credentials()
    async with VeSync(
        email, password, country_code=args.country, time_zone="Europe/Paris", redact=True
    ) as manager:
        if not await manager.login():
            raise RuntimeError("VeSync login refused")
        await manager.get_devices()
        devices = list(manager.devices)
        if args.cid:
            devices = [d for d in devices if getattr(d, "cid", None) == args.cid]
        if len(devices) != 1:
            raise RuntimeError(
                f"expected exactly one device, found {len(devices)}; use --cid"
            )
        device = devices[0]
        data = {
            "newVersion": args.version,
            "pluginName": args.plugin,
            "urlV1": args.url,
            "upMode": args.up_mode,
        }
        print(f"[*] Target: {device.device_name} ({device.cid})", flush=True)
        print(f"[*] upFirmware data: {json.dumps(data)}", flush=True)
        response = await device.call_bypassv2_api(
            "upFirmware", data=data, payload_update={"source": "Cloud"}
        )
        print(f"[*] Cloud response: {json.dumps(response, ensure_ascii=False, default=str)}", flush=True)
        return response


async def run(args: argparse.Namespace) -> int:
    firmware_path = args.firmware
    firmware = firmware_path.read_bytes()
    if len(firmware) < 129 or firmware[128] != 0xE9:
        raise RuntimeError("firmware does not look like a VeSync .rel.bin package")
    print(
        f"[*] Firmware: {firmware_path} ({len(firmware)} bytes, "
        f"sha256={hashlib.sha256(firmware).hexdigest()})",
        flush=True,
    )

    server = None
    thread = None
    if not args.no_server:
        server = OTAServer((args.bind, args.http_port), firmware)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.2}, daemon=True)
        thread.start()
        print(
            f"[*] HTTP OTA server on {args.bind}:{args.http_port} "
            f"(redirect device port 80 here)",
            flush=True,
        )

    try:
        await trigger(args)
        if args.no_server:
            return 0
        assert server is not None
        print(f"[*] Waiting up to {args.timeout:.0f}s for the device HTTP GET...", flush=True)
        seen = await asyncio.to_thread(server.request_seen.wait, args.timeout)
        if not seen:
            print("[!] No HTTP request received. Check NAT/ARP/firewall.", file=sys.stderr)
            return 1
        print("[+] Device downloaded the image. Wait for reboot into ESPHome.", flush=True)
        return 0
    finally:
        if server is not None:
            server.shutdown()
            server.server_close()
        if thread is not None:
            thread.join(timeout=2)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--firmware", type=Path, required=True, help="wrapped .rel.bin")
    parser.add_argument("--url", default=DEFAULT_URL, help="official URL announced to the device")
    parser.add_argument("--version", default="2.0.00", help="version in the OTA header")
    parser.add_argument("--plugin", default="mainFw", choices=["mainFw", "mcuFw-C2"])
    parser.add_argument("--up-mode", type=int, default=2)
    parser.add_argument("--country", default="FR")
    parser.add_argument("--cid", default=None, help="device CID if several devices exist")
    parser.add_argument("--bind", default="0.0.0.0")
    parser.add_argument("--http-port", type=int, default=18080)
    parser.add_argument("--timeout", type=float, default=120.0)
    parser.add_argument("--no-server", action="store_true", help="only send the cloud command")
    args = parser.parse_args()
    try:
        return asyncio.run(run(args))
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
