"""Live OpenAI-compatible LLM client for real-world scenario runs.

Credentials are read from environment variables or a local `.env` file at the
repository root (never hardcoded in source):
  MEMORYMESH_LLM_BASE_URL        (e.g. https://api.example.com/v1)
  MEMORYMESH_LLM_API_KEY         (Bearer token)
  MEMORYMESH_LLM_MODEL           (optional, default "sensenova-6.8-flash")
  MEMORYMESH_LLM_FALLBACK_MODELS (optional comma-separated fallback models)

If base URL or API key are missing, callers fall back to the deterministic
rule extractor (llm_fn=None).
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable

_REPO_ROOT = Path(__file__).resolve().parents[2]


def _load_dotenv_if_present(dotenv_path: Path | None = None) -> None:
    path = dotenv_path or (_REPO_ROOT / ".env")
    if not path.is_file():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        v = v.strip().strip('"').strip("'")
        if k and k not in os.environ:
            os.environ[k] = v


def llm_config_from_env() -> tuple[str, str, str] | None:
    _load_dotenv_if_present()
    base = os.environ.get("MEMORYMESH_LLM_BASE_URL", "").strip().rstrip("/")
    key = os.environ.get("MEMORYMESH_LLM_API_KEY", "").strip()
    if not base or not key:
        return None
    model = os.environ.get("MEMORYMESH_LLM_MODEL", "").strip() or "sensenova-6.8-flash"
    return base, key, model


def _candidate_models(primary: str) -> list[str]:
    models = [primary]
    raw_fb = os.environ.get("MEMORYMESH_LLM_FALLBACK_MODELS", "") or os.environ.get("MEMORYMESH_LLM_FALLBACK_MODEL", "")
    for item in raw_fb.split(","):
        m = item.strip()
        if m and m not in models:
            models.append(m)
    return models


def chat_completion(
    messages: list[dict[str, str]],
    *,
    temperature: float = 0.0,
    max_tokens: int | None = None,
    timeout_s: float = 30.0,
    retries: int = 0,
    model_override: str | None = None,
) -> str:
    """Call /chat/completions with retries and fallback models."""
    cfg = llm_config_from_env()
    if cfg is None:
        raise RuntimeError("MEMORYMESH_LLM_BASE_URL and MEMORYMESH_LLM_API_KEY must be set (or in .env)")
    base, key, default_model = cfg
    primary_model = model_override or default_model
    models_to_try = _candidate_models(primary_model)

    last_err: Exception | None = None
    for m_idx, model in enumerate(models_to_try):
        for attempt in range(retries + 1):
            payload: dict[str, Any] = {
                "model": model,
                "messages": messages,
                "temperature": temperature,
            }
            if max_tokens is not None:
                payload["max_tokens"] = max_tokens
            body = json.dumps(payload).encode("utf-8")
            req = urllib.request.Request(
                f"{base}/chat/completions",
                data=body,
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {key}",
                },
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=timeout_s) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                content = data["choices"][0]["message"]["content"]
                return str(content)
            except (
                urllib.error.HTTPError,
                urllib.error.URLError,
                TimeoutError,
                OSError,
                KeyError,
                IndexError,
                json.JSONDecodeError,
            ) as exc:
                last_err = exc
                if attempt < retries:
                    time.sleep(1.0 * (attempt + 1))
                elif m_idx < len(models_to_try) - 1:
                    time.sleep(0.5)
    raise RuntimeError(f"LLM request failed after retries: {last_err}") from last_err


def make_llm_fn(
    timeout_s: float = 35.0,
    temperature: float = 0.0,
    model_override: str | None = None,
) -> Callable[[str], str] | None:
    """Return an llm_fn(prompt) -> str callable backed by an OpenAI-compatible
    /chat/completions endpoint, or None if not configured."""
    cfg = llm_config_from_env()
    if cfg is None:
        return None

    def llm_fn(prompt: str) -> str:
        return chat_completion(
            [{"role": "user", "content": prompt}],
            temperature=temperature,
            timeout_s=timeout_s,
            model_override=model_override,
        )

    return llm_fn
