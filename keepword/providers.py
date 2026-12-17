"""Provider-agnostic model layer.

Bond lets the user pick Auto / Claude / Gemini / OpenAI. Keepword
offers the same choice, free by default:

- FREE BY DEFAULT, no key, no account: Mock (offline, deterministic),
  Ollama (local models on the user's machine), and any OpenAI-compatible
  endpoint the user already runs locally (LM Studio, Ollama's OpenAI
  endpoint, OpenRouter with their own key...).
- BRING YOUR OWN KEY (optional, paid by the user, never bought by
  Keepword): Claude (Anthropic), Gemini (Google) and OpenAI providers.
  Keys come from environment variables only — never hardcoded, never
  written to the repo, never stored anywhere by Keepword. With no key
  set, the provider is simply unavailable and the free path is used;
  nothing breaks and nothing is faked.

Named Claude / Gemini / OpenAI are paid services — there is no free
way to use them, and Keepword does not pretend otherwise. A user who
plugs in their own key gets model choice at the original's level
(Auto / Claude / Gemini / OpenAI); a user who does not gets the free
path, which works fully out of the box.

No provider is ever required: extraction and prioritization are
deterministic (see extract.py / prioritize.py); the model is consulted
only for ambiguous text and for Ask.
"""
from __future__ import annotations

import json
import os
import urllib.request
from typing import Optional, Protocol

# OpenAI-compatible endpoint aliases: "api-key:<alias>" resolves the
# base URL. "openai" is the real OpenAI endpoint (needs OPENAI_API_KEY
# via the OpenAI provider); the rest are local / user-run endpoints.
ENDPOINT_ALIASES = {
    "openai": "https://api.openai.com/v1",
    "lmstudio": "http://localhost:1234/v1",
    "ollama-openai": "http://localhost:11434/v1",
    "openrouter": "https://openrouter.ai/api/v1",
}

# Paid providers that need the user's own key. The value is the honest
# reason a key is required — shown when the provider is picked without
# one, instead of silently falling back and pretending it worked.
PAID_KEY_PROVIDERS = {
    "claude": "Claude is a paid Anthropic service: set ANTHROPIC_API_KEY "
              "with your own key (Keepword never buys keys).",
    "gemini": "Gemini is a paid Google service: set GOOGLE_API_KEY "
              "(or GEMINI_API_KEY) with your own key (Keepword never "
              "buys keys).",
    "openai": "OpenAI is a paid service: set OPENAI_API_KEY with your "
              "own key (Keepword never buys keys).",
}


class ModelProvider(Protocol):
    name: str

    def complete(self, prompt: str, system: str = "") -> str:
        """Return the model's reply text for a prompt."""
        ...


class MockProvider:
    """Deterministic offline stand-in. No network, no key, no cost."""

    name = "mock"

    def complete(self, prompt: str, system: str = "") -> str:
        low = prompt.lower()
        if "brief" in low or "morning" in low:
            return (
                "Mock brief: start with your most urgent item, then clear "
                "anything due today. Nothing is blocked."
            )
        if "draft" in low or "follow" in low:
            return (
                "Hi — just following up on this. Could you share an update "
                "when you get a moment? Thanks!"
            )
        if "?" in prompt:
            return (
                "Based on your list, the most urgent item is the one due "
                "soonest. Check the P0 section first."
            )
        return "Mock reply: noted."


class OllamaProvider:
    """Local Ollama server. Default model qwen2.5:3b-instruct (small);
    override with KEEPWORD_OLLAMA_MODEL. Host via KEEPWORD_OLLAMA_HOST."""

    name = "ollama"

    def __init__(self, model: Optional[str] = None, host: Optional[str] = None,
                 timeout: float = 60.0):
        self.model = model or os.environ.get("KEEPWORD_OLLAMA_MODEL", "qwen2.5:3b-instruct")
        self.host = (host or os.environ.get("KEEPWORD_OLLAMA_HOST",
                                            "http://localhost:11434")).rstrip("/")
        self.timeout = timeout

    def reachable(self) -> bool:
        try:
            with urllib.request.urlopen(self.host + "/api/tags", timeout=5) as r:
                return r.status == 200
        except Exception:
            return False

    def complete(self, prompt: str, system: str = "") -> str:
        payload = {
            "model": self.model,
            "prompt": (f"{system}\n\n{prompt}" if system else prompt),
            "stream": False,
        }
        req = urllib.request.Request(
            self.host + "/api/generate",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=self.timeout) as r:
            return json.loads(r.read().decode("utf-8")).get("response", "").strip()


class ApiKeyProvider:
    """OpenAI-compatible chat completions. Key from env only.

    Set KEEPWORD_API_KEY and optionally KEEPWORD_API_BASE (default
    https://api.openai.com/v1) and KEEPWORD_API_MODEL (default gpt-4o-mini).
    The key is read at construction time and never written anywhere.
    """

    name = "api-key"

    def __init__(self, api_key: Optional[str] = None, base: Optional[str] = None,
                 model: Optional[str] = None, timeout: float = 60.0):
        key = api_key or os.environ.get("KEEPWORD_API_KEY", "")
        if not key:
            raise ValueError(
                "No API key: set KEEPWORD_API_KEY in the environment. "
                "Keepword never stores keys."
            )
        self._key = key
        self.base = (base or os.environ.get(
            "KEEPWORD_API_BASE", "https://api.openai.com/v1")).rstrip("/")
        self.model = model or os.environ.get("KEEPWORD_API_MODEL", "gpt-4o-mini")
        self.timeout = timeout

    def complete(self, prompt: str, system: str = "") -> str:
        messages = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})
        payload = {"model": self.model, "messages": messages}
        req = urllib.request.Request(
            self.base + "/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": "Bearer " + self._key,
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=self.timeout) as r:
            data = json.loads(r.read().decode("utf-8"))
        return data["choices"][0]["message"]["content"].strip()


class AnthropicProvider:
    """Claude via the Anthropic Messages API. Bring your own key.

    Key from ANTHROPIC_API_KEY only (env or passed in); model from
    ANTHROPIC_MODEL (default claude-sonnet-4-20250514). ``base`` exists
    so tests can point at a local stub — production use is
    https://api.anthropic.com. No key: construction raises ValueError
    with the reason; the free path is unaffected.
    """

    name = "claude"

    def __init__(self, api_key: Optional[str] = None,
                 base: Optional[str] = None,
                 model: Optional[str] = None, timeout: float = 60.0):
        key = api_key or os.environ.get("ANTHROPIC_API_KEY", "")
        if not key:
            raise ValueError(
                "No Anthropic key: " + PAID_KEY_PROVIDERS["claude"])
        self._key = key
        self.base = (base or "https://api.anthropic.com").rstrip("/")
        self.model = model or os.environ.get(
            "ANTHROPIC_MODEL", "claude-sonnet-4-20250514")
        self.timeout = timeout

    def complete(self, prompt: str, system: str = "") -> str:
        payload = {
            "model": self.model,
            "max_tokens": 1024,
            "messages": [{"role": "user", "content": prompt}],
        }
        if system:
            payload["system"] = system
        req = urllib.request.Request(
            self.base + "/v1/messages",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "x-api-key": self._key,
                "anthropic-version": "2023-06-01",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=self.timeout) as r:
            data = json.loads(r.read().decode("utf-8"))
        blocks = data.get("content", [])
        return "".join(b.get("text", "") for b in blocks
                       if b.get("type") == "text").strip()


class GeminiProvider:
    """Gemini via the Google AI API. Bring your own key.

    Key from GOOGLE_API_KEY (or GEMINI_API_KEY); model from GEMINI_MODEL
    (default gemini-2.0-flash). ``base`` exists so tests can point at a
    local stub — production use is
    https://generativelanguage.googleapis.com. No key: construction
    raises ValueError with the reason; the free path is unaffected.
    """

    name = "gemini"

    def __init__(self, api_key: Optional[str] = None,
                 base: Optional[str] = None,
                 model: Optional[str] = None, timeout: float = 60.0):
        key = (api_key or os.environ.get("GOOGLE_API_KEY", "")
               or os.environ.get("GEMINI_API_KEY", ""))
        if not key:
            raise ValueError(
                "No Google key: " + PAID_KEY_PROVIDERS["gemini"])
        self._key = key
        self.base = (base or
                     "https://generativelanguage.googleapis.com").rstrip("/")
        self.model = model or os.environ.get("GEMINI_MODEL", "gemini-2.0-flash")
        self.timeout = timeout

    def complete(self, prompt: str, system: str = "") -> str:
        url = (f"{self.base}/v1beta/models/{self.model}:generateContent"
               f"?key={self._key}")
        payload: dict = {
            "contents": [{"parts": [{"text": prompt}]}],
        }
        if system:
            payload["system_instruction"] = {"parts": [{"text": system}]}
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=self.timeout) as r:
            data = json.loads(r.read().decode("utf-8"))
        candidates = data.get("candidates", [])
        if not candidates:
            return ""
        parts = candidates[0].get("content", {}).get("parts", [])
        return "".join(p.get("text", "") for p in parts).strip()


class OpenAIProvider(ApiKeyProvider):
    """OpenAI via the chat-completions API. Bring your own key.

    Key from OPENAI_API_KEY only; model from OPENAI_MODEL (default
    gpt-4o-mini). Same endpoint shape as ApiKeyProvider — this is the
    named "OpenAI" slot in the Auto / Claude / Gemini / OpenAI choice.
    No key: construction raises ValueError; the free path is unaffected.
    """

    name = "openai"

    def __init__(self, api_key: Optional[str] = None,
                 base: Optional[str] = None,
                 model: Optional[str] = None, timeout: float = 60.0):
        key = api_key or os.environ.get("OPENAI_API_KEY", "")
        if not key:
            raise ValueError(
                "No OpenAI key: " + PAID_KEY_PROVIDERS["openai"])
        super().__init__(
            api_key=key,
            base=base or "https://api.openai.com/v1",
            model=model or os.environ.get("OPENAI_MODEL", "gpt-4o-mini"),
            timeout=timeout,
        )


# ------------------------------------------------------------------ discovery
def list_ollama_models(host: Optional[str] = None,
                       timeout: float = 5.0) -> list[str]:
    """Names of models installed on the local Ollama server. [] when
    Ollama is not running or unreachable — never raises."""
    host = (host or os.environ.get("KEEPWORD_OLLAMA_HOST",
                                   "http://localhost:11434")).rstrip("/")
    try:
        with urllib.request.urlopen(host + "/api/tags",
                                    timeout=timeout) as r:
            data = json.loads(r.read().decode("utf-8"))
        return [m.get("name", "") for m in data.get("models", [])
                if m.get("name")]
    except Exception:
        return []


def list_endpoint_models(base: Optional[str] = None,
                         api_key: Optional[str] = None,
                         timeout: float = 5.0) -> list[str]:
    """Model ids from an OpenAI-compatible endpoint's /v1/models. []
    when the endpoint is unreachable or unauthenticated — never raises."""
    base = (base or os.environ.get(
        "KEEPWORD_API_BASE", "https://api.openai.com/v1")).rstrip("/")
    key = api_key or os.environ.get("KEEPWORD_API_KEY", "")
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = "Bearer " + key
    try:
        req = urllib.request.Request(base + "/models", headers=headers,
                                     method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.loads(r.read().decode("utf-8"))
        return [m.get("id", "") for m in data.get("data", []) if m.get("id")]
    except Exception:
        return []


def list_models(host: Optional[str] = None, base: Optional[str] = None,
                api_key: Optional[str] = None,
                timeout: float = 5.0) -> list[dict]:
    """Every model the user can actually pick right now, free or keyed.

    Each entry: {"name", "source", "provider"} where source is
    "local" (Ollama on this machine), "endpoint" (the configured
    OpenAI-compatible endpoint), or "builtin" (the mock, always there).
    Named Claude / Gemini / OpenAI appear only when their key is set —
    with no key they are not offered, because offering them would be a
    lie. Never raises; unreachable sources just contribute nothing.
    """
    models: list[dict] = [
        {"name": "mock", "source": "builtin", "provider": "mock"},
    ]
    for name in list_ollama_models(host, timeout):
        models.append({"name": name, "source": "local",
                       "provider": f"ollama:{name}"})
    for model_id in list_endpoint_models(base, api_key, timeout):
        models.append({"name": model_id, "source": "endpoint",
                       "provider": "api-key"})
    if os.environ.get("ANTHROPIC_API_KEY"):
        models.append({"name": os.environ.get(
            "ANTHROPIC_MODEL", "claude-sonnet-4-20250514"),
            "source": "key", "provider": "claude"})
    if os.environ.get("GOOGLE_API_KEY") or os.environ.get("GEMINI_API_KEY"):
        models.append({"name": os.environ.get(
            "GEMINI_MODEL", "gemini-2.0-flash"),
            "source": "key", "provider": "gemini"})
    if os.environ.get("OPENAI_API_KEY"):
        models.append({"name": os.environ.get(
            "OPENAI_MODEL", "gpt-4o-mini"),
            "source": "key", "provider": "openai"})
    return models


# ------------------------------------------------------------------ choosing
def auto_provider(model: Optional[str] = None,
                  host: Optional[str] = None) -> ModelProvider:
    """Bond's "Auto": prefer a local Ollama model when one is running,
    fall back to the offline mock. Never needs a key, never fails."""
    ollama = OllamaProvider(model=model, host=host)
    if ollama.reachable():
        return ollama
    return MockProvider()


def provider_status() -> dict[str, dict]:
    """Which providers are usable right now, and why (not) — for the
    user to see, e.g. "claude: unavailable — needs your ANTHROPIC_API_KEY".

    The Ollama check is a quick local probe (5 s timeout at most).
    """
    ollama_ok = OllamaProvider().reachable()
    status = {
        "mock": {"available": True, "needs_key": False,
                 "reason": "Offline, always available."},
        "ollama": {"available": ollama_ok, "needs_key": False,
                   "reason": ("Local Ollama is running."
                              if ollama_ok else
                              "Ollama is not running on this machine "
                              "(start it, or install from ollama.com).")},
        "api-key": {"available": bool(os.environ.get("KEEPWORD_API_KEY")),
                    "needs_key": True,
                    "reason": ("Key set (KEEPWORD_API_KEY)."
                               if os.environ.get("KEEPWORD_API_KEY") else
                               "No key: set KEEPWORD_API_KEY for an "
                               "OpenAI-compatible endpoint.")},
    }
    for name, env_vars in (
            ("claude", ("ANTHROPIC_API_KEY",)),
            ("gemini", ("GOOGLE_API_KEY", "GEMINI_API_KEY")),
            ("openai", ("OPENAI_API_KEY",))):
        has_key = any(os.environ.get(v) for v in env_vars)
        status[name] = {
            "available": has_key, "needs_key": True,
            "reason": (f"Key set ({env_vars[0]})." if has_key
                       else PAID_KEY_PROVIDERS[name]),
        }
    return status


def get_provider(name: str = "mock") -> ModelProvider:
    """Build a provider by name.

    - "auto" — prefer local Ollama, fall back to mock (free, no key).
    - "mock" — offline deterministic stand-in.
    - "ollama" / "ollama:<model>" — local Ollama, named model
      (e.g. "ollama:llama3.1", "ollama:qwen2.5:7b").
    - "api-key" / "api-key:<alias>" — OpenAI-compatible endpoint; alias
      resolves in ENDPOINT_ALIASES (lmstudio, ollama-openai, openrouter).
    - "claude" / "anthropic" — Claude, needs ANTHROPIC_API_KEY (yours).
    - "gemini" / "google" — Gemini, needs GOOGLE_API_KEY (yours).
    - "openai" — OpenAI, needs OPENAI_API_KEY (yours).

    A named paid provider with no key raises ValueError saying so —
    it is never silently replaced by the mock.
    """
    name = (name or "mock").lower().strip()
    if name == "auto":
        return auto_provider()
    if name == "mock":
        return MockProvider()
    if name == "ollama" or name.startswith("ollama:"):
        model = name.split(":", 1)[1] if ":" in name else None
        return OllamaProvider(model=model or None)
    if name == "api-key" or name.startswith("api-key:"):
        alias = name.split(":", 1)[1] if ":" in name else ""
        base = ENDPOINT_ALIASES.get(alias) if alias else None
        if alias and base is None:
            raise ValueError(
                f"Unknown endpoint alias: {alias!r} "
                f"(use one of: {', '.join(sorted(ENDPOINT_ALIASES))})")
        return ApiKeyProvider(base=base)
    if name in ("claude", "anthropic"):
        return AnthropicProvider()
    if name in ("gemini", "google"):
        return GeminiProvider()
    if name == "openai":
        return OpenAIProvider()
    raise ValueError(
        f"Unknown provider: {name!r} (use auto, mock, ollama[:model], "
        "api-key[:alias], claude, gemini, or openai)")
