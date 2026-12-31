"""Non-blocking Startup Update Checker for JarvisCore v14.3.

Checks (once per launch, in a low-priority daemon thread, skipping cleanly when offline):
1. **GitHub Releases API** (when `GITHUB_REPO` env var or SQLite pref `github_repo`
   is set, e.g. `yourname/JarvisCore`) — compares `CURRENT_VERSION` against latest tag.
2. **Core Python Package Updates (PyPI JSON API)** — checks `google-genai`, `edge-tts`,
   `PySide6-Essentials`, and `psutil` so Master knows whenever newer releases arrive
   for Gemini, Edge TTS, or the HUD engine.

Never auto-executes unverified code from the internet — only reports updates cleanly
in `MasterResultPanel` (and offers a Yes/No prompt to open the release page or copy
the `pip install --upgrade` command).
"""

from __future__ import annotations

import importlib.metadata
import json
import os
import re
import threading
import time
from typing import Any
from urllib.request import Request, urlopen

from PySide6.QtCore import QObject, Signal

from core.net import is_online

CURRENT_VERSION = "14.3.0"
_CHECKED_PACKAGES = ("google-genai", "edge-tts", "PySide6-Essentials", "psutil")
_USER_AGENT = f"JarvisCore/{CURRENT_VERSION}"


def _parse_version(raw: str) -> tuple[int, ...]:
    nums = [int(n) for n in re.findall(r"\d+", str(raw or ""))]
    return tuple(nums[:4]) if nums else (0,)


def _is_newer(latest: str, current: str) -> bool:
    a, b = _parse_version(latest), _parse_version(current)
    max_len = max(len(a), len(b))
    return a + (0,) * (max_len - len(a)) > b + (0,) * (max_len - len(b))


def _fetch_json(url: str, timeout: float = 4.0) -> dict[str, Any] | None:
    try:
        req = Request(url, headers={"User-Agent": _USER_AGENT, "Accept": "application/json"})
        with urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8", errors="ignore"))
    except Exception:
        return None


def check_updates(*, github_repo: str = "", timeout: float = 4.0) -> dict[str, Any]:
    """Run a clean update scan across GitHub Releases (if configured) and PyPI."""
    if not is_online(timeout=1.2, cache_ttl=4.0):
        return {
            "online": False,
            "has_updates": False,
            "current_version": CURRENT_VERSION,
            "app_update": None,
            "pkg_updates": [],
            "report": "Currently offline, Master — update scan skipped.",
        }

    app_update: dict[str, str] | None = None
    repo = (github_repo or os.environ.get("GITHUB_REPO") or "").strip().strip("/")
    if repo and "/" in repo:
        gh = _fetch_json(f"https://api.github.com/repos/{repo}/releases/latest", timeout=timeout)
        if isinstance(gh, dict) and gh.get("tag_name"):
            latest_tag = str(gh["tag_name"]).strip()
            if _is_newer(latest_tag, CURRENT_VERSION):
                app_update = {
                    "latest": latest_tag,
                    "url": str(gh.get("html_url") or f"https://github.com/{repo}/releases/latest"),
                    "notes": str(gh.get("body") or "").strip()[:300],
                }

    pkg_updates: list[dict[str, str]] = []
    for pkg in _CHECKED_PACKAGES:
        try:
            installed = importlib.metadata.version(pkg)
        except importlib.metadata.PackageNotFoundError:
            continue
        data = _fetch_json(f"https://pypi.org/pypi/{pkg}/json", timeout=timeout)
        if not isinstance(data, dict):
            continue
        latest = str((data.get("info") or {}).get("version") or "").strip()
        if latest and _is_newer(latest, installed):
            pkg_updates.append({"package": pkg, "installed": installed, "latest": latest})

    has_updates = bool(app_update or pkg_updates)
    lines: list[str] = [f"## JarvisCore Update Scan (`v{CURRENT_VERSION}`)"]
    if app_update:
        lines.append(
            f"\n### New JarvisCore Release Available: **{app_update['latest']}**\n"
            f"- Release page: [{app_update['url']}]({app_update['url']})"
        )
        if app_update["notes"]:
            lines.append(f"- Notes: {app_update['notes']}")
    if pkg_updates:
        lines.append("\n### Core Dependency Updates")
        for u in pkg_updates:
            lines.append(f"- **{u['package']}**: `{u['installed']}` → `{u['latest']}`")
        pkgs_cmd = " ".join(u["package"] for u in pkg_updates)
        lines.append(f"\nUpgrade command:\n```bash\npython -m pip install --upgrade {pkgs_cmd}\n```")
    if not has_updates:
        lines.append("\nAll monitored components and releases are **up to date**, Master.")

    return {
        "online": True,
        "has_updates": has_updates,
        "current_version": CURRENT_VERSION,
        "app_update": app_update,
        "pkg_updates": pkg_updates,
        "report": "\n".join(lines),
    }


class UpdateChecker(QObject):
    """Background startup update scanner emitting `updates_found(dict)` only when relevant."""

    updates_found = Signal(object)

    def __init__(self, *, github_repo: str = "", startup_delay: float = 4.0, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._github_repo = github_repo
        self._startup_delay = max(0.0, float(startup_delay))

    def start_background_check(self, *, force_notify: bool = False) -> None:
        def _run() -> None:
            if not force_notify and self._startup_delay > 0:
                time.sleep(self._startup_delay)
            result = check_updates(github_repo=self._github_repo)
            if force_notify or result.get("has_updates"):
                self.updates_found.emit(result)

        threading.Thread(target=_run, daemon=True, name="jarvis-updater").start()
