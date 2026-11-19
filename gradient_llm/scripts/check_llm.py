"""Check that the deployment named in .env answers.

    python -m gradient_llm.scripts.check_llm

Reads the AZURE_* settings and makes one small structured-output call of the
kind the loop relies on. Exit code 0 when it works, 1 otherwise. The key is
never printed.
"""
from __future__ import annotations

import sys

from ..core import llm as LLM


def main() -> int:
    print(f"settings file: {LLM.env_file()}")
    try:
        s = LLM.load_settings()
    except LLM.NotConfigured as e:
        print(f"NOT SET UP  {e}")
        return 1
    print(f"endpoint:      {s.endpoint}  ({s.surface} surface)")
    print(f"deployment:    {s.deployment}")
    try:
        r = LLM.check_connection()
    except Exception as e:                                   # noqa: BLE001
        print(f"FAILED      {e}")
        return 1
    print(f"OK          structured reply in {r['latency_s']} s, {r['prompt_tokens']} tokens in, "
          f"{r['completion_tokens']} out")
    return 0


if __name__ == "__main__":
    sys.exit(main())
