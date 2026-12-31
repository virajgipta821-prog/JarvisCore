"""Windows 10 Lock-Screen / Secure Desktop detector for JarvisCore v14.1.

Important platform honesty:
- Windows isolates the Lock Screen on the `Winlogon` Secure Desktop; normal user
  apps cannot (and must not bypass Windows security to) draw overlays, capture
  screenshots, or inject mouse/keyboard events onto the lock screen.
- However, background audio (`edge-tts` / `PlaySoundW` / `pyttsx3`), microphone
  wake word / double-clap, timers, System Health Guardian, notes, math, media
  controls, and Gemini voice Q&A ALL keep working seamlessly while locked!
"""

from __future__ import annotations

import ctypes
import os
import threading
import time
from typing import Any

from PySide6.QtCore import QObject, Signal

_DESKTOP_SWITCHDESKTOP = 0x0100
_LOCK_OVERRIDE: bool | None = None
_LOCK_GUARD = threading.Lock()


def set_lock_override(state: bool | None) -> None:
    """Force locked/unlocked state for tests (pass None to restore live Windows probing)."""
    global _LOCK_OVERRIDE
    with _LOCK_GUARD:
        _LOCK_OVERRIDE = state


def is_session_locked() -> bool:
    """Return True if Windows is currently on the Lock Screen / Secure Desktop."""
    with _LOCK_GUARD:
        if _LOCK_OVERRIDE is not None:
            return _LOCK_OVERRIDE
    if os.name != "nt":
        return False
    try:
        user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        hdesk = user32.OpenInputDesktop(0, False, _DESKTOP_SWITCHDESKTOP)
        if not hdesk:
            return True
        user32.CloseDesktop(hdesk)
        return False
    except Exception:
        return False


class SessionMonitor(QObject):
    """Lightweight daemon monitor emitting `lock_state_changed(locked: bool)`."""

    lock_state_changed = Signal(bool)

    def __init__(self, *, poll_interval: float = 1.5, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._poll_interval = max(0.5, float(poll_interval))
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._locked = False
        self._locked_since = 0.0
        self._last_lock_duration = 0.0

    @property
    def is_locked(self) -> bool:
        return self._locked

    @property
    def last_lock_duration(self) -> float:
        return self._last_lock_duration

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._locked = is_session_locked()
        if self._locked:
            self._locked_since = time.monotonic()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="jarvis-session")
        self._thread.start()

    def shutdown(self) -> None:
        self._stop_event.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.5)

    def _loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                cur = is_session_locked()
                if cur != self._locked:
                    if cur:
                        self._locked = True
                        self._locked_since = time.monotonic()
                        print("[SESSION] Windows LOCKED — entering hands-free audio mode.")
                        self.lock_state_changed.emit(True)
                    else:
                        self._last_lock_duration = max(0.0, time.monotonic() - self._locked_since)
                        self._locked = False
                        print(f"[SESSION] Windows UNLOCKED (locked {self._last_lock_duration:.1f}s) — resuming full HUD.")
                        self.lock_state_changed.emit(False)
            except Exception as exc:
                print(f"[SESSION WARN] {type(exc).__name__}: {exc}")
            self._stop_event.wait(self._poll_interval)
