"""JarvisCore v14.3 launcher — Startup Update Scanner, Timed Tasks, Lock-Screen Audio & 130+ Capabilities."""

from __future__ import annotations

import os
import sys
import threading
from datetime import datetime
from pathlib import Path

import psutil

PROJECT_ROOT = Path(__file__).resolve().parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from PySide6.QtCore import QObject, QRectF, QTimer, Qt, Signal
from PySide6.QtGui import QAction, QColor, QIcon, QPainter, QPen, QPixmap, QRadialGradient
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

from core.brain import (
    ActionPlan,
    _load_actions_module,
    classify_request,
    execute_confirmed_plan,
    execute_plan,
)
from core.clap_detector import ClapDetector
from core.guardian import SystemGuardian
from core.memory import get_memory
from core.net import check_online_async
from core.paths import load_api_key_from_env_file, save_api_key_to_env_file
from core.scheduler import get_scheduler
from core.screen_watcher import ScreenWatcher
from core.session import SessionMonitor
from core.updater import UpdateChecker
from core.voice import VoiceEngine, cleanup_temp_files
from core.wake_word import WakeWordListener, play_wake_chime
from ui.overlay import THEMES, ApiKeyDialog, HudState, JarvisOverlay

# Global hotkey to summon HUD & toggle push-to-talk
HOTKEY = "alt+j"


class _HotkeyBridge(QObject):
    triggered = Signal()


class _TimerBridge(QObject):
    fired = Signal(str, int)
    sched_notify = Signal(str, str, bool)


class _ExitBridge(QObject):
    fade_grey = Signal(str)
    ready = Signal()


class _ScreenBridge(QObject):
    """Thread-safe signal bridge to hide/restore HUD during Screen Vision capture."""

    hide_req = Signal(object)
    restore_req = Signal()


class _UiBridge(QObject):
    """Thread-safe signal bridge for live `update_ui` morphing commands."""

    command_req = Signal(str, str)


class _NetBridge(QObject):
    """Thread-safe signal bridge for periodic online/offline status updates."""

    status_changed = Signal(bool)


def _has_api_key() -> bool:
    return bool(load_api_key_from_env_file())


def _build_startup_greeting() -> str:
    """Build a crisp time-aware Jarvis greeting, noting high RAM (>85%) if detected."""
    hour = datetime.now().hour
    if 5 <= hour <= 11:
        greeting = "Good morning, Master. All systems are online and nominal."
    elif 12 <= hour <= 16:
        greeting = "Good afternoon, Master. JarvisCore is online and ready."
    else:
        greeting = "Good evening, Master. All systems are online. Awaiting your command."

    try:
        ram_pct = psutil.virtual_memory().percent
        if ram_pct > 85.0:
            greeting += f" Heads up, memory usage is currently at {int(round(ram_pct))} percent."
    except Exception:
        pass
    return greeting


def _build_tray_icon(hex_color: str = "#FFB800") -> QIcon:
    size = 64
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)

    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    accent = QColor(hex_color)
    cx = cy = size / 2.0

    painter.setBrush(QColor(8, 14, 24, 240))
    painter.setPen(QPen(accent, 3.0))
    painter.drawEllipse(QRectF(5, 5, size - 10, size - 10))

    grad = QRadialGradient(cx, cy, 18)
    grad.setColorAt(0.0, QColor(240, 253, 255, 255))
    grad.setColorAt(0.5, accent)
    grad.setColorAt(1.0, QColor(0, 0, 0, 0))
    painter.setBrush(grad)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.drawEllipse(QRectF(14, 14, size - 28, size - 28))

    painter.end()
    return QIcon(pixmap)


def _register_global_hotkey(hotkey: str, bridge: _HotkeyBridge) -> tuple[bool, str, object]:
    try:
        import keyboard  # type: ignore[import-not-found]

        handle = keyboard.add_hotkey(hotkey, bridge.triggered.emit)
        return True, hotkey.upper(), (keyboard, handle)
    except Exception as exc:
        return False, f"off ({exc})", None


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("JarvisCore")
    app.setQuitOnLastWindowClosed(False)

    memory = get_memory()
    voice_enabled = bool(memory.get_pref("voice_enabled", True))
    wake_pref = bool(memory.get_pref("wake_word_enabled", False))
    clap_pref = bool(memory.get_pref("clap_enabled", False))
    vision_pref = bool(memory.get_pref("auto_vision_enabled", False))
    try:
        clap_threshold = float(memory.get_pref("clap_threshold", 0.35))
    except (TypeError, ValueError):
        clap_threshold = 0.35
    speech_rate = int(memory.get_pref("speech_rate", 175))
    saved_theme = str(memory.get_pref("theme", "gold"))
    saved_spin = str(memory.get_pref("spin_speed", "1.0"))
    saved_orb_size = str(memory.get_pref("orb_size", "medium"))
    saved_shape = str(memory.get_pref("core_shape", "sphere"))
    saved_paused = bool(memory.get_pref("motion_paused", False))

    # First-run dark-themed API key prompt (prevents hidden-console crashes in .exe)
    if not _has_api_key():
        accent_hex = THEMES.get(saved_theme, ("", "#FFB800"))[1]
        dlg = ApiKeyDialog(accent_hex=accent_hex)
        if dlg.exec() == ApiKeyDialog.DialogCode.Accepted and dlg.api_key:
            save_api_key_to_env_file(dlg.api_key)

    voice = VoiceEngine(speech_rate=speech_rate, muted=not voice_enabled)
    wake = WakeWordListener(is_paused_fn=lambda: voice.is_speaking or voice.is_listening)
    clap = ClapDetector(
        threshold=clap_threshold,
        is_paused_fn=lambda: voice.is_speaking or voice.is_listening or voice.muted,
    )
    watcher = ScreenWatcher(
        is_paused_fn=lambda: (
            shutting_down["flag"]
            or voice.is_listening
            or voice.is_speaking
            or overlay._state in (HudState.THINKING, HudState.EXECUTING, HudState.SHUTTING_DOWN)
            or overlay._pending_plan is not None
            or bool(overlay._pending_followup_prompt)
        ),
        is_fullscreen_self_fn=lambda: not overlay._orb_mode and overlay.isVisible(),
    )
    guardian = SystemGuardian(
        is_paused_fn=lambda: (
            shutting_down["flag"]
            or voice.is_listening
            or voice.is_speaking
            or overlay._pending_plan is not None
            or bool(overlay._pending_followup_prompt)
        ),
    )
    session_mon = SessionMonitor(poll_interval=1.5)
    updater = UpdateChecker(github_repo=str(memory.get_pref("github_repo", "") or ""), startup_delay=4.5)
    actions_mod = _load_actions_module()
    last_prompt = {"value": ""}

    def classify(prompt: str) -> ActionPlan:
        last_prompt["value"] = prompt
        return classify_request(prompt, memory=memory)

    def execute(plan: ActionPlan) -> str:
        return execute_plan(
            plan,
            memory=memory,
            original_prompt=last_prompt["value"],
            allow_self_correction=True,
        )

    def confirm_execute(plan: ActionPlan) -> str:
        return execute_confirmed_plan(plan, memory=memory)

    overlay = JarvisOverlay(
        classify_fn=classify,
        execute_fn=execute,
        confirm_fn=confirm_execute,
        memory=memory,
        theme=saved_theme,
        voice_muted=voice.muted,
        wake_enabled=False,
        clap_enabled=False,
        brain_online=_has_api_key(),
        voice_label=voice.voice_label,
        start_fullscreen=True,
    )
    overlay.set_spin_speed(saved_spin)
    overlay.set_orb_size(saved_orb_size)
    overlay.set_core_shape(saved_shape)
    overlay.set_motion_paused(saved_paused)
    overlay.set_admin_status(actions_mod.is_admin())

    # Periodic non-blocking online/offline probe (updates HUD status cleanly)
    net_bridge = _NetBridge()
    net_bridge.status_changed.connect(overlay.set_online_status)
    net_timer = QTimer(overlay)
    net_timer.setInterval(8000)
    net_timer.timeout.connect(lambda: check_online_async(net_bridge.status_changed.emit))
    net_timer.start()
    check_online_async(net_bridge.status_changed.emit)

    # Thread-safe live UI morphing bridge (`update_ui`)
    ui_bridge = _UiBridge()
    ui_bridge.command_req.connect(overlay.apply_ui_command)
    actions_mod.register_ui_command_callback(lambda c, v: ui_bridge.command_req.emit(c, v))

    # Thread-safe Screen Vision HUD hide/restore bridge
    screen_bridge = _ScreenBridge()
    screen_vis_state = {"was_visible": False, "was_orb": False}

    def _on_screen_hide(ev: threading.Event) -> None:
        if overlay._orb_mode and overlay.orb.isVisible():
            screen_vis_state["was_visible"] = True
            screen_vis_state["was_orb"] = True
            overlay.orb.hide()
        elif overlay.isVisible():
            screen_vis_state["was_visible"] = True
            screen_vis_state["was_orb"] = False
            overlay.hide()
        else:
            screen_vis_state["was_visible"] = False
        QApplication.processEvents()
        ev.set()

    def _on_screen_restore() -> None:
        if not screen_vis_state["was_visible"]:
            return
        if screen_vis_state["was_orb"]:
            overlay.orb.show()
            overlay.orb.raise_()
        else:
            overlay.showFullScreen()
            overlay.raise_()
            overlay.activateWindow()
        screen_vis_state["was_visible"] = False

    screen_bridge.hide_req.connect(_on_screen_hide)
    screen_bridge.restore_req.connect(_on_screen_restore)

    def _hide_for_vision() -> bool:
        ev = threading.Event()
        screen_bridge.hide_req.emit(ev)
        return ev.wait(timeout=0.5)

    actions_mod.register_screen_visibility_callbacks(_hide_for_vision, screen_bridge.restore_req.emit)

    # Wire VoiceEngine <-> HUD (with real-time [PERF] tracking)
    perf_state = {"stt_s": 0.0}

    def _on_early_speak(txt: str, brain_s: float) -> None:
        stt_s = perf_state["stt_s"]
        perf_state["stt_s"] = 0.0
        voice.speak(txt, interrupt=True, stt_s=stt_s, brain_s=brain_s)

    def _on_command_finished(txt: str, is_verbatim: bool) -> None:
        stt_s = perf_state["stt_s"]
        perf_state["stt_s"] = 0.0
        brain_s = float(getattr(overlay, "_last_brain_s", 0.0) or 0.0)
        voice.speak(txt, interrupt=True, verbatim=is_verbatim, stt_s=stt_s, brain_s=brain_s)

    overlay.voice_toggle_requested.connect(voice.toggle_listening)
    overlay.early_speak_requested.connect(_on_early_speak)
    overlay.command_finished.connect(_on_command_finished)
    overlay.stop_speaking_requested.connect(voice.cancel_speech)

    # Wire WakeWordListener <-> HUD
    def _on_wake_toggle() -> None:
        active = wake.toggle()
        overlay.set_wake_enabled(active)
        memory.set_pref("wake_word_enabled", active)
        overlay.status_banner.setText(
            "Wake word ON — say 'Hey Jarvis', Master." if active else "Wake word listener OFF."
        )

    def _on_wake_detected() -> None:
        if shutting_down["flag"]:
            return
        actions_mod.remember_last_window()
        overlay.expand_and_focus()
        overlay.set_state(HudState.LISTENING, "Yes, Master? Listening…")
        voice.start_listening()

    overlay.wake_toggle_requested.connect(_on_wake_toggle)
    wake.status_changed.connect(overlay.set_wake_enabled)
    wake.wake_detected.connect(_on_wake_detected)
    wake.wake_error.connect(lambda msg: overlay.show_warning(msg))

    # Wire Double-Clap Detector <-> HUD
    def _on_clap_toggle() -> None:
        active = clap.toggle()
        overlay.set_clap_enabled(active)
        memory.set_pref("clap_enabled", active)
        overlay.status_banner.setText(
            f"Double-clap ON (threshold {clap.threshold:.2f}) — clap twice, Master."
            if active else "Double-clap detector OFF."
        )

    def _on_clap_detected() -> None:
        if shutting_down["flag"]:
            return
        actions_mod.remember_last_window()
        play_wake_chime()
        if overlay._orb_mode:
            overlay.pulse_orb_wake()
        else:
            overlay.expand_and_focus()
            overlay.set_state(HudState.LISTENING, "Double-clap heard, Master. Listening…")
        voice.start_listening()

    overlay.clap_toggle_requested.connect(_on_clap_toggle)
    clap.status_changed.connect(overlay.set_clap_enabled)
    clap.clap_detected.connect(_on_clap_detected)
    clap.clap_error.connect(lambda msg: overlay.show_warning(msg))

    # Wire Proactive Auto Screen Watcher <-> HUD (Yes/No alert prompts)
    def _on_vision_toggle() -> None:
        active = watcher.toggle()
        overlay.set_vision_enabled(active)
        memory.set_pref("auto_vision_enabled", active)
        overlay.status_banner.setText(
            "Auto Screen Vision ON — I'll alert you if I spot errors or issues, Master."
            if active else "Auto Screen Vision OFF."
        )

    def _on_screen_insight(insight: object) -> None:
        if shutting_down["flag"] or not isinstance(insight, dict):
            return
        cat = str(insight.get("category") or "alert").upper()
        title = f"AUTO VISION // {cat}"
        msg = str(insight.get("message") or "").strip()
        q = str(insight.get("suggested_question") or "Shall I inspect this closer, Master?").strip()
        followup = str(insight.get("followup_prompt") or "analyze the error on my screen and help fix it").strip()
        full_text = f"{insight.get('title', 'Screen Alert')}\n\n{msg}\n\n{q}"
        overlay.prompt_yes_no(title, full_text, plan=None, followup_prompt=followup, speak=False)
        if cat in ("ERROR", "WARNING", "PERMISSION"):
            voice.speak(f"{msg} {q}", interrupt=False, allow_interrupt_reading=False)

    overlay.vision_toggle_requested.connect(_on_vision_toggle)
    watcher.status_changed.connect(overlay.set_vision_enabled)
    watcher.insight_detected.connect(_on_screen_insight)
    watcher.watcher_error.connect(lambda msg: overlay.show_warning(msg))

    # Wire Proactive System Health Guardian (0% CPU vitals monitor -> Yes/No offers)
    def _on_guardian_alert(payload: object) -> None:
        if shutting_down["flag"] or not isinstance(payload, dict):
            return
        title = str(payload.get("title") or "GUARDIAN // ALERT")
        msg = str(payload.get("message") or "").strip()
        followup = str(payload.get("followup_prompt") or "").strip()
        if not msg:
            return
        if followup:
            overlay.prompt_yes_no(title, msg, plan=None, followup_prompt=followup, speak=False)
        else:
            overlay.result_ready.emit(title, msg, None)
        voice.speak(msg, interrupt=False, allow_interrupt_reading=False)

    guardian.alert_detected.connect(_on_guardian_alert)

    # Wire Windows Lock-Screen hands-free audio mode
    def _on_lock_changed(locked: bool) -> None:
        if shutting_down["flag"]:
            return
        overlay.set_locked_mode(locked)
        if not locked and session_mon.last_lock_duration >= 10.0 and not voice.muted:
            voice.speak("Welcome back, Master.", interrupt=False, allow_interrupt_reading=False)

    session_mon.lock_state_changed.connect(_on_lock_changed)

    # Wire non-blocking startup Update Checker -> MasterResultPanel + TTS
    def _on_updates_found(info: object) -> None:
        if shutting_down["flag"] or not isinstance(info, dict):
            return
        report = str(info.get("report") or "").strip()
        if not report:
            return
        app_u = info.get("app_update")
        pkg_u = info.get("pkg_updates") or []
        overlay.result_ready.emit("UPDATES // AVAILABLE", report, None)
        if not voice.muted and info.get("has_updates"):
            if app_u:
                msg = f"Update available, Master. JarvisCore {app_u['latest']} has been released. Details are in the Master Result Panel."
            else:
                msg = f"I found {len(pkg_u)} dependency update(s), Master. The upgrade command is ready in the Master Result Panel."
            voice.speak(msg, interrupt=False, allow_interrupt_reading=False)

    updater.updates_found.connect(_on_updates_found)

    def _on_mute_toggle() -> None:
        muted = voice.toggle_mute()
        memory.set_pref("voice_enabled", not muted)
        overlay.set_voice_muted(muted)
        toggle_voice_action.setChecked(not muted)
        overlay.status_banner.setText("Voice output muted." if muted else "Voice output enabled.")

    overlay.mute_toggle_requested.connect(_on_mute_toggle)
    voice.listening_started.connect(
        lambda: overlay.set_state(HudState.LISTENING, "Listening… speak now.")
    )
    def _on_transcript(text: str) -> None:
        perf_state["stt_s"] = voice.last_stt_s
        overlay.submit_prompt(text)

    voice.transcript_ready.connect(_on_transcript)
    voice.speaking_started.connect(
        lambda: overlay.set_state(HudState.SPEAKING) if not shutting_down["flag"] else None
    )
    voice.speaking_finished.connect(
        lambda: overlay.set_state(HudState.IDLE) if not shutting_down["flag"] else None
    )
    voice.voice_error.connect(lambda msg: overlay.show_warning(msg))

    # System Tray Icon & Menu
    tray = QSystemTrayIcon(
        _build_tray_icon(overlay._accent.name()),
        app,
    )
    tray.setToolTip("JarvisCore v14.3" + (" [ADMIN]" if actions_mod.is_admin() else ""))
    overlay.theme_changed.connect(lambda hx: tray.setIcon(_build_tray_icon(hx)))

    # Background timer bridge
    timer_bridge = _TimerBridge()

    def _on_timer_fired(label: str, _secs: int) -> None:
        msg = f"Timer finished: {label}"
        overlay.result_ready.emit("TIMER", msg, None)
        if not voice.is_reading:
            overlay.set_state(HudState.SPEAKING, msg)
        if QSystemTrayIcon.isSystemTrayAvailable():
            tray.showMessage("JarvisCore Timer", label, QSystemTrayIcon.MessageIcon.Information, 4000)
        voice.speak(msg, interrupt=False, allow_interrupt_reading=False)

    timer_bridge.fired.connect(_on_timer_fired)
    actions_mod.register_timer_callback(lambda lbl, secs: timer_bridge.fired.emit(lbl, secs))

    # Wire v14.2 Timed & Duration Task Scheduler -> MasterResultPanel + TTS
    scheduler = get_scheduler()

    def _run_scheduled_cmd(cmd_text: str) -> str:
        plan = classify_request(cmd_text, memory=memory)
        if plan.intent_type.value == "confirmation_needed":
            return f"Deferred (requires confirmation): {plan.reply}"
        return execute_plan(plan, memory=memory, original_prompt=cmd_text, allow_self_correction=False)

    def _on_sched_notify(title: str, msg: str, speak_flag: bool) -> None:
        overlay.result_ready.emit(title, msg, None)
        if speak_flag and not voice.muted and not shutting_down["flag"]:
            short_spoken = msg.split("\n", 1)[0][:180]
            voice.speak(short_spoken, interrupt=False, allow_interrupt_reading=False)

    timer_bridge.sched_notify.connect(_on_sched_notify)
    scheduler.register_callbacks(
        execute_cb=_run_scheduled_cmd,
        notify_cb=lambda t, m, s: timer_bridge.sched_notify.emit(t, m, s),
    )

    # Graceful Self-Shutdown Sequence
    shutting_down = {"flag": False}
    exit_bridge = _ExitBridge()

    def _finalize_exit() -> None:
        if hotkey_ref is not None:
            kb_mod, kb_handle = hotkey_ref
            try:
                kb_mod.remove_hotkey(kb_handle)
            except Exception:
                pass
        wake.shutdown()
        clap.shutdown()
        watcher.shutdown()
        guardian.shutdown()
        session_mon.shutdown()
        scheduler.cancel_all()
        net_timer.stop()
        actions_mod.cancel_all_timers()
        voice.shutdown()
        cleanup_temp_files()
        tray.hide()
        overlay.close()
        memory.close()
        app.quit()

    def _begin_grey_fade(farewell: str) -> None:
        overlay.begin_shutdown_sequence(farewell)
        QTimer.singleShot(650, _finalize_exit)

    exit_bridge.fade_grey.connect(_begin_grey_fade)
    exit_bridge.ready.connect(_finalize_exit)

    def _graceful_shutdown(farewell: str = "Powering down, Master. Until next time.") -> None:
        if shutting_down["flag"]:
            return
        shutting_down["flag"] = True
        wake.stop()
        clap.stop()
        watcher.stop()
        guardian.stop()

        if not voice.muted and voice.tts_available:
            # Stay in active accent color while speaking the FULL farewell sentence;
            # only fade to grey AFTER speech completely finishes.
            overlay.set_state(HudState.SPEAKING, farewell)
            voice.speak(farewell, interrupt=True)

            def _wait_then_fade() -> None:
                voice.wait_until_idle(timeout=12.0)
                exit_bridge.fade_grey.emit(farewell)

            threading.Thread(target=_wait_then_fade, daemon=True, name="jarvis-exit").start()
        else:
            _begin_grey_fade(farewell)

    overlay.shutdown_requested.connect(_graceful_shutdown)

    # Tray menu
    menu = QMenu()

    def _toggle_visibility() -> None:
        if overlay.isVisible() and not overlay.isMinimized():
            overlay.hide()
        else:
            overlay.expand_and_focus()

    show_hide_action = QAction("Show / Hide Deck", menu)
    show_hide_action.triggered.connect(_toggle_visibility)
    menu.addAction(show_hide_action)

    orb_action = QAction("Toggle Orb Mode (F11)", menu)
    orb_action.triggered.connect(overlay.toggle_orb_mode)
    menu.addAction(orb_action)

    theme_menu = QMenu("Switch Theme", menu)
    for key, (label, hex_color) in THEMES.items():
        act = QAction(label, theme_menu)
        act.triggered.connect(
            lambda _c=False, k=key, h=hex_color: (
                overlay.set_theme(k),
                tray.setIcon(_build_tray_icon(h)),
            )
        )
        theme_menu.addAction(act)
    menu.addMenu(theme_menu)

    toggle_voice_action = QAction("Voice Enabled", menu)
    toggle_voice_action.setCheckable(True)
    toggle_voice_action.setChecked(not voice.muted)
    toggle_voice_action.triggered.connect(_on_mute_toggle)
    menu.addAction(toggle_voice_action)

    menu.addSeparator()

    quit_action = QAction("Power Down JarvisCore", menu)
    quit_action.triggered.connect(lambda: _graceful_shutdown())
    menu.addAction(quit_action)

    tray.setContextMenu(menu)
    tray.activated.connect(
        lambda reason: _toggle_visibility()
        if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick)
        else None
    )
    if QSystemTrayIcon.isSystemTrayAvailable():
        tray.show()

    # Global Hotkey (snapshots Chrome/game HWND BEFORE focusing deck)
    hotkey_bridge = _HotkeyBridge()

    def _on_hotkey() -> None:
        actions_mod.remember_last_window()
        overlay.expand_and_focus()
        voice.toggle_listening()

    hotkey_bridge.triggered.connect(_on_hotkey)
    hk_ok, hk_label, hotkey_ref = _register_global_hotkey(HOTKEY, hotkey_bridge)

    # Restore wake-word / double-clap listeners only if explicitly enabled & mic backend available
    if wake_pref and wake.available:
        wake.start()
    if clap_pref and clap.available:
        clap.start()
    if vision_pref and watcher.available and _has_api_key():
        watcher.start()
    guardian.start()
    session_mon.start()
    updater.start_background_check(force_notify=False)

    gemini_status = "Gemini OK" if _has_api_key() else "Gemini OFF (local 0-T ready)"
    startup_msg = f"{gemini_status}  |  {voice.status_summary}  |  SQLite OK  |  Hotkey {hk_label if hk_ok else 'off'}"

    if not _has_api_key():
        overlay.show_warning(f"GEMINI_API_KEY missing — 0-token local commands ready. ({startup_msg})")
    else:
        overlay.set_state(HudState.IDLE, startup_msg)

    # One-shot online startup greeting after boot sequence (respects mute preference)
    greeting_sent = {"flag": False}

    def _speak_startup_greeting() -> None:
        if greeting_sent["flag"] or shutting_down["flag"]:
            return
        greeting_sent["flag"] = True
        greeting = _build_startup_greeting()
        overlay.status_banner.setText(greeting)
        if not voice.muted and voice.tts_available:
            voice.speak(greeting, interrupt=False, allow_interrupt_reading=False)

    QTimer.singleShot(900, _speak_startup_greeting)

    overlay.showFullScreen()
    overlay.input_box.setFocus()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
