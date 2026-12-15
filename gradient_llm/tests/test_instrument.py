"""The instrument stage, offline: the pump programme, the settings, the loop with a
simulated instrument, and the Chromeleon client against a stand-in for the bridge.

No test touches Chromeleon. ``Simulated`` stands behind the instrument seam the
way ``Scripted`` stands behind the model's, and the bridge is replaced by a
small script that answers the same files-in, files-out protocol.
"""
from __future__ import annotations

import json
import os
import stat
import sys
import time

import pytest

from gradient_llm import instrument as I
from gradient_llm import loop as L
from gradient_llm.core import method as M
from gradient_llm.core import trace as T
from gradient_llm.core.demo import demo_asker
from gradient_llm.instrument import chromeleon as CM
from gradient_llm.instrument.simulated import chromatogram
from gradient_llm.store import campaign as C

METHOD = {"gradient": [{"time_min": 0, "pct_b": 5}, {"time_min": 20, "pct_b": 95}], "temperature_c": 40}
CHROMELEON = {"mode": "chromeleon", "instrument": "HPLC_1", "template_method": "chrom://pc/Vault/Templates/Scout.instmeth",
              "folder": "chrom://pc/Vault/GradientLLM", "pct_b_path": "PumpModule.Pump.%B.Value",
              "temperature_path": "ColumnOven.Temperature.Nominal", "injection_volume": 5, "position": "RA1",
              "channel": "UV_VIS_1"}


@pytest.fixture
def campaign(tmp_path, monkeypatch):
    monkeypatch.setattr(C, "REGISTRY", tmp_path / "registry" / "recent.json")
    c = C.create(tmp_path, {"name": "Bench mix", "sample": "seven standards"}, budget=4)
    c.edit_instrument({"mode": "simulated"})
    return c


def instant(**kw):
    return I.Simulated(seconds_per_min=0.0, **kw)


# ── the pump programme ──────────────────────────────────────────────────────
def test_program_is_the_gradient_without_a_wash():
    assert M.program(METHOD) == [{"time_min": 0.0, "pct_b": 5.0}, {"time_min": 20.0, "pct_b": 95.0}]


def test_program_adds_a_wash_ramp_and_hold():
    m = {"gradient": [{"time_min": 0, "pct_b": 5}, {"time_min": 15, "pct_b": 60}], "temperature_c": 40}
    assert M.program(m, wash_pct_b=95, wash_ramp_min=0.5, wash_hold_min=2) == [
        {"time_min": 0.0, "pct_b": 5.0}, {"time_min": 15.0, "pct_b": 60.0},
        {"time_min": 15.5, "pct_b": 95.0}, {"time_min": 17.5, "pct_b": 95.0}]


def test_a_wash_below_the_final_b_is_a_hold_and_never_a_fall():
    p = M.program(METHOD, wash_pct_b=90, wash_ramp_min=0.5, wash_hold_min=2)
    assert p[-1] == {"time_min": 22.0, "pct_b": 95.0} and len(p) == 3
    with pytest.raises(ValueError, match="between 0 and 100"):
        M.program(METHOD, wash_pct_b=120)


# ── the settings ────────────────────────────────────────────────────────────
def test_settings_default_to_manual_and_say_what_is_missing():
    cfg = I.clean(None)
    assert cfg["mode"] == "manual" and I.missing(cfg) == []
    need = I.missing(I.clean({"mode": "chromeleon", "instrument": "HPLC_1"}))
    assert "the template instrument method" in need and "the instrument" not in need and len(need) == 4
    assert I.missing(I.clean(CHROMELEON)) == []


@pytest.mark.parametrize("bad, word", [
    ({"mode": "agilent"}, "mode"),
    ({"mode": "chromeleon", "template_method": "Scout"}, "URL"),
    ({"injection_volume": "lots"}, "number"),
    ({"wash_pct_b": 140}, "between 0 and 100"),
])
def test_settings_are_checked(bad, word):
    with pytest.raises(ValueError, match=word):
        I.clean(bad)


def test_material_settings_need_a_reason_once_runs_exist(campaign, tmp_path):
    c = campaign
    L.manual(c, METHOD)
    L.submit_run(c, instant())
    L.poll(c, instant())
    L.skip_read(c)
    L.record(c)
    with pytest.raises(ValueError, match="needs a reason"):
        c.edit_instrument({"wash_pct_b": 95})
    c.edit_instrument({"position": "RA2"})                                    # where the vial sits is not material
    c.edit_instrument({"wash_pct_b": 95}, "the column carried over")
    events = [h["event"] for h in c.meta()["history"]]
    assert events.count("instrument settings edited") == 3 and c.instrument()["wash_pct_b"] == 95


# ── the loop with an instrument ─────────────────────────────────────────────
def test_full_loop_through_the_instrument(campaign):
    c, inst, ask = campaign, instant(), demo_asker()
    c.edit_instrument({"wash_pct_b": 100, "wash_hold_min": 1})
    L.suggest(c, ask)
    p = L.submit_run(c, inst, run=1)
    assert L.pending_step(p) == "running" and p["instrument"]["state"] == "queued"
    assert p["instrument"]["sequence_name"].startswith("bench-mix-run01-")
    job = inst.submitted[0]
    assert job["program"][:2] == p["method"]["gradient"] and job["program"][-1]["pct_b"] == 100
    assert job["temperature_c"] == p["method"]["temperature_c"]

    p = L.poll(c, inst)
    assert p["trace"] == "run01.txt" and p["instrument"]["state"] == "collected" and L.pending_step(p) == "read"
    assert p["original_name"] == p["instrument"]["sequence_name"] + ".txt"
    assert p["trace_facts"]["t_end"] == pytest.approx(job["program"][-1]["time_min"], abs=0.01)
    text = c.trace_path("run01.txt").read_text()
    assert text.startswith("SIMULATED export") and "Run\t1" in text

    L.read(c, ask)
    run = L.record(c)
    assert run["instrument"]["sequence_url"].startswith("sim://") and run["instrument"]["program"] == job["program"]
    assert c.pending() is None and c.best() == 1


def test_nothing_is_injected_for_a_stale_page_or_twice(campaign):
    c, inst = campaign, instant()
    L.manual(c, METHOD)
    with pytest.raises(RuntimeError, match="out of date"):
        L.submit_run(c, inst, run=7)
    slow = I.Simulated(seconds_per_min=60.0)
    L.submit_run(c, slow, run=1)
    with pytest.raises(RuntimeError, match="already on the instrument"):
        L.submit_run(c, slow, run=1)
    assert len(inst.submitted) == 0 and len(slow.submitted) == 1


def test_manual_mode_and_missing_settings_refuse(campaign):
    c = campaign
    L.manual(c, METHOD)
    c.edit_instrument({"mode": "manual"})
    with pytest.raises(RuntimeError, match="manual"):
        L.submit_run(c, instant())
    c.edit_instrument({"mode": "chromeleon", "instrument": "HPLC_1"})
    with pytest.raises(ValueError, match="template"):
        L.submit_run(c, instant())
    assert c.pending().get("instrument") is None


def test_a_method_outside_the_limits_never_reaches_the_instrument(campaign):
    c, inst = campaign, instant()
    L.manual(c, METHOD)
    p = c.pending()
    p["method"]["temperature_c"] = 95                                          # state.json edited by hand
    c.save_pending(p)
    with pytest.raises(ValueError, match="will not be injected"):
        L.submit_run(c, inst)
    assert inst.submitted == []


def test_a_live_run_blocks_upload_and_is_stopped_by_discard(campaign, tmp_path):
    c, inst = campaign, I.Simulated(seconds_per_min=60.0)
    L.manual(c, METHOD)
    L.submit_run(c, inst)
    assert L.poll(c, inst)["instrument"]["state"] == "running"
    f = tmp_path / "x.txt"
    I.base.write_export(f, [("x", "y")], [], *chromatogram(M.program(METHOD), 40))
    with pytest.raises(RuntimeError, match="on the instrument"):
        L.add_upload(c, f, "x.txt")
    with pytest.raises(RuntimeError, match="Stop the run"):
        L.discard(c)
    url = c.pending()["instrument"]["sequence_url"]
    L.discard(c, inst)
    assert c.pending() is None and url in inst.aborted


def test_a_stopped_run_can_be_sent_again_or_uploaded(campaign, tmp_path):
    c, inst = campaign, I.Simulated(seconds_per_min=60.0)
    L.manual(c, METHOD)
    L.submit_run(c, inst)
    p = L.abort_run(c, inst)
    assert p["instrument"]["state"] == "cancelled" and L.pending_step(p) == "upload"
    p = L.submit_run(c, instant())
    assert len(p["instrument_attempts"]) == 1 and p["instrument_attempts"][0]["state"] == "cancelled"
    p = L.poll(c, instant())
    assert p["trace"] and p["instrument"]["state"] == "collected"


def test_a_refused_start_and_a_failed_run_are_recorded_as_such(campaign):
    c = campaign
    L.manual(c, METHOD)
    with pytest.raises(I.InstrumentError, match="ready check"):
        L.submit_run(c, instant(fail="submit"))
    p = c.pending()
    assert p["instrument"]["state"] == "failed" and "Pump: not ready" in p["instrument"]["error"]
    assert L.pending_step(p) == "upload"

    bad = instant(fail="run")
    L.submit_run(c, bad)
    p = L.poll(c, bad)
    assert p["instrument"]["state"] == "failed" and "pressure limit" in p["instrument"]["error"]
    assert p["trace"] is None and len(p["instrument_attempts"]) == 1


def test_an_unanswered_start_needs_the_analyst_to_look(campaign):
    c = campaign
    L.manual(c, METHOD)

    class Silent(I.Simulated):
        def submit(self, cfg, job):
            raise I.InstrumentError("The Chromeleon bridge did not answer within 420 s (submit).", unknown=True)

    with pytest.raises(I.InstrumentError):
        L.submit_run(c, Silent())
    p = c.pending()
    assert p["instrument"]["state"] == "unknown" and L.pending_step(p) == "upload"
    with pytest.raises(RuntimeError, match="not known whether"):
        L.submit_run(c, instant())
    assert L.submit_run(c, instant(), confirm_unknown=True)["instrument"]["state"] == "queued"


def test_a_start_cut_short_by_a_restart_is_not_left_as_submitting(campaign):
    c = campaign
    L.manual(c, METHOD)
    p = c.pending()
    p["instrument"] = {"driver": "simulated", "state": "submitting", "sequence_name": "bench-mix-run01-x"}
    c.save_pending(p)
    assert L.pending_step(c.pending()) == "running"
    assert L.poll(c, instant())["instrument"]["state"] == "unknown"


def test_a_trace_that_cannot_be_collected_is_tried_again(campaign):
    c = campaign
    L.manual(c, METHOD)
    L.submit_run(c, instant())
    p = L.poll(c, instant(fail="fetch"))
    assert p["instrument"]["state"] == "finished" and "several channels" in p["instrument"]["collect_error"]
    assert L.pending_step(p) == "running" and p["trace"] is None
    p = L.poll(c, instant())
    assert p["instrument"]["state"] == "collected" and "collect_error" not in p["instrument"]


def test_a_sequence_that_left_the_queue_fails_on_the_second_look(campaign):
    c = campaign
    L.manual(c, METHOD)
    L.submit_run(c, instant())

    class Gone(I.Simulated):
        def status(self, cfg, handle):
            return {"state": "not_queued", "injection": {"status": "Idle"}}

    assert L.poll(c, Gone())["instrument"]["state"] == "queued"
    assert L.poll(c, Gone())["instrument"]["state"] == "failed"


def test_the_simulated_trace_follows_the_gradient():
    fast = chromatogram(M.program({"gradient": [{"time_min": 0, "pct_b": 5}, {"time_min": 10, "pct_b": 95}], "temperature_c": 40}), 40)
    slow = chromatogram(M.program(METHOD), 40)
    last = lambda ty: float(ty[0][ty[1] > 20][-1])                             # noqa: E731
    assert 5 < last(fast) < 10 < last(slow) < 20


# ── what several hands on state.json must not break ─────────────────────────
def test_a_campaign_from_before_the_instrument_is_manual_and_runs_as_before(campaign, tmp_path):
    c = campaign
    m = c.meta()
    del m["instrument"]                                                        # a folder written by the app before this
    C.write_json(c.meta_path, m)
    assert c.instrument()["mode"] == "manual" and c.summary()["instrument_mode"] == "manual"
    p = L.manual(c, METHOD)
    assert L.pending_step(p) == "upload" and L.program_of(c, p["method"]) == M.program(METHOD)
    f = tmp_path / "x.txt"
    I.base.write_export(f, [("x", "y")], [], *chromatogram(M.program(METHOD), 40))
    assert L.pending_step(L.add_upload(c, f, "x.txt")) == "read"
    L.skip_read(c)
    run = L.record(c)
    assert "instrument" not in run and c.best() == 1


def test_the_collected_export_tells_the_model_the_whole_pump_programme(campaign):
    c = campaign
    c.edit_instrument({"wash_pct_b": 100, "wash_ramp_min": 0.5, "wash_hold_min": 2})
    L.manual(c, {"gradient": [{"time_min": 0, "pct_b": 5}, {"time_min": 15, "pct_b": 60}], "temperature_c": 40})
    L.submit_run(c, instant())
    p = L.poll(c, instant())
    text = c.trace_path(p["trace"]).read_text()
    assert "Pump programme\t0 min 5 %B; 15 min 60 %B; 15.5 min 100 %B (wash); 17.5 min 100 %B (wash)" in text
    sent, _ = T.for_model(T.load(c.trace_path(p["trace"])), 150_000)
    assert "(wash)" in sent and p["trace_facts"]["t_end"] == pytest.approx(17.5, abs=0.01)


def test_an_answer_that_arrives_after_a_stop_does_not_bring_the_run_back(campaign):
    c = campaign
    L.manual(c, METHOD)

    class StoppedMeanwhile(I.Simulated):
        """The analyst presses stop while the status question is still out."""
        def status(self, cfg, handle):
            L.abort_run(c, self)
            return {"state": "running", "injection": {"status": "Running"}}

    inst = StoppedMeanwhile(seconds_per_min=60.0)
    L.submit_run(c, inst)
    p = L.poll(c, inst)
    assert p["instrument"]["state"] == "cancelled" and c.pending()["instrument"]["state"] == "cancelled"


def test_a_trace_is_not_attached_to_a_run_that_was_stopped_while_it_was_fetched(campaign):
    c = campaign
    L.manual(c, METHOD)

    class StoppedMeanwhile(I.Simulated):
        def fetch(self, cfg, handle, out, header):
            L.detach_run(c)
            return super().fetch(cfg, handle, out, header)

    L.submit_run(c, instant())
    p = L.poll(c, StoppedMeanwhile(seconds_per_min=0.0))
    assert p["trace"] is None and p["instrument"]["state"] == "detached" and not list(c.traces.glob("run*"))


def test_two_polls_at_once_collect_one_trace(campaign):
    import threading
    c, inst = campaign, instant()
    L.manual(c, METHOD)
    L.submit_run(c, inst)
    out = []
    ts = [threading.Thread(target=lambda: out.append(L.poll(c, inst))) for _ in range(6)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    p = c.pending()
    assert p["instrument"]["state"] == "collected" and p["trace"] == "run01.txt" and len(out) == 6
    assert [f.name for f in c.traces.iterdir()] == ["run01.txt"]


def test_stop_watching_leaves_the_instrument_alone_and_frees_the_upload(campaign, tmp_path):
    c, inst = campaign, I.Simulated(seconds_per_min=60.0)
    L.manual(c, METHOD)
    L.submit_run(c, inst)
    p = L.detach_run(c)
    assert p["instrument"]["state"] == "detached" and L.pending_step(p) == "upload" and inst.aborted == set()
    with pytest.raises(RuntimeError, match="not known whether"):               # it may still be running there
        L.submit_run(c, inst)
    f = tmp_path / "x.txt"
    I.base.write_export(f, [("x", "y")], [], *chromatogram(M.program(METHOD), 40))
    assert L.add_upload(c, f, "x.txt")["trace"] == "run01.txt"


def test_settings_cannot_change_under_a_run_that_may_be_on_the_instrument(campaign):
    c = campaign
    L.manual(c, METHOD)
    p = c.pending()
    p["instrument"] = {"driver": "simulated", "state": "unknown", "sequence_name": "s", "sequence_url": "sim://x"}
    c.save_pending(p)
    with pytest.raises(RuntimeError, match="on the instrument"):
        c.edit_instrument({"mode": "manual"})
    L.detach_run(c)
    assert c.edit_instrument({"mode": "manual"})["mode"] == "manual"


def test_a_sequence_that_ended_without_its_injection_fails_on_the_second_look(campaign):
    c = campaign
    L.manual(c, METHOD)
    L.submit_run(c, instant())

    class Ended(I.Simulated):
        def status(self, cfg, handle):
            return {"state": "ended", "injection": {"status": "Idle"}}

    assert L.poll(c, Ended())["instrument"]["state"] == "queued"
    p = L.poll(c, Ended())
    assert p["instrument"]["state"] == "failed" and "without its injection" in p["instrument"]["error"]


def test_discarding_an_injected_run_leaves_a_trail_and_a_replaced_trace_is_marked(campaign, tmp_path):
    c, inst = campaign, instant()
    L.manual(c, METHOD)
    L.submit_run(c, inst)
    L.poll(c, inst)
    f = tmp_path / "mine.txt"
    I.base.write_export(f, [("x", "y")], [], *chromatogram(M.program(METHOD), 40))
    p = L.add_upload(c, f, "mine.txt")
    assert p["instrument"]["state"] == "collected" and p["instrument"]["replaced_by_upload"]
    name = p["instrument"]["sequence_name"]
    L.discard(c)
    last = c.meta()["history"][-1]
    assert last["event"] == "run discarded after injection" and name in last["detail"] and c.pending() is None


# ── the Chromeleon client, against a stand-in for the bridge ────────────────
FAKE_BRIDGE = r'''#!{python}
import json, os, sys
command, req_path, resp_path = sys.argv[1], sys.argv[2], sys.argv[3]
req = json.load(open(req_path, encoding="utf-8"))
log = os.environ["FAKE_BRIDGE_LOG"]
with open(log, "a", encoding="utf-8") as fh:
    fh.write(json.dumps({{"command": command, "request": req, "no_dialog": os.environ.get("CHROMELEON_NO_DIALOG"),
                         "user": os.environ.get("CHROMELEON_USER"), "has_password": bool(os.environ.get("CHROMELEON_PASSWORD"))}}) + "\n")
mode = os.environ.get("FAKE_BRIDGE_MODE", "")
if mode == "crash":
    sys.exit(3)
if command == "submit" and mode == "not_ready":
    res = {{"ok": False, "kind": "ready_check", "error": "Chromeleon's ready check did not let the queue start.",
           "details": ["Pump: leak detected"], "sequence_url": "chrom://pc/Vault/GradientLLM/x.seq", "started": False}}
elif command == "submit":
    res = {{"ok": True, "started": True, "sequence_url": "chrom://pc/Vault/GradientLLM/" + req["sequence_name"] + ".seq",
           "injection_url": "chrom://pc/Vault/GradientLLM/" + req["sequence_name"] + ".seq/1.smp",
           "method_url": "chrom://pc/Vault/GradientLLM/" + req["sequence_name"] + ".seq/" + req["method_name"] + ".instmeth",
           "applied": {{"gradient": req["program"], "temperature_c": req["temperature_c"]}}, "warnings": []}}
elif command == "status":
    res = {{"ok": True, "state": "finished", "injection": {{"status": "Finished"}}, "instrument": {{"run_state": "Idle"}}}}
elif command == "export":
    with open(req["out"], "w", encoding="utf-8") as fh:
        fh.write("Chromeleon export (ChromeleonBridge 0.1.0)\nChannel\tUV_VIS_1\n" + "\n".join(req["header"]) + "\n\nTime (min)\tValue (mAU)\n")
        for i in range(600):
            fh.write("%.6f\t%.6f\n" % (i / 30.0, 1.0 + (50.0 if 295 < i < 305 else 0.0)))
    res = {{"ok": True, "out": req["out"], "channel": "UV_VIS_1", "points": 600}}
else:
    res = {{"ok": True}}
json.dump(res, open(resp_path, "w", encoding="utf-8"))
sys.exit(0 if res["ok"] else 1)
'''


@pytest.fixture
def bridge(tmp_path, monkeypatch):
    if os.name == "nt":
        pytest.skip("the stand-in bridge is a script with a shebang line")
    exe = tmp_path / "FakeBridge"
    exe.write_text(FAKE_BRIDGE.format(python=sys.executable))
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    log = tmp_path / "bridge.log"
    monkeypatch.setenv("FAKE_BRIDGE_LOG", str(log))
    monkeypatch.setenv("CHROMELEON_USER", "analyst")
    monkeypatch.setenv("CHROMELEON_PASSWORD", "sekret-0451")
    monkeypatch.setenv("GRADIENT_LLM_ENV_FILE", str(tmp_path / "no.env"))
    calls = lambda: [json.loads(l) for l in log.read_text().splitlines()]     # noqa: E731
    return I.Chromeleon(exe), calls, monkeypatch


def test_chromeleon_client_runs_the_loop_through_the_bridge(campaign, bridge):
    c, (inst, calls, _) = campaign, bridge
    c.edit_instrument(CHROMELEON)
    L.manual(c, METHOD)
    L.submit_run(c, inst)
    p = L.poll(c, inst)
    assert p["trace"] == "run01.txt" and p["instrument"]["channel"] == "UV_VIS_1" and p["trace_facts"]["points"] == 600

    sub, status, export = calls()
    assert [x["command"] for x in (sub, status, export)] == ["submit", "status", "export"]
    r = sub["request"]
    assert r["program"] == M.program(METHOD) and r["temperature_c"] == 40 and r["start"] is True
    assert r["symbols"] == {"pct_b": "PumpModule.Pump.%B.Value", "temperature": "ColumnOven.Temperature.Nominal"}
    assert r["injection"]["volume"] == 5 and r["injection"]["position"] == "RA1" and r["instrument"] == "HPLC_1"
    assert "force" not in r and "take_control_from_others" not in r and r["mine"] == []
    assert export["request"]["channel"] == "UV_VIS_1" and status["request"]["sequence_url"].endswith(".seq")
    # The logon reaches the bridge through its environment and nowhere else.
    assert sub["no_dialog"] == "1" and sub["user"] == "analyst" and sub["has_password"] is True
    everything = json.dumps(calls()) + c.state_path.read_text() + c.meta_path.read_text()
    assert "sekret-0451" not in everything


def test_the_bridge_is_told_which_earlier_sequences_are_this_campaigns(campaign, bridge):
    c, (inst, calls, mp) = campaign, bridge
    c.edit_instrument(CHROMELEON)
    L.manual(c, METHOD)
    L.submit_run(c, inst)
    L.poll(c, inst)
    L.skip_read(c)
    first = L.record(c)["instrument"]["sequence_url"]
    L.manual(c, {**METHOD, "temperature_c": 45})
    mp.setenv("FAKE_BRIDGE_MODE", "not_ready")
    with pytest.raises(I.InstrumentError):
        L.submit_run(c, inst)
    mp.delenv("FAKE_BRIDGE_MODE")
    L.submit_run(c, inst)
    assert [x["request"]["mine"] for x in calls() if x["command"] == "submit"] == [
        [], [first], sorted([first, "chrom://pc/Vault/GradientLLM/x.seq"])]


def test_a_refused_ready_check_keeps_the_details(campaign, bridge):
    c, (inst, _, mp) = campaign, bridge
    c.edit_instrument(CHROMELEON)
    L.manual(c, METHOD)
    mp.setenv("FAKE_BRIDGE_MODE", "not_ready")
    with pytest.raises(I.InstrumentError, match="leak detected"):
        L.submit_run(c, inst)
    block = c.pending()["instrument"]
    assert block["state"] == "failed" and block["sequence_url"].endswith("x.seq")


def test_a_bridge_that_dies_leaves_the_outcome_unknown(campaign, bridge):
    c, (inst, _, mp) = campaign, bridge
    c.edit_instrument(CHROMELEON)
    L.manual(c, METHOD)
    mp.setenv("FAKE_BRIDGE_MODE", "crash")
    with pytest.raises(I.InstrumentError, match="without an answer"):
        L.submit_run(c, inst)
    assert c.pending()["instrument"]["state"] == "unknown"


def test_a_missing_bridge_says_where_it_should_be(tmp_path, monkeypatch):
    monkeypatch.setenv("GRADIENT_LLM_ENV_FILE", str(tmp_path / "no.env"))
    monkeypatch.setenv("CHROMELEON_BRIDGE", str(tmp_path / "nowhere" / "ChromeleonBridge.exe"))
    st = CM.status()
    assert st["found"] is False and "bridge/README.md" in st["reason"]
    with pytest.raises(I.InstrumentError, match="was not found"):
        I.Chromeleon().preflight(I.clean(CHROMELEON))


# ── the preflight report ────────────────────────────────────────────────────
def _preflight(**over):
    step = lambda path, value: {"type": "PropertyStep", "path": path, "value": value}   # noqa: E731
    pre = {"user": "analyst",
           "instrument": {"name": "HPLC_1", "connection": "Completed", "run_state": "Idle", "user_with_control": ""},
           "queue": {"state": "Idle", "items": []}, "folder": {"url": "chrom://pc/Vault/GradientLLM", "read_only": False},
           "method": {"name": "Scout", "script_type": "SeparationMethod", "stages": [
               {"name": "InstrumentSetup", "time_min": None, "time_steps": [{"time_min": None, "steps": [
                   step("ColumnOven.Temperature.Nominal", "30.0 [°C]")]}]},
               {"name": "Run", "time_min": 0, "time_steps": [
                   {"time_min": 0, "steps": [step("PumpModule.Pump.Flow.Nominal", "0.750 [ml/min]"), step("PumpModule.Pump.%B.Value", "50.0 [%]")]},
                   {"time_min": 18, "steps": [step("PumpModule.Pump.%B.Value", "95.0 [%]")]}]},
               {"name": "StopRun", "time_min": 18, "time_steps": []}]}}
    pre.update(over)
    return pre


def test_report_passes_a_good_setup_and_reads_the_template():
    rep = I.report(I.clean(CHROMELEON), _preflight())
    assert rep["ok"] is True and all(ch["ok"] for ch in rep["checks"])
    assert rep["template"]["gradient"] == [{"time_min": 0, "pct_b": 50.0, "value": "50.0 [%]"},
                                           {"time_min": 18, "pct_b": 95.0, "value": "95.0 [%]"}]
    assert rep["template"]["temperature"] == "30.0 [°C]" and rep["template"]["stop_min"] == 18


def test_report_offers_the_symbols_it_found_and_flags_a_busy_instrument():
    cfg = I.clean({**CHROMELEON, "pct_b_path": "Pump_1.%B.Value", "temperature_path": ""})
    rep = I.report(cfg, _preflight(queue={"state": "Running", "items": [{"over": False}]},
                                   instrument={"name": "HPLC_1", "connection": "Completed", "run_state": "RunningSequenceQueue",
                                               "user_with_control": "someone"}))
    assert rep["ok"] is False
    assert rep["candidates"] == {"pct_b": ["PumpModule.Pump.%B.Value"], "temperature": ["ColumnOven.Temperature.Nominal"]}
    failed = {ch["name"] for ch in rep["checks"] if not ch["ok"]}
    assert {"The instrument is idle", "Nobody else has control of it", "Its queue is idle and empty",
            "The %B symbol is programmed in the template's Run stage", "The oven temperature symbol is chosen"} == failed


# ── the API ─────────────────────────────────────────────────────────────────
def test_api_runs_a_method_on_the_simulated_instrument(tmp_path, monkeypatch):
    from gradient_llm.api.app import create_app
    monkeypatch.setattr(C, "REGISTRY", tmp_path / "registry" / "recent.json")
    app = create_app(demo=True)
    app.config["SIMULATED"] = I.Simulated(seconds_per_min=0.0)
    cl = app.test_client()

    def job(path, body=None):
        j = cl.post(path, json=body or {}).get_json()["job"]
        for _ in range(300):
            s = cl.get(f"/api/jobs/{j['id']}").get_json()["job"]
            if s["state"] != "running":
                return s
            time.sleep(0.02)
        raise AssertionError("job did not finish")

    cl.post("/api/campaigns/create", json={"parent_dir": str(tmp_path), "info": {"name": "API bench"}, "budget": 3})
    assert cl.get("/api/state").get_json()["instrument"] == {
        "mode": "manual", "missing": [], "ready": False, "name": "", "injection_volume": None, "position": "",
        "channel": "", "template_method": "", "wash": {"wash_pct_b": None, "wash_ramp_min": 0.5, "wash_hold_min": 2.0}}
    assert job("/api/suggest")["state"] == "done"
    assert cl.post("/api/instrument/submit", json={"run": 1, "approved": True}).status_code == 400      # manual mode
    r = cl.post("/api/instrument/config", json={"updates": {"mode": "simulated", "wash_pct_b": 100}}).get_json()
    assert r["view"]["ready"] is True and r["config"]["wash_pct_b"] == 100
    st = cl.get("/api/state").get_json()
    prog, grad = st["pending"]["program"], st["pending"]["method"]["gradient"]
    assert prog[:len(grad)] == grad and prog[-1]["pct_b"] == 100 and prog[-1]["time_min"] > grad[-1]["time_min"]

    assert cl.post("/api/instrument/submit", json={"run": 1}).status_code == 400                        # no approval
    assert job("/api/instrument/check")["result"]["report"]["ok"] is True
    done = job("/api/instrument/submit", {"run": 1, "approved": True})
    assert done["state"] == "done" and done["result"]["pending"]["step"] == "running"
    assert cl.post("/api/upload", data={"file": (__import__("io").BytesIO(b"x"), "x.txt")}).status_code == 400
    p = cl.post("/api/instrument/poll").get_json()["pending"]
    assert p["step"] == "read" and p["instrument"]["state"] == "collected"
    assert job("/api/read")["state"] == "done"
    assert cl.post("/api/record", json={}).get_json()["run"]["instrument"]["state"] == "collected"

    # a run started in --demo can still be watched, stopped and discarded when the app comes back without it
    assert job("/api/suggest")["state"] == "done"
    app.config["SIMULATED"].seconds_per_min = 60.0
    assert job("/api/instrument/submit", {"run": 2, "approved": True})["state"] == "done"
    plain = create_app(demo=False)
    plain.config["OPEN"]["campaign"] = app.config["OPEN"]["campaign"]
    pc = plain.test_client()
    assert pc.post("/api/instrument/poll").get_json()["pending"]["instrument"]["state"] == "running"
    assert pc.post("/api/instrument/submit", json={"run": 2, "approved": True}).status_code == 400
    assert pc.post("/api/instrument/detach").get_json()["pending"]["instrument"]["state"] == "detached"
    assert pc.post("/api/discard").get_json()["next"]["action"] == "propose"

    # the simulated instrument is refused outside --demo
    real = create_app(demo=False)
    real.config["OPEN"]["campaign"] = app.config["OPEN"]["campaign"]
    rc = real.test_client()
    assert rc.get("/api/state").get_json()["instrument"]["ready"] is False
    assert rc.post("/api/instrument/config", json={"updates": {"mode": "simulated", "position": "B2"}}).status_code == 400


def test_bridge_export_layout_is_a_chromatogram_to_the_parser(tmp_path):
    f = tmp_path / "t.txt"
    t, y = chromatogram(M.program(METHOD, wash_pct_b=100), 40)
    I.base.write_export(f, [("Chromeleon export (ChromeleonBridge 0.1.0)", ""), ("Channel", "UV_VIS_1")],
                        ["Method\t5 to 95 %B in 20 min, 40 °C"], t, y)
    tr = T.load(f)
    assert tr.time_unit == "min" and tr.n_cols == 2 and tr.t[-1] == pytest.approx(20.5, abs=0.01) and tr.n_rows == t.size
