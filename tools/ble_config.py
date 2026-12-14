"""Configure StackChan over BLE (robot must be on Setup -> Wi-Fi -> Change Wi-Fi -> Next,
"Look for me in the app", which starts the BLE config server).

    ble_config.py wifi SSID PASSWORD
    ble_config.py server http://192.168.1.10:12800    # our firmware only; "" clears
    ble_config.py status
"""
import argparse, asyncio, json
from bleak import BleakScanner, BleakClient

SVC = "e2e5e5e0-1234-5678-1234-56789abcdef0"
CFG = "e2e5e5e3-1234-5678-1234-56789abcdef0"   # config characteristic (write JSON, notify JSON)


async def find(attempts: int):
    for i in range(attempts):
        devs = await BleakScanner.discover(timeout=6, return_adv=True)
        hits = [(d, a) for d, a in devs.values()
                if (d.name or a.local_name or "").lower().startswith("stackchan") or SVC in [u.lower() for u in a.service_uuids]]
        if hits:
            return max(hits, key=lambda x: x[1].rssi)[0]
        print(f"StackChan not advertising yet ({i + 1}/{attempts})...", flush=True)
    raise SystemExit("StackChan not found - open Setup -> Wi-Fi -> Change Wi-Fi -> Next on the robot")


async def run(msg: dict, done_states: set, attempts: int, wait: float):
    dev = await find(attempts)
    print("connecting", dev.name, dev.address, flush=True)
    async with BleakClient(dev, timeout=30) as c:
        done = asyncio.Event()

        def on_notify(_, data):
            text = data.decode(errors="replace")
            print("robot:", text, flush=True)
            try:
                if json.loads(text).get("data", {}).get("state") in done_states:
                    done.set()
            except ValueError:
                pass

        await c.start_notify(CFG, on_notify)
        await c.write_gatt_char(CFG, json.dumps(msg, separators=(",", ":")).encode(), response=True)
        print("sent", msg["cmd"], flush=True)
        try:
            await asyncio.wait_for(done.wait(), wait)
        except asyncio.TimeoutError:
            print("no final answer from robot within", wait, "s")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--attempts", type=int, default=20, help="scan attempts (~6 s each)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    w = sub.add_parser("wifi"); w.add_argument("ssid"); w.add_argument("password")
    s = sub.add_parser("server"); s.add_argument("url")
    sub.add_parser("status")
    a = ap.parse_args()
    if a.cmd == "wifi":
        asyncio.run(run({"cmd": "setWifi", "data": {"ssid": a.ssid, "password": a.password}},
                        {"wifiConnected", "wifiConnectFailed"}, a.attempts, 40))
    elif a.cmd == "server":
        asyncio.run(run({"cmd": "setServerUrl", "data": {"url": a.url}}, {"serverUrlSet"}, a.attempts, 10))
    else:
        asyncio.run(run({"cmd": "getWifiStatus"}, {"wifiConnected", "wifiConnecting", "wifiConnectFailed", "wifiDisconnected"},
                        a.attempts, 10))


if __name__ == "__main__":
    main()
