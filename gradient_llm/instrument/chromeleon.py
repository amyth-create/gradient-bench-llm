"""chromeleon.py - Thermo Scientific Chromeleon 7, through ChromeleonBridge.exe.

The Chromeleon SDK is a .NET Framework library that only loads on a PC with
Chromeleon installed, so it lives in its own small program (``bridge/``) and
this module starts that program once per question:

    ChromeleonBridge.exe <command> request.json response.json

One command, one process, one answer. Nothing stays connected between calls,
so a run on the instrument does not depend on this app staying up.

Where the program is and who it logs on as come from the environment (or the
project's ``.env``), never from a campaign folder:

    CHROMELEON_BRIDGE      path of ChromeleonBridge.exe
    CHROMELEON_USER        only when Chromeleon's user management is on
    CHROMELEON_PASSWORD
    CHROMELEON_ROLE        only when the user has more than one role

The password is handed to the bridge in its environment. It is never written
to a request file, a log or a campaign folder, and never sent to the page.
"""
from __future__ import annotations

import json
import os
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

from ..core import llm as LLM
from .base import InstrumentError

BRIDGE_VAR = "CHROMELEON_BRIDGE"
DEFAULT_BRIDGE = LLM.PROJECT_ROOT / "bridge" / "ChromeleonBridge" / "bin" / "Release" / "ChromeleonBridge.exe"
PASSED = ("CHROMELEON_USER", "CHROMELEON_PASSWORD", "CHROMELEON_ROLE")
TIMEOUTS = {"version": 30, "info": 180, "describe": 180, "preflight": 240, "submit": 420, "status": 180,
            "export": 300, "abort": 240}
_ONE_AT_A_TIME = threading.Lock()


def _env_file() -> dict[str, str]:
    path = LLM.env_file()
    try:
        from dotenv import dotenv_values
        return {k: (v or "") for k, v in dotenv_values(path).items()} if path.exists() else {}
    except ImportError:
        return {}


def _setting(name: str, from_file: Mapping[str, str]) -> str:
    return (os.environ.get(name) or from_file.get(name) or "").strip().strip('"').strip("'")


def bridge_path() -> Path:
    p = _setting(BRIDGE_VAR, _env_file())
    return Path(p).expanduser() if p else DEFAULT_BRIDGE


def status() -> dict[str, Any]:
    """What the page may see about the bridge. No credentials."""
    ff = _env_file()
    p = bridge_path()
    out = {"bridge": str(p), "found": p.is_file(), "windows": os.name == "nt", "user": _setting("CHROMELEON_USER", ff),
           "has_password": bool(_setting("CHROMELEON_PASSWORD", ff)), "env_file": str(LLM.env_file())}
    if not out["found"]:
        out["reason"] = (f"ChromeleonBridge.exe was not found at {p}. Build it on the Chromeleon PC (see bridge/README.md) "
                         f"and set {BRIDGE_VAR} in {LLM.env_file()} if it lives somewhere else.")
    return out


class Chromeleon:
    name = "chromeleon"

    def __init__(self, bridge: Optional[Path] = None):
        self._bridge = Path(bridge) if bridge else None

    # ── one question to the bridge ──────────────────────────────────────
    def call(self, command: str, request: Optional[Mapping[str, Any]] = None, *, changes_instrument: bool = False) -> dict[str, Any]:
        exe = self._bridge or bridge_path()
        if not exe.is_file():
            raise InstrumentError(status().get("reason") or f"ChromeleonBridge.exe was not found at {exe}.")
        ff = _env_file()
        env = dict(os.environ)
        for k in PASSED:
            v = _setting(k, ff)
            if v:
                env[k] = v
        env["CHROMELEON_NO_DIALOG"] = "1"            # a logon dialog nobody can see would hang the call
        with tempfile.TemporaryDirectory(prefix="gradient-llm-bridge-") as tmp:
            req, resp = Path(tmp) / "request.json", Path(tmp) / "response.json"
            req.write_text(json.dumps(dict(request or {}), ensure_ascii=False), encoding="utf-8")
            try:
                with _ONE_AT_A_TIME:
                    done = subprocess.run([str(exe), command, str(req), str(resp)], env=env, capture_output=True,
                                          timeout=TIMEOUTS.get(command, 180), cwd=str(exe.parent))
            except subprocess.TimeoutExpired:
                raise InstrumentError(
                    f"The Chromeleon bridge did not answer within {TIMEOUTS.get(command, 180)} s ({command}).",
                    unknown=changes_instrument)
            except OSError as e:
                raise InstrumentError(f"The Chromeleon bridge could not be started ({exe}): {e}. It runs on the "
                                      f"Windows PC that has Chromeleon installed.")
            try:
                data = json.loads(resp.read_text(encoding="utf-8-sig"))
            except (OSError, ValueError):
                tail = (done.stderr or done.stdout or b"").decode("utf-8", "replace").strip()[-600:]
                raise InstrumentError(
                    f"The Chromeleon bridge ended without an answer ({command}, exit code {done.returncode}).",
                    [tail] if tail else [], unknown=changes_instrument)
        if not isinstance(data, dict):
            raise InstrumentError(f"The Chromeleon bridge answered with something that is not an object ({command}).",
                                  unknown=changes_instrument)
        if not data.get("ok"):
            raise InstrumentError(str(data.get("error") or f"The Chromeleon bridge reported a failure ({command})."),
                                  [str(d) for d in (data.get("details") or [])], response=data)
        return data

    # ── the five things an instrument does ──────────────────────────────
    def preflight(self, cfg: Mapping[str, Any]) -> dict[str, Any]:
        req = {"instrument": cfg["instrument"], "watch": list(cfg.get("watch") or [])}
        for k in ("template_method", "folder"):
            if cfg.get(k):
                req[k] = cfg[k]
        return self.call("preflight", req)

    def submit(self, cfg: Mapping[str, Any], job: Mapping[str, Any]) -> dict[str, Any]:
        injection = {"name": job["injection_name"], "comment": job.get("comment", "")}
        if cfg.get("injection_volume") is not None:
            injection["volume"] = cfg["injection_volume"]
        if cfg.get("position"):
            injection["position"] = cfg["position"]
        req = {
            "instrument": cfg["instrument"], "folder": cfg["folder"], "template_method": cfg["template_method"],
            "sequence_name": job["sequence_name"], "method_name": job["method_name"],
            "description": job.get("description", ""),
            "symbols": {"pct_b": cfg["pct_b_path"], "temperature": cfg["temperature_path"]},
            "program": [{"time_min": n["time_min"], "pct_b": n["pct_b"]} for n in job["program"]],
            "temperature_c": job["temperature_c"], "injection": injection, "start": True,
            # Sequences this campaign queued before: the bridge takes its own ended ones off the queue, nobody else's.
            "mine": [str(u) for u in job.get("earlier_sequences", [])],
        }
        if cfg.get("processing_method"):
            req["processing_method"] = cfg["processing_method"]
        try:
            res = self.call("submit", req, changes_instrument=True)
        except InstrumentError as e:
            # A sequence that was created and whose start then failed is not known to be idle.
            if e.response.get("kind") == "queue" and e.response.get("sequence_url"):
                e.unknown = True
            raise
        return {k: res.get(k) for k in ("sequence_url", "injection_url", "method_url", "applied", "warnings",
                                        "ready_check", "method_check") if res.get(k) is not None}

    def status(self, cfg: Mapping[str, Any], handle: Mapping[str, Any]) -> dict[str, Any]:
        return self.call("status", {"sequence_url": handle["sequence_url"], "instrument": cfg["instrument"],
                                    "watch": list(cfg.get("watch") or [])})

    def fetch(self, cfg: Mapping[str, Any], handle: Mapping[str, Any], out: Path, header: Sequence[str]) -> dict[str, Any]:
        req = {"sequence_url": handle["sequence_url"], "out": str(out), "header": list(header)}
        if cfg.get("channel"):
            req["channel"] = cfg["channel"]
        return self.call("export", req)

    def abort(self, cfg: Mapping[str, Any], handle: Mapping[str, Any]) -> dict[str, Any]:
        return self.call("abort", {"instrument": cfg["instrument"], "sequence_url": handle["sequence_url"]},
                         changes_instrument=True)

    # ── for the Setup tab ───────────────────────────────────────────────
    def info(self) -> dict[str, Any]:
        return self.call("info")

    def describe(self, method_url: str) -> dict[str, Any]:
        return self.call("describe", {"method": method_url})
