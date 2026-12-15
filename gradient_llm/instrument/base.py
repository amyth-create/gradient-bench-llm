"""base.py - what the loop needs from an instrument, and the campaign's settings for one.

An instrument does five things, and the loop calls nothing else:

    preflight(cfg)                 is it there, is it idle, does the template open
    submit(cfg, job)               create the sequence for one injection and start it
    status(cfg, handle)            queued | running | uploading | finished | failed | cancelled | not_queued
    fetch(cfg, handle, out, head)  write the finished run's detector trace to ``out`` as text
    abort(cfg, handle)             stop this run, and only this run

``cfg`` is the ``instrument`` block of campaign.json. ``handle`` is what
``submit`` returned, kept in state.json, so a run survives a restart of this
app: the data system owns the run, this app only asks about it.

The instrument never decides anything about the method. The gate
(``core.method.check``) has already passed the method before ``submit`` is
called, and the analyst has pressed the button that says inject.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping, Optional, Protocol, Sequence

MODES = ("manual", "chromeleon", "simulated")

DEFAULTS: dict[str, Any] = {
    "mode": "manual",              # manual: the analyst runs the method and uploads the export
    "instrument": "",              # name or URL of the instrument in the data system
    "template_method": "",         # URL of the instrument method every run is a copy of
    "folder": "",                  # URL of the folder (or data vault) the sequences are created in
    "processing_method": "",       # optional URL; copied into each sequence
    "injection_volume": None,      # µL; blank leaves the data system's default
    "position": "",                # vial position, as the autosampler names it
    "channel": "",                 # the detector channel to read, e.g. UV_VIS_1
    "pct_b_path": "",              # the template's symbol for %B, e.g. PumpModule.Pump.%B.Value
    "temperature_path": "",        # the template's symbol for the oven set point
    "wash_pct_b": None,            # optional column wash after the gradient
    "wash_ramp_min": 0.5,
    "wash_hold_min": 2.0,
    "watch": [],                   # live properties shown while a run is on, e.g. the pump pressure
}

#: Changing one of these after runs exist means earlier and later runs were not injected the same way.
MATERIAL = {"mode", "instrument", "template_method", "injection_volume", "channel", "pct_b_path",
            "temperature_path", "wash_pct_b", "wash_ramp_min", "wash_hold_min"}
REQUIRED = {"chromeleon": ("instrument", "template_method", "folder", "pct_b_path", "temperature_path"),
            "simulated": (), "manual": ()}
LABELS = {"instrument": "the instrument", "template_method": "the template instrument method",
          "folder": "the folder for new sequences", "pct_b_path": "the template's %B symbol",
          "temperature_path": "the template's oven temperature symbol"}

#: A run in one of these states is on the instrument: nothing else may be injected or uploaded for it.
LIVE = ("submitting", "queued", "running", "uploading", "finished")
#: The app does not know whether the run is on the instrument: the analyst has to look before it is sent again.
UNSURE = ("unknown", "detached")
STATES = LIVE + UNSURE + ("collected", "failed", "cancelled")


def is_live(block: Optional[Mapping[str, Any]]) -> bool:
    """True while a run is, or may be, on the instrument and this app is still watching it.

    ``unknown`` with a sequence URL counts: the sequence exists and can be asked about.
    """
    block = block or {}
    return block.get("state") in LIVE or (block.get("state") == "unknown" and bool(block.get("sequence_url")))


class InstrumentError(RuntimeError):
    """The instrument or the data system refused, failed or did not answer.

    ``unknown`` is True when the outcome is not known (a timeout, a crash): the
    run may or may not be on the instrument, and the analyst has to look.
    ``response`` is whatever the driver did report, e.g. the URL of a sequence
    that was created but not started.
    """

    def __init__(self, message: str, details: Sequence[str] = (), *, unknown: bool = False,
                 response: Optional[Mapping[str, Any]] = None):
        super().__init__(message)
        self.details = [str(d) for d in details]
        self.unknown = unknown
        self.response = dict(response or {})

    def __str__(self) -> str:
        head = super().__str__()
        return head if not self.details else head + " " + "; ".join(self.details[:6])


class Instrument(Protocol):
    name: str

    def preflight(self, cfg: Mapping[str, Any]) -> dict[str, Any]: ...
    def submit(self, cfg: Mapping[str, Any], job: Mapping[str, Any]) -> dict[str, Any]: ...
    def status(self, cfg: Mapping[str, Any], handle: Mapping[str, Any]) -> dict[str, Any]: ...
    def fetch(self, cfg: Mapping[str, Any], handle: Mapping[str, Any], out: Path, header: Sequence[str]) -> dict[str, Any]: ...
    def abort(self, cfg: Mapping[str, Any], handle: Mapping[str, Any]) -> dict[str, Any]: ...


# ── the settings ────────────────────────────────────────────────────────────
def _opt_num(v: Any, what: str, lo: float, hi: float) -> Optional[float]:
    if v is None or (isinstance(v, str) and not v.strip()):
        return None
    try:
        x = float(v)
    except (TypeError, ValueError):
        raise ValueError(f"{what} must be a number or blank, got {v!r}")
    if not lo <= x <= hi:
        raise ValueError(f"{what} must lie between {lo:g} and {hi:g}")
    return x


def clean(raw: Optional[Mapping[str, Any]]) -> dict[str, Any]:
    """Defaults filled in, text trimmed, numbers coerced and checked."""
    cfg = {k: (list(v) if isinstance(v, list) else v) for k, v in DEFAULTS.items()}
    raw = raw or {}
    mode = str(raw.get("mode") or "manual").strip().lower()
    if mode not in MODES:
        raise ValueError(f"the instrument mode must be one of {', '.join(MODES)}")
    cfg["mode"] = mode
    for k in ("instrument", "template_method", "folder", "processing_method", "position", "channel",
              "pct_b_path", "temperature_path"):
        if k in raw:
            cfg[k] = str(raw[k] or "").strip()
    cfg["injection_volume"] = _opt_num(raw.get("injection_volume"), "the injection volume (µL)", 0.01, 5000)
    cfg["wash_pct_b"] = _opt_num(raw.get("wash_pct_b"), "the wash %B", 0, 100)
    ramp = _opt_num(raw.get("wash_ramp_min", DEFAULTS["wash_ramp_min"]), "the wash ramp (min)", 0.1, 60)
    hold = _opt_num(raw.get("wash_hold_min", DEFAULTS["wash_hold_min"]), "the wash hold (min)", 0, 120)
    cfg["wash_ramp_min"] = DEFAULTS["wash_ramp_min"] if ramp is None else ramp
    cfg["wash_hold_min"] = DEFAULTS["wash_hold_min"] if hold is None else hold
    watch = raw.get("watch") or []
    if isinstance(watch, str):
        watch = watch.replace("\n", ",").split(",")
    cfg["watch"] = [str(w).strip() for w in watch if str(w).strip()][:8]
    for k in ("template_method", "folder", "processing_method"):
        if cfg[k] and "://" not in cfg[k]:
            raise ValueError(f"{k.replace('_', ' ')} must be the item's URL in the data system "
                             f"(chrom://server/vault/folder/name), not {cfg[k]!r}")
    return cfg


def missing(cfg: Mapping[str, Any]) -> list[str]:
    """What still has to be filled in before this instrument can take a run."""
    return [LABELS[k] for k in REQUIRED.get(cfg.get("mode", "manual"), ()) if not str(cfg.get(k) or "").strip()]


def wash(cfg: Mapping[str, Any]) -> dict[str, Any]:
    return {"wash_pct_b": cfg.get("wash_pct_b"), "wash_ramp_min": cfg.get("wash_ramp_min", 0.5),
            "wash_hold_min": cfg.get("wash_hold_min", 0.0)}


# ── the export, as both drivers write it ────────────────────────────────────
def write_export(out: Path, head: Sequence[tuple[str, str]], extra: Sequence[str], t, y, signal_unit: str = "mAU") -> None:
    """Header lines, a blank line, a column title, then ``time<TAB>signal`` rows.

    The same layout ChromeleonBridge writes, so a simulated trace goes through
    exactly the parser a real one does.
    """
    lines = [f"{k}\t{v}" for k, v in head]
    lines += [str(x).replace("\r", " ").replace("\n", " ") for x in extra]
    lines += ["Time unit\tmin", f"Signal unit\t{signal_unit}", "", f"Time (min)\tValue ({signal_unit})"]
    lines += [f"{a:.6f}\t{b:.6f}" for a, b in zip(t, y)]
    Path(out).write_text("\n".join(lines) + "\n", encoding="utf-8")


# ── the preflight, as a list the analyst can read ───────────────────────────
def _leading_number(text: Any) -> Optional[float]:
    import re
    m = re.match(r"\s*([+-]?\d+(?:\.\d+)?)", str(text or ""))
    return float(m.group(1)) if m else None


def _walk(steps: Sequence[Mapping[str, Any]]):
    for s in steps or []:
        yield s
        yield from _walk(s.get("steps") or [])


def report(cfg: Mapping[str, Any], pre: Mapping[str, Any]) -> dict[str, Any]:
    """Turn a driver's preflight answer into checks, and into suggestions for the two symbols.

    Symbol names belong to the instrument's configuration (``PumpModule.Pump``
    on one system, ``Pump_1`` on the next), so they are read out of the
    template and offered, never assumed.
    """
    checks: list[dict[str, Any]] = []
    def add(name: str, ok: bool, detail: str = "") -> None:
        checks.append({"name": name, "ok": bool(ok), "detail": detail})

    inst, queue = pre.get("instrument") or {}, pre.get("queue") or {}
    add("The instrument is connected", inst.get("connection") == "Completed",
        f"{inst.get('name', '')} ({inst.get('connection', 'unknown')})")
    add("The instrument is idle", inst.get("run_state") in ("Idle", "MonitoringBaseline"), str(inst.get("run_state", "")))
    holder, me = str(inst.get("user_with_control") or ""), str(pre.get("user") or "")
    add("Nobody else has control of it", not holder or holder.lower() == me.lower(),
        f"{holder} has control" if holder else "")
    waiting = [i for i in queue.get("items") or [] if not i.get("over")]
    add("Its queue is idle and empty", queue.get("state") == "Idle" and not waiting,
        f"queue {queue.get('state', 'unknown')}, {len(waiting)} waiting")
    if pre.get("folder"):
        f = pre["folder"]
        add("The folder for new sequences can be written to", not f.get("read_only"), str(f.get("url", "")))

    out: dict[str, Any] = {"checks": checks, "candidates": {"pct_b": [], "temperature": []}, "template": None,
                           "online": pre.get("online") or {}, "simulated": bool(pre.get("simulated"))}
    method = pre.get("method")
    if method:
        stages = method.get("stages") or []
        add("The template is a separation method", method.get("script_type") == "SeparationMethod",
            f"{method.get('name', '')} ({method.get('script_type', '')})")
        run = next((s for s in stages if str(s.get("name", "")).lower() == "run"), None)
        add("The template has a Run stage", run is not None)
        add("The template has a StopRun stage", any(str(s.get("name", "")).lower() == "stoprun" for s in stages))
        everywhere = [(s, ts, st) for s in stages for ts in s.get("time_steps") or [] for st in _walk(ts.get("steps") or [])]
        paths = sorted({str(st.get("path")) for _, _, st in everywhere if st.get("path")})
        out["candidates"] = {
            "pct_b": [p for p in paths if p.endswith("%B.Value") or p.endswith("%B")],
            "temperature": [p for p in paths if "temperature" in p.lower() and "nominal" in p.lower()],
        }
        b_path, t_path = str(cfg.get("pct_b_path") or ""), str(cfg.get("temperature_path") or "")
        nodes = []
        for ts in (run or {}).get("time_steps") or []:
            for st in ts.get("steps") or []:            # top level only: that is where the bridge rewrites the timetable
                if b_path and st.get("path") == b_path:
                    nodes.append({"time_min": ts.get("time_min"), "pct_b": _leading_number(st.get("value")),
                                  "value": st.get("value")})
        temps = [st.get("value") for _, _, st in everywhere if t_path and st.get("path") == t_path]
        if b_path:
            add("The %B symbol is programmed in the template's Run stage", len(nodes) >= 1,
                f"{b_path}: {len(nodes)} time steps" if nodes else
                f"{b_path} is not in the Run stage. Found: {', '.join(out['candidates']['pct_b']) or 'no %B symbol'}")
        else:
            add("The %B symbol is chosen", False, "Found in the template: " + (", ".join(out["candidates"]["pct_b"]) or "none"))
        if t_path:
            add("The oven temperature symbol is set in the template", len(temps) >= 1,
                f"{t_path} = {temps[0]}" if temps else
                f"{t_path} is not in the template. Found: {', '.join(out['candidates']['temperature']) or 'no temperature set point'}")
        else:
            add("The oven temperature symbol is chosen", False,
                "Found in the template: " + (", ".join(out["candidates"]["temperature"]) or "none"))
        stop = next((s for s in stages if str(s.get("name", "")).lower() == "stoprun"), None)
        out["template"] = {"name": method.get("name"), "gradient": nodes, "temperature": temps[0] if temps else None,
                           "stop_min": (stop or {}).get("time_min"), "symbols": paths}
    elif cfg.get("mode") == "chromeleon":
        add("The template instrument method opens", False, "no template is set")
    out["ok"] = all(c["ok"] for c in checks)
    return out
