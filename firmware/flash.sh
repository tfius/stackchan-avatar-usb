#!/usr/bin/env bash
# Flash only the app and the OTA selector. Never erase or full-flash a StackChan: the NVS partition holds
# its servo zero calibration and device identity (back it up first with ./backup.sh).
#   ./flash.sh [PORT]
set -euo pipefail
cd "$(dirname "$0")/StackChan/firmware"
PORT=${1:-$(ls /dev/cu.usbmodem* 2>/dev/null | head -1)}
[ -n "$PORT" ] || { echo "no /dev/cu.usbmodem* port - is the robot plugged in?"; exit 1; }
SERVER=${STACKCHAN_SERVER:-http://localhost:12800}
# The control server holds the USB port; ask it to let go while we flash (ignored if it is not running).
curl -s -m 2 -XPOST "$SERVER/api/usb" -H 'content-type: application/json' -d '{"release":true}' >/dev/null || true
# shellcheck disable=SC1091
. "${IDF_PATH:-$HOME/esp/esp-idf}/export.sh" >/dev/null
esptool --chip esp32s3 -p "$PORT" -b 460800 write-flash 0x20000 build/stack-chan.bin 0xd000 build/ota_data_initial.bin
curl -s -m 2 -XPOST "$SERVER/api/usb" -H 'content-type: application/json' -d '{"release":false}' >/dev/null || true
echo "flashed. The robot restarts into the launcher - open AVATAR.USB."
