"""trace.py - the detector export: read it, show it, hand it to the model.

Nothing here measures the chromatogram. There is no baseline correction, no
peak picking and no score: the file is parsed only far enough to draw it and to
refuse something that is not a chromatogram. The model is sent the export as
the data system wrote it.

``load`` reads any ASCII export: a header block of any length, then a table of
numbers separated by tabs, semicolons, commas or spaces, with a decimal point
or a decimal comma, plain or scientific notation, CRLF or LF. Time is the first
column; the signal is the second, or the last when the table has a constant or
non-numeric middle column (Chromeleon writes time, step, value).

``for_model`` is what the model receives: the text verbatim when it fits the
campaign's token budget for one trace, otherwise the same table thinned by
block averaging to the largest number of rows that fits, under a first line
that says so. A numeric export runs at about 1.6 characters per token.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import numpy as np

DELIMS = ("\t", ";", ",", None)                       # None = any whitespace
_NUM = re.compile(r"^[+-]?(\d+([.,]\d*)?|[.,]\d+)([eE][+-]?\d+)?$")
CHARS_PER_TOKEN = 1.6
MIN_ROWS = 20


def _is_num(s: str) -> bool:
    return bool(_NUM.match(s.strip()))


def _to_float(s: str) -> float:
    s = s.strip()
    if "," in s and "." not in s:
        s = s.replace(",", ".")
    return float(s)


def _split(line: str, delim: str | None) -> list[str]:
    if delim is None:
        return line.split()
    return [p.strip() for p in line.split(delim)]


def _sniff(lines: list[str]) -> str | None:
    """The delimiter that turns the most lines into rows of two or more numbers."""
    best, best_n = None, -1
    for d in DELIMS:
        n = sum(1 for l in lines if sum(_is_num(x) for x in _split(l, d)) >= 2)
        if n > best_n:
            best, best_n = d, n
    return best


def _numeric_block(lines: list[str], delim: str | None) -> tuple[int, int]:
    """Start and end (exclusive) of the longest run of consecutive lines with two or more numbers."""
    ok = [sum(_is_num(x) for x in _split(l, delim)) >= 2 for l in lines]
    best, i = (0, 0), 0
    while i < len(ok):
        if ok[i]:
            j = i
            while j < len(ok) and ok[j]:
                j += 1
            if j - i > best[1] - best[0]:
                best = (i, j)
            i = j
        else:
            i += 1
    return best


@dataclass
class Trace:
    t: np.ndarray           # minutes
    y: np.ndarray
    text: str               # the export, decoded, line endings normalised to LF
    header_lines: int
    n_rows: int
    delimiter: str
    time_unit: str          # as found in the file: "min" or "s"
    n_cols: int
    data_start: int         # line index where the table starts
    data_end: int

    def facts(self) -> dict:
        return {"points": int(self.t.size), "t_start": float(self.t[0]), "t_end": float(self.t[-1]),
                "y_min": float(self.y.min()), "y_max": float(self.y.max()), "header_lines": self.header_lines,
                "delimiter": self.delimiter, "time_unit": self.time_unit, "columns": self.n_cols,
                "lines": self.text.count("\n") + 1, "tokens_est": estimate_tokens(self.text)}


def decode(data: bytes) -> str:
    for enc in ("utf-8-sig", "utf-16"):
        try:
            text = data.decode(enc)
            if "\x00" not in text:
                break
        except UnicodeError:
            continue
    else:
        text = data.decode("latin-1")
    return text.replace("\r\n", "\n").replace("\r", "\n")


def load(path: str | Path) -> Trace:
    return parse(decode(Path(path).read_bytes()))


def parse(text: str) -> Trace:
    lines = text.split("\n")
    delim = _sniff(lines)
    i0, i1 = _numeric_block(lines, delim)
    if i1 - i0 < MIN_ROWS:
        raise ValueError(
            "This file does not look like a chromatogram export: no table of time and signal "
            f"with at least {MIN_ROWS} rows was found. Export the trace from the data system as "
            "ASCII or CSV (time in the first column, signal in the second) and upload that.")
    rows = [_split(l, delim) for l in lines[i0:i1]]
    n_cols = int(np.median([len(r) for r in rows]))
    rows = [r for r in rows if len(r) == n_cols]
    sc = 1
    if n_cols >= 3:                                    # time, step, value: take the value
        mid = [r[1] for r in rows]
        mid_num = [_to_float(x) for x in mid if _is_num(x)]
        if len(mid_num) < 0.9 * len(mid) or (mid_num and float(np.std(mid_num)) == 0.0):
            sc = 2
    keep = [r for r in rows if _is_num(r[0]) and _is_num(r[sc])]
    t = np.array([_to_float(r[0]) for r in keep])
    y = np.array([_to_float(r[sc]) for r in keep])
    order = np.argsort(t, kind="stable")
    t, y = t[order], y[order]
    if t[-1] - t[0] <= 0:
        raise ValueError("The time column does not advance: this is not a chromatogram export.")
    unit = "s" if t[-1] > 300 else "min"              # a run longer than five hours is not in minutes
    if unit == "s":
        t = t / 60.0
    name = {"\t": "tab", ";": "semicolon", ",": "comma", None: "whitespace"}[delim]
    return Trace(t, y, text, i0, int(t.size), name, unit, n_cols, i0, i1)


def estimate_tokens(text: str) -> int:
    return int(len(text) / CHARS_PER_TOKEN) + 1


def for_model(trace: Trace, max_tokens: int) -> tuple[str, dict]:
    """The text sent for this trace and how it was made: verbatim, or thinned to fit ``max_tokens``."""
    est = estimate_tokens(trace.text)
    if est <= max_tokens:
        return trace.text.strip("\n"), {"mode": "verbatim", "rows": trace.n_rows, "tokens_est": est}
    lines = trace.text.split("\n")
    header = "\n".join(lines[:trace.data_start]).strip("\n")
    per_row = 24                                       # "12.3456\t1.23456e+02\n"
    budget_chars = max_tokens * CHARS_PER_TOKEN - len(header) - 200
    rows = int(max(200, min(trace.n_rows, budget_chars // per_row)))
    block = int(np.ceil(trace.n_rows / rows))
    n = (trace.n_rows // block) * block
    tb = trace.t[:n].reshape(-1, block).mean(axis=1)
    yb = trace.y[:n].reshape(-1, block).mean(axis=1)
    note = (f"[harness note: the export has {trace.n_rows} detector samples, too many to send; each line below is the "
            f"mean of {block} consecutive samples ({tb.size} lines). Time in minutes, then signal.]")
    body = "\n".join(f"{a:.4f}\t{b:.5e}" for a, b in zip(tb, yb))
    text = "\n".join(x for x in (note, header, body) if x)
    return text, {"mode": "thinned", "rows": int(tb.size), "block": block, "tokens_est": estimate_tokens(text)}


def display(trace: Trace, max_points: int = 3000) -> dict:
    """The trace for the page. Min and max of each bucket are kept, so a narrow peak survives the thinning."""
    t, y = trace.t, trace.y
    if t.size > max_points:
        b = int(np.ceil(t.size / (max_points // 2)))
        n = (t.size // b) * b
        tt, yy = t[:n].reshape(-1, b), y[:n].reshape(-1, b)
        lo, hi = yy.argmin(axis=1), yy.argmax(axis=1)
        first, second = np.minimum(lo, hi), np.maximum(lo, hi)
        r = np.arange(tt.shape[0])
        t = np.column_stack([tt[r, first], tt[r, second]]).ravel()
        y = np.column_stack([yy[r, first], yy[r, second]]).ravel()
    return {"t": [round(float(v), 5) for v in t], "y": [float(f"{v:.6g}") for v in y], **trace.facts()}
