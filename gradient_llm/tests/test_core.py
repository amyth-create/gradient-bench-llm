"""The engine, offline: limits, export parsing, prompt assembly, the loop and the API.

No test calls a deployment. A scripted asker stands behind the one seam the loop
calls through, and the chromatograms are synthetic Gaussians written the way
instruments write them.
"""
from __future__ import annotations

import io
import json

import numpy as np
import pytest

from gradient_llm import loop as L
from gradient_llm.core import llm as LLM
from gradient_llm.core import method as M
from gradient_llm.core import prompts as P
from gradient_llm.core import trace as T
from gradient_llm.core.demo import demo_asker
from gradient_llm.store import campaign as C


# ── helpers ─────────────────────────────────────────────────────────────────
def synth(peaks, t_end=20.0, n=1200, noise=0.2, seed=0):
    rng = np.random.default_rng(seed)
    t = np.linspace(0.0, t_end, n)
    y = 10 + rng.normal(0, noise, n)
    for mu, sigma, h in peaks:
        y = y + h * np.exp(-0.5 * ((t - mu) / sigma) ** 2)
    return t, y


def export(t, y, style="agilent"):
    if style == "agilent":                                  # two columns, scientific notation, CRLF
        return "".join(f"{a:.6E}   {b:.6E}\r\n" for a, b in zip(t, y)).encode()
    if style == "csv_header":                               # a header block, then time,signal
        head = "Sample: mix\nDetector: UV 254 nm\n\ntime_min,intensity_mV\n"
        return (head + "".join(f"{a:.4f},{b:.3f}\n" for a, b in zip(t, y))).encode()
    if style == "chromeleon":                               # time, step, value; semicolons; decimal comma
        head = "Chromatogram Data Information:\nTime Unit\tmin\n\nTime (min);Step (s);Value (mAU)\n"
        rows = "".join(f"{a:.5f};0,05;{b:.5f}\n".replace(".", ",") for a, b in zip(t, y))
        return (head + rows).encode()
    raise ValueError(style)


PEAKS = [(4.0, 0.08, 120), (6.0, 0.1, 80), (6.25, 0.1, 60), (11.0, 0.12, 150)]
CLEAR = [(4.0, 0.08, 120), (6.0, 0.1, 80), (8.0, 0.1, 60), (11.0, 0.12, 150)]     # for the stand-in, which only counts maxima


@pytest.fixture
def campaign(tmp_path, monkeypatch):
    monkeypatch.setattr(C, "REGISTRY", tmp_path / "registry" / "recent.json")
    info = {"name": "Test mix", "sample": "seven standards", "column": "C18 100 x 2.1 mm",
            "mobile_phase_a": "water + 0.1 % formic acid", "mobile_phase_b": "acetonitrile",
            "notes": "The peak at 0.6 min is the solvent front."}
    return C.create(tmp_path, info, budget=4)


class Scripted:
    """Answers from a list; records what it was sent."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []

    def __call__(self, messages, name, schema, *, reasoning_effort="", max_completion_tokens=16384):
        self.calls.append({"messages": messages, "name": name, "schema": schema})
        data = self.replies.pop(0)
        if isinstance(data, Exception):
            raise data
        return LLM.Reply(data, 1000, 100, 1.5, "scripted")


def proposal(start, end, dur, temp=40, why="because"):
    return {"gradient": [{"time_min": 0, "pct_b": start}, {"time_min": dur, "pct_b": end}],
            "temperature_c": temp, "rationale": why, "expectation": "more peaks"}


def reading(n=4, verdict=None):
    r = {"summary": "four peaks, one pair partly fused", "n_peaks": n,
         "peaks": [{"time_min": 4.0, "state": "resolved"}, {"time_min": 6.0, "state": "partial"}],
         "unresolved": [{"from_min": 5.8, "to_min": 6.5, "note": "a fused pair"}],
         "first_peak_min": 4.0, "last_peak_min": 11.0}
    if verdict:
        r.update(verdict=verdict, confidence=0.8, reason="one more valley reaches the baseline")
    return r


def upload(c, tmp_path, peaks=PEAKS, style="agilent", name="RUN.TXT"):
    f = tmp_path / name
    f.write_bytes(export(*synth(peaks), style=style))
    return L.add_upload(c, f, name)


# ── the limits ──────────────────────────────────────────────────────────────
def test_normalise_rounds_and_orders():
    lim = M.clean_limits(None)
    m = M.normalise(lim, {"gradient": [{"time_min": 20.2, "pct_b": 94.6}, {"time_min": 0, "pct_b": 5.4}],
                          "temperature_c": 40.4})
    assert m == {"gradient": [{"time_min": 0.0, "pct_b": 5.0}, {"time_min": 20.0, "pct_b": 95.0}],
                 "temperature_c": 40.0}
    assert M.check(lim, m) == (True, "ok")


@pytest.mark.parametrize("bad, word", [
    (proposal(1, 95, 20), "start %B"),
    (proposal(5, 95, 45), "gradient length"),
    (proposal(5, 95, 20, temp=80), "temperature"),
    ({"gradient": [{"time_min": 0, "pct_b": 30}, {"time_min": 10, "pct_b": 20}, {"time_min": 20, "pct_b": 90}],
      "temperature_c": 40}, "falls"),
    ({"gradient": [{"time_min": 2, "pct_b": 5}, {"time_min": 20, "pct_b": 90}], "temperature_c": 40}, "0 min"),
    ({"gradient": [{"time_min": 0, "pct_b": 5}, {"time_min": 4, "pct_b": 20}, {"time_min": 8, "pct_b": 30},
                   {"time_min": 12, "pct_b": 35}, {"time_min": 20, "pct_b": 90}], "temperature_c": 40}, "segments"),
])
def test_check_rejects(bad, word):
    lim = M.clean_limits(None)
    ok, msg = M.check(lim, M.normalise(lim, bad))
    assert not ok and word in msg


def test_a_node_on_the_line_is_dropped():
    lim = M.clean_limits(None)
    m = M.normalise(lim, {"gradient": [{"time_min": 0, "pct_b": 10}, {"time_min": 10, "pct_b": 50},
                                       {"time_min": 20, "pct_b": 90}], "temperature_c": 40})
    assert len(m["gradient"]) == 2


def test_holds_and_isocratic_are_allowed():
    lim = M.clean_limits({"start_b": [5, 60], "end_b": [5, 100]})
    hold = M.require(lim, {"gradient": [{"time_min": 0, "pct_b": 10}, {"time_min": 5, "pct_b": 10},
                                        {"time_min": 20, "pct_b": 80}], "temperature_c": 30})
    assert [r["phase"] for r in M.gradient_table(hold)] == ["Start", "Node 1 (hold)", "End of gradient"]
    iso = M.require(lim, proposal(40, 40, 15))
    assert M.is_isocratic(iso) and "isocratic" in M.describe(iso)


def test_limits_are_checked_themselves():
    with pytest.raises(ValueError):
        M.clean_limits({"start_b": [50, 10]})
    with pytest.raises(ValueError):
        M.clean_limits({"max_segments": 0})
    text = M.limits_text(M.clean_limits({"temperature_c": [40, 40], "max_segments": 1}))
    assert "fixed at 40 °C" in text and "one linear segment" in text


# ── the export ──────────────────────────────────────────────────────────────
@pytest.mark.parametrize("style, delim, header", [("agilent", "whitespace", 0), ("csv_header", "comma", 4),
                                                  ("chromeleon", "semicolon", 4)])
def test_load_reads_what_instruments_write(tmp_path, style, delim, header):
    t, y = synth(PEAKS)
    f = tmp_path / "x.txt"
    f.write_bytes(export(t, y, style))
    tr = T.load(f)
    assert tr.n_rows == t.size and tr.delimiter == delim and tr.header_lines == header
    assert abs(tr.t[-1] - 20.0) < 1e-3 and abs(tr.y.max() - y.max()) < 0.01
    assert "\r" not in tr.text


def test_seconds_are_converted(tmp_path):
    t, y = synth(PEAKS)
    f = tmp_path / "s.txt"
    f.write_text("".join(f"{a * 60:.2f}\t{b:.3f}\n" for a, b in zip(t, y)))
    tr = T.load(f)
    assert tr.time_unit == "s" and abs(tr.t[-1] - 20.0) < 1e-6


def test_not_a_chromatogram_is_refused(tmp_path):
    f = tmp_path / "notes.txt"
    f.write_text("This is the lab notebook.\nNothing to see.\n")
    with pytest.raises(ValueError, match="does not look like a chromatogram"):
        T.load(f)


def test_for_model_is_verbatim_when_it_fits_and_thinned_when_not(tmp_path):
    f = tmp_path / "x.txt"
    f.write_bytes(export(*synth(PEAKS, n=6000), style="csv_header"))
    tr = T.load(f)
    text, how = T.for_model(tr, 1_000_000)
    assert how["mode"] == "verbatim" and text == tr.text.strip("\n")
    text, how = T.for_model(tr, 8_000)
    assert how["mode"] == "thinned" and text.startswith("[harness note:")
    assert "Detector: UV 254 nm" in text and T.estimate_tokens(text) <= 8_000
    assert T.parse(text.split("\n", 1)[1]).n_rows == how["rows"]


def test_display_keeps_a_narrow_peak(tmp_path):
    t, y = synth([(7.0, 0.004, 500)], n=40_000, noise=0.0)
    f = tmp_path / "x.txt"
    f.write_bytes(export(t, y))
    d = T.display(T.load(f), max_points=2000)
    assert len(d["t"]) <= 2000 and max(d["y"]) > 0.95 * y.max()


# ── the loop ────────────────────────────────────────────────────────────────
def test_full_loop(campaign, tmp_path):
    c = campaign
    assert L.next_step(c).action == "propose"
    ask = Scripted([proposal(5, 95, 20), reading(),
                    proposal(20, 60, 25), reading(5, "better"),
                    proposal(25, 55, 30), reading(5, "tie")])

    # run 1: the first run is the best by default, and its read call carries no verdict
    p = L.suggest(c, ask)
    assert p["run"] == 1 and L.pending_step(p) == "upload"
    assert "Nothing has been run yet" in ask.calls[0]["messages"][1]["content"]
    assert "EXPORT OF RUN" not in ask.calls[0]["messages"][1]["content"]
    upload(c, tmp_path)
    assert L.next_step(c).action == "read"
    p = L.read(c, ask)
    assert "verdict" not in ask.calls[1]["schema"]["properties"] and L.pending_step(p) == "check"
    r = L.record(c, note="solvent front at 0.6")
    assert r["verdict"] == "first" and c.best() == 1 and c.pending() is None

    # run 2: both exports go to the read call, the model says better, the analyst agrees
    L.suggest(c, ask)
    user = ask.calls[2]["messages"][1]["content"]
    assert "EXPORT OF RUN 1 (the best run so far) BEGINS" in user and "analyst's note: solvent front at 0.6" in user
    upload(c, tmp_path, peaks=PEAKS + [(14.0, 0.1, 90)])
    L.read(c, ask)
    user = ask.calls[3]["messages"][1]["content"]
    assert user.index("EXPORT OF RUN 1") < user.index("EXPORT OF RUN 2 (the run just made)")
    assert "verdict" in ask.calls[3]["schema"]["properties"]
    r = L.record(c)
    assert (r["verdict"], r["verdict_by"], r["compared_to"], c.best()) == ("better", "llm", 1, 2)

    # run 3: the model says tie, the analyst overrules it
    L.suggest(c, ask)
    upload(c, tmp_path)
    L.read(c, ask)
    r = L.record(c, verdict="worse")
    assert (r["verdict"], r["verdict_llm"], r["verdict_by"], c.best()) == ("worse", "tie", "analyst", 2)

    # the record on disk
    rows = c.csv_path.read_text(encoding="utf-8-sig").splitlines()
    assert len(rows) == 4 and rows[0].startswith("run,source,method")
    calls = c.transcript()
    assert [x["task"] for x in calls] == ["propose", "read"] * 3
    assert "[traces/run01.txt, sent verbatim" in calls[2]["user"] and "1.000000E+01" not in calls[2]["user"]
    assert c.summary()["usage"]["calls"] == 6 and c.summary()["usage"]["prompt_tokens"] == 6000
    assert sorted(p.name for p in c.traces.iterdir()) == ["run01.txt", "run02.txt", "run03.txt"]

    # the later propose call sees best and latest, and the overruled verdict
    ask.replies.append(proposal(22, 58, 28))
    L.suggest(c, ask)
    user = ask.calls[-1]["messages"][1]["content"]
    assert "EXPORT OF RUN 2 (the best run so far)" in user and "EXPORT OF RUN 3 (the latest run)" in user
    assert "the analyst looked at both and overruled you" in user and "Only 1 of the budget is left" in user


def test_an_invalid_or_repeated_proposal_goes_back_to_the_model(campaign, tmp_path):
    c = campaign
    ask = Scripted([proposal(5, 95, 20), reading()])
    L.suggest(c, ask); upload(c, tmp_path); L.read(c, ask); L.record(c)
    ask.replies += [proposal(5, 95, 20), proposal(5, 95, 90), proposal(10, 80, 15)]
    p = L.suggest(c, ask)
    assert p["method"]["gradient"][1] == {"time_min": 15.0, "pct_b": 80.0}
    assert p["usage"]["propose"]["calls"] == 3
    last = ask.calls[-1]["messages"][1]["content"]
    assert "already run as run 1" in last and "gradient length 90 min is outside" in last
    outcomes = [x["outcome"] for x in c.transcript() if x["task"] == "propose"]
    assert outcomes[0] == "accepted" and outcomes[1].startswith("rejected") and outcomes[-1] == "accepted"


def test_three_bad_proposals_stop_with_a_reason(campaign):
    ask = Scripted([proposal(5, 95, 90)] * 3)
    with pytest.raises(RuntimeError, match="did not give a usable method"):
        L.suggest(campaign, ask)
    assert campaign.pending() is None


def test_manual_method_and_recording_without_the_model(campaign, tmp_path):
    c = campaign
    with pytest.raises(ValueError, match="outside the campaign's limits"):
        L.manual(c, proposal(5, 95, 99))
    L.manual(c, proposal(5, 95, 20), "the lab's usual scouting gradient")
    upload(c, tmp_path)
    L.skip_read(c)
    assert L.record(c)["reading"] is None and c.best() == 1
    L.manual(c, proposal(10, 60, 20))
    upload(c, tmp_path)
    L.skip_read(c)
    with pytest.raises(ValueError, match="better, worse or tie"):
        L.record(c)
    r = L.record(c, verdict="better")
    assert r["verdict_by"] == "analyst" and c.best() == 2
    block = P.log_block(c.runs(), 4, c.best())
    assert "entered by the analyst" in block and "recorded without the model reading" in block


def test_a_failed_call_is_logged_and_leaves_the_run_in_flight(campaign, tmp_path):
    c = campaign
    ask = Scripted([proposal(5, 95, 20), RuntimeError("The deployment is rate limited")])
    L.suggest(c, ask); upload(c, tmp_path)
    with pytest.raises(RuntimeError, match="rate limited"):
        L.read(c, ask)
    assert L.next_step(c).action == "read" and c.transcript()[-1]["error"]


def test_budget_blocks_proposing_but_never_recording(campaign, tmp_path):
    c = campaign
    for k in range(4):
        L.manual(c, proposal(5 + k, 95, 20)); upload(c, tmp_path); L.skip_read(c)
        if k == 3:
            c.finish("good enough")                          # closed while a run is on the instrument
        L.record(c, verdict=None if k == 0 else "worse")
    assert len(c.runs()) == 4 and L.next_step(c).action == "finished"
    c.reopen("one more")
    assert L.next_step(c).action == "budget"
    with pytest.raises(RuntimeError):
        L.suggest(c, Scripted([]))
    with pytest.raises(ValueError, match="why"):
        c.extend_budget(2, " ")
    c.extend_budget(2, "confirm the winner")
    assert L.next_step(c).action == "propose" and c.budget()["limit"] == 6


def test_a_locked_csv_does_not_fail_or_repeat_a_recording(campaign, tmp_path, monkeypatch):
    """Windows refuses to replace runs.csv while Excel holds it open. The run is in runs.json; the mirror catches up."""
    import os
    c = campaign
    real = os.replace

    def locked(src, dst, *a, **k):
        if str(dst).endswith("runs.csv"):
            raise PermissionError(13, "Access is denied", str(dst))
        return real(src, dst, *a, **k)

    L.manual(c, proposal(5, 95, 20)); upload(c, tmp_path); L.skip_read(c)
    monkeypatch.setattr(os, "replace", locked)
    r = L.record(c)
    assert r["run"] == 1 and len(c.runs()) == 1 and c.pending() is None and c.best() == 1
    assert len(c.csv_path.read_text(encoding="utf-8-sig").splitlines()) == 1          # header only: one run behind
    assert not c.csv_path.with_suffix(".csv.tmp").exists()
    monkeypatch.setattr(os, "replace", real)                                          # Excel closed
    L.manual(c, proposal(10, 60, 20)); upload(c, tmp_path); L.skip_read(c); L.record(c, verdict="worse")
    assert len(c.csv_path.read_text(encoding="utf-8-sig").splitlines()) == 3 and len(c.runs()) == 2


def test_discard_moves_the_trace_aside(campaign, tmp_path):
    c = campaign
    L.manual(c, proposal(5, 95, 20)); upload(c, tmp_path)
    L.discard(c)
    assert c.pending() is None and not (c.traces / "run01.txt").exists()
    assert len(list((c.traces / "discarded").iterdir())) == 1


def test_reupload_replaces_the_trace_and_clears_the_reading(campaign, tmp_path):
    c = campaign
    ask = Scripted([proposal(5, 95, 20), reading()])
    L.suggest(c, ask); upload(c, tmp_path); L.read(c, ask)
    upload(c, tmp_path, style="csv_header", name="again.csv")
    p = c.pending()
    assert p["trace"] == "run01.csv" and p["reading"] is None and not (c.traces / "run01.txt").exists()


def test_material_facts_need_a_reason_once_runs_exist(campaign, tmp_path):
    c = campaign
    c.edit_info({"column": "C8 150 x 4.6 mm"})
    L.manual(c, proposal(5, 95, 20)); upload(c, tmp_path); L.skip_read(c); L.record(c)
    with pytest.raises(ValueError, match="needs a reason"):
        c.edit_info({"column": "phenyl-hexyl"})
    c.edit_info({"notes": "seven components expected"})           # notes are not material
    c.edit_info({"column": "phenyl-hexyl"}, reason="the C8 column failed")
    assert c.info()["column"] == "phenyl-hexyl"
    assert any("the C8 column failed" in h["detail"] for h in c.meta()["history"])


def test_the_campaign_keeps_its_own_prompt(campaign):
    assert campaign.system_prompt() == C.PROMPT_SOURCE.read_text(encoding="utf-8")
    campaign.prompt_path.write_text("a prompt edited for this campaign")
    ask = Scripted([proposal(5, 95, 20)])
    L.suggest(campaign, ask)
    assert ask.calls[0]["messages"][0]["content"] == "a prompt edited for this campaign"


def test_schemas_are_strict():
    def walk(s):
        if s.get("type") == "object":
            assert s["additionalProperties"] is False and set(s["required"]) == set(s["properties"])
            for v in s["properties"].values():
                walk(v)
        if s.get("type") == "array":
            walk(s["items"])
    for s in (P.PROPOSAL_SCHEMA, P.READ_SCHEMA, P.READ_FIRST_SCHEMA):
        walk(s)


def test_settings_without_a_key_say_what_to_do(tmp_path, monkeypatch):
    for k in ("AZURE_ENDPOINT", "AZURE_DEPLOYMENT", "AZURE_API_KEY", "AZURE_API_VERSION"):
        monkeypatch.delenv(k, raising=False)
    env = tmp_path / ".env"
    env.write_text("AZURE_ENDPOINT=\nAZURE_DEPLOYMENT=\nAZURE_API_KEY=\n")
    with pytest.raises(LLM.NotConfigured, match="AZURE_ENDPOINT, AZURE_DEPLOYMENT, AZURE_API_KEY"):
        LLM.load_settings(env)
    env.write_text("AZURE_ENDPOINT=https://x.openai.azure.com/openai/v1\nAZURE_DEPLOYMENT=d\nAZURE_API_KEY=sekret-0451\n")
    s = LLM.load_settings(env)
    assert s.surface == "v1" and s.base_url == "https://x.openai.azure.com/openai/v1/" and "sekret-0451" not in json.dumps(s.public())


# ── the offline stand-in and the API ────────────────────────────────────────
def test_demo_asker_runs_the_loop(campaign, tmp_path):
    c, ask = campaign, demo_asker()
    L.suggest(c, ask); upload(c, tmp_path, peaks=CLEAR); L.read(c, ask); L.record(c)
    L.suggest(c, ask); upload(c, tmp_path, peaks=CLEAR + [(14.0, 0.1, 90)]); p = L.read(c, ask)
    assert p["reading"]["verdict"] == "better" and p["reading"]["n_peaks"] == 5
    L.record(c)
    assert c.best() == 2


def test_api_round_trip(tmp_path, monkeypatch):
    import time
    from gradient_llm.api.app import create_app
    monkeypatch.setattr(C, "REGISTRY", tmp_path / "registry" / "recent.json")
    app = create_app(demo=True)
    cl = app.test_client()

    def job(path, body=None):
        j = cl.post(path, json=body or {}).get_json()["job"]
        for _ in range(200):
            s = cl.get(f"/api/jobs/{j['id']}").get_json()["job"]
            if s["state"] != "running":
                assert s["state"] == "done", s["error"]
                return s["result"]
            time.sleep(0.02)
        raise AssertionError("job did not finish")

    assert cl.get("/api/state").get_json()["no_campaign"] is True
    assert cl.post("/api/suggest").status_code == 400
    r = cl.post("/api/campaigns/create", json={"parent_dir": str(tmp_path), "info": {"name": "API mix"}, "budget": 3})
    assert r.get_json()["campaign"]["slug"] == "api-mix"
    assert cl.post("/api/campaigns/create", json={"parent_dir": str(tmp_path), "info": {"name": ""}}).status_code == 400

    p = job("/api/suggest")["pending"]
    assert p["step"] == "upload" and p["gradient"][0]["phase"] == "Start"
    bad = cl.post("/api/upload", data={"file": (io.BytesIO(b"hello"), "x.txt")})
    assert bad.status_code == 400 and "chromatogram" in bad.get_json()["error"]
    up = cl.post("/api/upload", data={"file": (io.BytesIO(export(*synth(CLEAR))), "RUN1.TXT")})
    assert up.get_json()["pending"]["step"] == "read"
    tr = cl.get("/api/trace/pending").get_json()
    assert tr["points"] == 1200 and tr["sent"]["mode"] == "verbatim"
    assert job("/api/read")["pending"]["reading"]["n_peaks"] == 4
    assert cl.post("/api/record", json={"note": "ok"}).get_json()["best"] == 1

    st = cl.get("/api/state").get_json()
    assert st["campaign"]["n_runs"] == 1 and st["budget"]["left"] == 2 and st["llm"]["demo"] is True
    runs = cl.get("/api/runs").get_json()
    assert runs["runs"][0]["is_best"] and runs["runs"][0]["describe"].endswith("°C")
    assert len(cl.get("/api/transcript").get_json()["calls"]) == 2
    assert cl.get("/api/campaigns").get_json()["campaigns"][0]["name"] == "API mix"
    assert cl.get("/api/browse", query_string={"path": str(tmp_path)}).get_json()["entries"][0]["campaign"] is True
    assert cl.post("/api/best", json={"run": 9}).status_code == 400
