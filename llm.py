"""Lightweight OpenAI-compatible Cloud LLM client using httpx (zero extra SDKs)."""
from __future__ import annotations

import os
import re
from typing import Any

import httpx


def _llm_config() -> tuple[str, str, list[str]]:
    base_url = (
        os.environ.get("MEMORYMESH_LLM_BASE_URL")
        or os.environ.get("OPENAI_BASE_URL")
        or "https://api.openai.com/v1"
    ).strip().rstrip("/")
    api_key = (
        os.environ.get("MEMORYMESH_LLM_API_KEY")
        or os.environ.get("OPENAI_API_KEY")
        or ""
    ).strip()
    primary = (os.environ.get("MEMORYMESH_LLM_MODEL") or "gpt-4o-mini").strip()
    fallbacks = [
        m.strip()
        for m in (os.environ.get("MEMORYMESH_LLM_FALLBACK_MODELS") or "").split(",")
        if m.strip()
    ]
    models: list[str] = []
    for m in [primary, *fallbacks]:
        if m and m not in models:
            models.append(m)
    return base_url, api_key, models


def is_llm_configured() -> bool:
    _, api_key, models = _llm_config()
    return bool(api_key and models)


def _clean_content(raw: str) -> str:
    txt = re.sub(r"<think>[\s\S]*?</think>", "", raw or "", flags=re.I)
    if "</think>" in txt.lower():
        idx = txt.lower().rfind("</think>")
        txt = txt[idx + len("</think>") :]
    return txt.strip()


def chat_completion(
    messages: list[dict[str, str]],
    *,
    temperature: float = 0.0,
    max_tokens: int = 2000,
    timeout: float = 14.0,
) -> str | None:
    """Call configured OpenAI-compatible chat/completions API with fallback models."""
    base_url, api_key, models = _llm_config()
    if not api_key or not models:
        return None

    endpoint = base_url if base_url.endswith("/chat/completions") else f"{base_url}/chat/completions"
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}

    for model in models:
        payload_variants = (
            {
                "model": model,
                "messages": messages,
                "temperature": temperature,
                "max_tokens": max_tokens,
                "reasoning_effort": "none",
                "enable_thinking": False,
            },
            {
                "model": model,
                "messages": messages,
                "temperature": temperature,
                "max_tokens": max_tokens,
            },
        )
        for idx, body in enumerate(payload_variants):
            try:
                resp = httpx.post(endpoint, headers=headers, json=body, timeout=timeout)
                if resp.status_code == 400 and idx == 0:
                    # Retry without optional non-thinking params on strict OpenAI-compatible servers
                    continue
                resp.raise_for_status()
                data: dict[str, Any] = resp.json()
                choice = (data.get("choices") or [{}])[0]
                msg = choice.get("message") or {}
                content = _clean_content(str(msg.get("content") or ""))
                finish = str(choice.get("finish_reason") or "")
                # If a reasoning model leaked its raw thought dump and truncated, fall through to next model
                if not content or (finish == "length" and content.startswith("Thinking Process:")):
                    break
                return content
            except Exception:
                break
    return None
