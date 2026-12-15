"""campaign.py - a campaign is a folder.

    <wherever the analyst chose>/<slug>/
        .gradient_llm        marker
        campaign.json        what the campaign is: facts, limits, settings, budget, events
        system_prompt.txt    the prompt this campaign was created with, and keeps
        runs.json            the record: every run, its method, the model's reading, the verdict
        runs.csv             the same record, flat, for a spreadsheet (rewritten on every run)
        state.json           the run in flight: proposed, maybe on the instrument, maybe uploaded, maybe read
        traces/run01.txt     every uploaded export, byte for byte
        transcript.jsonl     every model call: what was asked, what came back, tokens, seconds
        benchmark.json       the deployment benchmark, when it was run from this campaign

Everything is plain text. Copy the folder to another machine and it opens
intact; delete the app and the record is still readable. Writes go through a
temporary file and a rename, so a crash mid-write leaves the previous version.
"""
from __future__ import annotations

import csv
import io
import json
import os
import re
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from .. import APP_VERSION
from ..core import method as M
from .. import instrument as I

MARKER = ".gradient_llm"
REGISTRY = Path(os.path.expanduser("~")) / ".gradient_llm" / "recent.json"
PROMPT_SOURCE = Path(__file__).resolve().parent.parent / "prompts" / "system.txt"

INFO_FIELDS = ["name", "sample", "column", "mobile_phase_a", "mobile_phase_b", "flow_rate", "detector",
               "instrument", "fixed_method", "notes"]
#: Changing one of these after runs exist means earlier and later runs are not the same experiment.
MATERIAL_FIELDS = {"sample", "column", "mobile_phase_a", "mobile_phase_b", "flow_rate", "detector", "instrument",
                   "fixed_method"}
DEFAULT_SETTINGS = {"reasoning_effort": "", "trace_tokens": 150_000, "max_completion_tokens": 16_384}
DEFAULT_BUDGET = 25
WARN_LEFT = 3


def now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def slugify(name: str) -> str:
    s = re.sub(r"[^A-Za-z0-9]+", "-", name.strip()).strip("-").lower()
    return s or "campaign"


def write_json(path: Path, obj: Any) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def read_json(path: Path, default: Any = None) -> Any:
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def clean_settings(raw: Optional[dict]) -> dict[str, Any]:
    s = dict(DEFAULT_SETTINGS)
    raw = raw or {}
    if "reasoning_effort" in raw:
        e = str(raw["reasoning_effort"] or "").strip().lower()
        if e not in ("", "low", "medium", "high"):
            raise ValueError("reasoning effort must be blank (the deployment's default), low, medium or high")
        s["reasoning_effort"] = e
    for k, lo in (("trace_tokens", 2_000), ("max_completion_tokens", 1_024)):
        if k in raw:
            v = int(float(raw[k]))
            if v < lo:
                raise ValueError(f"{k} must be at least {lo}")
            s[k] = v
    return s


class Campaign:
    def __init__(self, root: str | Path):
        self.root = Path(root).resolve()

    # ── paths ───────────────────────────────────────────────────────────
    @property
    def meta_path(self) -> Path: return self.root / "campaign.json"
    @property
    def runs_path(self) -> Path: return self.root / "runs.json"
    @property
    def csv_path(self) -> Path: return self.root / "runs.csv"
    @property
    def state_path(self) -> Path: return self.root / "state.json"
    @property
    def traces(self) -> Path: return self.root / "traces"
    @property
    def transcript_path(self) -> Path: return self.root / "transcript.jsonl"
    @property
    def prompt_path(self) -> Path: return self.root / "system_prompt.txt"
    @property
    def benchmark_path(self) -> Path: return self.root / "benchmark.json"
    @property
    def slug(self) -> str: return self.root.name

    # ── reads ───────────────────────────────────────────────────────────
    def meta(self) -> dict[str, Any]: return read_json(self.meta_path)
    def runs(self) -> list[dict[str, Any]]: return read_json(self.runs_path, [])
    def info(self) -> dict[str, Any]: return self.meta()["info"]
    def limits(self) -> dict[str, Any]: return self.meta()["limits"]
    def settings(self) -> dict[str, Any]: return {**DEFAULT_SETTINGS, **self.meta().get("settings", {})}
    def system_prompt(self) -> str: return self.prompt_path.read_text(encoding="utf-8")
    def pending(self) -> Optional[dict[str, Any]]: return read_json(self.state_path)
    def instrument(self) -> dict[str, Any]: return I.clean(self.meta().get("instrument"))
    def benchmark(self) -> Optional[dict[str, Any]]: return read_json(self.benchmark_path)

    def best(self) -> Optional[int]:
        return self.meta().get("best")

    def run(self, n: int) -> dict[str, Any]:
        for r in self.runs():
            if r["run"] == n:
                return r
        raise ValueError(f"there is no run {n} in this campaign")

    def trace_path(self, filename: str) -> Path:
        p = (self.traces / filename).resolve()
        if p.parent != self.traces.resolve():
            raise ValueError("not a trace of this campaign")
        return p

    # ── the budget ──────────────────────────────────────────────────────
    def budget(self) -> dict[str, Any]:
        m = self.meta()
        used, limit = len(self.runs()), int(m["budget"])
        left = max(limit - used, 0)
        finished = bool(m.get("finished"))
        exhausted = used >= limit and not finished
        warn = (not finished) and (not exhausted) and left <= WARN_LEFT
        state = "FINISHED" if finished else "EXHAUSTED" if exhausted else "WATCH" if warn else "OK"
        if finished:
            reason = f"Closed on {str(m.get('ended_at') or '')[:10]}: {m.get('end_reason') or 'no reason given'}."
        elif exhausted:
            reason = f"All {limit} methods of the budget have been run."
        else:
            reason = f"{used} of {limit} methods run, {left} left."
        return {"used": used, "limit": limit, "left": left, "original": int(m.get("budget_original", limit)),
                "fraction": (used / limit) if limit else 1.0, "state": state, "finished": finished,
                "exhausted": exhausted, "warn": warn, "reason": reason}

    # ── writes ──────────────────────────────────────────────────────────
    def _update(self, **changes: Any) -> dict[str, Any]:
        m = self.meta()
        m.update(changes)
        write_json(self.meta_path, m)
        return m

    def _event(self, m: dict[str, Any], event: str, detail: str) -> None:
        m.setdefault("history", []).append({"when": now(), "event": event, "detail": detail})

    def note_event(self, event: str, detail: str) -> None:
        """Put something on the campaign's history that no other write records."""
        m = self.meta()
        self._event(m, event, detail)
        write_json(self.meta_path, m)

    def save_pending(self, pend: Optional[dict[str, Any]]) -> None:
        if pend is None:
            self.state_path.unlink(missing_ok=True)
        else:
            write_json(self.state_path, pend)

    def append_run(self, run: dict[str, Any], best: Optional[int]) -> None:
        runs = self.runs()
        runs.append(run)
        write_json(self.runs_path, runs)
        m = self.meta()
        m["best"] = best
        write_json(self.meta_path, m)
        self.write_csv()

    def set_best(self, n: int, reason: str) -> None:
        self.run(n)
        m = self.meta()
        old = m.get("best")
        if old == n:
            return
        m["best"] = n
        self._event(m, "best set by the analyst", f"run {n} instead of run {old}: {reason.strip() or 'no reason given'}")
        write_json(self.meta_path, m)
        self.write_csv()

    def extend_budget(self, n: int, reason: str) -> None:
        if n < 1:
            raise ValueError("extend by at least one method")
        if not reason.strip():
            raise ValueError("say why the extra methods are needed; it goes on the record")
        m = self.meta()
        m["budget"] = int(m["budget"]) + int(n)
        self._event(m, "budget extended", f"+{int(n)} to {m['budget']}: {reason.strip()}")
        write_json(self.meta_path, m)

    def finish(self, reason: str) -> None:
        if not reason.strip():
            raise ValueError("say why the campaign is ending; it goes on the record")
        m = self.meta()
        m.update(finished=True, ended_at=now(), end_reason=reason.strip())
        self._event(m, "finished", reason.strip())
        write_json(self.meta_path, m)

    def reopen(self, reason: str) -> None:
        if not reason.strip():
            raise ValueError("say why the campaign is being reopened; it goes on the record")
        m = self.meta()
        m.update(finished=False, ended_at=None, end_reason="")
        self._event(m, "reopened", reason.strip())
        write_json(self.meta_path, m)

    def edit_info(self, updates: dict[str, Any], reason: str = "") -> dict[str, Any]:
        m = self.meta()
        info = m["info"]
        changed = {k: str(v).strip() for k, v in updates.items()
                   if k in INFO_FIELDS and k != "name" and str(v).strip() != str(info.get(k, "")).strip()}
        if not changed:
            return info
        material = sorted(set(changed) & MATERIAL_FIELDS)
        if material and self.runs() and not reason.strip():
            raise ValueError(
                f"{', '.join(material)} {'says' if len(material) == 1 else 'say'} what the recorded runs are "
                f"measurements of. Changing {'it' if len(material) == 1 else 'them'} after runs exist needs a reason.")
        for k, v in changed.items():
            self._event(m, f"{k} edited", f"{info.get(k, '')!r} -> {v!r}" + (f": {reason.strip()}" if reason.strip() else ""))
            info[k] = v
        write_json(self.meta_path, m)
        return info

    def edit_settings(self, updates: dict[str, Any]) -> dict[str, Any]:
        m = self.meta()
        new = clean_settings({**m.get("settings", {}), **updates})
        if new != m.get("settings"):
            self._event(m, "model settings edited", json.dumps(new))
            m["settings"] = new
            write_json(self.meta_path, m)
        return new

    def edit_instrument(self, updates: dict[str, Any], reason: str = "") -> dict[str, Any]:
        """How runs reach the instrument. Nothing here is a secret: logons live in the environment, not in the folder."""
        m = self.meta()
        old = I.clean(m.get("instrument"))
        new = I.clean({**old, **{k: v for k, v in updates.items() if k in I.DEFAULTS}})
        changed = sorted(k for k in new if new[k] != old[k])
        if not changed:
            return old
        pend = self.pending()
        if pend is not None and not pend.get("trace") and I.is_live(pend.get("instrument")):
            raise RuntimeError("A run is on the instrument. Its settings can be changed once that run has ended.")
        material = sorted(set(changed) & I.MATERIAL)
        if material and self.runs() and not reason.strip():
            raise ValueError(
                f"{', '.join(k.replace('_', ' ') for k in material)} {'says' if len(material) == 1 else 'say'} how the "
                f"recorded runs were injected. Changing {'it' if len(material) == 1 else 'them'} after runs exist needs a reason.")
        detail = "; ".join(f"{k}: {old[k]!r} -> {new[k]!r}" for k in changed)
        self._event(m, "instrument settings edited", detail + (f": {reason.strip()}" if reason.strip() else ""))
        m["instrument"] = new
        write_json(self.meta_path, m)
        return new

    def save_benchmark(self, result: dict[str, Any], line: str) -> None:
        """Keep the deployment benchmark with the campaign it was run for. Its tokens are not the campaign's."""
        write_json(self.benchmark_path, result)
        m = self.meta()
        self._event(m, "deployment benchmarked", line)
        write_json(self.meta_path, m)

    def log_call(self, entry: dict[str, Any]) -> None:
        with open(self.transcript_path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
        m = self.meta()
        u = m.setdefault("usage", {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0, "seconds": 0.0})
        u["calls"] += 1
        u["prompt_tokens"] += int(entry.get("usage", {}).get("prompt_tokens", 0))
        u["completion_tokens"] += int(entry.get("usage", {}).get("completion_tokens", 0))
        u["seconds"] = round(u["seconds"] + float(entry.get("usage", {}).get("latency_s", 0)), 1)
        write_json(self.meta_path, m)

    def transcript(self) -> list[dict[str, Any]]:
        if not self.transcript_path.exists():
            return []
        out = []
        for line in self.transcript_path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                out.append(json.loads(line))
        return out

    # ── the flat record ─────────────────────────────────────────────────
    def write_csv(self) -> bool:
        """Rewrite runs.csv from the record. False when the file could not be replaced.

        The CSV is a mirror of runs.json, never the record. On Windows a file that
        is open in Excel cannot be replaced, and that must not fail a recording
        whose run is already written: the mirror catches up on the next write.
        """
        best = self.best()
        cols = ["run", "source", "method", "start_b", "end_b", "duration_min", "temperature_c", "gradient",
                "n_peaks", "first_peak_min", "last_peak_min", "n_unresolved", "verdict", "verdict_by",
                "compared_to", "best_after", "is_best", "rationale", "expectation", "summary", "reason", "note",
                "trace", "recorded_at"]
        buf = io.StringIO()
        w = csv.DictWriter(buf, fieldnames=cols, extrasaction="ignore", lineterminator="\n")
        w.writeheader()
        for r in self.runs():
            g = r["method"]["gradient"]
            rd = r.get("reading") or {}
            w.writerow({
                **r, "method": M.describe(r["method"]), "start_b": g[0]["pct_b"], "end_b": g[-1]["pct_b"],
                "duration_min": g[-1]["time_min"], "temperature_c": r["method"]["temperature_c"],
                "gradient": "; ".join(f"{n['time_min']:g} min {n['pct_b']:g} %B" for n in g),
                "n_peaks": rd.get("n_peaks", ""), "first_peak_min": rd.get("first_peak_min", ""),
                "last_peak_min": rd.get("last_peak_min", ""),
                "n_unresolved": len(rd["unresolved"]) if "unresolved" in rd else "",
                "summary": rd.get("summary", ""), "reason": rd.get("reason", ""),
                "is_best": "yes" if r["run"] == best else "",
            })
        tmp = self.csv_path.with_suffix(".csv.tmp")
        try:
            tmp.write_text(buf.getvalue(), encoding="utf-8-sig")   # the BOM is for Excel
            os.replace(tmp, self.csv_path)
        except OSError:
            tmp.unlink(missing_ok=True)
            return False
        return True

    # ── what the page shows everywhere ──────────────────────────────────
    def summary(self) -> dict[str, Any]:
        m = self.meta()
        runs = self.runs()
        best = m.get("best")
        best_run = next((r for r in runs if r["run"] == best), None)
        return {
            "root": str(self.root), "slug": self.slug, "name": m["info"].get("name") or self.slug,
            "sample": m["info"].get("sample", ""), "column": m["info"].get("column", ""),
            "created_at": m.get("created_at"), "n_runs": len(runs), "budget": int(m["budget"]),
            "best": best, "best_method": M.describe(best_run["method"]) if best_run else None,
            "best_n_peaks": (best_run.get("reading") or {}).get("n_peaks") if best_run else None,
            "finished": bool(m.get("finished")), "archived": bool(m.get("archived")),
            "max_segments": m["limits"]["max_segments"],
            "usage": m.get("usage", {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0, "seconds": 0.0}),
            "in_flight": self.pending() is not None, "instrument_mode": I.clean(m.get("instrument"))["mode"],
        }


# ── creating and finding campaigns ──────────────────────────────────────────
def is_campaign(path: str | Path) -> bool:
    p = Path(path)
    return (p / MARKER).exists() and (p / "campaign.json").exists()


def open_campaign(path: str | Path) -> Campaign:
    if not is_campaign(path):
        raise ValueError(
            f"{path} is not a Gradient LLM campaign folder. One holds a campaign.json, a runs.json and a "
            f"traces/ folder; you may be one level too high or too low.")
    c = Campaign(path)
    remember(c.root)
    return c


def create(parent_dir: str | Path, info: dict[str, Any], *, limits: Optional[dict] = None,
           settings: Optional[dict] = None, budget: int = DEFAULT_BUDGET) -> Campaign:
    name = str(info.get("name") or "").strip()
    if not name:
        raise ValueError("the campaign needs a name; it names the folder")
    parent = Path(os.path.expanduser(str(parent_dir))).resolve()
    if not parent.is_dir():
        raise ValueError(f"{parent} is not a folder. Choose where the campaign folder should be created.")
    if is_campaign(parent):
        raise ValueError(f"{parent} is itself a campaign folder. Step up one level and create the new campaign there.")
    budget = int(budget)
    if budget < 1:
        raise ValueError("the budget must be at least one method")
    lim = M.clean_limits(limits)
    st = clean_settings(settings)
    root = parent / slugify(name)
    k = 2
    while root.exists():
        root = parent / f"{slugify(name)}-{k}"
        k += 1
    (root / "traces").mkdir(parents=True)
    c = Campaign(root)
    meta = {
        "format": 1, "app_version": APP_VERSION, "created_at": now(),
        "info": {f: str(info.get(f) or "").strip() for f in INFO_FIELDS},
        "limits": lim, "settings": st, "instrument": I.clean(None), "budget": budget, "budget_original": budget,
        "finished": False, "ended_at": None, "end_reason": "", "best": None, "archived": False,
        "usage": {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0, "seconds": 0.0},
        "history": [{"when": now(), "event": "created", "detail": f"budget {budget} methods"}],
    }
    write_json(c.meta_path, meta)
    write_json(c.runs_path, [])
    shutil.copyfile(PROMPT_SOURCE, c.prompt_path)
    (root / MARKER).write_text(f"gradient_llm {APP_VERSION}\n", encoding="utf-8")
    c.write_csv()
    remember(root)
    return c


def archive(c: Campaign, archived: bool = True) -> None:
    c._update(archived=bool(archived))


def _load_registry() -> list[str]:
    try:
        return [str(p) for p in json.loads(REGISTRY.read_text(encoding="utf-8"))]
    except (OSError, ValueError):
        return []


def remember(path: str | Path) -> None:
    p = str(Path(path).resolve())
    paths = [p] + [q for q in _load_registry() if q != p]
    try:
        REGISTRY.parent.mkdir(parents=True, exist_ok=True)
        REGISTRY.write_text(json.dumps(paths[:40], indent=2), encoding="utf-8")
    except OSError:
        pass                                    # the list of recents is a convenience, never a requirement


def recent() -> list[dict[str, Any]]:
    out = []
    for p in _load_registry():
        if is_campaign(p):
            try:
                out.append(Campaign(p).summary())
            except Exception:                   # noqa: BLE001 - a damaged folder must not hide the others
                continue
    return out
