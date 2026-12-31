"""Persistent SQLite memory for JarvisCore v9.0.

Stores local state in `data/jarvis.db` using Python's built-in `sqlite3`:
- `commands`: execution history (used for LOG drawer + lean 6-turn context window)
- `preferences`: UI/voice key-value settings (theme, opacity, orb coordinates)
- `aliases`: custom user macro shortcuts
- `facts`: long-term remembered Master preferences & environment (auto-seeded once)
"""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from core.paths import get_db_path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB_PATH = get_db_path()

DEFAULT_PREFERENCES: dict[str, str] = {
    "theme": "gold",
    "voice_enabled": "true",
    "wake_word_enabled": "false",
    "clap_enabled": "false",
    "clap_threshold": "0.35",
    "spin_speed": "1.0",
    "orb_size": "medium",
    "core_shape": "sphere",
    "motion_paused": "false",
    "speech_rate": "175",
    "hud_opacity": "0.95",
    "window_pos_x": "",
    "window_pos_y": "",
    "orb_pos_x": "",
    "orb_pos_y": "",
}

DEFAULT_ALIASES: dict[str, dict[str, Any]] = {
    "study mode": {
        "category": "OS Control",
        "actions": [
            {"intent": "open_app", "targets": ["vscode"]},
            {"intent": "set_volume", "targets": ["20%"]},
        ],
        "summary": "Activated study mode: opened VS Code and set volume to 20%.",
    },
    "gaming mode": {
        "category": "OS Control",
        "actions": [
            {"intent": "close_app", "targets": ["chrome"]},
            {"intent": "set_volume", "targets": ["70%"]},
        ],
        "summary": "Activated gaming mode: closed Chrome and set volume to 70%.",
    },
}

INITIAL_MASTER_FACTS: dict[str, str] = {
    "user_title": "Master",
    "pc_os": "Windows 10",
    "pc_cpu": "Intel Core i5-7500 (7th gen)",
    "pc_gpu": "Intel HD Graphics 630 (integrated, no dedicated GPU)",
    "pc_ram": "8 GB DDR4",
    "pc_storage": "256 GB Foxin SSD",
    "preferred_ui_theme": "Dark mode / obsidian / frosted Liquid Glass with cyan, crimson, or gold accents",
    "tts_voice": "edge-tts en-GB-RyanNeural",
    "primary_tools": "Python (PySide6, MPV, SQLite), Godot, VS Code, Chrome, CapCut, After Effects",
    "active_projects": "JarvisCore, Anime Nexus, EmuHub, Forest Focus, SHERU BHAI 3D",
    "content_channels": "GAMESTALGIC (gaming), S U K U N A (anime edits), @CarExplained-w (cars)",
    "favorite_games": "Subnautica, Minecraft (GAMESTALGIC SMP), NFS Most Wanted 2005, Resident Evil 4, Tekken 1-6, Mech Arena",
    "interests": "Automotive engineering (BMW E46 M3 GTR, Koenigsegg Jesko Absolut), anime (Jujutsu Kaisen, Code Geass, Bleach, Solo Leveling), phonk music, retro emulation",
    "hardware_prefs": "Desktop PC + tablet over gaming laptop, 2K 1440p monitor preference, right-handed ergonomic mouse",
}


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


class JarvisMemory:
    """Thread-safe local SQLite store for history, prefs, aliases, and Master facts."""

    def __init__(self, db_path: str | Path = DEFAULT_DB_PATH) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(
            str(self.db_path),
            check_same_thread=False,
            timeout=5.0,
        )
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA busy_timeout=3000;")
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS commands (
                    id          INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp   TEXT NOT NULL,
                    user_input  TEXT NOT NULL,
                    intent_json TEXT NOT NULL,
                    result      TEXT NOT NULL,
                    status      TEXT NOT NULL DEFAULT 'ok'
                );

                CREATE TABLE IF NOT EXISTS preferences (
                    key   TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS aliases (
                    trigger     TEXT PRIMARY KEY,
                    action_plan TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS facts (
                    id         INTEGER PRIMARY KEY AUTOINCREMENT,
                    key        TEXT UNIQUE NOT NULL,
                    value      TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )
            for key, value in DEFAULT_PREFERENCES.items():
                self._conn.execute(
                    "INSERT OR IGNORE INTO preferences (key, value) VALUES (?, ?)",
                    (key, value),
                )
            for trigger, plan in DEFAULT_ALIASES.items():
                self._conn.execute(
                    "INSERT OR IGNORE INTO aliases (trigger, action_plan) VALUES (?, ?)",
                    (trigger.strip().lower(), json.dumps(plan)),
                )
            self._conn.commit()
        self.seed_initial_facts()

    def seed_initial_facts(self) -> int:
        """One-time idempotent preload of Master's environment & preferences.

        Uses `INSERT OR IGNORE` so user edits are never overwritten and
        duplicate rows are never created. Returns count of newly inserted rows.
        """
        added = 0
        now = _now_iso()
        with self._lock:
            for key, value in INITIAL_MASTER_FACTS.items():
                norm_key = key.strip().lower().replace(" ", "_")
                cursor = self._conn.execute(
                    "INSERT OR IGNORE INTO facts (key, value, updated_at) VALUES (?, ?, ?)",
                    (norm_key, str(value).strip(), now),
                )
                if cursor.rowcount and cursor.rowcount > 0:
                    added += 1
            self._conn.commit()
        return added

    # ── Command History ──────────────────────────────────────────────────

    def log_command(
        self,
        user_input: str,
        intent_json: str | dict[str, Any] | list[Any],
        result: str,
        status: str = "ok",
    ) -> int:
        serialized = intent_json if isinstance(intent_json, str) else json.dumps(intent_json)
        with self._lock:
            cursor = self._conn.execute(
                """
                INSERT INTO commands (timestamp, user_input, intent_json, result, status)
                VALUES (?, ?, ?, ?, ?)
                """,
                (_now_iso(), user_input.strip(), serialized, str(result), str(status)),
            )
            self._conn.commit()
            return int(cursor.lastrowid or 0)

    def get_recent_history(self, limit: int = 20) -> list[dict[str, Any]]:
        safe_limit = max(1, min(int(limit), 200))
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT id, timestamp, user_input, intent_json, result, status
                FROM commands
                ORDER BY id DESC
                LIMIT ?
                """,
                (safe_limit,),
            ).fetchall()
        return [dict(row) for row in rows]

    def get_context_history(self, limit: int = 18) -> list[dict[str, Any]]:
        rows = self.get_recent_history(limit=limit)
        rows.reverse()
        return rows

    def clear_commands(self) -> int:
        """Clear rolling conversation history only (never touches permanent facts/aliases)."""
        with self._lock:
            cur = self._conn.execute("DELETE FROM commands")
            self._conn.commit()
            return int(cur.rowcount or 0)

    # ── Preferences ──────────────────────────────────────────────────────

    def get_pref(self, key: str, default: Any = None) -> Any:
        with self._lock:
            row = self._conn.execute(
                "SELECT value FROM preferences WHERE key = ?",
                (key,),
            ).fetchone()
        if row is None:
            return default
        raw = row["value"]
        if isinstance(default, bool):
            return str(raw).strip().lower() in ("1", "true", "yes", "on")
        if isinstance(default, int):
            try:
                return int(float(raw))
            except (TypeError, ValueError):
                return default
        if isinstance(default, float):
            try:
                return float(raw)
            except (TypeError, ValueError):
                return default
        return raw

    def set_pref(self, key: str, value: Any) -> None:
        serialized = ("true" if value else "false") if isinstance(value, bool) else str(value)
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO preferences (key, value) VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                (key, serialized),
            )
            self._conn.commit()

    # ── Aliases / Macros ─────────────────────────────────────────────────

    def save_alias(
        self,
        trigger: str,
        action_plan: dict[str, Any] | list[dict[str, Any]] | str,
    ) -> None:
        normalized = trigger.strip().lower()
        if not normalized:
            raise ValueError("Alias trigger cannot be empty.")
        if isinstance(action_plan, str):
            serialized = action_plan
        elif isinstance(action_plan, list):
            serialized = json.dumps({"category": "OS Control", "actions": action_plan})
        else:
            serialized = json.dumps(action_plan)
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO aliases (trigger, action_plan) VALUES (?, ?)
                ON CONFLICT(trigger) DO UPDATE SET action_plan = excluded.action_plan
                """,
                (normalized, serialized),
            )
            self._conn.commit()

    def get_alias(self, trigger: str) -> dict[str, Any] | None:
        normalized = trigger.strip().lower()
        if not normalized:
            return None
        with self._lock:
            row = self._conn.execute(
                "SELECT action_plan FROM aliases WHERE trigger = ?",
                (normalized,),
            ).fetchone()
        if row is None:
            return None
        try:
            parsed = json.loads(row["action_plan"])
            if isinstance(parsed, dict):
                return parsed
            if isinstance(parsed, list):
                return {"category": "OS Control", "actions": parsed}
            return None
        except json.JSONDecodeError:
            return None

    def list_aliases(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT trigger, action_plan FROM aliases ORDER BY trigger ASC"
            ).fetchall()
        out: dict[str, dict[str, Any]] = {}
        for row in rows:
            try:
                parsed = json.loads(row["action_plan"])
                if isinstance(parsed, dict):
                    out[row["trigger"]] = parsed
            except json.JSONDecodeError:
                continue
        return out

    # ── Long-Term Master Facts ───────────────────────────────────────────

    def save_fact(self, key: str, value: Any) -> None:
        norm_key = key.strip().lower().replace(" ", "_")
        if not norm_key:
            raise ValueError("Fact key cannot be empty.")
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO facts (key, value, updated_at) VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value = excluded.value,
                    updated_at = excluded.updated_at
                """,
                (norm_key, str(value).strip(), _now_iso()),
            )
            self._conn.commit()

    def get_all_facts(self) -> dict[str, str]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT key, value FROM facts ORDER BY key ASC"
            ).fetchall()
        return {str(row["key"]): str(row["value"]) for row in rows}

    def delete_fact(self, key: str) -> bool:
        norm_key = key.strip().lower().replace(" ", "_")
        if not norm_key:
            return False
        with self._lock:
            cursor = self._conn.execute(
                "DELETE FROM facts WHERE key = ?",
                (norm_key,),
            )
            self._conn.commit()
            return (cursor.rowcount or 0) > 0

    def close(self) -> None:
        with self._lock:
            self._conn.close()


_DEFAULT_MEMORY: JarvisMemory | None = None
_DEFAULT_MEMORY_LOCK = threading.Lock()


def get_memory(db_path: str | Path | None = None) -> JarvisMemory:
    if db_path is not None:
        return JarvisMemory(db_path=db_path)
    global _DEFAULT_MEMORY
    with _DEFAULT_MEMORY_LOCK:
        if _DEFAULT_MEMORY is None:
            _DEFAULT_MEMORY = JarvisMemory(DEFAULT_DB_PATH)
        return _DEFAULT_MEMORY
