#!/usr/bin/env python3
"""Measure the face tracker's camera timing (cap_lag_ms) and real field of view on the robot.

Sit still in front of the robot with tracking on (AVATAR.USB). The script nods the head left/right by a few
degrees through the control server (manual moves pause the tracker's own head control, vision keeps running),
records the tracker's face packets, and finds the frame-time offset and degrees-per-image-width that make
your face's world angle (head pose at exposure + offset in the image * FOV) most constant, per axis.

    python tools/calib_lag.py            # measure only
    python tools/calib_lag.py --apply    # measure and set it live
"""
import argparse
import json
import math
import threading
import time
import urllib.request

BASE = "http://localhost:12800"
FOV_X = 48.0
SERVO_TAU = 0.052   # firmware pose observer (stepPhysicalServoModel)


def post(path, body):
    req = urllib.request.Request(BASE + path, data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=5) as r:
        return json.loads(r.read())


def status():
    with urllib.request.urlopen(BASE + "/api/status", timeout=5) as r:
        return json.loads(r.read())


def record(seconds, out):
    end = time.time() + seconds
    with urllib.request.urlopen(BASE + "/api/events", timeout=seconds + 5) as r:
        for line in r:
            if time.time() > end:
                break
            if line.startswith(b"data: "):
                ev = json.loads(line[6:])
                if ev.get("event") == "face":
                    out.append((time.time(), ev["face"]))


def nod(seconds, base_yaw, base_pitch, amp=60):
    """Alternate yaw and pitch steps of +-amp tenths around the current pose (each move pauses the tracker)."""
    end, k = time.time() + seconds, 0
    moves = [(-amp, 0), (amp, 0), (0, -amp // 2), (0, amp // 2)]
    while time.time() < end:
        dy, dp = moves[k % 4]
        post("/api/move", {"yaw": base_yaw + dy, "pitch": base_pitch + dp, "speed": 500})
        k += 1
        time.sleep(0.9)
    post("/api/move", {"yaw": base_yaw, "pitch": base_pitch, "speed": 400})


def fit(samples, cur_lag_ms, axis=0):
    """samples: (recv_time, face packet). axis 0 = yaw, 1 = pitch. Returns (best (lag, fov, spread), n)."""
    key, sign = ("yaw", 1.0) if axis == 0 else ("pitch", -1.0)   # firmware: inv_x = false, inv_y = true
    pose = [(t, f[key]) for t, f in samples]            # commanded/animated pose at send time
    # firmware-style pose observer over the commanded track
    est, obs = pose[0][1], []
    for i, (t, y) in enumerate(pose):
        dt = t - pose[i - 1][0] if i else 0.05
        est += (y - est) * (1 - math.exp(-dt / SERVO_TAU))
        obs.append((t, est))

    def at(tq):
        if tq <= obs[0][0]:
            return obs[0][1]
        for i in range(1, len(obs)):
            if obs[i][0] >= tq:
                (t0, a), (t1, b) = obs[i - 1], obs[i]
                return a + (b - a) * (tq - t0) / (t1 - t0)
        return obs[-1][1]

    meas = [(t - f["age"] / 1000.0 + cur_lag_ms / 1000.0, sign * f["e"][axis]) for t, f in samples
            if f.get("face") and f.get("e") and f.get("age", -1) >= 0]
    if len(meas) < 30:
        return (0, 0.0, 0.0), len(meas)
    best = None
    for lag in range(0, 201, 5):
        poses = [at(t_dq - lag / 1000.0) for t_dq, _ in meas]
        for fov10 in range(200, 901, 5):
            fov = fov10 / 10.0
            z = [p + e * fov for p, (_, e) in zip(poses, meas)]
            m = sum(z) / len(z)
            sd = math.sqrt(sum((x - m) ** 2 for x in z) / len(z))
            if best is None or sd < best[2]:
                best = (lag, fov, sd)
    return best, len(meas)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--seconds", type=float, default=15)
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args()
    s = status()
    tr = s.get("track") or {}
    if not tr.get("on"):
        raise SystemExit("tracking is off - open AVATAR.USB and turn tracking on first")
    cur_lag = tr.get("tune", {}).get("cap_lag_ms", 25)
    print(f"sit still... nodding for {a.seconds:.0f} s (current cap_lag_ms={cur_lag})")
    samples = []
    rec = threading.Thread(target=record, args=(a.seconds + 1, samples))
    rec.start()
    time.sleep(0.5)
    nod(a.seconds, s["yaw"], s["pitch"])
    rec.join()
    json.dump([[t, f] for t, f in samples], open("calib_lag_samples.json", "w"))
    for axis, name, assumed in ((0, "yaw", 48.0), (1, "pitch", 36.0)):
        (lag, fov, sd), n = fit(samples, cur_lag, axis)
        if n < 30:
            raise SystemExit(f"only {n} face detections - is your face in view?")
        print(f"{name:5s}: lag {lag} ms, field of view {fov:.1f} deg (firmware assumes {assumed}), "
              f"face spread {sd:.2f} deg over {n} detections")
        if axis == 0:
            best_lag = lag
    if a.apply:
        print(post("/api/track", {"tune": {"cap_lag_ms": float(best_lag)}}).get("sent"))


if __name__ == "__main__":
    main()
