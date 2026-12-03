# Third-party notices

`vendor/arcsur_levoit_ble.py` and `vendor/levoit_local_cloud.py` are vendored
from the arcsur fork of `esphome-levoit-air-purifier`:

- https://github.com/arcsur/esphome-levoit-air-purifier
- upstream paths: `tools/levoit_ble_provision.py` and
  `tools/levoit_local_cloud.py`

Only two cosmetic safety changes are applied: session keys are no longer
printed, and the default local IP is `127.0.0.1`. Their license is in
`vendor/LICENSE.arcsur`. The PoC uses only the BLE provisioning and cloud
helpers; it does not use the local fake-broker flashing path.

The ESPHome component is fetched at build time from:

- https://github.com/acvigue/esphome-levoit-air-purifier

The stock firmware is not included. `scripts/prepare_ota.py` expects a package
downloaded from the vendor CDN by the user.
