"""Lightweight offline Double-Clap Wake-Up Detector for JarvisCore v11.0.

Zero-API, low-CPU background detector using `sounddevice` or `pyaudio` (whichever
is available) with `numpy` RMS/crest calculation (pure-Python fallback built in).

Clap filtering rules (prevents false triggers from music, speech, or YouTube):
- Requires a sharp transient spike (RMS >= adaptive threshold AND crest factor >= 1.75)
- Tracks continuous loudness: sustained audio (> 0.18s) resets the armed clap
- Requires clean decay below `threshold * 0.45` between clap #1 and clap #2
- Requires inter-clap interval within `0.15s .. 0.75s`
- Enforces a `1.5s` cooldown after each wake trigger
- Auto-pauses whenever TTS is speaking, command STT is active, or voice is muted
"""

from __future__ import annotations

import math
import struct
import threading
import time
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QObject, Signal

try:
    import numpy as np
except ImportError:  # pragma: no cover
    np = None  # type: ignore[assignment]

try:
    import sounddevice as sd  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover
    sd = None  # type: ignore[assignment]

try:
    import pyaudio  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover
    pyaudio = None  # type: ignore[assignment]

DEFAULT_RATE = 16000
DEFAULT_CHUNK = 1024
DEFAULT_THRESHOLD = 0.35
DEFAULT_MIN_GAP = 0.15
DEFAULT_MAX_GAP = 0.75
DEFAULT_COOLDOWN = 1.5
MAX_SPIKE_DURATION = 0.18
MIN_CREST_FACTOR = 1.75
DECAY_RATIO = 0.45


def compute_rms_and_peak(pcm_int16: bytes) -> tuple[float, float]:
    """Return normalized (rms, peak) in [0.0, 1.0] from mono 16-bit PCM bytes."""
    if not pcm_int16:
        return 0.0, 0.0
    if np is not None:
        arr = np.frombuffer(pcm_int16, dtype=np.int16).astype(np.float32)
        if arr.size == 0:
            return 0.0, 0.0
        norm = arr / 32768.0
        rms = float(np.sqrt(np.mean(norm * norm)))
        peak = float(np.max(np.abs(norm)))
        return rms, peak

    # Pure-Python fallback (Python 3.14-safe, zero extra deps)
    n = len(pcm_int16) // 2
    if n == 0:
        return 0.0, 0.0
    samples = struct.unpack(f"<{n}h", pcm_int16[: n * 2])
    sum_sq = 0.0
    peak_i = 0
    for s in samples:
        a = abs(s)
        if a > peak_i:
            peak_i = a
        sum_sq += s * s
    return math.sqrt(sum_sq / n) / 32768.0, peak_i / 32768.0


class ClapStateMachine:
    """Pure timing/amplitude filter for sharp double-clap detection."""

    def __init__(
        self,
        *,
        threshold: float = DEFAULT_THRESHOLD,
        min_gap: float = DEFAULT_MIN_GAP,
        max_gap: float = DEFAULT_MAX_GAP,
        cooldown: float = DEFAULT_COOLDOWN,
        max_spike_duration: float = MAX_SPIKE_DURATION,
        min_crest_factor: float = MIN_CREST_FACTOR,
    ) -> None:
        self.threshold = max(0.05, min(0.95, float(threshold)))
        self.min_gap = float(min_gap)
        self.max_gap = float(max_gap)
        self.cooldown = float(cooldown)
        self.max_spike_duration = float(max_spike_duration)
        self.min_crest_factor = float(min_crest_factor)

        self._noise_floor = 0.02
        self._first_clap_t: float | None = None
        self._decayed_after_first = False
        self._loud_since_t: float | None = None
        self._last_trigger_t = -10.0

    def reset(self) -> None:
        self._first_clap_t = None
        self._decayed_after_first = False
        self._loud_since_t = None

    def feed(self, rms: float, peak: float, now: float) -> bool:
        """Process one audio chunk. Returns True when a valid double-clap occurs."""
        if now - self._last_trigger_t < self.cooldown:
            self.reset()
            return False

        eff_thresh = max(self.threshold, min(0.85, self._noise_floor * 3.2))
        decay_level = self.threshold * DECAY_RATIO
        sustain_level = self.threshold * 0.55

        # Expire stale armed first clap
        if self._first_clap_t is not None and (now - self._first_clap_t) > self.max_gap:
            self.reset()

        # Track sustained loud audio (rejects music/speech/YouTube)
        if rms >= sustain_level or peak >= eff_thresh:
            if self._loud_since_t is None:
                self._loud_since_t = now
            elif (now - self._loud_since_t) > self.max_spike_duration:
                self.reset()
                return False
        else:
            self._loud_since_t = None
            if rms < decay_level:
                # Gently adapt background noise floor during quiet periods
                self._noise_floor = 0.96 * self._noise_floor + 0.04 * rms
                if self._first_clap_t is not None:
                    self._decayed_after_first = True

        # Sharp transient spike check (either strong RMS or strong peak with transient crest)
        crest = peak / max(rms, 1e-6)
        is_spike = (peak >= eff_thresh or rms >= eff_thresh) and crest >= self.min_crest_factor
        if not is_spike:
            return False

        if self._first_clap_t is None:
            self._first_clap_t = now
            self._decayed_after_first = False
            return False

        # Must decay cleanly between the two claps and land in the 0.15s–0.75s window
        gap = now - self._first_clap_t
        if self._decayed_after_first and self.min_gap <= gap <= self.max_gap:
            self._last_trigger_t = now
            self.reset()
            return True

        # Too close or still ringing from clap #1 — wait for proper decay
        if gap > self.max_gap:
            self._first_clap_t = now
            self._decayed_after_first = False
        return False


class ClapDetector(QObject):
    """Toggleable offline double-clap wake-up listener."""

    clap_detected = Signal()
    status_changed = Signal(bool)
    clap_error = Signal(str)

    def __init__(
        self,
        *,
        threshold: float = DEFAULT_THRESHOLD,
        rate: int = DEFAULT_RATE,
        chunk: int = DEFAULT_CHUNK,
        is_paused_fn: Callable[[], bool] | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._rate = int(rate)
        self._chunk = int(chunk)
        self._is_paused_fn = is_paused_fn
        self._sm = ClapStateMachine(threshold=threshold)
        self._enabled = False
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

        if sd is not None:
            self._backend = "sounddevice"
            self._available = True
            self._unavailable_reason = ""
        elif pyaudio is not None:
            self._backend = "pyaudio"
            self._available = True
            self._unavailable_reason = ""
        else:
            self._backend = "none"
            self._available = False
            self._unavailable_reason = (
                "Double-clap requires sounddevice or PyAudio + microphone."
            )

    @property
    def available(self) -> bool:
        return self._available

    @property
    def backend(self) -> str:
        return self._backend

    @property
    def enabled(self) -> bool:
        with self._lock:
            return self._enabled

    @property
    def threshold(self) -> float:
        return self._sm.threshold

    def set_threshold(self, value: float) -> None:
        self._sm.threshold = max(0.05, min(0.95, float(value)))

    def start(self) -> bool:
        with self._lock:
            if self._enabled:
                return True
            if not self._available:
                self.clap_error.emit(self._unavailable_reason)
                self.status_changed.emit(False)
                return False
            self._sm.reset()
            self._enabled = True
            self._stop_event.clear()
            self._thread = threading.Thread(target=self._loop, daemon=True, name="jarvis-clap")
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

    def toggle(self) -> bool:
        if self.enabled:
            self.stop()
            return False
        return self.start()

    def _is_paused(self) -> bool:
        if self._is_paused_fn is None:
            return False
        try:
            return bool(self._is_paused_fn())
        except Exception:
            return False

    def _handle_pcm(self, pcm_bytes: bytes) -> None:
        if self._is_paused():
            self._sm.reset()
            return
        rms, peak = compute_rms_and_peak(pcm_bytes)
        if self._sm.feed(rms, peak, time.monotonic()):
            print("[CLAP] Double-clap detected! Waking Master's assistant...")
            self.clap_detected.emit()

    def _loop(self) -> None:
        try:
            if self._backend == "sounddevice":
                self._loop_sounddevice()
            elif self._backend == "pyaudio":
                self._loop_pyaudio()
        except Exception as exc:
            if not self._stop_event.is_set():
                print(f"[CLAP ERROR] {type(exc).__name__}: {exc}")
                self.clap_error.emit(f"Clap detector mic error: {exc}")
        finally:
            with self._lock:
                self._enabled = False
            self.status_changed.emit(False)

    def _loop_sounddevice(self) -> None:
        with sd.RawInputStream(
            samplerate=self._rate,
            blocksize=self._chunk,
            channels=1,
            dtype="int16",
        ) as stream:
            while not self._stop_event.is_set():
                data, _overflow = stream.read(self._chunk)
                if self._stop_event.is_set():
                    break
                self._handle_pcm(bytes(data))

    def _loop_pyaudio(self) -> None:
        pa: Any = pyaudio.PyAudio()
        stream: Any = None
        try:
            stream = pa.open(
                format=pyaudio.paInt16,
                channels=1,
                rate=self._rate,
                input=True,
                frames_per_buffer=self._chunk,
            )
            while not self._stop_event.is_set():
                data = stream.read(self._chunk, exception_on_overflow=False)
                if self._stop_event.is_set():
                    break
                self._handle_pcm(data)
        finally:
            if stream is not None:
                try:
                    stream.stop_stream()
                    stream.close()
                except Exception:
                    pass
            try:
                pa.terminate()
            except Exception:
                pass

    def shutdown(self) -> None:
        self.stop()
