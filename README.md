# Levoit Core 300S EU → ESPHome over Wi-Fi

A proof of concept for replacing the stock VeSync firmware of a **Levoit Core
300S EU** with **ESPHome**, without opening the case.

Tested with stock `mainFw 2.0.00`, `mcuFw-C2 2.0.11`, and ESPHome 2026.11.1.
The method uses the real VeSync cloud for provisioning and for the OTA trigger;
it does **not** emulate a MQTT broker and does **not** require soldering.

> **Warning.** This is experimental. You can brick the appliance or lose its
> cloud functionality. Keep the stock firmware, use your own hardware, and
> proceed at your own risk. Flashing may void your warranty.

## How it works

The purifier accepts an unsigned ESP32 application image inside a 128-byte
VeSync OTA container (the container only carries an MD5 and metadata).

The cloud rejects custom/private firmware URLs, but it accepts the official
`fw.vesync.com` URL. The trick is therefore:

1. Build ESPHome and wrap `firmware.ota.bin` with a header cloned from a stock
   Core 300S EU package.
2. Put the purifier on a network where its HTTP traffic can be redirected to
   your computer (a Wi-Fi hotspot on the computer is simplest).
3. Start a local HTTP server with the wrapped image.
4. Ask the cloud to trigger `upFirmware` with the official URL.
5. Redirect the purifier's HTTP request to the local server. It downloads the
   ESPHome image, writes the OTA partition and reboots.

BLE is only used to provision Wi-Fi and the real cloud broker settings. The
cloud remains the MQTT broker; no fake TLS broker is involved.

## Requirements

- Linux with Python 3.11+, Bluetooth and a 2.4 GHz Wi-Fi interface.
- A VeSync account **created in Europe** for an EU purifier.
- `curl`, `iptables`, `esphome` and, for the recommended AP setup,
  NetworkManager (`nmcli`).
- A Core 300S EU on stock firmware 2.0.00. Other versions/regions may need
  different URLs and header versions.

## 1. Install and build

```bash
cd poc
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
pip install esphome

cp secrets.example.yaml secrets.yaml
$EDITOR secrets.yaml

esphome compile levoit-core300s.yaml
```

The application image should be:

```
.esphome/build/levoit-air-purifier/build/firmware.ota.bin
```

It must start with `0xE9`. Do **not** use `firmware.factory.bin`.

## 2. Download the stock package and wrap ESPHome

Keep this file: it is both the header template and your recovery backup.

```bash
mkdir -p stock build
curl -fL \
  'http://fw.vesync.com/WiFiBTOnboardingNotify_AirPurifier_Core300S_EU/mainFirmware/v2.0.00/Core300s_EU_ota_v2.0.00.rel.bin' \
  -o stock/Core300s_EU_ota_v2.0.00.rel.bin

python scripts/prepare_ota.py \
  .esphome/build/levoit-air-purifier/build/firmware.ota.bin \
  build/esphome.rel.bin \
  --stock stock/Core300s_EU_ota_v2.0.00.rel.bin \
  --version 2.0.00
```

The wrapper clones the stock header instead of guessing its padding/fields.
It prints the payload MD5 and package SHA-256.

## 3. Create the redirect network

### Recommended: a dedicated Wi-Fi hotspot on this PC

The purifier will join the PC's AP, so all its traffic naturally passes through
the PC. No ARP spoofing is needed.

```bash
nmcli device wifi hotspot ifname wlp3s0 con-name levoit-poc \
  ssid Levoit-PoC password 'Choose-A-Long-Passphrase' band bg channel 6

# NetworkManager usually assigns 10.42.0.1 to the AP.
IFACE=wlp3s0 UFW=1 ./scripts/redirect_http.sh add
```

`redirect_http.sh` adds an iptables REDIRECT for TCP/80 to local port 18080.
Use the same command with `delete` to remove it.

### Alternative: same LAN

You must route the purifier's traffic through the PC first (ARP spoofing or a
managed switch/mirror), enable IP forwarding, then run:

```bash
IFACE=eth0 DEVICE_IP=192.168.1.60 UFW=1 ./scripts/redirect_http.sh add
```

The `tadhglewis-ota` project documents this ARP/DNAT setup in detail.

## 4. Provision the purifier through BLE

The Wi-Fi credentials sent here must be those of the **AP/network created
above**, not necessarily your home Wi-Fi. The ESPHome image itself contains
your home Wi-Fi credentials from `secrets.yaml` and will use them after reboot.

```bash
export VESYNC_USERNAME='your-vesync-email@example.com'
export VESYNC_PASSWORD='your-vesync-password'
export WIFI_SSID='Levoit-PoC'
export WIFI_PASS='Choose-A-Long-Passphrase'

python scripts/pair_cloud.py --country FR
```

When prompted, hold the purifier's **Wi-Fi button for 5–10 seconds** until the
Wi-Fi LED blinks rapidly. The script performs the BLE v2 handshake, sends the
real cloud broker settings, waits for `CONFIG_NET_SUCCESS`, and checks
`connectStatus`.

If several VeSync homes exist, pass `--home-id <id>`.

### If TLS fails with `bad_certificate`

An old `serverDN` may remain in NVS and be reused as TLS SNI. Perform a real
factory reset: **power on, hold Power for 15 seconds until the Wi-Fi LED turns
off**, then start pairing again. A short Wi-Fi-button press only enters pairing
mode and does not clear this state.

## 5. Trigger the OTA

```bash
python scripts/flash_ota.py \
  --firmware build/esphome.rel.bin \
  --version 2.0.00
```

The script starts the HTTP server on `0.0.0.0:18080`, sends one `upFirmware`
command through the cloud, and waits for the purifier's HTTP GET. The default
URL is the official Core 300S EU 2.0.00 URL; the NAT rule redirects it to the
local server.

Wait for the download and reboot. The purifier should then join your home
Wi-Fi using `secrets.yaml`.

## 6. Verify ESPHome

Find the new DHCP lease or try:

```bash
getent hosts levoit-air-purifier.local
curl http://levoit-air-purifier.local/
```

Expected services:

- Web UI: port 80
- Native API: port 6053
- ESPHome OTA: port 3232

Add the device in Home Assistant through the ESPHome integration. Subsequent
updates use normal ESPHome OTA, without NAT or cloud tricks.

## 7. Cleanup

```bash
IFACE=wlp3s0 UFW=1 ./scripts/redirect_http.sh delete
nmcli connection delete levoit-poc
```

## Troubleshooting

- **HTTP 403 from the cloud:** you used a custom/private URL. Use the official
  `fw.vesync.com` URL and redirect traffic locally.
- **No HTTP GET:** check the AP association, NAT rule, UFW, and that the HTTP
  server listens on `0.0.0.0:18080`.
- **TLS `bad_certificate` / old SNI:** factory reset (Power 15 s), then pair
  again.
- **No `CONFIG_NET_SUCCESS`:** ensure 2.4 GHz Wi-Fi, active BLE pairing mode,
  correct account region, and no other provisioning script running.
- **VeSync rate limits:** avoid repeated logins and `getConfigKeyV1` calls.
  The scripts make one targeted call per handshake.
- **Device offline after MQTT client-ID experiments:** power-cycle it. Do not
  reuse the device CID as a client ID; this PoC uses an upper-case CID only for
  optional diagnostics, not for flashing.

## Restoring stock firmware

Keep `stock/Core300s_EU_ota_v2.0.00.rel.bin`. For ESPHome OTA/web upload,
extract the application payload:

```bash
dd if=stock/Core300s_EU_ota_v2.0.00.rel.bin \
   of=stock/Core300s_EU_stock_app_v2.0.00.bin \
   bs=128 skip=1 status=none
```

Upload the extracted `.bin` through ESPHome OTA/web, or use serial `esptool`
as a last resort.

## Security notes

- `secrets.yaml`, Wi-Fi credentials and VeSync credentials are not stored by
  the scripts.
- The example ESPHome config enables the native API without Noise encryption
  for simplicity. Add an API encryption key for a production network.
- Stock firmware is downloaded from the vendor CDN and is not redistributed
  here. Verify its checksum and keep it safe.

## Credits

- [acvigue/esphome-levoit-air-purifier](https://github.com/acvigue/esphome-levoit-air-purifier)
- [arcsur/esphome-levoit-air-purifier](https://github.com/arcsur/esphome-levoit-air-purifier)
  (BLE/cloud tooling, vendored under `vendor/` with its license)
- [tadhglewis/levoit-core300s-ota-wifi-flash](https://github.com/tadhglewis/levoit-core300s-ota-wifi-flash)
- [pyvesync](https://github.com/webdjoe/pyvesync)
- [ESPHome](https://esphome.io/)

## License

PoC code: MIT (see `LICENSE`). Vendored arcsur tooling: see
`vendor/LICENSE.arcsur` (MIT/GPLv3 as stated by upstream).
