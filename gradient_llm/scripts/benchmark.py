"""Benchmark the deployment named in .env: does it answer, and what can be expected of it.

    python -m gradient_llm.scripts.benchmark
    python -m gradient_llm.scripts.benchmark --effort medium
    python -m gradient_llm.scripts.benchmark --json result.json
    python -m gradient_llm.scripts.benchmark --demo            # the offline stand-in, no key, no tokens

Sends the 18 requests of the benchmark (see gradient_llm/benchmark/bench.py)
with the app's system prompt and default settings and prints what came of
them. Exit code 0 when the deployment got through it, 1 otherwise. The result
is also kept under ~/.gradient_llm/benchmarks, where the app finds it for the
next campaign on the same deployment. The key is never printed.
"""
from __future__ import annotations

import argparse
import json
import sys

from ..benchmark import bench as B
from ..core import llm as LLM
from ..store.campaign import DEFAULT_SETTINGS


def report(res: dict) -> str:
    s = res["summary"]
    r, c, p, u = s["reading"], s["compare"], s["propose"], s["usage"]
    lines = [f"{s['label'].upper()}   {res['deployment']}"
             + (f", reasoning effort {res['settings']['reasoning_effort']}" if res["settings"]["reasoning_effort"] else ""),
             ""]
    if s["level"] != "failed":
        lines += [
            f"  reading    {r['grade']:7s} {r['found']}/{r['clear']} peaks named, {r['in_unresolved']} left as unresolved, "
            f"{r['missed']} missed, {r['false']} not there, count defensible on {r['count_ok']}/{r['answered']} exports",
            f"  comparing  {c['grade']:7s} {c['right']}/{c['pairs']} verdicts right ({c['clear'][0]}/{c['clear'][1]} clear, "
            f"{c['close'][0]}/{c['close'][1]} close), replicate called \"{c['replicate']}\"",
            f"  proposing  {p['grade']:7s} {p['valid']}/{p['n']} valid at once, {p['improved']}/{p['n']} better than the run shown",
            ""]
    lines += [f"  {e['text']}" for e in s["expect"]]
    lines += ["", f"  {u['calls']} requests, {u['prompt_tokens']:,} tokens in, {u['completion_tokens']:,} out, "
                  f"{res['wall_s']:g} s" + (f", {s['errors']} failed" if s["errors"] else "")]
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Benchmark the deployment named in .env.")
    ap.add_argument("--effort", default="", choices=LLM.EFFORTS, help="reasoning effort (default: the deployment's own)")
    ap.add_argument("--json", dest="out", default=None, help="also write the full result to this file")
    ap.add_argument("--demo", action="store_true", help="benchmark the offline stand-in instead of a deployment")
    a = ap.parse_args(argv)

    sp = B.spec()
    if a.demo:
        from ..core.demo import demo_asker
        ask, deployment = demo_asker(), "offline demo"
    else:
        print(f"settings file: {LLM.env_file()}")
        try:
            s = LLM.load_settings()
        except LLM.NotConfigured as e:
            print(f"NOT SET UP  {e}")
            return 1
        ask, deployment = LLM.azure_asker(s), s.deployment
    print(f"benchmark:     {sp['requests']} requests ({sp['read']} read, {sp['compare']} compare, {sp['propose']} propose), "
          f"about {sp['tokens_est']:,} tokens in\n")
    res = B.run(ask, deployment=deployment, settings={**DEFAULT_SETTINGS, "reasoning_effort": a.effort}, demo=a.demo,
                progress=lambda t: print(f"  {t}", flush=True))
    if not a.demo and res["summary"]["level"] != "failed":
        B.save_cached(res)
    if a.out:
        with open(a.out, "w", encoding="utf-8") as fh:
            json.dump(res, fh, indent=1)
    print("\n" + report(res))
    return 0 if res["summary"]["level"] != "failed" else 1


if __name__ == "__main__":
    sys.exit(main())
