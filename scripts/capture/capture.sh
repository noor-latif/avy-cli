#!/usr/bin/env bash
# Record the Avy app's API traffic in Waydroid while a person uses it.
#   capture.sh up [--allow-submit]  start Android, redirect HTTPS, record
#   capture.sh install DIR        install the base APK and splits found in DIR
#   capture.sh status             show session, proxy unit and capture file
#   capture.sh down               remove the redirect, stop recording and Android
# Case submissions are answered locally unless --allow-submit is given.
# `up` and `down` use sudo for the container address and two firewall rules.
set -euo pipefail

here=$(cd "$(dirname "$0")" && pwd)
adb=${ADB:-$HOME/Android/Sdk/platform-tools/adb}
iface=waydroid0 gateway=192.168.240.1 address=192.168.240.2 port=8080
unit=avy-capture
captures=${AVY_CAPTURE_DIR:-$HOME/.avy/captures}
device=(-s "$address:5555")

input_rule=(INPUT -i "$iface" -p tcp --dport "$port" -j ACCEPT)
redirect_rule=(PREROUTING -i "$iface" -p tcp --dport 443 -j REDIRECT --to-ports "$port")

add_rule() { sudo iptables -t "$1" -C "${@:2}" 2>/dev/null || sudo iptables -t "$1" -I "${@:2}"; }
drop_rule() { while sudo iptables -t "$1" -D "${@:2}" 2>/dev/null; do :; done; }
running() { waydroid status | grep -q 'Session:.*RUNNING'; }

connect() {
  for _ in $(seq 1 20); do
    timeout 10 "$adb" connect "$address:5555" >/dev/null 2>&1 || true
    [ "$(timeout 10 "$adb" "${device[@]}" shell getprop sys.boot_completed 2>/dev/null)" = 1 ] && return
    sleep 2
  done
  echo "ADB did not become ready; accept the debugging prompt in the Android window." >&2
  return 1
}

up() {
  allow=0
  [ "${1:-}" = --allow-submit ] && allow=1
  if ! running; then
    setsid waydroid session start >/dev/null 2>&1 &
    for _ in $(seq 1 30); do running && break; sleep 1; done
  fi
  setsid waydroid show-full-ui >/dev/null 2>&1 &
  sleep 5
  if ! ping -c1 -W2 "$address" >/dev/null 2>&1; then
    # Android sometimes comes up without a lease, so assign the address.
    sudo waydroid shell -- sh -c "ip addr add $address/24 dev eth0; ip link set eth0 up; ip route add default via $gateway dev eth0" || true
  fi
  connect
  # A proxy setting left from earlier work would bypass transparent mode.
  "$adb" "${device[@]}" shell settings put global http_proxy :0
  add_rule filter "${input_rule[@]}"
  add_rule nat "${redirect_rule[@]}"
  mkdir -p -m 700 "$captures"
  file="$captures/capture-$(date +%Y%m%d-%H%M%S).jsonl"
  systemctl --user stop "$unit" 2>/dev/null || true
  systemd-run --user --quiet --collect --unit="$unit" \
    --setenv=AVY_CAPTURE_FILE="$file" --setenv=PYTHONDONTWRITEBYTECODE=1 --setenv=AVY_ALLOW_SUBMIT="$allow" \
    "$(command -v mitmdump)" -q --mode transparent --listen-host "$gateway" -p "$port" \
    -s "$here/redact.py"
  sleep 2
  systemctl --user is-active --quiet "$unit" || { echo "mitmdump failed; see journalctl --user -u $unit" >&2; exit 1; }
  echo "Recording redacted traffic to $file"
}

down() {
  systemctl --user stop "$unit" 2>/dev/null || true
  drop_rule nat "${redirect_rule[@]}"
  drop_rule filter "${input_rule[@]}"
  if running; then waydroid session stop; fi
  echo "Stopped. Captures remain in $captures"
}

case "${1:-}" in
  up) up "${2:-}" ;;
  down) down ;;
  install)
    connect
    "$adb" "${device[@]}" install-multiple -r "${2:?directory with APK files}"/*.apk ;;
  status)
    waydroid status
    systemctl --user is-active "$unit" || true
    ls -t "$captures"/*.jsonl 2>/dev/null | head -1 ;;
  *) sed -n '2,9p' "$0" >&2; exit 2 ;;
esac
