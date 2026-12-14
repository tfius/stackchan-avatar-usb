"""Set the StackChan's WiFi over BLE. Kept for convenience; same as `ble_config.py wifi SSID PASSWORD`.

    setwifi.py SSID PASSWORD
"""
import subprocess, sys
from pathlib import Path

if len(sys.argv) != 3:
    sys.exit(__doc__)
sys.exit(subprocess.call([sys.executable, str(Path(__file__).with_name("ble_config.py")), "wifi", *sys.argv[1:]]))
