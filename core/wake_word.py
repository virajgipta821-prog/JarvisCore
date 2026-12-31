"""Optional low-CPU hands-free wake-word listener for JarvisCore v11.0.

Listens in the background for "Hey Jarvis" or "Jarvis" ONLY when toggled ON:
- Zero threads / zero CPU usage while disabled.
- Auto-pauses whenever TTS is speaking or active command listening is running
  so Jarvis never accidentally triggers himself.
- Plays a subtle synthesized futuristic ascending chime on wake detection.
- Degrades gracefully if PyAudio / microphone hardware is unavailable.
"""

from __future__ import annotations

import io
import math
import re
import struct
import threading
import time
import wave
from collections.abc import Callable

from PySide6.QtCore import QObject, Signal

try:
    import winsound
except ImportError:  # pragma: no cover
    winsound = None  # type: ignore[assignment]

try:
    import speech_recognition as sr
except ImportError:  # pragma: no cover
    sr = None  # type: ignore[assignment]

_WAKE_RE = re.compile(r"\b(?:hey\s+)?jarvis\b", re.IGNORECASE)


def _synthesize_wake_chime_wav() -> bytes:
    """Synthesize a crisp ~160ms dual-tone sci-fi chime in memory (zero asset files)."""
    sample_rate = 22050
    dur_s = 0.17
    n_samples = int(sample_rate * dur_s)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        frames = bytearray()
        for i in range(n_samples):
            t = i / float(sample_rate)
            # Smooth upward harmonic sweep + fast fade-out
            if t < 0.08:
                freq = 660.0 + (t / 0.08) * 260.0
                env = min(1.0, t / 0.012) * 0.48
            else:
                freq = 920.0 + ((t - 0.08) / 0.09) * 320.0
                env = max(0.0, 1.0 - (t - 0.08) / 0.09) * 0.52
            sample = math.sin(math.tau * freq * t) + 0.25 * math.sin(math.tau * freq * 2.0 * t)
            pcm = int(max(-32767, min(32767, sample * env * 22000)))
            frames.extend(struct.pack("<h", pcm))
        wf.writeframes(bytes(frames))
    return buf.getvalue()


_WAKE_CHIME_WAV: bytes = _synthesize_wake_chime_wav()


def play_wake_chime() -> None:
    """Play the subtle synthesized futuristic wake chime non-blockingly."""
    if winsound is None:
        return

    def _play() -> None:
        try:
            winsound.PlaySound(_WAKE_CHIME_WAV, winsound.SND_MEMORY | winsound.SND_NODEFAULT)
        except Exception:
            try:
                winsound.Beep(880, 55)
                winsound.Beep(1244, 75)
            except RuntimeError:
                pass

    threading.Thread(target=_play, daemon=True, name="jarvis-wake-chime").start()


def matches_wake_phrase(text: str) -> bool:
    """Return True if recognized speech contains 'Hey Jarvis' or 'Jarvis'."""
    return bool(text and _WAKE_RE.search(text))


class WakeWordListener(QObject):
    """Toggleable low-CPU background listener for 'Hey Jarvis' / 'Jarvis'."""

    wake_detected = Signal()
    status_changed = Signal(bool)
    wake_error = Signal(str)

    def __init__(
        self,
        *,
        is_paused_fn: Callable[[], bool] | None = None,
        cooldown_secs: float = 2.0,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._is_paused_fn = is_paused_fn
        self._cooldown_secs = max(0.5, float(cooldown_secs))
        self._enabled = False
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._last_trigger = 0.0

        self._available = False
        self._unavailable_reason = "SpeechRecognition is not installed."
        if sr is not None:
            try:
                import pyaudio  # noqa: F401

                self._available = True
                self._unavailable_reason = ""
            except ImportError:
                self._available = False
                self._unavailable_reason = (
                    "Wake word requires PyAudio + microphone. Install PyAudio for hands-free listening."
                )

    @property
    def available(self) -> bool:
        return self._available

    @property
    def enabled(self) -> bool:
        with self._lock:
            return self._enabled

    @property
    def unavailable_reason(self) -> str:
        return self._unavailable_reason

    def start(self) -> bool:
        with self._lock:
            if self._enabled:
                return True
            if not self._available:
                self.wake_error.emit(self._unavailable_reason)
                self.status_changed.emit(False)
                return False
            self._enabled = True
            self._stop_event.clear()
            self._thread = threading.Thread(target=self._loop, daemon=True, name="jarvis-wake")
            self._thread.start()
        self.status_changed.emit(True)
        return True

    def stop(self) -> None:
        with self._lock:
            if not self._enabled and (self._thread is None or not self._thread.is_alive()):
                return
            self._enabled = False
            self._stop_event.set()
            thread = self._thread
            self._thread = None
        if thread is not None and thread.is_alive():
            thread.join(timeout=1.5)
        self.status_changed.emit(False)

    def set_enabled(self, enabled: bool) -> bool:
        return self.start() if enabled else (self.stop() or False)

    def toggle(self) -> bool:
        if self.enabled:
            self.stop()
            return False
        return self.start()

    def _loop(self) -> None:
        recognizer = sr.Recognizer()
        recognizer.dynamic_energy_threshold = True
        recognizer.pause_threshold = 0.55
        recognizer.non_speaking_duration = 0.35

        try:
            with sr.Microphone() as source:
                try:
                    recognizer.adjust_for_ambient_noise(source, duration=0.5)
                except Exception:
                    pass

                while not self._stop_event.is_set():
                    # Pause automatically while TTS speaks or command STT is active
                    if self._is_paused_fn is not None:
                        try:
                            if self._is_paused_fn():
                                self._stop_event.wait(0.18)
                                continue
                        except Exception:
                            pass

                    try:
                        audio = recognizer.listen(source, timeout=1.5, phrase_time_limit=2.5)
                    except Exception:
                        # Timeout waiting for speech — loop quietly with near-zero CPU
                        continue

                    if self._stop_event.is_set():
                        break

                    # Re-check pause state after capture (in case TTS started mid-phrase)
                    if self._is_paused_fn is not None:
                        try:
                            if self._is_paused_fn():
                                continue
                        except Exception:
                            pass

                    try:
                        transcript = recognizer.recognize_google(audio).strip()
                    except Exception:
                        continue

                    if matches_wake_phrase(transcript):
                        now = time.monotonic()
                        if now - self._last_trigger >= self._cooldown_secs:
                            self._last_trigger = now
                            play_wake_chime()
                            self.wake_detected.emit()
                            # Small cooldown while full command capture takes over
                            self._stop_event.wait(self._cooldown_secs)
        except Exception as exc:
            if not self._stop_event.is_set():
                self.wake_error.emit(f"Wake word mic error: {exc}")
        finally:
            with self._lock:
                self._enabled = False
            self.status_changed.emit(False)

    def shutdown(self) -> None:
        self.stop()
