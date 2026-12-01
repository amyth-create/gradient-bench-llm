"""sim.py - the instrument behind the benchmark: a simulated UHPLC with known compounds.

The benchmark needs chromatograms whose right answer is known. They come from
the compound library of the HPLC Simulator (Boswell, Stoll, Carr et al.,
J. Chem. Educ. 2013, 90, 198; see data/NOTICE.md): measured retention of 21
compounds on a Waters BEH C18 column and 22 on an Agilent Zorbax SB-C18, each
fitted to

    log10 k = log_kw + dH (1/T_ref - 1/T) - S phi          (T in kelvin)

A method (start %B, final %B, gradient time, temperature) gives one retention
time and one width per compound through the linear-solvent-strength closed
form, with the dwell volume and the column dead time of the instrument in
``data/hplcsim.json``. From that table this module builds

    the export   what a detector would write: Gaussian bands on a drifting,
                 noisy baseline with an injection disturbance at the dead time
    the truth    which bands stand as peaks of their own, which are fused, and
                 how good the separation is

Nothing here is used by a campaign. A campaign's traces come from a real
instrument and are never scored; this file exists so that a deployment can be
shown traces where the score is not a matter of opinion.
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

import numpy as np

DATA = Path(__file__).resolve().parent / "data"
KELVIN = 273.15
LN10 = math.log(10.0)

# The detector of the benchmark instrument. Signal is in mAU-like units.
SAMPLING_HZ = 2.5
SCALE = 20.0               # mAU per unit of area / (sigma sqrt(2 pi))
NOISE_SD = 0.15
DRIFT = 6.0                # baseline rise from 0 to 100 %B at the detector
FRONT = (-4.0, 6.0)        # the injection disturbance at the dead time: a dip, then a bump
FRONT_SIGMA = 0.012

# What counts as a peak of its own in the truth.
CLEAR_PROMINENCE = 0.10    # the valley drops at least this fraction below the apex ...
CLEAR_NOISE = 8.0          # ... and this many noise standard deviations
MERGE_RS = 0.40            # two bands closer than this resolution cannot be defended as two peaks
SEPARATED_RS = 1.5         # baseline resolution


@dataclass(frozen=True)
class Instrument:
    t0: float              # column dead time, min
    tD: float              # dwell time, min
    N: float               # plate count
    sigma_ec: float        # extra-column standard deviation, min
    t_end: float           # the run stops here at the latest, min
    T_ref_C: float
    R_target: float
    t_target: float
    w_t: float


@dataclass(frozen=True)
class CompoundSet:
    key: str
    column: str
    names: tuple[str, ...]
    log_kw: np.ndarray
    S: np.ndarray
    dH: np.ndarray
    area: np.ndarray
    optimum: Mapping[str, Any]

    def __len__(self) -> int:
        return len(self.names)


_CACHE: dict[str, Any] = {}


def _library() -> dict[str, Any]:
    if "lib" not in _CACHE:
        _CACHE["lib"] = json.loads((DATA / "hplcsim.json").read_text(encoding="utf-8"))
    return _CACHE["lib"]


def instrument() -> Instrument:
    return Instrument(**_library()["instrument"])


def set_keys() -> list[str]:
    return list(_library()["sets"])


def compounds(key: str) -> CompoundSet:
    s = _library()["sets"][key]
    c = s["compounds"]
    return CompoundSet(key, s["column"], tuple(x["name"] for x in c),
                       np.array([x["log_kw"] for x in c]), np.array([x["S"] for x in c]),
                       np.array([x["dH"] for x in c]), np.array([x["area"] for x in c]), s["optimum"])


# ── retention ───────────────────────────────────────────────────────────────
def as_vector(method: Mapping[str, Any]) -> tuple[float, float, float, float]:
    """(phi0, phi1, tG, T) of a one-segment method as the app writes it."""
    g = method["gradient"]
    if len(g) != 2:
        raise ValueError("the benchmark instrument runs one linear segment: two nodes")
    return g[0]["pct_b"] / 100.0, g[1]["pct_b"] / 100.0, float(g[1]["time_min"]), float(method["temperature_c"])


def as_method(phi0: float, phi1: float, tG: float, T: float) -> dict[str, Any]:
    return {"gradient": [{"time_min": 0.0, "pct_b": round(phi0 * 100.0, 6)},
                         {"time_min": float(tG), "pct_b": round(phi1 * 100.0, 6)}], "temperature_c": float(T)}


def retention(cs: CompoundSet, phi0: float, phi1: float, tG: float, T: float,
              ins: Instrument | None = None) -> tuple[np.ndarray, np.ndarray]:
    """(t_R, sigma) per compound, in the library's compound order. The LSS closed form with dwell."""
    ins = ins or instrument()
    t0, tD = ins.t0, ins.tD
    temp = (1.0 / (ins.T_ref_C + KELVIN) - 1.0 / (T + KELVIN))
    k0 = np.power(10.0, cs.log_kw + cs.dH * temp - cs.S * phi0)
    k1 = np.power(10.0, cs.log_kw + cs.dH * temp - cs.S * phi1)
    b = cs.S * (phi1 - phi0) * t0 / tG
    small = np.abs(b) < 1e-12
    bs = np.where(small, 1.0, b)

    before = t0 * k0 <= tD                                   # out before the gradient reaches it
    A = np.maximum(k0 - tD / t0, 0.0)
    arg = LN10 * bs * A
    mig = np.where(small, t0 * A, t0 * np.log1p(np.where(small, 0.0, arg)) / (LN10 * bs))
    t_in = mig + t0 + tD
    k_in = k0 / (1.0 + np.where(small, 0.0, arg))

    grad_end = tD + tG + t0                                  # still on the column when the gradient ends
    after = (~before) & (t_in > grad_end)
    with np.errstate(over="ignore", invalid="ignore"):
        grown = np.where(small, tG, t0 * np.expm1(np.where(small, 0.0, LN10 * bs * tG / t0)) / (LN10 * bs))
        x_end = np.clip(np.nan_to_num((tD + grown) / (t0 * k0), nan=1.0, posinf=1.0), 0.0, 1.0)
    t_after = grad_end + (1.0 - x_end) * t0 * k1

    t_r = np.where(before, t0 * (1.0 + k0), np.where(after, t_after, t_in))
    k_e = np.where(before, k0, np.where(after, k1, k_in))
    in_gradient = ~before & ~after
    G = np.where(in_gradient, 1.0 - 0.25 * b / (1.0 + b), 1.0)   # band compression
    sigma = np.sqrt((t0 * (1.0 + k_e) * G / math.sqrt(ins.N)) ** 2 + ins.sigma_ec ** 2)
    return t_r, sigma


# ── the export ──────────────────────────────────────────────────────────────
def stop_time(t_r: np.ndarray, sigma: np.ndarray, tG: float, ins: Instrument) -> float:
    """When the recording stops: after the last band and after the programme, at t_end at the latest."""
    seen = t_r <= ins.t_end
    if not seen.all():
        return ins.t_end
    last = int(np.argmax(t_r))
    return float(min(ins.t_end, max(t_r[last] + 10.0 * sigma[last], ins.tD + tG + ins.t0 + 1.0)))


def clean_signal(t: np.ndarray, t_r: np.ndarray, sigma: np.ndarray, area: np.ndarray) -> np.ndarray:
    """The sample's bands alone: no baseline, no noise."""
    y = np.zeros_like(t)
    for mu, s, a in zip(t_r, sigma, area):
        y += SCALE * a / (s * math.sqrt(2.0 * math.pi)) * np.exp(-0.5 * ((t - mu) / s) ** 2)
    return y


def signal(cs: CompoundSet, phi0: float, phi1: float, tG: float, T: float, seed: int = 0,
           ins: Instrument | None = None) -> tuple[np.ndarray, np.ndarray]:
    """The detector signal of one run: bands, drift with %B, the injection disturbance, noise."""
    ins = ins or instrument()
    t_r, sigma = retention(cs, phi0, phi1, tG, T, ins)
    n = int(math.floor(stop_time(t_r, sigma, tG, ins) * 60.0 * SAMPLING_HZ + 1e-9)) + 1
    t = np.arange(n, dtype=float) / (60.0 * SAMPLING_HZ)
    y = clean_signal(t, t_r, sigma, cs.area)
    at_detector = np.clip((t - ins.tD - ins.t0) / tG, 0.0, 1.0)             # the programme, delayed
    y += DRIFT * (phi1 - phi0) * at_detector
    y += FRONT[0] * np.exp(-0.5 * ((t - ins.t0 + 0.02) / FRONT_SIGMA) ** 2)
    y += FRONT[1] * np.exp(-0.5 * ((t - ins.t0 - 0.02) / FRONT_SIGMA) ** 2)
    y += np.random.default_rng(seed).normal(0.0, NOISE_SD, size=n)
    return t, y


def export_text(t: np.ndarray, y: np.ndarray) -> str:
    """The signal as a data system's ASCII export."""
    head = f"Signal: UV 254 nm\nSampling rate: {SAMPLING_HZ:g} Hz\n\nTime (min)\tAbsorbance (mAU)\n"
    return head + "".join(f"{a:.4f}\t{b:.3f}\n" for a, b in zip(t, y))


# ── the truth ───────────────────────────────────────────────────────────────
def _maxima(y: np.ndarray) -> list[int]:
    return [i for i in range(1, y.size - 1) if y[i] > y[i - 1] and y[i] >= y[i + 1]]


def _prominence(y: np.ndarray, i: int) -> float:
    """Height of a maximum above the higher of the two valleys that separate it from taller ground."""
    left = i
    while left > 0 and y[left - 1] <= y[i]:
        left -= 1
    right = i
    while right < y.size - 1 and y[right + 1] <= y[i]:
        right += 1
    lo_l = y[left:i + 1].min() if left > 0 else y[:i + 1].min()
    lo_r = y[i:right + 1].min() if right < y.size - 1 else y[i:].min()
    return float(y[i] - max(lo_l, lo_r))


def _groups(t_r: np.ndarray, sigma: np.ndarray) -> int:
    """Bands a reader could defend as separate: a band starts a new group once it is MERGE_RS from the group's first."""
    n, first = 0, None
    for i in range(t_r.size):
        if first is None or (t_r[i] - t_r[first]) / (2.0 * (sigma[i] + sigma[first])) >= MERGE_RS:
            n, first = n + 1, i
    return n


def evaluate(cs: CompoundSet, phi0: float, phi1: float, tG: float, T: float,
             ins: Instrument | None = None) -> dict[str, Any]:
    """Everything known about one run that the model is not told.

    ``clear`` are the apexes that stand as peaks of their own in the noise-free
    signal: the valley on each side drops at least CLEAR_PROMINENCE of the apex
    and far out of the noise. ``n_groups`` is the most a reader could defend:
    the bands, with those that sit within MERGE_RS of the first band of their
    group counted once (three bands in a row, each 0.36 from the next, are a
    peak and a shoulder: two). A count between the two is right.
    """
    ins = ins or instrument()
    t_all, s_all = retention(cs, phi0, phi1, tG, T, ins)
    order = np.argsort(t_all, kind="stable")
    t_all, s_all, a_all = t_all[order], s_all[order], cs.area[order]
    seen = t_all <= ins.t_end + 1e-9
    t_r, sigma, area = t_all[seen], s_all[seen], a_all[seen]
    n, n_seen = len(cs), int(seen.sum())

    rs = (t_r[1:] - t_r[:-1]) / (2.0 * (sigma[1:] + sigma[:-1])) if n_seen > 1 else np.empty(0)
    resolution_term = float(np.minimum(rs / ins.R_target, 1.0).sum() / (n - 1)) if n > 1 else 1.0
    t_last = ins.t_end if n_seen < n else float(t_r[-1])
    crf = resolution_term - ins.w_t * max(0.0, (t_last - ins.t_target) / ins.t_target)

    clear: list[dict[str, float]] = []
    n_marginal = 0
    if n_seen:
        fine = np.arange(0.0, float(t_r[-1] + 12.0 * sigma[-1]), 0.002)
        y = clean_signal(fine, t_r, sigma, area)
        for i in _maxima(y):
            p = _prominence(y, i)
            if p >= max(CLEAR_PROMINENCE * y[i], CLEAR_NOISE * NOISE_SD):
                near = int(np.argmin(np.abs(t_r - fine[i])))
                clear.append({"time_min": round(float(fine[i]), 4), "sigma": round(float(sigma[near]), 5)})
            elif p >= 3.0 * NOISE_SD:
                n_marginal += 1
    return {
        "n_compounds": n, "n_observed": n_seen, "n_missing": n - n_seen,
        "table": [[round(float(a), 5), round(float(b), 6)] for a, b in zip(t_r, sigma)],
        "clear": clear, "n_clear": len(clear), "n_marginal": n_marginal,
        "n_groups": _groups(t_r, sigma),
        "n_separated": int((rs >= SEPARATED_RS).sum()),
        "resolution_term": round(resolution_term, 6), "crf": round(float(crf), 6),
        "t_first": float(t_r[0]) if n_seen else None, "t_last": float(t_r[-1]) if n_seen else None,
        "t_stop": stop_time(t_all, s_all, tG, ins),
    }


def separation_key(truth: Mapping[str, Any]) -> tuple[int, float]:
    """The order the app's objective puts runs in: more peaks of their own first, then cleaner valleys."""
    return int(truth["n_clear"]), float(truth["resolution_term"])


def better(a: Mapping[str, Any], b: Mapping[str, Any], tol: float = 0.01) -> int:
    """+1 when run a is the better separation, -1 when b is, 0 when neither."""
    (na, ra), (nb, rb) = separation_key(a), separation_key(b)
    if na != nb:
        return 1 if na > nb else -1
    if abs(ra - rb) <= tol:
        return 0
    return 1 if ra > rb else -1
