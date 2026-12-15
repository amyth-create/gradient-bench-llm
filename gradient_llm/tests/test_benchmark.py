"""The deployment benchmark, offline: the simulator, the truth, the scoring, the run and the API.

No test calls a deployment. An oracle that answers from the simulator's truth
stands behind the same seam the benchmark calls through, so a perfect reader
must score full marks and anything less is the scoring's fault.
"""
from __future__ import annotations

import re
import time

import numpy as np
import pytest

from gradient_llm.benchmark import bench as B
from gradient_llm.benchmark import sim as S
from gradient_llm.core import llm as LLM
from gradient_llm.core import method as M
from gradient_llm.core import prompts as P
from gradient_llm.core import trace as T
from gradient_llm.core.demo import demo_asker
from gradient_llm.store import campaign as C

ITEMS = B.items()
TRACES = ITEMS["traces"]
_EXPORT = re.compile(r"===== EXPORT OF RUN (\d+) \([^)]*\) BEGINS =====\n(.*?)\n===== EXPORT OF RUN \1 ENDS =====", re.S)


# ── helpers ─────────────────────────────────────────────────────────────────
def perfect_reading(name):
    th = TRACES[name]["truth"]
    apex = [c["time_min"] for c in th["clear"]]
    return {"summary": "from the simulator", "n_peaks": th["n_clear"],
            "peaks": [{"time_min": t, "state": "resolved"} for t in apex], "unresolved": [],
            "first_peak_min": apex[0], "last_peak_min": apex[-1]}


class Oracle:
    """Answers every request of the benchmark from the truth. ``spoil`` can change an answer on its way out."""

    def __init__(self, spoil=None):
        self.by_text = {T.for_model(B.trace_of(n), 10**9)[0]: n for n in TRACES}
        self.calls = []
        self.spoil = spoil

    def __call__(self, messages, name, schema, *, reasoning_effort="", max_completion_tokens=16384):
        user = messages[-1]["content"]
        names = [self.by_text[text] for _, text in _EXPORT.findall(user)]
        self.calls.append((name, names))
        if name == "method_proposal":
            data = {**ITEMS["best_known"][TRACES[names[0]]["set"]]["method"], "rationale": "the best known",
                    "expectation": "every peak on its own"}
        else:
            data = perfect_reading(names[-1])
            if "verdict" in schema["properties"]:
                way = S.better(TRACES[names[1]]["truth"], TRACES[names[0]]["truth"])
                data.update(verdict={1: "better", -1: "worse", 0: "tie"}[way], confidence=0.9, reason="by the truth")
        if self.spoil:
            data = self.spoil(name, names, data, len(self.calls))
        return LLM.Reply(data, 9000, 400, 2.0, "oracle")


@pytest.fixture
def stores(tmp_path, monkeypatch):
    monkeypatch.setattr(C, "REGISTRY", tmp_path / "registry" / "recent.json")
    monkeypatch.setattr(B, "CACHE_DIR", tmp_path / "benchmarks")
    return tmp_path


# ── the simulator and its data ──────────────────────────────────────────────
def test_the_port_reproduces_the_hplcsim_tables():
    """Every benchmark method is a row of the hackathon repository's grid tables, kept with the data."""
    for name, tr in TRACES.items():
        t_r, sigma = S.retention(S.compounds(tr["set"]), *S.as_vector(tr["method"]))
        order = np.argsort(t_r)
        want = np.array(tr["grid_table"])
        assert np.allclose(t_r[order], want[:, 0], atol=2e-6), name
        assert np.allclose(sigma[order], want[:, 1], atol=2e-6), name
        assert S.evaluate(S.compounds(tr["set"]), *S.as_vector(tr["method"]))["crf"] == pytest.approx(tr["grid_crf"], abs=2e-5)


def test_the_truth_on_disk_is_what_the_simulator_gives():
    for name, tr in TRACES.items():
        now = S.evaluate(S.compounds(tr["set"]), *S.as_vector(tr["method"]))
        for k in ("n_clear", "n_groups", "n_compounds", "n_missing", "resolution_term", "clear"):
            assert now[k] == tr["truth"][k], (name, k)


def test_the_exports_are_the_runs_they_claim_to_be():
    """Each file is its method's bands on a baseline, off by nothing but detector noise."""
    ins = S.instrument()
    for name, tr in TRACES.items():
        cs = S.compounds(tr["set"])
        phi0, phi1, tG, temp = S.as_vector(tr["method"])
        file = B.trace_of(name)
        t_r, sigma = S.retention(cs, phi0, phi1, tG, temp)
        rest = file.y - S.clean_signal(file.t, t_r, sigma, cs.area)
        quiet = file.t < ins.t0 - 0.1                                         # before the injection disturbance
        assert abs(rest[quiet].mean()) < 0.1 and 0.08 < rest[quiet].std() < 0.25, name
        assert file.t[-1] == pytest.approx(tr["truth"]["t_stop"], abs=0.01)
        assert file.facts()["tokens_est"] < 20_000                            # sent verbatim under any sensible allowance


def test_the_benchmark_methods_fit_the_benchmark_limits():
    for tr in TRACES.values():
        assert M.check(ITEMS["limits"], M.normalise(ITEMS["limits"], tr["method"])) == (True, "ok")
    for best in ITEMS["best_known"].values():
        assert M.check(ITEMS["limits"], M.normalise(ITEMS["limits"], best["method"]))[0]


def test_every_pair_has_one_right_answer():
    said = []
    for c in ITEMS["compare"]:
        a, b = TRACES[c["new"]]["truth"], TRACES[c["best"]]["truth"]
        assert {1: "better", -1: "worse", 0: "tie"}[S.better(a, b)] == c["truth"]
        if c["kind"] == "replicate":
            assert TRACES[c["new"]]["method"] == TRACES[c["best"]]["method"] and c["truth"] == "tie"
            assert B.trace_of(c["new"]).text != B.trace_of(c["best"]).text      # another injection, other noise
            continue
        dn, dr = a["n_clear"] - b["n_clear"], a["resolution_term"] - b["resolution_term"]
        assert dn * dr > 0                                                     # the count and the valleys agree
        assert abs(dn) >= 3 if c["kind"] == "clear" else abs(dn) in (1, 2)
        said.append(c["truth"])
    assert said.count("better") >= 3 and said.count("worse") >= 3             # always answering one way fails


# ── the requests ────────────────────────────────────────────────────────────
def test_the_requests_are_a_campaigns_own():
    by = {t["id"]: t for t in B.tasks()}
    parts, name, schema = B.build(by["read-1"])
    assert (name, schema) == ("trace_reading", P.READ_FIRST_SCHEMA)
    assert parts.sent().count("===== EXPORT OF RUN 1 (the run just made) BEGINS =====") == 1
    parts, name, schema = B.build(by["compare-1"])
    assert schema is P.READ_SCHEMA and [t["run"] for t in parts.traces] == [1, 2]
    assert "Then compare it with run 1, the best so far" in parts.sent()
    parts, name, schema = B.build(by["propose-1"])
    assert (name, schema) == ("method_proposal", P.PROPOSAL_SCHEMA)
    assert M.limits_text(ITEMS["limits"]) in parts.sent() and "Propose run 2." in parts.sent()
    assert all(t["mode"] == "verbatim" for t in parts.traces)


def test_the_model_is_not_told_the_answer():
    for t in B.tasks():
        text = B.build(t)[0].sent().split("===== EXPORT")[0]
        assert not re.search(r"\b2[012] (compounds|components|peaks)", text)
        for name in S.compounds(TRACES[t["traces"][0]]["set"]).names:
            assert name not in text


# ── scoring ─────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("name", sorted(TRACES))
def test_a_perfect_reading_scores_full_marks(name):
    s = B.score_reading(perfect_reading(name), TRACES[name]["truth"])
    assert s["found"] == s["n_clear"] and s["count_ok"] and s["count_error"] == 0
    assert s["false"] == [] and s["missed"] == [] and not s["counted_front"]


def test_a_reading_is_marked_for_what_it_misses_and_what_it_invents():
    th = TRACES["sb-hard"]["truth"]
    r = perfect_reading("sb-hard")
    gone = r["peaks"].pop(2)
    r["peaks"] += [{"time_min": S.instrument().t0 + 0.02, "state": "resolved"},      # the injection disturbance
                   {"time_min": th["t_stop"] - 0.3, "state": "resolved"}]             # empty baseline
    r["n_peaks"] = th["n_groups"] + 3
    s = B.score_reading(r, th)
    assert s["found"] == th["n_clear"] - 1 and s["missed"] == [gone["time_min"]]
    assert len(s["false"]) == 2 and s["counted_front"]
    assert not s["count_ok"] and s["count_error"] == 3


def test_a_cluster_declared_unresolved_is_caution_not_a_miss():
    """The prompt says not to count what cannot be counted with confidence; the score must not punish obeying it."""
    th = TRACES["sb-hard"]["truth"]
    r = perfect_reading("sb-hard")
    late = r["peaks"][-4:]
    r["peaks"], r["n_peaks"] = r["peaks"][:-4], th["n_clear"] - 4
    plain = B.score_reading(r, th)
    assert len(plain["missed"]) == 4 and not plain["count_ok"] and plain["count_error"] == -4
    r["unresolved"] = [{"from_min": late[0]["time_min"] - 0.02, "to_min": late[-1]["time_min"] + 0.02, "note": "a hump"}]
    s = B.score_reading(r, th)
    assert s["missed"] == [] and len(s["in_unresolved"]) == 4 and s["found"] == th["n_clear"] - 4
    assert s["count_ok"] and s["lo"] == th["n_clear"] - 4


def test_three_bands_in_a_row_are_a_peak_and_a_shoulder():
    sig = np.full(3, 0.025)
    step = 0.36 * 4 * 0.025                                                    # each band 0.36 in resolution from the next
    assert S._groups(np.array([4.0, 4.0 + step, 4.0 + 2 * step]), sig) == 2    # the ends are 0.72 apart
    assert S._groups(np.array([4.0, 4.0 + step, 4.0 + 1.05 * step]), sig) == 1
    assert S._groups(np.array([4.0, 4.2, 4.4]), sig) == 3 and S._groups(np.empty(0), np.empty(0)) == 0


def test_a_shoulder_counted_or_not_is_a_defensible_count():
    th = TRACES["beh-hard"]["truth"]
    assert th["n_groups"] > th["n_clear"]
    for n in (th["n_clear"], th["n_groups"]):
        assert B.score_reading({**perfect_reading("beh-hard"), "n_peaks": n}, th)["count_ok"]
    hidden = next(a for a, s in th["table"] if all(abs(a - c["time_min"]) > 0.02 for c in th["clear"]))
    r = perfect_reading("beh-hard")
    r["peaks"].append({"time_min": hidden, "state": "fused"})
    assert B.score_reading(r, th)["false"] == []                               # naming a hidden band is not inventing one


def test_a_proposal_is_scored_on_the_simulator():
    shown = "beh-hard"
    best = ITEMS["best_known"]["hplcsim_beh"]
    good = B.score_proposal(best["method"], shown)
    assert good["valid"] and good["improved"] and good["gap_closed"] == 1.0
    assert good["after"]["n_clear"] == best["n_clear"] > good["before"]["n_clear"]
    again = B.score_proposal(TRACES[shown]["method"], shown)
    assert not again["valid"] and "again" in again["why"]
    long = B.score_proposal({"gradient": [{"time_min": 0, "pct_b": 5}, {"time_min": 30, "pct_b": 95}], "temperature_c": 40}, shown)
    assert not long["valid"] and "outside the limits" in long["why"]
    worse = B.score_proposal({"gradient": [{"time_min": 0, "pct_b": 60}, {"time_min": 2, "pct_b": 95}], "temperature_c": 60}, "beh-easy2")
    assert worse["valid"] and not worse["improved"] and worse["gap_closed"] < 0
    assert not B.score_proposal({"gradient": [], "temperature_c": 40}, shown)["valid"]


# ── the run ─────────────────────────────────────────────────────────────────
def test_an_oracle_is_ready():
    ask = Oracle()
    said = []
    res = B.run(ask, deployment="oracle", progress=said.append, workers=2)
    s = res["summary"]
    assert len(ask.calls) == 18 and ask.calls[0] == ("trace_reading", ["beh-easy"])    # the check goes out first, alone
    assert s["level"] == "ready" and s["errors"] == 0
    assert s["reading"]["found"] == s["reading"]["clear"] and s["reading"]["count_ok"] == 14 and s["reading"]["grade"] == "strong"
    assert s["reading"]["missed"] == 0 and s["reading"]["in_unresolved"] == 0 and s["reading"]["accounted"] == 1.0
    assert s["compare"]["right"] == 7 and s["compare"]["replicate"] == "tie" and s["compare"]["grade"] == "strong"
    assert s["propose"] == {"n": 4, "valid": 4, "improved": 4, "gap_closed": 1.0, "grade": "strong"}
    assert s["usage"]["calls"] == 18 and s["usage"]["prompt_tokens"] == 18 * 9000
    assert [e["about"] for e in s["expect"]] == ["reading", "comparing", "proposing", "cost"]
    assert said[0].startswith("request 1 of 18") and said[-1] == "18 of 18 requests answered"
    assert res["key"] == B.key_for("oracle", C.DEFAULT_SETTINGS, C.PROMPT_SOURCE.read_text(encoding="utf-8"))

    again = B.rescore(res)                                                     # from the stored answers, nothing sent
    assert len(ask.calls) == 18 and again["key"] == res["key"] and "rescored" in again
    assert {k: v for k, v in again["summary"].items()} == res["summary"]
    assert [i["score"] for i in again["items"]] == [i["score"] for i in res["items"]]


def test_a_deployment_that_cannot_answer_stops_at_the_first_request():
    calls = []

    def refused(messages, name, schema, **kw):
        calls.append(name)
        raise RuntimeError("The deployment refused the key (401). Check AZURE_API_KEY in .env.")
    res = B.run(refused, deployment="broken")
    s = res["summary"]
    assert len(calls) == 1 and s["level"] == "failed" and "401" in s["stopped"]
    assert sum(1 for i in res["items"] if i.get("skipped")) == 17
    assert "401" in s["expect"][0]["text"] and len(s["expect"]) == 1


def test_a_request_that_fails_once_is_asked_again():
    def spoil(name, names, data, k):
        if k == 5:
            raise RuntimeError("The deployment is rate limited or out of quota (429). Wait a minute and try again.")
        return data
    ask = Oracle(spoil)
    res = B.run(ask, deployment="oracle", workers=1)
    assert len(ask.calls) == 19 and res["summary"]["errors"] == 0 and res["summary"]["level"] == "ready"
    assert sum(1 for i in res["items"] if i.get("retried")) == 1


def test_a_model_that_misjudges_is_not_recommended():
    def flip(name, names, data, k):
        if "verdict" in data:
            data["verdict"] = {"better": "worse", "worse": "better", "tie": "better"}[data["verdict"]]
        return data
    s = B.run(Oracle(flip), deployment="contrary")["summary"]
    assert s["compare"]["right"] == 0 and s["compare"]["grade"] == "weak" and s["level"] == "poor"
    assert s["compare"]["replicate"] == "better" and "noise" in s["expect"][1]["text"]

    def blind(name, names, data, k):                                           # sees half the peaks, proposes the same run
        if name == "method_proposal":
            return {**TRACES[names[0]]["method"], "rationale": "", "expectation": ""}
        data["peaks"] = data["peaks"][::2]
        data["n_peaks"] = len(data["peaks"])
        return data
    s = B.run(Oracle(blind), deployment="blind")["summary"]
    assert s["reading"]["grade"] == "weak" and s["propose"]["valid"] == 0 and s["propose"]["grade"] == "weak"
    assert s["level"] == "poor"


def test_a_malformed_answer_is_a_failed_request_not_a_crash():
    def broken(name, names, data, k):
        return {"peaks": "none"} if k == 3 else data
    res = B.run(Oracle(broken), deployment="oracle", workers=1)
    assert res["summary"]["errors"] == 0                                       # the second attempt answered properly
    res = B.run(Oracle(lambda name, names, data, k: {"n_peaks": "many"}), deployment="oracle")
    assert res["summary"]["level"] == "failed" and "shape" in res["summary"]["stopped"]


def test_the_key_says_what_was_asked_of_whom():
    prompt = C.PROMPT_SOURCE.read_text(encoding="utf-8")
    base = B.key_for("gpt-x", C.DEFAULT_SETTINGS, prompt)
    assert base == B.key_for("gpt-x", {**C.DEFAULT_SETTINGS, "trace_tokens": 90_000}, prompt)   # nothing is thinned either way
    assert len({base, B.key_for("gpt-y", C.DEFAULT_SETTINGS, prompt),
                B.key_for("gpt-x", {**C.DEFAULT_SETTINGS, "reasoning_effort": "high"}, prompt),
                B.key_for("gpt-x", {**C.DEFAULT_SETTINGS, "trace_tokens": 3_000}, prompt),
                B.key_for("gpt-x", C.DEFAULT_SETTINGS, prompt + "\nBe brief.")}) == 5


def test_the_reference_results_are_for_the_data_on_disk():
    ref = B.reference()["results"]
    assert len(ref) >= 3 and {"ready", "poor"} <= {r["level"] for r in ref}     # it tells deployments apart
    clear = sum(TRACES[t["traces"][-1]]["truth"]["n_clear"] for t in B.tasks() if t["task"] != "propose")
    assert all(r["reading"]["clear"] == clear and r["compare"]["pairs"] == 7 for r in ref)
    assert B.spec()["reference"]["results"] == ref


def test_the_demo_stand_in_gets_through_it():
    s = B.run(demo_asker(), deployment="offline demo", demo=True)["summary"]
    assert s["level"] in ("ready", "care") and s["errors"] == 0 and s["compare"]["right"] >= 6


# ── the API and the campaign folder ─────────────────────────────────────────
def _job(cl, path):
    j = cl.post(path, json={}).get_json()["job"]
    for _ in range(400):
        s = cl.get(f"/api/jobs/{j['id']}").get_json()["job"]
        if s["state"] != "running":
            assert s["state"] == "done", s["error"]
            return s["result"]
        time.sleep(0.02)
    raise AssertionError("job did not finish")


def test_api_benchmark_is_kept_with_the_campaign(stores):
    from gradient_llm.api.app import create_app
    cl = create_app(demo=True).test_client()
    first = cl.get("/api/benchmark").get_json()                                # no campaign open: the defaults
    assert first["result"] is None and first["spec"]["requests"] == 18 and len(first["tasks"]) == 18
    cl.post("/api/campaigns/create", json={"parent_dir": str(stores), "info": {"name": "Bench mix"}})
    assert _job(cl, "/api/benchmark/run")["level"] in ("ready", "care")

    got = cl.get("/api/benchmark").get_json()
    assert got["source"] == "campaign" and got["current"] is True and got["result"]["demo"] is True
    assert got["result"]["campaign"] == "Bench mix" and "reply" not in got["result"]["items"][0]
    c = C.open_campaign(stores / "bench-mix")
    assert c.benchmark()["summary"]["level"] == got["result"]["summary"]["level"]
    assert c.meta()["history"][-1]["event"] == "deployment benchmarked"
    assert c.summary()["usage"]["calls"] == 0                                  # the benchmark's tokens are not the campaign's
    assert not (stores / "benchmarks").exists()                                # a stand-in's result is not a deployment's

    view = cl.get("/api/benchmark/item/compare-1").get_json()
    assert [v["role"] for v in view["views"]] == ["best so far", "the run just made"]
    assert view["answer"]["reply"]["verdict"] == "better" and len(view["views"][1]["truth"]["apexes"]) == 20
    assert cl.get("/api/benchmark/item/nope").status_code == 400

    cl.post("/api/setup/settings", json={"settings": {"reasoning_effort": "high"}})
    assert cl.get("/api/benchmark").get_json()["current"] is False             # other settings: the result is stale


def test_api_a_new_campaign_starts_with_the_deployments_result(stores, monkeypatch):
    from gradient_llm.api.app import create_app
    env = stores / ".env"
    env.write_text("AZURE_ENDPOINT=https://x.openai.azure.com/openai/v1\nAZURE_DEPLOYMENT=gpt-test\nAZURE_API_KEY=k\n")
    monkeypatch.setenv(LLM.ENV_FILE_VAR, str(env))
    for k in LLM.REQUIRED:
        monkeypatch.delenv(k, raising=False)
    res = B.run(Oracle(), deployment="gpt-test")
    B.save_cached(res)

    cl = create_app().test_client()
    cl.post("/api/campaigns/create", json={"parent_dir": str(stores), "info": {"name": "Second"}})
    got = cl.get("/api/benchmark").get_json()
    assert got["source"] == "deployment" and got["current"] is True and got["deployment"] == "gpt-test"
    assert got["result"]["summary"]["level"] == "ready"
    assert not (stores / "second" / "benchmark.json").exists()                 # nothing was run from this campaign
