#!/usr/bin/env bash
# Build the AVATAR.USB firmware: upstream M5Stack StackChan at a pinned commit + the patches in ./patches.
#   ./build.sh            # clone (first time), apply patches, fetch dependencies, build
#   IDF_PATH=... ./build.sh   # if ESP-IDF v6.1 is not in ~/esp/esp-idf
set -euo pipefail
cd "$(dirname "$0")"
UPSTREAM=https://github.com/m5stack/StackChan.git
BASE=8d3675f9508b63b2838b3de54f2ce2ebb8c2aac7   # upstream main the patches were made on

if [ ! -d StackChan/.git ]; then
    git clone "$UPSTREAM" StackChan
    git -C StackChan checkout -q -b avatar-usb "$BASE"
    git -C StackChan -c user.name=build -c user.email=build@localhost am -q "$PWD"/patches/*.patch
    echo "patched StackChan at $BASE"
fi

cd StackChan/firmware
python3 fetch_repos.py
# shellcheck disable=SC1091
. "${IDF_PATH:-$HOME/esp/esp-idf}/export.sh" >/dev/null
idf.py build
echo "built: $PWD/build/stack-chan.bin  -> flash with ../../flash.sh"
