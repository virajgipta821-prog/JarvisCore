"""Lightweight cached network connectivity check for JarvisCore v13.0.

Keeps offline fallback instantaneous without ever blocking the 60 FPS UI thread.
"""

from __future__ import annotations

import socket
import threading
import time
from collections.abc import Callable

_LOCK = threading.Lock()
_LAST_CHECK_T = 0.0
_LAST_RESULT = True
_OVERRIDE: bool | None = None

_PROBE_TARGETS: tuple[tuple[str, int], ...] = (
    ("1.1.1.1", 443),
    ("8.8.4.4", 443),
    ("1.1.1.1", 53),
)


def set_online_override(state: bool | None) -> None:
    """Force online/offline state for testing (pass None to restore live probing)."""
    global _OVERRIDE
    with _LOCK:
        _OVERRIDE = state


def _probe_tcp(timeout: float = 1.5) -> bool:
    for host, port in _PROBE_TARGETS:
        sock = None
        try:
            sock = socket.create_connection((host, port), timeout=timeout)
            return True
        except OSError:
            continue
        finally:
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass
    return False


def is_online(*, timeout: float = 1.5, cache_ttl: float = 4.0, force_refresh: bool = False) -> bool:
    """Return True if internet is reachable (result cached for `cache_ttl` seconds)."""
    global _LAST_CHECK_T, _LAST_RESULT
    with _LOCK:
        if _OVERRIDE is not None:
            return _OVERRIDE
        now = time.monotonic()
        if not force_refresh and _LAST_CHECK_T > 0.0 and (now - _LAST_CHECK_T) < cache_ttl:
            return _LAST_RESULT

    result = _probe_tcp(timeout=timeout)
    with _LOCK:
        _LAST_RESULT = result
        _LAST_CHECK_T = time.monotonic()
    return result


def check_online_async(callback: Callable[[bool], None], *, timeout: float = 1.5) -> None:
    """Probe connectivity on a daemon thread and deliver result to `callback`."""

    def _run() -> None:
        callback(is_online(timeout=timeout, force_refresh=True))

    threading.Thread(target=_run, daemon=True, name="jarvis-net-probe").start()
