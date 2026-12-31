"""Proactive System Health Guardian for JarvisCore v13.7.

Quietly monitors PC vitals every `poll_interval` seconds (`<1ms`, ~0% CPU via `psutil`)
like the real J.A.R.V.I.S. checking suit integrity — alerting Master ONLY on genuine
thresholds with actionable Yes/No prompts and 5-minute cooldowns per alert type.
"""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable
from typing import Any

import psutil
from PySide6.QtCore import QObject, Signal

_PROTECTED_NAMES = frozenset({
    "system", "system idle process", "registry", "smss.exe", "csrss.exe",
    "wininit.exe", "services.exe", "lsass.exe", "svchost.exe", "winlogon.exe",
    "fontdrvhost.exe", "dwm.exe", "conhost.exe", "explorer.exe", "memcompression",
    "msmpeng.exe", "jarviscore.exe",
})


def _top_ram_hog() -> tuple[str, float]:
    """Return `(process_name, total_mb)` for the heaviest non-system app."""
    grouped: dict[str, float] = {}
    for proc in psutil.process_iter(["name", "memory_info"]):
        try:
            name = (proc.info.get("name") or "").strip()
            low = name.lower()
            if not name or low in _PROTECTED_NAMES or "idle" in low:
                continue
            mem = proc.info.get("memory_info")
            if mem:
                grouped[name] = grouped.get(name, 0.0) + (mem.rss / (1024 ** 2))
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    if not grouped:
        return ("", 0.0)
    top_name, top_mb = max(grouped.items(), key=lambda kv: kv[1])
    return (top_name, top_mb)


def _top_cpu_hog() -> tuple[str, float]:
    best_name, best_cpu = "", 0.0
    for proc in psutil.process_iter(["name", "cpu_percent"]):
        try:
            name = (proc.info.get("name") or "").strip()
            low = name.lower()
            if not name or low in _PROTECTED_NAMES or "idle" in low:
                continue
            cpu = float(proc.info.get("cpu_percent") or 0.0)
            if cpu > best_cpu:
                best_name, best_cpu = name, cpu
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return (best_name, best_cpu)


def evaluate_vitals(
    *,
    ram_pct: float,
    cpu_pct: float,
    cpu_streak: int,
    disk_free_gb: float,
    battery_pct: float | None = None,
    battery_plugged: bool | None = None,
    ram_threshold: float = 88.0,
    cpu_threshold: float = 90.0,
    disk_free_threshold_gb: float = 10.0,
    battery_threshold: float = 20.0,
) -> dict[str, Any] | None:
    """Pure threshold check — returns alert dict or None (easy to unit test)."""
    if ram_pct >= ram_threshold:
        return {
            "kind": "ram_high",
            "title": "GUARDIAN // HIGH MEMORY",
            "severity": "warning",
            "ram_pct": ram_pct,
        }
    if cpu_pct >= cpu_threshold and cpu_streak >= 2:
        return {
            "kind": "cpu_high",
            "title": "GUARDIAN // HIGH CPU",
            "severity": "warning",
            "cpu_pct": cpu_pct,
        }
    if disk_free_gb < disk_free_threshold_gb:
        return {
            "kind": "disk_low",
            "title": "GUARDIAN // LOW STORAGE",
            "severity": "warning",
            "disk_free_gb": disk_free_gb,
        }
    if battery_pct is not None and battery_plugged is False and battery_pct < battery_threshold:
        return {
            "kind": "battery_low",
            "title": "GUARDIAN // LOW POWER",
            "severity": "warning",
            "battery_pct": battery_pct,
        }
    return None


class SystemGuardian(QObject):
    """Background low-CPU vitals monitor emitting actionable Yes/No health alerts."""

    alert_detected = Signal(object)
    status_changed = Signal(bool)

    def __init__(
        self,
        *,
        is_paused_fn: Callable[[], bool] | None = None,
        poll_interval: float = 30.0,
        cooldown_s: float = 300.0,
        ram_threshold: float = 88.0,
        cpu_threshold: float = 90.0,
        disk_free_threshold_gb: float = 10.0,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._is_paused_fn = is_paused_fn
        self._poll_interval = max(10.0, float(poll_interval))
        self._cooldown_s = max(60.0, float(cooldown_s))
        self._ram_threshold = float(ram_threshold)
        self._cpu_threshold = float(cpu_threshold)
        self._disk_free_threshold_gb = float(disk_free_threshold_gb)

        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._enabled = False
        self._cooldowns: dict[str, float] = {}
        self._cpu_streak = 0

    @property
    def enabled(self) -> bool:
        return self._enabled

    def start(self) -> bool:
        if self._enabled:
            return True
        self._stop_event.clear()
        self._enabled = True
        self._thread = threading.Thread(target=self._loop, daemon=True, name="jarvis-guardian")
        self._thread.start()
        self.status_changed.emit(True)
        print(f"[GUARDIAN] System Health Guardian ON (poll={self._poll_interval}s, RAM>={self._ram_threshold:.0f}%)")
        return True

    def stop(self) -> None:
        if not self._enabled and (self._thread is None or not self._thread.is_alive()):
            return
        self._stop_event.set()
        self._enabled = False
        self.status_changed.emit(False)
        print("[GUARDIAN] System Health Guardian OFF")

    def toggle(self) -> bool:
        if self._enabled:
            self.stop()
            return False
        return self.start()

    def shutdown(self) -> None:
        self.stop()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.5)

    def _can_emit(self, kind: str) -> bool:
        last = self._cooldowns.get(kind, 0.0)
        return (time.monotonic() - last) >= self._cooldown_s

    def _loop(self) -> None:
        # Let boot finish cleanly before first check
        psutil.cpu_percent(interval=None)
        self._stop_event.wait(12.0)

        while not self._stop_event.is_set():
            try:
                paused = False
                if self._is_paused_fn is not None:
                    try:
                        paused = bool(self._is_paused_fn())
                    except Exception:
                        paused = False

                if not paused:
                    ram_pct = float(psutil.virtual_memory().percent)
                    cpu_pct = float(psutil.cpu_percent(interval=None))
                    self._cpu_streak = (self._cpu_streak + 1) if cpu_pct >= self._cpu_threshold else 0

                    sys_drive = os.environ.get("SystemDrive", "C:") + "\\"
                    disk_free_gb = float(psutil.disk_usage(sys_drive).free) / (1024 ** 3)

                    batt = None
                    try:
                        batt = psutil.sensors_battery()
                    except Exception:
                        batt = None

                    hit = evaluate_vitals(
                        ram_pct=ram_pct,
                        cpu_pct=cpu_pct,
                        cpu_streak=self._cpu_streak,
                        disk_free_gb=disk_free_gb,
                        battery_pct=(float(batt.percent) if batt else None),
                        battery_plugged=(bool(batt.power_plugged) if batt else None),
                        ram_threshold=self._ram_threshold,
                        cpu_threshold=self._cpu_threshold,
                        disk_free_threshold_gb=self._disk_free_threshold_gb,
                    )
                    if hit and self._can_emit(hit["kind"]):
                        kind = hit["kind"]
                        msg = ""
                        followup = ""
                        if kind == "ram_high":
                            name, mb = _top_ram_hog()
                            if name:
                                gb_str = f"{mb / 1024:.1f} GB" if mb >= 1024 else f"{mb:.0f} MB"
                                clean = name.replace(".exe", "")
                                msg = f"Memory usage is at {ram_pct:.0f}%, Master. {name} is consuming {gb_str}. Shall I close {clean}?"
                                followup = f"close {clean}"
                            else:
                                msg = f"Memory usage is at {ram_pct:.0f}%, Master. Shall I list heavy apps?"
                                followup = "free ram"
                        elif kind == "cpu_high":
                            name, _ = _top_cpu_hog()
                            if name:
                                clean = name.replace(".exe", "")
                                msg = f"CPU load has stayed at {cpu_pct:.0f}%, Master. {name} is leading load. Shall I close {clean}?"
                                followup = f"close {clean}"
                            else:
                                msg = f"CPU load has stayed at {cpu_pct:.0f}%, Master. Shall I run diagnostics?"
                                followup = "free ram"
                        elif kind == "disk_low":
                            msg = f"Primary storage is running low ({disk_free_gb:.1f} GB free on {sys_drive[:2]}), Master. Shall I empty the Recycle Bin?"
                            followup = "empty recycle bin"
                        elif kind == "battery_low":
                            msg = f"Power is down to {batt.percent:.0f}% on battery, Master. Recommend connecting a charger."
                            followup = ""

                        if msg:
                            self._cooldowns[kind] = time.monotonic()
                            payload = {
                                "kind": kind,
                                "title": hit["title"],
                                "message": msg,
                                "followup_prompt": followup,
                            }
                            print(f"[GUARDIAN] Alert: {kind} — {msg}")
                            self.alert_detected.emit(payload)
            except Exception as exc:
                print(f"[GUARDIAN WARN] Tick skipped: {type(exc).__name__}: {exc}")
            self._stop_event.wait(self._poll_interval)
