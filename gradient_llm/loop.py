"""loop.py - the engine. What happens next, and what happens when it does.

    propose ──▶ upload ──▶ read ──▶ record ──▶ propose …
       │           │         │         │
       │           │         │         └ the analyst confirms or overrules the verdict; the run
       │           │         │           goes on the record and the best run is updated
       │           │         └ the model reads the export and compares it with the best run
       │           └ the export is copied into the campaign folder, untouched
       └ the model proposes a method inside the campaign's limits (or the analyst enters one)

With an instrument connected, "upload" is done for the analyst: the method is
sent to the data system after the analyst approves the injection, the run is
watched, and its trace is collected the way an uploaded file would be. The
file drop stays, for the day the connection does not.

Every rule lives here, so the API is a thin translation layer:

    one run at a time   a proposed method stays in flight until it is recorded or discarded
    the gate            nothing outside the campaign's limits is ever served as a method
    no repeats          a proposal equal to a recorded method is sent back to the model
    the budget          proposing stops when the budget is spent or the campaign is closed
    the analyst decides the model's verdict is a recommendation; what is recorded is what
                        the analyst confirmed
    the analyst injects nothing reaches the instrument without the analyst's approval of
                        that one run, and only a method that has passed the gate

A RUN ALREADY ON THE INSTRUMENT ALWAYS FINISHES. The budget and the closed
flag block proposing, never uploading, reading or recording.
"""
from __future__ import annotations

import os
import shutil
import tempfile
import threading
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from .core import method as M
from .core import prompts as P
from .core import trace as T
from . import instrument as I
from .core.llm import Asker
from .store.campaign import Campaign, now

MAX_ATTEMPTS = 3
VERDICTS = ("better", "worse", "tie")


@dataclass
class NextStep:
    action: str          # propose | upload | running | read | check | budget | finished
    title: str
    detail: str
    blocked: bool = False


def instrument_live(pend: dict[str, Any]) -> bool:
    """True while the run in flight is, or may be, on the instrument."""
    return I.is_live(pend.get("instrument"))


def pending_step(pend: dict[str, Any]) -> str:
    if not pend.get("trace"):
        return "running" if instrument_live(pend) else "upload"
    if not pend.get("reading") and not pend.get("read_skipped"):
        return "read"
    return "check"


def next_step(c: Campaign) -> NextStep:
    pend = c.pending()
    if pend is not None:
        st = pending_step(pend)
        return NextStep(st, {"upload": "Upload the chromatogram",
                             "running": "The run is on the instrument", "read": "Have the model read the trace",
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
def add_upload(c: Campaign, src: str | Path, original_name: str, *, from_instrument: bool = False) -> dict[str, Any]:
    pend = c.pending()
    if pend is None:
        raise RuntimeError("There is no method in flight to attach a trace to. Get a method first, run it, then upload.")
    if instrument_live(pend) and not from_instrument:
        raise RuntimeError("This run is on the instrument and its trace is collected when it ends. Stop the run first "
                           "if you want to upload a file for it instead.")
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
    block = pend.get("instrument")
    if block and block.get("state") == "collected" and not from_instrument:
        block["replaced_by_upload"] = now()          # the trace on record is no longer the one the instrument gave
    c.save_pending(pend)
    return pend


# ── the instrument ──────────────────────────────────────────────────────────
# state.json is written from more than one thread once an instrument is connected: the job that
# starts a run, the page's polls, a click on stop. _RUN_LOCK guards every read-decide-write of the
# run in flight. It is never held while the data system is being asked (that can take minutes), so
# each function re-reads the state after its call and only writes if it is still the same attempt.
_RUN_LOCK = threading.RLock()
_SUBMITTING: set[str] = set()                # campaigns with a submit call under way in this process
KEPT = ("sequence_url", "injection_url", "method_url", "applied", "warnings", "ready_check", "method_check", "sim")


def program_of(c: Campaign, method: dict[str, Any]) -> list[dict[str, float]]:
    """The pump programme one injection of ``method`` runs: its gradient, then the campaign's wash."""
    return M.program(method, **I.wash(c.instrument()))


def program_text(method: dict[str, Any], prog: list[dict[str, float]]) -> str:
    """The programme in one line, the wash marked, for the header of a collected export."""
    n = len(method["gradient"])
    return "; ".join(f"{node['time_min']:g} min {node['pct_b']:g} %B" + (" (wash)" if k >= n else "")
                     for k, node in enumerate(prog))


def _same_attempt(pend: Optional[dict[str, Any]], name: str) -> bool:
    return (pend is not None and not pend.get("trace")
            and (pend.get("instrument") or {}).get("sequence_name") == name)


def submit_run(c: Campaign, inst: I.Instrument, run: Optional[int] = None, *, confirm_unknown: bool = False,
               progress=lambda s: None) -> dict[str, Any]:
    """Send the method in flight to the instrument and start it. The analyst's approval is the caller's to get.

    What is about to happen is written to state.json BEFORE the data system is
    asked, so a crash between the two leaves a trail and not a mystery
    injection.
    """
    key = str(c.root)
    with _RUN_LOCK:
        pend = c.pending()
        if pend is None:
            raise RuntimeError("There is no method in flight to run. Get a method first.")
        if run is not None and int(run) != pend["run"]:
            raise RuntimeError(f"The page is out of date: the method in flight is run {pend['run']}, not run {run}. "
                               f"Reload and look at the method again before injecting.")
        if pend.get("trace"):
            raise RuntimeError("This run already has its trace. Discard the run to inject the method again.")
        cur = pend.get("instrument") or {}
        if instrument_live(pend):
            raise RuntimeError("This method is already on the instrument.")
        if cur.get("state") in I.UNSURE and not confirm_unknown:
            raise RuntimeError(
                f"It is not known whether sequence {cur.get('sequence_name')!r} from the last attempt is on the "
                f"instrument. Look at the instrument's queue in the data system; if the sequence is not there or "
                f"has not run, confirm that and send again.")
        cfg = c.instrument()
        if cfg["mode"] == "manual":
            raise RuntimeError("This campaign is set to manual: run the method yourself and upload the export. "
                               "Connect an instrument on the Setup tab to have the app inject.")
        need = I.missing(cfg)
        if need:
            raise ValueError("The instrument is not fully set up. Still needed on the Setup tab: " + ", ".join(need) + ".")
        ok, msg = M.check(c.limits(), pend["method"])       # the gate, once more, right before the instrument
        if not ok:
            raise ValueError(f"this method is outside the campaign's limits and will not be injected: {msg}")
        prog = program_of(c, pend["method"])
        n = pend["run"]
        name = f"{c.slug[:48]}-run{n:02d}-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
        job = {"sequence_name": name, "method_name": f"run{n:02d}", "injection_name": f"{c.slug[:48]}-run{n:02d}",
               "program": prog, "temperature_c": float(pend["method"]["temperature_c"]),
               "description": f"Gradient LLM, campaign {c.info().get('name') or c.slug}, run {n}: {M.describe(pend['method'])}",
               "comment": M.describe(pend["method"])}
        if cur:
            pend.setdefault("instrument_attempts", []).append(cur)
        earlier = [b for r in c.runs() for b in [r.get("instrument") or {}, *r.get("instrument_attempts", [])]]
        earlier += pend.get("instrument_attempts", [])
        job["earlier_sequences"] = sorted({b["sequence_url"] for b in earlier if b.get("sequence_url")})
        block = {"driver": cfg["mode"], "state": "submitting", "sequence_name": name, "submitted_at": now(),
                 "program": prog, "temperature_c": job["temperature_c"],
                 "settings": {k: cfg[k] for k in ("instrument", "template_method", "folder", "injection_volume",
                                                  "position", "channel")}}
        pend["instrument"] = block
        _SUBMITTING.add(key)                             # before the state says "submitting", so no poll sees an orphan
        c.save_pending(pend)
    # While the state is "submitting" nothing else writes state.json: poll, stop, upload and discard all refuse.
    try:
        progress("the data system is creating the sequence and running its ready check")
        res = inst.submit(cfg, job)
    except Exception as e:
        resp = getattr(e, "response", {}) or {}
        with _RUN_LOCK:
            block.update({k: resp[k] for k in KEPT if resp.get(k) is not None})
            unknown = getattr(e, "unknown", not isinstance(e, I.InstrumentError))
            block.update(state="unknown" if unknown else "failed", error=str(e), ended_at=now())
            c.save_pending(pend)
            _SUBMITTING.discard(key)
        if isinstance(e, I.InstrumentError):
            raise
        raise I.InstrumentError(f"The run could not be started ({type(e).__name__}: {e}).", unknown=True) from e
    with _RUN_LOCK:
        block.update({k: res[k] for k in KEPT if res.get(k) is not None})
        block.update(state="queued", started_at=now())
        c.save_pending(pend)
        _SUBMITTING.discard(key)                         # after the state has left "submitting"
    return pend


def poll(c: Campaign, inst: I.Instrument) -> Optional[dict[str, Any]]:
    """Ask the instrument about the run in flight; collect its trace when it has finished.

    Safe to call at any time and after a restart: everything it needs is in state.json.
    """
    with _RUN_LOCK:
        pend = c.pending()
        if pend is None or pend.get("trace"):
            return pend
        block = pend.get("instrument")
        if not block:
            return pend
        if block.get("state") == "submitting" and str(c.root) not in _SUBMITTING:
            block.update(state="unknown", ended_at=now(),
                         error="The app stopped while the run was being started, so it is not known whether it started.")
            c.save_pending(pend)
            return pend
        if not instrument_live(pend) or not block.get("sequence_url"):
            return pend
        name, handle = block["sequence_name"], dict(block)
    cfg = c.instrument()
    try:
        st, problem = inst.status(cfg, handle), None
    except I.InstrumentError as e:                       # not being able to ask is not the run failing
        st, problem = {}, str(e)
    with _RUN_LOCK:
        pend = c.pending()
        if not _same_attempt(pend, name) or not instrument_live(pend):
            return pend                                  # stopped, detached or replaced while the question was out
        block = pend["instrument"]
        block["checked_at"] = now()
        if problem is not None:
            block["poll_error"] = problem
            c.save_pending(pend)
            return pend
        block.pop("poll_error", None)
        block.update(online=st.get("online") or {}, messages=st.get("instrument_messages") or [],
                     injection_status=(st.get("injection") or {}).get("status"),
                     instrument_state=(st.get("instrument") or {}).get("run_state"))
        state = st.get("state")
        if state in ("not_queued", "ended"):             # seen twice before it is believed: the data may lag the queue
            block["misses"] = int(block.get("misses", 0)) + 1
            if block["misses"] >= 2:
                block.update(state="failed", ended_at=now(),
                             error="The sequence is not in the instrument's queue and its injection has not run."
                             if state == "not_queued" else
                             "The sequence ended on the instrument without its injection being finished.")
        elif state in ("failed", "cancelled"):
            msgs = st.get("run_messages") or []
            said = "; ".join(str(m.get("message", "")) for m in msgs[-3:] if m.get("message"))
            block.update(state=state, ended_at=now(), run_messages=msgs,
                         error=("The run was stopped before it finished." if state == "cancelled" else
                                "The run did not finish.") + (f" The data system says: {said}" if said else ""))
        elif state in ("queued", "running", "uploading", "finished"):
            block.update(state=state, misses=0)
            if state == "running":
                block.setdefault("running_since", now())
        c.save_pending(pend)
        if block["state"] != "finished":
            return pend
    return _collect(c, inst, cfg, name)


def _collect(c: Campaign, inst: I.Instrument, cfg: dict[str, Any], name: str) -> Optional[dict[str, Any]]:
    """Fetch the finished run's trace and hand it to ``add_upload``, the same door a dropped file comes through."""
    with _RUN_LOCK:
        pend = c.pending()
        if not _same_attempt(pend, name) or pend["instrument"].get("state") != "finished":
            return pend
        handle = dict(pend["instrument"])
        head = [f"Campaign\t{c.info().get('name') or c.slug}", f"Run\t{pend['run']}",
                f"Method\t{M.describe(pend['method'])}",
                f"Pump programme\t{program_text(pend['method'], handle['program'])}"]
    fd, tmp = tempfile.mkstemp(suffix=".txt")
    os.close(fd)
    try:
        try:
            info, problem = inst.fetch(cfg, handle, Path(tmp), head), None
        except I.InstrumentError as e:
            info, problem = {}, str(e)
        with _RUN_LOCK:
            pend = c.pending()
            if not _same_attempt(pend, name) or pend["instrument"].get("state") != "finished":
                return pend
            if problem is None:
                try:
                    pend = add_upload(c, tmp, f"{name}.txt", from_instrument=True)
                except ValueError as e:                  # what came back is not a chromatogram
                    problem = str(e)
            block = pend["instrument"]
            if problem is not None:                      # stays "finished": the next poll tries again
                block.update(checked_at=now(), collect_error=problem)
            else:
                block.pop("collect_error", None)
                block.update(state="collected", collected_at=now(), channel=info.get("channel"),
                             points=info.get("points"))
            c.save_pending(pend)
            return pend
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass


def abort_run(c: Campaign, inst: I.Instrument) -> Optional[dict[str, Any]]:
    """Stop the run in flight on the instrument. The method stays in flight: send it again, upload, or discard."""
    with _RUN_LOCK:
        pend = c.pending()
        if pend is None or pend.get("trace") or not instrument_live(pend):
            return pend
        block = pend["instrument"]
        if not block.get("sequence_url"):
            raise RuntimeError("The run is still being started. Try again in a few seconds.")
        name, handle = block["sequence_name"], dict(block)
    res = inst.abort(c.instrument(), handle)
    with _RUN_LOCK:
        pend = c.pending()
        if not _same_attempt(pend, name):
            return pend                                  # its trace was collected, or it was discarded, meanwhile
        pend["instrument"].update(state="cancelled", ended_at=now(), abort=res,
                                  error="Stopped from this app." + (" " + str(res["note"]) if res.get("note") else ""))
        c.save_pending(pend)
        return pend


def detach_run(c: Campaign) -> Optional[dict[str, Any]]:
    """Stop watching the run in flight WITHOUT touching the instrument.

    For when the data system cannot be reached: the run, if there is one, carries
    on there. The method stays in flight, so its export can be uploaded by hand.
    Sending it to the instrument again needs the analyst to confirm that the
    first attempt is not running.
    """
    with _RUN_LOCK:
        pend = c.pending()
        if pend is None or pend.get("trace") or not instrument_live(pend):
            return pend
        block = pend["instrument"]
        if block.get("state") == "submitting" and str(c.root) in _SUBMITTING:
            raise RuntimeError("The run is still being started. Try again in a few seconds.")
        block.update(state="detached", ended_at=now(),
                     error="This app stopped watching the run. Nothing was stopped on the instrument: if the "
                           "sequence was running there, it still is.")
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
    if pend.get("instrument"):
        run["instrument"] = pend["instrument"]             # how this run was injected: sequence, programme, times
    if pend.get("instrument_attempts"):
        run["instrument_attempts"] = pend["instrument_attempts"]
    c.append_run(run, best_after)
    c.save_pending(None)
    return run


def discard(c: Campaign, inst: Optional[I.Instrument] = None) -> None:
    """Drop the run in flight. An uploaded export is moved aside, never deleted: it was bench time.

    A run that is on the instrument is stopped first; a method is never dropped
    from the record while its injection carries on unwatched.
    """
    pend = c.pending()
    if pend is None:
        return
    if instrument_live(pend) and not pend.get("trace"):
        if inst is None:
            raise RuntimeError("This run is on the instrument. Stop the run before discarding the method.")
        abort_run(c, inst)
        pend = c.pending()
        if pend is None:
            return
    made = [a for a in [*pend.get("instrument_attempts", []), pend.get("instrument") or {}] if a.get("sequence_url")]
    if made:                                             # sequences now exist in the data system: say where they came from
        c.note_event("run discarded after injection",
                     f"run {pend['run']} ({M.describe(pend['method'])}): " +
                     ", ".join(f"{a.get('sequence_name')} [{a.get('state')}]" for a in made))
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
