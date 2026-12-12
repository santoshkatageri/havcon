"""Named LLM provider profiles.

A profile holds only non-secret settings (type, endpoint, model) plus the *name* of the
environment variable that holds its API key. Keys never live in the profile file.
"""
from __future__ import annotations

import logging
import os
from pathlib import Path

import yaml
from dotenv import dotenv_values
from pydantic import BaseModel, ConfigDict

logger = logging.getLogger(__name__)

OPENAI_COMPATIBLE = "openai-compatible"  # OpenAI, Qwen, Ollama, vLLM, any /v1 endpoint
ANTHROPIC = "anthropic"
PROVIDER_TYPES = (OPENAI_COMPATIBLE, ANTHROPIC)


class ProviderProfile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: str = OPENAI_COMPATIBLE
    model: str
    base_url: str = ""  # required for openai-compatible, optional for anthropic
    api_key_env: str = ""  # env var holding the key; empty = endpoint needs no key (e.g. Ollama)


def load_profiles(path: str) -> dict[str, ProviderProfile]:
    if not path:
        return {}
    raw = yaml.safe_load(Path(path).read_text()) or {}
    profiles = raw.get("providers", {})
    if not isinstance(profiles, dict):
        raise ValueError(f"{path}: 'providers' must be a mapping of name -> profile")
    out = {name: ProviderProfile(**spec) for name, spec in profiles.items()}
    for name, p in out.items():
        if p.type not in PROVIDER_TYPES:
            raise ValueError(f"provider '{name}': type must be one of {PROVIDER_TYPES}, got '{p.type}'")
        if p.type == OPENAI_COMPATIBLE and not p.base_url:
            raise ValueError(f"provider '{name}': base_url is required for type {OPENAI_COMPATIBLE}")
    return out


def resolve_api_key(env_name: str) -> str:
    """Read a key from the process environment, falling back to a local .env file."""
    if not env_name:
        return ""
    return (os.environ.get(env_name) or dotenv_values(".env").get(env_name) or "").strip()
