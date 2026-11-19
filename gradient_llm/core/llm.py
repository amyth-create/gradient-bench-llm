"""llm.py - the deployment: settings from .env, the client, one structured call.

The model is an Azure OpenAI deployment named in ``<project>/.env``:

    AZURE_ENDPOINT      https://<resource>.openai.azure.com/openai/v1   (v1 surface, no api-version)
                        or https://<resource>.openai.azure.com          (classic, needs AZURE_API_VERSION)
    AZURE_DEPLOYMENT    the deployment name, sent as ``model``
    AZURE_API_KEY
    AZURE_API_VERSION   classic endpoint only

``GRADIENT_LLM_ENV_FILE`` points at another file. The key is never logged,
never written to a campaign folder and never sent to the page.

Every call asks for a JSON object under a strict json_schema response format,
so a reply is either the shape the loop expects or an error, never prose to be
scraped. ``Asker`` is the one seam the loop calls through; tests and the
offline demo put a stand-in behind it.
"""
from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Protocol
from urllib.parse import parse_qs, urlparse

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
ENV_FILE = PROJECT_ROOT / ".env"
ENV_FILE_VAR = "GRADIENT_LLM_ENV_FILE"
DEFAULT_API_VERSION = "2024-10-21"
REQUIRED = ("AZURE_ENDPOINT", "AZURE_DEPLOYMENT", "AZURE_API_KEY")
EFFORTS = ("", "low", "medium", "high")


class NotConfigured(RuntimeError):
    """A required AZURE_* variable is absent or empty."""


@dataclass(frozen=True)
class Settings:
    endpoint: str          # origin only
    deployment: str
    api_key: str
    api_version: str       # classic surface only
    surface: str           # "v1" | "classic"
    env_file: str

    @property
    def base_url(self) -> str:
        return f"{self.endpoint}/openai/v1/"

    def public(self) -> dict[str, Any]:
        """What the page may see. No key."""
        return {"endpoint": self.endpoint, "deployment": self.deployment, "surface": self.surface,
                "env_file": self.env_file}


def env_file() -> Path:
    return Path(os.environ.get(ENV_FILE_VAR) or ENV_FILE).expanduser()


def load_settings(path: Path | None = None) -> Settings:
    """Read the AZURE_* variables. The file never overrides a variable already in the environment."""
    path = Path(path) if path is not None else env_file()
    try:
        from dotenv import dotenv_values
        from_file = {k: (v or "") for k, v in dotenv_values(path).items()} if path.exists() else {}
    except ImportError:
        from_file = {}
    def val(k: str) -> str:
        return (os.environ.get(k) or from_file.get(k) or "").strip().strip('"').strip("'")
    endpoint, deployment, key, version = val("AZURE_ENDPOINT"), val("AZURE_DEPLOYMENT"), val("AZURE_API_KEY"), val("AZURE_API_VERSION")
    surface = "classic"
    if endpoint:
        u = urlparse(endpoint if "://" in endpoint else "https://" + endpoint)
        parts = [p for p in u.path.split("/") if p]
        if parts[:2] == ["openai", "v1"]:
            surface = "v1"
        else:
            # A pasted "target URI" carries the deployment and api-version; recover them when the variables are blank.
            if "deployments" in parts and parts.index("deployments") + 1 < len(parts) and not deployment:
                deployment = parts[parts.index("deployments") + 1]
            qv = parse_qs(u.query).get("api-version")
            if qv and not version:
                version = qv[0]
        endpoint = f"{u.scheme}://{u.netloc}"
    missing = [k for k, v in zip(REQUIRED, (endpoint, deployment, key)) if not v]
    if missing:
        raise NotConfigured(
            f"The model is not set up: {', '.join(missing)} {'is' if len(missing) == 1 else 'are'} empty. "
            f"Fill in {path} and press Check connection on the Setup tab. No restart is needed.")
    if surface == "classic" and not version:
        version = DEFAULT_API_VERSION
    return Settings(endpoint, deployment, key, version, surface, str(path))


def make_client(s: Settings, **kwargs):
    from openai import AzureOpenAI, OpenAI
    if s.surface == "v1":
        return OpenAI(base_url=s.base_url, api_key=s.api_key, **kwargs)
    return AzureOpenAI(azure_endpoint=s.endpoint, api_key=s.api_key, api_version=s.api_version, **kwargs)


def status() -> dict[str, Any]:
    """Whether a deployment is configured, without calling it."""
    try:
        s = load_settings()
    except NotConfigured as e:
        return {"configured": False, "reason": str(e), "env_file": str(env_file())}
    try:
        import openai  # noqa: F401
    except ImportError:
        return {"configured": False, "env_file": s.env_file,
                "reason": "The openai package is not installed: pip install -r requirements.txt"}
    return {"configured": True, **s.public()}


@dataclass
class Reply:
    data: dict[str, Any]
    prompt_tokens: int
    completion_tokens: int
    latency_s: float
    model: str

    def usage(self) -> dict[str, Any]:
        return {"prompt_tokens": self.prompt_tokens, "completion_tokens": self.completion_tokens,
                "latency_s": round(self.latency_s, 1), "model": self.model}


class Asker(Protocol):
    def __call__(self, messages: list[dict], name: str, schema: dict, *, reasoning_effort: str = "",
                 max_completion_tokens: int = 16384) -> Reply: ...


def explain(exc: Exception) -> str:
    """An API failure in words an analyst can act on."""
    name = type(exc).__name__
    text = str(exc)
    if name == "AuthenticationError":
        return "The deployment refused the key (401). Check AZURE_API_KEY in .env."
    if name == "NotFoundError":
        return ("The endpoint answered but did not find the deployment (404). Check AZURE_DEPLOYMENT and "
                "AZURE_ENDPOINT in .env; on a classic endpoint also AZURE_API_VERSION.")
    if name in ("APIConnectionError", "APITimeoutError"):
        return ("Could not reach the deployment. Check the network and AZURE_ENDPOINT; a long trace can also "
                "time out, in which case try again.")
    if name == "RateLimitError":
        return "The deployment is rate limited or out of quota (429). Wait a minute and try again."
    if name == "BadRequestError" and ("context" in text.lower() or "maximum" in text.lower() or "too large" in text.lower()):
        return ("The request was larger than the deployment accepts. Lower the tokens-per-trace setting on the "
                "Setup tab, which thins long exports before they are sent.")
    return f"{name}: {text[:400]}"


def azure_asker(settings: Settings | None = None, timeout: float = 600.0) -> Asker:
    s = settings or load_settings()
    client = make_client(s, max_retries=2, timeout=timeout)

    def ask(messages, name, schema, *, reasoning_effort="", max_completion_tokens=16384) -> Reply:
        extra = {"reasoning_effort": reasoning_effort} if reasoning_effort else {}
        t0 = time.perf_counter()
        try:
            resp = client.chat.completions.create(
                model=s.deployment, messages=messages, max_completion_tokens=max_completion_tokens,
                response_format={"type": "json_schema",
                                 "json_schema": {"name": name, "strict": True, "schema": schema}}, **extra)
        except Exception as e:                                  # noqa: BLE001
            raise RuntimeError(explain(e)) from e
        dt = time.perf_counter() - t0
        choice = resp.choices[0]
        content = (choice.message.content or "").strip()
        if not content:
            why = ("the model spent its whole output allowance thinking; raise the output-token setting on the Setup tab"
                   if choice.finish_reason == "length" else f"finish reason {choice.finish_reason}")
            raise RuntimeError(f"The model returned nothing ({why}).")
        try:
            data = json.loads(content)
        except json.JSONDecodeError as e:
            raise RuntimeError(f"The model's reply was not valid JSON: {content[:200]!r}") from e
        u = resp.usage
        return Reply(data, getattr(u, "prompt_tokens", 0) or 0, getattr(u, "completion_tokens", 0) or 0, dt, s.deployment)

    return ask


def check_connection() -> dict[str, Any]:
    """One small structured call. What the Setup tab's button runs."""
    s = load_settings()
    ask = azure_asker(s, timeout=60.0)
    schema = {"type": "object", "properties": {"ready": {"type": "boolean"}}, "required": ["ready"],
              "additionalProperties": False}
    r = ask([{"role": "user", "content": 'Reply with the JSON object {"ready": true}.'}], "connection_check", schema,
            max_completion_tokens=2048)
    return {"ok": bool(r.data.get("ready")), **s.public(), **r.usage()}


AskerFactory = Callable[[], Asker]
