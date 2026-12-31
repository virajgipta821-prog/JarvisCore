"""Frozen-exe-safe path & persistent API key config helpers for JarvisCore v11.0.

When packaged with PyInstaller (`sys.frozen == True`), persistent files such as
`data/jarvis.db` and `.env` MUST live next to `sys.executable`, never inside
the ephemeral `_MEIPASS` extraction directory.
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def get_app_dir() -> Path:
    """Writable directory containing the exe (when frozen) or project root."""
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def get_resource_path(relative: str | Path) -> Path:
    """Resolve bundled read-only resources inside `_MEIPASS` when frozen."""
    rel = Path(relative)
    if is_frozen():
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            cand = Path(meipass) / rel
            if cand.exists():
                return cand
    return get_app_dir() / rel


def get_data_dir() -> Path:
    data_dir = get_app_dir() / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    return data_dir


def get_db_path() -> Path:
    return get_data_dir() / "jarvis.db"


def get_env_path() -> Path:
    return get_app_dir() / ".env"


def get_temp_dir() -> Path:
    tmp = Path(tempfile.gettempdir()) / "JarvisCore"
    tmp.mkdir(parents=True, exist_ok=True)
    return tmp


def get_tts_cache_dir() -> Path:
    """Persistent pre-cached voice clips directory beside executable / project root."""
    cache_dir = get_app_dir() / "tts_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    return cache_dir


def load_api_key_from_env_file() -> str:
    """Return GEMINI_API_KEY / GOOGLE_API_KEY from env or persistent `.env` file."""
    existing = (os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY") or "").strip()
    if existing:
        return existing

    env_path = get_env_path()
    if not env_path.is_file():
        return ""

    try:
        for raw_line in env_path.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            key = k.strip()
            val = v.strip().strip('"').strip("'")
            if key in ("GEMINI_API_KEY", "GOOGLE_API_KEY") and val:
                os.environ["GEMINI_API_KEY"] = val
                return val
    except OSError:
        return ""
    return ""


def save_api_key_to_env_file(api_key: str) -> Path:
    """Persist GEMINI_API_KEY safely next to the executable / project root."""
    cleaned = api_key.strip().strip('"').strip("'")
    env_path = get_env_path()
    lines: list[str] = []
    replaced = False

    if env_path.is_file():
        try:
            for raw_line in env_path.read_text(encoding="utf-8", errors="ignore").splitlines():
                if raw_line.strip().startswith("GEMINI_API_KEY="):
                    lines.append(f"GEMINI_API_KEY={cleaned}")
                    replaced = True
                else:
                    lines.append(raw_line)
        except OSError:
            lines = []

    if not replaced:
        lines.append(f"GEMINI_API_KEY={cleaned}")

    env_path.write_text("\n".join(lines).strip() + "\n", encoding="utf-8")
    os.environ["GEMINI_API_KEY"] = cleaned
    return env_path
