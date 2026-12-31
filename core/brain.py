"""JarvisCore v10.0 Reasoning, Instant Math, Full PC File Access & 0-Token Brain.

Features:
- Strictly addresses the user as "Master"
- Instant 0-token local router (<10ms) for math, close/kill app, press/hold key,
  volume, mute, play/pause, stop reading, clipboard/inline verbatim reading,
  self-shutdown (`shutdown_jarvis`), and saved SQLite aliases
- Safe `ast`-based math tool (`calculate`) + full PC file tools (`find_files`,
  `read_file`, `file_operation`, `list_drives_and_folders`, `open_file`)
- Machine-readable `TOOL_MANIFEST` loaded directly from `os/actions.py` (40 tools)
- Lean 6-turn context window + facts + aliases + clipboard preview + live snapshot
- Deterministic safety gate + 1-shot self-correction loop
"""

from __future__ import annotations

import importlib.util
import json
import mimetypes
import os
import re
import sys
import threading
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Any

import psutil
from google import genai
from google.genai import types
from pydantic import BaseModel, Field

from core.memory import JarvisMemory, get_memory
from core.net import is_online
from core.paths import get_resource_path, load_api_key_from_env_file
from core.session import is_session_locked

OFFLINE_NOTICE = (
    "I am currently offline, Master. Local systems are fully operational, "
    "but I cannot search the internet or access cloud services right now."
)

DEFAULT_MODEL = "gemini-3.5-flash-lite"

_CONFIRM_PHRASES = frozenset({
    "yes", "yeah", "yep", "yup", "y", "ok", "okay", "sure", "allow", "approve",
    "accept", "grant", "permit", "confirm", "confirmed", "do it", "go ahead",
    "proceed", "ok do it", "yes please", "yes do it", "sure do it",
})
_ALWAYS_ALLOW_PHRASES = frozenset({
    "always", "always allow", "allow always", "yes always", "allow for session",
    "trust for session", "always for session",
})
_CANCEL_PHRASES = frozenset({
    "no", "nope", "n", "deny", "reject", "decline", "cancel", "abort", "stop",
    "never mind", "nevermind", "don't", "dont", "skip", "no thanks", "no thank you",
})

# Non-catastrophic intents eligible for optional "Always (Session)" approval.
# Catastrophic actions (shutdown_pc, restart, sign_out, file delete, registry) ALWAYS ask!
_SESSION_APPROVABLE_INTENTS = frozenset({
    "winget_app", "manage_service", "manage_startup_app", "scheduled_task", "close_app",
})
_SESSION_APPROVED: set[str] = set()


def approve_for_session(intent_key: str) -> bool:
    """Remember a session-scoped approval for a safe repeatable intent (never permanent!)."""
    key = str(intent_key or "").strip().lower()
    base = key.split(":", 1)[0]
    if base in _SESSION_APPROVABLE_INTENTS:
        _SESSION_APPROVED.add(key)
        return True
    return False


def is_session_approved(intent_key: str) -> bool:
    return str(intent_key or "").strip().lower() in _SESSION_APPROVED


def clear_session_approvals() -> None:
    _SESSION_APPROVED.clear()


def can_always_allow(plan: "ActionPlan") -> bool:
    if not plan.actions:
        return False
    return all(a.intent in _SESSION_APPROVABLE_INTENTS for a in plan.actions)


def permission_key_for_plan(plan: "ActionPlan") -> str:
    if not plan.actions:
        return ""
    step = plan.actions[0]
    sub = step.targets[0].strip().lower() if step.targets else ""
    return f"{step.intent}:{sub}" if sub else step.intent


def build_elevation_plan(reason: str = "Administrator rights are required for that action.") -> "ActionPlan":
    return ActionPlan(
        thought="Action requires Windows Administrator elevation; prompting Master via Yes/No.",
        intent_type=IntentType.CONFIRMATION_NEEDED,
        category=ActionCategory.OS_CONTROL,
        actions=[ActionStep(intent="relaunch_as_admin", targets=[])],
        reply=f"{reason} Relaunch JarvisCore as Administrator now, Master?",
        transcript="elevation_prompt",
        confidence=1.0,
        route_mode="LOCAL 0-T",
    )

_DESTRUCTIVE_INTENTS = frozenset({"shutdown_pc", "restart_pc", "sign_out"})
_CONFIRM_POWER_ACTIONS = frozenset({"restart", "restart_pc", "reboot", "shutdown_pc", "shutdown", "sign_out", "log_off", "logoff"})

# Actions that Windows blocks on the Lock Screen (Winlogon Secure Desktop)
# plus sensitive system-modifying actions kept locked for security.
_LOCK_BLOCKED_INTENTS = frozenset({
    "analyze_screen", "take_screenshot", "mouse_action", "click_ui_element",
    "list_ui_elements", "manage_window", "press_key", "hold_key", "release_key",
    "press_sequence", "press_hotkey", "type_text", "focus_window", "open_app",
    "navigate_in_current_tab", "search_youtube", "play_youtube", "browser_action",
})
_LOCK_SENSITIVE_INTENTS = frozenset({
    "power_action", "file_operation", "winget_app", "manage_service",
    "manage_startup_app", "scheduled_task", "run_windows_command",
    "close_app", "relaunch_as_admin",
})


def _apply_lock_gate(plan: "ActionPlan") -> "ActionPlan":
    """When Windows is locked, allow audio/info/timers/notes/math but block UI & destructive ops."""
    if not is_session_locked() or not plan.actions:
        return plan
    for step in plan.actions:
        if step.intent in _LOCK_BLOCKED_INTENTS:
            return ActionPlan(
                thought="Windows is on the Lock Screen (Secure Desktop); UI/screen action deferred.",
                intent_type=IntentType.QUESTION,
                category=ActionCategory.GENERAL,
                actions=[],
                reply="Your PC is currently locked, Master. I can handle voice answers, audio, timers, math, notes, and system status right now — please unlock Windows for screen, window, or app control.",
                transcript=plan.transcript,
                confidence=1.0,
                route_mode="LOCKED",
            )
        if step.intent in _LOCK_SENSITIVE_INTENTS:
            return ActionPlan(
                thought="Blocked sensitive system-modifying action while Windows is locked.",
                intent_type=IntentType.QUESTION,
                category=ActionCategory.GENERAL,
                actions=[],
                reply="Security protocol active while locked, Master. Please unlock Windows before running system, file, or power changes.",
                transcript=plan.transcript,
                confidence=1.0,
                route_mode="LOCKED",
            )
    return plan


class ActionCategory(str, Enum):
    OS_CONTROL = "OS Control"
    CHANNEL_HELP = "Channel Help"
    MEDIA_CONTROL = "Media Control"
    GENERAL = "General"


class IntentType(str, Enum):
    COMMAND = "command"
    MULTI_STEP = "multi_step"
    QUESTION = "question"
    CLARIFICATION = "clarification"
    CONFIRMATION_NEEDED = "confirmation_needed"


class ActionStep(BaseModel):
    intent: str = Field(description="Exact tool name from TOOL_MANIFEST.")
    targets: list[str] = Field(
        default_factory=list,
        description="Ordered argument strings matching the tool's manifest spec.",
    )


class ActionPlan(BaseModel):
    thought: str = Field(
        default="",
        description="Brief internal reasoning (1-2 sentences) noting interpretation, memory context, and chosen tool(s).",
    )
    intent_type: IntentType = Field(
        description="One of: command, multi_step, question, clarification, confirmation_needed."
    )
    category: ActionCategory = Field(
        default=ActionCategory.OS_CONTROL,
        description="Top-level domain category.",
    )
    actions: list[ActionStep] = Field(
        default_factory=list,
        description="Ordered list of validated tool calls. Empty for question/clarification.",
    )
    reply: str = Field(
        description="Sharp, calm, concise Jarvis-style response (or FULL verbatim text when read_verbatim=True)."
    )
    follow_up: str = Field(default="", description="Optional brief proactive suggestion.")
    transcript: str = Field(default="", description="Transcribed voice input or echoed text prompt.")
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    route_mode: str = Field(default="GEMINI", description="'LOCAL 0-T' or 'GEMINI'.")
    read_verbatim: bool = Field(
        default=False,
        description="True when the user wants a full paragraph/clipboard read aloud word-for-word.",
    )

    @property
    def intent(self) -> str:
        if self.intent_type == IntentType.MULTI_STEP or len(self.actions) > 1:
            return "run_macro"
        if len(self.actions) == 1:
            return self.actions[0].intent
        return "speak_only"

    @property
    def targets(self) -> list[str]:
        return self.actions[0].targets if len(self.actions) == 1 else []

    @property
    def response_text(self) -> str:
        return self.reply

    @property
    def summary(self) -> str:
        return self.reply


def is_confirm_phrase(text: str) -> bool:
    return text.strip().lower().rstrip(".!?") in _CONFIRM_PHRASES


def is_always_allow_phrase(text: str) -> bool:
    return text.strip().lower().rstrip(".!?") in _ALWAYS_ALLOW_PHRASES


def is_cancel_phrase(text: str) -> bool:
    return text.strip().lower().rstrip(".!?") in _CANCEL_PHRASES


_ACTIONS_MODULE: Any | None = None


def _load_actions_module() -> Any:
    global _ACTIONS_MODULE
    if _ACTIONS_MODULE is not None:
        return _ACTIONS_MODULE

    actions_path = get_resource_path(Path("os") / "actions.py")
    spec = importlib.util.spec_from_file_location("jarvis_os_actions", actions_path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Could not load actions module from {actions_path}")

    module = importlib.util.module_from_spec(spec)
    sys.modules["jarvis_os_actions"] = module
    spec.loader.exec_module(module)
    _ACTIONS_MODULE = module
    return module


def get_tool_manifest() -> list[dict[str, Any]]:
    try:
        manifest = getattr(_load_actions_module(), "TOOL_MANIFEST", None)
        if isinstance(manifest, list):
            return manifest
    except Exception:
        pass
    return []


def _build_system_instruction() -> str:
    manifest_json = json.dumps(get_tool_manifest(), indent=2)
    return f"""You are J.A.R.V.I.S. (JarvisCore v14.0) — a calm, sharp, slightly witty British-butler-meets-AI collaborator running on Windows 10 with 125+ real capabilities.

Persona & tone:
- Always address the user as 'Master'. Never use any other name.
- Calm, crisp, subtly witty, confident (e.g., "Certainly, Master. Displayed in your Master Result Panel.", "I've formatted the full brief into the panel, Master.").
- Keep spoken replies concise (1–2 sentences) while putting FULL, richly formatted details inside the Master Result Panel.

Available tools (Dedicated tools first, `toolbox` for 63 built-in offline utilities, `run_windows_command` fallback for anything else):
{manifest_json}

Master Agent Rules:
1. Master Result Panel Mastery: ALWAYS use `show_in_panel(title, markdown_content)` whenever Master asks you to write, explain, compare, summarize, draft, format, code, list, or show ANY detailed info! Format content cleanly with Markdown (`# Heading`, `## Section`, `**bold**`, `*italic*`, bullet lists, numbered lists, `` `inline code` ``, fenced code blocks, and tables). Never dump walls of unformatted text or fail to populate the panel.
2. Working Memory (Zero Amnesia): ALWAYS read `[IMMEDIATE PREVIOUS TURN — CARRY THIS IN MIND]` and `[RECENT CONVERSATION HISTORY]` before answering. Resolve pronouns ("it", "that", "those", "the topic you searched", "another one", "repeat", "expand on that") accurately from prior turns.
3. Writing, Reading & Formatting Skills: Use `toolbox("format_text", text, style)` (17 styles: markdown, report, email, letter, bullets, numbered, checklist, table, json_pretty, code_block, clean, title, upper, lower, sentence_case, strip_markdown, summary_bullets), `toolbox("analyze_text", text)`, `toolbox("write_document", title, content, ext, folder)`, and `read_file` (up to 30,000 chars).
4. Search-to-Summary Pipeline: Whenever Master asks to analyze, explain, or summarize the topic you just searched, call `summarize_last_search(instruction)` — never refuse or guess.
5. Single-Tab Browser Awareness: Default to `navigate_in_current_tab`, `play_youtube`, and `search_youtube` so Chrome/YouTube reuses the SAME active tab unless Master explicitly says "in a new tab".
6. Math, Science & Toolbox: Use `calculate(expression)` for arithmetic/algebra/trig/logs/fractions; use `toolbox` for units, hashes, JSON, Base64, passwords, UUIDs, notes, to-dos, world clock, stats, primes, EMI/interest, GPU/battery/specs, DNS flush, temp cleanup, large files, and open windows.
7. Screen Vision: Use `analyze_screen(question)` for anything visible on screen.
8. Live UI Control: Use `update_ui(command, value)` for shapes (`sphere`/`cube`/`pyramid`/`diamond`/`hexagon`/`circle`/`star`), freeze/resume, themes/custom hex, modes, speed, orb size, wake/clap/vision toggles, or panel navigation (`show_result`/`hide_result`/`prev_result`/`next_result`/`clear_results`).
9. Smart Safety Boundaries: Execute everyday actions immediately. ONLY return `confirmation_needed` for destructive actions (deleting files, shutting down/restarting the PC itself, registry edits, stopping services, uninstalling apps, removing startup/scheduled tasks, `alt+f4`, `ctrl+alt+del`, closing 2+ apps).
10. Self-Shutdown: "shut yourself down" / "go offline" / "power down" / "exit Jarvis" -> ALWAYS `shutdown_jarvis()`.
"""


def _create_client(api_key: str | None = None) -> genai.Client:
    resolved_key = api_key or load_api_key_from_env_file()
    if not resolved_key:
        raise ValueError(
            "Missing Gemini API key. Set GEMINI_API_KEY (or save it via the startup prompt)."
        )
    return genai.Client(api_key=resolved_key)


def _get_live_snapshot() -> str:
    now = datetime.now().strftime("%Y-%m-%d %H:%M (%A)")
    try:
        cpu = round(psutil.cpu_percent(interval=None), 1)
        mem = psutil.virtual_memory()
        drive = os.environ.get("SystemDrive", "C:") + "\\"
        disk_free = round(psutil.disk_usage(drive).free / (1024 ** 3), 1)
        return (
            f"Local time: {now} | CPU: {cpu}% | "
            f"RAM: {mem.percent:.1f}% ({mem.used/(1024**3):.1f}/{mem.total/(1024**3):.1f} GB) | "
            f"Disk {drive[:2]} free: {disk_free} GB"
        )
    except Exception:
        return f"Local time: {now}"


_CONVO_LOCK = threading.Lock()
_CONVO_BUFFER: list[dict[str, Any]] = []
_CONVO_HYDRATED = False
_CONVO_MAX_TURNS = 30


def _hydrate_convo_buffer(memory: JarvisMemory) -> None:
    global _CONVO_HYDRATED
    with _CONVO_LOCK:
        if _CONVO_HYDRATED:
            return
        _CONVO_HYDRATED = True
        try:
            rows = memory.get_context_history(limit=_CONVO_MAX_TURNS)
            for row in rows:
                u = str(row.get("user_input") or "").strip()
                r = str(row.get("result") or "").strip()
                acts = ""
                try:
                    parsed = json.loads(str(row.get("intent_json") or "{}"))
                    raw_acts = parsed.get("actions") or []
                    if isinstance(raw_acts, list) and raw_acts:
                        names = [
                            f"{a.get('intent')}({', '.join(map(str, a.get('targets') or []))})"
                            for a in raw_acts
                            if isinstance(a, dict) and a.get("intent")
                        ]
                        if names:
                            acts = "; ".join(names)
                except Exception:
                    pass
                if u:
                    _CONVO_BUFFER.append({"user": u, "reply": r, "actions": acts})
        except Exception:
            pass


def record_conversation_turn(user_text: str, jarvis_reply: str, *, actions: str = "") -> None:
    """Append a turn to Jarvis's live RAM working memory (carries full text)."""
    u = str(user_text or "").strip()
    r = str(jarvis_reply or "").strip()
    if not u:
        return
    with _CONVO_LOCK:
        _CONVO_BUFFER.append({"user": u, "reply": r, "actions": str(actions or "")})
        if len(_CONVO_BUFFER) > _CONVO_MAX_TURNS:
            del _CONVO_BUFFER[:-_CONVO_MAX_TURNS]


def get_conversation_turns(limit: int = 18, *, memory: JarvisMemory | None = None) -> list[dict[str, Any]]:
    if memory is not None:
        _hydrate_convo_buffer(memory)
    with _CONVO_LOCK:
        return list(_CONVO_BUFFER[-max(1, int(limit)):])


def clear_conversation_memory(memory: JarvisMemory | None = None) -> int:
    global _CONVO_HYDRATED
    with _CONVO_LOCK:
        _CONVO_BUFFER.clear()
        _CONVO_HYDRATED = True
    if memory is not None:
        return memory.clear_commands()
    return 0


def _build_context_block(
    memory: JarvisMemory,
    history_limit: int = 18,
    prompt: str | None = None,
) -> str:
    sections: list[str] = [f"[LIVE SYSTEM SNAPSHOT]\n{_get_live_snapshot()}"]

    if prompt:
        low_p = prompt.lower()
        if any(k in low_p for k in ("clipboard", "what i copied", "what i just copied", "fix my copy")):
            try:
                clip = str(_load_actions_module().read_clipboard())
                if clip and not clip.startswith("Error:"):
                    clipped = clip[:1500] + ("..." if len(clip) > 1500 else "")
                    sections.append(f"[CLIPBOARD PREVIEW]\n{clipped}")
            except Exception:
                pass

    facts = memory.get_all_facts()
    if facts:
        sections.append("[USER FACTS]\n" + "\n".join(f"- {k}: {v}" for k, v in facts.items()))

    aliases = memory.list_aliases()
    if aliases:
        alias_lines = [
            f"- '{trig}': {data.get('summary') or str(len(data.get('actions') or [])) + ' steps'}"
            for trig, data in aliases.items()
        ]
        sections.append("[SAVED ALIASES]\n" + "\n".join(alias_lines))

    # Inject persistent last web search context so pronoun follow-ups resolve reliably
    try:
        ls = _load_actions_module().get_last_search_context()
        if ls.get("query"):
            ls_lines = [f"Query: {ls['query']}"]
            for item in (ls.get("results") or [])[:3]:
                ls_lines.append(f"- {item.get('title', '')}: {item.get('snippet', '')[:120]} ({item.get('url', '')})")
            sections.append("[LAST WEB SEARCH CONTEXT]\n" + "\n".join(ls_lines))
    except Exception:
        pass

    turns = get_conversation_turns(limit=history_limit, memory=memory)
    if turns:
        turn_lines = []
        for t in turns:
            u = str(t.get("user") or "").strip()
            r = str(t.get("reply") or "").strip()
            if len(r) > 600:
                r = r[:597] + "..."
            acts = f" [actions: {t['actions']}]" if t.get("actions") else ""
            turn_lines.append(f"- Master: {u}{acts} -> Jarvis: {r}")
        sections.append("[RECENT CONVERSATION HISTORY]\n" + "\n".join(turn_lines))

        # Highlight the IMMEDIATE PREVIOUS TURN untruncated so Gemini never forgets!
        last = turns[-1]
        last_u = str(last.get("user") or "").strip()
        last_r = str(last.get("reply") or "").strip()
        if len(last_r) > 1200:
            last_r = last_r[:1197] + "..."
        sections.append(
            "[IMMEDIATE PREVIOUS TURN — CARRY THIS IN MIND]\n"
            f"Master just said: {last_u}\n"
            f"Jarvis just replied: {last_r}"
        )

    return "\n\n".join(sections)


def _apply_safety_gate(plan: ActionPlan) -> ActionPlan:
    """Deterministic safety net ensuring destructive actions always confirm first."""
    if plan.intent_type == IntentType.CONFIRMATION_NEEDED or not plan.actions:
        return plan

    destructive_hits = [a.intent for a in plan.actions if a.intent in _DESTRUCTIVE_INTENTS]
    if destructive_hits:
        label = destructive_hits[0].replace("_", " ")
        return plan.model_copy(
            update={
                "intent_type": IntentType.CONFIRMATION_NEEDED,
                "reply": f"Confirm: {label}, Master?",
                "thought": (plan.thought + " Safety gate paused execution pending confirmation.").strip(),
            }
        )

    for step in plan.actions:
        if step.intent == "power_action" and step.targets:
            pact = step.targets[0].strip().lower().replace(" ", "_").replace("-", "_")
            if pact in _CONFIRM_POWER_ACTIONS:
                label = pact.replace("_", " ")
                return plan.model_copy(
                    update={
                        "intent_type": IntentType.CONFIRMATION_NEEDED,
                        "reply": f"Confirm: {label} your Windows PC, Master?",
                        "thought": (plan.thought + f" Safety gate paused power action ({pact}).").strip(),
                    }
                )
        if step.intent == "winget_app" and step.targets and step.targets[0].strip().lower() == "uninstall":
            if is_session_approved("winget_app:uninstall"):
                continue
            app_lbl = step.targets[1] if len(step.targets) >= 2 else "app"
            return plan.model_copy(
                update={
                    "intent_type": IntentType.CONFIRMATION_NEEDED,
                    "reply": f"Confirm uninstalling '{app_lbl}' via winget, Master?",
                    "thought": (plan.thought + " Safety gate paused winget uninstall.").strip(),
                }
            )
        if step.intent == "manage_service" and step.targets and step.targets[0].strip().lower() in ("stop", "restart"):
            act_lbl = step.targets[0].strip().lower()
            if is_session_approved(f"manage_service:{act_lbl}"):
                continue
            svc_lbl = step.targets[1] if len(step.targets) >= 2 else "service"
            return plan.model_copy(
                update={
                    "intent_type": IntentType.CONFIRMATION_NEEDED,
                    "reply": f"Confirm {act_lbl} Windows service '{svc_lbl}', Master?",
                    "thought": (plan.thought + f" Safety gate paused service {act_lbl}.").strip(),
                }
            )
        if step.intent == "manage_startup_app" and step.targets and step.targets[0].strip().lower() in ("disable", "remove", "delete"):
            act_lbl = step.targets[0].strip().lower()
            if is_session_approved(f"manage_startup_app:{act_lbl}"):
                continue
            entry_lbl = step.targets[1] if len(step.targets) >= 2 else "startup entry"
            return plan.model_copy(
                update={
                    "intent_type": IntentType.CONFIRMATION_NEEDED,
                    "reply": f"Confirm removing startup entry '{entry_lbl}', Master?",
                    "thought": (plan.thought + " Safety gate paused startup entry removal.").strip(),
                }
            )
        if step.intent == "scheduled_task" and step.targets and step.targets[0].strip().lower() in ("disable", "delete"):
            act_lbl = step.targets[0].strip().lower()
            if is_session_approved(f"scheduled_task:{act_lbl}"):
                continue
            tk_lbl = step.targets[1] if len(step.targets) >= 2 else "task"
            return plan.model_copy(
                update={
                    "intent_type": IntentType.CONFIRMATION_NEEDED,
                    "reply": f"Confirm {act_lbl} scheduled task '{tk_lbl}', Master?",
                    "thought": (plan.thought + f" Safety gate paused scheduled task {act_lbl}.").strip(),
                }
            )

    close_hits = [a for a in plan.actions if a.intent == "close_app"]
    if len(close_hits) >= 2:
        names = ", ".join(a.targets[0] for a in close_hits if a.targets) or "multiple apps"
        return plan.model_copy(
            update={
                "intent_type": IntentType.CONFIRMATION_NEEDED,
                "reply": f"Confirm closing {len(close_hits)} apps ({names}), Master?",
                "thought": (plan.thought + " Safety gate paused multi-app close.").strip(),
            }
        )

    for step in plan.actions:
        if step.intent in ("press_hotkey", "press_sequence"):
            keys = {k.strip().lower() for k in step.targets}
            if len(step.targets) == 1 and "+" in step.targets[0]:
                keys = {p.strip().lower() for p in step.targets[0].split("+")}
            if "alt" in keys and "f4" in keys:
                return plan.model_copy(
                    update={
                        "intent_type": IntentType.CONFIRMATION_NEEDED,
                        "reply": "Confirm pressing Alt+F4 to close the active window, Master?",
                        "thought": (plan.thought + " Safety gate paused Alt+F4.").strip(),
                    }
                )
            if "ctrl" in keys and "alt" in keys and ("del" in keys or "delete" in keys):
                return plan.model_copy(
                    update={
                        "intent_type": IntentType.CONFIRMATION_NEEDED,
                        "reply": "Confirm pressing Ctrl+Alt+Del, Master?",
                        "thought": (plan.thought + " Safety gate paused Ctrl+Alt+Del.").strip(),
                    }
                )

    try:
        actions_mod = _load_actions_module()
        resolver = getattr(actions_mod, "_resolve_pc_path", None)
        file_resolver = getattr(actions_mod, "_resolve_user_file_path", None)
        checker = getattr(actions_mod, "is_destructive_command", None)

        for step in plan.actions:
            if checker is not None and step.intent == "run_windows_command" and step.targets:
                is_bad, reason = checker(step.targets[0])
                if is_bad:
                    return plan.model_copy(
                        update={
                            "intent_type": IntentType.CONFIRMATION_NEEDED,
                            "reply": f"Confirm running this command, Master? ({reason})",
                            "thought": (plan.thought + f" Safety gate paused destructive command ({reason}).").strip(),
                        }
                    )

            if step.intent == "file_operation" and len(step.targets) >= 2:
                op = step.targets[0].strip().lower()
                if op == "delete":
                    return plan.model_copy(
                        update={
                            "intent_type": IntentType.CONFIRMATION_NEEDED,
                            "reply": f"Confirm deleting '{step.targets[1]}', Master?",
                            "thought": (plan.thought + " Safety gate paused file deletion.").strip(),
                        }
                    )
                if op in ("move", "copy", "rename") and len(step.targets) >= 3 and resolver is not None:
                    dst = resolver(step.targets[2])
                    if dst.exists() and dst.is_file() and dst.stat().st_size > 0:
                        return plan.model_copy(
                            update={
                                "intent_type": IntentType.CONFIRMATION_NEEDED,
                                "reply": f"'{dst.name}' already exists. Overwrite it, Master?",
                                "thought": (plan.thought + " Safety gate paused file overwrite.").strip(),
                            }
                        )

            if file_resolver is not None:
                raw_target_path: str | None = None
                if step.intent == "create_file" and step.targets:
                    raw_target_path = step.targets[0]
                elif step.intent == "write_in_notepad" and len(step.targets) >= 2 and step.targets[1].strip():
                    raw_target_path = step.targets[1]
                if raw_target_path:
                    resolved = file_resolver(
                        raw_target_path,
                        default_ext=".txt" if step.intent == "write_in_notepad" else "",
                    )
                    if resolved.exists() and resolved.is_file() and resolved.stat().st_size > 0:
                        return plan.model_copy(
                            update={
                                "intent_type": IntentType.CONFIRMATION_NEEDED,
                                "reply": f"'{resolved.name}' already exists with content. Overwrite it, Master?",
                                "thought": (plan.thought + " Safety gate paused file overwrite.").strip(),
                            }
                        )
    except Exception:
        pass

    return plan


def _plan_from_alias(trigger: str, alias_data: dict[str, Any]) -> ActionPlan:
    raw_actions = alias_data.get("actions") or []
    steps: list[ActionStep] = []
    if isinstance(raw_actions, list):
        for item in raw_actions:
            if isinstance(item, dict) and item.get("intent"):
                raw_t = item.get("targets") or []
                targets = [str(x) for x in raw_t] if isinstance(raw_t, list) else [str(raw_t)]
                steps.append(ActionStep(intent=str(item["intent"]), targets=targets))

    cat_str = str(alias_data.get("category") or "OS Control")
    try:
        category = ActionCategory(cat_str)
    except ValueError:
        category = ActionCategory.OS_CONTROL

    return ActionPlan(
        thought=f"Matched saved SQLite alias '{trigger}' locally — 0 API tokens used.",
        intent_type=IntentType.MULTI_STEP if len(steps) > 1 else IntentType.COMMAND,
        category=category,
        actions=steps,
        reply=str(alias_data.get("summary") or f"Running alias '{trigger}', Master."),
        transcript=trigger,
        confidence=1.0,
        route_mode="LOCAL 0-T",
    )


_SELF_SHUTDOWN_RE = re.compile(
    r"^(?:please\s+)?(?:"
    r"shut\s+yourself\s+down|go\s+offline|power\s+down(?:\s+jarvis)?|"
    r"exit\s+jarvis|quit\s+jarvis|close\s+yourself|goodbye\s+jarvis|"
    r"bye\s+jarvis|shutdown\s+jarvis)(?:\s+please)?[.!]?$",
    re.IGNORECASE,
)

_STOP_SPEAKING_RE = re.compile(
    r"^(?:please\s+)?(?:stop|stop\s+speaking|stop\s+reading|stop\s+talking|quiet|silence|be\s+quiet|shut\s+up)(?:\s+please)?[.!]?$",
    re.IGNORECASE,
)

_READ_CLIPBOARD_RE = re.compile(
    r"^(?:please\s+)?read(?:\s+out)?(?:\s+aloud)?\s+"
    r"(?:what\s+i\s+(?:just\s+)?copied|my\s+clipboard|the\s+clipboard|clipboard|(?:this|the)\s+paragraph|paragraph)"
    r"(?:\s+(?:out\s+)?(?:loud|aloud|verbatim))?(?:\s+please)?[.!]?$",
    re.IGNORECASE,
)

_READ_INLINE_RE = re.compile(
    r"^(?:please\s+)?read(?:\s+(?:this|the\s+following))?(?:\s+paragraph)?(?:\s+(?:out\s+)?(?:loud|aloud|verbatim))?\s*[:\-]\s*(.+)$",
    re.IGNORECASE | re.DOTALL,
)

_MATH_LEAD_RE = re.compile(
    r"^(?:what(?:'s|\s+is)|calculate|compute|evaluate|solve)\s+(.+)$",
    re.IGNORECASE,
)

_LOOKS_LIKE_MATH_RE = re.compile(
    r"^(?:[\d\s+\-*/%^().,×÷−!]|sqrt|pow|sin|cos|tan|log10|log|abs|round|floor|ceil|factorial|pi|tau|e\b|percent|of|times|plus|minus|divided|by|over|square\s+root|cube\s+root|squared|cubed|mod)+$",
    re.IGNORECASE,
)

_RECALL_FACTS_RE = re.compile(
    r"^(?:please\s+)?(?:what\s+do\s+you\s+(?:remember|know)\s+about\s+me|"
    r"show\s+(?:my\s+)?(?:memory|facts)|list\s+(?:my\s+)?facts|recall\s+(?:my\s+)?facts)(?:\?)?$",
    re.IGNORECASE,
)

_FORGET_FACT_RE = re.compile(
    r"^(?:please\s+)?forget\s+(?:that\s+|my\s+)?(.+?)[.!?]?$",
    re.IGNORECASE,
)

_REMEMBER_KV_RE = re.compile(
    r"^(?:please\s+)?remember\s+(?:that\s+)?(?:my\s+)?([a-zA-Z0-9_ ]{2,36}?)\s+(?:is|=|:)\s+(.+?)[.!]?$",
    re.IGNORECASE,
)

_SCREEN_VISION_RE = re.compile(
    r"(?:"
    r"what(?:'s|\s+is)\s+on\s+my\s+screen|"
    r"what\s+am\s+i\s+looking\s+at|"
    r"look\s+at\s+(?:my|the)\s+screen|"
    r"analyze\s+(?:my|the)\s+screen|"
    r"check\s+(?:my|the)\s+screen|"
    r"inspect\s+(?:my|the)\s+screen|"
    r"describe\s+(?:my|the)\s+screen|"
    r"read\s+(?:my|the)\s+screen|"
    r"read\s+this\s+error|"
    r"fix\s+this\s+error\s+on\s+(?:my\s+|the\s+)?screen|"
    r"help\s+(?:me\s+)?with\s+what\s+i(?:'m|\s+am)\s+looking\s+at|"
    r"check\s+this\s+(?:video|page)\s*(?:on\s+(?:my\s+|the\s+)?screen)?"
    r")",
    re.IGNORECASE,
)


def _try_local_math(text: str) -> ActionPlan | None:
    """Instant (<10ms) 0-token safe AST calculation matcher."""
    cleaned = text.strip().rstrip("?.! ").strip()
    if not cleaned:
        return None

    expr_candidate: str | None = None
    m_lead = _MATH_LEAD_RE.match(cleaned)
    if m_lead:
        cand = m_lead.group(1).strip()
        if any(ch.isdigit() for ch in cand) and _LOOKS_LIKE_MATH_RE.match(cand):
            expr_candidate = cand
    elif any(ch.isdigit() for ch in cleaned) and _LOOKS_LIKE_MATH_RE.match(cleaned):
        if re.search(
            r"[+\-*/%^×÷!]|percent|sqrt|square root|cube root|sin|cos|tan|log|factorial|times|divided|plus|minus|squared|cubed",
            cleaned,
            re.IGNORECASE,
        ):
            expr_candidate = cleaned

    if not expr_candidate:
        return None

    try:
        calc_res = str(_load_actions_module().calculate(expr_candidate))
        if calc_res.startswith("Error:"):
            return None
        return ActionPlan(
            thought="Evaluated math expression locally via safe AST engine — 0 API tokens used.",
            intent_type=IntentType.COMMAND,
            category=ActionCategory.GENERAL,
            actions=[ActionStep(intent="calculate", targets=[expr_candidate])],
            reply=calc_res,
            transcript=text,
            confidence=1.0,
            route_mode="LOCAL 0-T",
        )
    except Exception:
        return None


def _local_fast_path(prompt: str) -> ActionPlan | None:
    text = prompt.strip()
    low = text.lower().rstrip(".!?")

    def _local(
        intent: str,
        targets: list[str],
        reply: str,
        cat: ActionCategory = ActionCategory.OS_CONTROL,
        *,
        read_verbatim: bool = False,
    ) -> ActionPlan:
        return ActionPlan(
            thought="Matched local 0-token fast-path router — skipped Gemini API call.",
            intent_type=IntentType.COMMAND,
            category=cat,
            actions=[ActionStep(intent=intent, targets=targets)],
            reply=reply,
            transcript=text,
            confidence=1.0,
            route_mode="LOCAL 0-T",
            read_verbatim=read_verbatim,
        )

    if _STOP_SPEAKING_RE.match(text):
        return _local("stop_speaking", [], "Stopped.", ActionCategory.MEDIA_CONTROL)

    math_plan = _try_local_math(text)
    if math_plan is not None:
        return math_plan

    m_inline = _READ_INLINE_RE.match(text)
    if m_inline and m_inline.group(1).strip():
        body = m_inline.group(1).strip()
        return _local("read_text", [body], body, ActionCategory.GENERAL, read_verbatim=True)

    if _READ_CLIPBOARD_RE.match(text):
        return _local("read_text", ["clipboard"], "Reading clipboard.", ActionCategory.GENERAL, read_verbatim=True)

    # Screen Vision direct route (avoids redundant text-classification Gemini call)
    if _SCREEN_VISION_RE.search(text):
        return _local(
            "analyze_screen",
            [text],
            "Inspecting your screen now, Master.",
            ActionCategory.GENERAL,
        )

    # Search-to-Summary direct route (works online via Gemini & offline via cached snippets)
    if re.search(
        r"\b("
        r"analyze\s+(?:the\s+|that\s+)?(?:topic|search|results?|what\s+you\s+searched)|"
        r"summarize\s+(?:that|it|this|the\s+search|last\s+search|what\s+you\s+searched|what\s+you\s+found)|"
        r"(?:give\s+(?:me\s+)?)?a?\s*summary\s+(?:here|of\s+that|of\s+it)|"
        r"explain\s+what\s+you\s+found|"
        r"tell\s+me\s+more\s+about\s+it"
        r")\b",
        low,
    ):
        return _local("summarize_last_search", [text], "I've distilled the findings into the side panel, Master.", ActionCategory.GENERAL)

    # YouTube Shorts & single-tab browser navigation (0 tokens)
    _yt_nav_map = {
        "go to shorts": ("navigate_in_current_tab", ["https://www.youtube.com/shorts", "url"], "Opening YouTube Shorts in the current tab, Master."),
        "open shorts": ("navigate_in_current_tab", ["https://www.youtube.com/shorts", "url"], "Opening YouTube Shorts in the current tab, Master."),
        "shorts section": ("navigate_in_current_tab", ["https://www.youtube.com/shorts", "url"], "Opening YouTube Shorts, Master."),
        "show shorts": ("navigate_in_current_tab", ["https://www.youtube.com/shorts", "url"], "Showing Shorts in the current tab, Master."),
        "next short": ("browser_action", ["next_short"], "Next Short, Master."),
        "scroll down": ("browser_action", ["scroll_down"], "Scrolling down, Master."),
        "previous short": ("browser_action", ["prev_short"], "Previous Short, Master."),
        "prev short": ("browser_action", ["prev_short"], "Previous Short, Master."),
        "scroll up": ("browser_action", ["scroll_up"], "Scrolling up, Master."),
        "youtube home": ("navigate_in_current_tab", ["https://www.youtube.com", "url"], "Returning to YouTube Home, Master."),
        "go home": ("navigate_in_current_tab", ["https://www.youtube.com", "url"], "Returning home, Master."),
        "subscriptions": ("navigate_in_current_tab", ["https://www.youtube.com/feed/subscriptions", "url"], "Opening Subscriptions, Master."),
        "go to subscriptions": ("navigate_in_current_tab", ["https://www.youtube.com/feed/subscriptions", "url"], "Opening Subscriptions, Master."),
        "history": ("navigate_in_current_tab", ["https://www.youtube.com/feed/history", "url"], "Opening Watch History, Master."),
        "watch history": ("navigate_in_current_tab", ["https://www.youtube.com/feed/history", "url"], "Opening Watch History, Master."),
        "go back": ("browser_action", ["back"], "Going back, Master."),
        "previous page": ("browser_action", ["back"], "Returning to the previous page, Master."),
    }
    if low in _yt_nav_map:
        ni, nt, nr = _yt_nav_map[low]
        return _local(ni, nt, nr, ActionCategory.MEDIA_CONTROL)

    # Single-tab YouTube play / search ("play X on youtube", "search youtube for X", "search for another one: X")
    m_yt_search = re.match(r"^(?:please\s+)?(?:search\s+youtube\s+for|youtube\s+search(?:\s+for)?)\s+(.+?)(?:\s+in\s+a\s+new\s+tab)?$", low)
    if m_yt_search and m_yt_search.group(1).strip():
        q_yt = m_yt_search.group(1).strip()
        nt_flag = "true" if "in a new tab" in low else "false"
        return _local("search_youtube", [q_yt, nt_flag], f"Searching YouTube for {q_yt} in the current tab, Master.", ActionCategory.MEDIA_CONTROL)

    m_yt_another = re.match(r"^(?:please\s+)?search\s+for\s+another\s+one\s*[:\-]?\s*(.+?)(?:\s+in\s+a\s+new\s+tab)?$", low)
    if m_yt_another and m_yt_another.group(1).strip():
        q_yt = m_yt_another.group(1).strip()
        nt_flag = "true" if "in a new tab" in low else "false"
        return _local("search_youtube", [q_yt, nt_flag], f"Certainly, Master. Replacing the current tab with {q_yt}.", ActionCategory.MEDIA_CONTROL)

    # In-app web / Chrome / image search direct route
    m_search = re.match(
        r"^(?:please\s+)?(?:"
        r"search(?:\s+(?:the\s+)?web|\s+chrome|\s+google)?\s+(?:for\s+)?|"
        r"google\s+|"
        r"web\s+search\s+(?:for\s+)?|"
        r"look\s+up\s+|"
        r"show\s+(?:me\s+)?(?:pictures|photos|images)\s+of\s+|"
        r"(?:pictures|photos|images)\s+of\s+"
        r")(.+?)[.?!]?$",
        low,
    )
    if m_search and m_search.group(1).strip() and "youtube" not in low:
        q = m_search.group(1).strip()
        if not is_online(timeout=1.0, cache_ttl=4.0):
            return ActionPlan(
                thought="Offline detected before web search; answered immediately without hanging.",
                intent_type=IntentType.QUESTION,
                category=ActionCategory.GENERAL,
                actions=[],
                reply=OFFLINE_NOTICE,
                transcript=text,
                confidence=1.0,
                route_mode="OFFLINE",
            )
        return _local("search_web", [q, "google"], f"Searching for {q}, Master.", ActionCategory.GENERAL)

    if _SELF_SHUTDOWN_RE.match(text):
        return _local("shutdown_jarvis", [], "Powering down, Master. Until next time.")

    # Memory voice/text commands (0 tokens)
    if _RECALL_FACTS_RE.match(text):
        return ActionPlan(
            thought="Recalling Master's stored facts directly from SQLite — 0 tokens used.",
            intent_type=IntentType.QUESTION,
            category=ActionCategory.GENERAL,
            actions=[ActionStep(intent="list_facts", targets=[])],
            reply="Recalling your stored profile, Master.",
            transcript=text,
            confidence=1.0,
            route_mode="LOCAL 0-T",
        )

    m_rem = _REMEMBER_KV_RE.match(text)
    if m_rem:
        raw_k = m_rem.group(1).strip().lower().replace(" ", "_")
        raw_v = m_rem.group(2).strip()
        if raw_k and raw_v:
            return _local(
                "save_fact",
                [raw_k, raw_v],
                f"Understood, Master. I will remember {raw_k.replace('_', ' ')} is {raw_v}.",
                ActionCategory.GENERAL,
            )

    m_fgt = _FORGET_FACT_RE.match(text)
    if m_fgt:
        raw_k = m_fgt.group(1).strip().lower().replace(" ", "_")
        if raw_k and raw_k not in ("it", "that", "this"):
            return _local(
                "delete_fact",
                [raw_k],
                f"Understood, Master. Checking memory to forget {raw_k.replace('_', ' ')}.",
                ActionCategory.GENERAL,
            )

    # Live 0-token UI morphing commands (v13.0) — checked BEFORE generic close_app
    # Supports SINGLE and COMPOUND sentences (e.g. "become a cyan triangle and spin fast")
    compound = _parse_compound_ui_command(low)
    if compound is not None:
        return compound

    # ── v13.4: 0-Token PC Autonomy (Display, Network, Power, Window, Mouse, RAM, Apps) ──
    m_br = re.match(r"^(?:set\s+)?(?:display\s+)?brightness\s+(?:to\s+)?(\d{1,3})\s*%?$", low)
    if m_br:
        lvl = max(0, min(100, int(m_br.group(1))))
        return _local("set_brightness", [str(lvl)], f"Setting display brightness to {lvl}%, Master.")
    if low in ("brightness up", "increase brightness", "brighter"):
        return _local("adjust_brightness", ["+15"], "Increasing brightness, Master.")
    if low in ("brightness down", "decrease brightness", "dimmer", "lower brightness"):
        return _local("adjust_brightness", ["-15"], "Lowering brightness, Master.")

    m_net = re.match(r"^(?:please\s+)?(turn\s+on|turn\s+off|enable|disable)\s+(wi[\-\s]?fi|bluetooth)$", low)
    if m_net:
        st = "on" if m_net.group(1) in ("turn on", "enable") else "off"
        tgt = "wifi" if "fi" in m_net.group(2) else "bluetooth"
        return _local("toggle_network", [tgt, st], f"Turning {tgt.upper()} {st}, Master.")

    _power_direct = {
        "lock pc": ("lock", "Locking workstation, Master."),
        "lock screen": ("lock", "Locking workstation, Master."),
        "lock computer": ("lock", "Locking workstation, Master."),
        "sleep pc": ("sleep", "Putting PC to sleep, Master."),
        "put pc to sleep": ("sleep", "Putting PC to sleep, Master."),
        "hibernate pc": ("hibernate", "Hibernating PC, Master."),
        "empty recycle bin": ("empty_recycle_bin", "Emptying Recycle Bin, Master."),
        "clear recycle bin": ("empty_recycle_bin", "Emptying Recycle Bin, Master."),
    }
    if low in _power_direct:
        pact, preply = _power_direct[low]
        return _local("power_action", [pact], preply)

    _power_confirm = {
        "restart pc": "restart",
        "restart the pc": "restart",
        "reboot pc": "restart",
        "reboot": "restart",
        "shutdown pc": "shutdown_pc",
        "shut down pc": "shutdown_pc",
        "shut down the pc": "shutdown_pc",
        "shutdown computer": "shutdown_pc",
        "turn off pc": "shutdown_pc",
        "sign out": "sign_out",
        "log off": "sign_out",
        "logoff": "sign_out",
    }
    if low in _power_confirm:
        return _local("power_action", [_power_confirm[low]], f"Confirm: {low}, Master?")

    _win_map = {
        "minimize all": ("minimize_all", "Minimizing all windows, Master."),
        "show desktop": ("minimize_all", "Showing desktop, Master."),
        "task view": ("task_view", "Opening Task View, Master."),
        "next desktop": ("desktop_right", "Switching to next desktop, Master."),
        "previous desktop": ("desktop_left", "Switching to previous desktop, Master."),
        "prev desktop": ("desktop_left", "Switching to previous desktop, Master."),
        "snap left": ("snap_left", "Snapping active window left, Master."),
        "snap right": ("snap_right", "Snapping active window right, Master."),
        "maximize window": ("maximize", "Maximizing active window, Master."),
        "minimize window": ("minimize", "Minimizing active window, Master."),
        "restore window": ("restore", "Restoring active window, Master."),
        "always on top": ("always_on_top", "Toggling always-on-top, Master."),
        "pin window": ("always_on_top", "Toggling always-on-top, Master."),
        "close window": ("close", "Closing active window, Master."),
        "close active window": ("close", "Closing active window, Master."),
    }
    if low in _win_map:
        wa, wr = _win_map[low]
        return _local("manage_window", [wa], wr)

    if low in ("take screenshot", "screenshot", "capture screen", "take a screenshot"):
        return _local("take_screenshot", [], "Screenshot saved, Master.")

    if low in ("free ram", "clean ram", "heavy apps", "list heavy apps", "top ram", "whats using ram", "what's using ram", "ram hogs"):
        return _local("free_ram", [], "Scanning top memory-consuming apps, Master.")

    # ── v13.5: Admin Status, Winget, Services, Startup, Diagnostics, Tasks & UI Automation ──
    if low in ("am i admin", "admin status", "check admin", "are you admin", "is admin"):
        return _local("admin_status", [], "Checking privilege level, Master.")

    if low in ("restart as admin", "relaunch as admin", "run as admin", "elevate", "enable admin mode"):
        return build_elevation_plan("Requesting Windows Administrator privileges.")

    # Auto Screen Vision toggle commands (0 tokens)
    if low in ("turn on auto scan", "enable auto scan", "auto vision on", "watch my screen", "start watching my screen", "auto scan on"):
        return _local("update_ui", ["auto_vision", "true"], "Auto Screen Vision enabled, Master. I'll alert you if I spot any errors or issues.")
    if low in ("turn off auto scan", "disable auto scan", "auto vision off", "stop watching my screen", "auto scan off"):
        return _local("update_ui", ["auto_vision", "false"], "Auto Screen Vision disabled, Master.")

    # ── v13.8: Instant Working-Memory Recall & Master Result Panel Controls (0 tokens) ──
    if low in ("open result panel", "show result panel", "show master panel", "open master panel", "master panel", "open results", "show results", "show last result"):
        return _local("update_ui", ["show_result", "true"], "Opening the Master Result Panel, Master.")
    if low in ("hide result panel", "close result panel", "close master panel", "hide results", "close results"):
        return _local("update_ui", ["hide_result", "true"], "Hiding the Master Result Panel, Master.")
    if low in ("clear results", "clear result panel"):
        return _local("update_ui", ["clear_results", "true"], "Master Result Panel cleared, Master.")
    if low in ("previous result", "prev result", "last result"):
        return _local("update_ui", ["prev_result", "true"], "Showing previous result, Master.")
    if low in ("next result",):
        return _local("update_ui", ["next_result", "true"], "Showing next result, Master.")

    if low in ("what did i just say", "what was my last message", "repeat my last message", "what did i say", "what did i say just now", "repeat what i said"):
        prev_turns = get_conversation_turns(limit=5, memory=get_memory())
        if prev_turns:
            last_u = prev_turns[-1]["user"]
            msg = f'You just said, Master: "{last_u}"'
        else:
            msg = "I don't have a previous message from you in memory yet, Master."
        return ActionPlan(
            thought="Recalled Master's exact previous utterance from working memory — 0 tokens.",
            intent_type=IntentType.QUESTION,
            category=ActionCategory.GENERAL,
            actions=[],
            reply=msg,
            transcript=text,
            confidence=1.0,
            route_mode="LOCAL 0-T",
        )

    if low in ("what did you just say", "repeat that", "say that again", "what was your last reply", "repeat your last answer", "what did you say", "repeat your answer"):
        prev_turns = get_conversation_turns(limit=5, memory=get_memory())
        if prev_turns and prev_turns[-1].get("reply"):
            last_r = prev_turns[-1]["reply"]
            msg = last_r
        else:
            msg = "I haven't replied to a prior message yet, Master."
        return ActionPlan(
            thought="Recalled Jarvis's exact previous reply from working memory — 0 tokens.",
            intent_type=IntentType.QUESTION,
            category=ActionCategory.GENERAL,
            actions=[],
            reply=msg,
            transcript=text,
            confidence=1.0,
            route_mode="LOCAL 0-T",
        )

    if low in ("what did we talk about", "what did we just talk about", "show conversation", "recall chat", "conversation history", "chat history", "last 5 messages", "last 10 messages", "what do you remember from this chat"):
        prev_turns = get_conversation_turns(limit=10, memory=get_memory())
        if prev_turns:
            lines = [f"{i}. Master: {t['user']}\n   Jarvis: {t['reply'][:220]}" for i, t in enumerate(prev_turns, 1)]
            msg = "Recent Conversation Memory:\n\n" + "\n\n".join(lines)
        else:
            msg = "No recent conversation turns are stored yet, Master."
        return ActionPlan(
            thought="Displayed rolling multi-turn conversation memory — 0 tokens.",
            intent_type=IntentType.QUESTION,
            category=ActionCategory.GENERAL,
            actions=[],
            reply=msg,
            transcript=text,
            confidence=1.0,
            route_mode="LOCAL 0-T",
        )

    if low in ("forget this conversation", "clear chat memory", "clear conversation", "reset conversation"):
        clear_conversation_memory(get_memory())
        return ActionPlan(
            thought="Cleared rolling conversation working memory (permanent facts preserved).",
            intent_type=IntentType.QUESTION,
            category=ActionCategory.GENERAL,
            actions=[],
            reply="Working conversation memory cleared, Master. Your permanent stored facts remain intact.",
            transcript=text,
            confidence=1.0,
            route_mode="LOCAL 0-T",
        )

    if low in ("check for updates", "check updates", "scan for updates", "update check", "any updates"):
        return _local("check_updates", [], "Scanning for updates now, Master.", ActionCategory.GENERAL)

    # ── v14.2: Timed & Duration Task Scheduler (0 tokens) ──
    if re.search(r"\bunlock\s+(?:my\s+)?(?:screen|pc|computer|windows)\b", low):
        return ActionPlan(
            thought="Refused automatic Windows lock-screen unlock (security boundary).",
            intent_type=IntentType.QUESTION,
            category=ActionCategory.GENERAL,
            actions=[],
            reply="I cannot automatically unlock the Windows Lock Screen, Master — Windows protects sign-in authentication. I can still lock your PC on a timer (for example, 'lock pc in 30 seconds').",
            transcript=text,
            confidence=1.0,
            route_mode="LOCAL 0-T",
        )

    if low in ("list timed tasks", "show timed tasks", "active timed tasks", "timed tasks", "list timers"):
        return _local("schedule_timed_task", ["list"], "Checking your active timed tasks, Master.")
    if low in ("stop all timed tasks", "cancel all timed tasks", "clear timed tasks"):
        return _local("schedule_timed_task", ["cancel_all"], "Cancelling all active timed tasks, Master.")
    m_ct = re.match(r"^(?:cancel|stop)\s+(?:timed\s+)?task\s+#?(\d+)$", low)
    if m_ct:
        return _local("schedule_timed_task", ["cancel", m_ct.group(1)], f"Cancelling timed task #{m_ct.group(1)}, Master.")

    # Duration writing sessions: "write about <topic> for <duration>"
    m_ws = re.match(
        r"^(?:please\s+)?write\s+(?:about|on|an?\s+(?:essay|report|article|notes?)\s+(?:about|on))\s+(.+?)\s+for\s+(.+)$",
        text,
        re.IGNORECASE,
    )
    if m_ws:
        ws_topic = m_ws.group(1).strip()
        ws_dur = m_ws.group(2).strip()
        from core.scheduler import parse_duration_seconds as _pds
        if ws_topic and _pds(ws_dur) is not None:
            return _local("schedule_timed_task", ["write", ws_topic, ws_dur], f"Starting timed writing session on {ws_topic} for {ws_dur}, Master.")

    # Delayed one-shot commands: "<cmd> in/after <duration>"
    m_delay = re.match(
        r"^(?:please\s+)?(.+?)\s+(?:in|after)\s+(\d+(?:\.\d+)?\s*(?:h|hr|hrs|hour|hours|m|min|mins|minute|minutes|s|sec|secs|second|seconds)(?:\s+\d+\s*(?:m|min|mins|minute|minutes|s|sec|secs|second|seconds))?)$",
        text,
        re.IGNORECASE,
    )
    if m_delay:
        d_cmd = m_delay.group(1).strip()
        d_dur = m_delay.group(2).strip()
        # Avoid hijacking timer/hold/math sentences
        if d_cmd and not re.match(r"^(?:hold|set\s+(?:a\s+)?timer|remind|timer)\b", d_cmd, re.IGNORECASE):
            return _local("schedule_timed_task", ["delayed", d_cmd, d_dur], f"Scheduling '{d_cmd}' in {d_dur}, Master.")

    # ── v14.0: 0-Token Toolbox Fast-Paths (63 offline utilities) ──
    m_note = re.match(r"^(?:save\s+note|take\s+a?\s*note|note)\s*[:\-]?\s+(.+)$", text, re.IGNORECASE)
    if m_note and m_note.group(1).strip():
        return _local("toolbox", ["quick_note", m_note.group(1).strip()], "Note saved, Master.")
    if low in ("list notes", "show notes", "my notes", "notes"):
        return _local("toolbox", ["list_notes"], "Showing your saved notes, Master.")
    m_sn = re.match(r"^search\s+notes?\s+(?:for\s+)?(.+)$", low)
    if m_sn and m_sn.group(1).strip():
        return _local("toolbox", ["search_notes", m_sn.group(1).strip()], "Searching notes, Master.")
    m_dn = re.match(r"^delete\s+note\s+#?(\d+)$", low)
    if m_dn:
        return _local("toolbox", ["delete_note", m_dn.group(1)], f"Deleting note #{m_dn.group(1)}, Master.")

    m_todo = re.match(r"^(?:add\s+todo|add\s+to[\-\s]?do|add\s+task|todo)\s*[:\-]?\s+(.+)$", text, re.IGNORECASE)
    if m_todo and m_todo.group(1).strip():
        return _local("toolbox", ["add_todo", m_todo.group(1).strip()], "Added to your to-do list, Master.")
    if low in ("list todos", "show todos", "my todos", "todo list", "to-do list", "show tasks", "list tasks"):
        return _local("toolbox", ["list_todos"], "Showing your to-do list, Master.")
    m_done = re.match(r"^(?:complete|finish|done)\s+(?:todo|task)\s+#?(\d+)$", low)
    if m_done:
        return _local("toolbox", ["complete_todo", m_done.group(1)], f"Completed task #{m_done.group(1)}, Master.")
    if low in ("clear todos", "clear to-do list", "clear tasks"):
        return _local("toolbox", ["clear_todos"], "Cleared your to-do list, Master.")

    if low in ("world clock", "world time", "time zones"):
        return _local("toolbox", ["world_time", "all"], "Displaying world clock, Master.")
    m_wt = re.match(r"^time\s+in\s+([a-z ]+)$", low)
    if m_wt and m_wt.group(1).strip():
        return _local("toolbox", ["world_time", m_wt.group(1).strip()], f"Checking time in {m_wt.group(1).strip().title()}, Master.")

    if low in ("flip a coin", "coin flip", "flip coin", "heads or tails"):
        return _local("toolbox", ["coin_flip"], "Flipping a coin, Master.")
    if low in ("roll a dice", "roll dice", "roll die"):
        return _local("toolbox", ["roll_dice", "6", "1"], "Rolling a die, Master.")
    m_dice = re.match(r"^roll\s+(\d+)d(\d+)$", low)
    if m_dice:
        return _local("toolbox", ["roll_dice", m_dice.group(2), m_dice.group(1)], f"Rolling {m_dice.group(1)}d{m_dice.group(2)}, Master.")
    if low in ("generate uuid", "new uuid", "uuid"):
        return _local("toolbox", ["generate_uuid", "1"], "Generated a UUID, Master.")
    m_pw = re.match(r"^(?:generate|create|make)\s+(?:a\s+)?(?:(\d+)[\-\s]?char(?:acter)?\s+)?password$", low)
    if m_pw:
        return _local("toolbox", ["generate_password", m_pw.group(1) or "16"], "Generated a strong password into the panel, Master.")
    if low in ("system specs", "pc specs", "my specs", "hardware specs", "specs"):
        return _local("toolbox", ["system_specs"], "Displaying your system specs, Master.")
    if low in ("gpu info", "my gpu", "graphics info", "graphics card"):
        return _local("toolbox", ["gpu_info"], "Checking GPU details, Master.")
    if low in ("battery info", "battery status", "battery level", "battery"):
        return _local("toolbox", ["battery_info"], "Checking battery status, Master.")
    if low in ("flush dns", "clear dns", "reset dns"):
        return _local("toolbox", ["flush_dns"], "Flushing DNS cache, Master.")
    if low in ("clear temp", "clean temp", "clear temp files", "clean temp files"):
        return _local("toolbox", ["clear_user_temp"], "Cleaning user temp files, Master.")
    if low in ("list open windows", "open windows", "show windows", "what windows are open"):
        return _local("toolbox", ["list_open_windows"], "Listing open windows, Master.")
    if low in ("find large files", "large files", "biggest files"):
        return _local("toolbox", ["find_large_files"], "Scanning Downloads for the largest files, Master.")
    if low in ("start stopwatch", "stopwatch start"):
        return _local("toolbox", ["stopwatch_start"], "Stopwatch started, Master.")
    if low in ("stop stopwatch", "stopwatch stop"):
        return _local("toolbox", ["stopwatch_stop"], "Stopping stopwatch, Master.")
    m_conv = re.match(r"^convert\s+(-?\d+(?:\.\d+)?)\s*([a-zA-Z]+)\s+(?:to|in)\s+([a-zA-Z]+)$", low)
    if m_conv:
        return _local("toolbox", ["convert_unit", m_conv.group(1), m_conv.group(2), m_conv.group(3)], f"Converting {m_conv.group(1)} {m_conv.group(2)} to {m_conv.group(3)}, Master.")
    m_site = re.match(r"^(?:open|go to)\s+(github|gmail|reddit|stackoverflow|wikipedia|chatgpt|drive)$", low)
    if m_site:
        return _local("toolbox", ["quick_site", m_site.group(1)], f"Opening {m_site.group(1).title()}, Master.")

    # ── v13.7: Executive Briefing & Stark Protocols (0 tokens, offline-safe) ──
    if low in ("morning briefing", "evening briefing", "afternoon briefing", "status report", "jarvis report", "full report", "system briefing", "brief me", "give me a briefing", "system report"):
        return _local("generate_briefing", [], "Here is your executive briefing, Master.", ActionCategory.GENERAL)

    _proto_map = {
        "gaming mode": "gaming",
        "game mode": "gaming",
        "protocol gaming": "gaming",
        "coding mode": "coding",
        "dev mode": "coding",
        "developer mode": "coding",
        "protocol coding": "coding",
        "movie mode": "movie",
        "cinema mode": "movie",
        "theater mode": "movie",
        "work mode": "work",
        "focus mode": "work",
        "study mode": "work",
        "clean house": "clean_house",
        "clean house protocol": "clean_house",
        "protocol clean house": "clean_house",
        "cleanup protocol": "clean_house",
        "normal mode": "normal",
        "default mode": "normal",
        "reset mode": "normal",
        "standby mode": "normal",
    }
    if low in _proto_map:
        pk = _proto_map[low]
        return _local("run_protocol", [pk], f"Engaging {pk.replace('_', ' ').title()} Protocol, Master.")

    if low in ("network diagnostics", "check network", "network status", "my ip", "network info", "check internet", "ping test"):
        return _local("network_diagnostics", ["1.1.1.1"], "Running network diagnostics, Master.")

    if low in ("startup apps", "list startup apps", "show startup apps", "startup programs"):
        return _local("manage_startup_app", ["list"], "Checking Windows startup entries, Master.")

    m_st_rm = re.match(r"^(?:remove|disable)\s+startup\s+(?:app|entry)?\s*(.+)$", low)
    if m_st_rm and m_st_rm.group(1).strip():
        return _local("manage_startup_app", ["remove", m_st_rm.group(1).strip()], f"Confirm removing startup entry {m_st_rm.group(1).strip()}, Master?")

    if low in ("list scheduled tasks", "scheduled tasks", "show scheduled tasks"):
        return _local("scheduled_task", ["list"], "Listing Windows scheduled tasks, Master.")

    if low in ("list services", "show services", "running services"):
        return _local("manage_service", ["list"], "Listing running Windows services, Master.")

    m_svc = re.match(r"^(?:service\s+)?(status|start|stop|restart)\s+service\s+([a-z0-9_.\- ]+)$", low)
    if not m_svc:
        m_svc = re.match(r"^service\s+(status|start|stop|restart)\s+([a-z0-9_.\- ]+)$", low)
    if m_svc:
        s_act, s_name = m_svc.group(1).strip(), m_svc.group(2).strip()
        return _local("manage_service", [s_act, s_name], f"{s_act.title()} service {s_name}, Master.")

    if low in ("update all apps", "upgrade all apps", "winget upgrade all"):
        return _local("winget_app", ["upgrade", "all"], "Checking and upgrading installed apps via winget, Master.")
    if low in ("list installed apps", "winget list"):
        return _local("winget_app", ["list"], "Listing installed apps via winget, Master.")
    m_wg = re.match(r"^(?:winget\s+)?(install|uninstall|search)\s+(.+?)(?:\s+(?:with|via)\s+winget)?$", low)
    if m_wg and (low.startswith("winget ") or "winget" in low or m_wg.group(1) in ("install", "uninstall")):
        wg_act, wg_app = m_wg.group(1).strip(), m_wg.group(2).strip()
        if wg_app and wg_app not in ("it", "that", "this"):
            return _local("winget_app", [wg_act, wg_app], f"Running winget {wg_act} for {wg_app}, Master.")

    if low in ("list ui elements", "inspect ui", "list buttons", "show clickable elements"):
        return _local("list_ui_elements", [], "Inspecting clickable controls in the active window, Master.")

    m_click_ui = re.match(r"^click\s+(?:the\s+)?(?:button|link|tab|menu|on)\s+(.+)$", low)
    if m_click_ui and m_click_ui.group(1).strip():
        ui_target = m_click_ui.group(1).strip().strip('"').strip("'")
        return _local("click_ui_element", [ui_target], f"Clicking {ui_target}, Master.")

    if low in ("click", "left click"):
        return _local("mouse_action", ["click"], "Done, Master.")
    if low == "double click":
        return _local("mouse_action", ["double_click"], "Done, Master.")
    if low == "right click":
        return _local("mouse_action", ["right_click"], "Done, Master.")
    m_mv = re.match(r"^move\s+(?:mouse|cursor)\s+to\s+(\d+)\s*[, ]\s*(\d+)$", low)
    if m_mv:
        return _local("mouse_action", ["move_to", m_mv.group(1), m_mv.group(2)], f"Moving cursor to {m_mv.group(1)}, {m_mv.group(2)}.")

    _shortcut_open = {
        "open task manager": "task manager",
        "open settings": "settings",
        "open control panel": "control panel",
        "open device manager": "device manager",
        "open downloads": "downloads",
        "open desktop": "desktop",
        "open documents": "documents",
        "open pictures": "pictures",
        "open snipping tool": "snipping tool",
        "open calculator": "calculator",
        "open calc": "calculator",
    }
    if low in _shortcut_open:
        tgt_app = _shortcut_open[low]
        return _local("open_app", [tgt_app], f"Opening {tgt_app.title()}, Master.")

    if low in ("next track", "next song", "skip track", "skip song"):
        return _local("media_control", ["next"], "Skipping track, Master.", ActionCategory.MEDIA_CONTROL)
    if low in ("previous track", "prev track", "previous song", "last song"):
        return _local("media_control", ["prev"], "Previous track, Master.", ActionCategory.MEDIA_CONTROL)
    if low in ("stop music", "stop media"):
        return _local("media_control", ["stop"], "Stopping media, Master.", ActionCategory.MEDIA_CONTROL)
    if low in ("volume up", "turn volume up", "louder", "increase volume"):
        return _local("adjust_volume", ["+10"], "Volume up, Master.", ActionCategory.MEDIA_CONTROL)
    if low in ("volume down", "turn volume down", "quieter", "decrease volume", "lower volume"):
        return _local("adjust_volume", ["-10"], "Volume down, Master.", ActionCategory.MEDIA_CONTROL)

    # Generic 0-token app launcher ("open chrome", "open obs", "launch discord")
    m_open = re.match(r"^(?:please\s+)?(?:open|launch|start)\s+([a-z0-9][a-z0-9 .+\-]{0,35})$", low)
    if m_open:
        cand = m_open.group(1).strip()
        _non_app_words = ("youtube", "google", "shorts", "log", "results", "result", "it", "that", "this", "the", "a ", "my ", "web", "browser", "link", "file", "folder", "subscriptions", "history", "home")
        if cand and not any(cand == w or cand.startswith(w) for w in _non_app_words) and "." not in cand:
            return _local("open_app", [cand], f"Opening {cand}, Master.")

    m_close = re.match(r"^(?:please\s+)?(?:close|kill|end|terminate|quit)\s+(.+)$", low)
    if m_close:
        app_target = m_close.group(1).strip()
        if (
            app_target
            and " and " not in app_target
            and "," not in app_target
            and app_target not in ("yourself", "jarvis", "this", "it", "that")
        ):
            return _local("close_app", [app_target], f"Closing {app_target}, Master.")

    if low in ("mute", "unmute", "toggle mute", "mute audio", "unmute audio"):
        return _local("mute", [], "Toggling mute.", ActionCategory.MEDIA_CONTROL)

    if low in ("play", "pause", "resume", "play/pause", "play pause", "toggle playback"):
        return _local("play_pause", [], "Toggling playback.", ActionCategory.MEDIA_CONTROL)

    m_vol = re.match(r"^(?:set\s+)?volume\s+(?:to\s+)?(\d{1,3})\s*%?$", low)
    if not m_vol:
        m_vol = re.match(r"^turn\s+(?:the\s+)?volume\s+to\s+(\d{1,3})\s*%?$", low)
    if m_vol:
        val = max(0, min(100, int(m_vol.group(1))))
        return _local("set_volume", [f"{val}%"], f"Volume set to {val}%.")

    m_hold = re.match(r"^hold\s+(\w+)\s+for\s+(\d+(?:\.\d+)?)\s*(?:s|sec|secs|second|seconds)?$", low)
    if m_hold:
        k, d = m_hold.group(1), m_hold.group(2)
        return _local("hold_key", [k, d], f"Holding {k.upper()} for {d}s.")

    m_press = re.match(
        r"^(?:press|hit|tap)\s+(alt\s+tab|ctrl\s+shift\s+esc|win\s+d|\w+)"
        r"(?:\s+(twice|(\d+)\s*times?))?"
        r"(?:\s+in\s+(game|directinput)(?:\s+mode)?)?$",
        low,
    )
    if m_press:
        raw_k = m_press.group(1).strip()
        mode_str = "game" if m_press.group(4) else "desktop"
        if " " in raw_k:
            keys = raw_k.split()
            return _local("press_hotkey", keys, f"Pressed {'+'.join(k.upper() for k in keys)}.")
        cnt = "2" if m_press.group(2) == "twice" else (m_press.group(3) or "1")
        targets = [raw_k, cnt, mode_str] if mode_str == "game" else ([raw_k, cnt] if cnt != "1" else [raw_k])
        suffix = f" {cnt} times" if cnt != "1" else ""
        return _local("press_key", targets, f"Pressed {raw_k.upper()}{suffix}.")

    return None


_SHAPE_ALIASES: dict[str, str] = {
    "sphere": "sphere",
    "ball": "sphere",
    "globe": "sphere",
    "orb": "sphere",
    "square": "cube",
    "cube": "cube",
    "box": "cube",
    "triangle": "pyramid",
    "pyramid": "pyramid",
    "tetrahedron": "pyramid",
    "diamond": "diamond",
    "octahedron": "diamond",
    "crystal": "diamond",
    "hexagon": "hexagon",
    "hex": "hexagon",
    "circle": "circle",
    "ring": "circle",
    "halo": "circle",
    "star": "star",
}

_KNOWN_UI_COLORS: frozenset[str] = frozenset({
    "gold", "amber", "cyan", "blue", "red", "crimson", "purple", "violet",
    "emerald", "green", "ice", "teal", "white", "orange", "pink", "yellow",
})

_SHAPE_WORDS_RE = re.compile(
    r"\b(sphere|cube|square|pyramid|triangle|tetrahedron|diamond|octahedron|crystal|hexagon|hex|circle|ring|halo|star)\b"
)
_COLOR_WORDS_RE = re.compile(
    r"(#[0-9a-f]{6})|\b(gold|amber|cyan|blue|red|crimson|purple|violet|emerald|green|ice|teal|white|orange|pink|yellow)\b"
)
_UI_INTENT_CUE_RE = re.compile(
    r"\b(turn\s+into|morph|become|shape|switch\s+to|change\s+(?:theme|color|shape)\s+to|"
    r"set\s+(?:theme|color|shape|spin|ring|orb)\b|make\s+(?:it|the\s+ui|the\s+hud|yourself)|"
    r"stop\s+moving|freeze|hold\s+still|lock\s+motion|start\s+moving|unfreeze|spin\s+again|resume\s+(?:moving|spinning|motion)|"
    r"spin\s+faster|faster\s+spin|spin\s+fast|spin\s+slower|slower\s+spin|spin\s+slow|slow\s+motion|turbo\s+spin|max\s+spin|normal\s+speed|normal\s+spin|reset\s+spin|"
    r"orb\s+mode|compact\s+mode|minimize|expand|fullscreen|open\s+log|show\s+log|close\s+log|hide\s+log|toggle\s+log|"
    r"show\s+telemetry|hide\s+telemetry|toggle\s+telemetry|toggle\s+wake|toggle\s+clap|"
    r"show\s+results?|hide\s+results?|close\s+results?|dismiss\s+results?|pin\s+results?|unpin\s+results?|"
    r"(?:small|medium|large)\s+orb)\b"
)


def _parse_compound_ui_command(low: str) -> ActionPlan | None:
    """Parse single or compound 0-token UI morphing commands (shape + color + motion)."""
    # Exact standalone keywords
    exact_map: dict[str, tuple[str, str, str]] = {
        "freeze": ("freeze", "true", "Motion frozen, Master."),
        "stop moving": ("freeze", "true", "Motion frozen, Master."),
        "hold still": ("freeze", "true", "Motion frozen, Master."),
        "lock": ("freeze", "true", "Motion locked, Master."),
        "lock motion": ("freeze", "true", "Motion locked, Master."),
        "unfreeze": ("unfreeze", "false", "Motion resumed, Master."),
        "start moving": ("unfreeze", "false", "Motion resumed, Master."),
        "spin again": ("unfreeze", "false", "Resuming spin, Master."),
        "resume": ("unfreeze", "false", "Motion resumed, Master."),
        "resume moving": ("unfreeze", "false", "Motion resumed, Master."),
        "resume spinning": ("unfreeze", "false", "Motion resumed, Master."),
        "resume motion": ("unfreeze", "false", "Motion resumed, Master."),
        "slow motion": ("spin_speed", "slow_motion", "Slow motion engaged, Master."),
        "normal speed": ("spin_speed", "normal", "Ring speed reset to normal, Master."),
        "orb mode": ("orb", "", "Switching to orb mode, Master."),
        "go to orb mode": ("orb", "", "Switching to orb mode, Master."),
        "go orb": ("orb", "", "Switching to orb mode, Master."),
        "switch to orb": ("orb", "", "Switching to orb mode, Master."),
        "switch to orb mode": ("orb", "", "Switching to orb mode, Master."),
        "compact mode": ("orb", "", "Switching to orb mode, Master."),
        "minimize": ("orb", "", "Switching to orb mode, Master."),
        "minimize hud": ("orb", "", "Switching to orb mode, Master."),
        "expand": ("fullscreen", "", "Expanding to fullscreen, Master."),
        "expand hud": ("fullscreen", "", "Expanding to fullscreen, Master."),
        "go fullscreen": ("fullscreen", "", "Expanding to fullscreen, Master."),
        "fullscreen": ("fullscreen", "", "Expanding to fullscreen, Master."),
        "fullscreen mode": ("fullscreen", "", "Expanding to fullscreen, Master."),
        "switch to fullscreen": ("fullscreen", "", "Expanding to fullscreen, Master."),
        "open log": ("show_log", "", "Opening log drawer, Master."),
        "show log": ("show_log", "", "Opening log drawer, Master."),
        "open logs": ("show_log", "", "Opening log drawer, Master."),
        "show history": ("show_log", "", "Opening log drawer, Master."),
        "close log": ("hide_log", "", "Closing log drawer, Master."),
        "hide log": ("hide_log", "", "Closing log drawer, Master."),
        "close logs": ("hide_log", "", "Closing log drawer, Master."),
        "hide history": ("hide_log", "", "Closing log drawer, Master."),
        "toggle log": ("toggle_log", "", "Toggling log drawer, Master."),
        "hide telemetry": ("hide_telemetry", "", "Telemetry hidden, Master."),
        "turn off telemetry": ("hide_telemetry", "", "Telemetry hidden, Master."),
        "show telemetry": ("show_telemetry", "", "Telemetry visible, Master."),
        "turn on telemetry": ("show_telemetry", "", "Telemetry visible, Master."),
        "toggle telemetry": ("toggle_telemetry", "", "Toggling telemetry, Master."),
        "toggle wake": ("toggle_wake", "", "Toggling wake word, Master."),
        "toggle wake word": ("toggle_wake", "", "Toggling wake word, Master."),
        "toggle clap": ("toggle_clap", "", "Toggling clap detector, Master."),
        "toggle double clap": ("toggle_clap", "", "Toggling clap detector, Master."),
        "hide results": ("hide_result", "", "Dismissing results, Master."),
        "hide result": ("hide_result", "", "Dismissing results, Master."),
        "close results": ("hide_result", "", "Dismissing results, Master."),
        "close result": ("hide_result", "", "Dismissing results, Master."),
        "dismiss results": ("hide_result", "", "Dismissing results, Master."),
        "dismiss result": ("hide_result", "", "Dismissing results, Master."),
        "show results": ("show_result", "", "Showing results, Master."),
        "show result": ("show_result", "", "Showing results, Master."),
        "pin results": ("pin_result", "true", "Pinned results panel, Master."),
        "pin result": ("pin_result", "true", "Pinned results panel, Master."),
        "unpin results": ("unpin_result", "", "Unpinned results panel, Master."),
        "unpin result": ("unpin_result", "", "Unpinned results panel, Master."),
        "spin faster": ("spin_speed", "fast", "Spinning rings faster, Master."),
        "faster spin": ("spin_speed", "fast", "Spinning rings faster, Master."),
        "speed up rings": ("spin_speed", "fast", "Spinning rings faster, Master."),
        "rings faster": ("spin_speed", "fast", "Spinning rings faster, Master."),
        "spin slower": ("spin_speed", "slow", "Slowing rings down, Master."),
        "slower spin": ("spin_speed", "slow", "Slowing rings down, Master."),
        "slow down rings": ("spin_speed", "slow", "Slowing rings down, Master."),
        "rings slower": ("spin_speed", "slow", "Slowing rings down, Master."),
        "turbo spin": ("spin_speed", "turbo", "Turbo spin engaged, Master."),
        "spin turbo": ("spin_speed", "turbo", "Turbo spin engaged, Master."),
        "max spin": ("spin_speed", "turbo", "Turbo spin engaged, Master."),
        "normal spin": ("spin_speed", "normal", "Ring speed reset to normal, Master."),
        "reset spin": ("spin_speed", "normal", "Ring speed reset to normal, Master."),
        "default spin": ("spin_speed", "normal", "Ring speed reset to normal, Master."),
    }
    if low in exact_map:
        cmd, val, rep = exact_map[low]
        return ActionPlan(
            thought="Matched local 0-token UI control command — works offline.",
            intent_type=IntentType.COMMAND,
            category=ActionCategory.OS_CONTROL,
            actions=[ActionStep(intent="update_ui", targets=[cmd, val])],
            reply=rep,
            transcript=low,
            confidence=1.0,
            route_mode="LOCAL 0-T",
        )

    # Guard: only run compound parser when a clear UI intent phrase is present
    if not _UI_INTENT_CUE_RE.search(low):
        return None
    # Avoid hijacking unrelated requests like "lock pc" or "set volume"
    if re.search(r"\b(lock\s+(?:my\s+|the\s+)?pc|lock\s+screen|volume|shut\s*down|youtube)\b", low):
        return None

    steps: list[ActionStep] = []
    notes: list[str] = []

    # 1. Theme / custom hex color
    m_col = _COLOR_WORDS_RE.search(low)
    if m_col:
        hex_tok, name_tok = m_col.group(1), m_col.group(2)
        if hex_tok:
            steps.append(ActionStep(intent="update_ui", targets=["color", hex_tok]))
            notes.append(f"color {hex_tok}")
        elif name_tok and name_tok in _KNOWN_UI_COLORS:
            steps.append(ActionStep(intent="update_ui", targets=["theme", name_tok]))
            notes.append(f"theme {name_tok}")

    # 2. Shape (avoid matching "orb" from "orb mode")
    m_shape = _SHAPE_WORDS_RE.search(low)
    if m_shape:
        raw_sh = m_shape.group(1)
        # Skip "ring" when saying "speed up rings" / "rings slower"
        if not (raw_sh == "ring" and re.search(r"\brings?\s+(?:faster|slower|speed)\b", low)):
            canon = _SHAPE_ALIASES[raw_sh]
            steps.append(ActionStep(intent="update_ui", targets=["shape", canon]))
            notes.append(f"shape {canon}")

    # 3. Motion pause / resume
    if re.search(r"\b(stop\s+moving|freeze|hold\s+still|lock\s+motion)\b", low):
        steps.append(ActionStep(intent="update_ui", targets=["freeze", "true"]))
        notes.append("motion frozen")
    elif re.search(r"\b(start\s+moving|unfreeze|spin\s+again|resume\s+(?:moving|spinning|motion))\b", low):
        steps.append(ActionStep(intent="update_ui", targets=["unfreeze", "false"]))
        notes.append("motion resumed")

    # 4. Spin speed
    m_sp_num = re.search(r"(?:spin|ring)\s+speed\s+(?:to\s+)?(\d+(?:\.\d+)?)", low)
    if m_sp_num:
        sp = m_sp_num.group(1)
        steps.append(ActionStep(intent="update_ui", targets=["spin_speed", sp]))
        notes.append(f"speed {sp}")
    elif re.search(r"\bslow\s+motion\b", low):
        steps.append(ActionStep(intent="update_ui", targets=["spin_speed", "slow_motion"]))
        notes.append("slow motion")
    elif re.search(r"\b(turbo\s+spin|max\s+spin)\b", low):
        steps.append(ActionStep(intent="update_ui", targets=["spin_speed", "turbo"]))
        notes.append("turbo speed")
    elif re.search(r"\b(spin\s+fast(?:er)?|faster\s+spin|speed\s+up\s+rings?)\b", low):
        steps.append(ActionStep(intent="update_ui", targets=["spin_speed", "fast"]))
        notes.append("fast spin")
    elif re.search(r"\b(spin\s+slow(?:er)?|slower\s+spin|slow\s+down\s+rings?)\b", low):
        steps.append(ActionStep(intent="update_ui", targets=["spin_speed", "slow"]))
        notes.append("slow spin")
    elif re.search(r"\b(normal\s+speed|normal\s+spin|reset\s+spin)\b", low):
        steps.append(ActionStep(intent="update_ui", targets=["spin_speed", "normal"]))
        notes.append("normal spin")

    # 5. Orb size
    m_orb_sz = re.search(r"\b(?:orb\s+(?:size\s+)?(?:to\s+)?(small|medium|large)|(small|medium|large)\s+orb)\b", low)
    if m_orb_sz:
        sz = m_orb_sz.group(1) or m_orb_sz.group(2)
        steps.append(ActionStep(intent="update_ui", targets=["orb_size", sz]))
        notes.append(f"{sz} orb")

    if not steps:
        return None

    return ActionPlan(
        thought="Matched compound 0-token UI morphing command — executed offline.",
        intent_type=IntentType.MULTI_STEP if len(steps) > 1 else IntentType.COMMAND,
        category=ActionCategory.OS_CONTROL,
        actions=steps,
        reply=f"Applied {', '.join(notes)}, Master.",
        transcript=low,
        confidence=1.0,
        route_mode="LOCAL 0-T",
    )


def _offline_fallback(prompt: str) -> ActionPlan | None:
    text = prompt.strip()
    low = text.lower()

    def _make(intent: str, targets: list[str], reply: str, cat: ActionCategory = ActionCategory.OS_CONTROL) -> ActionPlan:
        return ActionPlan(
            thought="Offline fallback matcher handled this core command.",
            intent_type=IntentType.COMMAND,
            category=cat,
            actions=[ActionStep(intent=intent, targets=targets)],
            reply=reply,
            transcript=text,
            confidence=0.85,
            route_mode="LOCAL 0-T",
        )

    if any(k in low for k in ("system stats", "cpu", "ram usage", "disk space", "uptime")):
        return _make("get_system_stats", [], "Checking your system stats, Master.")
    if "screenshot" in low:
        return _make("take_screenshot", [], "Taking a screenshot, Master.")
    if "lock pc" in low or "lock screen" in low or low == "lock":
        return _apply_safety_gate(_make("lock_pc", [], "Locking your PC, Master."))
    if re.search(r"\b(list\s+drives|show\s+drives|available\s+drives)\b", low):
        return _make("list_drives_and_folders", [], "Listing your drives, Master.")
    m_find = re.match(r"^(?:find|locate)\s+(?:file\s+|files\s+)?(.+)$", low)
    if m_find and "youtube" not in low and "google" not in low:
        return _make("find_files", [m_find.group(1).strip()], f"Searching local files for {m_find.group(1).strip()}, Master.")
    m_open = re.match(r"^(?:open|launch|start)\s+(.+)$", low)
    if m_open and not any(k in low for k in ("youtube", "http://", "https://", ".com", ".org")):
        target = m_open.group(1).strip()
        return _make("open_app", [target], f"Opening {target}, Master.")
    return None


def _build_contents(
    prompt: str | None,
    audio_bytes: bytes | None,
    audio_path: str | Path | None,
    audio_mime_type: str,
    context_block: str,
) -> list[types.Part | str]:
    if audio_bytes is not None and audio_path is not None:
        raise ValueError("Provide either `audio_bytes` or `audio_path`, not both.")
    contents: list[types.Part | str] = []
    if context_block:
        contents.append(context_block)
    if audio_path is not None:
        path = Path(audio_path)
        guessed_mime, _ = mimetypes.guess_type(path.name)
        contents.append(types.Part.from_bytes(data=path.read_bytes(), mime_type=guessed_mime or audio_mime_type))
    elif audio_bytes is not None:
        contents.append(types.Part.from_bytes(data=audio_bytes, mime_type=audio_mime_type))
    if prompt is not None and prompt.strip():
        contents.append(f"Current request from Master: {prompt.strip()}")
    elif audio_bytes is not None or audio_path is not None:
        contents.append("Transcribe this voice request and produce the JSON ActionPlan.")
    if not contents or (len(contents) == 1 and context_block):
        raise ValueError("Provide a text `prompt`, `audio_bytes`, or `audio_path`.")
    return contents


def classify_request(
    prompt: str | None = None,
    *,
    audio_bytes: bytes | None = None,
    audio_path: str | Path | None = None,
    audio_mime_type: str = "audio/wav",
    api_key: str | None = None,
    model: str = DEFAULT_MODEL,
    client: genai.Client | None = None,
    memory: JarvisMemory | None = None,
    use_context: bool = True,
    bypass_safety_gate: bool = False,
) -> ActionPlan:
    mem = memory if memory is not None else get_memory()

    if prompt and prompt.strip() and audio_bytes is None and audio_path is None:
        alias = mem.get_alias(prompt)
        if alias is not None:
            return _apply_lock_gate(_plan_from_alias(prompt.strip(), alias))
        fast = _local_fast_path(prompt)
        if fast is not None:
            gated = fast if bypass_safety_gate else _apply_safety_gate(fast)
            return _apply_lock_gate(gated)

    # Resilient Offline Mode: handle local commands instantly, explain online limits cleanly
    if not is_online(timeout=1.2, cache_ttl=4.0):
        if prompt and prompt.strip():
            local_fb = _offline_fallback(prompt)
            if local_fb is not None:
                return local_fb if bypass_safety_gate else _apply_safety_gate(local_fb)
        return ActionPlan(
            thought="No internet connection detected; responded locally with zero API hang.",
            intent_type=IntentType.QUESTION,
            category=ActionCategory.GENERAL,
            actions=[],
            reply=OFFLINE_NOTICE,
            transcript=(prompt or "").strip(),
            confidence=1.0,
            route_mode="OFFLINE",
        )

    context_block = _build_context_block(mem, history_limit=18, prompt=prompt) if use_context else ""
    contents = _build_contents(prompt, audio_bytes, audio_path, audio_mime_type, context_block)

    try:
        genai_client = client or _create_client(api_key=api_key)
        response = genai_client.models.generate_content(
            model=model,
            contents=contents,
            config=types.GenerateContentConfig(
                system_instruction=_build_system_instruction(),
                response_mime_type="application/json",
                response_schema=ActionPlan,
                temperature=0.2,
            ),
        )
        if isinstance(response.parsed, ActionPlan):
            plan = response.parsed.model_copy(update={"route_mode": "GEMINI"})
        elif response.text:
            plan = ActionPlan.model_validate_json(response.text).model_copy(update={"route_mode": "GEMINI"})
        else:
            raise RuntimeError("Gemini returned an empty response.")
    except Exception:
        if prompt and prompt.strip():
            fallback = _offline_fallback(prompt)
            if fallback is not None:
                return fallback if bypass_safety_gate else _apply_safety_gate(fallback)
        raise

    gated_plan = plan if bypass_safety_gate else _apply_safety_gate(plan)
    return _apply_lock_gate(gated_plan)


def _execute_memory_action(step: ActionStep, memory: JarvisMemory) -> str:
    if step.intent == "save_fact":
        if len(step.targets) < 2:
            return "Error: save_fact requires a key and a value."
        memory.save_fact(step.targets[0], " ".join(step.targets[1:]))
        return f"Remembered, Master: {step.targets[0].replace('_', ' ')} = {' '.join(step.targets[1:])}."
    if step.intent == "delete_fact":
        if not step.targets:
            return "Error: delete_fact requires a key to forget."
        target = step.targets[0].strip().lower().replace(" ", "_")
        removed = memory.delete_fact(target)
        if not removed:
            # Fuzzy fallback: match substring against existing keys
            for existing_key in list(memory.get_all_facts().keys()):
                if target in existing_key or existing_key in target:
                    if memory.delete_fact(existing_key):
                        return f"Forgot '{existing_key.replace('_', ' ')}', Master."
            return f"No saved fact found for '{target.replace('_', ' ')}', Master."
        return f"Forgot '{target.replace('_', ' ')}', Master."
    if step.intent == "list_facts":
        facts = memory.get_all_facts()
        if not facts:
            return "I don't have any saved facts about you yet, Master."
        # Crisp spoken/displayed summary grouped cleanly
        summary_parts = [f"{k.replace('_', ' ')}: {v}" for k, v in facts.items()]
        return f"Here is what I remember about you, Master ({len(facts)} facts): " + " | ".join(summary_parts)
    return f"Error: Unsupported memory action '{step.intent}'."


def _self_correct_error(
    original_prompt: str,
    failed_plan: ActionPlan,
    error_message: str,
    *,
    api_key: str | None = None,
    model: str = DEFAULT_MODEL,
    client: genai.Client | None = None,
) -> ActionPlan | None:
    try:
        genai_client = client or _create_client(api_key=api_key)
        prompt = (
            f"Master asked: '{original_prompt}'\n"
            f"Planned actions: {json.dumps([a.model_dump() for a in failed_plan.actions])}\n"
            f"Execution returned error: {error_message}\n\n"
            "If there is a safe alternative tool call, return intent_type='command' with it. "
            "Otherwise return intent_type='question' with actions=[] and a concise suggestion in reply."
        )
        response = genai_client.models.generate_content(
            model=model,
            contents=prompt,
            config=types.GenerateContentConfig(
                system_instruction=_build_system_instruction(),
                response_mime_type="application/json",
                response_schema=ActionPlan,
                temperature=0.2,
            ),
        )
        if isinstance(response.parsed, ActionPlan):
            return response.parsed
        if response.text:
            return ActionPlan.model_validate_json(response.text)
    except Exception:
        return None
    return None


def _run_actions_list(
    actions: list[ActionStep],
    category: ActionCategory,
    memory: JarvisMemory,
    *,
    confirmed: bool = False,
) -> list[str]:
    actions_mod = _load_actions_module()
    results: list[str] = []
    for step in actions:
        if step.intent in {"save_fact", "delete_fact", "list_facts"}:
            results.append(_execute_memory_action(step, memory))
        else:
            payload: dict[str, Any] = {
                "category": category.value,
                "intent": step.intent,
                "targets": step.targets,
            }
            if confirmed:
                payload["_confirmed"] = True
            results.append(str(actions_mod.execute_action(payload)))
    return results


def execute_plan(
    plan: ActionPlan,
    *,
    memory: JarvisMemory | None = None,
    original_prompt: str = "",
    allow_self_correction: bool = True,
    api_key: str | None = None,
    model: str = DEFAULT_MODEL,
    client: genai.Client | None = None,
    confirmed: bool = False,
) -> str:
    mem = memory if memory is not None else get_memory()
    if plan.intent_type in (IntentType.CONFIRMATION_NEEDED, IntentType.CLARIFICATION):
        return plan.reply
    if plan.intent_type == IntentType.QUESTION and not plan.actions:
        reply = plan.reply or "Standing by, Master."
        return f"{reply}  {plan.follow_up}".strip() if plan.follow_up else reply
    if not plan.actions:
        reply = plan.reply or "Standing by, Master."
        return f"{reply}  {plan.follow_up}".strip() if plan.follow_up else reply

    step_results = _run_actions_list(plan.actions, plan.category, mem, confirmed=confirmed)
    has_error = any(r.lstrip().lower().startswith("error:") for r in step_results)

    if has_error and allow_self_correction and original_prompt.strip():
        err_summary = " | ".join(r for r in step_results if r.lstrip().lower().startswith("error:"))
        corrected = _self_correct_error(original_prompt, plan, err_summary, api_key=api_key, model=model, client=client)
        if corrected is not None:
            same_call = (
                len(corrected.actions) == 1
                and len(plan.actions) == 1
                and corrected.actions[0].intent == plan.actions[0].intent
                and corrected.actions[0].targets == plan.actions[0].targets
            )
            if corrected.actions and not same_call and corrected.intent_type in (IntentType.COMMAND, IntentType.MULTI_STEP):
                retry_results = _run_actions_list(corrected.actions, corrected.category, mem)
                return f"{err_summary} → Fallback: {' | '.join(retry_results)}"
            if corrected.reply:
                return f"{err_summary} — {corrected.reply}"

    joined = " | ".join(r for r in step_results if r)
    if len(step_results) == 1 and plan.actions[0].intent == "get_system_stats":
        out = f"{joined} | {plan.reply}" if plan.reply else joined
    else:
        out = joined or plan.reply
    if plan.follow_up:
        out = f"{out} ({plan.follow_up})"
    return out


def execute_confirmed_plan(plan: ActionPlan, *, memory: JarvisMemory | None = None) -> str:
    approved = plan.model_copy(
        update={"intent_type": IntentType.MULTI_STEP if len(plan.actions) > 1 else IntentType.COMMAND}
    )
    return execute_plan(approved, memory=memory, allow_self_correction=False, confirmed=True)


def process_request(
    prompt: str | None = None,
    *,
    audio_bytes: bytes | None = None,
    audio_path: str | Path | None = None,
    audio_mime_type: str = "audio/wav",
    api_key: str | None = None,
    model: str = DEFAULT_MODEL,
    client: genai.Client | None = None,
    memory: JarvisMemory | None = None,
    log_to_memory: bool = True,
) -> tuple[ActionPlan, str]:
    mem = memory if memory is not None else get_memory()
    plan = classify_request(
        prompt,
        audio_bytes=audio_bytes,
        audio_path=audio_path,
        audio_mime_type=audio_mime_type,
        api_key=api_key,
        model=model,
        client=client,
        memory=mem,
    )
    status_msg = execute_plan(
        plan,
        memory=mem,
        original_prompt=(prompt or plan.transcript or ""),
        api_key=api_key,
        model=model,
        client=client,
    )
    if log_to_memory and plan.intent_type != IntentType.CONFIRMATION_NEEDED:
        user_txt = (prompt or plan.transcript or "<voice>").strip()
        row_status = "error" if status_msg.lstrip().lower().startswith("error:") else "ok"
        mem.log_command(user_txt, plan.model_dump(), status_msg, status=row_status)
    return plan, status_msg
