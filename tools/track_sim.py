#!/usr/bin/env python3
"""Offline closed-loop simulation of the StackChan face tracker's yaw axis.

Mirrors the firmware math (stackchan/tracking/face_tracker*.{h,cpp}) so controller changes can be
tested against camera latency, frame rate, detection noise, misses and servo lag before flashing.

    python tools/track_sim.py                 # compare controllers on all scenarios
    python tools/track_sim.py --plot fast     # also save a plot of one scenario (needs matplotlib)

Units follow the firmware: angles in 0.1 deg ("tenths"), normalized image error = offset / FOV.
"""
import argparse
import math
import random
from dataclasses import dataclass, field, replace

FOV_X = 48.0          # deg, kCamFovXDeg
FOV10 = FOV_X * 10.0
YAW_MIN, YAW_MAX = -1200.0, 1200.0
DT = 0.01             # control loop runs ~100 Hz on the robot (telemetry "hz")


def clamp(v, lo, hi):
    return lo if v < lo else hi if v > hi else v


# ------------------------------------------------------------------ firmware math (ported)
class LowPass:
    def __init__(self):
        self.y = None

    def f(self, x, a):
        self.y = x if self.y is None else self.y + a * (x - self.y)
        return self.y


class OneEuro:
    def __init__(self, mincut, beta, dcut):
        self.mc, self.b, self.dc = mincut, beta, dcut
        self.reset()

    def reset(self):
        self.first, self.x, self.dx = True, LowPass(), LowPass()

    @staticmethod
    def alpha(cut, dt):
        tau = 1.0 / (2 * math.pi * max(cut, 0.01))
        return 1.0 / (1.0 + tau / dt)

    def filter(self, x, dt):
        if self.first or dt <= 1e-4:
            self.first = False
            self.dx.f(0.0, 1.0)
            return self.x.f(x, 1.0)
        dx = (x - self.x.y) / dt
        edx = self.dx.f(dx, self.alpha(self.dc, dt))
        return self.x.f(x, self.alpha(self.mc + self.b * abs(edx), dt))


def soft_deadzone(err, dz):
    if abs(err) <= dz:
        return 0.0
    return err - dz if err > 0 else err + dz


def step_world_target_axis(cap, prev_cap, meas, fov, lo, hi, vis_dt, has_kps, cur_vel, dz, reset, maxv, minv, wf, st):
    """stepWorldTargetAxis from face_tracker_math.h; st = dict(pos, vel)."""
    raw_world = clamp(cap + meas * fov, lo, hi)
    prev_t = st["pos"]
    guarded = raw_world if reset else clamp(clamp(raw_world, prev_t - 260, prev_t + 260), lo, hi)
    reversal = (not reset) and abs(meas) > 0.12 and meas * cur_vel < 0 and abs(cur_vel) > 150
    if reset:
        wf.reset()
        st["pos"], st["vel"] = wf.filter(raw_world, vis_dt), 0.0
        return
    if reversal:
        nt = wf.filter(guarded, vis_dt)
        st["pos"], st["vel"] = 0.55 * nt + 0.45 * guarded, 0.0
        return
    nt = wf.filter(guarded, vis_dt)
    st["pos"] = prev_t if (abs(meas) <= dz and abs(cur_vel) < 80) else nt
    if not has_kps:
        st["vel"] = 0.0
        return
    sdt = max(vis_dt, 0.02)
    inst = clamp((st["pos"] - prev_t) / sdt, -maxv, maxv)
    ego = abs(cap - prev_cap) / sdt
    trust = 1.0 / (1.0 + (ego / 260.0) ** 2)
    if abs(meas) <= dz:
        st["vel"] *= 0.3
    else:
        st["vel"] = (0.45 * st["vel"] + 0.55 * inst) * trust
        if abs(meas) > 0.28:
            st["vel"] *= 1.0 - 0.85 * clamp((abs(meas) - 0.28) / 0.18, 0, 1)
    if abs(st["vel"]) < minv:
        st["vel"] = 0.0


MAX_SERVO_LEAD = 280.0


def step_pursuit(target, tvel, s, omega, zeta, amax, rmax, cur_anim, dt, ff=True):
    """stepPursuitAxis (ff=False) / stepPursuitAxisFF (ff=True); s = dict(cmd, vel)."""
    acc = omega * omega * (target - s["cmd"]) + 2 * zeta * omega * ((tvel if ff else 0.0) - s["vel"])
    acc = clamp(acc, -amax, amax)
    s["vel"] = clamp(s["vel"] + acc * dt, -rmax, rmax)
    s["cmd"] = clamp(s["cmd"] + s["vel"] * dt, YAW_MIN, YAW_MAX)
    s["cmd"] = clamp(s["cmd"], cur_anim - MAX_SERVO_LEAD, cur_anim + MAX_SERVO_LEAD)


class Kalman:
    """CvKalman1D from face_tracker_math.h."""

    def __init__(self):
        self.init, self.p, self.v, self.t = False, 0.0, 0.0, 0.0

    def start(self, z, r, t, vstd):
        self.p, self.v, self.P00, self.P01, self.P11, self.t, self.init = z, 0.0, r * r, 0.0, vstd * vstd, t, True

    def update(self, z, r, t, q, vstd, vmax, gate):
        if not self.init:
            self.start(z, r, t, vstd)
            return
        dt = clamp(t - self.t, 0.0, 0.5)
        self.p += self.v * dt
        self.P00 += dt * (2 * self.P01 + dt * self.P11) + q * dt ** 3 / 3
        self.P01 += dt * self.P11 + q * dt * dt / 2
        self.P11 += q * dt
        self.t = t
        res = z - self.p
        if abs(res) > gate:
            self.start(z, r, t, vstd)
            return
        S = self.P00 + r * r
        K0, K1 = self.P00 / S, self.P01 / S
        self.p += K0 * res
        self.v = clamp(self.v + K1 * res, -vmax, vmax)
        p00, p01 = self.P00, self.P01
        self.P00, self.P01, self.P11 = (1 - K0) * p00, (1 - K0) * p01, self.P11 - K1 * p01

    def extrap(self, t, hold, tau, v=None):
        v = self.v if v is None else v
        if t <= hold:
            return self.p + v * t
        return self.p + v * (hold + tau * (1 - math.exp(-(t - hold) / max(tau, 1e-3))))

    def vel_at(self, t, hold, tau, v=None):
        v = self.v if v is None else v
        return v if t <= hold else v * math.exp(-(t - hold) / max(tau, 1e-3))


# ------------------------------------------------------------------ controllers
@dataclass
class Cfg:
    name: str = "kalman"
    mode: str = "kf"              # "legacy" or "kf"
    omega: float = 8.4
    zeta: float = 0.9
    amax: float = 3600.0
    rmax: float = 1600.0
    kf_q: float = 6.0e5
    kf_r: float = 20.0
    ff_gain: float = 1.0
    lookahead: float = 0.05
    coast_hold: float = 0.25
    coast_tau: float = 0.35
    edge_push: float = 120.0
    gate: bool = True             # image-confirmed velocity gate (kalmanAim)
    reversal_cut: bool = True
    cap_lag: float = 0.025        # firmware's assumed frame-done -> exposure midpoint lag
    vel_deadband: float = 0.0     # |v| below this is treated as 0 in the aim (tenths/s)
    hold_dz: float = 0.0          # KF: keep the neck still while |err| < this and the face is slow (norm)
    lead_gain: float = 0.7        # legacy: age feed-forward
    adapt_boost: float = 1.0      # legacy: gain scheduling on image offset (firmware adapt_boost)
    edge_coast_tau: float = 0.09  # legacy: coast tau after an edge exit (firmware edge_coast_tau)


FRESH, COAST_END, HOLD_END = 0.42, 0.62, 1.00
SETTLE_X, BREAKOUT_X, FAST_BREAKOUT = 0.032, 0.068, 0.115


class Tracker:
    def __init__(self, c: Cfg):
        self.c = c
        self.s = {"cmd": 0.0, "vel": 0.0}
        self.est = 0.0                      # firmware's modelled physical pose
        self.hist = []                      # (t, est) pose history
        self.kf = Kalman()
        self.last_err = 0.0
        self.anchored = False
        self.settle = 0
        self.last_seen = None
        self.seq = 0
        # legacy state
        self.wf = OneEuro(1.5, 0.035, 1.4)
        self.fx = OneEuro(1.6, 0.24, 1.4)
        self.tgt = {"pos": 0.0, "vel": 0.0}
        self.has_target = False
        self.prev_cap = 0.0
        self.last_cap_t = None
        self.last_rx = None
        self.filt_err = 0.0
        self.last_det_t = None

    def pose_at(self, t):
        h = self.hist
        if not h:
            return self.est
        if t <= h[0][0]:
            return h[0][1]
        for i in range(len(h) - 1, 0, -1):
            if h[i - 1][0] <= t <= h[i][0]:
                (t0, a), (t1, b) = h[i - 1], h[i]
                return a + (b - a) * ((t - t0) / (t1 - t0) if t1 > t0 else 0)
        return h[-1][1]

    def on_detection(self, t_now, cap_t, err):
        """Vision result arrives (firmware: snap with new vision_seq)."""
        self.seq += 1
        self.last_seen = t_now
        c = self.c
        if c.mode == "legacy":
            ddt = 0.055 if self.last_det_t is None else clamp(t_now - self.last_det_t, 0.01, 0.25)
            if self.last_det_t is not None and t_now - self.last_det_t > 0.6:
                self.fx.reset()
            self.last_det_t = t_now
            self.filt_err = self.fx.filter(err * FOV_X, ddt) / FOV_X
        self.raw_err = err
        self.cap_t = cap_t
        if c.mode == "kf":
            cap_pose = self.pose_at(cap_t)
            if self.kf.init and cap_t - self.kf.t > 0.8:
                self.kf.init = False
            self.kf.update(clamp(cap_pose + err * FOV10, YAW_MIN, YAW_MAX), c.kf_r, cap_t, c.kf_q, 300, 1500, 300)
            if c.reversal_cut and err * self.kf.v < 0 and abs(err) > 0.06:
                self.kf.v *= 0.4
            self.last_err = err
            self.new_meas = True
        else:
            self.new_meas = True

    def kalman_aim(self, t_since):
        c, kf = self.c, self.kf
        v = kf.v
        if c.gate:
            v *= clamp(abs(self.last_err) / 0.08, 0, 1) if v * self.last_err > 0 else 0.0
        if abs(v) < c.vel_deadband:
            v = 0.0
        t = clamp(t_since, 0, 1.5)
        now = kf.extrap(t, c.coast_hold, c.coast_tau, v)
        lead = clamp(kf.extrap(t + c.lookahead, c.coast_hold, c.coast_tau, v) - now, -250, 250)
        push = 0.0
        if t > 0.2 and abs(self.last_err) > 0.28:
            push = math.copysign(c.edge_push * clamp((t - 0.2) / 0.25, 0, 1), self.last_err)
        return clamp(now + lead + push, YAW_MIN, YAW_MAX), kf.vel_at(t, c.coast_hold, c.coast_tau, v)

    def step(self, t, phys_anim):
        """One control tick. Returns the commanded yaw."""
        c, s = self.c, self.s
        since = 999 if self.last_seen is None else t - self.last_seen
        fresh, coast = since <= FRESH, FRESH < since < COAST_END
        if fresh:
            err = self.raw_err if c.mode == "kf" else self.filt_err
            outside = abs(err) > BREAKOUT_X or abs(self.raw_err) > FAST_BREAKOUT
            if self.anchored and outside:
                self.anchored, self.settle, self.has_target = False, 0, False
            if not self.anchored:
                if c.mode == "kf":
                    if self.kf.init:
                        aim, av = self.kalman_aim(t - self.kf.t)
                        if c.hold_dz > 0 and abs(self.raw_err) < c.hold_dz and abs(av) < 60:
                            aim, av = s["cmd"], 0.0
                        self.aim = aim
                        step_pursuit(aim, av * c.ff_gain, s, c.omega, c.zeta, c.amax, c.rmax, phys_anim, DT)
                else:
                    if getattr(self, "new_meas", False):
                        self.new_meas = False
                        cap = self.pose_at(self.cap_t)
                        vis_dt = clamp(self.cap_t - self.last_cap_t, 0.02, 0.35) if self.last_cap_t else 0.08
                        reset = not self.has_target
                        step_world_target_axis(cap, cap if reset else self.prev_cap, self.raw_err, FOV10, YAW_MIN,
                                               YAW_MAX, vis_dt, True, s["vel"], 0.014, reset, 950, 35, self.wf,
                                               self.tgt)
                        self.prev_cap, self.has_target, self.last_cap_t, self.last_rx = cap, True, self.cap_t, t
                    if self.has_target:
                        age = clamp(t - self.last_rx, 0, 0.10)
                        eff = clamp(self.tgt["pos"] + self.tgt["vel"] * age * c.lead_gain, YAW_MIN, YAW_MAX)
                        self.aim = eff
                        b = 1.0 + clamp((abs(self.raw_err) - 0.10) / 0.15, 0, 1) * (max(c.adapt_boost, 1.0) - 1.0)
                        step_pursuit(eff, 0.0, s, c.omega * b, c.zeta, c.amax * b * b, c.rmax, phys_anim, DT, ff=False)
                # settle -> anchor (firmware: in_settle_box && servo_settled for 3 ticks)
                tgt = self.kf.p if c.mode == "kf" else self.tgt["pos"]
                if abs(err) <= SETTLE_X and abs(self.raw_err) <= SETTLE_X * 1.35 and abs(s["vel"]) < 45 \
                        and abs(tgt - s["cmd"]) < 12:
                    self.settle += 1
                    if self.settle >= 3:
                        self.anchored, s["vel"] = True, 0.0
                else:
                    self.settle = 0
        elif coast:
            if c.mode == "kf" and self.kf.init:
                self.anchored = False
                aim, av = self.kalman_aim(t - self.kf.t)
                step_pursuit(aim, av * c.ff_gain, s, c.omega, c.zeta, c.amax, c.rmax, phys_anim, DT)
            else:
                self.has_target = False
                tau = c.edge_coast_tau if (abs(self.raw_err) > 0.25 and self.raw_err * s["vel"] > 0) else 0.09
                s["vel"] *= math.exp(-DT / tau)
                s["cmd"] = clamp(s["cmd"] + s["vel"] * DT, YAW_MIN, YAW_MAX)
        else:
            s["vel"] = 0.0
            self.has_target = False
        # firmware pose observer (stepPhysicalServoModel, tau 52 ms)
        a = 1 - math.exp(-DT / 0.052)
        self.est += clamp((s["cmd"] - self.est) * a, -2200 * DT, 2200 * DT)
        self.hist.append((t, self.est))
        if len(self.hist) > 40:
            self.hist.pop(0)
        return s["cmd"]


# ------------------------------------------------------------------ world + robot model
@dataclass
class World:
    frame_period: float = 0.073   # measured ~13.7 fps
    infer: float = 0.035          # detection time after the frame is dequeued
    true_lag: float = 0.040       # real frame-done -> exposure midpoint (firmware assumes cap_lag)
    noise_deg: float = 0.6        # detection jitter
    miss: float = 0.04            # random misses
    blur_speed: float = 60.0      # deg/s relative speed where blur starts to cost detections
    half_frame: float = 19.0      # face centre must be within this of the image centre to be detected
    servo_tau: float = 0.065      # real servo lag (firmware models 52 ms)
    servo_rate: float = 2200.0    # tenths/s


def scenario(name):
    """World yaw of the face (deg) over time; returns (duration, f(t))."""
    if name == "still":
        return 8.0, lambda t: 10.0 + 0.4 * math.sin(2 * math.pi * 0.3 * t)
    if name == "center":   # sitting still, head starts 10 deg off: must re-center and then stay quiet
        return 8.0, lambda t: 10.0 + 0.3 * math.sin(2 * math.pi * 0.2 * t)
    if name == "slow":
        return 12.0, lambda t: 25.0 * math.sin(2 * math.pi * t / 6.0)
    if name == "walk":
        return 6.0, lambda t: clamp(-45 + 30.0 * t, -45, 45)

    def swings(fast):
        # 40 deg head moves: 0.6 s (~125 deg/s peak) or 1.2 s (~60 deg/s peak), 1.5 s pauses
        pts, dur = [(-20, 20), (20, -20), (-20, 15), (15, -20)], (0.6 if fast else 1.2)

        def f(t):
            t0 = 1.0
            pos = -20.0
            for a, b in pts:
                if t < t0:
                    return pos
                if t < t0 + dur:
                    u = (t - t0) / dur
                    return a + (b - a) * (10 * u ** 3 - 15 * u ** 4 + 6 * u ** 5)   # minimum jerk
                pos, t0 = b, t0 + dur + 1.5
            return pos
        return f
    if name == "fast":
        return 10.0, swings(True)
    if name == "medium":
        return 12.0, swings(False)
    raise ValueError(name)


def run(cfg: Cfg, scen: str, w: World, seed=1, trace=False):
    rnd = random.Random(seed)
    dur, face = scenario(scen)
    tr = Tracker(cfg)
    phys = face(0) * 10.0 - (100.0 if scen == "center" else 0.0)  # start on (or 10 deg off) the face
    tr.s["cmd"] = tr.est = phys
    tr.hist = [(0.0, phys)]
    phys_hist = [(0.0, phys)]
    pending = []                      # (available_at, cap_t_reported, err)
    next_frame = 0.05
    t = 0.0
    errs, out, path, lost, was_seen, rows = [], 0, 0.0, 0, False, []

    def phys_at(tq):
        for i in range(len(phys_hist) - 1, 0, -1):
            if phys_hist[i - 1][0] <= tq <= phys_hist[i][0]:
                (t0, a), (t1, b) = phys_hist[i - 1], phys_hist[i]
                return a + (b - a) * ((tq - t0) / (t1 - t0))
        return phys_hist[0][1]

    while t < dur:
        # camera frame completes; detection result shows up after inference
        if t >= next_frame:
            mid = t - w.true_lag
            off = face(mid) - phys_at(mid) / 10.0
            rel = abs((face(mid + 0.01) - face(mid - 0.01)) / 0.02 - (phys_at(mid + 0.005) - phys_at(mid - 0.015)) / 20.0)
            p_miss = w.miss + clamp((rel - w.blur_speed) / 120.0, 0, 0.8)
            if abs(off) < w.half_frame and rnd.random() > p_miss:
                pending.append((t + w.infer, t - cfg.cap_lag, (off + rnd.gauss(0, w.noise_deg)) / FOV_X))
            next_frame += w.frame_period
        while pending and pending[0][0] <= t:
            _, cap_t, err = pending.pop(0)
            tr.on_detection(t, cap_t, err)
        cmd = tr.step(t, phys)
        # servo: first-order lag + rate limit
        a = 1 - math.exp(-DT / w.servo_tau)
        prev = phys
        phys += clamp((cmd - phys) * a, -w.servo_rate * DT, w.servo_rate * DT)
        path += abs(phys - prev) / 10.0
        phys_hist.append((t, phys))
        if len(phys_hist) > 60:
            phys_hist.pop(0)
        e = face(t) - phys / 10.0
        errs.append(e)
        if abs(e) > w.half_frame:
            out += 1
        seen = tr.last_seen is not None and t - tr.last_seen <= FRESH
        if was_seen and not seen:
            lost += 1
        was_seen = seen
        if trace:
            rows.append((t, face(t), phys / 10.0, getattr(tr, "aim", 0) / 10.0))
        t += DT
    n = len(errs)
    settled = errs[int(n * 0.3):]
    res = dict(rms=math.sqrt(sum(e * e for e in errs) / n), max=max(abs(e) for e in errs),
               out=100.0 * out / n, lost=lost, path=path,
               jitter=math.sqrt(sum((e - sum(settled) / len(settled)) ** 2 for e in settled) / len(settled)))
    return (res, rows) if trace else res


LEGACY = Cfg(name="gaze (original)", mode="legacy", zeta=1.12, lookahead=0.0)
KF_V1 = Cfg(name="kalman v1 (flashed)", kf_q=6.0e5, kf_r=20.0, edge_push=120.0, lookahead=0.05)


WORLDS = {
    "nominal": World(),
    "laggy": World(servo_tau=0.10, true_lag=0.060, noise_deg=1.0),      # slower servo, worse timing, noisier
    "noisy": World(noise_deg=1.5, miss=0.10),
}
SCENS = ["center", "still", "slow", "medium", "fast", "walk"]


def score(cfg, worlds=WORLDS, scens=SCENS, seeds=(1, 2, 3)):
    """Lower is better: tracking error, losses, and needless head motion when the face is still."""
    tot = 0.0
    for w in worlds.values():
        for sc in scens:
            for sd in seeds:
                r = run(cfg, sc, w, seed=sd)
                tot += r["rms"] + 4.0 * r["lost"] + 2.0 * r["out"] / 10.0
                if sc in ("still", "center"):
                    tot += 0.05 * r["path"]
    return tot / (len(worlds) * len(seeds))


def table(cfgs, scens, w, seeds=(1, 2, 3)):
    print(f"{'controller':28s} {'scenario':8s} {'rms°':>6s} {'max°':>6s} {'out%':>6s} {'lost':>5s} {'jit°':>6s} {'path°':>7s}")
    for c in cfgs:
        for sc in scens:
            rs = [run(c, sc, w, seed=s) for s in seeds]
            avg = {k: sum(r[k] for r in rs) / len(rs) for k in rs[0]}
            print(f"{c.name:28s} {sc:8s} {avg['rms']:6.2f} {avg['max']:6.1f} {avg['out']:6.1f} {avg['lost']:5.1f} "
                  f"{avg['jitter']:6.2f} {avg['path']:7.0f}")
        print()


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--plot", help="scenario to plot")
    a = ap.parse_args()
    for wn, w in WORLDS.items():
        print("==", wn)
        table([LEGACY, KF_V1], SCENS, w)
    for c in (LEGACY, KF_V1):
        print(f"score {c.name}: {score(c):.1f}")
    if a.plot:
        import matplotlib.pyplot as plt
        for c in (LEGACY, KF_V1):
            _, rows = run(c, a.plot, w, trace=True)
            t = [r[0] for r in rows]
            plt.plot(t, [r[2] for r in rows], label=f"head: {c.name}")
        plt.plot(t, [r[1] for r in rows], "k--", label="face")
        plt.legend(); plt.ylabel("yaw (deg)"); plt.xlabel("s")
        plt.savefig(f"track_sim_{a.plot}.png", dpi=120)
        print("saved", f"track_sim_{a.plot}.png")
