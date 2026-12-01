"""app.py - the Flask API and the pre-built interface.

    python -m gradient_llm.api.app                      # http://127.0.0.1:5052
    python -m gradient_llm.api.app --port 8000
    python -m gradient_llm.api.app --open /path/to/a/campaign
    python -m gradient_llm.api.app --demo               # no key, no tokens: a stand-in instead of the model

Routes translate JSON to calls on loop.py and store/campaign.py and nothing
else. Model calls take from seconds to a few minutes, so they run as jobs the
page polls.
"""
from __future__ import annotations

import math
import os
import tempfile
import traceback
from typing import Any

from flask import Flask, jsonify, request, send_from_directory

from .. import APP_VERSION, jobs
from .. import loop as L
from ..core import llm as LLM
from ..core import method as M
from ..benchmark import bench as B
from ..core import trace as T
from ..store import campaign as C

STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")


def _json_safe(o: Any) -> Any:
    if isinstance(o, float):
        return o if math.isfinite(o) else None
    if isinstance(o, dict):
        return {str(k): _json_safe(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_json_safe(v) for v in o]
    if hasattr(o, "item") and not isinstance(o, (str, bytes)):
        try:
            return _json_safe(o.item())
        except Exception:                                   # noqa: BLE001
            return str(o)
    return o


def create_app(demo: bool = False) -> Flask:
    app = Flask(__name__, static_folder=None)
    app.config["OPEN"] = {"campaign": None}
    app.config["DEMO"] = bool(demo)

    def current() -> C.Campaign:
        c = app.config["OPEN"]["campaign"]
        if c is None:
            raise RuntimeError("No campaign is open. Go to the Campaign tab and open one, or create a new one.")
        return c

    def asker() -> LLM.Asker:
        if app.config["DEMO"]:
            from ..core.demo import demo_asker
            return demo_asker()
        return LLM.azure_asker()

    def llm_status() -> dict[str, Any]:
        if app.config["DEMO"]:
            return {"configured": True, "demo": True, "deployment": "offline demo", "endpoint": "none",
                    "env_file": str(LLM.env_file())}
        return {**LLM.status(), "demo": False}

    def ok(payload: Any = None, **extra):
        body = {"ok": True}
        if payload is not None:
            body.update(payload if isinstance(payload, dict) else {"result": payload})
        body.update(extra)
        return jsonify(_json_safe(body))

    @app.errorhandler(Exception)
    def _err(exc):
        from werkzeug.exceptions import HTTPException
        if isinstance(exc, HTTPException):
            return jsonify({"ok": False, "error": exc.description, "kind": exc.name}), exc.code
        code = 400 if isinstance(exc, (ValueError, RuntimeError, KeyError)) else 500
        if code == 500:
            app.logger.error(traceback.format_exc())
        msg = f"missing field {exc}" if isinstance(exc, KeyError) else str(exc)
        return jsonify({"ok": False, "error": msg, "kind": type(exc).__name__}), code

    # ── the page ────────────────────────────────────────────────────────
    @app.route("/")
    def index():
        if os.path.exists(os.path.join(STATIC, "index.html")):
            return send_from_directory(STATIC, "index.html")
        return ("<h1>Gradient LLM</h1><p>The frontend has not been built. "
                "Run <code>npm install && npm run build</code> in <code>frontend/</code>.</p>")

    @app.route("/favicon.ico")
    @app.route("/favicon.svg")
    def favicon():
        if os.path.exists(os.path.join(STATIC, "favicon.svg")):
            return send_from_directory(STATIC, "favicon.svg", mimetype="image/svg+xml")
        return ("", 204)

    @app.route("/assets/<path:fname>")
    def assets(fname):
        return send_from_directory(os.path.join(STATIC, "assets"), fname)

    # ── the app and the model ───────────────────────────────────────────
    @app.get("/api/version")
    def version():
        return ok({"version": APP_VERSION, "llm": llm_status()})

    @app.get("/api/options")
    def options():
        return ok({"limits": M.DEFAULT_LIMITS, "settings": C.DEFAULT_SETTINGS, "budget": C.DEFAULT_BUDGET,
                   "efforts": list(LLM.EFFORTS)})

    @app.post("/api/llm/check")
    def llm_check():
        def _work(prog):
            prog("calling the deployment")
            if app.config["DEMO"]:
                return {"ok": True, "demo": True, "deployment": "offline demo"}
            return LLM.check_connection()
        return ok({"job": jobs.submit("Checking the connection", _work).as_dict()})

    # ── the deployment benchmark ────────────────────────────────────────
    def bench_context() -> dict[str, Any]:
        """Who would be benchmarked right now, and how: the open campaign's prompt and settings, else the defaults."""
        c = app.config["OPEN"]["campaign"]
        st = llm_status()
        return {"campaign": c, "deployment": "offline demo" if st.get("demo") else st.get("deployment"),
                "settings": c.settings() if c else dict(C.DEFAULT_SETTINGS),
                "prompt": c.system_prompt() if c else C.PROMPT_SOURCE.read_text(encoding="utf-8")}

    def bench_result(ctx: dict[str, Any]) -> tuple[Any, Any, bool]:
        """(result, where it came from, whether it is for the deployment, settings and prompt in use now)."""
        key = B.key_for(ctx["deployment"], ctx["settings"], ctx["prompt"]) if ctx["deployment"] else None
        own = ctx["campaign"].benchmark() if ctx["campaign"] else None
        if own is not None and (own.get("key") == key or key is None):
            return own, "campaign", key is not None
        shared = B.cached(key) if key else None
        if shared is not None:
            return shared, "deployment", True
        return own, ("campaign" if own else None), False

    @app.get("/api/benchmark")
    def benchmark():
        ctx = bench_context()
        res, source, current = bench_result(ctx)
        slim = None
        if res is not None:
            slim = {**res, "items": [{k: v for k, v in i.items() if k != "reply"} for i in res["items"]]}
        return ok({"spec": B.spec(), "result": slim, "source": source, "current": current,
                   "deployment": ctx["deployment"], "settings": ctx["settings"], "tasks": B.tasks()})

    @app.post("/api/benchmark/run")
    def benchmark_run():
        ctx = bench_context()
        if not ctx["deployment"]:
            raise RuntimeError(llm_status().get("reason") or "The model is not set up.")
        demo = app.config["DEMO"]

        def _work(prog):
            res = B.run(asker(), deployment=ctx["deployment"], system_prompt=ctx["prompt"], settings=ctx["settings"],
                        demo=demo, progress=prog)
            if ctx["campaign"] is not None:
                res["campaign"] = ctx["campaign"].summary()["name"]
                ctx["campaign"].save_benchmark(res, B.brief(res))
            if not demo and res["summary"]["level"] != "failed":
                B.save_cached(res)
            return {"level": res["summary"]["level"], "label": res["summary"]["label"]}
        return ok({"job": jobs.submit("Benchmarking the deployment", _work).as_dict()})

    @app.get("/api/benchmark/item/<item_id>")
    def benchmark_item(item_id):
        res, _, _ = bench_result(bench_context())
        return ok(B.item_view(res, item_id))

    # ── campaigns ───────────────────────────────────────────────────────
    @app.get("/api/campaigns")
    def list_campaigns():
        show = request.args.get("archived") == "1"
        cards = C.recent()
        n_arch = sum(1 for c in cards if c.get("archived"))
        if not show:
            cards = [c for c in cards if not c.get("archived")]
        return ok({"campaigns": cards, "n_archived": n_arch})

    @app.get("/api/browse")
    def browse():
        """Server-side folder listing: the app and the files are on the same machine."""
        path = os.path.abspath(os.path.expanduser(request.args.get("path") or "~"))
        if not os.path.isdir(path):
            raise ValueError(f"{path} is not a folder; it may have been moved or renamed.")
        entries = []
        try:
            names = sorted(os.listdir(path), key=str.lower)
        except PermissionError:
            raise ValueError(f"This app is not allowed to read {path}. Step up and choose another folder.")
        for name in names:
            full = os.path.join(path, name)
            if not name.startswith(".") and os.path.isdir(full):
                entries.append({"name": name, "path": full, "campaign": C.is_campaign(full)})
        return ok({"path": path, "parent": os.path.dirname(path), "entries": entries,
                   "is_campaign": C.is_campaign(path)})

    @app.post("/api/campaigns/create")
    def create_campaign():
        b = request.get_json(silent=True) or {}
        c = C.create(b["parent_dir"], b.get("info") or {}, limits=b.get("limits"), settings=b.get("settings"),
                     budget=int(b.get("budget") or C.DEFAULT_BUDGET))
        app.config["OPEN"]["campaign"] = c
        return ok({"campaign": c.summary()})

    @app.post("/api/campaigns/open")
    def open_campaign():
        b = request.get_json(silent=True) or {}
        c = C.open_campaign(b["path"])
        app.config["OPEN"]["campaign"] = c
        return ok({"campaign": c.summary()})

    @app.post("/api/campaigns/archive")
    def archive_campaign():
        b = request.get_json(silent=True) or {}
        c = C.open_campaign(b["path"]) if b.get("path") else current()
        C.archive(c, bool(b.get("archived", True)))
        return ok({"campaign": c.summary()})

    @app.post("/api/campaigns/reveal")
    def reveal_campaign():
        """Open the campaign folder in the desktop file manager. Refuses anything that is not a campaign."""
        import subprocess
        import sys
        b = request.get_json(silent=True) or {}
        path = os.path.abspath(b.get("path") or str(current().root))
        if not C.is_campaign(path):
            raise ValueError(f"{path} is not a Gradient LLM campaign folder.")
        cmd = {"darwin": ["open"], "win32": ["explorer"]}.get(sys.platform, ["xdg-open"]) + [path]
        try:
            subprocess.Popen(cmd)
        except Exception as exc:                              # noqa: BLE001
            raise RuntimeError(f"could not open a file manager ({type(exc).__name__}). The folder is at {path}.")
        return ok({"path": path})

    # ── the state every screen reads ────────────────────────────────────
    def pending_view(c: C.Campaign) -> Any:
        p = c.pending()
        if p is None:
            return None
        return {**p, "step": L.pending_step(p), "gradient": M.gradient_table(p["method"]),
                "describe": M.describe(p["method"])}

    @app.get("/api/state")
    def state():
        if app.config["OPEN"]["campaign"] is None:
            return ok({"no_campaign": True, "llm": llm_status()})
        c = current()
        return ok({"campaign": c.summary(), "info": c.info(), "limits": c.limits(), "settings": c.settings(),
                   "budget": c.budget(), "next": L.next_step(c).__dict__, "pending": pending_view(c),
                   "llm": llm_status()})

    # ── the loop ────────────────────────────────────────────────────────
    @app.post("/api/suggest")
    def suggest():
        c = current()
        def _work(prog):
            L.suggest(c, asker(), prog)
            return {"pending": pending_view(c)}
        return ok({"job": jobs.submit("Asking the model for the next method", _work).as_dict()})

    @app.post("/api/manual")
    def manual():
        c = current()
        b = request.get_json(silent=True) or {}
        L.manual(c, b.get("method") or {}, str(b.get("reason") or ""))
        return ok({"pending": pending_view(c)})

    @app.post("/api/upload")
    def upload():
        c = current()
        f = request.files.get("file")
        if f is None or not f.filename:
            raise ValueError("No file was uploaded. Drop the instrument's exported ASCII file onto the upload "
                             "area, or click it to choose the file.")
        fd, tmp = tempfile.mkstemp(suffix=os.path.splitext(f.filename)[1])
        os.close(fd)
        f.save(tmp)
        try:
            L.add_upload(c, tmp, f.filename)
        finally:
            os.remove(tmp)
        return ok({"pending": pending_view(c)})

    @app.post("/api/read")
    def read():
        c = current()
        def _work(prog):
            L.read(c, asker(), prog)
            return {"pending": pending_view(c)}
        return ok({"job": jobs.submit("Reading the trace", _work).as_dict()})

    @app.post("/api/read/skip")
    def read_skip():
        c = current()
        L.skip_read(c)
        return ok({"pending": pending_view(c)})

    @app.post("/api/record")
    def record():
        c = current()
        b = request.get_json(silent=True) or {}
        run = L.record(c, verdict=b.get("verdict") or None, note=str(b.get("note") or ""))
        return ok({"run": run, "best": c.best()})

    @app.post("/api/discard")
    def discard():
        L.discard(current())
        return ok({"next": L.next_step(current()).__dict__})

    # ── the budget and the ending ───────────────────────────────────────
    @app.post("/api/budget/extend")
    def extend_budget():
        b = request.get_json(silent=True) or {}
        current().extend_budget(int(b.get("n") or 0), str(b.get("reason") or ""))
        return ok({"budget": current().budget()})

    @app.post("/api/campaign/finish")
    def finish_campaign():
        b = request.get_json(silent=True) or {}
        current().finish(str(b.get("reason") or ""))
        return ok({"budget": current().budget()})

    @app.post("/api/campaign/reopen")
    def reopen_campaign():
        b = request.get_json(silent=True) or {}
        current().reopen(str(b.get("reason") or ""))
        return ok({"budget": current().budget()})

    @app.get("/api/jobs/<job_id>")
    def job_status(job_id):
        j = jobs.get(job_id)
        if j is None:
            raise ValueError("That job is no longer known to the server; it may have been restarted. Try again.")
        return ok({"job": j.as_dict()})

    # ── the record ──────────────────────────────────────────────────────
    @app.get("/api/runs")
    def runs():
        c = current()
        best = c.best()
        rows = []
        for r in c.runs():
            rows.append({**r, "describe": M.describe(r["method"]), "gradient": M.gradient_table(r["method"]),
                         "is_best": r["run"] == best})
        return ok({"runs": rows, "best": best, "history": c.meta().get("history", []),
                   "csv": str(c.csv_path), "folder": str(c.root)})

    @app.get("/api/trace/<which>")
    def trace(which):
        """The trace of a recorded run (by number) or of the run in flight ("pending"), thinned for drawing."""
        c = current()
        if which == "pending":
            p = c.pending()
            if p is None or not p.get("trace"):
                raise ValueError("no trace has been uploaded for the run in flight")
            name, run = p["trace"], p["run"]
        else:
            r = c.run(int(which))
            name, run = r["trace"], r["run"]
        tr = T.load(c.trace_path(name))
        _, how = T.for_model(tr, int(c.settings()["trace_tokens"]))
        return ok({"run": run, "file": name, "sent": how, **T.display(tr)})

    @app.post("/api/best")
    def set_best():
        b = request.get_json(silent=True) or {}
        current().set_best(int(b["run"]), str(b.get("reason") or ""))
        return ok({"best": current().best()})

    @app.get("/api/transcript")
    def transcript():
        c = current()
        return ok({"calls": c.transcript(), "system_prompt": c.system_prompt(),
                   "usage": c.summary()["usage"]})

    # ── setup ───────────────────────────────────────────────────────────
    @app.get("/api/setup")
    def setup():
        c = current()
        m = c.meta()
        return ok({"info": m["info"], "limits": m["limits"], "limits_text": M.limits_text(m["limits"]),
                   "settings": c.settings(), "history": m.get("history", []), "created_at": m.get("created_at"),
                   "system_prompt": c.system_prompt(), "folder": str(c.root), "n_runs": len(c.runs()),
                   "material": sorted(C.MATERIAL_FIELDS), "llm": llm_status()})

    @app.post("/api/setup/info")
    def edit_info():
        b = request.get_json(silent=True) or {}
        return ok({"info": current().edit_info(b.get("updates") or {}, str(b.get("reason") or ""))})

    @app.post("/api/setup/settings")
    def edit_settings():
        b = request.get_json(silent=True) or {}
        return ok({"settings": current().edit_settings(b.get("settings") or {})})

    return app


def main():
    import argparse
    ap = argparse.ArgumentParser(description="Gradient LLM")
    ap.add_argument("--port", type=int, default=5052)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--open", dest="open_path", default=None, help="open this campaign folder at startup")
    ap.add_argument("--demo", action="store_true",
                    help="use an offline stand-in instead of the model (no key, no tokens, not a model)")
    a = ap.parse_args()
    app = create_app(demo=a.demo)
    if a.open_path:
        app.config["OPEN"]["campaign"] = C.open_campaign(a.open_path)
    st = LLM.status()
    model = "offline demo stand-in" if a.demo else (st.get("deployment") if st["configured"] else "not set up: fill in .env")
    print(f"\n  Gradient LLM {APP_VERSION}  ->  http://{a.host}:{a.port}\n  model: {model}\n")
    app.run(host=a.host, port=a.port, debug=False, threaded=True)


if __name__ == "__main__":
    main()
