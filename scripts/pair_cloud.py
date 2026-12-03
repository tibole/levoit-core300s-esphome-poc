#!/usr/bin/env python3
"""Pair a Levoit Core 300S EU to the real VeSync cloud over BLE.

This is the cloud-assisted variant: it does not start a fake MQTT broker and
does not flash anything. It sends the Wi-Fi credentials and the cloud broker
settings, waits for CONFIG_NET_SUCCESS, then checks connectStatus.

Required environment:
  VESYNC_USERNAME / VESYNC_PASSWORD  VeSync account (created in Europe)
  WIFI_SSID / WIFI_PASS              2.4 GHz Wi-Fi the purifier should join

Optional environment:
  VESYNC_EMAIL                       alias for VESYNC_USERNAME
"""

from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timezone
import getpass
import json
import os
from pathlib import Path
import sys
import time
from typing import Any

from bleak import BleakClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "vendor"))
import arcsur_levoit_ble as levoit  # noqa: E402

DEFAULT_CONFIG_MODULE = "WiFiBTOnboardingNotify_AirPurifier_Core300S_EU"


def env_or_prompt(name: str, prompt: str, secret: bool = False) -> str:
    value = os.environ.get(name)
    if value:
        return value
    if not sys.stdin.isatty():
        raise RuntimeError(f"missing {name}; set it in the environment")
    return getpass.getpass(prompt) if secret else input(prompt)


def wifi_credentials() -> tuple[str, str]:
    ssid = os.environ.get("WIFI_SSID")
    password = os.environ.get("WIFI_PASS")
    if not ssid:
        if not sys.stdin.isatty():
            raise RuntimeError("missing WIFI_SSID")
        ssid = input("Wi-Fi SSID: ").strip()
    if not password:
        if not sys.stdin.isatty():
            raise RuntimeError("missing WIFI_PASS")
        password = getpass.getpass("Wi-Fi password: ")
    if not ssid or not password:
        raise RuntimeError("Wi-Fi SSID and password are required")
    return ssid, password


def cloud_context(manager: Any, method: str, country: str) -> dict[str, Any]:
    return {
        "traceId": str(int(time.time() * 1000)),
        "method": method,
        "token": manager.token,
        "accountID": str(manager.account_id),
        "timeZone": "Europe/Paris",
        "userCountryCode": country,
        "acceptLanguage": "en",
        "appVersion": "6.0.20",
        "phoneBrand": "Linux",
        "phoneOS": "Android 14",
        "debugMode": False,
    }


async def get_config_key_v1_full(
    auth_ctx: dict[str, Any], cid: str, iv_bytes: bytes, config_module: str
) -> dict[str, Any]:
    """One getConfigKeyV1 call, keeping broker URL/IP fields."""
    manager = auth_ctx["manager"]
    ctx = dict(auth_ctx["context_template"])
    ctx["traceId"] = str(int(time.time() * 1000))
    payload = {
        "context": ctx,
        "data": {
            "configModel": config_module,
            "deviceId": cid,
            "homeId": auth_ctx["home_candidates"][0],
            "deviceHasOrgKey": 1,
            "randomStr": iv_bytes.hex(),
        },
    }
    url = f"{auth_ctx['servers'][0]}/iot/api/deviceManaged/v1/getConfigKeyV1"
    async with manager.session.post(
        url, headers=auth_ctx["headers"], json=payload, timeout=15
    ) as response:
        result = await response.json()
    if not result or result.get("code") != 0:
        raise RuntimeError(f"getConfigKeyV1 failed: {result}")
    data = result.get("result") or {}
    if not data.get("sessionKey") or not data.get("configKey"):
        raise RuntimeError(f"incomplete getConfigKeyV1 response: {result}")
    return data


def install_config_capture(captured: dict[str, Any], config_module: str) -> None:
    """Capture broker fields while keeping handshake_v2's expected return shape."""

    async def capture(
        cid: str,
        iv_bytes: bytes,
        email: str | None = None,
        password: str | None = None,
        country_code: str = "EU",
        config_module: str = config_module,
        auth_ctx: dict[str, Any] | None = None,
    ):
        if auth_ctx is None:
            raise RuntimeError("missing auth context")
        data = await get_config_key_v1_full(auth_ctx, cid, iv_bytes, config_module)
        captured["config"] = data
        return bytes.fromhex(data["sessionKey"])[:16], data["configKey"], auth_ctx["account_id"]

    levoit.fetch_vesync_v2_session_key = capture


async def provision_once(
    provisioner: levoit.LevoitBleProvisioner,
    device: Any,
    captured: dict[str, Any],
) -> dict[str, Any]:
    """BLE handshake + 0x8012, without the fork's retry loop."""
    p = provisioner
    p.seq = 1
    p.rx_buf.clear()
    while not p.rx_queue.empty():
        p.rx_queue.get_nowait()

    result: dict[str, Any] = {"steps": []}
    async with BleakClient(device) as client:
        print(f"[*] BLE connected: {getattr(device, 'address', device)}", flush=True)
        p.char_write_uuid, p.char_notify_uuid = levoit.resolve_gatt_characteristics(
            client, proto_ver=p.proto_ver
        )
        await client.start_notify(p.char_notify_uuid, p._on_notify)
        await asyncio.sleep(0.5)

        if p.proto_ver == 1:
            await p.handshake_v1(client)
            key_type = 0x01
        else:
            await p.handshake_v2(client)
            key_type = 0x02

        # Core 300S EU securityType=4 uses the getConfigKeyV1 broker fields.
        config = captured.get("config") or {}
        config_key = config.get("configKey")
        server_dn = config.get("deviceBrokerUrlV1") or config.get("deviceBrokerUrl")
        server_ip = config.get("deviceBrokerIPV1") or config.get("deviceBrokerIP")
        if not config_key or not server_dn or not server_ip:
            raise RuntimeError(f"missing broker fields in getConfigKeyV1: {sorted(config)}")
        if not p.account_id:
            raise RuntimeError("missing accountID after handshake")

        p.config_key = config_key
        p.server_dn = server_dn
        p.server_ip = server_ip
        captured.update(
            {"config_key": config_key, "server_dn": server_dn, "server_ip": server_ip}
        )

        mqtt_host = server_dn
        mqtt_port = 1885
        if server_dn.count(":") == 1 and server_dn.rsplit(":", 1)[1].isdigit():
            mqtt_host, port_text = server_dn.rsplit(":", 1)
            mqtt_port = int(port_text)

        payload = {
            "wifiSSID": p.ssid,
            "wifiPassword": p.password,
            "serverDN": server_dn,
            "serverIP": server_ip,
            "configKey": config_key,
            "accountID": p.account_id,
            # These fields update the persisted MQTT identity (SNI).
            "mqttServerDN": mqtt_host,
            "mqttPort": mqtt_port,
            "mqttIP": server_ip,
        }
        print(f"[*] Sending 0x8012 to {server_dn} ({server_ip})", flush=True)
        await p.send_frame(
            client,
            0x8012,
            key_type,
            json.dumps(payload, separators=(",", ":")).encode(),
            encrypt=True,
        )

        deadline = time.monotonic() + 120.0
        while time.monotonic() < deadline:
            remaining = deadline - time.monotonic()
            _mt, seq, _ver, opcode, _err, kt, body = await asyncio.wait_for(
                p.rx_queue.get(), timeout=remaining
            )
            dec = p.decrypt_body(body) if body and kt != 0 else (body or b"{}")
            text = dec.decode("utf-8", errors="replace")
            if opcode not in (0x8013, 0x8014, 0x8015):
                continue
            ack = json.dumps({"code": 0}, separators=(",", ":")).encode()
            await p.send_frame(
                client, opcode, key_type, ack, encrypt=True, is_ack=True, seq_override=seq
            )
            try:
                data = json.loads(text)
            except Exception:
                data = {"raw": text}
            result["steps"].append(data)
            print(f"[device] {data}", flush=True)
            if data.get("description") == "CONFIG_NET_SUCCESS" or data.get("step") == 11:
                result["success"] = True
                return result
            if data.get("err"):
                result["success"] = False
                result["error"] = data
                return result
            if data.get("ip"):
                result["device_ip"] = data["ip"]

    result["success"] = False
    result["error"] = "timeout waiting for CONFIG_NET_SUCCESS"
    return result


async def connect_status(manager: Any, config_key: str, country: str) -> dict[str, Any] | None:
    body = {
        "context": cloud_context(manager, "connectStatus", country),
        "data": {"configKey": config_key},
    }
    response, _status = await manager.async_call_api(
        "/cloud/v1/deviceManaged/connectStatus", "post", json_object=body
    )
    return response


def write_report(path: Path, report: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(report, indent=2, ensure_ascii=False, default=str) + "\n"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(payload)
    os.chmod(path, 0o600)


async def run(args: argparse.Namespace) -> int:
    email = os.environ.get("VESYNC_USERNAME") or os.environ.get("VESYNC_EMAIL")
    password = os.environ.get("VESYNC_PASSWORD")
    if not email:
        email = env_or_prompt("VESYNC_USERNAME", "VeSync e-mail: ")
    if not password:
        password = env_or_prompt("VESYNC_PASSWORD", "VeSync password: ", secret=True)
    ssid, wifi_password = wifi_credentials()

    p = levoit.LevoitBleProvisioner(
        ssid=ssid,
        password=wifi_password,
        server_ip="127.0.0.1",
        server_port=1885,
        vesync_email=email,
        vesync_password=password,
        country_code=args.country,
    )
    try:
        print("[*] VeSync pre-authentication...", flush=True)
        await p.pre_auth_vesync()
        if not p.auth_ctx or not p.account_id:
            raise RuntimeError("VeSync pre-authentication failed")
        if args.home_id:
            homes = [args.home_id] + [
                h for h in p.auth_ctx["home_candidates"] if h != args.home_id
            ]
            p.auth_ctx["home_candidates"] = homes

        captured: dict[str, Any] = {}
        install_config_capture(captured, args.config_module)
        print("[*] Scanning BLE; put the purifier in pairing mode (Wi-Fi 5-10 s).", flush=True)
        device, address, mac, proto = await levoit.discover_levoit_device(
            timeout=args.scan_timeout
        )
        p.ble_mac = mac
        p.proto_ver = proto
        print(f"[*] Target {address}, MAC={mac}, protocol={proto}", flush=True)

        pair_result = await provision_once(p, device, captured)
        print(f"[*] Pairing result: {json.dumps(pair_result, ensure_ascii=False)}", flush=True)
        if not pair_result.get("success"):
            return 1

        manager = p.auth_ctx["manager"]
        config_key = captured["config_key"]
        connected = None
        for attempt in range(1, args.connect_attempts + 1):
            response = await connect_status(manager, config_key, args.country)
            print(f"[*] connectStatus {attempt}: {response}", flush=True)
            if response and response.get("code") == 0 and (response.get("result") or {}).get("cid"):
                connected = response
                break
            await asyncio.sleep(5)

        report = {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "config_module": args.config_module,
            "ble_mac": mac,
            "ble_cid": p.cid,
            "server_dn": captured.get("server_dn"),
            "server_ip": captured.get("server_ip"),
            "pair_result": pair_result,
            "connect_status": connected,
        }
        write_report(args.output, report)
        print(f"[*] Report written to {args.output}", flush=True)
        return 0 if connected else 1
    finally:
        await p.close()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--country", default="FR", help="VeSync account country (default: FR)")
    parser.add_argument("--config-module", default=DEFAULT_CONFIG_MODULE)
    parser.add_argument("--home-id", type=int, default=None, help="VeSync homeId (default: first owner home)")
    parser.add_argument("--scan-timeout", type=float, default=150.0)
    parser.add_argument("--connect-attempts", type=int, default=12)
    parser.add_argument(
        "--output",
        type=Path,
        default=ROOT / "state" / "pair-report.json",
        help="JSON report path (no secrets written)",
    )
    args = parser.parse_args()
    try:
        return asyncio.run(run(args))
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
