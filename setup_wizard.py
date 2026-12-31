"""Interactive First-Time Setup Wizard for JarvisCore v14.3.

Usage:
    python setup_wizard.py          # Interactive first-time setup
    python setup_wizard.py --check  # Non-interactive environment health check
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.paths import (
    get_data_dir,
    get_env_path,
    get_tts_cache_dir,
    load_api_key_from_env_file,
    save_api_key_to_env_file,
)

CORE_PACKAGES: tuple[tuple[str, str, bool], ...] = (
    # (import_name, pip_name, required)
    ("PySide6", "PySide6-Essentials", True),
    ("google.genai", "google-genai", True),
    ("pydantic", "pydantic", True),
    ("psutil", "psutil", True),
    ("edge_tts", "edge-tts", True),
    ("aiohttp", "aiohttp", True),
    ("PIL", "Pillow", True),
    ("mss", "mss", True),
    ("numpy", "numpy", True),
    ("requests", "requests", True),
    ("pyttsx3", "pyttsx3", False),
    ("speech_recognition", "SpeechRecognition", False),
    ("pycaw", "pycaw", False),
    ("comtypes", "comtypes", False),
    ("keyboard", "keyboard", False),
    ("pyperclip", "pyperclip", False),
    ("pydirectinput", "pydirectinput", False),
    ("pyaudio", "PyAudio (optional mic backend)", False),
    ("pygame", "pygame (optional; Windows MF-RAM used otherwise)", False),
)

DEFAULT_GITHUB_REPO = "virajgipta821-prog/JarvisCore"


def _has_module(mod_name: str) -> bool:
    top = mod_name.split(".")[0]
    try:
        return importlib.util.find_spec(top) is not None
    except Exception:
        return False


def check_environment() -> tuple[list[str], list[str]]:
    print("\n=== JarvisCore Environment Check ===")
    py_ok = sys.version_info >= (3, 10)
    print(f"  [{'OK' if py_ok else 'FAIL'}] Python {sys.version.split()[0]}")

    missing_req: list[str] = []
    missing_opt: list[str] = []
    for mod, pip_name, required in CORE_PACKAGES:
        ok = _has_module(mod)
        if ok:
            print(f"  [OK]   {mod}")
        elif required:
            print(f"  [MISS] {mod}  -> pip install {pip_name}")
            missing_req.append(pip_name)
        else:
            print(f"  [OPT]  {mod}  -> {pip_name}")
            missing_opt.append(pip_name)

    data_dir = get_data_dir()
    cache_dir = get_tts_cache_dir()
    print(f"  [OK]   data dir:      {data_dir}")
    print(f"  [OK]   tts_cache dir: {cache_dir}")

    key_present = bool(load_api_key_from_env_file())
    print(f"  [{'OK' if key_present else 'INFO'}] GEMINI_API_KEY in .env: {'configured' if key_present else 'not set yet'}")
    return missing_req, missing_opt


def _configure_api_key() -> None:
    print("\n=== Step 1: Gemini API Key ===")
    existing = load_api_key_from_env_file()
    if existing:
        masked = existing[:4] + "..." + existing[-4:] if len(existing) > 10 else "****"
        print(f"  Existing GEMINI_API_KEY detected ({masked}) in {get_env_path()}.")
        ans = input("  Replace it? (y/N): ").strip().lower()
        if ans != "y":
            return
    print("  Get a free key at: https://aistudio.google.com/apikey")
    print("  (Stored locally in .env — never uploaded to GitHub.)")
    key = input("  Paste GEMINI_API_KEY (or press Enter to skip for offline-only mode): ").strip()
    if key:
        path = save_api_key_to_env_file(key)
        print(f"  [OK] Saved to {path}")
    else:
        print("  [INFO] Skipped. JarvisCore will prompt you on first launch (0-token local commands work offline).")


def _init_database_and_prefs() -> None:
    print("\n=== Step 2: Initialize Memory Database ===")
    try:
        from core.memory import get_memory
        mem = get_memory()
        facts_count = len(mem.get_all_facts())
        print(f"  [OK] SQLite memory initialized ({facts_count} baseline facts loaded).")

        cur_repo = str(mem.get_pref("github_repo", "") or "")
        if not cur_repo:
            ans = input(f"  GitHub repo for auto-update checks [{DEFAULT_GITHUB_REPO}]: ").strip()
            repo = ans if ans else DEFAULT_GITHUB_REPO
            mem.set_pref("github_repo", repo)
            print(f"  [OK] Update checker configured for '{repo}'.")
        else:
            print(f"  [OK] Update checker already pointing to '{cur_repo}'.")
    except Exception as exc:
        print(f"  [WARN] Database init skipped: {exc}")


def _precache_phrases() -> None:
    print("\n=== Step 3: Optional Instant Voice Pre-Cache ===")
    if not _has_module("edge_tts"):
        print("  [INFO] edge-tts not installed — skipping pre-cache.")
        return
    ans = input("  Pre-cache instant Jarvis voice clips into tts_cache/ now? (Y/n): ").strip().lower()
    if ans == "n":
        print("  [INFO] Skipped (clips will auto-cache in the background on first launch).")
        return
    try:
        from core.net import is_online
        if not is_online(timeout=1.5, force_refresh=True):
            print("  [INFO] Offline — skipping pre-cache (will auto-cache when online).")
            return
        from core.voice import VoiceEngine, PRECACHED_PHRASES
        import time

        ve = VoiceEngine(muted=True, precache=True)
        print(f"  Caching {len(PRECACHED_PHRASES)} instant phrases...")
        deadline = time.monotonic() + 35.0
        while ve.cached_phrase_count < len(PRECACHED_PHRASES) and time.monotonic() < deadline:
            time.sleep(0.25)
        print(f"  [OK] Cached {ve.cached_phrase_count}/{len(PRECACHED_PHRASES)} clips in RAM & tts_cache/.")
        ve.shutdown()
    except Exception as exc:
        print(f"  [WARN] Pre-cache skipped: {exc}")


def main() -> int:
    check_only = "--check" in sys.argv[1:]
    missing_req, _missing_opt = check_environment()

    if check_only:
        if missing_req:
            print(f"\n[FAIL] Missing required package(s): {', '.join(missing_req)}")
            return 1
        print("\n[OK] All required JarvisCore dependencies are ready!")
        return 0

    _configure_api_key()
    _init_database_and_prefs()
    _precache_phrases()

    if missing_req:
        print("\n[WARNING] Install missing required packages before launching:")
        print(f"  python -m pip install {' '.join(missing_req)}")
    else:
        print("\n[READY] JarvisCore v14.3 is configured and ready to launch!")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
