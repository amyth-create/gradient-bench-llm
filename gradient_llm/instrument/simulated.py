"""simulated.py - an instrument that is not there, for the tests and for ``--demo``.

It takes a run the way the real driver does, lets ``seconds_per_min`` of wall
time pass for every minute of pump programme, and then hands back a trace
computed from the programme with the linear solvent strength model: seven
made-up compounds, Gaussian peaks, a little noise. A longer or shallower
gradient really does pull the peaks apart, so the loop can be clicked through
with a stand-in model and something still happens.

It is NOT a chromatograph. Every trace it writes says SIMULATED in its first
line, and the page says so while it is selected.

It keeps nothing in memory that matters: a run is described entirely by the
handle ``submit`` returned, so the simulated run survives a restart exactly
the way a real one does.
"""
from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Mapping, Sequence

import numpy as np

from .base import InstrumentError, write_export

#: (ln k in pure A at 40 °C, solvent strength S, peak height in mAU) of the made-up compounds
COMPOUNDS = [(1.6, 6.0, 90), (3.4, 8.5, 140), (4.4, 9.0, 60), (4.7, 9.6, 110), (6.3, 11.0, 75), (6.6, 11.2, 95),
             (8.8, 13.0, 120)]
T0_MIN = 0.6                    # column dead time
DWELL_MIN = 0.4                 # the gradient reaches the column this much later
PLATES = 9000
RATE_HZ = 5.0


def _pct_b(program: Sequence[Mapping[str, float]], t: np.ndarray) -> np.ndarray:
    return np.interp(t, [n["time_min"] for n in program], [n["pct_b"] for n in program])


def chromatogram(program: Sequence[Mapping[str, float]], temperature_c: float, seed: int = 0):
    """Time (min) and signal (mAU) of one simulated injection."""
    t_end = float(program[-1]["time_min"])
    dt = 0.002
    grid = np.arange(0.0, t_end + dt, dt)
    phi = _pct_b(program, np.clip(grid - DWELL_MIN, 0.0, None)) / 100.0
    t = np.arange(0.0, t_end + 1e-9, 1.0 / (60.0 * RATE_HZ))
    rng = np.random.default_rng(seed)
    y = 2.0 + 0.004 * _pct_b(program, np.clip(t - DWELL_MIN - T0_MIN, 0.0, None)) * 10 + rng.normal(0.0, 0.15, t.size)
    y += 40.0 * np.exp(-0.5 * ((t - T0_MIN) / 0.03) ** 2)                       # the solvent front
    for ln_kw, s, height in COMPOUNDS:
        k = np.exp(ln_kw - 0.02 * (temperature_c - 40.0) * (1 + ln_kw / 6) - s * phi)
        travelled = np.cumsum(dt / (T0_MIN * k))                               # fraction of the column behind the band
        i = int(np.searchsorted(travelled, 1.0))
        if i >= grid.size:
            continue                                                           # still on the column at the end
        tr = grid[i] + T0_MIN
        sigma = T0_MIN * (1.0 + k[i]) / np.sqrt(PLATES) + 0.012
        if tr < t_end:
            y += height * (0.05 / sigma) * np.exp(-0.5 * ((t - tr) / sigma) ** 2)
    return t, y


class Simulated:
    name = "simulated"

    def __init__(self, seconds_per_min: float = 1.0, fail: str = ""):
        self.seconds_per_min = float(seconds_per_min)
        self.fail = fail                 # "submit" | "run" | "fetch": for the tests
        self.aborted: set[str] = set()
        self.submitted: list[dict[str, Any]] = []

    def preflight(self, cfg: Mapping[str, Any]) -> dict[str, Any]:
        return {"user": "simulated", "simulated": True,
                "instrument": {"name": "Simulated HPLC", "connection": "Completed", "run_state": "Idle",
                               "controlled": False, "user_with_control": ""},
                "queue": {"state": "Idle", "items": []}}

    def submit(self, cfg: Mapping[str, Any], job: Mapping[str, Any]) -> dict[str, Any]:
        if self.fail == "submit":
            raise InstrumentError("The simulated ready check did not let the queue start.", ["Pump: not ready"],
                                  response={"kind": "ready_check"})
        url = f"sim://simulated/{job['sequence_name']}.seq"
        self.submitted.append(dict(job))
        seconds = float(job["program"][-1]["time_min"]) * self.seconds_per_min
        return {"sequence_url": url, "injection_url": f"{url}/1.smp", "method_url": f"{url}/{job['method_name']}.instmeth",
                "applied": {"gradient": [dict(n) for n in job["program"]], "temperature_c": job["temperature_c"],
                            "stop_min": job["program"][-1]["time_min"]},
                "warnings": [], "sim": {"started": time.time(), "seconds": seconds}}

    def status(self, cfg: Mapping[str, Any], handle: Mapping[str, Any]) -> dict[str, Any]:
        sim = handle.get("sim") or {}
        if handle.get("sequence_url") in self.aborted:
            return {"state": "cancelled", "injection": {"status": "Interrupted"}}
        if self.fail == "run":
            return {"state": "failed", "injection": {"status": "Interrupted"},
                    "run_messages": [{"level": "Error", "device": "Pump", "message": "Simulated: upper pressure limit exceeded."}]}
        elapsed = time.time() - float(sim.get("started", 0))
        total = float(sim.get("seconds", 0))
        if elapsed >= total:
            return {"state": "finished", "injection": {"status": "Finished"}}
        minute = elapsed / self.seconds_per_min if self.seconds_per_min > 0 else 0.0
        return {"state": "running", "injection": {"status": "Running"},
                "instrument": {"run_state": "RunningSequenceQueue"},
                "online": {"retention_min": f"{minute:.2f}",
                           "%B": f"{float(_pct_b(handle['program'], np.array([minute]))[0]):.1f}"}}

    def fetch(self, cfg: Mapping[str, Any], handle: Mapping[str, Any], out: Path, header: Sequence[str]) -> dict[str, Any]:
        if self.fail == "fetch":
            raise InstrumentError("The simulated injection recorded several channels. Name the one to read.",
                                  ["UV_VIS_1", "UV_VIS_2"])
        seed = sum(ord(ch) for ch in str(handle.get("sequence_name", ""))) % 9973
        t, y = chromatogram(handle["program"], float(handle["temperature_c"]), seed)
        write_export(out, [("SIMULATED export", "not a measurement"), ("Sequence", str(handle.get("sequence_name", ""))),
                           ("Channel", cfg.get("channel") or "UV_VIS_1")], header, t, y)
        return {"out": str(out), "channel": cfg.get("channel") or "UV_VIS_1", "points": int(t.size)}

    def abort(self, cfg: Mapping[str, Any], handle: Mapping[str, Any]) -> dict[str, Any]:
        self.aborted.add(str(handle.get("sequence_url")))
        return {"stopped": True, "removed": 1}
