#!/usr/bin/env python3
"""Coordinate-descent search of Kalman controller settings against tools/track_sim.py's score."""
from dataclasses import replace
import track_sim as ts

GRID = {
    "kf_q": [5e4, 1e5, 2e5, 4e5, 6e5],
    "kf_r": [15.0, 25.0, 40.0, 60.0],
    "ff_gain": [0.4, 0.6, 0.8, 1.0],
    "vel_deadband": [0.0, 30.0, 60.0, 100.0],
    "hold_dz": [0.0, 0.02, 0.035],
    "edge_push": [0.0, 60.0, 120.0],
    "lookahead": [0.0, 0.04, 0.08],
    "omega": [7.0, 8.4, 10.0, 12.0],
    "zeta": [0.8, 0.9, 1.0, 1.15],
    "amax": [3600.0, 5000.0, 7000.0],
    "coast_tau": [0.15, 0.35, 0.6],
    "cap_lag": [0.025, 0.04, 0.055],
}

best = replace(ts.KF_V1, name="kalman v2")
best_s = ts.score(best)
print(f"start {best_s:.1f}", flush=True)
for rnd in range(2):
    improved = False
    for k, vals in GRID.items():
        for v in vals:
            if getattr(best, k) == v:
                continue
            c = replace(best, **{k: v})
            s = ts.score(c)
            if s < best_s - 0.05:
                best, best_s, improved = c, s, True
                print(f"  {k}={v} -> {s:.1f}", flush=True)
    if not improved:
        break
print("BEST", best_s)
print({k: getattr(best, k) for k in GRID})
