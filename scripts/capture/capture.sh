#!/usr/bin/env bash
# Record the Avy app's API traffic in Waydroid while a person uses it.
#   capture.sh up [--allow-submit]  start Android, redirect HTTPS, record
#   capture.sh install DIR        install the base APK and splits found in DIR
#   capture.sh status             show session, proxy unit and capture file
#   capture.sh down               remove the redirect, stop recording and Android
# Case submissions are answered locally unless --allow-submit is given.
# `up` and `down` use sudo for three temporary firewall rules. `up` restarts a
# running Android session so it can fetch its address, route and DNS by DHCP.
set -euo pipefail

here=$(cd "$(dirname "$0")" && pwd)
adb=${ADB:-$HOME/Android/Sdk/platform-tools/adb}
iface=waydroid0 gateway=192.168.240.1 port=8080
unit=avy-capture
captures=${AVY_CAPTURE_DIR:-$HOME/.avy/captures}
device=()

input_rule=(INPUT -i "$iface" -p tcp --dport "$port" -j ACCEPT)
dhcp_rule=(INPUT -i "$iface" -p udp -m multiport --dports 53,67 -j ACCEPT)
redirect_rule=(PREROUTING -i "$iface" -p tcp --dport 443 -j REDIRECT --to-ports "$port")

add_rule() { sudo iptables -t "$1" -C "${@:2}" 2>/dev/null || sudo iptables -t "$1" -I "${@:2}"; }
drop_rule() { while sudo iptables -t "$1" -D "${@:2}" 2>/dev/null; do :; done; }
running() { waydroid status | grep -q 'Session:.*RUNNING'; }

connect() {
  local address
  for _ in $(seq 1 30); do
    address=$(waydroid status | awk '/^IP address:/ {print $3}')
    [[ $address == *.* ]] || { sleep 2; continue; }
    device=(-s "$address:5555")
    timeout 10 "$adb" connect "$address:5555" >/dev/null 2>&1 || true
    [ "$(timeout 10 "$adb" "${device[@]}" shell getprop sys.boot_completed 2>/dev/null)" = 1 ] && return
    sleep 2
  done
  echo "ADB did not become ready; accept the debugging prompt in the Android window." >&2
  return 1
}

online() {
  for _ in $(seq 1 15); do
    timeout 10 "$adb" "${device[@]}" shell ip route show table eth0 2>/dev/null | grep -q '^default' && return
    sleep 2
  done
  return 1
}

up() {
  allow=0
  [ "${1:-}" = --allow-submit ] && allow=1
  # A default-deny host firewall drops Android's DHCP and DNS requests.
  add_rule filter "${dhcp_rule[@]}"
  if running; then waydroid session stop; fi
  setsid waydroid session start >/dev/null 2>&1 &
  for _ in $(seq 1 30); do running && break; sleep 1; done
  setsid waydroid show-full-ui >/dev/null 2>&1 &
  sleep 5
  connect
  online || { echo "Android got no default route; check DHCP on $iface." >&2; exit 1; }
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
  drop_rule filter "${dhcp_rule[@]}"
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
  *) sed -n '2,10p' "$0" >&2; exit 2 ;;
esac
