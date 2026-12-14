"""Command-line control of StackChan through the running server.

    ctl.py status
    ctl.py move --yaw 300 --pitch 500 [--speed 600]    # tenths of a degree
    ctl.py nudge --yaw -150                            # relative
    ctl.py home
    ctl.py camera on|off        ctl.py mic on|off
    ctl.py snap [out.jpg]       ctl.py record 5 [out.wav]
    ctl.py say "hello"                                 # text bubble on screen
    ctl.py speak "hello" [--voice Samantha]            # spoken through the robot speaker
    ctl.py play sound.wav                              # any WAV/MP3/AIFF/M4A
    ctl.py usb release|take                            # free the USB port for flashing
    ctl.py events                                      # follow live events
"""
import argparse, json, os, sys, urllib.error, urllib.request

BASE = os.environ.get("STACKCHAN_URL", "http://localhost:12800")
TOKEN = os.environ.get("STACKCHAN_TOKEN", "")
HEADERS = {"Content-Type": "application/json", **({"Authorization": f"Bearer {TOKEN}"} if TOKEN else {})}


def call(path, data=None, raw=False):
    req = urllib.request.Request(BASE + path, data=None if data is None else json.dumps(data).encode(),
                                 headers=HEADERS, method="GET" if data is None else "POST")
    with urllib.request.urlopen(req, timeout=130) as r:
        return r.read() if raw else json.loads(r.read())


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status"); sub.add_parser("home"); sub.add_parser("events")
    for name in ("move", "nudge"):
        p = sub.add_parser(name); p.add_argument("--yaw", type=int); p.add_argument("--pitch", type=int)
        p.add_argument("--speed", type=int, default=600)
    for name in ("camera", "mic"):
        sub.add_parser(name).add_argument("state", choices=["on", "off"])
    sub.add_parser("snap").add_argument("out", nargs="?", default="snapshot.jpg")
    p = sub.add_parser("record"); p.add_argument("seconds", type=float); p.add_argument("out", nargs="?", default="record.wav")
    sub.add_parser("say").add_argument("text")
    p = sub.add_parser("speak"); p.add_argument("text"); p.add_argument("--voice")
    sub.add_parser("play").add_argument("file")
    sub.add_parser("usb").add_argument("action", choices=["release", "take"])
    p = sub.add_parser("track", help="face tracking: track on|off|status, or track tune key=value ...")
    p.add_argument("action", choices=["on", "off", "status", "tune", "dance"]); p.add_argument("params", nargs="*")
    a = ap.parse_args()

    if a.cmd == "status":
        print(json.dumps(call("/api/status"), indent=2))
    elif a.cmd in ("move", "nudge"):
        d = {"speed": a.speed, **({"yaw": a.yaw} if a.yaw is not None else {}), **({"pitch": a.pitch} if a.pitch is not None else {})}
        print(call(f"/api/{a.cmd}", d))
    elif a.cmd == "home":
        print(call("/api/home", {}))
    elif a.cmd in ("camera", "mic"):
        print(call(f"/api/{a.cmd}", {"on": a.state == "on"}))
    elif a.cmd == "snap":
        open(a.out, "wb").write(call("/api/frame.jpg", raw=True)); print("saved", a.out)
    elif a.cmd == "record":
        open(a.out, "wb").write(call(f"/api/record.wav?seconds={a.seconds}", raw=True)); print("saved", a.out)
    elif a.cmd == "say":
        print(call("/api/say", {"text": a.text}))
    elif a.cmd == "speak":
        print(call("/api/speak", {"text": a.text, **({"voice": a.voice} if a.voice else {})}))
    elif a.cmd == "play":
        ext = os.path.splitext(a.file)[1].lstrip(".") or "wav"
        req = urllib.request.Request(f"{BASE}/api/play?format={ext}", data=open(a.file, "rb").read(),
                                     headers={k: v for k, v in HEADERS.items() if k != "Content-Type"}, method="POST")
        with urllib.request.urlopen(req, timeout=60) as r:
            print(json.loads(r.read()))
    elif a.cmd == "usb":
        print(call("/api/usb", {"release": a.action == "release"}))
    elif a.cmd == "track":
        if a.action == "status":
            s = call("/api/status"); print(json.dumps({"track": s.get("track"), "face": s.get("face")}, indent=2))
        elif a.action == "dance":
            print(call("/api/track", {"dance": (a.params or ["on"])[0]}))
        elif a.action == "tune":
            tune = {k: float(v) if "." in v else int(v) for k, v in (p.split("=", 1) for p in a.params)}
            print(call("/api/track", {"tune": tune}))
        else:
            print(call("/api/track", {"enabled": a.action == "on"}))
    elif a.cmd == "events":
        with urllib.request.urlopen(urllib.request.Request(BASE + "/api/events", headers=HEADERS)) as r:
            for line in r:
                if line.startswith(b"data: "):
                    print(line[6:].decode().strip(), flush=True)


if __name__ == "__main__":
    try:
        main()
    except urllib.error.URLError as e:
        sys.exit(f"server not reachable at {BASE}: {e}. Start it with ./run.sh start")
