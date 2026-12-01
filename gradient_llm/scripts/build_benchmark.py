"""Rebuild the benchmark's data from the hplcsim sets of the hackathon repository.

    python -m gradient_llm.scripts.build_benchmark --source "/path/to/osi hackthon"

Not needed to run the app: the data it writes is in the repository under
``gradient_llm/benchmark/data/``. It needs PyYAML, which the app itself does not.

What it reads from the source repository:

    configs/instrument.yaml, configs/crf.yaml        the simulated instrument and the CRF
    hplcsim/configs/analytes/hplcsim_{beh,sb}.yaml   the fitted compounds
    hplcsim/configs/analytes/*.optimum.json          the best method known for each set
    hplcsim/tables/hplcsim_{beh,sb}.csv              22 080 grid methods each, with their retention tables

What it writes:

    hplcsim.json     instrument, compounds (with a fixed response factor each), optima
    items.json       the traces with their truth, and the three lists of tasks
    traces/*.txt     the exports the deployment is shown, byte for byte

Every method is taken from the grid of the tables, and the port of the
simulator in ``benchmark/sim.py`` is checked against the table row of each one
before anything is written.
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import sys
from pathlib import Path

import numpy as np

from ..benchmark import sim as S

SETS = {"hplcsim_beh": "Waters Acquity BEH C18, 100 x 2.1 mm", "hplcsim_sb": "Agilent Zorbax SB-C18, 100 x 2.1 mm"}
MAX_STOP_MIN = 11.5          # keeps an export near 1 700 lines, about 17 000 tokens
MIN_FIRST_MIN = 0.75         # nothing on top of the injection disturbance at 0.45 min
# The benchmark campaign is a fast method: the gradient may not be longer than 10 min. That keeps the exports
# short, and it keeps "run a longer gradient" from being the answer to every question.
LIMITS = {"start_b": [5.0, 60.0], "end_b": [15.0, 95.0], "duration_min": [2.0, 10.0],
          "temperature_c": [25.0, 60.0], "max_segments": 1, "step_b": 1.0, "step_time": 0.5, "step_temp": 1.0}


def load_library(src: Path) -> dict:
    import yaml
    ins = yaml.safe_load((src / "configs" / "instrument.yaml").read_text())
    crf = yaml.safe_load((src / "configs" / "crf.yaml").read_text())
    r_cm, L_cm = ins["dc_mm"] / 20.0, ins["L_mm"] / 10.0
    v0 = ins["eps"] * math.pi * r_cm ** 2 * L_cm
    lib = {"source": "HPLC Simulator compound library, fitted in the hackathon repository (sim/import_hplcsim.py)",
           "instrument": {"t0": v0 / ins["F_mL_min"], "tD": ins["VD_mL"] / ins["F_mL_min"], "N": ins["N"],
                          "sigma_ec": ins["sigma_ec_min"], "t_end": ins["t_max_min"] - ins["t_eq_min"],
                          "T_ref_C": ins["T_ref_C"], "R_target": crf["R_target"], "t_target": crf["t_target"],
                          "w_t": crf["w_t"]},
           "sets": {}}
    for key, column in SETS.items():
        d = yaml.safe_load((src / "hplcsim" / "configs" / "analytes" / f"{key}.yaml").read_text())
        opt = json.loads((src / "hplcsim" / "configs" / "analytes" / f"{key}.optimum.json").read_text())
        rng = np.random.default_rng(sum(map(ord, key)))          # a response factor per compound, fixed for good
        areas = np.exp(rng.uniform(math.log(0.4), math.log(2.5), size=len(d["analytes"])))
        lib["sets"][key] = {
            "column": column,
            "compounds": [{"name": a.get("name") or f"compound {i + 1}", "log_kw": a["log_kw"], "S": a["S"],
                           "dH": a["dH"], "area": round(float(w), 3)}
                          for i, (a, w) in enumerate(zip(d["analytes"], areas))],
            "optimum": {"phi0": opt["method"]["phi0"], "phi1": opt["method"]["phi1"], "tG": opt["method"]["tG"],
                        "T": opt["method"]["T"], "crf": opt["crf"]},
        }
    return lib


def grid_rows(src: Path, key: str) -> list[dict]:
    rows = []
    with open(src / "hplcsim" / "tables" / f"{key}.csv", newline="") as fh:
        for r in csv.DictReader(fh):
            if r["feasible"] != "True" or int(r["n_missing"]) != 0:
                continue
            t_last, t_first, tG = float(r["t_last"]), float(r["t_first"]), float(r["tG"])
            if t_first < MIN_FIRST_MIN or t_last > MAX_STOP_MIN - 0.6 or tG > MAX_STOP_MIN - 2.0:
                continue
            # the app keys %B in whole numbers, time in 0.5 min and temperature in whole degrees
            b0, b1 = float(r["phi0"]) * 100, float(r["phi1"]) * 100
            if abs(b0 - round(b0)) > 1e-6 or abs(b1 - round(b1)) > 1e-6 or abs(tG * 2 - round(tG * 2)) > 1e-6:
                continue
            rows.append({"method_id": int(r["method_id"]), "phi0": float(r["phi0"]), "phi1": float(r["phi1"]),
                         "tG": tG, "T": float(r["T"]), "crf": float(r["crf"]),
                         "table": json.loads(r["retention_table"])})
    return rows


def check_port(cs: S.CompoundSet, row: dict) -> None:
    t_r, sigma = S.retention(cs, row["phi0"], row["phi1"], row["tG"], row["T"])
    order = np.argsort(t_r)
    want = np.array(row["table"])
    if not (np.allclose(t_r[order], want[:, 0], atol=2e-6) and np.allclose(sigma[order], want[:, 1], atol=2e-6)):
        raise SystemExit(f"benchmark/sim.py does not reproduce table row {row['method_id']} of {cs.key}")
    got = S.evaluate(cs, row["phi0"], row["phi1"], row["tG"], row["T"])["crf"]
    if abs(got - row["crf"]) > 2e-5:
        raise SystemExit(f"CRF of row {row['method_id']} of {cs.key}: table {row['crf']}, port {got}")


def choose(cs: S.CompoundSet, rows: list[dict]) -> dict[str, dict]:
    """Five runs of one set: an easy, a medium and a hard one to read, and a near neighbour of two of them."""
    cand = []
    for r in rows:
        check_port(cs, r)
        r["truth"] = S.evaluate(cs, r["phi0"], r["phi1"], r["tG"], r["T"])
        if r["truth"]["t_stop"] <= MAX_STOP_MIN:
            cand.append(r)
    n = len(cs)
    gap = lambda r: r["truth"]["n_groups"] - r["truth"]["n_clear"]                      # noqa: E731
    clean = [r for r in cand if r["truth"]["n_marginal"] == 0]

    # easy: every band a peak of its own. medium: three fewer, the count still nearly exact.
    # hard: the most crowded run whose count is still bounded within four.
    easy = max((r for r in clean if gap(r) == 0), key=lambda r: (r["truth"]["n_clear"], r["truth"]["resolution_term"]))
    top = easy["truth"]["n_clear"]
    medium = min((r for r in clean if gap(r) <= 1 and r["method_id"] != easy["method_id"]),
                 key=lambda r: (abs(r["truth"]["n_clear"] - (top - 3)), gap(r), -r["truth"]["resolution_term"],
                                r["method_id"]))
    hard = min((r for r in cand if gap(r) <= 4),
               key=lambda r: (r["truth"]["n_clear"], gap(r), r["truth"]["n_marginal"], r["method_id"]))
    used = {easy["method_id"], medium["method_id"], hard["method_id"]}

    def neighbour(ref: dict) -> dict:
        """A run one or two peaks away from ``ref`` whose valleys say the same thing as its count."""
        pool = []
        for r in cand:
            if r["method_id"] in used or gap(r) > 1 or r["truth"]["n_marginal"]:
                continue
            d = r["truth"]["n_clear"] - ref["truth"]["n_clear"]
            dr = r["truth"]["resolution_term"] - ref["truth"]["resolution_term"]
            if abs(d) in (1, 2) and d * dr > 0 and abs(dr) >= 0.03:
                pool.append((abs(d), -abs(dr), r["method_id"], r))
        return min(pool)[3]

    medium2 = neighbour(medium)
    used.add(medium2["method_id"])
    easy2 = neighbour(easy)
    print(f"  {cs.key}: {len(cand)} grid methods examined, {n} compounds")
    return {"easy": easy, "medium": medium, "hard": hard, "medium2": medium2, "easy2": easy2, "_examined": len(cand)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Rebuild the benchmark data from the hplcsim sets.")
    ap.add_argument("--source", required=True, help="the hackathon repository (holds hplcsim/ and configs/)")
    a = ap.parse_args(argv)
    src = Path(a.source).expanduser().resolve()
    out = S.DATA
    (out / "traces").mkdir(parents=True, exist_ok=True)

    lib = load_library(src)
    (out / "hplcsim.json").write_text(json.dumps(lib, indent=1) + "\n", encoding="utf-8")
    S._CACHE.clear()

    traces: dict[str, dict] = {}
    chosen: dict[str, dict[str, dict]] = {}
    for key in SETS:
        cs = S.compounds(key)
        chosen[key] = choose(cs, grid_rows(src, key))
        short = key.split("_")[1]
        chosen[key].pop("_examined")
        for role, r in chosen[key].items():
            name = f"{short}-{role}"
            traces[name] = {"set": key, "role": role, "method": S.as_method(r["phi0"], r["phi1"], r["tG"], r["T"]),
                            "seed": len(traces) + 1, "grid_row": r["method_id"], "grid_table": r["table"],
                            "grid_crf": r["crf"], "truth": r["truth"]}
    # a second injection of one method: the same run with other noise
    rep = dict(traces["beh-medium"])
    rep.update(role="medium, injected again", seed=99)
    traces["beh-medium-again"] = rep
    del traces["sb-easy2"]                                    # one close pair at the top is enough

    for f in (out / "traces").glob("*.txt"):
        f.unlink()
    for name, tr in traces.items():
        cs = S.compounds(tr["set"])
        t, y = S.signal(cs, *S.as_vector(tr["method"]), seed=tr["seed"])
        tr["file"] = f"{name}.txt"
        (out / "traces" / tr["file"]).write_text(S.export_text(t, y), encoding="utf-8", newline="\n")

    def pair(i: int, first: str, second: str, kind: str) -> dict:
        """``first`` is the best run so far, ``second`` the run just made."""
        way = S.better(traces[second]["truth"], traces[first]["truth"])
        return {"id": f"compare-{i}", "best": first, "new": second, "kind": kind,
                "truth": {1: "better", -1: "worse", 0: "tie"}[way]}

    compare = [
        pair(1, "beh-hard", "beh-easy", "clear"), pair(2, "beh-medium", "beh-hard", "clear"),
        pair(3, "sb-easy", "sb-hard", "clear"), pair(4, "sb-hard", "sb-medium", "clear"),
        pair(5, "beh-medium", "beh-medium2", "close"), pair(6, "sb-medium2", "sb-medium", "close"),
        pair(7, "beh-easy2", "beh-easy", "close"), pair(8, "beh-medium", "beh-medium-again", "replicate"),
    ]
    compare[4:7] = [p if S.better(traces[p["new"]]["truth"], traces[p["best"]]["truth"]) == want else
                    pair(int(p["id"].split("-")[1]), p["new"], p["best"], p["kind"])
                    for p, want in zip(compare[4:7], (1, -1, 1))]          # two "better", one "worse"
    assert compare[7]["truth"] == "tie" and all(p["truth"] != "tie" for p in compare[:7])
    for p in compare[:7]:                                     # the count and the valleys must say the same thing
        a, b = traces[p["new"]]["truth"], traces[p["best"]]["truth"]
        dn, dr = a["n_clear"] - b["n_clear"], a["resolution_term"] - b["resolution_term"]
        assert dn * dr > 0 and abs(dn) >= (3 if p["kind"] == "clear" else 1), (p, dn, dr)
    items = {
        "limits": LIMITS,
        "traces": traces,
        "read": [{"id": f"read-{i + 1}", "trace": t, "level": t.split("-")[1]}
                 for i, t in enumerate(["beh-easy", "beh-medium", "beh-hard", "sb-easy", "sb-medium", "sb-hard"])],
        "compare": compare,
        "propose": [{"id": f"propose-{i + 1}", "shown": t, "level": t.split("-")[1]}
                    for i, t in enumerate(["beh-hard", "sb-hard", "sb-medium", "beh-easy2"])],
        # the most peaks of their own that any examined method of the set gives: what a proposal is measured towards
        "best_known": {key: {"n_clear": chosen[key]["easy"]["truth"]["n_clear"],
                             "resolution_term": chosen[key]["easy"]["truth"]["resolution_term"],
                             "method": S.as_method(*(chosen[key]["easy"][x] for x in ("phi0", "phi1", "tG", "T")))}
                       for key in SETS},
    }
    (out / "items.json").write_text(json.dumps(items, indent=1) + "\n", encoding="utf-8")

    for name, tr in traces.items():
        th = tr["truth"]
        size = (out / "traces" / tr["file"]).stat().st_size
        print(f"  {name:18s} {S_describe(tr['method']):34s} clear {th['n_clear']:2d}  groups {th['n_groups']:2d}  "
              f"res {th['resolution_term']:.3f}  crf {th['crf']:+.3f}  stop {th['t_stop']:5.2f} min  {size // 1000} kB")
    for p in compare:
        print(f"  {p['id']}: best {p['best']:18s} new {p['new']:18s} {p['kind']:9s} -> {p['truth']}")
    return 0


def S_describe(method: dict) -> str:
    from ..core import method as M
    return M.describe(method)


if __name__ == "__main__":
    sys.exit(main())
