#!/usr/bin/env bash
# Redirect HTTP from the purifier to the local OTA server.
#
# AP mode (all clients of the dedicated AP):
#   IFACE=wlp3s0 UFW=1 ./scripts/redirect_http.sh add
#
# Same-LAN mode (also requires ARP spoofing, see README):
#   IFACE=eth0 DEVICE_IP=192.168.1.50 UFW=1 ./scripts/redirect_http.sh add
#
# Remove with the same variables and: ./scripts/redirect_http.sh delete
set -euo pipefail

ACTION="${1:-}"
IFACE="${IFACE:-}"
DEVICE_IP="${DEVICE_IP:-}"
PORT="${PORT:-18080}"
UFW="${UFW:-0}"

if [[ "$ACTION" != "add" && "$ACTION" != "delete" ]] || [[ -z "$IFACE" ]]; then
  echo "Usage: IFACE=<iface> [DEVICE_IP=<ip>] [PORT=18080] [UFW=1] $0 add|delete" >&2
  exit 2
fi

rule=(-i "$IFACE")
[[ -n "$DEVICE_IP" ]] && rule+=(-s "$DEVICE_IP")
rule+=(-p tcp --dport 80 -j REDIRECT --to-ports "$PORT")

if [[ "$ACTION" == "add" ]]; then
  sudo iptables -t nat -A PREROUTING "${rule[@]}"
  if [[ "$UFW" == "1" ]]; then
    sudo ufw allow in on "$IFACE" to any port "$PORT" proto tcp
  fi
  echo "HTTP redirect added on $IFACE${DEVICE_IP:+ for $DEVICE_IP} -> :$PORT"
else
  sudo iptables -t nat -D PREROUTING "${rule[@]}" 2>/dev/null || true
  if [[ "$UFW" == "1" ]]; then
    sudo ufw delete allow in on "$IFACE" to any port "$PORT" proto tcp 2>/dev/null || true
  fi
  echo "HTTP redirect removed"
fi
