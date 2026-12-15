"""method.py - what a method is, and the limits a campaign puts on it.

A method is a gradient timetable and a column temperature:

    {"gradient": [{"time_min": 0, "pct_b": 5}, {"time_min": 20, "pct_b": 95}],
     "temperature_c": 40}

The timetable is a list of nodes joined by straight lines, the way a pump
programme is keyed in. One segment is a plain ramp; a campaign may allow more,
which gives holds, steps and bent gradients without another parameterisation.

The limits are chosen when the campaign is created and stay with it. They are
the only thing that stands between a proposal and the instrument, so ``check``
is the one gate: the model's proposals and the analyst's own methods both go
through it, and nothing that fails it is ever shown as a method to run.
"""
from __future__ import annotations

from typing import Any, Mapping

DEFAULT_LIMITS: dict[str, Any] = {
    "start_b": [2.0, 40.0],        # %B at 0 min
    "end_b": [10.0, 100.0],        # %B at the last node
    "duration_min": [10.0, 30.0],  # time of the last node
    "temperature_c": [25.0, 60.0],
    "max_segments": 3,
    "step_b": 1.0,                 # the pump is keyed in whole %B
    "step_time": 0.5,
    "step_temp": 1.0,
}

_RANGES = ("start_b", "end_b", "duration_min", "temperature_c")
_TOL = 1e-9


def _num(x: Any, what: str) -> float:
    try:
        v = float(x)
    except (TypeError, ValueError):
        raise ValueError(f"{what} must be a number, got {x!r}")
    if v != v or v in (float("inf"), float("-inf")):
        raise ValueError(f"{what} must be finite")
    return v


def clean_limits(raw: Mapping[str, Any] | None) -> dict[str, Any]:
    """Defaults filled in, numbers coerced, and the limits themselves checked."""
    lim = {k: (list(v) if isinstance(v, list) else v) for k, v in DEFAULT_LIMITS.items()}
    for k, v in (raw or {}).items():
        if k in _RANGES:
            lo, hi = _num(v[0], f"{k} lower"), _num(v[1], f"{k} upper")
            lim[k] = [lo, hi]
        elif k == "max_segments":
            lim[k] = int(_num(v, k))
        elif k in ("step_b", "step_time", "step_temp"):
            lim[k] = _num(v, k)
    for k in _RANGES:
        lo, hi = lim[k]
        if lo > hi:
            raise ValueError(f"{k}: the lower limit {lo:g} is above the upper limit {hi:g}")
    if not (0 <= lim["start_b"][0] and lim["end_b"][1] <= 100):
        raise ValueError("%B limits must lie between 0 and 100")
    if lim["start_b"][0] > lim["end_b"][1]:
        raise ValueError("the lowest start %B is above the highest final %B: no gradient fits")
    if lim["duration_min"][0] <= 0:
        raise ValueError("the shortest gradient must be longer than 0 min")
    if not 1 <= lim["max_segments"] <= 6:
        raise ValueError("segments must be between 1 and 6")
    for k in ("step_b", "step_time", "step_temp"):
        if lim[k] <= 0:
            raise ValueError(f"{k} must be above 0")
    return lim


def _snap(v: float, step: float) -> float:
    return round(round(v / step) * step, 6)


def normalise(limits: Mapping[str, Any], proposal: Mapping[str, Any]) -> dict[str, Any]:
    """A proposal as the instrument will be keyed: rounded to the campaign's steps, nodes in time order.

    Rounding is not correction. A value outside the limits stays outside and
    ``check`` rejects it, so the model is told rather than silently overruled.
    """
    nodes = proposal.get("gradient")
    if not isinstance(nodes, list) or len(nodes) < 2:
        raise ValueError("the gradient needs at least two nodes: a start and an end")
    out = []
    for i, n in enumerate(nodes):
        if not isinstance(n, Mapping):
            raise ValueError(f"gradient node {i + 1} must have time_min and pct_b")
        out.append({"time_min": _snap(_num(n.get("time_min"), f"node {i + 1} time_min"), limits["step_time"]),
                    "pct_b": _snap(_num(n.get("pct_b"), f"node {i + 1} pct_b"), limits["step_b"])})
    out.sort(key=lambda n: n["time_min"])
    # A node that lies on the line joining its neighbours changes nothing the pump does.
    slim = [out[0]]
    for i in range(1, len(out) - 1):
        a, b, c = slim[-1], out[i], out[i + 1]
        if c["time_min"] - a["time_min"] > _TOL:
            on_line = a["pct_b"] + (c["pct_b"] - a["pct_b"]) * (b["time_min"] - a["time_min"]) / (c["time_min"] - a["time_min"])
            if abs(on_line - b["pct_b"]) < 1e-6:
                continue
        slim.append(b)
    slim.append(out[-1])
    T = _snap(_num(proposal.get("temperature_c"), "temperature_c"), limits["step_temp"])
    return {"gradient": slim, "temperature_c": T}


def check(limits: Mapping[str, Any], method: Mapping[str, Any]) -> tuple[bool, str]:
    """THE feasibility gate. Returns (ok, every reason it is not)."""
    g = method["gradient"]
    msgs: list[str] = []
    if abs(g[0]["time_min"]) > _TOL:
        msgs.append(f"the first node must be at 0 min, not {g[0]['time_min']:g}")
    n_seg = len(g) - 1
    if n_seg > limits["max_segments"]:
        msgs.append(f"{n_seg} segments, at most {limits['max_segments']} allowed")
    for a, b in zip(g, g[1:]):
        if b["time_min"] - a["time_min"] < limits["step_time"] - _TOL:
            msgs.append(f"nodes at {a['time_min']:g} and {b['time_min']:g} min are closer than {limits['step_time']:g} min")
        if b["pct_b"] < a["pct_b"] - _TOL:
            msgs.append(f"%B falls from {a['pct_b']:g} to {b['pct_b']:g} at {b['time_min']:g} min; it may hold or rise, not fall")
    lo, hi = limits["start_b"]
    if not lo - _TOL <= g[0]["pct_b"] <= hi + _TOL:
        msgs.append(f"start %B {g[0]['pct_b']:g} is outside {lo:g} to {hi:g}")
    lo, hi = limits["end_b"]
    if not lo - _TOL <= g[-1]["pct_b"] <= hi + _TOL:
        msgs.append(f"final %B {g[-1]['pct_b']:g} is outside {lo:g} to {hi:g}")
    lo, hi = limits["duration_min"]
    if not lo - _TOL <= g[-1]["time_min"] <= hi + _TOL:
        msgs.append(f"gradient length {g[-1]['time_min']:g} min is outside {lo:g} to {hi:g} min")
    lo, hi = limits["temperature_c"]
    if not lo - _TOL <= method["temperature_c"] <= hi + _TOL:
        msgs.append(f"temperature {method['temperature_c']:g} °C is outside {lo:g} to {hi:g} °C")
    return (not msgs, "; ".join(msgs) or "ok")


def require(limits: Mapping[str, Any], proposal: Mapping[str, Any]) -> dict[str, Any]:
    m = normalise(limits, proposal)
    ok, msg = check(limits, m)
    if not ok:
        raise ValueError(f"this method is outside the campaign's limits: {msg}")
    return m


def key(method: Mapping[str, Any]) -> tuple:
    """Two methods with the same key are the same injection."""
    return (tuple((round(n["time_min"], 4), round(n["pct_b"], 4)) for n in method["gradient"]),
            round(method["temperature_c"], 4))


def is_isocratic(method: Mapping[str, Any]) -> bool:
    b = [n["pct_b"] for n in method["gradient"]]
    return max(b) - min(b) < 1e-6


def gradient_table(method: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The instrument view: what the analyst keys into the pump."""
    g = method["gradient"]
    iso = is_isocratic(method)
    rows = []
    for k, n in enumerate(g):
        if k == 0:
            phase = "Start"
        elif k == len(g) - 1:
            phase = "End of hold (isocratic)" if iso else "End of gradient"
        else:
            phase = f"Node {k}"
        if k > 0 and not iso and abs(n["pct_b"] - g[k - 1]["pct_b"]) < 1e-6:
            phase += " (hold)"
        rows.append({"time_min": n["time_min"], "pct_b": n["pct_b"], "phase": phase})
    return rows


def describe(method: Mapping[str, Any]) -> str:
    """One line, the same wording in the prompt, the log and the interface."""
    g = method["gradient"]
    if len(g) == 2:
        if is_isocratic(method):
            body = f"isocratic {g[0]['pct_b']:g} %B for {g[1]['time_min']:g} min"
        else:
            body = f"{g[0]['pct_b']:g} to {g[1]['pct_b']:g} %B in {g[1]['time_min']:g} min"
    else:
        body = ", ".join(f"{n['time_min']:g} min {n['pct_b']:g} %B" for n in g)
    return f"{body}, {method['temperature_c']:g} °C"


def limits_text(limits: Mapping[str, Any]) -> str:
    """The limits as the model is told them."""
    ms = limits["max_segments"]
    seg = ("one linear segment: two nodes, the start at 0 min and the end" if ms == 1 else
           f"1 to {ms} linear segments, written as {2} to {ms + 1} nodes (time_min, pct_b) with the first node at 0 min; "
           f"a segment may be a hold (same %B at both ends)")
    def rng(k: str, unit: str) -> str:
        lo, hi = limits[k]
        return f"fixed at {lo:g} {unit}" if abs(hi - lo) < 1e-9 else f"{lo:g} to {hi:g} {unit}"
    return "\n".join([
        f"- gradient: {seg}",
        f"- %B at 0 min: {rng('start_b', '%B')}",
        f"- %B at the last node: {rng('end_b', '%B')}; %B never falls along the gradient",
        f"- time of the last node (gradient length): {rng('duration_min', 'min')}",
        f"- column temperature: {rng('temperature_c', '°C')}",
        f"- values are keyed in steps of {limits['step_b']:g} %B, {limits['step_time']:g} min and "
        f"{limits['step_temp']:g} °C; anything finer is rounded, and nodes must be at least "
        f"{limits['step_time']:g} min apart",
    ])


def program(method: Mapping[str, Any], wash_pct_b: float | None = None, wash_ramp_min: float = 0.5,
            wash_hold_min: float = 0.0) -> list[dict[str, float]]:
    """The whole pump programme of one injection: the method's gradient, then an optional column wash.

    The gradient is what the model proposes and what the limits gate. The wash
    is the same for every run of a campaign, so it is a setting of the
    instrument, not a part of the method: a ramp of ``wash_ramp_min`` to
    ``wash_pct_b`` after the last node and a hold of ``wash_hold_min`` there.
    A wash below the gradient's final %B becomes a hold at that final %B.
    Re-equilibration is not here: it happens before the next injection, at the
    first node's %B.
    """
    nodes = [{"time_min": float(n["time_min"]), "pct_b": float(n["pct_b"])} for n in method["gradient"]]
    if wash_pct_b is not None:
        wash = _num(wash_pct_b, "wash %B")
        ramp, hold = _num(wash_ramp_min, "wash ramp"), _num(wash_hold_min, "wash hold")
        if not 0 <= wash <= 100:
            raise ValueError("the wash %B must lie between 0 and 100")
        if ramp < 0 or hold < 0:
            raise ValueError("the wash ramp and hold cannot be negative")
        t, b = nodes[-1]["time_min"], nodes[-1]["pct_b"]
        if wash > b + 1e-6 and ramp > 0:
            t = round(t + ramp, 6)
            b = wash
            nodes.append({"time_min": t, "pct_b": b})
        if hold > 0:
            nodes.append({"time_min": round(t + hold, 6), "pct_b": b})
    for a, b in zip(nodes, nodes[1:]):
        if b["time_min"] <= a["time_min"]:
            raise ValueError("the pump programme's times must increase")
    if any(not 0 <= n["pct_b"] <= 100 for n in nodes):
        raise ValueError("the pump programme's %B must lie between 0 and 100")
    return nodes
