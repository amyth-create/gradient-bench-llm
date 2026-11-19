"""demo.py - a stand-in for the deployment, for trying the interface with no key and no tokens.

    python -m gradient_llm.api.app --demo

It is NOT a model and it does not develop methods. Proposals are a fixed walk
through the limits; readings come from counting local maxima in the export it
is sent. The page says so on every screen while it is on. It exists so the
loop can be clicked through, and so the tests can run the whole engine offline.
"""
from __future__ import annotations

import re

import numpy as np

from . import trace as T
from .llm import Reply

_LIMIT = re.compile(r"- (%B at 0 min|%B at the last node|time of the last node \(gradient length\)|column temperature): "
                    r"(?:fixed at ([\d.]+)|([\d.]+) to ([\d.]+))")
_EXPORT = re.compile(r"===== EXPORT OF RUN (\d+) \([^)]*\) BEGINS =====\n(.*?)\n===== EXPORT OF RUN \1 ENDS =====", re.S)


def _limits(text: str) -> dict[str, tuple[float, float]]:
    out = {}
    for name, fixed, lo, hi in _LIMIT.findall(text):
        out[name] = (float(fixed), float(fixed)) if fixed else (float(lo), float(hi))
    return out


def _count(text: str) -> dict:
    lines = [l for l in text.split("\n") if not l.startswith("[harness note:")]
    tr = T.parse("\n".join(lines))
    t, y = tr.t, tr.y - np.percentile(tr.y, 5)
    k = max(3, t.size // 400)
    ys = np.convolve(y, np.ones(k) / k, mode="same")
    floor = 0.03 * ys.max()
    idx = [i for i in range(2, t.size - 2) if ys[i] > floor and ys[i] >= ys[i - 1] and ys[i] > ys[i + 1]
           and ys[i] >= ys[max(0, i - 3 * k):i + 3 * k].max() and t[i] > 0.02 * t[-1]]
    peaks = []
    for a, i in enumerate(idx):
        valley_r = ys[i:idx[a + 1]].min() if a + 1 < len(idx) else 0.0
        valley_l = ys[idx[a - 1]:i].min() if a > 0 else 0.0
        worst = max(valley_l, valley_r) / max(ys[i], 1e-12)
        peaks.append({"time_min": round(float(t[i]), 2),
                      "state": "resolved" if worst < 0.05 else "partial" if worst < 0.5 else "fused"})
    return {"n": len(peaks), "peaks": peaks, "resolved": sum(p["state"] == "resolved" for p in peaks)}


def demo_asker():
    def ask(messages, name, schema, *, reasoning_effort="", max_completion_tokens=16384) -> Reply:
        user = messages[-1]["content"]
        if name == "connection_check":
            return Reply({"ready": True}, 20, 5, 0.1, "offline-demo")
        if name == "method_proposal":
            lim = _limits(user)
            n = int(re.search(r"Propose run (\d+)\.", user).group(1))
            (s0, s1), (e0, e1) = lim["%B at 0 min"], lim["%B at the last node"]
            (d0, d1), (t0, t1) = lim["time of the last node (gradient length)"], lim["column temperature"]
            f = ((n - 1) * 0.37) % 1.0
            start = s0 + (s1 - s0) * (0.1 + 0.5 * f)
            end = max(start + 10, e1 - (e1 - e0) * 0.45 * f)
            dur = d0 + (d1 - d0) * (1 - 0.6 * f)
            temp = t0 + (t1 - t0) * (0.4 + 0.5 * f)
            data = {"gradient": [{"time_min": 0, "pct_b": start}, {"time_min": dur, "pct_b": min(end, e1)}],
                    "temperature_c": temp,
                    "rationale": "Offline demo: a fixed walk through the limits, not a model's judgement.",
                    "expectation": "Offline demo: no expectation."}
            return Reply(data, len(user) // 2, 60, 0.4, "offline-demo")
        exports = _EXPORT.findall(user)
        new = _count(exports[-1][1])
        data = {"summary": f"Offline demo reading: {new['n']} local maxima above 3 % of the tallest, "
                           f"{new['resolved']} of them with baseline on both sides. Not a model's reading.",
                "n_peaks": new["n"], "peaks": new["peaks"], "unresolved": [],
                "first_peak_min": new["peaks"][0]["time_min"] if new["peaks"] else 0.0,
                "last_peak_min": new["peaks"][-1]["time_min"] if new["peaks"] else 0.0}
        if "verdict" in schema["properties"]:
            old = _count(exports[0][1])
            a, b = (new["resolved"], new["n"]), (old["resolved"], old["n"])
            data.update(verdict="better" if a > b else "worse" if a < b else "tie", confidence=0.5,
                        reason=f"Offline demo: {a[0]} resolved of {a[1]} against {b[0]} of {b[1]}.")
        return Reply(data, len(user) // 2, 120, 0.6, "offline-demo")
    return ask
