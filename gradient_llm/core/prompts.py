"""prompts.py - what the model is sent, and the shape of what it sends back.

Two questions are ever asked, each a single call built from the campaign
folder and nothing else, so a campaign can be closed, copied to another
machine and picked up again without any conversation state:

    read      here is the export of the run just made (and the export of the
              best run so far): what does it show, and is it the better
              separation?
    propose   here is everything run so far (the exports of the best run and
              of the latest run, and your own readings of all the others):
              what should be run next?

Exports go in whole. Older runs are carried as the model's own reading of
them plus the analyst's notes, because a campaign of forty verbatim exports
does not fit in one request and would be paid for again on every turn.

``build`` returns the text twice: as sent, and with each export replaced by a
one-line pointer to the file in ``traces/``, which is what the transcript
keeps.
"""
from __future__ import annotations

from typing import Any, Mapping, Sequence

from . import method as M

FACT_LABELS = [
    ("sample", "Sample"), ("column", "Column"), ("mobile_phase_a", "Mobile phase A"),
    ("mobile_phase_b", "Mobile phase B"), ("flow_rate", "Flow rate"), ("detector", "Detector"),
    ("instrument", "Instrument"), ("fixed_method", "Fixed parts of the method"),
]

_NODE = {"type": "object",
         "properties": {"time_min": {"type": "number"}, "pct_b": {"type": "number"}},
         "required": ["time_min", "pct_b"], "additionalProperties": False}

PROPOSAL_SCHEMA = {
    "type": "object",
    "properties": {
        "gradient": {"type": "array", "items": _NODE},
        "temperature_c": {"type": "number"},
        "rationale": {"type": "string"},
        "expectation": {"type": "string"},
    },
    "required": ["gradient", "temperature_c", "rationale", "expectation"],
    "additionalProperties": False,
}

_READING = {
    "summary": {"type": "string"},
    "n_peaks": {"type": "integer"},
    "peaks": {"type": "array", "items": {
        "type": "object",
        "properties": {"time_min": {"type": "number"},
                       "state": {"type": "string", "enum": ["resolved", "partial", "fused"]}},
        "required": ["time_min", "state"], "additionalProperties": False}},
    "unresolved": {"type": "array", "items": {
        "type": "object",
        "properties": {"from_min": {"type": "number"}, "to_min": {"type": "number"}, "note": {"type": "string"}},
        "required": ["from_min", "to_min", "note"], "additionalProperties": False}},
    "first_peak_min": {"type": "number"},
    "last_peak_min": {"type": "number"},
}
_VERDICT = {
    "verdict": {"type": "string", "enum": ["better", "worse", "tie"]},
    "confidence": {"type": "number"},
    "reason": {"type": "string"},
}
READ_FIRST_SCHEMA = {"type": "object", "properties": dict(_READING), "required": list(_READING),
                     "additionalProperties": False}
READ_SCHEMA = {"type": "object", "properties": {**_READING, **_VERDICT},
               "required": [*_READING, *_VERDICT], "additionalProperties": False}

READING_FIELDS = """\
- "summary": two to four sentences on what the chromatogram shows: where the sample elutes, how the peaks are grouped, where the separation fails.
- "n_peaks": how many sample components you can see as distinct peaks. Count a shoulder or a partly resolved peak; do not count the ripples of an unresolved region, the dead-time disturbance or a system peak.
- "peaks": the apex time of each counted peak in minutes, in order, each with "state": "resolved" (baseline on both sides), "partial" (a valley that does not reach the baseline on at least one side) or "fused" (a shoulder, or no valley).
- "unresolved": each stretch where components overlap too far to count, as {"from_min", "to_min", "note"}; an empty list when there is none.
- "first_peak_min", "last_peak_min": apex times of the first and last sample peak (0 for both if there is no sample peak at all)."""

VERDICT_FIELDS = """\
- "verdict": "better" if run {new} is a better separation than run {best} under the objective, "worse" if it is not as good, "tie" if you cannot separate them.
- "confidence": 0 to 1, how sure you are of the verdict.
- "reason": one or two sentences naming what decides it."""

PROPOSAL_FIELDS = """\
- "gradient": the nodes of the timetable, [{"time_min": 0, "pct_b": ...}, ...], first node at 0 min.
- "temperature_c": the column temperature.
- "rationale": two or three sentences: what the runs so far tell you and what question this run answers.
- "expectation": one sentence on what you expect to see if you are right, so the next reading can be checked against it."""


def campaign_block(info: Mapping[str, Any]) -> str:
    lines = ["# The campaign"]
    for k, label in FACT_LABELS:
        v = str(info.get(k) or "").strip()
        lines.append(f"{label}: {v if v else 'not stated'}")
    notes = str(info.get("notes") or "").strip()
    if notes:
        lines.append("What the analyst knows and wants (trust this over your own guesses):")
        lines.extend("  " + l for l in notes.splitlines())
    return "\n".join(lines)


def limits_block(limits: Mapping[str, Any]) -> str:
    return "# Limits on the method\n" + M.limits_text(limits)


def reading_line(r: Mapping[str, Any]) -> list[str]:
    rd = r.get("reading")
    if not rd:
        return ["  reading: none (recorded without the model reading the export)"]
    out = [f"  reading: {rd['n_peaks']} peaks, first at {rd['first_peak_min']:g} min, last at {rd['last_peak_min']:g} min. "
           f"{rd['summary'].strip()}"]
    if rd.get("peaks"):
        mark = {"resolved": "", "partial": "~", "fused": "*"}
        out.append("  apexes (min; ~ partly resolved, * fused): " +
                   " ".join(f"{p['time_min']:g}{mark.get(p['state'], '')}" for p in rd["peaks"]))
    if rd.get("unresolved"):
        out.append("  unresolved: " + "; ".join(
            f"{u['from_min']:g} to {u['to_min']:g} min ({u['note'].strip()})" for u in rd["unresolved"]))
    return out


def run_block(r: Mapping[str, Any]) -> str:
    who = "your proposal" if r.get("source") == "llm" else "entered by the analyst"
    lines = [f"Run {r['run']} ({who}): {M.describe(r['method'])}"]
    if r.get("rationale"):
        lines.append(f"  why: {r['rationale'].strip()}")
    if r.get("expectation"):
        lines.append(f"  expected: {r['expectation'].strip()}")
    lines.extend(reading_line(r))
    v, vs = r.get("verdict"), r.get("compared_to")
    if v == "first":
        lines.append("  verdict: the first run, so the best so far by default")
    elif v:
        word = {"better": f"better than run {vs}, the best at the time: became the best so far",
                "worse": f"not as good as run {vs}, the best at the time",
                "tie": f"no better and no worse than run {vs}, the best at the time"}[v]
        lines.append(f"  verdict: {word}")
        rd = r.get("reading") or {}
        if r.get("verdict_by") == "analyst" and r.get("verdict_llm") and r["verdict_llm"] != v:
            lines.append(f"  (you judged it \"{r['verdict_llm']}\"; the analyst looked at both and overruled you)")
        elif rd.get("reason"):
            lines.append(f"  because: {rd['reason'].strip()}")
    if r.get("note"):
        lines.append(f"  analyst's note: {r['note'].strip()}")
    return "\n".join(lines)


def log_block(runs: Sequence[Mapping[str, Any]], budget: int, best: int | None) -> str:
    n = len(runs)
    head = f"# Runs so far: {n} of {budget} ({max(budget - n, 0)} left)"
    if not runs:
        return head + "\nNone yet."
    body = "\n\n".join(run_block(r) for r in runs)
    tail = f"\n\nBest run so far: run {best}." if best else ""
    return f"{head}\n{body}{tail}"


class Parts:
    """A user message assembled from text and exports, kept in both forms."""

    def __init__(self) -> None:
        self._sent: list[str] = []
        self._kept: list[str] = []
        self.traces: list[dict[str, Any]] = []

    def text(self, s: str) -> None:
        self._sent.append(s)
        self._kept.append(s)

    def trace(self, run: int, role: str, text: str, meta: Mapping[str, Any], filename: str) -> None:
        head = f"===== EXPORT OF RUN {run} ({role}) BEGINS ====="
        foot = f"===== EXPORT OF RUN {run} ENDS ====="
        self._sent.append(f"{head}\n{text}\n{foot}")
        how = "verbatim" if meta["mode"] == "verbatim" else f"thinned to {meta['rows']} lines"
        self._kept.append(f"{head}\n[traces/{filename}, sent {how}, about {meta['tokens_est']} tokens]\n{foot}")
        self.traces.append({"run": run, "file": filename, **meta})

    def sent(self) -> str:
        return "\n\n".join(self._sent)

    def kept(self) -> str:
        return "\n\n".join(self._kept)


def build_propose(info, limits, runs, budget, best, exports: Sequence[tuple], rejected: Sequence[str] = ()) -> Parts:
    """``exports`` is [(run, role, text, meta, filename)], best first."""
    p = Parts()
    p.text(campaign_block(info))
    p.text(limits_block(limits))
    p.text(log_block(runs, budget, best))
    for e in exports:
        p.trace(*e)
    n = len(runs) + 1
    ask = [f"Propose run {n}."]
    if not runs:
        ask.append("Nothing has been run yet, so this is the scouting run.")
    elif budget - len(runs) <= 3:
        ask.append(f"Only {budget - len(runs)} of the budget {'is' if budget - len(runs) == 1 else 'are'} left: refine around the best run.")
    for why in rejected:
        ask.append(f"Your previous answer was not usable: {why} Propose a different method.")
    ask.append("Answer with a JSON object with these fields:\n" + PROPOSAL_FIELDS)
    p.text("\n".join(ask))
    return p


def build_read(info, limits, runs, budget, best, pending: Mapping[str, Any], exports: Sequence[tuple]) -> Parts:
    """``exports`` is [(run, role, text, meta, filename)]: the best run first when there is one, the new run last."""
    p = Parts()
    p.text(campaign_block(info))
    p.text(log_block(runs, budget, best))
    n = pending["run"]
    who = "your proposal" if pending.get("source") == "llm" else "entered by the analyst"
    now = [f"# Run {n}, just made ({who}): {M.describe(pending['method'])}"]
    if pending.get("rationale"):
        now.append(f"  why: {pending['rationale'].strip()}")
    if pending.get("expectation"):
        now.append(f"  expected: {pending['expectation'].strip()}")
    p.text("\n".join(now))
    for e in exports:
        p.trace(*e)
    ask = [f"Read the export of run {n}."]
    if best:
        ask.append(f"Then compare it with run {best}, the best so far, whose export is above: read both traces "
                   f"themselves, not your earlier notes on run {best}.")
    ask.append("Answer with a JSON object with these fields:\n" + READING_FIELDS)
    if best:
        ask.append(VERDICT_FIELDS.format(new=n, best=best))
    p.text("\n".join(ask))
    return p
