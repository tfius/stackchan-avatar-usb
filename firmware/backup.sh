#!/usr/bin/env bash
# Back up the robot's whole flash (16 MB) before the first flash. Keep the file: it holds the factory
# firmware and the NVS partition with the servo calibration.
#   ./backup.sh [PORT] [FILE]
set -euo pipefail
PORT=${1:-$(ls /dev/cu.usbmodem* 2>/dev/null | head -1)}
FILE=${2:-stackchan-backup-$(date +%Y%m%d-%H%M%S).bin}
curl -s -m 2 -XPOST "${STACKCHAN_SERVER:-http://localhost:12800}/api/usb" -H 'content-type: application/json' \
    -d '{"release":true}' >/dev/null || true
esptool --chip esp32s3 -p "$PORT" -b 921600 read-flash 0 ALL "$FILE"
echo "saved $FILE"
