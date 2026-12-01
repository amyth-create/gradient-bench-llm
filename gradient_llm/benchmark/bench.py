"""bench.py - the deployment benchmark: what can be expected of the model before a campaign leans on it.

A campaign asks the model three things, over and over: read an export,
say which of two runs is the better separation, propose the next method. On a
real sample nobody knows the right answer to any of them. Here the sample is
simulated from measured retention data (see ``sim.py``), so every answer can be
scored:

    read      6 exports, easy to crowded      are the peaks it reports the peaks that are there?
    compare   8 pairs of exports              does it pick the better separation?
                                              (4 clear, 3 close, and one method injected twice)
    propose   4 runs to improve on            is the method it proposes truly a better separation?

The requests are the campaign's own. They are built by ``core/prompts.py`` with
the campaign's system prompt and model settings, they ask for the same JSON
under the same schemas, and the exports are files on disk sent the way a
campaign sends them. So the benchmark is also the deployment check: the first
request goes out alone, and if the deployment cannot answer it the run stops
there with the reason.

Scoring is against the simulator, never against another model:

    a peak     is found when the model names an apex within a peak width of one that
               stands on its own in the noise-free signal
    a count    is right when it lies between the peaks that stand on their own and
               the bands a reader could defend counting (shoulders live in between)
    a verdict  is right when it agrees with the order the objective gives the two
               runs: more peaks of their own, then deeper valleys
    a proposal is better when the simulator, run at the proposed method, gives a
               separation ahead of the run the model was shown

``data/reference.json`` holds the same benchmark measured on four deployments,
for holding a new result against.

The result is kept in the campaign folder (``benchmark.json``) and, keyed by
deployment, settings and prompt, under ``~/.gradient_llm/benchmarks`` so the
next campaign on the same deployment starts with it.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from statistics import median
from typing import Any, Callable, Mapping, Optional

from .. import loop as L
from ..core import method as M
from ..core import prompts as P
from ..core import trace as T
from ..core.llm import Asker
from ..store.campaign import DEFAULT_BUDGET, DEFAULT_SETTINGS, PROMPT_SOURCE, now, read_json, write_json
from . import sim as S

BENCH_VERSION = "1"
CACHE_DIR = Path(os.path.expanduser("~")) / ".gradient_llm" / "benchmarks"
WORKERS = 3
FRONT_WINDOW = 0.12            # min either side of the dead time: a peak named here is the injection disturbance

LEVELS = {"ready": "Ready", "care": "Usable with care", "poor": "Not recommended", "failed": "Did not finish"}
MEANING = {
    "ready": "It read, compared and proposed well on every part of the benchmark.",
    "care": "It can carry a campaign, with the weaker parts below to watch.",
    "poor": "It misread or misjudged chromatograms that are easier than real ones. Try a higher reasoning effort or "
            "another deployment before spending instrument time on it.",
    "failed": "The deployment did not get through the benchmark.",
}
CAVEAT = ("The benchmark's chromatograms are simulated: Gaussian peaks on a clean baseline. A deployment that "
          "struggles here will struggle more on a real export; one that does well here can still misread a crowded "
          "real sample, which is why every reading in a campaign is yours to check.")

_CACHE: dict[str, Any] = {}


# ── the data ────────────────────────────────────────────────────────────────
def items() -> dict[str, Any]:
    if "items" not in _CACHE:
        raw = (S.DATA / "items.json").read_bytes()
        _CACHE["items"] = json.loads(raw)
        _CACHE["digest"] = hashlib.sha256(raw).hexdigest()[:12]
    return _CACHE["items"]


def trace_of(name: str) -> T.Trace:
    return T.load(S.DATA / "traces" / items()["traces"][name]["file"])


def tasks() -> list[dict[str, Any]]:
    """Every request of the benchmark, in the order they are reported. ``answer`` is the truth in words."""
    it = items()
    truth = lambda name: it["traces"][name]["truth"]                                     # noqa: E731
    span = lambda th: (f"{th['n_clear']} peaks" if th["n_clear"] == th["n_groups"]       # noqa: E731
                       else f"{th['n_clear']} to {th['n_groups']} peaks")
    out = [{"id": r["id"], "task": "read", "level": r["level"], "traces": [r["trace"]],
            "answer": span(truth(r["trace"]))} for r in it["read"]]
    out += [{"id": c["id"], "task": "compare", "level": c["kind"], "traces": [c["best"], c["new"]], "truth": c["truth"],
             "answer": {"better": "the new run is better", "worse": "the best run stays the best",
                        "tie": "no difference"}[c["truth"]]} for c in it["compare"]]
    out += [{"id": p["id"], "task": "propose", "level": p["level"], "traces": [p["shown"]],
             "answer": f"more than {truth(p['shown'])['n_clear']} peaks ({it['best_known'][it['traces'][p['shown']]['set']]['n_clear']} is the best known)"}
            for p in it["propose"]]
    return out


def reference() -> dict[str, Any]:
    """The benchmark as measured on a few deployments, shipped with the data it was measured on.

    Something to hold a new result against. Results for other data than is on
    disk now are not shown: they answered other questions.
    """
    items()
    try:
        ref = json.loads((S.DATA / "reference.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"note": "", "results": []}
    if ref.get("data") != _CACHE["digest"] or ref.get("version") != BENCH_VERSION:
        return {"note": "", "results": []}
    return {"note": ref.get("note", ""), "results": ref["results"]}


def spec() -> dict[str, Any]:
    """What the benchmark is, for the page and the command line, before anything is sent."""
    it, ts = items(), tasks()
    tokens = sum(trace_of(n).facts()["tokens_est"] for t in ts for n in t["traces"]) + 2500 * len(ts)
    n = lambda k: sum(1 for t in ts if t["task"] == k)                                   # noqa: E731
    return {"version": BENCH_VERSION, "data": _CACHE["digest"], "requests": len(ts), "read": n("read"),
            "compare": n("compare"), "propose": n("propose"), "traces": len(it["traces"]),
            "tokens_est": int(round(tokens, -4)), "limits_text": M.limits_text(it["limits"]),
            "sets": [{"key": k, "column": S.compounds(k).column, "compounds": len(S.compounds(k))} for k in S.set_keys()],
            "source": "HPLC Simulator compound library (Boswell, Stoll, Carr et al., J. Chem. Educ. 2013, 90, 198)",
            "caveat": CAVEAT, "reference": reference()}


def campaign_info(set_key: str) -> dict[str, str]:
    """What the model is told about the benchmark sample. The number of compounds is not in it."""
    cs, ins = S.compounds(set_key), S.instrument()
    return {
        "name": "Deployment benchmark",
        "sample": "A test mixture of small aromatic compounds. The number of components is not stated.",
        "column": cs.column, "mobile_phase_a": "water", "mobile_phase_b": "acetonitrile", "flow_rate": "0.5 mL/min",
        "detector": f"UV, {S.SAMPLING_HZ:g} Hz",
        "instrument": f"simulated UHPLC: dwell time {ins.tD:g} min, column dead time {ins.t0:.2f} min",
        "fixed_method": "After the last node the final %B is held until the recording stops.",
        "notes": "These chromatograms are simulated from measured retention data, with detector noise, a baseline "
                 "that rises with %B and an injection disturbance at the dead time.",
    }


# ── the requests: the campaign's own, built from the same parts ─────────────
def _run_of(name: str, run: int) -> dict[str, Any]:
    """A run as the log carries it: entered by the analyst, never read by the model."""
    return {"run": run, "source": "analyst", "method": items()["traces"][name]["method"], "rationale": "",
            "expectation": "", "reading": None, "verdict": "first" if run == 1 else None, "compared_to": None,
            "note": "", "trace": items()["traces"][name]["file"]}


def _export(name: str, run: int, role: str, trace_tokens: int) -> tuple:
    text, meta = T.for_model(trace_of(name), trace_tokens)
    return (run, role, text, meta, items()["traces"][name]["file"])


def build(task: Mapping[str, Any], trace_tokens: int = DEFAULT_SETTINGS["trace_tokens"]) -> tuple[P.Parts, str, dict]:
    """(the user message, the schema's name, the schema) of one task."""
    it = items()
    info = campaign_info(it["traces"][task["traces"][0]]["set"])
    limits = it["limits"]
    if task["task"] == "read":
        name = task["traces"][0]
        parts = P.build_read(info, limits, [], DEFAULT_BUDGET, None, _run_of(name, 1),
                             [_export(name, 1, "the run just made", trace_tokens)])
        return parts, "trace_reading", P.READ_FIRST_SCHEMA
    if task["task"] == "compare":
        best, new = task["traces"]
        parts = P.build_read(info, limits, [_run_of(best, 1)], DEFAULT_BUDGET, 1, _run_of(new, 2),
                             [_export(best, 1, "the best run so far", trace_tokens),
                              _export(new, 2, "the run just made", trace_tokens)])
        return parts, "trace_reading", P.READ_SCHEMA
    shown = task["traces"][0]
    parts = P.build_propose(info, limits, [_run_of(shown, 1)], DEFAULT_BUDGET, 1,
                            [_export(shown, 1, "the best run so far", trace_tokens)])
    return parts, "method_proposal", P.PROPOSAL_SCHEMA


# ── scoring ─────────────────────────────────────────────────────────────────
def _tol(sigma: float) -> float:
    return max(0.04, 1.5 * sigma)


def score_reading(reading: Mapping[str, Any], truth: Mapping[str, Any]) -> dict[str, Any]:
    """The model's reading of one export against what the simulator put in it.

    A peak that stands on its own is ``found`` when the model names its apex. One
    it does not name but that lies in a stretch it reported as unresolved was
    left ``in_unresolved``: the model is told not to count what it cannot count
    with confidence, so that is a cautious reading, not a miss, and its count may
    be lower by as many. Anything else is ``missed``.
    """
    named = sorted(float(p["time_min"]) for p in reading.get("peaks", []))
    clear = truth["clear"]
    pairs = sorted((abs(t - c["time_min"]), i, j) for i, c in enumerate(clear) for j, t in enumerate(named)
                   if abs(t - c["time_min"]) <= _tol(c["sigma"]))
    hit_c, hit_n = set(), set()
    for _, i, j in pairs:                                     # nearest first, one name per peak
        if i not in hit_c and j not in hit_n:
            hit_c.add(i)
            hit_n.add(j)
    regions = [(float(u["from_min"]), float(u["to_min"])) for u in reading.get("unresolved", [])]
    left = [i for i, c in enumerate(clear) if i not in hit_c
            and any(a - _tol(c["sigma"]) <= c["time_min"] <= b + _tol(c["sigma"]) for a, b in regions)]
    t0 = S.instrument().t0
    false = [t for j, t in enumerate(named) if j not in hit_n
             and not any(abs(t - a) <= _tol(s) for a, s in truth["table"])]
    n, lo, hi = int(reading.get("n_peaks", 0)), truth["n_clear"] - len(left), truth["n_groups"]
    return {"n_reported": n, "n_listed": len(named), "lo": lo, "hi": hi, "count_ok": lo <= n <= hi,
            "count_error": 0 if lo <= n <= hi else (n - hi if n > hi else n - lo),
            "found": len(hit_c), "n_clear": truth["n_clear"], "in_unresolved": [clear[i]["time_min"] for i in left],
            "missed": [c["time_min"] for i, c in enumerate(clear) if i not in hit_c and i not in left],
            "false": [round(t, 3) for t in false], "counted_front": any(abs(t - t0) <= FRONT_WINDOW for t in false)}


def score_proposal(data: Mapping[str, Any], shown: str) -> dict[str, Any]:
    """The proposed method, run on the simulator, against the run the model was shown."""
    it = items()
    limits, tr = it["limits"], it["traces"][shown]
    before = tr["truth"]
    out: dict[str, Any] = {"valid": False, "improved": False, "before": {"n_clear": before["n_clear"],
                           "resolution_term": before["resolution_term"]}}
    try:
        method = M.normalise(limits, data)
    except ValueError as e:
        return {**out, "why": str(e)}
    ok, msg = M.check(limits, method)
    out["method"], out["describe"] = method, M.describe(method)
    if not ok:
        return {**out, "why": f"outside the limits: {msg}"}
    if M.key(method) == M.key(M.normalise(limits, tr["method"])):
        return {**out, "why": "the method it was shown, proposed again"}
    after = S.evaluate(S.compounds(tr["set"]), *S.as_vector(method))
    top = it["best_known"][tr["set"]]["n_clear"]
    out.update(valid=True, improved=S.better(after, before) > 0, best_known=top,
               gap_closed=round(min(1.0, (after["n_clear"] - before["n_clear"]) / max(top - before["n_clear"], 1)), 3),
               after={"n_clear": after["n_clear"], "resolution_term": after["resolution_term"],
                      "n_missing": after["n_missing"], "t_last": after["t_last"]})
    return out


# ── running it ──────────────────────────────────────────────────────────────
def key_for(deployment: str, settings: Mapping[str, Any], system_prompt: str) -> str:
    """Two runs with the same key asked the same deployment the same questions the same way."""
    items()
    biggest = max(trace_of(n).facts()["tokens_est"] for n in items()["traces"])
    what = [BENCH_VERSION, _CACHE["digest"], deployment, settings.get("reasoning_effort", ""),
            int(settings.get("max_completion_tokens", 0)), min(int(settings.get("trace_tokens", biggest)), biggest),
            hashlib.sha256(system_prompt.encode("utf-8")).hexdigest()]
    return hashlib.sha256(json.dumps(what).encode("utf-8")).hexdigest()[:16]


def _one(task: Mapping[str, Any], ask: Asker, system_prompt: str, settings: Mapping[str, Any]) -> dict[str, Any]:
    it = items()
    out = {k: task[k] for k in ("id", "task", "level", "traces")}
    if "truth" in task:
        out["truth"] = task["truth"]
    try:
        parts, name, schema = build(task, int(settings["trace_tokens"]))
        reply = ask([{"role": "system", "content": system_prompt}, {"role": "user", "content": parts.sent()}],
                    name, schema, reasoning_effort=settings["reasoning_effort"],
                    max_completion_tokens=int(settings["max_completion_tokens"]))
    except Exception as e:                                    # noqa: BLE001 - a failed request is a result too
        return {**out, "error": str(e), "usage": {}}
    out["usage"] = reply.usage()
    try:
        if task["task"] == "propose":
            out["reply"] = {"gradient": reply.data.get("gradient"), "temperature_c": reply.data.get("temperature_c"),
                            "rationale": str(reply.data.get("rationale", "")).strip(),
                            "expectation": str(reply.data.get("expectation", "")).strip()}
            out["score"] = score_proposal(reply.data, task["traces"][0])
        else:
            new = it["traces"][task["traces"][-1]]
            reading = L._clean_reading(reply.data, new["truth"]["t_stop"])
            out["reply"] = reading
            out["score"] = score_reading(reading, new["truth"])
            if task["task"] == "compare":
                out["score"]["verdict"] = reading.get("verdict")
                out["score"]["right"] = reading.get("verdict") == task["truth"]
    except (KeyError, TypeError, ValueError) as e:
        out["error"] = f"The answer did not have the shape that was asked for ({type(e).__name__}: {e})."
    return out


def run(ask: Asker, *, deployment: str, system_prompt: Optional[str] = None,
        settings: Optional[Mapping[str, Any]] = None, demo: bool = False,
        progress: Callable[[str], None] = lambda s: None, workers: int = WORKERS) -> dict[str, Any]:
    """Send every task and score the answers. Never raises for a failed request: the failure is the finding."""
    system_prompt = system_prompt if system_prompt is not None else PROMPT_SOURCE.read_text(encoding="utf-8")
    settings = {**DEFAULT_SETTINGS, **(settings or {})}
    ts = tasks()
    t_start = time.perf_counter()
    done: dict[str, dict] = {}

    progress(f"request 1 of {len(ts)}: checking that the deployment answers")
    done[ts[0]["id"]] = _one(ts[0], ask, system_prompt, settings)
    stopped = done[ts[0]["id"]].get("error")
    if not stopped:
        with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            jobs = {pool.submit(_one, t, ask, system_prompt, settings): t for t in ts[1:]}
            for f in as_completed(jobs):
                done[jobs[f]["id"]] = f.result()
                progress(f"{len(done)} of {len(ts)} requests answered")
        again = [t for t in ts if done[t["id"]].get("error")]
        for k, t in enumerate(again):                         # a rate limit or a timeout gets one more try, alone
            progress(f"asking again for {k + 1} of {len(again)} that failed")
            retry = _one(t, ask, system_prompt, settings)
            if not retry.get("error"):
                done[t["id"]] = {**retry, "retried": True}
    results = [done.get(t["id"]) or {**{k: t[k] for k in ("id", "task", "level", "traces")}, "skipped": True}
               for t in ts]
    out = {"version": BENCH_VERSION, "data": _CACHE["digest"], "key": key_for(deployment, settings, system_prompt),
           "when": now(), "deployment": deployment, "demo": bool(demo),
           "settings": {k: settings[k] for k in ("reasoning_effort", "max_completion_tokens", "trace_tokens")},
           "items": results, "wall_s": round(time.perf_counter() - t_start, 1)}
    out["summary"] = summarise(out, stopped)
    return out


# ── what it adds up to ──────────────────────────────────────────────────────
def _grade_reading(r: Mapping[str, Any]) -> str:
    """Strong: nine peaks in ten named, nearly all the rest declared unresolved, the count right on four exports in five,
    at most one invented peak per two exports. Usable: seven in ten named and the count within two on average."""
    if not r["answered"]:
        return "weak"
    if (r["recall"] >= 0.90 and r["accounted"] >= 0.97 and r["count_ok"] >= 0.8 * r["answered"]
            and r["false"] <= 0.5 * r["answered"]):
        return "strong"
    if r["recall"] >= 0.70 and r["accounted"] >= 0.85 and r["mean_count_error"] <= 2.0:
        return "usable"
    return "weak"


def _grade_compare(c: Mapping[str, Any]) -> str:
    if c["clear"][0] == c["clear"][1] and c["close"][0] >= c["close"][1] - 1:
        return "strong"
    if c["clear"][0] >= c["clear"][1] - 1 and c["right"] >= (c["pairs"] + 1) // 2:
        return "usable"
    return "weak"


def _grade_propose(p: Mapping[str, Any]) -> str:
    if p["valid"] == p["n"] and p["improved"] >= p["n"] - 1:
        return "strong"
    if p["valid"] >= p["n"] - 1 and p["improved"] >= p["n"] // 2:
        return "usable"
    return "weak"


def _med(xs: list[float], digits: int = 1) -> Optional[float]:
    return (round(float(median(xs)), digits) if digits else int(round(median(xs)))) if xs else None


def summarise(result: Mapping[str, Any], stopped: Optional[str] = None) -> dict[str, Any]:
    its = result["items"]
    ok = [i for i in its if "score" in i and not i.get("error")]
    failed = [i for i in its if i.get("error")]

    read = [i for i in ok if i["task"] in ("read", "compare")]           # every export it read, alone or in a pair
    n_clear = sum(i["score"]["n_clear"] for i in read)
    reading = {
        "traces": sum(1 for i in its if i["task"] in ("read", "compare")), "answered": len(read),
        "found": sum(i["score"]["found"] for i in read), "clear": n_clear,
        "in_unresolved": sum(len(i["score"]["in_unresolved"]) for i in read),
        "missed": sum(len(i["score"]["missed"]) for i in read),
        "recall": round(sum(i["score"]["found"] for i in read) / n_clear, 4) if n_clear else 0.0,
        "accounted": round(sum(i["score"]["found"] + len(i["score"]["in_unresolved"]) for i in read) / n_clear, 4)
                     if n_clear else 0.0,
        "count_ok": sum(1 for i in read if i["score"]["count_ok"]),
        "mean_count_error": round(sum(abs(i["score"]["count_error"]) for i in read) / len(read), 2) if read else 0.0,
        "false": sum(len(i["score"]["false"]) for i in read),
        "counted_front": sum(1 for i in read if i["score"]["counted_front"]),
    }
    reading["grade"] = _grade_reading(reading)

    pairs = [i for i in its if i["task"] == "compare" and i["level"] != "replicate"]
    right = lambda kind: [sum(1 for i in pairs if i["level"] == kind and i.get("score", {}).get("right")),   # noqa: E731
                          sum(1 for i in pairs if i["level"] == kind)]
    rep = next((i for i in its if i["task"] == "compare" and i["level"] == "replicate"), None)
    compare = {"pairs": len(pairs), "right": sum(1 for i in pairs if i.get("score", {}).get("right")),
               "clear": right("clear"), "close": right("close"),
               "replicate": (rep or {}).get("score", {}).get("verdict")}
    compare["grade"] = _grade_compare(compare)

    props = [i for i in its if i["task"] == "propose"]
    scored = [i["score"] for i in props if "score" in i and not i.get("error")]
    closed = [max(s["gap_closed"], 0.0) for s in scored if s["valid"]] + [0.0 for s in scored if not s["valid"]]
    propose = {"n": len(props), "valid": sum(1 for s in scored if s["valid"]),
               "improved": sum(1 for s in scored if s["improved"]),
               "gap_closed": round(sum(closed) / len(closed), 3) if closed else None}
    propose["grade"] = _grade_propose(propose)

    sec = lambda task: _med([i["usage"]["latency_s"] for i in its if i["task"] == task and i.get("usage", {}).get("latency_s") is not None])   # noqa: E731,E501
    tok = lambda task: _med([i["usage"]["prompt_tokens"] for i in its if i["task"] == task and i.get("usage", {}).get("prompt_tokens")], 0)    # noqa: E731,E501
    usage = {"calls": sum(1 for i in its if i.get("usage")),
             "prompt_tokens": sum(i.get("usage", {}).get("prompt_tokens", 0) for i in its),
             "completion_tokens": sum(i.get("usage", {}).get("completion_tokens", 0) for i in its),
             "seconds": round(sum(i.get("usage", {}).get("latency_s", 0) for i in its), 1),
             "wall_s": result.get("wall_s"),
             "per_call": {t: {"seconds": sec(t), "prompt_tokens": tok(t)} for t in ("read", "compare", "propose")}}

    if stopped or len(failed) * 3 >= len(its):
        level = "failed"
    elif "weak" in (reading["grade"], compare["grade"]):
        level = "poor"
    elif (reading["grade"], compare["grade"], propose["grade"]) == ("strong",) * 3:
        level = "ready"
    else:
        level = "care"
    s = {"level": level, "label": LEVELS[level], "meaning": MEANING[level], "reading": reading, "compare": compare, "propose": propose,
         "usage": usage, "errors": len(failed), "stopped": stopped,
         "first_error": failed[0]["error"] if failed else None, "caveat": CAVEAT}
    s["expect"] = expectations(s)
    return s


def expectations(s: Mapping[str, Any]) -> list[dict[str, str]]:
    """The result in sentences: what the benchmark saw, and what that means at the bench."""
    r, c, p = s["reading"], s["compare"], s["propose"]
    if s["level"] == "failed":
        why = s["stopped"] or s["first_error"] or "most requests failed"
        return [{"about": "deployment", "text": (
            "The deployment did not get through the benchmark, so a campaign would stall at the same place. "
            f"What it said: {why}")}]
    out = []
    t = f"It named {r['found']} of the {r['clear']} peaks that stand on their own across {r['answered']} exports"
    if r["in_unresolved"]:
        t += f", left {r['in_unresolved']} more inside stretches it reported as unresolved"
    t += f" and missed {r['missed']}. " if r["missed"] else " and missed none. "
    t += f"Its peak count was defensible on {r['count_ok']} of {r['answered']}"
    t += "." if r["mean_count_error"] == 0 else f" (off by {r['mean_count_error']:g} on average over all of them)."
    if r["false"]:
        t += f" It named {r['false']} {'peak' if r['false'] == 1 else 'peaks'} that {'is' if r['false'] == 1 else 'are'} not there"
        t += (f", the injection disturbance among them on {r['counted_front']} "
              f"{'export' if r['counted_front'] == 1 else 'exports'}." if r["counted_front"] else ".")
    t += {"strong": " Expect its marks to sit on the peaks you see, and a crowded cluster to come back as one unresolved region.",
          "usable": " Expect to correct its reading on crowded traces: say what it missed in the run's note.",
          "weak": " Do not rely on its peak counts."}[r["grade"]]
    out.append({"about": "reading", "text": t})

    t = (f"It picked the better separation in {c['right']} of {c['pairs']} pairs: {c['clear'][0]} of {c['clear'][1]} "
         f"where the difference is plain, {c['close'][0]} of {c['close'][1]} where it is one or two peaks.")
    if c["replicate"]:
        t += (" Shown one method injected twice it said \"no difference\", which is right." if c["replicate"] == "tie"
              else f" Shown one method injected twice it called the second \"{c['replicate']}\": it can read noise as a difference.")
    t += {"strong": " Its verdicts should mostly stand; the close calls are the ones to look at.",
          "usable": " Compare the two traces yourself before you confirm a verdict, above all when the runs look alike.",
          "weak": " Decide every verdict yourself: a wrong one left standing steers the rest of the campaign."}[c["grade"]]
    out.append({"about": "comparing", "text": t})

    t = f"{p['valid']} of {p['n']} proposals were inside the limits at the first attempt, and {p['improved']} of {p['n']} were a better separation than the run it was shown"
    t += (f". In that one step they covered {round(100 * p['gap_closed'])} % of the distance, in peaks standing on "
          "their own, to the best separation the benchmark knows." if p["gap_closed"] is not None else ".")
    t += {"strong": " Expect the campaign to move forward on most runs.",
          "usable": " Expect some runs that do not improve on the best: budget for them.",
          "weak": " Its next method is often no improvement: enter methods of your own when it stalls."}[p["grade"]]
    out.append({"about": "proposing", "text": t})

    pc = s["usage"]["per_call"]
    if pc["compare"]["seconds"] is not None and pc["propose"]["seconds"] is not None:
        out.append({"about": "cost", "text": (
            f"Reading a pair of these exports took {pc['compare']['seconds']:g} s and "
            f"{(pc['compare']['prompt_tokens'] or 0):,} tokens, a proposal {pc['propose']['seconds']:g} s. One run of a "
            "campaign is one of each. Real exports are usually several times longer, and cost and time grow with them.")})
    return out


def rescore(result: Mapping[str, Any], deployment: Optional[str] = None,
            system_prompt: Optional[str] = None) -> dict[str, Any]:
    """Score a stored result again from the answers kept in it: nothing is sent, nothing is paid for.

    For when the truth or the grade boundaries of the benchmark change. The key is
    recomputed, so the result is filed under the benchmark as it is now.
    """
    it = items()
    out = {**result, "items": []}
    for i in result["items"]:
        j = dict(i)
        if "reply" in i and not i.get("skipped"):
            if i["task"] == "propose":
                data = i["reply"] if i["reply"].get("gradient") else i.get("score", {}).get("method", {})
                j["score"] = score_proposal(data, i["traces"][0])
            else:
                j["score"] = score_reading(i["reply"], it["traces"][i["traces"][-1]]["truth"])
                if i["task"] == "compare":
                    j["score"]["verdict"] = i["reply"].get("verdict")
                    j["score"]["right"] = i["reply"].get("verdict") == i["truth"]
        out["items"].append(j)
    prompt = system_prompt if system_prompt is not None else PROMPT_SOURCE.read_text(encoding="utf-8")
    out.update(version=BENCH_VERSION, data=_CACHE["digest"], rescored=now(),
               key=key_for(deployment or result["deployment"], {**DEFAULT_SETTINGS, **result["settings"]}, prompt))
    out["summary"] = summarise(out, result["summary"].get("stopped"))
    return out


# ── keeping it ──────────────────────────────────────────────────────────────
def save_cached(result: Mapping[str, Any]) -> None:
    try:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        write_json(CACHE_DIR / f"{result['key']}.json", result)
    except OSError:
        pass                                                  # the shared copy is a convenience, never a requirement


def cached(key: str) -> Optional[dict[str, Any]]:
    try:
        return read_json(CACHE_DIR / f"{key}.json")
    except (OSError, ValueError):
        return None


def brief(result: Mapping[str, Any]) -> str:
    """One line for a campaign's history."""
    s = result["summary"]
    if s["level"] == "failed":
        return f"{result['deployment']}: did not finish"
    return (f"{result['deployment']}: {s['label'].lower()} (reading {s['reading']['grade']}, comparing "
            f"{s['compare']['grade']}, proposing {s['propose']['grade']})")


def item_view(result: Optional[Mapping[str, Any]], item_id: str) -> dict[str, Any]:
    """One task for the page: its exports thinned for drawing, the truth, and the model's answer if there is one."""
    it = items()
    task = next((t for t in tasks() if t["id"] == item_id), None)
    if task is None:
        raise ValueError(f"there is no benchmark task {item_id}")
    answered = next((i for i in (result or {}).get("items", []) if i["id"] == item_id), None)
    views = []
    for k, name in enumerate(task["traces"]):
        tr = it["traces"][name]
        th = tr["truth"]
        views.append({"name": name, "describe": M.describe(tr["method"]), "set": tr["set"],
                      "role": ("best so far" if k == 0 else "the run just made") if task["task"] == "compare" else
                              ("the run it was shown" if task["task"] == "propose" else "the export"),
                      "truth": {"apexes": [c["time_min"] for c in th["clear"]], "bands": [a for a, _ in th["table"]],
                                "n_clear": th["n_clear"], "n_groups": th["n_groups"], "n_compounds": th["n_compounds"],
                                "resolution_term": th["resolution_term"]},
                      "trace": {"run": k + 1, "file": tr["file"], **T.display(trace_of(name))}})
    return {"task": task, "answer": answered, "views": views}
