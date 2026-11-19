"""loop.py - the engine. What happens next, and what happens when it does.

    propose ──▶ upload ──▶ read ──▶ record ──▶ propose …
       │           │         │         │
       │           │         │         └ the analyst confirms or overrules the verdict; the run
       │           │         │           goes on the record and the best run is updated
       │           │         └ the model reads the export and compares it with the best run
       │           └ the export is copied into the campaign folder, untouched
       └ the model proposes a method inside the campaign's limits (or the analyst enters one)

Every rule lives here, so the API is a thin translation layer:

    one run at a time   a proposed method stays in flight until it is recorded or discarded
    the gate            nothing outside the campaign's limits is ever served as a method
    no repeats          a proposal equal to a recorded method is sent back to the model
    the budget          proposing stops when the budget is spent or the campaign is closed
    the analyst decides the model's verdict is a recommendation; what is recorded is what
                        the analyst confirmed

A RUN ALREADY ON THE INSTRUMENT ALWAYS FINISHES. The budget and the closed
flag block proposing, never uploading, reading or recording.
"""
from __future__ import annotations

import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from .core import method as M
from .core import prompts as P
from .core import trace as T
from .core.llm import Asker
from .store.campaign import Campaign, now

MAX_ATTEMPTS = 3
VERDICTS = ("better", "worse", "tie")


@dataclass
class NextStep:
    action: str          # propose | upload | read | check | budget | finished
    title: str
    detail: str
    blocked: bool = False


def pending_step(pend: dict[str, Any]) -> str:
    if not pend.get("trace"):
        return "upload"
    if not pend.get("reading") and not pend.get("read_skipped"):
        return "read"
    return "check"


def next_step(c: Campaign) -> NextStep:
    pend = c.pending()
    if pend is not None:
        st = pending_step(pend)
        return NextStep(st, {"upload": "Upload the chromatogram", "read": "Have the model read the trace",
                             "check": "Check the reading and record"}[st], "")
    b = c.budget()
    if b["finished"]:
        return NextStep("finished", "This campaign is closed", b["reason"], blocked=True)
    if b["exhausted"]:
        return NextStep("budget", "Out of methods: extend the budget or finish the campaign", b["reason"], blocked=True)
    n = len(c.runs())
    if n == 0:
        return NextStep("propose", "Get the first method",
                        "Nothing has been run yet. The model proposes a scouting gradient from what you told it "
                        "about the sample, the column and the mobile phase.")
    return NextStep("propose", f"Get method {n + 1} from the model",
                    "The model is sent the campaign so far, with the exports of the best run and of the latest "
                    "run in full, and proposes what to run next.")


# ── what the model is shown ─────────────────────────────────────────────────
def _export(c: Campaign, run: dict[str, Any], role: str) -> tuple:
    tr = T.load(c.trace_path(run["trace"]))
    text, meta = T.for_model(tr, int(c.settings()["trace_tokens"]))
    return (run["run"], role, text, meta, run["trace"])


def _messages(c: Campaign, parts: P.Parts) -> list[dict[str, str]]:
    return [{"role": "system", "content": c.system_prompt()}, {"role": "user", "content": parts.sent()}]


def _call(c: Campaign, ask: Asker, task: str, run: int, parts: P.Parts, name: str, schema: dict, attempt: int = 1):
    s = c.settings()
    entry = {"when": now(), "task": task, "run": run, "attempt": attempt, "user": parts.kept(),
             "traces": parts.traces, "reasoning_effort": s["reasoning_effort"]}
    try:
        reply = ask(_messages(c, parts), name, schema, reasoning_effort=s["reasoning_effort"],
                    max_completion_tokens=int(s["max_completion_tokens"]))
    except Exception as e:
        c.log_call({**entry, "error": str(e), "usage": {}})
        raise
    entry.update(response=reply.data, usage=reply.usage())
    return reply, entry


# ── propose ─────────────────────────────────────────────────────────────────
def suggest(c: Campaign, ask: Asker, progress=lambda s: None) -> dict[str, Any]:
    """Ask the model for the next method and put it in flight."""
    pend = c.pending()
    if pend is not None:
        return pend
    step = next_step(c)
    if step.blocked:
        raise RuntimeError(step.detail)
    runs, best = c.runs(), c.best()
    exports = []
    if runs:
        best_run = next(r for r in runs if r["run"] == best)
        exports.append(_export(c, best_run, "the best run so far"))
        if runs[-1]["run"] != best:
            exports.append(_export(c, runs[-1], "the latest run"))
    done = {M.key(r["method"]): r["run"] for r in runs}
    n = len(runs) + 1
    rejected: list[str] = []
    usage: list[dict] = []
    for attempt in range(1, MAX_ATTEMPTS + 1):
        progress("asking the model for the next method" + (f" (attempt {attempt})" if attempt > 1 else ""))
        parts = P.build_propose(c.info(), c.limits(), runs, c.budget()["limit"], best, exports, rejected)
        reply, entry = _call(c, ask, "propose", n, parts, "method_proposal", P.PROPOSAL_SCHEMA, attempt)
        usage.append(reply.usage())
        why = None
        try:
            method = M.normalise(c.limits(), reply.data)
            ok, msg = M.check(c.limits(), method)
            if not ok:
                why = f"it is outside the limits ({msg})."
            elif M.key(method) in done:
                why = f"it is the method already run as run {done[M.key(method)]} ({M.describe(method)})."
        except ValueError as e:
            why = f"{e}."
        c.log_call({**entry, "outcome": "accepted" if why is None else f"rejected: {why}"})
        if why is None:
            pend = {"run": n, "source": "llm", "method": method,
                    "rationale": str(reply.data.get("rationale", "")).strip(),
                    "expectation": str(reply.data.get("expectation", "")).strip(),
                    "proposed_at": now(), "trace": None, "original_name": None, "reading": None,
                    "usage": {"propose": _sum(usage)}}
            c.save_pending(pend)
            return pend
        rejected.append(why)
    raise RuntimeError(
        f"The model did not give a usable method in {MAX_ATTEMPTS} attempts. The last one was rejected because "
        f"{rejected[-1]} Ask again, or enter a method yourself.")


def manual(c: Campaign, proposal: dict[str, Any], reason: str = "") -> dict[str, Any]:
    """The analyst's own method: a scouting run already planned, a method from the literature, a repeat."""
    if c.pending() is not None:
        raise RuntimeError("A method is already in flight. Record it or discard it first.")
    step = next_step(c)
    if step.blocked:
        raise RuntimeError(step.detail)
    method = M.require(c.limits(), proposal)
    pend = {"run": len(c.runs()) + 1, "source": "analyst", "method": method, "rationale": reason.strip(),
            "expectation": "", "proposed_at": now(), "trace": None, "original_name": None, "reading": None,
            "usage": {}}
    c.save_pending(pend)
    return pend


# ── upload ──────────────────────────────────────────────────────────────────
def add_upload(c: Campaign, src: str | Path, original_name: str) -> dict[str, Any]:
    pend = c.pending()
    if pend is None:
        raise RuntimeError("There is no method in flight to attach a trace to. Get a method first, run it, then upload.")
    tr = T.load(src)                       # refuses anything that is not a chromatogram before it is kept
    ext = Path(original_name).suffix.lower() or ".txt"
    if ext not in (".txt", ".csv", ".asc", ".dat", ".tsv"):
        ext = ".txt"
    name = f"run{pend['run']:02d}{ext}"
    c.traces.mkdir(exist_ok=True)
    if pend.get("trace") and pend["trace"] != name:
        c.trace_path(pend["trace"]).unlink(missing_ok=True)
    shutil.copyfile(src, c.traces / name)
    pend.update(trace=name, original_name=original_name, uploaded_at=now(), reading=None, read_skipped=False,
                trace_facts=tr.facts())
    pend.get("usage", {}).pop("read", None)
    c.save_pending(pend)
    return pend


# ── read ────────────────────────────────────────────────────────────────────
def _clean_reading(data: dict[str, Any], t_end: float) -> dict[str, Any]:
    peaks = sorted(({"time_min": float(p["time_min"]), "state": p["state"]} for p in data.get("peaks", [])
                    if 0 <= float(p["time_min"]) <= t_end * 1.02), key=lambda p: p["time_min"])
    unresolved = []
    for u in data.get("unresolved", []):
        a, b = sorted((float(u["from_min"]), float(u["to_min"])))
        if b > a:
            unresolved.append({"from_min": a, "to_min": b, "note": str(u.get("note", "")).strip()})
    out = {"summary": str(data.get("summary", "")).strip(), "n_peaks": max(int(data.get("n_peaks", 0)), 0),
           "peaks": peaks, "unresolved": unresolved,
           "first_peak_min": float(data.get("first_peak_min", 0)), "last_peak_min": float(data.get("last_peak_min", 0))}
    if "verdict" in data:
        out.update(verdict=data["verdict"], confidence=min(max(float(data.get("confidence", 0)), 0.0), 1.0),
                   reason=str(data.get("reason", "")).strip())
    return out


def read(c: Campaign, ask: Asker, progress=lambda s: None) -> dict[str, Any]:
    """The model reads the uploaded export and, when there is a best run, compares the two."""
    pend = c.pending()
    if pend is None or not pend.get("trace"):
        raise RuntimeError("Upload the trace of the run in flight first.")
    runs, best = c.runs(), c.best()
    exports = []
    if best:
        exports.append(_export(c, next(r for r in runs if r["run"] == best), "the best run so far"))
    exports.append(_export(c, {"run": pend["run"], "trace": pend["trace"]}, "the run just made"))
    parts = P.build_read(c.info(), c.limits(), runs, c.budget()["limit"], best, pend, exports)
    progress("the model is reading the trace" + (f" and comparing it with run {best}" if best else ""))
    reply, entry = _call(c, ask, "read", pend["run"], parts, "trace_reading",
                         P.READ_SCHEMA if best else P.READ_FIRST_SCHEMA)
    t_end = float(pend.get("trace_facts", {}).get("t_end") or 1e9)
    reading = _clean_reading(reply.data, t_end)
    if best and reading.get("verdict") not in VERDICTS:
        c.log_call({**entry, "outcome": "rejected: no verdict"})
        raise RuntimeError("The model's reading came back without a verdict. Ask it to read the trace again.")
    c.log_call({**entry, "outcome": "accepted"})
    pend["reading"] = reading
    pend["compared_to"] = best
    pend["read_skipped"] = False
    pend.setdefault("usage", {})["read"] = reply.usage()
    c.save_pending(pend)
    return pend


def skip_read(c: Campaign) -> dict[str, Any]:
    """Record without the model's reading: the analyst gives the verdict. For when the deployment is unreachable."""
    pend = c.pending()
    if pend is None or not pend.get("trace"):
        raise RuntimeError("Upload the trace of the run in flight first.")
    pend.update(reading=None, read_skipped=True, compared_to=c.best())
    c.save_pending(pend)
    return pend


# ── record ──────────────────────────────────────────────────────────────────
def record(c: Campaign, verdict: Optional[str] = None, note: str = "") -> dict[str, Any]:
    pend = c.pending()
    if pend is None or not pend.get("trace"):
        raise RuntimeError("There is nothing to record: upload the trace of the run in flight first.")
    if pending_step(pend) != "check":
        raise RuntimeError("Have the model read the trace first, or choose to record without its reading.")
    best = c.best()
    reading = pend.get("reading")
    llm_verdict = (reading or {}).get("verdict")
    if best is None:
        final, by = "first", "rule"
    else:
        if verdict is not None and verdict not in VERDICTS:
            raise ValueError("the verdict must be better, worse or tie")
        if pend.get("compared_to") != best:
            llm_verdict = None             # the reading compared against a run that is no longer the best
        final = verdict or llm_verdict
        if final is None:
            raise ValueError(f"Say whether this run is a better separation than run {best}: better, worse or tie.")
        by = "llm" if (llm_verdict is not None and final == llm_verdict) else "analyst"
    best_after = pend["run"] if final in ("first", "better") else best
    run = {
        "run": pend["run"], "source": pend["source"], "method": pend["method"],
        "rationale": pend.get("rationale", ""), "expectation": pend.get("expectation", ""),
        "proposed_at": pend.get("proposed_at"), "trace": pend["trace"], "original_name": pend.get("original_name"),
        "uploaded_at": pend.get("uploaded_at"), "trace_facts": pend.get("trace_facts"),
        "reading": reading, "verdict": final, "verdict_llm": llm_verdict, "verdict_by": by,
        "compared_to": best, "note": note.strip(), "best_after": best_after, "recorded_at": now(),
        "usage": pend.get("usage", {}),
    }
    c.append_run(run, best_after)
    c.save_pending(None)
    return run


def discard(c: Campaign) -> None:
    """Drop the run in flight. An uploaded export is moved aside, never deleted: it was bench time."""
    pend = c.pending()
    if pend is None:
        return
    if pend.get("trace"):
        src = c.trace_path(pend["trace"])
        if src.exists():
            aside = c.traces / "discarded"
            aside.mkdir(exist_ok=True)
            stamp = now().replace(":", "").replace("-", "")[:15]
            shutil.move(str(src), str(aside / f"{stamp}-{pend['trace']}"))
    c.save_pending(None)


def _sum(usages: list[dict]) -> dict[str, Any]:
    return {"prompt_tokens": sum(u.get("prompt_tokens", 0) for u in usages),
            "completion_tokens": sum(u.get("completion_tokens", 0) for u in usages),
            "latency_s": round(sum(u.get("latency_s", 0) for u in usages), 1),
            "model": usages[-1].get("model") if usages else None, "calls": len(usages)}
