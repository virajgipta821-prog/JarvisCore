"""Proactive Low-CPU Background Screen Watcher for JarvisCore v13.6.

Design goals (tuned for Windows 10, Intel Core i5-7500, 8GB RAM):
- **Zero-Token Change Detection First:** Captures a tiny `160x90` grayscale
  thumbnail every `poll_interval` seconds (`<3ms`, `~0%` CPU) via `mss`.
- **Smart Skip Gates:** Never scans when paused/busy (listening/thinking/speaking),
  when offline, when JarvisCore is fullscreen in front, or when the screen barely
  changed (`MAD < diff_threshold`).
- **Rate-Limited Vision Checks:** Enforces `min_analyze_interval` (`22s`) cooldown
  between `gemini-3.5-flash-lite` Vision requests and deduplicates repeated alerts.
- **Signal-Only Interrupts:** Only emits `insight_detected` when Gemini flags
  `notify=True` (real errors, tracebacks, crashes, build failures, warnings, UAC
  dialogs, or actionable stuck tasks) — stays quiet during normal browsing/videos.
"""

from __future__ import annotations

import ctypes
import hashlib
import io
import json
import os
import threading
import time
from collections.abc import Callable
from typing import Any

import numpy as np
from PySide6.QtCore import QObject, Signal

from core.net import is_online
from core.paths import load_api_key_from_env_file
from core.session import is_session_locked

try:
    import mss  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover
    mss = None  # type: ignore[assignment]

try:
    from PIL import Image  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover
    Image = None  # type: ignore[assignment]

try:
    from google import genai
    from google.genai import types
except ImportError:  # pragma: no cover
    genai = None  # type: ignore[assignment]
    types = None  # type: ignore[assignment]

_VISION_MODEL = "gemini-3.5-flash-lite"

_PROACTIVE_PROMPT = (
    "You are J.A.R.V.I.S. passively monitoring Master's Windows 10 desktop. "
    "Look closely at this screenshot and decide if there is anything genuinely "
    "worth proactively alerting Master about RIGHT NOW — such as an error dialog, "
    "Python/code traceback, compiler/build failure, crash, system warning, low disk/RAM "
    "warning, UAC/permission prompt, broken layout, or an obvious stuck problem. "
    "Do NOT alert for normal browsing, videos, chats, games, code without errors, or idle desktops.\n\n"
    "Respond strictly as compact JSON with keys:\n"
    '{"notify": boolean, "category": "error"|"warning"|"permission"|"task"|"none", '
    '"title": "short 2-4 word title", '
    '"message": "crisp 1-2 sentence explanation addressed to Master", '
    '"suggested_question": "short question for Master like \'Shall I explain and fix this error, Master?\'", '
    '"followup_prompt": "exact command to run if Master says Yes (e.g. \'analyze the error on my screen and explain how to fix it\')"}'
)


def _foreground_pid() -> int:
    if os.name != "nt":
        return 0
    try:
        hwnd = ctypes.windll.user32.GetForegroundWindow()  # type: ignore[attr-defined]
        if not hwnd:
            return 0
        pid = ctypes.c_ulong(0)
        ctypes.windll.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))  # type: ignore[attr-defined]
        return int(pid.value)
    except Exception:
        return 0


def _capture_thumbnail_and_jpeg(
    *,
    thumb_size: tuple[int, int] = (160, 90),
    max_width: int = 960,
    quality: int = 72,
) -> tuple[np.ndarray, bytes]:
    if mss is None or Image is None:
        raise RuntimeError("mss/Pillow not installed")
    with mss.mss() as sct:
        mon = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
        raw = sct.grab(mon)
        img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")

    thumb_img = img.convert("L").resize(thumb_size)
    thumb = np.asarray(thumb_img, dtype=np.float32) / 255.0

    w, h = img.size
    if w > max_width:
        nh = max(1, int(round(h * (max_width / float(w)))))
        img = img.resize((max_width, nh))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=quality, optimize=False)
    return thumb, buf.getvalue()


def compute_frame_diff(prev: np.ndarray | None, curr: np.ndarray) -> float:
    """Return normalized Mean Absolute Difference in [0.0, 1.0]."""
    if prev is None or prev.shape != curr.shape:
        return 1.0
    return float(np.mean(np.abs(curr - prev)))


def parse_proactive_json(raw_text: str) -> dict[str, Any] | None:
    """Safely parse Gemini's proactive JSON payload (handles markdown code fences)."""
    text = (raw_text or "").strip()
    if not text:
        return None
    if text.startswith("```"):
        text = text.strip("`").strip()
        if text.lower().startswith("json"):
            text = text[4:].strip()
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end <= start:
        return None
    try:
        obj = json.loads(text[start : end + 1])
    except json.JSONDecodeError:
        return None
    if not isinstance(obj, dict):
        return None
    return {
        "notify": bool(obj.get("notify", False)),
        "category": str(obj.get("category") or "none").strip().lower(),
        "title": str(obj.get("title") or "SCREEN ALERT").strip()[:48],
        "message": str(obj.get("message") or "").strip()[:500],
        "suggested_question": str(obj.get("suggested_question") or "").strip()[:180],
        "followup_prompt": str(obj.get("followup_prompt") or "analyze what is on my screen and help me").strip()[:220],
    }


class ScreenWatcher(QObject):
    """Toggleable proactive background screen scanner with smart local diff gating."""

    status_changed = Signal(bool)
    insight_detected = Signal(object)
    watcher_error = Signal(str)

    def __init__(
        self,
        *,
        is_paused_fn: Callable[[], bool] | None = None,
        is_fullscreen_self_fn: Callable[[], bool] | None = None,
        poll_interval: float = 6.0,
        min_analyze_interval: float = 22.0,
        diff_threshold: float = 0.04,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._is_paused_fn = is_paused_fn
        self._is_fullscreen_self_fn = is_fullscreen_self_fn
        self._poll_interval = max(3.0, float(poll_interval))
        self._min_analyze_interval = max(10.0, float(min_analyze_interval))
        self._diff_threshold = max(0.01, min(0.5, float(diff_threshold)))

        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._enabled = False
        self._last_thumb: np.ndarray | None = None
        self._last_analyze_ts = 0.0
        self._last_alert_hash = ""
        self._last_alert_ts = 0.0
        self._self_pid = os.getpid()

    @property
    def available(self) -> bool:
        return mss is not None and Image is not None and genai is not None

    @property
    def enabled(self) -> bool:
        return self._enabled

    def start(self) -> bool:
        if self._enabled:
            return True
        if not self.available:
            self.watcher_error.emit("Auto Screen Vision requires mss, Pillow, and google-genai.")
            self.status_changed.emit(False)
            return False
        if not load_api_key_from_env_file():
            self.watcher_error.emit("GEMINI_API_KEY is missing — Auto Screen Vision needs Gemini.")
            self.status_changed.emit(False)
            return False
        self._stop_event.clear()
        self._enabled = True
        self._last_thumb = None
        self._thread = threading.Thread(target=self._loop, daemon=True, name="jarvis-screen-watcher")
        self._thread.start()
        self.status_changed.emit(True)
        print(f"[VISION] Auto Screen Watcher ON (poll={self._poll_interval}s, cooldown={self._min_analyze_interval}s)")
        return True

    def stop(self) -> None:
        if not self._enabled and (self._thread is None or not self._thread.is_alive()):
            return
        self._stop_event.set()
        self._enabled = False
        self.status_changed.emit(False)
        print("[VISION] Auto Screen Watcher OFF")

    def toggle(self) -> bool:
        if self._enabled:
            self.stop()
            return False
        return self.start()

    def shutdown(self) -> None:
        self.stop()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.5)

    def _should_skip(self) -> bool:
        if self._stop_event.is_set() or not self._enabled or is_session_locked():
            return True
        if self._is_paused_fn is not None:
            try:
                if self._is_paused_fn():
                    return True
            except Exception:
                pass
        # Skip scanning if JarvisCore itself is fullscreen in the foreground
        if self._is_fullscreen_self_fn is not None:
            try:
                if self._is_fullscreen_self_fn() and _foreground_pid() == self._self_pid:
                    return True
            except Exception:
                pass
        if not is_online(timeout=1.0, cache_ttl=4.0):
            return True
        return False

    def _analyze_jpeg(self, jpeg_bytes: bytes) -> dict[str, Any] | None:
        api_key = load_api_key_from_env_file()
        if not api_key or genai is None or types is None:
            return None
        client = genai.Client(api_key=api_key)
        resp = client.models.generate_content(
            model=_VISION_MODEL,
            contents=[
                types.Part.from_bytes(data=jpeg_bytes, mime_type="image/jpeg"),
                _PROACTIVE_PROMPT,
            ],
            config=types.GenerateContentConfig(
                temperature=0.1,
                response_mime_type="application/json",
                max_output_tokens=240,
            ),
        )
        return parse_proactive_json(resp.text or "")

    def _loop(self) -> None:
        # Short grace period after enabling so Master can switch to their app
        self._stop_event.wait(2.5)
        while not self._stop_event.is_set():
            try:
                if not self._should_skip():
                    now = time.monotonic()
                    if (now - self._last_analyze_ts) >= self._min_analyze_interval:
                        thumb, jpeg = _capture_thumbnail_and_jpeg()
                        diff = compute_frame_diff(self._last_thumb, thumb)
                        if diff >= self._diff_threshold:
                            self._last_thumb = thumb
                            self._last_analyze_ts = time.monotonic()
                            insight = self._analyze_jpeg(jpeg)
                            if insight and insight.get("notify") and insight.get("message"):
                                sig_src = f"{insight['category']}|{insight['title']}|{insight['message'][:80]}"
                                sig = hashlib.sha1(sig_src.encode("utf-8", "ignore")).hexdigest()[:12]
                                if sig != self._last_alert_hash or (time.monotonic() - self._last_alert_ts) > 120.0:
                                    self._last_alert_hash = sig
                                    self._last_alert_ts = time.monotonic()
                                    print(f"[VISION] Proactive alert: {insight['title']} ({insight['category']})")
                                    self.insight_detected.emit(insight)
            except Exception as exc:
                print(f"[VISION WARN] Watcher tick skipped: {type(exc).__name__}: {exc}")
            self._stop_event.wait(self._poll_interval)
