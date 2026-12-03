#!/usr/bin/env python3
"""Construit un paquet OTA VeSync en clonant le format d'un paquet stock.

Le paquet stock sert de gabarit pour les 128 octets d'en-tête. Seules les
chaînes connues et le MD5 sont remplacés ; le padding et les champs inconnus
sont conservés à l'identique. Cela évite les divergences entre les différents
wrappers trouvés dans les dépôts de reverse engineering.

Entrée attendue : une image applicative ESP32 (firmware.ota.bin), PAS une image
factory contenant bootloader + table de partitions.
"""

from __future__ import annotations

import argparse
import hashlib
import os
from pathlib import Path
import sys

HEADER_SIZE = 128
# Zones observées sur le paquet stock Core300S EU 2.0.00.
# Chaque zone va jusqu'au champ suivant et est remplie de 0xFF avant écriture.
FIELDS = {
    "name": (0x24, 0x34),
    "version": (0x34, 0x44),
    "tag": (0x44, 0x4C),
    "region": (0x4C, 0x80),
}


def put_field(header: bytearray, field: str, value: str) -> None:
    start, end = FIELDS[field]
    raw = value.encode("ascii")
    if not raw or len(raw) >= end - start:
        raise ValueError(f"{field} doit tenir sur 1..{end - start - 1} octets ASCII")
    header[start:end] = b"\xff" * (end - start)
    header[start : start + len(raw)] = raw


def check_stock(stock: bytes) -> None:
    if len(stock) <= HEADER_SIZE or stock[HEADER_SIZE] != 0xE9:
        raise ValueError("le gabarit stock n'est pas un paquet .rel.bin ESP32 valide")
    expected = hashlib.md5(stock[HEADER_SIZE:]).hexdigest().upper().encode("ascii")
    if stock[:32] != expected:
        raise ValueError("MD5 du paquet stock invalide : gabarit refusé")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("app_image", type=Path, help="firmware.ota.bin, magic 0xE9")
    parser.add_argument("output", type=Path, help="paquet .rel.bin à produire")
    parser.add_argument(
        "--stock",
        type=Path,
        required=True,
        help="paquet VeSync stock intact servant de gabarit d'en-tête",
    )
    parser.add_argument("--version", required=True, help="version annoncée par le cloud")
    parser.add_argument("--name", default="Core300s")
    parser.add_argument("--region", default="EU")
    parser.add_argument("--tag", default="1.0")
    args = parser.parse_args()

    stock = args.stock.read_bytes()
    payload = args.app_image.read_bytes()
    check_stock(stock)
    if not payload or payload[0] != 0xE9:
        raise ValueError(
            f"{args.app_image} n'est pas une image applicative ESP32 "
            f"(magic={payload[0] if payload else 'vide'})"
        )

    header = bytearray(stock[:HEADER_SIZE])
    header[0:32] = hashlib.md5(payload).hexdigest().upper().encode("ascii")
    put_field(header, "name", args.name)
    put_field(header, "version", args.version)
    put_field(header, "tag", args.tag)
    put_field(header, "region", args.region)

    package = bytes(header) + payload
    args.output.parent.mkdir(parents=True, exist_ok=True)
    temporary = args.output.with_name(args.output.name + ".tmp")
    temporary.write_bytes(package)
    os.replace(temporary, args.output)

    print(f"Paquet écrit : {args.output}")
    print(f"  en-tête       : {HEADER_SIZE} octets, gabarit {args.stock}")
    print(f"  payload       : {len(payload)} octets, magic 0xE9")
    print(f"  version       : {args.version}")
    print(f"  MD5 payload   : {header[:32].decode('ascii')}")
    print(f"  SHA-256 paquet: {hashlib.sha256(package).hexdigest()}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError) as exc:
        print(f"ERREUR: {exc}", file=sys.stderr)
        raise SystemExit(1)
