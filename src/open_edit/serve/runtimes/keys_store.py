"""v1.8 — Secure Non-Technical BYOK (Bring Your Own Key) Store.

Stores user-entered API keys in ~/.open_edit/keys.json with restricted (0600)
file permissions so non-technical users can paste API keys directly into the UI
without needing shell environment variables.

The provider → env var map is derived from the canonical registry in
``providers.py`` (``ProviderSpec.env_keys``) — no provider is listed here.
"""
from __future__ import annotations

import contextlib
import json
import os
import sys
import tempfile
import threading
from pathlib import Path
from typing import Any

from ..providers import PROVIDERS

KEYS_FILE_PATH = Path.home() / ".open_edit" / "keys.json"

# provider id → env vars that can supply its API key (from ProviderSpec).
env_map: dict[str, list[str]] = {
    spec.name: list(spec.env_keys) for spec in PROVIDERS.values()
}


def _ensure_keys_file_dir() -> Path:
    """Ensure ~/.open_edit directory exists."""
    p = KEYS_FILE_PATH.parent
    p.mkdir(parents=True, exist_ok=True)
    return p


class KeyStoreError(ValueError):
    """An existing store could not be safely read for an update."""


_write_lock = threading.Lock()


def _read_keys() -> dict[str, str]:
    try:
        data = json.loads(KEYS_FILE_PATH.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeError, ValueError) as exc:
        raise KeyStoreError("Existing key store is unreadable; no changes were made.") from exc
    if not isinstance(data, dict) or not all(isinstance(v, str) for v in data.values()):
        raise KeyStoreError("Existing key store is malformed; no changes were made.")
    return {k: v for k, v in data.items() if v}


def load_all_stored_keys() -> dict[str, str]:
    """Reading settings may fall back to environment credentials; never write that fallback."""
    try:
        return _read_keys()
    except KeyStoreError:
        return {}


def save_stored_key(provider: str, key_value: str) -> None:
    """Serialize read/modify/write for simultaneous requests to this server."""
    with _write_lock:
        _save_key(provider, key_value)


def _save_key(provider: str, key_value: str) -> None:
    _ensure_keys_file_dir()
    current = _read_keys()
    cleaned_key = key_value.strip()
    if cleaned_key:
        current[provider] = cleaned_key
    else:
        current.pop(provider, None)

    # Write atomically with restricted permissions (0600)
    content = json.dumps(current, indent=2)
    fd, tmp = tempfile.mkstemp(dir=KEYS_FILE_PATH.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(content)
        if sys.platform != "win32":
            os.chmod(tmp, 0o600)
        os.replace(tmp, KEYS_FILE_PATH)
    except Exception:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def get_stored_key(provider: str) -> str | None:
    """Retrieve stored API key for provider, or None."""
    keys = load_all_stored_keys()
    val = keys.get(provider, "").strip()
    return val if val else None


def mask_key(key: str) -> str:
    """Mask key for UI presentation (e.g. 'sk-a76H...yh2g')."""
    k = key.strip()
    if not k:
        return ""
    if len(k) <= 15:
        return "****"
    return f"{k[:7]}...{k[-4:]}"


def get_masked_keys_summary() -> dict[str, dict[str, Any]]:
    """Return dictionary of provider -> {has_key, masked_key, source}."""
    stored = load_all_stored_keys()

    summary: dict[str, dict[str, Any]] = {}
    for p, env_vars in env_map.items():
        has_key = False
        masked = ""
        source = "none"

        # Check env
        for env_var in env_vars:
            env_val = os.environ.get(env_var, "").strip()
            if env_val:
                has_key = True
                masked = mask_key(env_val)
                source = f"env ({env_var})"
                break

        if not has_key and p in stored:
            has_key = True
            masked = mask_key(stored[p])
            source = "settings (~/.open_edit/keys.json)"

        summary[p] = {
            "has_key": has_key,
            "masked_key": masked,
            "source": source,
        }

    return summary
