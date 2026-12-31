"""Expanded Windows 10 action executor for JarvisCore v2.0.

Uses lightweight libraries (`psutil`, `pycaw`/`comtypes`, `subprocess`,
`webbrowser`, native Win32 `ctypes` calls, and `pyautogui`/`Pillow` for
screenshots) tuned for low overhead on an Intel Core i5-7500 with 8GB RAM.

Note: This directory is named `os/` and intentionally has no `__init__.py` so it
does not shadow Python's built-in `os` module. Load it with
`importlib.util.spec_from_file_location` (see `core/brain.py`).
"""

from __future__ import annotations

import ast
import ctypes
from fractions import Fraction
import math
import operator
import os
import re
import shutil
import subprocess
import threading
import time
import webbrowser
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus, urlparse
from urllib.request import Request, urlopen

import psutil

try:
    import comtypes
    from ctypes import POINTER, cast
    from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume
except ImportError:  # pragma: no cover - optional fallback path
    comtypes = None  # type: ignore[assignment]
    POINTER = None  # type: ignore[assignment]
    cast = None  # type: ignore[assignment]
    AudioUtilities = None  # type: ignore[assignment]
    IAudioEndpointVolume = None  # type: ignore[assignment]

_MEDIA_VK_CODES: dict[str, int] = {
    "play_pause": 0xB3,  # VK_MEDIA_PLAY_PAUSE
    "next": 0xB0,        # VK_MEDIA_NEXT_TRACK
    "prev": 0xB1,        # VK_MEDIA_PREV_TRACK
    "stop": 0xB2,        # VK_MEDIA_STOP
    "mute": 0xAD,        # VK_VOLUME_MUTE
}

_PYAUTOGUI_KEYS: dict[str, str] = {
    "play_pause": "playpause",
    "next": "nexttrack",
    "prev": "prevtrack",
    "stop": "stop",
    "mute": "volumemute",
}

_KEYEVENTF_KEYUP = 0x0002

# Machine-readable tool manifest injected into Gemini's system prompt
TOOL_MANIFEST: list[dict[str, Any]] = [
    {
        "intent": "set_volume",
        "targets": ["level: string integer '0'-'100' (e.g. '30%')"],
        "description": "Set Windows master volume to an absolute percentage (0-100).",
        "example": {"intent": "set_volume", "targets": ["35%"]},
    },
    {
        "intent": "adjust_volume",
        "targets": ["delta: signed integer string (e.g. '+15' or '-10')"],
        "description": "Adjust master volume relatively up or down.",
        "example": {"intent": "adjust_volume", "targets": ["+15"]},
    },
    {
        "intent": "open_app",
        "targets": ["app_name: Chrome, Edge, Notepad, VS Code, File Explorer, Calculator, Paint, CMD, PowerShell, Terminal, Task Manager, Settings, Spotify, or full file path"],
        "description": "Launch a Windows desktop app or existing path safely.",
        "example": {"intent": "open_app", "targets": ["vscode"]},
    },
    {
        "intent": "close_app",
        "targets": ["app_name: friendly name or .exe (protected OS processes cannot be closed)"],
        "description": "Safely terminate running process(es) by name.",
        "destructive": True,
        "example": {"intent": "close_app", "targets": ["chrome"]},
    },
    {
        "intent": "open_url",
        "targets": ["url: http/https URL or domain (e.g. 'https://youtube.com')"],
        "description": "Open a website in the default browser.",
        "example": {"intent": "open_url", "targets": ["https://github.com"]},
    },
    {
        "intent": "search_web",
        "targets": ["query: search terms", "engine (optional): 'google' or 'youtube'"],
        "description": "Open default browser to Google or YouTube search results.",
        "example": {"intent": "search_web", "targets": ["lofi hip hop", "youtube"]},
    },
    {
        "intent": "take_screenshot",
        "targets": [],
        "description": "Capture a timestamped PNG screenshot to ~/Pictures/JarvisCore/.",
        "example": {"intent": "take_screenshot", "targets": []},
    },
    {
        "intent": "lock_pc",
        "targets": [],
        "description": "Lock the Windows 10 workstation immediately.",
        "destructive": True,
        "example": {"intent": "lock_pc", "targets": []},
    },
    {
        "intent": "get_system_stats",
        "targets": [],
        "description": "Read current CPU %, RAM %, disk space, and system uptime.",
        "example": {"intent": "get_system_stats", "targets": []},
    },
    {
        "intent": "play_pause",
        "targets": [],
        "description": "Toggle active media playback (play/pause).",
        "example": {"intent": "play_pause", "targets": []},
    },
    {
        "intent": "next",
        "targets": [],
        "description": "Skip to the next media track.",
        "example": {"intent": "next", "targets": []},
    },
    {
        "intent": "prev",
        "targets": [],
        "description": "Return to the previous media track.",
        "example": {"intent": "prev", "targets": []},
    },
    {
        "intent": "mute",
        "targets": [],
        "description": "Toggle system audio mute on/off.",
        "example": {"intent": "mute", "targets": []},
    },
    {
        "intent": "save_fact",
        "targets": ["key: snake_case fact name (e.g. 'preferred_browser')", "value: fact value (e.g. 'Chrome')"],
        "description": "Persist a long-term user preference/habit in SQLite memory.",
        "example": {"intent": "save_fact", "targets": ["preferred_browser", "Chrome"]},
    },
    {
        "intent": "delete_fact",
        "targets": ["key: snake_case fact name to forget"],
        "description": "Remove a remembered user fact from SQLite memory.",
        "example": {"intent": "delete_fact", "targets": ["preferred_browser"]},
    },
    {
        "intent": "write_in_notepad",
        "targets": ["text: full generated text/notes to write", "save_path (optional): filename or path (defaults to ~/Desktop if filename only)"],
        "description": "Write text reliably into Notepad. If save_path is given, saves to file first then opens Notepad with it; otherwise launches/focuses Notepad and pastes via clipboard.",
        "example": {"intent": "write_in_notepad", "targets": ["1. Write tests\n2. Commit changes", "coding_checklist.txt"]},
    },
    {
        "intent": "type_text",
        "targets": ["text: text to type or paste into the active window", "press_enter (optional): 'true' or 'false'"],
        "description": "Type short text directly or paste longer/multi-line text via clipboard into whichever window currently has focus.",
        "example": {"intent": "type_text", "targets": ["Hello world!", "true"]},
    },
    {
        "intent": "press_hotkey",
        "targets": ["keys: one key per target item, e.g. ['ctrl', 's'] or ['alt', 'f4']"],
        "description": "Press a keyboard shortcut safely in the active window (e.g. ctrl+s, ctrl+a, ctrl+shift+n, enter, alt+f4).",
        "destructive_combos": ["alt+f4"],
        "example": {"intent": "press_hotkey", "targets": ["ctrl", "s"]},
    },
    {
        "intent": "focus_window",
        "targets": ["title_keyword: partial window title (e.g. 'Notepad', 'Chrome', 'VS Code')"],
        "description": "Bring an already-open application window to the foreground.",
        "example": {"intent": "focus_window", "targets": ["Notepad"]},
    },
    {
        "intent": "create_file",
        "targets": ["path: target file path or filename (defaults to ~/Desktop if filename only)", "content: full file contents"],
        "description": "Create or overwrite a text/code/markdown file safely and return the saved path.",
        "example": {"intent": "create_file", "targets": ["~/Documents/notes.md", "# Notes\n- Item 1"]},
    },
    {
        "intent": "read_clipboard",
        "targets": [],
        "description": "Read the current text contents of the Windows clipboard.",
        "example": {"intent": "read_clipboard", "targets": []},
    },
    {
        "intent": "set_clipboard",
        "targets": ["text: text to copy to the Windows clipboard"],
        "description": "Copy text to the Windows clipboard so the user can paste it anywhere.",
        "example": {"intent": "set_clipboard", "targets": ["Copied from JarvisCore"]},
    },
    {
        "intent": "play_youtube",
        "targets": ["query: song, video, or channel name to play on YouTube"],
        "description": "Find the first matching YouTube video and open/auto-play it directly in the default browser (falls back to search page).",
        "example": {"intent": "play_youtube", "targets": ["lofi hip hop radio"]},
    },
    {
        "intent": "open_local_media",
        "targets": ["query: partial filename to search in Videos, Downloads, and Desktop"],
        "description": "Locate a matching local video or audio file (.mp4, .mkv, .avi, .mov, .mp3, .wav, .flac) and open it with mpv or default player.",
        "example": {"intent": "open_local_media", "targets": ["vacation"]},
    },
    {
        "intent": "run_windows_command",
        "targets": ["command: clean one-line PowerShell or CMD command", "shell (optional): 'powershell' or 'cmd'"],
        "description": "General-purpose Windows 10 command executor for any task without a dedicated tool (e.g. battery, network IP, listing files, creating folders, ms-settings pages). Destructive commands automatically require confirmation.",
        "example": {"intent": "run_windows_command", "targets": ["Get-NetIPAddress -AddressFamily IPv4 | Select-Object -ExpandProperty IPAddress", "powershell"]},
    },
    {
        "intent": "press_key",
        "targets": ["key: single key name (e.g. 'g', 'enter', 'space', 'esc', 'tab', 'f5', 'up', 'down', 'left', 'right')", "presses (optional): integer count, default '1'", "mode (optional): 'desktop' (default, best for Chrome/browsers/apps) or 'game' (DirectInput scan codes)"],
        "description": "Auto-restores focus to the previous window and presses a key using standard virtual-key events (desktop/browser) or DirectInput scan codes (games).",
        "example": {"intent": "press_key", "targets": ["g", "1", "desktop"]},
    },
    {
        "intent": "hold_key",
        "targets": ["key: key name to hold (e.g. 'w', 'shift', 'space')", "duration (optional): seconds to hold (max 10s, default '1.0')"],
        "description": "Hold a key down for a specified duration (clamped 0.05-10s) then release it — ideal for games.",
        "example": {"intent": "hold_key", "targets": ["w", "2.0"]},
    },
    {
        "intent": "release_key",
        "targets": ["key: key name to release"],
        "description": "Explicitly release a held key.",
        "example": {"intent": "release_key", "targets": ["w"]},
    },
    {
        "intent": "press_sequence",
        "targets": ["keys: ordered keys to tap sequentially (e.g. ['g', 'e', 'space'])"],
        "description": "Tap a sequence of keys one after another with short spacing.",
        "example": {"intent": "press_sequence", "targets": ["g", "e", "space"]},
    },
    {
        "intent": "manage_window",
        "targets": ["action: 'minimize', 'maximize', 'restore', 'snap_left', 'snap_right', or 'switch_to'", "title (optional): partial window title (defaults to active window)"],
        "description": "Manage desktop windows (minimize, maximize, restore, snap left/right half of screen, or switch focus).",
        "example": {"intent": "manage_window", "targets": ["snap_left", "Notepad"]},
    },
    {
        "intent": "set_timer",
        "targets": ["seconds: positive integer duration in seconds", "label (optional): short reminder label"],
        "description": "Start a non-blocking background timer that shows a HUD/desktop alert and speaks a TTS reminder when done.",
        "example": {"intent": "set_timer", "targets": ["300", "Take a break"]},
    },
    {
        "intent": "shutdown_jarvis",
        "targets": [],
        "description": "Gracefully close the JarvisCore assistant application itself (NOT the Windows PC).",
        "example": {"intent": "shutdown_jarvis", "targets": []},
    },
    {
        "intent": "read_text",
        "targets": ["text: exact full paragraph or text to read aloud verbatim (omit or pass 'clipboard' to read the Windows clipboard)"],
        "description": "Read the provided text or clipboard aloud verbatim, word-for-word, without summarizing or truncating.",
        "example": {"intent": "read_text", "targets": ["clipboard"]},
    },
    {
        "intent": "stop_speaking",
        "targets": [],
        "description": "Immediately stop any active speech or paragraph reading.",
        "example": {"intent": "stop_speaking", "targets": []},
    },
    {
        "intent": "calculate",
        "targets": ["expression: math expression or natural phrasing (e.g. '25% of 480', 'sqrt(144)', '45 * 18')"],
        "description": "Exact safe local AST math evaluator supporting arithmetic, percentages, powers, trig, logs, factorials, and simplified fractions.",
        "example": {"intent": "calculate", "targets": ["25% of 480"]},
    },
    {
        "intent": "find_files",
        "targets": ["query: partial filename to search for", "search_root (optional): drive/folder e.g. 'Desktop', 'D:\\'", "extension (optional): e.g. '.py' or 'pdf'"],
        "description": "Fast case-insensitive file search across PC drives or a specified folder.",
        "example": {"intent": "find_files", "targets": ["notes", "Desktop", ".txt"]},
    },
    {
        "intent": "read_file",
        "targets": ["path: full path or folder-relative path like 'Desktop/notes.txt'"],
        "description": "Read text/code/markdown/csv/json/log files cleanly (up to 6000 chars).",
        "example": {"intent": "read_file", "targets": ["Desktop/notes.txt"]},
    },
    {
        "intent": "file_operation",
        "targets": ["operation: 'move', 'copy', 'rename', 'make_dir', 'zip', 'unzip', 'open_in_explorer', or 'delete'", "src: source path", "dst (optional): destination path or new name"],
        "description": "Perform file/folder management operations across any PC drive.",
        "example": {"intent": "file_operation", "targets": ["make_dir", "Desktop/NewProject"]},
    },
    {
        "intent": "list_drives_and_folders",
        "targets": ["path (optional): omit to list all Windows drives with free/total space, or pass a folder path to list its contents"],
        "description": "List available drives or inspect contents of any folder.",
        "example": {"intent": "list_drives_and_folders", "targets": []},
    },
    {
        "intent": "open_file",
        "targets": ["path: full or folder-relative path to open with default Windows app"],
        "description": "Open any file on the PC using its associated Windows application.",
        "example": {"intent": "open_file", "targets": ["Desktop/report.pdf"]},
    },
    {
        "intent": "analyze_screen",
        "targets": ["question: what to inspect, read, fix, or explain on the current screen"],
        "description": "Temporarily hide the Jarvis HUD, capture a lightweight JPEG screenshot (max 1280px wide), restore the HUD immediately, and analyze the screen with Gemini Vision.",
        "example": {"intent": "analyze_screen", "targets": ["Read the error message on screen and explain how to fix it."]},
    },
    {
        "intent": "summarize_last_search",
        "targets": ["instruction (optional): specific focus or question about the last searched topic"],
        "description": "Fetch readable body text from the top 2-3 URLs of the most recent web search, analyze via Gemini (or cached snippets when offline), and display the structured summary inside the sideways panel.",
        "example": {"intent": "summarize_last_search", "targets": ["Give me key specs and top speed"]},
    },
    {
        "intent": "navigate_in_current_tab",
        "targets": ["url_or_query: URL or search text", "mode (optional): 'url', 'youtube_search', or 'google_search'", "new_tab (optional): 'true' only if Master explicitly asked for a new tab"],
        "description": "Reuse the currently open Chrome/Edge/YouTube tab (Ctrl+L -> paste -> Enter) instead of spawning duplicate tabs.",
        "example": {"intent": "navigate_in_current_tab", "targets": ["https://www.youtube.com/shorts", "url"]},
    },
    {
        "intent": "search_youtube",
        "targets": ["query: YouTube search terms", "new_tab (optional): 'true' only if explicitly asked"],
        "description": "Search YouTube inside the current browser tab (reuses existing tab by default).",
        "example": {"intent": "search_youtube", "targets": ["BMW E46 M3 GTR sound"]},
    },
    {
        "intent": "browser_action",
        "targets": ["action: 'next_short', 'prev_short', 'scroll_down', 'scroll_up', 'back', or 'forward'"],
        "description": "Focus the active browser window and scroll Shorts/feed or navigate back/forward.",
        "example": {"intent": "browser_action", "targets": ["next_short"]},
    },
    {
        "intent": "update_ui",
        "targets": [
            "command: 'shape', 'freeze', 'unfreeze', 'motion_paused', 'theme', 'color', 'fullscreen', 'expand', 'orb', 'minimize', 'toggle_log', 'show_log', 'hide_log', 'toggle_telemetry', 'toggle_wake', 'toggle_clap', 'spin_speed', 'orb_size', 'show_result', 'hide_result', or 'pin_result'",
            "value (optional): shape ('sphere'/'cube'/'pyramid'/'diamond'/'hexagon'/'circle'/'star'), theme/color name or '#RRGGBB' hex, speed ('slow_motion'/'slow'/'normal'/'fast'/'turbo'/'0.1'-'3.0'), size ('small'/'medium'/'large'), or 'true'/'false'",
        ],
        "description": "Live-morph JarvisCore's 3D geometry shape, freeze/resume motion, theme/color, window mode, ring spin speed, orb size, telemetry, log drawer, wake/clap toggles, or result panels.",
        "example": {"intent": "update_ui", "targets": ["shape", "cube"]},
    },
    {
        "intent": "set_brightness",
        "targets": ["level: integer percentage '0'-'100'"],
        "description": "Set Windows display brightness (0-100%) via screen-brightness-control or WMI (fails gracefully if desktop monitor lacks DDC/CI).",
        "example": {"intent": "set_brightness", "targets": ["70"]},
    },
    {
        "intent": "adjust_brightness",
        "targets": ["delta: signed integer string (e.g. '+15' or '-15')"],
        "description": "Adjust display brightness relatively up or down.",
        "example": {"intent": "adjust_brightness", "targets": ["+15"]},
    },
    {
        "intent": "toggle_network",
        "targets": ["target: 'wifi' or 'bluetooth'", "state: 'on' or 'off'"],
        "description": "Enable/disable Wi-Fi or Bluetooth adapter via PowerShell (opens exact ms-settings page if admin rights are required).",
        "example": {"intent": "toggle_network", "targets": ["wifi", "off"]},
    },
    {
        "intent": "power_action",
        "targets": ["action: 'lock', 'sleep', 'hibernate', 'restart', 'shutdown_pc', 'sign_out', or 'empty_recycle_bin'"],
        "description": "Windows power & session control (restart/shutdown_pc/sign_out require explicit confirmation; use shutdown_jarvis to close only JarvisCore).",
        "example": {"intent": "power_action", "targets": ["lock"]},
    },
    {
        "intent": "mouse_action",
        "targets": ["action: 'click', 'double_click', 'right_click', 'scroll_up', 'scroll_down', or 'move_to'", "arg1 (optional): scroll clicks or X coord", "arg2 (optional): Y coord"],
        "description": "Universal Win32 mouse click, right-click, double-click, wheel scroll, and cursor move.",
        "example": {"intent": "mouse_action", "targets": ["scroll_down", "5"]},
    },
    {
        "intent": "list_heavy_apps",
        "targets": ["top_n (optional): number of heavy apps to list (default '5')"],
        "description": "List top RAM/CPU-hungry non-system processes ready to terminate with close_app.",
        "example": {"intent": "list_heavy_apps", "targets": ["5"]},
    },
    {
        "intent": "free_ram",
        "targets": [],
        "description": "Report top RAM-hungry non-system apps and current free memory so Master can close them quickly.",
        "example": {"intent": "free_ram", "targets": []},
    },
    {
        "intent": "admin_status",
        "targets": [],
        "description": "Report whether JarvisCore is currently running with Windows Administrator privileges.",
        "example": {"intent": "admin_status", "targets": []},
    },
    {
        "intent": "relaunch_as_admin",
        "targets": [],
        "description": "Request official Windows UAC elevation to relaunch JarvisCore as Administrator (requires confirmation).",
        "example": {"intent": "relaunch_as_admin", "targets": []},
    },
    {
        "intent": "winget_app",
        "targets": ["action: 'search', 'install', 'uninstall', 'upgrade', or 'list'", "app (optional): app name or package ID (omit or 'all' for upgrade-all)"],
        "description": "Install, uninstall, search, list, or upgrade Windows apps via winget (uninstall requires confirmation).",
        "example": {"intent": "winget_app", "targets": ["install", "7zip"]},
    },
    {
        "intent": "manage_service",
        "targets": ["action: 'list', 'status', 'start', 'stop', or 'restart'", "name (optional): Windows service name"],
        "description": "Inspect, start, stop, or restart Windows services (stop/restart requires confirmation).",
        "example": {"intent": "manage_service", "targets": ["status", "Spooler"]},
    },
    {
        "intent": "manage_startup_app",
        "targets": ["action: 'list', 'disable', or 'remove'", "name (optional): startup entry name"],
        "description": "List Windows startup apps (HKCU/HKLM Run + Startup folder) or remove an entry (confirmation required).",
        "example": {"intent": "manage_startup_app", "targets": ["list"]},
    },
    {
        "intent": "network_diagnostics",
        "targets": ["target (optional): host to ping (default '1.1.1.1')"],
        "description": "Run local IP, active adapter link speed, DNS, public IP, and ping latency diagnostics.",
        "example": {"intent": "network_diagnostics", "targets": ["1.1.1.1"]},
    },
    {
        "intent": "scheduled_task",
        "targets": ["action: 'list', 'run', 'disable', or 'delete'", "name (optional): task name"],
        "description": "List, run, disable, or delete Windows Scheduled Tasks (disable/delete requires confirmation).",
        "example": {"intent": "scheduled_task", "targets": ["list"]},
    },
    {
        "intent": "list_ui_elements",
        "targets": ["window_title (optional): partial window title (defaults to active external window)"],
        "description": "List clickable UI Automation buttons, links, tabs, and menu items in the active Windows app.",
        "example": {"intent": "list_ui_elements", "targets": []},
    },
    {
        "intent": "click_ui_element",
        "targets": ["name: exact or partial button/link/menu/tab name", "window_title (optional): target window title"],
        "description": "Locate a named UI control via Windows UI Automation and invoke or click its center directly.",
        "example": {"intent": "click_ui_element", "targets": ["Save"]},
    },
    {
        "intent": "generate_briefing",
        "targets": [],
        "description": "Generate a crisp J.A.R.V.I.S. executive status briefing (date/time, vitals, privilege level, top app, connectivity, memory count).",
        "example": {"intent": "generate_briefing", "targets": []},
    },
    {
        "intent": "run_protocol",
        "targets": ["protocol: 'gaming', 'coding', 'movie', 'work', 'clean_house', or 'normal'"],
        "description": "Execute a multi-step Stark protocol (adjusts HUD theme/shape/mode, volume, cleanup, and status readout).",
        "example": {"intent": "run_protocol", "targets": ["coding"]},
    },
    {
        "intent": "show_in_panel",
        "targets": ["title: short panel header (e.g. 'PYTHON GUIDE', 'ESSAY', 'REPORT')", "content: full richly formatted Markdown text (headings, bold, bullets, code blocks, tables)"],
        "description": "Explicitly display rich formatted information, reports, essays, guides, code, or tables inside JarvisCore's Master Result Panel.",
        "example": {"intent": "show_in_panel", "targets": ["SUMMARY", "## Key Points\n- **Item 1**: Details"]},
    },
    {
        "intent": "toolbox",
        "targets": [
            "tool_name: one of format_text, analyze_text, write_document, extract_urls, extract_emails, extract_numbers, sort_lines, deduplicate_lines, reverse_text, word_frequency, slugify, camel_to_snake, snake_to_camel, lorem_ipsum, format_json, minify_json, base64_encode, base64_decode, url_encode, url_decode, hash_text, generate_uuid, generate_password, diff_texts, regex_test, count_code_lines, git_status, port_check, quick_note, list_notes, search_notes, delete_note, add_todo, list_todos, complete_todo, clear_todos, world_time, date_diff, add_days, stopwatch_start, stopwatch_stop, convert_unit, number_base, stats_summary, prime_check, factorize, coin_flip, roll_dice, random_number, pick_random, bmi_calc, percentage_change, compound_interest, loan_emi, folder_size, find_large_files, gpu_info, battery_info, system_specs, clear_user_temp, flush_dns, list_open_windows, quick_site",
            "args...: ordered string arguments for the chosen utility",
        ],
        "description": "Run any of 63 built-in offline writing, formatting, developer, crypto, notes, to-do, world clock, unit/math/finance, and Windows diagnostic utilities.",
        "example": {"intent": "toolbox", "targets": ["convert_unit", "100", "km", "miles"]},
    },
    {
        "intent": "schedule_timed_task",
        "targets": [
            "mode: 'delayed', 'write', 'list', 'cancel', or 'cancel_all'",
            "arg1: command text / writing topic / task ID",
            "arg2 (optional): duration string like '5 seconds', '10 minutes', or '1 hour'",
        ],
        "description": "Schedule a delayed one-shot command or a duration writing session (streams Markdown sections into ~/Documents/JarvisCore_Drafts/). Never auto-unlocks Windows Lock Screen.",
        "example": {"intent": "schedule_timed_task", "targets": ["write", "space exploration", "1 hour"]},
    },
    {
        "intent": "check_updates",
        "targets": [],
        "description": "Scan GitHub Releases (if GITHUB_REPO configured) and PyPI for newer versions of JarvisCore and core dependencies.",
        "example": {"intent": "check_updates", "targets": []},
    },
]

APP_LAUNCH_MAP: dict[str, str] = {
    "chrome": "chrome",
    "google chrome": "chrome",
    "edge": "msedge",
    "microsoft edge": "msedge",
    "notepad": "notepad.exe",
    "vscode": "code",
    "vs code": "code",
    "visual studio code": "code",
    "code": "code",
    "file explorer": "explorer.exe",
    "explorer": "explorer.exe",
    "files": "explorer.exe",
    "calculator": "calc.exe",
    "calc": "calc.exe",
    "paint": "mspaint.exe",
    "mspaint": "mspaint.exe",
    "cmd": "cmd.exe",
    "command prompt": "cmd.exe",
    "powershell": "powershell.exe",
    "terminal": "wt.exe",
    "windows terminal": "wt.exe",
    "task manager": "taskmgr.exe",
    "taskmgr": "taskmgr.exe",
    "settings": "ms-settings:",
    "windows settings": "ms-settings:",
    "control panel": "control.exe",
    "device manager": "devmgmt.msc",
    "snipping tool": "ms-screenclip:",
    "screenshot tool": "ms-screenclip:",
    "spotify": "spotify.exe",
    "discord": "discord",
    "steam": "steam",
    "godot": "godot",
    "obs": "obs64",
    "obs studio": "obs64",
    "capcut": "capcut",
    "vlc": "vlc",
    "telegram": "telegram",
    "whatsapp": "whatsapp",
}

_SYSTEM_FOLDER_ALIASES: dict[str, Path] = {
    "downloads": Path.home() / "Downloads",
    "desktop": Path.home() / "Desktop",
    "documents": Path.home() / "Documents",
    "pictures": Path.home() / "Pictures",
    "videos": Path.home() / "Videos",
    "music": Path.home() / "Music",
}

_START_MENU_CACHE: dict[str, Any] = {"ts": 0.0, "entries": []}

_LOCAL_APP_DATA = Path(os.environ.get("LOCALAPPDATA", ""))
_PROGRAM_FILES = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files"))
_PROGRAM_FILES_X86 = Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"))

APP_FALLBACK_PATHS: dict[str, list[Path]] = {
    "chrome": [
        _PROGRAM_FILES / "Google" / "Chrome" / "Application" / "chrome.exe",
        _PROGRAM_FILES_X86 / "Google" / "Chrome" / "Application" / "chrome.exe",
        _LOCAL_APP_DATA / "Google" / "Chrome" / "Application" / "chrome.exe",
    ],
    "msedge": [
        _PROGRAM_FILES_X86 / "Microsoft" / "Edge" / "Application" / "msedge.exe",
        _PROGRAM_FILES / "Microsoft" / "Edge" / "Application" / "msedge.exe",
    ],
    "code": [
        _LOCAL_APP_DATA / "Programs" / "Microsoft VS Code" / "Code.exe",
        _PROGRAM_FILES / "Microsoft VS Code" / "Code.exe",
    ],
    "spotify.exe": [
        Path(os.environ.get("APPDATA", "")) / "Spotify" / "Spotify.exe",
    ],
    "steam": [
        _PROGRAM_FILES_X86 / "Steam" / "steam.exe",
        _PROGRAM_FILES / "Steam" / "steam.exe",
    ],
    "discord": [
        _LOCAL_APP_DATA / "Discord" / "Update.exe",
    ],
    "obs64": [
        _PROGRAM_FILES / "obs-studio" / "bin" / "64bit" / "obs64.exe",
    ],
    "vlc": [
        _PROGRAM_FILES / "VideoLAN" / "VLC" / "vlc.exe",
        _PROGRAM_FILES_X86 / "VideoLAN" / "VLC" / "vlc.exe",
    ],
}

APP_PROCESS_MAP: dict[str, list[str]] = {
    "chrome": ["chrome.exe"],
    "google chrome": ["chrome.exe"],
    "browser": ["chrome.exe", "msedge.exe"],
    "edge": ["msedge.exe"],
    "microsoft edge": ["msedge.exe"],
    "firefox": ["firefox.exe"],
    "brave": ["brave.exe"],
    "notepad": ["notepad.exe"],
    "vscode": ["code.exe"],
    "vs code": ["code.exe"],
    "visual studio code": ["code.exe"],
    "code": ["code.exe"],
    "discord": ["discord.exe"],
    "spotify": ["spotify.exe"],
    "steam": ["steam.exe"],
    "calculator": ["calculatorapp.exe", "calculator.exe", "calc.exe"],
    "calc": ["calculatorapp.exe", "calculator.exe", "calc.exe"],
    "paint": ["mspaint.exe"],
    "mspaint": ["mspaint.exe"],
    "task manager": ["taskmgr.exe"],
    "taskmgr": ["taskmgr.exe"],
    "cmd": ["cmd.exe"],
    "command prompt": ["cmd.exe"],
    "powershell": ["powershell.exe"],
    "terminal": ["windowsterminal.exe"],
    "windows terminal": ["windowsterminal.exe"],
    "vlc": ["vlc.exe"],
    "telegram": ["telegram.exe"],
    "whatsapp": ["whatsapp.exe"],
    "explorer": ["explorer.exe"],
    "file explorer": ["explorer.exe"],
}

PROTECTED_PROCESSES: frozenset[str] = frozenset(
    {
        "system",
        "system idle process",
        "registry",
        "smss.exe",
        "csrss.exe",
        "wininit.exe",
        "services.exe",
        "lsass.exe",
        "svchost.exe",
        "winlogon.exe",
        "fontdrvhost.exe",
        "dwm.exe",
        "conhost.exe",
        "explorer.exe",
    }
)


def _get_endpoint_volume() -> Any:
    """Return the active Windows IAudioEndpointVolume interface via pycaw."""
    if AudioUtilities is None:
        raise RuntimeError("pycaw is not installed.")
    speakers = AudioUtilities.GetSpeakers()
    if speakers is None:
        raise RuntimeError("No default audio output device found.")

    endpoint = getattr(speakers, "EndpointVolume", None)
    if endpoint is not None:
        return endpoint

    from comtypes import CLSCTX_ALL  # type: ignore[import-not-found]

    interface = speakers.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
    return cast(interface, POINTER(IAudioEndpointVolume))


def _with_com(func: Any) -> Any:
    """Execute a COM callback safely even when invoked from worker threads."""
    if comtypes is None:
        return func()
    comtypes.CoInitialize()
    try:
        return func()
    finally:
        comtypes.CoUninitialize()


def _parse_int_from_targets(targets: list[str]) -> int | None:
    """Extract the first signed integer from target strings."""
    for target in targets:
        match = re.search(r"-?\d+", str(target))
        if match:
            return int(match.group(0))
    return None


def _get_current_volume() -> int | None:
    """Read current master volume percentage (0-100), or None if unavailable."""
    try:
        def _read() -> int:
            vol = _get_endpoint_volume()
            return round(vol.GetMasterVolumeLevelScalar() * 100)

        return int(_with_com(_read))
    except Exception:
        return None


def _format_uptime(seconds: float) -> str:
    total_mins = max(0, int(seconds // 60))
    days, rem_mins = divmod(total_mins, 1440)
    hours, mins = divmod(rem_mins, 60)
    if days > 0:
        return f"{days}d {hours}h {mins}m"
    if hours > 0:
        return f"{hours}h {mins}m"
    return f"{mins}m"


def set_volume(level: int) -> str:
    """Set the Windows master system volume to a percentage between 0 and 100."""
    if isinstance(level, bool) or not isinstance(level, (int, float)):
        return f"Error: Invalid volume level '{level}'. Expected an integer from 0 to 100."

    level_int = int(round(level))
    if not 0 <= level_int <= 100:
        return f"Error: Volume level {level_int} is out of range (must be 0-100)."

    try:
        def _apply() -> None:
            vol = _get_endpoint_volume()
            vol.SetMasterVolumeLevelScalar(level_int / 100.0, None)

        _with_com(_apply)
        return f"Volume set to {level_int}%."
    except Exception as pycaw_err:
        nircmd = shutil.which("nircmd")
        if nircmd:
            try:
                scaled = int(round((level_int / 100.0) * 65535))
                subprocess.run(
                    [nircmd, "setsysvolume", str(scaled)],
                    check=True,
                    capture_output=True,
                    timeout=5,
                )
                return f"Volume set to {level_int}% (via nircmd)."
            except Exception as nircmd_err:
                return f"Error: Failed to set volume ({pycaw_err}; nircmd: {nircmd_err})."
        return f"Error: Failed to set volume ({pycaw_err})."


def adjust_volume(delta: int) -> str:
    """Adjust master system volume relatively by `delta` (e.g. +15 or -10)."""
    if isinstance(delta, bool) or not isinstance(delta, (int, float)):
        return f"Error: Invalid volume delta '{delta}'."

    current = _get_current_volume()
    if current is None:
        return "Error: Could not read current volume level."

    new_level = max(0, min(100, current + int(round(delta))))
    result = set_volume(new_level)
    if result.startswith("Error:"):
        return result
    sign = "+" if delta >= 0 else ""
    return f"Volume adjusted ({sign}{int(round(delta))}%) to {new_level}%."


def _get_start_menu_shortcuts() -> list[tuple[str, Path]]:
    """Return cached `(lowercase_stem, path)` tuples for installed Start Menu `.lnk` shortcuts."""
    now = time.monotonic()
    if _START_MENU_CACHE["entries"] and (now - _START_MENU_CACHE["ts"]) < 60.0:
        return _START_MENU_CACHE["entries"]

    roots = (
        Path(os.environ.get("PROGRAMDATA", r"C:\ProgramData")) / "Microsoft" / "Windows" / "Start Menu" / "Programs",
        Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs",
    )
    entries: list[tuple[str, Path]] = []
    for root in roots:
        if not root.is_dir():
            continue
        try:
            for lnk in root.rglob("*.lnk"):
                stem = lnk.stem.lower().strip()
                if stem and "uninstall" not in stem and "readme" not in stem:
                    entries.append((stem, lnk))
        except OSError:
            continue
    _START_MENU_CACHE["ts"] = now
    _START_MENU_CACHE["entries"] = entries
    return entries


def _find_start_menu_shortcut(query: str) -> Path | None:
    q = query.strip().lower()
    if not q:
        return None
    entries = _get_start_menu_shortcuts()
    # Exact stem match first
    for stem, path in entries:
        if stem == q:
            return path
    # Prefix / word match
    for stem, path in entries:
        if stem.startswith(q) or f" {q}" in stem:
            return path
    # Substring fallback
    for stem, path in entries:
        if q in stem:
            return path
    return None


def open_app(app_name: str) -> str:
    """Launch a Windows app, folder alias, system tool, path, or any Start Menu shortcut."""
    if not isinstance(app_name, str) or not app_name.strip():
        return "Error: Missing app name."

    raw = app_name.strip().strip('"')
    key = re.sub(r"\s+(?:app|application|program|please)$", "", raw.lower()).strip()

    # Folder shortcuts (downloads, desktop, documents, etc.)
    folder = _SYSTEM_FOLDER_ALIASES.get(key)
    if folder is not None and folder.is_dir():
        try:
            os.startfile(str(folder))  # type: ignore[attr-defined]
            return f"Opened {folder.name} folder."
        except OSError as exc:
            return f"Error: Could not open '{folder}' ({exc})."

    mapped = APP_LAUNCH_MAP.get(key, raw)

    if mapped.endswith(":") or mapped.endswith(".msc"):
        try:
            os.startfile(mapped)  # type: ignore[attr-defined]
            return f"Opened {raw}."
        except OSError as exc:
            return f"Error: Could not open '{raw}' ({exc})."

    direct_path = Path(os.path.expandvars(mapped))
    if direct_path.exists():
        try:
            os.startfile(str(direct_path))  # type: ignore[attr-defined]
            return f"Opened {direct_path.name or raw}."
        except OSError as exc:
            return f"Error: Could not open '{raw}' ({exc})."

    exe = shutil.which(mapped)
    if exe:
        try:
            subprocess.Popen([exe], shell=False)
            return f"Opened {raw}."
        except OSError as exc:
            return f"Error: Could not launch '{raw}' ({exc})."

    for candidate in APP_FALLBACK_PATHS.get(mapped.lower(), []):
        if candidate.exists():
            try:
                if candidate.name.lower() == "update.exe" and key == "discord":
                    subprocess.Popen([str(candidate), "--processStart", "Discord.exe"], shell=False)
                else:
                    subprocess.Popen([str(candidate)], shell=False)
                return f"Opened {raw}."
            except OSError as exc:
                return f"Error: Could not launch '{raw}' ({exc})."

    # Start Menu shortcut fallback (launches ANY installed Windows app)
    lnk = _find_start_menu_shortcut(key)
    if lnk is not None:
        try:
            os.startfile(str(lnk))  # type: ignore[attr-defined]
            return f"Opened {lnk.stem}."
        except OSError as exc:
            return f"Error: Could not launch shortcut '{lnk.stem}' ({exc})."

    return f"Error: Could not find app '{raw}'."


def close_app(app_name: str) -> str:
    """Aggressively & safely terminate running apps via 3-step strategy:
    1. psutil graceful terminate + kill survivors (matches name & cmdline)
    2. Windows `taskkill /F /T /IM <exe>` for stubborn multi-process/Electron apps
    3. Window-title fallback via pygetwindow / Win32 EnumWindows -> PID kill
    """
    if not isinstance(app_name, str) or not app_name.strip():
        return "Error: Missing app name to close."

    raw = app_name.strip().strip('"')
    key = raw.lower()
    # Strip trailing polite filler words if present
    key = re.sub(r"\s+(?:app|application|program|window|please)$", "", key).strip()
    if not key:
        return "Error: Missing app name to close."

    target_names = APP_PROCESS_MAP.get(key)
    if target_names is None:
        exe_name = key if key.endswith(".exe") else f"{key}.exe"
        target_names = [exe_name]

    blocked = [name for name in target_names if name in PROTECTED_PROCESSES]
    if blocked:
        return f"Error: Refusing to close protected Windows process '{blocked[0]}'."

    target_set = {n.lower() for n in target_names}
    stem_tokens = [n.removesuffix(".exe") for n in target_set if len(n.removesuffix(".exe")) >= 3]
    current_pid = os.getpid()

    # Step 1: psutil fuzzy match by process name AND cmdline, terminate -> kill
    matched_procs: list[psutil.Process] = []
    matched_exes: set[str] = set()
    for proc in psutil.process_iter(["pid", "name", "cmdline"]):
        try:
            pid = int(proc.info["pid"])
            if pid == current_pid:
                continue
            pname = (proc.info.get("name") or "").lower()
            if pname in PROTECTED_PROCESSES:
                continue
            cmdline = " ".join(proc.info.get("cmdline") or []).lower()

            hit = pname in target_set
            if not hit and pname:
                hit = any(tok in pname for tok in stem_tokens) or (key in pname and len(key) >= 3)
            if not hit and cmdline and len(key) >= 4:
                # Only match executable path token, never random document arguments
                first_arg = os.path.basename(proc.info["cmdline"][0]).lower() if proc.info.get("cmdline") else ""
                hit = bool(first_arg and (first_arg in target_set or key in first_arg))

            if hit:
                matched_procs.append(proc)
                if pname and pname not in PROTECTED_PROCESSES:
                    matched_exes.add(pname)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue

    closed_count = 0
    access_denied_exes: set[str] = set()

    if matched_procs:
        terminated: list[psutil.Process] = []
        for proc in matched_procs:
            try:
                proc.terminate()
                terminated.append(proc)
            except psutil.NoSuchProcess:
                continue
            except psutil.AccessDenied:
                try:
                    pname = proc.name().lower()
                    if pname not in PROTECTED_PROCESSES:
                        access_denied_exes.add(pname)
                except Exception:
                    pass

        gone, alive = psutil.wait_procs(terminated, timeout=1.5)
        closed_count += len(gone)

        # Force-kill any stubborn survivors
        for proc in alive:
            try:
                proc.kill()
                closed_count += 1
            except psutil.NoSuchProcess:
                closed_count += 1
            except psutil.AccessDenied:
                try:
                    pname = proc.name().lower()
                    if pname not in PROTECTED_PROCESSES:
                        access_denied_exes.add(pname)
                except Exception:
                    pass

    # Step 2: Windows taskkill /F /T /IM fallback (handles stubborn trees & AccessDenied)
    taskkill_hits = 0
    candidates = sorted((target_set | matched_exes | access_denied_exes) - PROTECTED_PROCESSES)
    if os.name == "nt":
        for exe in candidates:
            if not exe.endswith(".exe"):
                continue
            try:
                res = subprocess.run(
                    ["taskkill", "/F", "/T", "/IM", exe],
                    capture_output=True,
                    text=True,
                    timeout=6,
                    creationflags=_CREATE_NO_WINDOW,
                )
                if res.returncode == 0:
                    taskkill_hits += 1
            except Exception:
                continue

    if closed_count > 0 or taskkill_hits > 0:
        return f"Closed {raw}."

    # Step 3: Window-title fallback via pygetwindow / Win32 EnumWindows -> PID kill
    win_pids: set[int] = set()
    try:
        import pygetwindow as gw  # type: ignore[import-not-found]

        for win in gw.getAllWindows():
            title = (getattr(win, "title", "") or "").lower()
            if key in title and getattr(win, "_hWnd", None):
                pid = _hwnd_pid(int(win._hWnd))
                if pid and pid != current_pid:
                    win_pids.add(pid)
    except Exception:
        pass

    if not win_pids and os.name == "nt":
        try:
            user32 = ctypes.windll.user32  # type: ignore[attr-defined]
            WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

            def _cb(hwnd: int, _lp: int) -> bool:
                if not user32.IsWindowVisible(hwnd):
                    return True
                length = user32.GetWindowTextLengthW(hwnd)
                if length <= 0:
                    return True
                buf = ctypes.create_unicode_buffer(length + 1)
                user32.GetWindowTextW(hwnd, buf, length + 1)
                if key in buf.value.lower():
                    pid = _hwnd_pid(int(hwnd))
                    if pid and pid != current_pid:
                        win_pids.add(pid)
                return True

            user32.EnumWindows(WNDENUMPROC(_cb), 0)
        except Exception:
            pass

    killed_by_title = 0
    for pid in win_pids:
        try:
            proc = psutil.Process(pid)
            pname = proc.name().lower()
            if pname in PROTECTED_PROCESSES:
                continue
            proc.kill()
            killed_by_title += 1
        except Exception:
            if os.name == "nt":
                try:
                    res = subprocess.run(
                        ["taskkill", "/F", "/T", "/PID", str(pid)],
                        capture_output=True,
                        text=True,
                        timeout=6,
                        creationflags=_CREATE_NO_WINDOW,
                    )
                    if res.returncode == 0:
                        killed_by_title += 1
                except Exception:
                    continue

    if killed_by_title > 0:
        return f"Closed {raw}."

    return f"No running process found for '{raw}'."


def open_url(url: str) -> str:
    """Open an http/https website URL in the default browser."""
    if not isinstance(url, str) or not url.strip():
        return "Error: Missing URL."

    candidate = url.strip()
    if " " in candidate:
        return f"Error: Invalid URL '{candidate}'."
    if "://" not in candidate:
        candidate = f"https://{candidate}"

    parsed = urlparse(candidate)
    if parsed.scheme not in ("http", "https") or not parsed.netloc or "." not in parsed.netloc:
        return f"Error: Invalid URL '{url.strip()}'."

    try:
        if not webbrowser.open(candidate):
            return f"Error: Browser refused to open '{candidate}'."
        return f"Opened {candidate}."
    except Exception as exc:
        return f"Error: Failed to open URL '{candidate}' ({exc})."


_LAST_SEARCH_PAYLOAD: dict[str, Any] | None = None
_PERSISTENT_LAST_SEARCH: dict[str, Any] = {"query": "", "results": [], "images": [], "chrome_url": "", "timestamp": 0.0}
_LAST_ANALYSIS_TITLE: str = ""


def consume_last_search_payload() -> dict[str, Any] | None:
    """Return and clear the most recent structured web search payload for UI cards."""
    global _LAST_SEARCH_PAYLOAD
    payload = _LAST_SEARCH_PAYLOAD
    _LAST_SEARCH_PAYLOAD = None
    return payload


def consume_last_analysis_title() -> str:
    """Return and clear the dynamic `ANALYSIS // <QUERY>` header title."""
    global _LAST_ANALYSIS_TITLE
    t = _LAST_ANALYSIS_TITLE
    _LAST_ANALYSIS_TITLE = ""
    return t


def get_last_search_context() -> dict[str, Any]:
    """Return persistent last search metadata (never cleared by UI rendering)."""
    return dict(_PERSISTENT_LAST_SEARCH)


def set_last_search_context(payload: dict[str, Any]) -> None:
    """Persist last search metadata in memory for follow-up analysis/summaries."""
    global _PERSISTENT_LAST_SEARCH
    if isinstance(payload, dict) and payload.get("query"):
        _PERSISTENT_LAST_SEARCH = {
            "query": str(payload.get("query") or ""),
            "chrome_url": str(payload.get("chrome_url") or ""),
            "results": list(payload.get("results") or []),
            "images": list(payload.get("images") or []),
            "timestamp": float(payload.get("timestamp") or time.time()),
        }


def _extract_readable_text(url: str, max_chars: int = 1200) -> str:
    """Fetch clean readable body text from a URL (4s timeout, strips scripts/styles/nav)."""
    if not url or not url.startswith(("http://", "https://")):
        return ""
    import html as _html

    import requests

    resp = requests.get(
        url,
        timeout=4.0,
        headers={
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"
            )
        },
    )
    resp.raise_for_status()
    raw_html = resp.text[:350_000]

    # Prefer BeautifulSoup if available; lightweight regex strip otherwise
    try:
        from bs4 import BeautifulSoup  # type: ignore[import-not-found]

        soup = BeautifulSoup(raw_html, "html.parser")
        for tag in soup(["script", "style", "nav", "footer", "header", "aside", "noscript"]):
            tag.decompose()
        text = " ".join(soup.get_text(" ", strip=True).split())
    except Exception:
        cleaned = re.sub(
            r"<(script|style|nav|footer|header|aside|noscript)[^>]*>.*?</\1>",
            " ",
            raw_html,
            flags=re.IGNORECASE | re.DOTALL,
        )
        cleaned = re.sub(r"<[^>]+>", " ", cleaned)
        text = " ".join(_html.unescape(cleaned).split())

    return text[:max_chars]


def summarize_last_search(instruction: str | None = None, *, api_key: str | None = None) -> str:
    """Analyze & summarize the top 2–3 results from the most recent web search."""
    global _LAST_ANALYSIS_TITLE
    ctx = get_last_search_context()
    query = str(ctx.get("query") or "").strip()
    results = list(ctx.get("results") or [])
    if not query and not results:
        return "I have no recent search to summarize yet, Master. Try searching for a topic first."

    _LAST_ANALYSIS_TITLE = f"ANALYSIS // {(query or 'SEARCH').upper()}"
    snippets_block = "\n".join(
        f"- {r.get('title', 'Result')}: {r.get('snippet', '')} ({r.get('url', '')})"
        for r in results[:3]
    )

    # Graceful offline summary from already-cached snippets
    online = True
    try:
        from core.net import is_online

        online = is_online(timeout=1.0, cache_ttl=4.0)
    except Exception:
        online = True

    if not online:
        lines = [f"Offline summary from cached results for '{query}', Master:"]
        for r in results[:3]:
            sn = str(r.get("snippet") or "").strip()
            lines.append(f"• {r.get('title', 'Result')}" + (f" — {sn}" if sn else ""))
        return "\n".join(lines)

    # Fetch clean body text from top 2–3 URLs (~3,500 chars total)
    extracted_parts: list[str] = []
    total_chars = 0
    for r in results[:3]:
        if total_chars >= 3500:
            break
        u = str(r.get("url") or "").strip()
        if not u:
            continue
        budget = min(1300, 3500 - total_chars)
        try:
            body = _extract_readable_text(u, max_chars=budget)
            if len(body) >= 80:
                extracted_parts.append(f"[Source: {r.get('title', u)}]\n{body}")
                total_chars += len(body)
        except Exception:
            continue

    combined = "\n\n".join(extracted_parts) if extracted_parts else snippets_block
    focus = (instruction or "").strip() or "Provide a sharp, structured J.A.R.V.I.S. summary with key facts and takeaways."

    try:
        from google import genai
        from google.genai import types

        resolved_key = api_key or os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY") or ""
        if not resolved_key:
            try:
                from core.paths import load_api_key_from_env_file

                resolved_key = load_api_key_from_env_file()
            except Exception:
                resolved_key = ""
        if not resolved_key:
            return f"Cached highlights for '{query}', Master:\n{snippets_block}"

        client = genai.Client(api_key=resolved_key)
        response = client.models.generate_content(
            model=_VISION_MODEL,
            contents=(
                f"Topic searched: {query}\n"
                f"Master's request: {focus}\n\n"
                f"Search snippets:\n{snippets_block}\n\n"
                f"Extracted page text:\n{combined[:3600]}"
            ),
            config=types.GenerateContentConfig(
                system_instruction=(
                    "You are J.A.R.V.I.S. presenting a crisp briefing inside Master's side panel. "
                    "Always address the user as 'Master'. Start with a 1-sentence executive highlight, "
                    "then 3-4 sharp bullet points with exact facts/numbers. No fluff or apologies."
                ),
                temperature=0.25,
            ),
        )
        ans = (getattr(response, "text", None) or "").strip()
        if ans:
            return ans
    except Exception:
        pass

    return f"Cached highlights for '{query}', Master:\n{snippets_block}"


def _fetch_ddg_html_results(query: str, max_results: int = 5) -> list[dict[str, str]]:
    """Lightweight HTML scrape of DuckDuckGo search results (no extra deps, 4s timeout)."""
    import html as _html
    from urllib.parse import parse_qs

    import requests

    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
        )
    }
    resp = requests.get(
        "https://html.duckduckgo.com/html/",
        params={"q": query},
        headers=headers,
        timeout=4.0,
    )
    resp.raise_for_status()
    page = resp.text

    results: list[dict[str, str]] = []
    link_matches = re.findall(
        r'<a[^>]+class="result__a"[^>]+href="([^"]+)"[^>]*>(.*?)</a>',
        page,
        flags=re.IGNORECASE | re.DOTALL,
    )
    snip_matches = re.findall(
        r'<a[^>]+class="result__snippet"[^>]*>(.*?)</a>|<div[^>]+class="result__snippet"[^>]*>(.*?)</div>',
        page,
        flags=re.IGNORECASE | re.DOTALL,
    )

    for idx, (raw_href, raw_title) in enumerate(link_matches[:max_results]):
        href = _html.unescape(raw_href).strip()
        if "uddg=" in href:
            parsed = parse_qs(urlparse(href).query)
            if parsed.get("uddg"):
                href = parsed["uddg"][0]
        if href.startswith("//"):
            href = "https:" + href
        title = re.sub(r"<[^>]+>", "", _html.unescape(raw_title)).strip()
        raw_snip = ""
        if idx < len(snip_matches):
            raw_snip = snip_matches[idx][0] or snip_matches[idx][1] or ""
        snippet = re.sub(r"<[^>]+>", "", _html.unescape(raw_snip)).strip()
        if title and href.startswith(("http://", "https://")):
            results.append({"title": title, "url": href, "snippet": snippet, "image_url": ""})
    return results


def _fetch_wiki_images_and_summaries(query: str, max_items: int = 4) -> tuple[list[dict[str, str]], list[str]]:
    """Fetch crisp thumbnail image URLs + summaries via Wikipedia API (fast, reliable)."""
    import requests

    headers = {"User-Agent": "JarvisCore/13.0 (Windows Desktop Assistant)"}
    resp = requests.get(
        "https://en.wikipedia.org/w/api.php",
        params={
            "action": "query",
            "generator": "search",
            "gsrsearch": query,
            "gsrlimit": max_items,
            "prop": "pageimages|extracts|info",
            "inprop": "url",
            "piprop": "thumbnail",
            "pithumbsize": 420,
            "exintro": 1,
            "explaintext": 1,
            "exsentences": 2,
            "format": "json",
        },
        headers=headers,
        timeout=4.0,
    )
    resp.raise_for_status()
    data = resp.json()
    pages = (data.get("query") or {}).get("pages") or {}
    items: list[dict[str, str]] = []
    images: list[str] = []

    ordered = sorted(pages.values(), key=lambda p: int(p.get("index") or 999))
    for page in ordered:
        title = str(page.get("title") or "").strip()
        url = str(page.get("fullurl") or "").strip()
        snippet = str(page.get("extract") or "").strip().replace("\n", " ")
        if len(snippet) > 190:
            snippet = snippet[:187] + "…"
        thumb = str((page.get("thumbnail") or {}).get("source") or "").strip()
        if thumb:
            images.append(thumb)
        if title and url:
            items.append({"title": title, "url": url, "snippet": snippet, "image_url": thumb})
    return items, images


def search_web_structured(query: str, engine: str = "google", max_results: int = 5) -> dict[str, Any]:
    """Fetch real structured web search results + thumbnail URLs without blocking UI."""
    q = str(query or "").strip()
    eng = str(engine or "google").strip().lower()
    encoded = quote_plus(q)
    if "youtube" in eng or eng == "yt":
        chrome_url = f"https://www.youtube.com/results?search_query={encoded}"
    else:
        chrome_url = f"https://www.google.com/search?q={encoded}"

    try:
        from core.net import is_online

        if not is_online(timeout=1.0, cache_ttl=4.0):
            return {
                "type": "offline",
                "query": q,
                "chrome_url": chrome_url,
                "results": [],
                "images": [],
            }
    except Exception:
        pass

    results: list[dict[str, str]] = []
    images: list[str] = []

    for mod_name in ("ddgs", "duckduckgo_search"):
        try:
            mod = __import__(mod_name)
            ddgs_cls = getattr(mod, "DDGS", None)
            if ddgs_cls is not None:
                with ddgs_cls() as ddgs:
                    for row in ddgs.text(q, max_results=max_results) or []:
                        results.append({
                            "title": str(row.get("title") or "").strip(),
                            "url": str(row.get("href") or row.get("url") or "").strip(),
                            "snippet": str(row.get("body") or "").strip(),
                            "image_url": "",
                        })
                    for img_row in ddgs.images(q, max_results=4) or []:
                        u = str(img_row.get("thumbnail") or img_row.get("image") or "").strip()
                        if u.startswith(("http://", "https://")):
                            images.append(u)
                if results or images:
                    break
        except Exception:
            continue

    if not results:
        try:
            results = _fetch_ddg_html_results(q, max_results=max_results)
        except Exception:
            results = []

    if not images or len(results) < 2:
        try:
            wiki_items, wiki_imgs = _fetch_wiki_images_and_summaries(q, max_items=4)
            for u in wiki_imgs:
                if u not in images:
                    images.append(u)
            if not results:
                results = wiki_items[:max_results]
            elif wiki_items:
                for idx, item in enumerate(results):
                    if not item.get("image_url") and idx < len(wiki_imgs):
                        item["image_url"] = wiki_imgs[idx]
        except Exception:
            pass

    return {
        "type": "web_search",
        "query": q,
        "chrome_url": chrome_url,
        "results": results[:max_results],
        "images": images[:4],
    }


def search_web(query: str, engine: str = "google", max_results: int = 5, *, open_browser: bool = False) -> str:
    """Fetch in-app structured web results + thumbnails (and optionally open Chrome)."""
    global _LAST_SEARCH_PAYLOAD
    if not isinstance(query, str) or not query.strip():
        return "Error: Missing search query."

    q = query.strip()
    eng = (engine or "google").strip().lower()
    if q.lower().startswith("youtube:"):
        eng = "youtube"
        q = q.split(":", 1)[1].strip()
    elif q.lower().startswith("google:"):
        eng = "google"
        q = q.split(":", 1)[1].strip()

    if not q:
        return "Error: Missing search query."

    payload = search_web_structured(q, engine=eng, max_results=max_results)
    if payload.get("type") == "offline":
        _LAST_SEARCH_PAYLOAD = None
        return (
            "I am currently offline, Master. Local systems are fully operational, "
            "but I cannot search the internet or access cloud services right now."
        )

    _LAST_SEARCH_PAYLOAD = payload
    set_last_search_context(payload)
    if open_browser:
        try:
            webbrowser.open(payload["chrome_url"])
        except Exception:
            pass

    res_list = payload.get("results") or []
    img_count = len(payload.get("images") or [])
    if not res_list and not img_count:
        try:
            webbrowser.open(payload["chrome_url"])
        except Exception:
            pass
        return f"Opened search for '{q}' in your browser, Master."

    lines = [f"Found {len(res_list)} results ({img_count} images) for '{q}', Master:"]
    for item in res_list[:3]:
        lines.append(f"• {item.get('title', '')}")
    return "\n".join(lines)


def take_screenshot() -> str:
    """Save a timestamped PNG screenshot to ~/Pictures/JarvisCore/."""
    save_dir = Path.home() / "Pictures" / "JarvisCore"
    save_dir.mkdir(parents=True, exist_ok=True)
    filename = f"jarvis_{datetime.now().strftime('%Y%m%d_%H%M%S')}.png"
    target_path = save_dir / filename

    try:
        import pyautogui  # type: ignore[import-not-found]

        pyautogui.screenshot(str(target_path))
        return f"Screenshot saved to {target_path}."
    except ImportError:
        pass
    except Exception as exc:
        return f"Error: Failed to capture screenshot via pyautogui ({exc})."

    try:
        from PIL import ImageGrab

        img = ImageGrab.grab()
        img.save(str(target_path), format="PNG")
        return f"Screenshot saved to {target_path}."
    except Exception as exc:
        return f"Error: Failed to capture screenshot ({exc})."


def lock_pc() -> str:
    """Lock the Windows 10 workstation safely."""
    try:
        ok = bool(ctypes.windll.user32.LockWorkStation())  # type: ignore[attr-defined]
        if ok:
            return "Workstation locked."
        return "Error: Windows refused LockWorkStation request."
    except AttributeError:
        return "Error: lock_pc is only supported on Windows."
    except Exception as exc:
        return f"Error: Failed to lock PC ({exc})."


def get_system_stats() -> dict[str, Any]:
    """Return structured CPU %, RAM %, RAM GB, disk %, and uptime stats."""
    cpu_pct = round(psutil.cpu_percent(interval=0.15), 1)
    mem = psutil.virtual_memory()
    ram_pct = round(mem.percent, 1)
    ram_used_gb = round(mem.used / (1024 ** 3), 1)
    ram_total_gb = round(mem.total / (1024 ** 3), 1)

    system_drive = os.environ.get("SystemDrive", "C:") + "\\"
    disk = psutil.disk_usage(system_drive)
    disk_pct = round(disk.percent, 1)
    disk_free_gb = round(disk.free / (1024 ** 3), 1)
    disk_total_gb = round(disk.total / (1024 ** 3), 1)

    uptime_str = _format_uptime(time.time() - psutil.boot_time())

    summary = (
        f"CPU: {cpu_pct}% | "
        f"RAM: {ram_pct}% ({ram_used_gb}/{ram_total_gb} GB) | "
        f"Disk ({system_drive[:2]}): {disk_pct}% ({disk_free_gb} GB free) | "
        f"Uptime: {uptime_str}"
    )

    return {
        "cpu_percent": cpu_pct,
        "ram_percent": ram_pct,
        "ram_used_gb": ram_used_gb,
        "ram_total_gb": ram_total_gb,
        "disk_drive": system_drive[:2],
        "disk_percent": disk_pct,
        "disk_free_gb": disk_free_gb,
        "disk_total_gb": disk_total_gb,
        "uptime": uptime_str,
        "summary": summary,
    }


def _press_media_key(action: str) -> None:
    """Send a media key using Win32 keybd_event (zero extra dependencies)."""
    vk_code = _MEDIA_VK_CODES[action]
    try:
        user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        user32.keybd_event(vk_code, 0, 0, 0)
        user32.keybd_event(vk_code, 0, _KEYEVENTF_KEYUP, 0)
    except AttributeError:
        import pyautogui  # type: ignore[import-not-found]

        pyautogui.press(_PYAUTOGUI_KEYS[action])


def media_control(action: str) -> str:
    """Trigger a media control action: play_pause, next, prev, or mute."""
    if not isinstance(action, str) or not action.strip():
        return "Error: Missing media action (expected play_pause, next, prev, or mute)."

    aliases = {
        "play_pause": "play_pause",
        "playpause": "play_pause",
        "play": "play_pause",
        "pause": "play_pause",
        "resume": "play_pause",
        "toggle": "play_pause",
        "play_media": "play_pause",
        "pause_media": "play_pause",
        "resume_media": "play_pause",
        "next": "next",
        "skip": "next",
        "next_track": "next",
        "next_media": "next",
        "prev": "prev",
        "previous": "prev",
        "prev_track": "prev",
        "previous_track": "prev",
        "prev_media": "prev",
        "stop": "stop",
        "stop_media": "stop",
        "mute": "mute",
        "unmute": "mute",
        "toggle_mute": "mute",
        "mute_volume": "mute",
    }

    normalized = aliases.get(action.strip().lower())
    if normalized is None:
        return (
            f"Error: Unsupported media action '{action}'. "
            "Use play_pause, next, prev, or mute."
        )

    if normalized == "mute":
        try:
            def _toggle_mute() -> bool:
                vol = _get_endpoint_volume()
                new_state = not bool(vol.GetMute())
                vol.SetMute(int(new_state), None)
                return new_state

            is_muted = bool(_with_com(_toggle_mute))
            return "Audio muted." if is_muted else "Audio unmuted."
        except Exception:
            pass

    try:
        _press_media_key(normalized)
        labels = {
            "play_pause": "Toggled media play/pause.",
            "next": "Skipped to next track.",
            "prev": "Went to previous track.",
            "stop": "Stopped media playback.",
            "mute": "Toggled audio mute.",
        }
        return labels[normalized]
    except Exception as exc:
        return f"Error: Failed to execute media action '{normalized}' ({exc})."


def _looks_like_url(value: str) -> bool:
    cleaned = value.strip()
    if " " in cleaned:
        return False
    if cleaned.startswith(("http://", "https://")):
        return True
    return bool(re.match(r"^[a-zA-Z0-9-]+(\.[a-zA-Z0-9-]+)+(/.*)?$", cleaned))


# ── v3.5: Hands & Keyboard Control (Clipboard, Typing, Hotkeys, Windows, Files) ──

_VK_KEY_MAP: dict[str, int] = {
    "ctrl": 0x11,
    "control": 0x11,
    "alt": 0x12,
    "menu": 0x12,
    "shift": 0x10,
    "win": 0x5B,
    "windows": 0x5B,
    "super": 0x5B,
    "enter": 0x0D,
    "return": 0x0D,
    "tab": 0x09,
    "esc": 0x1B,
    "escape": 0x1B,
    "space": 0x20,
    "backspace": 0x08,
    "delete": 0x2E,
    "del": 0x2E,
    "home": 0x24,
    "end": 0x23,
    "pageup": 0x21,
    "pagedown": 0x22,
    "up": 0x26,
    "down": 0x28,
    "left": 0x25,
    "right": 0x27,
    "capslock": 0x14,
}
for _i in range(1, 13):
    _VK_KEY_MAP[f"f{_i}"] = 0x6F + _i


def _win32_set_clipboard(text: str) -> None:
    """Copy Unicode text to the Windows clipboard via ctypes (zero dependencies)."""
    user32 = ctypes.windll.user32  # type: ignore[attr-defined]
    kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]

    CF_UNICODETEXT = 13
    GMEM_MOVEABLE = 0x0002

    user32.OpenClipboard.argtypes = [ctypes.c_void_p]
    user32.OpenClipboard.restype = ctypes.c_bool
    user32.EmptyClipboard.restype = ctypes.c_bool
    user32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]
    user32.SetClipboardData.restype = ctypes.c_void_p
    user32.CloseClipboard.restype = ctypes.c_bool

    kernel32.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = ctypes.c_void_p
    kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]

    encoded = text.encode("utf-16-le") + b"\x00\x00"
    if not user32.OpenClipboard(None):
        raise RuntimeError("Could not open Windows clipboard.")
    try:
        user32.EmptyClipboard()
        h_mem = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(encoded))
        if not h_mem:
            raise RuntimeError("GlobalAlloc failed for clipboard.")
        ptr = kernel32.GlobalLock(h_mem)
        if not ptr:
            raise RuntimeError("GlobalLock failed for clipboard.")
        ctypes.memmove(ptr, encoded, len(encoded))
        kernel32.GlobalUnlock(h_mem)
        if not user32.SetClipboardData(CF_UNICODETEXT, h_mem):
            raise RuntimeError("SetClipboardData failed.")
    finally:
        user32.CloseClipboard()


def _win32_get_clipboard() -> str:
    """Read Unicode text from the Windows clipboard via ctypes."""
    user32 = ctypes.windll.user32  # type: ignore[attr-defined]
    kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
    CF_UNICODETEXT = 13

    user32.OpenClipboard.argtypes = [ctypes.c_void_p]
    user32.OpenClipboard.restype = ctypes.c_bool
    user32.GetClipboardData.argtypes = [ctypes.c_uint]
    user32.GetClipboardData.restype = ctypes.c_void_p
    user32.CloseClipboard.restype = ctypes.c_bool
    kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]

    if not user32.OpenClipboard(None):
        raise RuntimeError("Could not open Windows clipboard.")
    try:
        h_data = user32.GetClipboardData(CF_UNICODETEXT)
        if not h_data:
            return ""
        ptr = kernel32.GlobalLock(h_data)
        if not ptr:
            return ""
        try:
            return ctypes.wstring_at(ptr)
        finally:
            kernel32.GlobalUnlock(h_data)
    finally:
        user32.CloseClipboard()


def set_clipboard(text: str) -> str:
    """Copy text to the Windows clipboard."""
    if not isinstance(text, str):
        text = str(text)
    try:
        import pyperclip  # type: ignore[import-not-found]

        pyperclip.copy(text)
        return f"Copied {len(text)} characters to clipboard."
    except Exception:
        pass

    try:
        _win32_set_clipboard(text)
        return f"Copied {len(text)} characters to clipboard."
    except Exception as exc:
        return f"Error: Failed to write clipboard ({exc})."


def read_clipboard() -> str:
    """Read current text contents from the Windows clipboard."""
    try:
        import pyperclip  # type: ignore[import-not-found]

        data = pyperclip.paste()
        return str(data) if data is not None else ""
    except Exception:
        pass

    try:
        return _win32_get_clipboard()
    except Exception as exc:
        return f"Error: Failed to read clipboard ({exc})."


def _resolve_vk(key: str) -> int | None:
    k = key.strip().lower()
    if k in _VK_KEY_MAP:
        return _VK_KEY_MAP[k]
    if len(k) == 1:
        # ASCII letter/digit VK codes match uppercase ordinal
        if "a" <= k <= "z" or "0" <= k <= "9":
            return ord(k.upper())
        # Fallback via VkKeyScanW for punctuation
        try:
            res = ctypes.windll.user32.VkKeyScanW(ord(k))  # type: ignore[attr-defined]
            if res != -1:
                return res & 0xFF
        except Exception:
            return None
    return None


_KEY_ALIASES: dict[str, str] = {
    "control": "ctrl",
    "lctrl": "ctrl",
    "rctrl": "ctrl",
    "menu": "alt",
    "lalt": "alt",
    "ralt": "alt",
    "return": "enter",
    "escape": "esc",
    "spacebar": "space",
    "windows": "win",
    "super": "win",
    "meta": "win",
    "del": "delete",
    "back": "backspace",
    "pgup": "pageup",
    "page up": "pageup",
    "pgdn": "pagedown",
    "page down": "pagedown",
    "arrow up": "up",
    "arrow down": "down",
    "arrow left": "left",
    "arrow right": "right",
    "caps": "capslock",
}

_EXTENDED_VK_CODES = frozenset({
    0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2D, 0x2E, 0x5B, 0x5C,
})


def _normalize_key_name(key: str) -> str:
    raw = str(key).strip().lower()
    return _KEY_ALIASES.get(raw, raw)


def _win32_scancode_event(key: str, *, key_up: bool = False) -> None:
    """Send a hardware scan-code keyboard event via Win32 SendInput."""
    vk = _resolve_vk(key)
    if vk is None:
        raise ValueError(f"Unsupported key name '{key}'.")

    KEYEVENTF_EXTENDEDKEY = 0x0001
    KEYEVENTF_KEYUP = 0x0002
    KEYEVENTF_SCANCODE = 0x0008
    INPUT_KEYBOARD = 1

    scan = ctypes.windll.user32.MapVirtualKeyW(vk, 0)  # type: ignore[attr-defined]
    flags = KEYEVENTF_SCANCODE
    if vk in _EXTENDED_VK_CODES:
        flags |= KEYEVENTF_EXTENDEDKEY
    if key_up:
        flags |= KEYEVENTF_KEYUP

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [
            ("wVk", ctypes.c_ushort),
            ("wScan", ctypes.c_ushort),
            ("dwFlags", ctypes.c_ulong),
            ("time", ctypes.c_ulong),
            ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
        ]

    class _INPUT_UNION(ctypes.Union):
        _fields_ = [("ki", KEYBDINPUT)]

    class INPUT(ctypes.Structure):
        _fields_ = [("type", ctypes.c_ulong), ("union", _INPUT_UNION)]

    ev = INPUT(INPUT_KEYBOARD, _INPUT_UNION(ki=KEYBDINPUT(vk, scan, flags, 0, None)))
    ctypes.windll.user32.SendInput(1, ctypes.byref(ev), ctypes.sizeof(INPUT))  # type: ignore[attr-defined]


def _low_level_key_down(key: str) -> None:
    norm = _normalize_key_name(key)
    try:
        import pydirectinput  # type: ignore[import-not-found]

        pydirectinput.PAUSE = 0.0
        pydirectinput.keyDown(norm)
        return
    except Exception:
        pass
    try:
        import pyautogui  # type: ignore[import-not-found]

        pyautogui.keyDown(norm)
        return
    except Exception:
        pass
    _win32_scancode_event(norm, key_up=False)


def _low_level_key_up(key: str) -> None:
    norm = _normalize_key_name(key)
    try:
        import pydirectinput  # type: ignore[import-not-found]

        pydirectinput.PAUSE = 0.0
        pydirectinput.keyUp(norm)
        return
    except Exception:
        pass
    try:
        import pyautogui  # type: ignore[import-not-found]

        pyautogui.keyUp(norm)
        return
    except Exception:
        pass
    _win32_scancode_event(norm, key_up=True)


def _win32_hotkey(keys: list[str]) -> None:
    cleaned = [_normalize_key_name(k) for k in keys]
    for k in cleaned:
        _win32_scancode_event(k, key_up=False)
        time.sleep(0.012)
    for k in reversed(cleaned):
        _win32_scancode_event(k, key_up=True)
        time.sleep(0.012)


_LAST_EXTERNAL_HWND: int = 0


def _hwnd_pid(hwnd: int) -> int:
    """Return the process ID owning a Win32 window handle."""
    try:
        pid = ctypes.c_ulong(0)
        ctypes.windll.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))  # type: ignore[attr-defined]
        return int(pid.value)
    except Exception:
        return 0


def remember_last_window(exclude_pid: int | None = None) -> int:
    """Record the current foreground window if it does not belong to JarvisCore."""
    global _LAST_EXTERNAL_HWND
    if os.name != "nt":
        return 0
    try:
        user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        hwnd = int(user32.GetForegroundWindow() or 0)
        if not hwnd:
            return _LAST_EXTERNAL_HWND
        own_pid = exclude_pid if exclude_pid is not None else os.getpid()
        if _hwnd_pid(hwnd) != own_pid:
            # Skip empty/shell-less helper handles
            if user32.IsWindowVisible(hwnd) and user32.GetWindowTextLengthW(hwnd) > 0:
                _LAST_EXTERNAL_HWND = hwnd
    except Exception:
        pass
    return _LAST_EXTERNAL_HWND


def _find_best_external_window() -> int:
    """Fallback: find the top visible non-JarvisCore window in Z-order."""
    user32 = ctypes.windll.user32  # type: ignore[attr-defined]
    own_pid = os.getpid()
    found: list[int] = []
    WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

    def _cb(hwnd: int, _lparam: int) -> bool:
        if not user32.IsWindowVisible(hwnd):
            return True
        if _hwnd_pid(hwnd) == own_pid:
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value.strip()
        if title and title.lower() not in ("program manager", "windows input experience"):
            found.append(int(hwnd))
            return False
        return True

    user32.EnumWindows(WNDENUMPROC(_cb), 0)
    return found[0] if found else 0


def _activate_hwnd(hwnd: int) -> bool:
    """Reliably restore foreground focus to `hwnd` on Windows 10."""
    user32 = ctypes.windll.user32  # type: ignore[attr-defined]
    kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
    if not hwnd or not user32.IsWindow(hwnd):
        return False

    SW_RESTORE = 9
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, SW_RESTORE)

    fg_hwnd = int(user32.GetForegroundWindow() or 0)
    cur_tid = kernel32.GetCurrentThreadId()
    fg_tid = user32.GetWindowThreadProcessId(fg_hwnd, None) if fg_hwnd else 0

    attached = False
    try:
        if fg_tid and fg_tid != cur_tid:
            attached = bool(user32.AttachThreadInput(cur_tid, fg_tid, True))
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
    finally:
        if attached:
            user32.AttachThreadInput(cur_tid, fg_tid, False)
    return True


def restore_previous_window(delay: float = 0.1) -> bool:
    """Return focus to the last active non-JarvisCore window if HUD holds focus."""
    if os.name != "nt":
        return False
    try:
        user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        fg_hwnd = int(user32.GetForegroundWindow() or 0)
        own_pid = os.getpid()

        # If another app already has focus, leave it alone and record it
        if fg_hwnd and _hwnd_pid(fg_hwnd) != own_pid:
            remember_last_window(exclude_pid=own_pid)
            return True

        target_hwnd = _LAST_EXTERNAL_HWND
        if not target_hwnd or not user32.IsWindow(target_hwnd) or not user32.IsWindowVisible(target_hwnd):
            target_hwnd = _find_best_external_window()

        if not target_hwnd:
            return False

        ok = _activate_hwnd(target_hwnd)
        if ok and delay > 0:
            time.sleep(delay)
        return ok
    except Exception:
        return False


def _desktop_vk_down(key: str) -> None:
    """Press a standard Windows virtual key (reliable in Chrome/extensions/desktop apps)."""
    norm = _normalize_key_name(key)
    vk = _resolve_vk(norm)
    if vk is None:
        raise ValueError(f"Unsupported key name '{key}'.")
    flags = 0x0001 if vk in _EXTENDED_VK_CODES else 0  # KEYEVENTF_EXTENDEDKEY
    scan = ctypes.windll.user32.MapVirtualKeyW(vk, 0)  # type: ignore[attr-defined]
    try:
        import win32api  # type: ignore[import-not-found]

        win32api.keybd_event(vk, scan, flags, 0)
        return
    except Exception:
        pass
    ctypes.windll.user32.keybd_event(vk, scan, flags, 0)  # type: ignore[attr-defined]


def _desktop_vk_up(key: str) -> None:
    """Release a standard Windows virtual key."""
    norm = _normalize_key_name(key)
    vk = _resolve_vk(norm)
    if vk is None:
        raise ValueError(f"Unsupported key name '{key}'.")
    flags = _KEYEVENTF_KEYUP | (0x0001 if vk in _EXTENDED_VK_CODES else 0)
    scan = ctypes.windll.user32.MapVirtualKeyW(vk, 0)  # type: ignore[attr-defined]
    try:
        import win32api  # type: ignore[import-not-found]

        win32api.keybd_event(vk, scan, flags, 0)
        return
    except Exception:
        pass
    ctypes.windll.user32.keybd_event(vk, scan, flags, 0)  # type: ignore[attr-defined]


def _desktop_press_single(key: str) -> None:
    """Tap a single key using pyautogui or Win32 virtual-key events."""
    norm = _normalize_key_name(key)
    try:
        import pyautogui  # type: ignore[import-not-found]

        pyautogui.press(norm)
        return
    except ImportError:
        pass
    _desktop_vk_down(norm)
    time.sleep(0.03)
    _desktop_vk_up(norm)


def press_key(
    key: str,
    presses: int = 1,
    interval: float = 0.08,
    *,
    mode: str = "desktop",
    target_window: str | None = None,
) -> str:
    """Press a single key after restoring focus to the previous window.

    - `mode="desktop"` (default): uses standard virtual-key events
      (`pyautogui.press` / `win32api.keybd_event`) so Chrome, YouTube
      extensions, and desktop apps reliably receive the shortcut.
    - `mode="game"`: uses `pydirectinput` / Win32 scan codes for DirectX games.
    """
    if not isinstance(key, str) or not key.strip():
        return "Error: Missing key name."

    norm = _normalize_key_name(key)
    count = max(1, min(int(presses), 20))
    gap = max(0.0, min(float(interval), 2.0))
    use_game = str(mode or "desktop").strip().lower() in ("game", "directinput", "scan")

    try:
        # Return focus to target or previously active window (never send into Jarvis HUD)
        if target_window and target_window.strip():
            focus_window(target_window.strip())
            time.sleep(0.1)
        else:
            restore_previous_window(delay=0.1)

        for i in range(count):
            if use_game:
                _low_level_key_down(norm)
                time.sleep(0.025)
                _low_level_key_up(norm)
            else:
                _desktop_press_single(norm)
            if i < count - 1 and gap > 0:
                time.sleep(gap)

        mode_tag = " (game)" if use_game else ""
        if count == 1:
            return f"Pressed {norm.upper()}{mode_tag}."
        return f"Pressed {norm.upper()} {count} times{mode_tag}."
    except Exception as exc:
        return f"Error: Failed to press key '{norm}' ({exc})."


def hold_key(key: str, duration: float = 1.0) -> str:
    """Hold a key down for `duration` seconds (clamped 0.05..10s) then release it."""
    if not isinstance(key, str) or not key.strip():
        return "Error: Missing key name to hold."

    norm = _normalize_key_name(key)
    hold_secs = max(0.05, min(float(duration), 10.0))

    try:
        _low_level_key_down(norm)
        try:
            time.sleep(hold_secs)
        finally:
            _low_level_key_up(norm)
        return f"Held {norm.upper()} for {hold_secs:g}s."
    except Exception as exc:
        return f"Error: Failed to hold key '{norm}' ({exc})."


def release_key(key: str) -> str:
    """Explicitly release a previously held key."""
    if not isinstance(key, str) or not key.strip():
        return "Error: Missing key name to release."

    norm = _normalize_key_name(key)
    try:
        _low_level_key_up(norm)
        return f"Released {norm.upper()}."
    except Exception as exc:
        return f"Error: Failed to release key '{norm}' ({exc})."


def press_sequence(keys: list[str], interval: float = 0.12) -> str:
    """Tap an ordered sequence of keys one after another."""
    if not isinstance(keys, list) or not keys:
        return "Error: Missing key sequence."

    cleaned = [_normalize_key_name(k) for k in keys if str(k).strip()]
    if not cleaned:
        return "Error: Missing key sequence."

    gap = max(0.0, min(float(interval), 2.0))
    try:
        for i, key in enumerate(cleaned):
            _low_level_key_down(key)
            time.sleep(0.025)
            _low_level_key_up(key)
            if i < len(cleaned) - 1 and gap > 0:
                time.sleep(gap)
        return f"Pressed sequence: {' → '.join(k.upper() for k in cleaned)}."
    except Exception as exc:
        return f"Error: Failed to press sequence ({exc})."


def _win32_type_unicode(text: str, interval: float = 0.01) -> None:
    """Type Unicode text char-by-char via Win32 SendInput (zero dependencies)."""
    KEYEVENTF_UNICODE = 0x0004
    KEYEVENTF_KEYUP = 0x0002
    INPUT_KEYBOARD = 1

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [
            ("wVk", ctypes.c_ushort),
            ("wScan", ctypes.c_ushort),
            ("dwFlags", ctypes.c_ulong),
            ("time", ctypes.c_ulong),
            ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
        ]

    class _INPUT_UNION(ctypes.Union):
        _fields_ = [("ki", KEYBDINPUT)]

    class INPUT(ctypes.Structure):
        _fields_ = [("type", ctypes.c_ulong), ("union", _INPUT_UNION)]

    send_input = ctypes.windll.user32.SendInput  # type: ignore[attr-defined]
    for ch in text:
        if ch == "\n":
            _win32_hotkey(["enter"])
        else:
            code = ord(ch)
            events = (INPUT * 2)(
                INPUT(INPUT_KEYBOARD, _INPUT_UNION(ki=KEYBDINPUT(0, code, KEYEVENTF_UNICODE, 0, None))),
                INPUT(INPUT_KEYBOARD, _INPUT_UNION(ki=KEYBDINPUT(0, code, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP, 0, None))),
            )
            send_input(2, ctypes.byref(events), ctypes.sizeof(INPUT))
        if interval > 0:
            time.sleep(interval)


def press_hotkey(keys: list[str], *, mode: str = "desktop") -> str:
    """Safely execute a keyboard shortcut after restoring focus to the previous window."""
    if not isinstance(keys, list) or not keys:
        return "Error: Missing hotkey keys list."

    cleaned = [_normalize_key_name(k) for k in keys if str(k).strip()]
    if not cleaned:
        return "Error: Missing hotkey keys."

    use_game = str(mode or "desktop").strip().lower() in ("game", "directinput", "scan")
    restore_previous_window(delay=0.1)

    if use_game:
        try:
            import pydirectinput  # type: ignore[import-not-found]

            pydirectinput.PAUSE = 0.0
            for k in cleaned:
                pydirectinput.keyDown(k)
                time.sleep(0.015)
            for k in reversed(cleaned):
                pydirectinput.keyUp(k)
                time.sleep(0.01)
            return f"Pressed {'+'.join(k.upper() for k in cleaned)} (game)."
        except Exception:
            pass
        try:
            _win32_hotkey(cleaned)
            return f"Pressed {'+'.join(k.upper() for k in cleaned)} (game)."
        except Exception as exc:
            return f"Error: Failed to press hotkey ({exc})."

    # Desktop / browser default: standard virtual key events
    try:
        import pyautogui  # type: ignore[import-not-found]

        if len(cleaned) == 1:
            pyautogui.press(cleaned[0])
        else:
            pyautogui.hotkey(*cleaned)
        return f"Pressed {'+'.join(k.upper() for k in cleaned)}."
    except ImportError:
        pass
    except Exception as exc:
        return f"Error: Failed to press hotkey ({exc})."

    try:
        for k in cleaned:
            _desktop_vk_down(k)
            time.sleep(0.012)
        for k in reversed(cleaned):
            _desktop_vk_up(k)
            time.sleep(0.012)
        return f"Pressed {'+'.join(k.upper() for k in cleaned)}."
    except Exception as exc:
        return f"Error: Failed to press hotkey ({exc})."


def _normalize_text_newlines(text: str) -> str:
    """Turn double-escaped literal '\\n' into real newlines when LLMs over-escape JSON."""
    if "\\n" in text and "\n" not in text:
        text = text.replace("\\r\\n", "\n").replace("\\n", "\n")
    return text.replace("\r\n", "\n").replace("\r", "\n")


def type_text(text: str, press_enter: bool = False, interval: float = 0.01) -> str:
    """Type short text directly or paste longer/multi-line text via clipboard."""
    if not isinstance(text, str) or not text:
        return "Error: Missing text to type."

    text = _normalize_text_newlines(text)

    try:
        use_clipboard = len(text) >= 50 or "\n" in text or "\r" in text or not text.isascii()

        if use_clipboard:
            clip_res = set_clipboard(text)
            if clip_res.startswith("Error:"):
                return clip_res
            time.sleep(0.06)
            paste_res = press_hotkey(["ctrl", "v"])
            if paste_res.startswith("Error:"):
                return paste_res
            mode = "pasted"
        else:
            typed = False
            try:
                import pyautogui  # type: ignore[import-not-found]

                pyautogui.write(text, interval=max(0.0, float(interval)))
                typed = True
            except ImportError:
                pass
            if not typed:
                _win32_type_unicode(text, interval=max(0.0, float(interval)))
            mode = "typed"

        if press_enter:
            time.sleep(0.03)
            press_hotkey(["enter"])
            return f"Successfully {mode} text ({len(text)} chars) and pressed Enter."
        return f"Successfully {mode} text ({len(text)} chars)."
    except Exception as exc:
        return f"Error: Failed to type text ({exc})."


def _foreground_window_title() -> str:
    """Return the title of the currently active foreground window."""
    try:
        user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return ""
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return ""
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        return buf.value
    except Exception:
        return ""


def focus_window(title_keyword: str) -> bool:
    """Bring an open window matching `title_keyword` to the foreground."""
    if not isinstance(title_keyword, str) or not title_keyword.strip():
        return False

    needle = title_keyword.strip().lower()

    # Optional pygetwindow path
    try:
        import pygetwindow as gw  # type: ignore[import-not-found]

        for win in gw.getAllWindows():
            title = (getattr(win, "title", "") or "").lower()
            if needle in title:
                try:
                    if getattr(win, "isMinimized", False):
                        win.restore()
                    win.activate()
                    return True
                except Exception:
                    continue
    except ImportError:
        pass
    except Exception:
        pass

    # Reliable zero-dependency Win32 EnumWindows path
    try:
        user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        matched_hwnd: list[int] = []
        SW_RESTORE = 9

        WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

        def _enum_cb(hwnd: int, _lparam: int) -> bool:
            if not user32.IsWindowVisible(hwnd):
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            if needle in buf.value.lower():
                matched_hwnd.append(hwnd)
                return False
            return True

        user32.EnumWindows(WNDENUMPROC(_enum_cb), 0)
        if not matched_hwnd:
            return False

        hwnd = matched_hwnd[0]
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, SW_RESTORE)
        user32.SetForegroundWindow(hwnd)
        time.sleep(0.08)
        return needle in _foreground_window_title().lower() or True
    except Exception:
        return False


def _resolve_user_file_path(raw_path: str, *, default_ext: str = "") -> Path:
    """Expand ~/%VARS%, defaulting bare filenames to ~/Desktop/."""
    expanded = os.path.expandvars(os.path.expanduser(raw_path.strip().strip('"')))
    candidate = Path(expanded)
    if not candidate.is_absolute() and candidate.parent == Path("."):
        candidate = Path.home() / "Desktop" / candidate
    if default_ext and not candidate.suffix:
        candidate = candidate.with_suffix(default_ext)
    return candidate.resolve()


def create_file(path: str, content: str) -> str:
    """Create or overwrite a text/code/markdown file and return its exact path."""
    if not isinstance(path, str) or not path.strip():
        return "Error: Missing file path."
    if content is None:
        return "Error: Missing file content."

    try:
        target = _resolve_user_file_path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        normalized = _normalize_text_newlines(str(content))
        target.write_text(normalized, encoding="utf-8")
        return f"Saved file: {target} ({len(normalized)} chars)."
    except Exception as exc:
        return f"Error: Could not save file '{path}' ({exc})."


def write_in_notepad(text: str, save_path: str | None = None) -> str:
    """Reliably write generated text into Windows Notepad.

    - If `save_path` is provided: writes directly to disk (defaulting bare
      filenames to ~/Desktop/*.txt) and launches Notepad with that file open.
    - If `save_path` is omitted: opens or focuses Notepad, waits until Notepad
      is actually active (up to 3s), then pastes via clipboard (Ctrl+V).
    """
    if not isinstance(text, str) or not text:
        return "Error: Missing text to write in Notepad."

    # Normalize line endings cleanly for Windows Notepad
    clean_text = _normalize_text_newlines(text)

    if save_path and str(save_path).strip():
        try:
            target = _resolve_user_file_path(str(save_path), default_ext=".txt")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(clean_text, encoding="utf-8")
            subprocess.Popen(["notepad.exe", str(target)], shell=False)
            return f"Wrote {len(clean_text)} chars to {target} and opened in Notepad."
        except Exception as exc:
            return f"Error: Failed to save and open in Notepad ({exc})."

    # No save_path: launch or focus Notepad, verify foreground title, then paste
    try:
        if not focus_window("Notepad"):
            subprocess.Popen(["notepad.exe"], shell=False)

        focused = False
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            if "notepad" in _foreground_window_title().lower():
                focused = True
                break
            focus_window("Notepad")
            time.sleep(0.15)

        if not focused:
            # Ultimate reliability fallback: save to temp desktop file? No, report cleanly!
            return "Error: Notepad opened, but did not gain keyboard focus in time to paste."

        time.sleep(0.15)
        clip_res = set_clipboard(clean_text)
        if clip_res.startswith("Error:"):
            return clip_res
        time.sleep(0.05)
        paste_res = press_hotkey(["ctrl", "v"])
        if paste_res.startswith("Error:"):
            return paste_res
        return f"Wrote {len(clean_text)} chars into Notepad."
    except Exception as exc:
        return f"Error: Failed to write in Notepad ({exc})."


# ── v4.0: Real Media Playback & Universal Windows Command Executor ──

_MEDIA_EXTENSIONS = frozenset({".mp4", ".mkv", ".avi", ".mov", ".mp3", ".wav", ".flac"})
_CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

_DESTRUCTIVE_CMD_PATTERNS: tuple[tuple[str, str], ...] = (
    (r"\bremove-item\b", "file/folder deletion (Remove-Item)"),
    (r"(?:^|[;&|]\s*)(?:del|erase|rd|rmdir|ri|rm)\s+", "file/folder deletion"),
    (r"(?:^|[;&|]\s*)(?:format(?:\.com)?\s+[a-z]:|format-volume\b)", "disk formatting"),
    (r"\bdiskpart\b", "disk partitioning"),
    (r"\bbcdedit\b", "boot configuration edit"),
    (r"\b(?:stop-computer|restart-computer|shutdown|logoff)\b", "power/session action"),
    (r"\b(?:set-itemproperty|new-itemproperty|remove-itemproperty)\b", "registry/property modification"),
    (r"\breg\s+(?:add|delete|import|restore)\b", "Windows registry edit"),
    (r"\b(?:taskkill|stop-process)\b", "process termination"),
    (r"\bnet\s+(?:user|localgroup)\b", "account modification"),
    (r"\bset-executionpolicy\b", "PowerShell execution policy change"),
    (r"\bsc\s+delete\b", "Windows service deletion"),
)


def is_destructive_command(command: str) -> tuple[bool, str]:
    """Return (is_destructive, reason) for a shell command string."""
    low = command.strip().lower()
    for pattern, reason in _DESTRUCTIVE_CMD_PATTERNS:
        if re.search(pattern, low):
            return True, reason
    return False, ""


def _find_browser_hwnd() -> int:
    """Locate an already-open Chrome, YouTube, Edge, or Brave window handle."""
    if os.name != "nt":
        return 0
    keywords = ("youtube", "google chrome", "chrome", "microsoft edge", "edge", "brave")
    try:
        import pygetwindow as gw  # type: ignore[import-not-found]

        for kw in keywords:
            for win in gw.getAllWindows():
                title = (getattr(win, "title", "") or "").lower()
                if kw in title and getattr(win, "_hWnd", 0):
                    return int(win._hWnd)
    except Exception:
        pass

    user32 = ctypes.windll.user32  # type: ignore[attr-defined]
    own_pid = os.getpid()
    matches: list[tuple[int, int]] = []  # (priority, hwnd)
    WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

    def _cb(hwnd: int, _lp: int) -> bool:
        if not user32.IsWindowVisible(hwnd) or _hwnd_pid(hwnd) == own_pid:
            return True
        ln = user32.GetWindowTextLengthW(hwnd)
        if ln <= 0:
            return True
        buf = ctypes.create_unicode_buffer(ln + 1)
        user32.GetWindowTextW(hwnd, buf, ln + 1)
        low_t = buf.value.lower()
        for prio, kw in enumerate(keywords):
            if kw in low_t:
                matches.append((prio, int(hwnd)))
                break
        return True

    user32.EnumWindows(WNDENUMPROC(_cb), 0)
    if not matches:
        return 0
    matches.sort(key=lambda x: x[0])
    return matches[0][1]


def navigate_in_current_tab(url_or_query: str, mode: str = "url", *, new_tab: bool = False) -> str:
    """Reuse the currently open Chrome/YouTube/Edge tab via Ctrl+L -> Paste -> Enter."""
    raw = str(url_or_query or "").strip()
    if not raw:
        return "Error: Missing URL or search query."

    m = str(mode or "url").strip().lower()
    if m == "youtube_search":
        target_url = f"https://www.youtube.com/results?search_query={quote_plus(raw)}"
    elif m == "google_search":
        target_url = f"https://www.google.com/search?q={quote_plus(raw)}"
    else:
        target_url = raw if raw.startswith(("http://", "https://")) else f"https://{raw}"

    hwnd = 0 if new_tab else _find_browser_hwnd()
    if hwnd and not new_tab:
        try:
            _activate_hwnd(hwnd)
            time.sleep(0.12)
            set_clipboard(target_url)
            # Focus address bar in the EXACT current tab, paste URL, press Enter
            _desktop_vk_down("ctrl")
            _desktop_press_single("l")
            _desktop_vk_up("ctrl")
            time.sleep(0.06)
            _desktop_vk_down("ctrl")
            _desktop_press_single("v")
            _desktop_vk_up("ctrl")
            time.sleep(0.05)
            _desktop_press_single("enter")
            return f"Certainly, Master. Replacing the current tab with {target_url}."
        except Exception:
            pass

    try:
        if not webbrowser.open(target_url):
            return f"Error: Browser refused to open '{target_url}'."
        return f"Opened {target_url}, Master."
    except Exception as exc:
        return f"Error: Failed to navigate ({exc})."


def search_youtube(query: str, *, new_tab: bool = False) -> str:
    """Search YouTube inside the existing browser tab (never spawns duplicate tabs by default)."""
    if not isinstance(query, str) or not query.strip():
        return "Error: Missing YouTube search query."
    q = query.strip()
    res = navigate_in_current_tab(q, mode="youtube_search", new_tab=new_tab)
    if res.startswith("Error:"):
        return res
    return f"Certainly, Master. Searching YouTube for '{q}' in the current tab." if not new_tab else f"Searching YouTube for '{q}' in a new tab, Master."


def browser_action(action: str) -> str:
    """Focus the active browser window and scroll Shorts/feed or navigate back/forward."""
    act = str(action or "").strip().lower()
    hwnd = _find_browser_hwnd()
    if not hwnd:
        return "Error: No open browser window found, Master."
    _activate_hwnd(hwnd)
    time.sleep(0.10)

    if act in ("next_short", "scroll_down", "down"):
        try:
            import pydirectinput  # type: ignore[import-not-found]

            pydirectinput.press("down")
        except Exception:
            _desktop_press_single("down")
        return "Next Short, Master." if "short" in act else "Scrolled down, Master."
    if act in ("prev_short", "previous_short", "scroll_up", "up"):
        try:
            import pydirectinput  # type: ignore[import-not-found]

            pydirectinput.press("up")
        except Exception:
            _desktop_press_single("up")
        return "Previous Short, Master." if "short" in act else "Scrolled up, Master."
    if act in ("back", "previous_page", "go_back"):
        _desktop_vk_down("alt")
        _desktop_press_single("left")
        _desktop_vk_up("alt")
        return "Going back, Master."
    if act in ("forward", "next_page"):
        _desktop_vk_down("alt")
        _desktop_press_single("right")
        _desktop_vk_up("alt")
        return "Going forward, Master."
    return f"Error: Unsupported browser action '{action}'."


def play_youtube(query: str, *, new_tab: bool = False) -> str:
    """Open and auto-play the first matching YouTube video in the SAME browser tab."""
    if not isinstance(query, str) or not query.strip():
        return "Error: Missing YouTube search query."

    q = query.strip()
    search_url = f"https://www.youtube.com/results?search_query={quote_plus(q)}"
    video_id: str | None = None

    try:
        req = Request(
            search_url,
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"
                ),
                "Accept-Language": "en-US,en;q=0.9",
            },
        )
        with urlopen(req, timeout=6.0) as resp:
            html = resp.read(2_000_000).decode("utf-8", errors="ignore")

        match = re.search(r'"videoId"\s*:\s*"([a-zA-Z0-9_-]{11})"', html)
        if not match:
            match = re.search(r"/watch\?v=([a-zA-Z0-9_-]{11})", html)
        if match:
            video_id = match.group(1)
    except Exception:
        video_id = None

    target_url = f"https://www.youtube.com/watch?v={video_id}&autoplay=1" if video_id else search_url
    nav_res = navigate_in_current_tab(target_url, mode="url", new_tab=new_tab)
    if nav_res.startswith("Error:"):
        return nav_res
    if video_id:
        return f"Playing '{q}' on YouTube in the current tab, Master." if not new_tab else f"Playing '{q}' on YouTube in a new tab, Master."
    return f"Opened YouTube search results for '{q}' in the current tab, Master."


def open_local_media(query: str, extra_dirs: list[str] | None = None) -> str:
    """Search Videos, Downloads, and Desktop for a local media file and play it."""
    if not isinstance(query, str) or not query.strip():
        return "Error: Missing media filename or query."

    raw = query.strip().lower()
    tokens = [t for t in re.split(r"[\s._-]+", raw) if t]

    search_roots: list[Path] = [
        Path.home() / "Videos",
        Path.home() / "Downloads",
        Path.home() / "Desktop",
    ]
    if extra_dirs:
        for d in extra_dirs:
            search_roots.append(Path(os.path.expandvars(os.path.expanduser(d))))

    best_score = 0
    best_path: Path | None = None

    for root in search_roots:
        if not root.exists():
            continue
        try:
            # Shallow walk (max depth 2) keeps searches instant on older drives
            for current_root, dirs, files in os.walk(root):
                rel_depth = len(Path(current_root).relative_to(root).parts)
                if rel_depth >= 2:
                    dirs[:] = []
                for fname in files:
                    ext = Path(fname).suffix.lower()
                    if ext not in _MEDIA_EXTENSIONS:
                        continue
                    stem_low = Path(fname).stem.lower()
                    score = 0
                    if raw == stem_low or raw == fname.lower():
                        score = 100
                    elif raw in stem_low:
                        score = 60
                    elif tokens:
                        hits = sum(1 for t in tokens if t in stem_low)
                        if hits == len(tokens):
                            score = 45 + hits
                        elif hits > 0:
                            score = hits * 10
                    if score > best_score:
                        best_score = score
                        best_path = Path(current_root) / fname
        except PermissionError:
            continue

    if best_path is None:
        return f"Error: No local media file matching '{query.strip()}' found in Videos, Downloads, or Desktop."

    mpv = shutil.which("mpv")
    try:
        if mpv:
            subprocess.Popen([mpv, str(best_path)], shell=False)
        else:
            os.startfile(str(best_path))  # type: ignore[attr-defined]
        return f"Playing local media: {best_path.name}"
    except Exception as exc:
        return f"Error: Could not open '{best_path.name}' ({exc})."


def run_windows_command(
    command: str,
    shell: str = "powershell",
    requires_confirmation: bool = False,
    *,
    timeout: int = 60,
    max_output: int = 4000,
    _confirmed: bool = False,
) -> str:
    """Execute a PowerShell or CMD command on Windows 10 (60s default timeout, 4000-char output)."""
    if not isinstance(command, str) or not command.strip():
        return "Error: Missing command to execute."

    cmd = command.strip()
    is_bad, reason = is_destructive_command(cmd)
    if (requires_confirmation or is_bad) and not _confirmed:
        why = reason or "explicitly flagged as high-impact"
        return f"Error: Confirmation required before running command ({why})."

    eff_timeout = max(5, min(120, int(timeout)))
    eff_limit = max(200, min(8000, int(max_output)))

    sh = (shell or "powershell").strip().lower()
    if sh in ("cmd", "command", "command prompt"):
        argv = ["cmd", "/c", cmd]
    else:
        argv = ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", cmd]

    try:
        proc = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            timeout=eff_timeout,
            creationflags=_CREATE_NO_WINDOW,
        )
        stdout = (proc.stdout or "").strip()
        stderr = (proc.stderr or "").strip()

        def _trim(s: str, limit: int = eff_limit) -> str:
            return (s[: limit - 3] + "...") if len(s) > limit else s

        if proc.returncode != 0:
            detail = _trim(stderr or stdout or f"exit code {proc.returncode}")
            return f"Error: Command failed ({detail})."
        if stdout:
            return _trim(stdout)
        return "Command completed successfully."
    except subprocess.TimeoutExpired:
        return f"Error: Command timed out after {eff_timeout} seconds."
    except Exception as exc:
        return f"Error: Failed to execute command ({exc})."


# ── v5.0: Window Management & Non-Blocking Timers ──

def _find_window_hwnd(title_keyword: str | None = None) -> int | None:
    """Return the matched visible window HWND, or the foreground window if title is omitted."""
    user32 = ctypes.windll.user32  # type: ignore[attr-defined]
    if not title_keyword or not title_keyword.strip():
        hwnd = int(user32.GetForegroundWindow() or 0)
        return hwnd or None

    needle = title_keyword.strip().lower()
    matched: list[int] = []
    WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

    def _enum_cb(hwnd: int, _lparam: int) -> bool:
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        if needle in buf.value.lower():
            matched.append(int(hwnd))
            return False
        return True

    user32.EnumWindows(WNDENUMPROC(_enum_cb), 0)
    return matched[0] if matched else None


def _get_monitor_work_area(hwnd: int) -> tuple[int, int, int, int]:
    """Return (left, top, width, height) of the monitor work area containing `hwnd`."""
    class RECT(ctypes.Structure):
        _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long), ("right", ctypes.c_long), ("bottom", ctypes.c_long)]

    class MONITORINFO(ctypes.Structure):
        _fields_ = [("cbSize", ctypes.c_ulong), ("rcMonitor", RECT), ("rcWork", RECT), ("dwFlags", ctypes.c_ulong)]

    user32 = ctypes.windll.user32  # type: ignore[attr-defined]
    MONITOR_DEFAULTTONEAREST = 2
    hmon = user32.MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST)
    info = MONITORINFO()
    info.cbSize = ctypes.sizeof(MONITORINFO)
    if user32.GetMonitorInfoW(hmon, ctypes.byref(info)):
        w = info.rcWork.right - info.rcWork.left
        h = info.rcWork.bottom - info.rcWork.top
        return info.rcWork.left, info.rcWork.top, w, h
    return 0, 0, int(user32.GetSystemMetrics(0)), int(user32.GetSystemMetrics(1))


def manage_window(action: str, title: str | None = None) -> str:
    """Manage windows & virtual desktops: minimize, maximize, restore, focus, close,
    snap_left, snap_right, always_on_top, minimize_all, task_view, desktop_left, desktop_right."""
    if not isinstance(action, str) or not action.strip():
        return "Error: Missing window action."

    act = action.strip().lower().replace(" ", "_").replace("-", "_")
    # Global desktop-level shortcuts (do not require target HWND)
    if act in ("minimize_all", "show_desktop", "desktop"):
        _win32_hotkey(["win", "d"])
        return "Minimized all windows (Show Desktop)."
    if act in ("task_view", "overview"):
        _win32_hotkey(["win", "tab"])
        return "Opened Task View."
    if act in ("desktop_left", "prev_desktop", "previous_desktop"):
        _win32_hotkey(["ctrl", "win", "left"])
        return "Switched to previous virtual desktop."
    if act in ("desktop_right", "next_desktop"):
        _win32_hotkey(["ctrl", "win", "right"])
        return "Switched to next virtual desktop."

    hwnd = _find_window_hwnd(title)
    if hwnd is None:
        target_desc = f"matching '{title}'" if title else "currently in focus"
        return f"Error: No window found {target_desc}."

    user32 = ctypes.windll.user32  # type: ignore[attr-defined]
    SW_MINIMIZE = 6
    SW_MAXIMIZE = 3
    SW_RESTORE = 9
    SWP_NOZORDER = 0x0004
    SWP_NOMOVE = 0x0002
    SWP_NOSIZE = 0x0001
    SWP_SHOWWINDOW = 0x0040
    GWL_EXSTYLE = -20
    WS_EX_TOPMOST = 0x0008
    HWND_TOPMOST = -1
    HWND_NOTOPMOST = -2
    WM_CLOSE = 0x0010

    try:
        if act == "minimize":
            user32.ShowWindow(hwnd, SW_MINIMIZE)
            return f"Minimized {title or 'active window'}."
        if act == "maximize":
            user32.ShowWindow(hwnd, SW_MAXIMIZE)
            return f"Maximized {title or 'active window'}."
        if act == "restore":
            user32.ShowWindow(hwnd, SW_RESTORE)
            return f"Restored {title or 'active window'}."
        if act in ("switch_to", "focus", "switch"):
            if user32.IsIconic(hwnd):
                user32.ShowWindow(hwnd, SW_RESTORE)
            user32.SetForegroundWindow(hwnd)
            return f"Switched to {title or 'window'}."
        if act == "close":
            user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
            return f"Closed {title or 'active window'}."
        if act in ("always_on_top", "pin", "topmost"):
            ex_style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
            is_top = bool(ex_style & WS_EX_TOPMOST)
            new_z = HWND_NOTOPMOST if is_top else HWND_TOPMOST
            user32.SetWindowPos(hwnd, new_z, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE)
            state_lbl = "unpinned from top" if is_top else "pinned always on top"
            return f"{title or 'Active window'} {state_lbl}."
        if act in ("snap_left", "snap_right"):
            user32.ShowWindow(hwnd, SW_RESTORE)
            left, top, width, height = _get_monitor_work_area(hwnd)
            half_w = width // 2
            x = left if act == "snap_left" else left + half_w
            user32.SetWindowPos(hwnd, 0, x, top, half_w, height, SWP_NOZORDER | SWP_SHOWWINDOW)
            side = "left" if act == "snap_left" else "right"
            return f"Snapped {title or 'active window'} {side}."
        return f"Error: Unsupported window action '{action}'."
    except Exception as exc:
        return f"Error: Window action '{act}' failed ({exc})."


# ── v13.4: Hardware, Power, Connectivity, Mouse & RAM Autonomy ───────────────

def _run_ps_quiet(script: str, timeout: float = 6.0) -> tuple[int, str, str]:
    flags = 0x08000000 if os.name == "nt" else 0
    proc = subprocess.run(
        ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", script],
        capture_output=True,
        text=True,
        timeout=timeout,
        creationflags=flags,
    )
    return proc.returncode, (proc.stdout or "").strip(), (proc.stderr or "").strip()


def _get_current_brightness() -> int | None:
    try:
        import screen_brightness_control as sbc  # type: ignore[import-not-found]
        vals = sbc.get_brightness()
        if vals:
            return int(vals[0] if isinstance(vals, (list, tuple)) else vals)
    except Exception:
        pass
    try:
        rc, out, _ = _run_ps_quiet(
            "(Get-WmiObject -Namespace root/WMI -Class WmiMonitorBrightness -ErrorAction Stop).CurrentBrightness"
        )
        if rc == 0 and out.strip().isdigit():
            return int(out.strip())
    except Exception:
        pass
    return None


def set_brightness(level: int) -> str:
    """Set Windows display brightness (0-100%); fails gracefully on unsupported desktop monitors."""
    try:
        lvl = max(0, min(100, int(round(float(level)))))
    except (TypeError, ValueError):
        return f"Error: Invalid brightness level '{level}'."

    try:
        import screen_brightness_control as sbc  # type: ignore[import-not-found]
        sbc.set_brightness(lvl)
        return f"Display brightness set to {lvl}%."
    except ImportError:
        pass
    except Exception:
        pass

    try:
        rc, _out, err = _run_ps_quiet(
            f"(Get-WmiObject -Namespace root/WMI -Class WmiMonitorBrightnessMethods -ErrorAction Stop).WmiSetBrightness(1, {lvl})"
        )
        if rc == 0:
            return f"Display brightness set to {lvl}%."
        if "not supported" in err.lower() or "invalid" in err.lower():
            return "Display brightness control is not supported by this desktop monitor, Master."
        return "Display brightness control is not available on this monitor (no DDC/CI or WMI support), Master."
    except Exception:
        return "Display brightness control is not supported by this desktop monitor, Master."


def adjust_brightness(delta: int) -> str:
    """Adjust display brightness relatively up or down."""
    cur = _get_current_brightness()
    if cur is None:
        return "Display brightness control is not supported by this desktop monitor, Master."
    target = max(0, min(100, cur + int(round(delta))))
    return set_brightness(target)


def toggle_network(target: str, state: str = "on") -> str:
    """Enable/disable Wi-Fi or Bluetooth adapter; falls back to Windows Settings URI if non-admin."""
    tgt = str(target or "").strip().lower().replace("-", "")
    st = str(state or "on").strip().lower()
    if tgt not in ("wifi", "bluetooth"):
        return f"Error: Unsupported network target '{target}' (use 'wifi' or 'bluetooth')."
    if st not in ("on", "off", "enable", "disable"):
        return f"Error: Unsupported state '{state}' (use 'on' or 'off')."
    enable = st in ("on", "enable")
    verb = "Enable-NetAdapter" if enable else "Disable-NetAdapter"
    pattern = "*Wi-Fi*" if tgt == "wifi" else "*Bluetooth*"
    label = "Wi-Fi" if tgt == "wifi" else "Bluetooth"
    settings_uri = "ms-settings:network-wifi" if tgt == "wifi" else "ms-settings:bluetooth"

    try:
        ps = (
            f"$a = Get-NetAdapter -Name '{pattern}' -ErrorAction Stop; "
            f"{verb} -InputObject $a -Confirm:$false -ErrorAction Stop"
        )
        rc, _out, err = _run_ps_quiet(ps, timeout=8.0)
        if rc == 0:
            return f"{label} turned {'ON' if enable else 'OFF'}."
    except Exception:
        pass

    # Graceful fallback: open exact Windows Settings page (non-admin friendly)
    try:
        os.startfile(settings_uri)  # type: ignore[attr-defined]
        return f"Admin privileges required to toggle {label} directly — opened {label} Settings for you, Master."
    except OSError as exc:
        return f"Error: Could not toggle {label} or open Settings ({exc})."


def power_action(action: str) -> str:
    """Windows power & session control: lock, sleep, hibernate, restart, shutdown_pc, sign_out, empty_recycle_bin."""
    act = str(action or "").strip().lower().replace(" ", "_").replace("-", "_")
    if act in ("lock", "lock_pc", "lock_screen"):
        return lock_pc()
    if act == "sleep":
        try:
            ctypes.windll.powrprof.SetSuspendState(0, 1, 0)  # type: ignore[attr-defined]
            return "Putting PC to sleep, Master."
        except Exception as exc:
            return f"Error: Sleep failed ({exc})."
    if act == "hibernate":
        try:
            subprocess.Popen(["shutdown", "/h"], shell=False)
            return "Hibernating PC, Master."
        except OSError as exc:
            return f"Error: Hibernate failed ({exc})."
    if act == "empty_recycle_bin":
        try:
            # SHERB_NOCONFIRMATION | SHERB_NOPROGRESSUI | SHERB_NOSOUND = 0x7
            hr = int(ctypes.windll.shell32.SHEmptyRecycleBinW(None, None, 0x07))  # type: ignore[attr-defined]
            if hr in (0, -2147418113):  # S_OK or E_UNEXPECTED (already empty)
                return "Recycle Bin emptied, Master."
            return f"Recycle Bin cleanup returned status {hr:#x}."
        except Exception as exc:
            return f"Error: Could not empty Recycle Bin ({exc})."
    if act in ("restart", "restart_pc", "reboot"):
        try:
            subprocess.Popen(["shutdown", "/r", "/t", "0"], shell=False)
            return "Restarting Windows now, Master."
        except OSError as exc:
            return f"Error: Restart failed ({exc})."
    if act in ("shutdown_pc", "shutdown"):
        try:
            subprocess.Popen(["shutdown", "/s", "/t", "0"], shell=False)
            return "Shutting down Windows now, Master."
        except OSError as exc:
            return f"Error: Shutdown failed ({exc})."
    if act in ("sign_out", "log_off", "logoff"):
        try:
            subprocess.Popen(["shutdown", "/l"], shell=False)
            return "Signing out of Windows, Master."
        except OSError as exc:
            return f"Error: Sign out failed ({exc})."
    return f"Error: Unsupported power action '{action}'."


def mouse_action(action: str, arg1: Any = None, arg2: Any = None) -> str:
    """Universal zero-dependency Win32 mouse & wheel control."""
    act = str(action or "").strip().lower().replace(" ", "_").replace("-", "_")
    user32 = ctypes.windll.user32  # type: ignore[attr-defined]
    MOUSEEVENTF_LEFTDOWN = 0x0002
    MOUSEEVENTF_LEFTUP = 0x0004
    MOUSEEVENTF_RIGHTDOWN = 0x0008
    MOUSEEVENTF_RIGHTUP = 0x0010
    MOUSEEVENTF_WHEEL = 0x0800

    try:
        if act == "click":
            user32.mouse_event(MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
            user32.mouse_event(MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
            return "Left click performed."
        if act == "double_click":
            for _ in range(2):
                user32.mouse_event(MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
                user32.mouse_event(MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
                time.sleep(0.06)
            return "Double click performed."
        if act == "right_click":
            user32.mouse_event(MOUSEEVENTF_RIGHTDOWN, 0, 0, 0, 0)
            user32.mouse_event(MOUSEEVENTF_RIGHTUP, 0, 0, 0, 0)
            return "Right click performed."
        if act in ("scroll_up", "scroll_down"):
            clicks = 5
            if arg1 is not None and str(arg1).strip():
                m = re.search(r"\d+", str(arg1))
                if m:
                    clicks = max(1, min(30, int(m.group(0))))
            delta = 120 * clicks if act == "scroll_up" else -120 * clicks
            user32.mouse_event(MOUSEEVENTF_WHEEL, 0, 0, delta, 0)
            return f"Scrolled {'up' if act == 'scroll_up' else 'down'} ({clicks})."
        if act in ("move_to", "move"):
            if arg1 is None or arg2 is None:
                return "Error: move_to requires X and Y coordinates."
            x, y = int(float(arg1)), int(float(arg2))
            user32.SetCursorPos(x, y)
            return f"Moved cursor to ({x}, {y})."
        return f"Error: Unsupported mouse action '{action}'."
    except Exception as exc:
        return f"Error: Mouse action '{act}' failed ({exc})."


def list_heavy_apps(top_n: int = 5) -> str:
    """Return top RAM/CPU-hungry non-system apps (safe for one-command close_app cleanup)."""
    n = max(1, min(15, int(top_n)))
    grouped: dict[str, dict[str, float]] = {}
    for proc in psutil.process_iter(["name", "memory_info", "cpu_percent"]):
        try:
            name = (proc.info.get("name") or "").strip()
            low = name.lower()
            if not name or low in PROTECTED_PROCESSES or "idle" in low or low == "jarviscore.exe":
                continue
            mem = proc.info.get("memory_info")
            mb = (mem.rss / (1024 ** 2)) if mem else 0.0
            cpu = float(proc.info.get("cpu_percent") or 0.0)
            entry = grouped.setdefault(name, {"mb": 0.0, "cpu": 0.0, "count": 0.0})
            entry["mb"] += mb
            entry["cpu"] += cpu
            entry["count"] += 1.0
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue

    if not grouped:
        return "No heavy non-system apps detected, Master."
    ranked = sorted(grouped.items(), key=lambda kv: kv[1]["mb"], reverse=True)[:n]
    mem = psutil.virtual_memory()
    lines = [
        f"RAM Usage: {mem.percent:.0f}% ({mem.used / (1024**3):.1f}/{mem.total / (1024**3):.1f} GB) — Top {len(ranked)} heavy apps:"
    ]
    for i, (name, st) in enumerate(ranked, 1):
        cnt = int(st["count"])
        suffix = f" ({cnt} procs)" if cnt > 1 else ""
        lines.append(f"{i}. {name}{suffix} — {st['mb']:.0f} MB RAM")
    lines.append("Say 'close <app>' to free memory instantly, Master.")
    return "\n".join(lines)


def free_ram() -> str:
    """Quick RAM check + top 5 heavy non-system apps ready for termination."""
    return list_heavy_apps(top_n=5)


# ── v13.5: Admin Mode, Winget, Services, Startup, Diagnostics, Tasks & UI Automation ──

def is_admin() -> bool:
    """Return True if JarvisCore is currently running with Windows Administrator privileges."""
    if os.name != "nt":
        return False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())  # type: ignore[attr-defined]
    except Exception:
        return False


def admin_status() -> str:
    if is_admin():
        return "JarvisCore is running in ELEVATED ADMINISTRATOR mode, Master. Full system control is active."
    return (
        "JarvisCore is running in standard USER mode, Master. "
        "Launch Run_JarvisCore_Admin.bat and approve the Windows UAC prompt for Administrator privileges."
    )


def relaunch_as_admin() -> str:
    """Request official Windows UAC elevation to relaunch JarvisCore as Administrator."""
    if os.name != "nt":
        return "Error: UAC elevation is only supported on Windows."
    if is_admin():
        return "JarvisCore is already running as Administrator, Master."
    try:
        from core.paths import get_app_dir
        import sys as _sys

        app_dir = get_app_dir()
        if getattr(_sys, "frozen", False):
            exe = str(_sys.executable)
            params = ""
        else:
            py_exe = str(_sys.executable)
            main_py = str(app_dir / "main.py")
            exe = py_exe
            params = f'"{main_py}"'

        # Official Windows UAC prompt ("runas") — never bypasses UAC
        rc = int(ctypes.windll.shell32.ShellExecuteW(None, "runas", exe, params, str(app_dir), 1))  # type: ignore[attr-defined]
        if rc <= 32:
            return "Error: Windows UAC elevation was declined or cancelled, Master."
        return SHUTDOWN_SIGNAL
    except Exception as exc:
        return f"Error: Could not request Administrator relaunch ({exc})."


def _trim_output(text: str, limit: int = 3500) -> str:
    s = (text or "").strip()
    return (s[: limit - 3] + "...") if len(s) > limit else s


def winget_app(action: str, app: str = "") -> str:
    """Manage Windows software via `winget`: search, install, uninstall, upgrade, list."""
    if not shutil.which("winget"):
        return "Error: winget (App Installer) is not available on this Windows 10 machine, Master."
    act = str(action or "").strip().lower()
    target = str(app or "").strip()

    if act == "list":
        argv = ["winget", "list", "--accept-source-agreements"]
        if target:
            argv.extend(["--query", target])
    elif act == "search":
        if not target:
            return "Error: Specify an app name to search with winget."
        argv = ["winget", "search", target, "--accept-source-agreements"]
    elif act == "install":
        if not target:
            return "Error: Specify an app name or package ID to install."
        argv = ["winget", "install", target, "--accept-package-agreements", "--accept-source-agreements", "--silent"]
    elif act == "uninstall":
        if not target:
            return "Error: Specify an app name or package ID to uninstall."
        argv = ["winget", "uninstall", target, "--accept-source-agreements", "--silent"]
    elif act == "upgrade":
        if not target or target.lower() == "all":
            argv = ["winget", "upgrade", "--all", "--accept-package-agreements", "--accept-source-agreements"]
        else:
            argv = ["winget", "upgrade", target, "--accept-package-agreements", "--accept-source-agreements"]
    else:
        return f"Error: Unsupported winget action '{action}' (use search, install, uninstall, upgrade, or list)."

    try:
        proc = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            timeout=90,
            creationflags=_CREATE_NO_WINDOW,
        )
        out = _trim_output((proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else ""), 3500)
        if proc.returncode != 0:
            return f"Error: winget {act} failed ({out or f'exit {proc.returncode}'})."
        return out or f"winget {act} completed, Master."
    except subprocess.TimeoutExpired:
        return f"Error: winget {act} timed out after 90 seconds."
    except Exception as exc:
        return f"Error: winget {act} failed ({exc})."


def _ps_quote(value: str) -> str:
    return "'" + str(value or "").replace("'", "''") + "'"


def manage_service(action: str, name: str = "") -> str:
    """Inspect, start, stop, or restart Windows services cleanly via PowerShell."""
    act = str(action or "list").strip().lower()
    svc = str(name or "").strip()

    if act == "list":
        ps = (
            "Get-Service | Where-Object { $_.Status -eq 'Running' } | "
            "Sort-Object DisplayName | Select-Object -First 35 Name, Status, DisplayName | "
            "Format-Table -AutoSize | Out-String -Width 140"
        )
    elif act == "status":
        if not svc:
            return "Error: Specify a service name."
        ps = (
            f"Get-Service -Name {_ps_quote(svc)} -ErrorAction Stop | "
            "Select-Object Name, Status, StartType, DisplayName | Format-List | Out-String"
        )
    elif act in ("start", "stop", "restart"):
        if not svc:
            return f"Error: Specify a service name to {act}."
        verb = {"start": "Start-Service", "stop": "Stop-Service", "restart": "Restart-Service"}[act]
        ps = f"{verb} -Name {_ps_quote(svc)} -ErrorAction Stop; Get-Service -Name {_ps_quote(svc)} | Select-Object Name, Status | Format-Table -AutoSize | Out-String"
    else:
        return f"Error: Unsupported service action '{action}' (use list, status, start, stop, or restart)."

    try:
        rc, out, err = _run_ps_quiet(ps, timeout=20.0)
        if rc != 0:
            low_err = (err or out).lower()
            if "access is denied" in low_err or "permission" in low_err or "openmanager" in low_err:
                return f"Error: Administrator rights required to {act} '{svc}'. Launch Run_JarvisCore_Admin.bat, Master."
            return f"Error: Service {act} failed ({_trim_output(err or out, 600)})."
        return _trim_output(out or f"Service '{svc}' {act} completed, Master.", 3500)
    except Exception as exc:
        return f"Error: Service {act} failed ({exc})."


def list_startup_apps() -> str:
    """List Windows startup apps from HKCU/HKLM Run keys and Startup folders."""
    ps = (
        "$items = @(); "
        "foreach ($rp in @('HKCU:\\Software\\Microsoft\\Windows\\CurrentVersion\\Run','HKLM:\\Software\\Microsoft\\Windows\\CurrentVersion\\Run')) { "
        "  if (Test-Path $rp) { "
        "    $scope = if ($rp.StartsWith('HKCU')) { 'USER' } else { 'SYS ' }; "
        "    $props = (Get-ItemProperty $rp).PSObject.Properties | Where-Object { $_.Name -notlike 'PS*' }; "
        "    foreach ($p in $props) { $items += \"$scope | $($p.Name) = $($p.Value)\" } "
        "  } "
        "}; "
        "foreach ($sf in @(\"$env:APPDATA\\Microsoft\\Windows\\Start Menu\\Programs\\Startup\",\"$env:ProgramData\\Microsoft\\Windows\\Start Menu\\Programs\\Startup\")) { "
        "  if (Test-Path $sf) { Get-ChildItem $sf -File | ForEach-Object { $items += \"FLDR | $($_.Name)\" } } "
        "}; "
        "if ($items.Count -eq 0) { 'No startup entries found.' } else { $items -join \"`n\" }"
    )
    try:
        rc, out, err = _run_ps_quiet(ps, timeout=12.0)
        if rc != 0:
            return f"Error: Could not read startup apps ({_trim_output(err or out, 500)})."
        return "Startup Apps:\n" + _trim_output(out, 3500)
    except Exception as exc:
        return f"Error: Could not read startup apps ({exc})."


def manage_startup_app(action: str, name: str = "") -> str:
    """List or remove a Windows startup Run-key entry (confirmation required for removal)."""
    act = str(action or "list").strip().lower()
    if act == "list":
        return list_startup_apps()
    target = str(name or "").strip()
    if not target:
        return f"Error: Specify a startup entry name to {act}."
    if act in ("remove", "disable", "delete"):
        ps = (
            f"$n = {_ps_quote(target)}; $removed = $false; "
            "foreach ($rp in @('HKCU:\\Software\\Microsoft\\Windows\\CurrentVersion\\Run','HKLM:\\Software\\Microsoft\\Windows\\CurrentVersion\\Run')) { "
            "  if (Test-Path $rp) { "
            "    $item = Get-ItemProperty -Path $rp -Name $n -ErrorAction SilentlyContinue; "
            "    if ($null -ne $item) { Remove-ItemProperty -Path $rp -Name $n -ErrorAction Stop; $removed = $true } "
            "  } "
            "}; "
            "if ($removed) { \"Removed startup entry '$n'.\" } else { \"NOT_FOUND\" }"
        )
        try:
            rc, out, err = _run_ps_quiet(ps, timeout=12.0)
            if rc != 0:
                if "access" in (err or "").lower() or "denied" in (err or "").lower():
                    return f"Error: Administrator rights required to remove system startup entry '{target}'. Launch Run_JarvisCore_Admin.bat, Master."
                return f"Error: Startup removal failed ({_trim_output(err or out, 500)})."
            if "NOT_FOUND" in out:
                return f"Error: No startup Run-key entry named '{target}' found."
            return out.strip()
        except Exception as exc:
            return f"Error: Startup removal failed ({exc})."
    return f"Error: Unsupported startup action '{action}' (use list, disable, or remove)."


def network_diagnostics(target: str = "1.1.1.1") -> str:
    """Fast local IP, DNS, adapter link info, public IP, and ping latency diagnostics."""
    host = re.sub(r"[^A-Za-z0-9.\-:]", "", str(target or "1.1.1.1")) or "1.1.1.1"
    lines: list[str] = [f"Host: {socket.gethostname() if 'socket' in globals() else os.environ.get('COMPUTERNAME', 'PC')}"]

    # Fast local IP via UDP route trick (zero network packets sent, <1ms)
    try:
        import socket as _sock
        s = _sock.socket(_sock.AF_INET, _sock.SOCK_DGRAM)
        s.settimeout(1.0)
        try:
            s.connect(("1.1.1.1", 80))
            local_ip = s.getsockname()[0]
        finally:
            s.close()
        lines.append(f"Local IPv4: {local_ip}")
    except Exception:
        lines.append("Local IPv4: unavailable")

    # Fast ping via native ping.exe (~1-2s max)
    try:
        proc = subprocess.run(
            ["ping", "-n", "2", "-w", "1000", host],
            capture_output=True,
            text=True,
            timeout=5.0,
            creationflags=_CREATE_NO_WINDOW,
        )
        m_avg = re.search(r"Average\s*=\s*(\d+ms)", proc.stdout or "", re.IGNORECASE)
        if m_avg:
            lines.append(f"Ping ({host}): {m_avg.group(1)}")
        else:
            lines.append(f"Ping ({host}): timeout")
    except Exception:
        lines.append(f"Ping ({host}): unavailable")

    # DNS servers via ipconfig /all (fast, no CIM cold start)
    try:
        ipc = subprocess.run(
            ["ipconfig", "/all"],
            capture_output=True,
            text=True,
            timeout=5.0,
            creationflags=_CREATE_NO_WINDOW,
        )
        dns_ips: list[str] = []
        in_dns = False
        for raw_ln in (ipc.stdout or "").splitlines():
            ln = raw_ln.strip()
            if ln.lower().startswith("dns servers"):
                in_dns = True
                part = ln.split(":", 1)[-1].strip()
                if part and re.match(r"^\d+\.\d+\.\d+\.\d+$", part):
                    dns_ips.append(part)
            elif in_dns:
                if re.match(r"^\d+\.\d+\.\d+\.\d+$", ln):
                    dns_ips.append(ln)
                else:
                    in_dns = False
        if dns_ips:
            lines.append("DNS: " + ", ".join(dict.fromkeys(dns_ips[:4])))
    except Exception:
        pass

    # Quick public IP lookup (graceful offline)
    try:
        req = Request("https://api.ipify.org", headers={"User-Agent": "JarvisCore/13.5"})
        with urlopen(req, timeout=3.0) as resp:
            pub_ip = resp.read().decode("utf-8", errors="ignore").strip()
            if pub_ip:
                lines.append(f"Public IP: {pub_ip}")
    except Exception:
        lines.append("Public IP: unavailable (offline or blocked)")
    return "\n".join(lines)


def scheduled_task(action: str, name: str = "") -> str:
    """List, run, disable, or delete Windows Scheduled Tasks."""
    act = str(action or "list").strip().lower()
    task = str(name or "").strip()

    if act == "list":
        ps = (
            "Get-ScheduledTask | Where-Object { $_.State -ne 'Disabled' -and $_.TaskPath -notlike '\\Microsoft\\Windows\\*' } | "
            "Select-Object -First 30 TaskName, State, TaskPath | Format-Table -AutoSize | Out-String -Width 140"
        )
    elif act == "run":
        if not task:
            return "Error: Specify a scheduled task name to run."
        ps = f"Start-ScheduledTask -TaskName {_ps_quote(task)} -ErrorAction Stop; \"Started task '{task}'.\""
    elif act == "disable":
        if not task:
            return "Error: Specify a scheduled task name to disable."
        ps = f"Disable-ScheduledTask -TaskName {_ps_quote(task)} -ErrorAction Stop; \"Disabled task '{task}'.\""
    elif act == "delete":
        if not task:
            return "Error: Specify a scheduled task name to delete."
        ps = f"Unregister-ScheduledTask -TaskName {_ps_quote(task)} -Confirm:$false -ErrorAction Stop; \"Deleted task '{task}'.\""
    else:
        return f"Error: Unsupported scheduled_task action '{action}' (use list, run, disable, or delete)."

    try:
        rc, out, err = _run_ps_quiet(ps, timeout=20.0)
        if rc != 0:
            if "access is denied" in (err or "").lower():
                return f"Error: Administrator rights required for scheduled task '{task}'. Launch Run_JarvisCore_Admin.bat, Master."
            return f"Error: Scheduled task {act} failed ({_trim_output(err or out, 500)})."
        return _trim_output(out or f"Scheduled task {act} completed, Master.", 3500)
    except Exception as exc:
        return f"Error: Scheduled task {act} failed ({exc})."


def list_ui_elements(window_title: str | None = None, max_items: int = 40) -> str:
    """List clickable Windows UI Automation controls in the active (or matched) window."""
    hwnd = _find_window_hwnd(window_title) if window_title else _find_best_external_window()
    if not hwnd:
        return "Error: No active external window found to inspect."
    ps = (
        "Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes; "
        f"$root = [System.Windows.Automation.AutomationElement]::FromHandle([IntPtr]{int(hwnd)}); "
        "if ($null -eq $root) { throw 'Cannot attach UIAutomation to window' }; "
        "$types = @("
        "  [System.Windows.Automation.ControlType]::Button,"
        "  [System.Windows.Automation.ControlType]::Hyperlink,"
        "  [System.Windows.Automation.ControlType]::MenuItem,"
        "  [System.Windows.Automation.ControlType]::TabItem,"
        "  [System.Windows.Automation.ControlType]::CheckBox,"
        "  [System.Windows.Automation.ControlType]::ComboBox"
        "); "
        "$els = $root.FindAll([System.Windows.Automation.TreeScope]::Descendants, [System.Windows.Automation.Condition]::TrueCondition); "
        "$out = New-Object System.Collections.Generic.List[string]; "
        f"foreach ($e in $els) {{ if ($out.Count -ge {int(max_items)}) {{ break }}; "
        "  try { $ct = $e.Current.ControlType; $nm = ($e.Current.Name -replace '\\s+', ' ').Trim(); "
        "    if ($nm -and ($types -contains $ct) -and -not $e.Current.IsOffscreen) { "
        "      $out.Add(\"[$($ct.ProgrammaticName -replace 'ControlType\\.','')] $nm\") } } catch {} }; "
        "if ($out.Count -eq 0) { 'No named clickable UI elements detected (app may use custom canvas rendering).' } "
        "else { \"Window: $($root.Current.Name)`n\" + ($out -join \"`n\") }"
    )
    try:
        rc, out, err = _run_ps_quiet(ps, timeout=12.0)
        if rc != 0:
            return f"Error: UI inspection failed ({_trim_output(err or out, 400)})."
        return _trim_output(out, 3500)
    except Exception as exc:
        return f"Error: UI inspection failed ({exc})."


def click_ui_element(name: str, window_title: str | None = None) -> str:
    """Locate a named control via Windows UI Automation and invoke or click its center."""
    target_name = str(name or "").strip()
    if not target_name:
        return "Error: Missing UI element name to click."
    hwnd = _find_window_hwnd(window_title) if window_title else _find_best_external_window()
    if not hwnd:
        return "Error: No active external window found."
    _activate_hwnd(hwnd)
    time.sleep(0.08)

    ps = (
        "Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes; "
        f"$needle = {_ps_quote(target_name)}.ToLower(); "
        f"$root = [System.Windows.Automation.AutomationElement]::FromHandle([IntPtr]{int(hwnd)}); "
        "if ($null -eq $root) { throw 'Cannot attach UIAutomation to window' }; "
        "$els = $root.FindAll([System.Windows.Automation.TreeScope]::Descendants, [System.Windows.Automation.Condition]::TrueCondition); "
        "$best = $null; $bestScore = 99; "
        "foreach ($e in $els) { "
        "  try { $nm = ($e.Current.Name -replace '\\s+', ' ').Trim(); if (-not $nm -or $e.Current.IsOffscreen) { continue }; "
        "    $nl = $nm.ToLower(); "
        "    if ($nl -eq $needle) { $best = $e; $bestScore = 0; break } "
        "    elseif ($nl.Contains($needle) -and $bestScore -gt 1) { $best = $e; $bestScore = 1 } "
        "  } catch {} "
        "}; "
        "if ($null -eq $best) { Write-Output 'NOT_FOUND'; exit 0 }; "
        "$inv = $null; "
        "if ($best.TryGetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern, [ref]$inv)) { "
        "  $inv.Invoke(); Write-Output \"INVOKED:$($best.Current.Name)\"; exit 0 "
        "}; "
        "$r = $best.Current.BoundingRectangle; "
        "if ($r.Width -gt 0 -and $r.Height -gt 0) { "
        "  $cx = [int]($r.X + $r.Width / 2); $cy = [int]($r.Y + $r.Height / 2); "
        "  Write-Output \"COORDS:$cx,$cy:$($best.Current.Name)\"; exit 0 "
        "}; "
        "Write-Output 'NO_BOUNDS'"
    )
    try:
        rc, out, err = _run_ps_quiet(ps, timeout=12.0)
        if rc != 0:
            return f"Error: UI click failed ({_trim_output(err or out, 400)})."
        res = out.strip().splitlines()[-1] if out.strip() else ""
        if res.startswith("INVOKED:"):
            return f"Clicked '{res[8:].strip()}' via UI Automation, Master."
        if res.startswith("COORDS:"):
            _, coord_part, label = res.split(":", 2)
            x_s, y_s = coord_part.split(",", 1)
            mouse_action("move_to", int(x_s), int(y_s))
            time.sleep(0.05)
            mouse_action("click")
            return f"Clicked '{label.strip()}' at ({x_s}, {y_s}), Master."
        if res == "NOT_FOUND":
            return f"Error: Could not find a clickable element named '{target_name}' in the active window."
        return f"Error: Element '{target_name}' has no invocable pattern or visible bounds."
    except Exception as exc:
        return f"Error: UI click failed ({exc})."


# ── v13.7: Executive Briefing & Stark Protocols (True J.A.R.V.I.S. Presence) ──

def generate_briefing() -> str:
    """Build a crisp J.A.R.V.I.S. executive status briefing (100% local & offline-safe)."""
    now = datetime.now()
    hour = now.hour
    tod = "Good morning" if 5 <= hour <= 11 else ("Good afternoon" if 12 <= hour <= 16 else "Good evening")
    date_str = now.strftime("%A, %d %B %Y — %I:%M %p")

    stats = get_system_stats()
    priv = "ELEVATED ADMIN" if is_admin() else "STANDARD USER"
    try:
        from core.net import is_online as _is_on
        net_lbl = "ONLINE" if _is_on(timeout=0.9, cache_ttl=4.0) else "OFFLINE"
    except Exception:
        net_lbl = "UNKNOWN"

    # Top RAM consumer
    top_app_line = "none"
    try:
        grouped: dict[str, float] = {}
        for proc in psutil.process_iter(["name", "memory_info"]):
            try:
                nm = (proc.info.get("name") or "").strip()
                if not nm or nm.lower() in PROTECTED_PROCESSES or "idle" in nm.lower():
                    continue
                m = proc.info.get("memory_info")
                if m:
                    grouped[nm] = grouped.get(nm, 0.0) + (m.rss / (1024 ** 2))
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
        if grouped:
            best_nm, best_mb = max(grouped.items(), key=lambda kv: kv[1])
            top_app_line = f"{best_nm} ({best_mb:.0f} MB)"
    except Exception:
        pass

    mem_facts = 0
    try:
        from core.memory import get_memory
        mem_facts = len(get_memory().get_all_facts())
    except Exception:
        pass

    return (
        f"{tod}, Master. {date_str}.\n"
        f"• Status: {net_lbl}  |  Access: {priv}\n"
        f"• CPU: {stats['cpu_percent']}%  |  RAM: {stats['ram_percent']}% ({stats['ram_used_gb']}/{stats['ram_total_gb']} GB)\n"
        f"• Disk ({stats['disk_drive']}): {stats['disk_free_gb']} GB free ({stats['disk_percent']}% used)  |  Uptime: {stats['uptime']}\n"
        f"• Top App: {top_app_line}\n"
        f"• Memory Bank: {mem_facts} stored facts\n"
        f"All primary systems are nominal and awaiting your command, Master."
    )


def run_protocol(protocol: str) -> str:
    """Execute an iconic Stark protocol (gaming, coding, movie, work, clean_house, normal)."""
    proto = str(protocol or "").strip().lower().replace(" ", "_").replace("-", "_")
    if proto in ("gaming", "game"):
        update_ui("theme", "crimson")
        update_ui("shape", "diamond")
        update_ui("spin_speed", "fast")
        update_ui("orb", "true")
        update_ui("auto_vision", "false")
        return "Gaming Protocol engaged, Master. Ultron Crimson diamond active in compact orb mode; background vision paused for maximum FPS."
    if proto in ("coding", "dev", "developer", "code"):
        update_ui("theme", "cyan")
        update_ui("shape", "cube")
        update_ui("spin_speed", "normal")
        update_ui("expand", "true")
        open_res = open_app("vscode")
        note = "VS Code launched." if not open_res.startswith("Error:") else "VS Code not found on PATH."
        return f"Coding Protocol engaged, Master. Arc Reactor Cyan cube active. {note}"
    if proto in ("movie", "cinema", "theater", "chill"):
        update_ui("theme", "purple")
        update_ui("shape", "circle")
        update_ui("spin_speed", "slow")
        update_ui("orb", "true")
        update_ui("auto_vision", "false")
        return "Cinema Protocol engaged, Master. Minimal orb profile active; alerts silenced. Enjoy the film."
    if proto in ("work", "focus", "study"):
        update_ui("theme", "gold")
        update_ui("shape", "hexagon")
        update_ui("spin_speed", "slow")
        manage_window("minimize_all")
        return "Focus Protocol engaged, Master. Desktop cleared and Mark VII Gold reactor set to calm pace."
    if proto in ("clean_house", "cleanup", "clean", "purge"):
        rb = power_action("empty_recycle_bin")
        ram_info = free_ram()
        return f"Clean House Protocol complete, Master.\n{rb}\n\n{ram_info}"
    if proto in ("normal", "default", "standby", "reset"):
        update_ui("theme", "gold")
        update_ui("shape", "sphere")
        update_ui("spin_speed", "normal")
        update_ui("unfreeze", "false")
        update_ui("expand", "true")
        return "Standard Mark VII Gold neural sphere restored, Master. All systems nominal."
    return f"Error: Unknown protocol '{protocol}'. Available: gaming, coding, movie, work, clean_house, normal."


# ── v14.0: Master Result Panel Explicit Output & 63-Tool Toolbox Loader ───────

_TOOLBOX_MODULE: Any | None = None


def _load_toolbox_module() -> Any:
    global _TOOLBOX_MODULE
    if _TOOLBOX_MODULE is not None:
        return _TOOLBOX_MODULE
    import importlib.util
    import sys as _sys
    from core.paths import get_resource_path

    tb_path = get_resource_path(Path("os") / "toolbox.py")
    spec = importlib.util.spec_from_file_location("jarvis_os_toolbox", tb_path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Could not load toolbox from {tb_path}")
    mod = importlib.util.module_from_spec(spec)
    _sys.modules["jarvis_os_toolbox"] = mod
    spec.loader.exec_module(mod)
    _TOOLBOX_MODULE = mod
    return mod


def show_in_panel(title: str, content: str) -> str:
    """Return formatted content so CommandWorker pushes it straight into MasterResultPanel."""
    global _LAST_ANALYSIS_TITLE
    _LAST_ANALYSIS_TITLE = str(title or "JARVIS").strip().upper()[:48]
    return str(content or "").strip()


def run_toolbox(tool_name: str, *args: str) -> str:
    return _load_toolbox_module().run_toolbox(tool_name, *args)


_TIMER_CALLBACK: Any | None = None
_ACTIVE_TIMERS: list[threading.Timer] = []


def register_timer_callback(callback: Any) -> None:
    """Register a UI callback `(label: str, seconds: int) -> None` for finished timers."""
    global _TIMER_CALLBACK
    _TIMER_CALLBACK = callback


def cancel_all_timers() -> None:
    """Cancel any active background timers during shutdown."""
    for t in _ACTIVE_TIMERS:
        t.cancel()
    _ACTIVE_TIMERS.clear()


SHUTDOWN_SIGNAL = "__SHUTDOWN_JARVIS__"
STOP_SPEAKING_SIGNAL = "__STOP_SPEAKING__"


def shutdown_jarvis() -> str:
    """Signal JarvisCore to run its graceful self-shutdown sequence (never shuts down PC)."""
    return SHUTDOWN_SIGNAL


def stop_speaking() -> str:
    """Signal JarvisCore to immediately stop active TTS playback."""
    return STOP_SPEAKING_SIGNAL


def read_text(text: str = "clipboard") -> str:
    """Return full verbatim text for TTS reading (reads clipboard when 'clipboard' or empty)."""
    raw = str(text or "").strip()
    if not raw or raw.lower() == "clipboard":
        clip = read_clipboard()
        if clip.startswith("Error:"):
            return clip
        if not clip.strip():
            return "Error: Clipboard is empty — copy a paragraph or paste it into the command bar."
        return clip.strip()
    return _normalize_text_newlines(raw)


# ── v8.0: Instant Safe AST Math Engine ──

_SAFE_BIN_OPS: dict[type[ast.operator], Any] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}

_SAFE_UNARY_OPS: dict[type[ast.unaryop], Any] = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
}

_SAFE_MATH_FUNCS: dict[str, Any] = {
    "sqrt": math.sqrt,
    "pow": pow,
    "sin": math.sin,
    "cos": math.cos,
    "tan": math.tan,
    "asin": math.asin,
    "acos": math.acos,
    "atan": math.atan,
    "log": math.log,
    "log10": math.log10,
    "exp": math.exp,
    "abs": abs,
    "round": round,
    "floor": math.floor,
    "ceil": math.ceil,
    "factorial": math.factorial,
    "gcd": math.gcd,
}

_SAFE_MATH_CONSTS: dict[str, float] = {
    "pi": math.pi,
    "e": math.e,
    "tau": math.tau,
}


def _preprocess_math_expr(raw: str) -> str:
    """Convert natural math phrasing into a clean Python arithmetic expression."""
    s = raw.strip()
    # Strip common question lead-ins
    s = re.sub(
        r"^(?:what(?:'s| is)|calculate|compute|evaluate|solve|find|tell me)\s+",
        "",
        s,
        flags=re.IGNORECASE,
    ).strip()
    s = s.rstrip("?.! ").strip()

    # Unicode symbols
    s = s.replace("×", "*").replace("÷", "/").replace("−", "-").replace("^", "**")
    s = s.replace(",", "")

    # Natural phrasing
    s = re.sub(r"\bsquare\s+root\s+of\s+([0-9.()a-zA-Z_]+)", r"sqrt(\1)", s, flags=re.IGNORECASE)
    s = re.sub(r"\bcube\s+root\s+of\s+([0-9.()a-zA-Z_]+)", r"(\1)**(1/3)", s, flags=re.IGNORECASE)
    s = re.sub(r"\bfactorial\s+of\s+(\d+)", r"factorial(\1)", s, flags=re.IGNORECASE)
    s = re.sub(r"(\d+)\s*!", r"factorial(\1)", s)
    s = re.sub(r"(\d+(?:\.\d+)?)\s*(?:%|percent)\s+of\s+", r"(\1/100)*", s, flags=re.IGNORECASE)
    s = re.sub(r"(\d+(?:\.\d+)?)\s+squared\b", r"(\1)**2", s, flags=re.IGNORECASE)
    s = re.sub(r"(\d+(?:\.\d+)?)\s+cubed\b", r"(\1)**3", s, flags=re.IGNORECASE)
    s = re.sub(r"\b(?:multiplied\s+by|times)\b", "*", s, flags=re.IGNORECASE)
    s = re.sub(r"\b(?:divided\s+by|over)\b", "/", s, flags=re.IGNORECASE)
    s = re.sub(r"\bplus\b", "+", s, flags=re.IGNORECASE)
    s = re.sub(r"\bminus\b", "-", s, flags=re.IGNORECASE)
    s = re.sub(r"\bmod(?:ulo)?\b", "%", s, flags=re.IGNORECASE)
    s = re.sub(r"\s+", " ", s).strip()
    # Allow implicit 'x' multiplication between numbers like '45 x 18'
    s = re.sub(r"(?<=\d)\s*[xX]\s*(?=\d|\()", "*", s)
    return s


def _eval_ast_node(node: ast.AST) -> Any:
    if isinstance(node, ast.Expression):
        return _eval_ast_node(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
        return node.value
    if isinstance(node, ast.Name):
        low = node.id.lower()
        if low in _SAFE_MATH_CONSTS:
            return _SAFE_MATH_CONSTS[low]
        raise ValueError(f"Unsupported symbol '{node.id}'.")
    if isinstance(node, ast.UnaryOp) and type(node.op) in _SAFE_UNARY_OPS:
        return _SAFE_UNARY_OPS[type(node.op)](_eval_ast_node(node.operand))
    if isinstance(node, ast.BinOp) and type(node.op) in _SAFE_BIN_OPS:
        left = _eval_ast_node(node.left)
        right = _eval_ast_node(node.right)
        if isinstance(node.op, ast.Pow) and abs(float(right)) > 1000:
            raise ValueError("Exponent too large (max 1000).")
        return _SAFE_BIN_OPS[type(node.op)](left, right)
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
        fname = node.func.id.lower()
        if fname not in _SAFE_MATH_FUNCS:
            raise ValueError(f"Unsupported function '{fname}'.")
        args = [_eval_ast_node(a) for a in node.args]
        if fname == "factorial":
            if len(args) != 1 or not float(args[0]).is_integer() or int(args[0]) < 0 or int(args[0]) > 170:
                raise ValueError("Factorial supports integers 0 to 170.")
            return _SAFE_MATH_FUNCS[fname](int(args[0]))
        return _SAFE_MATH_FUNCS[fname](*args)
    raise ValueError("Unsupported math expression.")


def calculate(expression: str) -> str:
    """Safely evaluate a math expression using Python's `ast` (never raw `eval`)."""
    if not isinstance(expression, str) or not expression.strip():
        return "Error: Missing math expression."

    cleaned = _preprocess_math_expr(expression)
    if not cleaned:
        return "Error: Empty math expression."

    try:
        tree = ast.parse(cleaned, mode="eval")
        val = _eval_ast_node(tree)
        if isinstance(val, bool):
            return "Error: Invalid numeric result."
        if isinstance(val, complex) or (isinstance(val, float) and (math.isnan(val) or math.isinf(val))):
            return "Error: Result is undefined or infinite."

        # Format cleanly (strip floating-point noise like 0.30000000000000004)
        if isinstance(val, float) and val.is_integer() and abs(val) < 1e15:
            formatted = f"{int(round(val)):,}"
        elif isinstance(val, int):
            formatted = f"{val:,}"
        else:
            formatted = f"{round(float(val), 10):g}"

        # Add simplified fraction when a neat rational fits (e.g., 1/3, 3/4)
        extra = ""
        if isinstance(val, float) and not val.is_integer() and "/" in cleaned and not any(fn in cleaned.lower() for fn in ("sqrt", "sin", "cos", "tan", "log", "pi")):
            try:
                frac = Fraction(val).limit_denominator(1000)
                if frac.denominator > 1 and abs(float(frac) - val) < 1e-9:
                    extra = f" ({frac.numerator}/{frac.denominator})"
            except Exception:
                pass

        return f"{expression.strip()} = {formatted}{extra}"
    except ZeroDivisionError:
        return "Error: Cannot divide by zero."
    except Exception as exc:
        return f"Error: Could not evaluate '{expression.strip()}' ({exc})."


# ── v8.0: Full PC File System Access & Management ──

_SKIP_DIRS_DEFAULT = frozenset({
    "windows",
    "$recycle.bin",
    "system volume information",
    "node_modules",
    ".git",
    "__pycache__",
    "appdata",
    "programdata",
})

_FOLDER_SHORTCUTS: dict[str, Path] = {
    "desktop": Path.home() / "Desktop",
    "downloads": Path.home() / "Downloads",
    "documents": Path.home() / "Documents",
    "docs": Path.home() / "Documents",
    "videos": Path.home() / "Videos",
    "music": Path.home() / "Music",
    "pictures": Path.home() / "Pictures",
    "home": Path.home(),
}


def _human_size(num_bytes: int) -> str:
    size = float(max(0, num_bytes))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024.0 or unit == "TB":
            return f"{size:.1f} {unit}" if unit != "B" else f"{int(size)} B"
        size /= 1024.0
    return f"{num_bytes} B"


def _resolve_pc_path(raw_path: str) -> Path:
    """Resolve ~, %VARS%, and friendly folder prefixes (e.g. 'Desktop/notes.txt')."""
    cleaned = os.path.expandvars(os.path.expanduser(raw_path.strip().strip('"')))
    low = cleaned.lower()
    if low in _FOLDER_SHORTCUTS:
        return _FOLDER_SHORTCUTS[low].resolve()
    for prefix, root in _FOLDER_SHORTCUTS.items():
        if low.startswith(prefix + "/") or low.startswith(prefix + "\\"):
            rel = cleaned[len(prefix) + 1 :]
            return (root / rel).resolve()
    p = Path(cleaned)
    if not p.is_absolute() and p.parent == Path("."):
        return (Path.home() / "Desktop" / p).resolve()
    return p.resolve()


def _list_available_drives() -> list[Path]:
    if os.name != "nt":
        return [Path("/")]
    drives: list[Path] = []
    for code in range(ord("A"), ord("Z") + 1):
        root = Path(f"{chr(code)}:\\")
        try:
            if root.exists():
                drives.append(root)
        except OSError:
            continue
    return drives


def list_drives_and_folders(path: str | None = None) -> str:
    """List Windows drives with free/total space, or list contents of a folder."""
    if not path or not str(path).strip():
        lines: list[str] = []
        for drv in _list_available_drives():
            try:
                usage = psutil.disk_usage(str(drv))
                free_gb = usage.free / (1024 ** 3)
                total_gb = usage.total / (1024 ** 3)
                lines.append(f"{drv} — {free_gb:.1f} GB free / {total_gb:.1f} GB ({usage.percent:.0f}% used)")
            except OSError:
                lines.append(f"{drv} — inaccessible")
        return "Drives: " + " | ".join(lines) if lines else "No drives found."

    target = _resolve_pc_path(str(path))
    if not target.exists():
        return f"Error: Path not found: {target}"
    if not target.is_dir():
        st = target.stat()
        return f"{target} ({_human_size(st.st_size)})"

    entries: list[str] = []
    try:
        with os.scandir(target) as it:
            items = sorted(it, key=lambda e: (not e.is_dir(follow_symlinks=False), e.name.lower()))
            for entry in items[:40]:
                try:
                    if entry.is_dir(follow_symlinks=False):
                        entries.append(f"[DIR] {entry.name}")
                    else:
                        sz = _human_size(entry.stat(follow_symlinks=False).st_size)
                        entries.append(f"{entry.name} ({sz})")
                except OSError:
                    continue
        more = f" (+{len(items) - 40} more)" if len(items) > 40 else ""
        return f"{target}: " + (", ".join(entries) if entries else "(empty)") + more
    except PermissionError:
        return f"Error: Permission denied reading '{target}'."
    except Exception as exc:
        return f"Error: Failed to list '{target}' ({exc})."


def find_files(
    query: str,
    search_root: str | None = None,
    extension: str | None = None,
    max_results: int = 15,
) -> str:
    """Fast case-insensitive file search across PC drives or a specific folder."""
    q = (query or "").strip().lower()
    ext_filter = ""
    if extension and str(extension).strip():
        ext_filter = str(extension).strip().lower()
        if not ext_filter.startswith("."):
            ext_filter = "." + ext_filter

    if not q and not ext_filter:
        return "Error: Provide a filename query or extension to search."

    limit = max(1, min(int(max_results), 40))
    allow_system = False
    if search_root and str(search_root).strip():
        root_path = _resolve_pc_path(str(search_root))
        if not root_path.exists():
            return f"Error: Search root not found: {root_path}"
        roots = [root_path]
        allow_system = any(tok in str(root_path).lower() for tok in ("windows", "node_modules", "appdata"))
    else:
        # Check user folders first for speed, then remaining drives
        roots = [
            Path.home() / "Desktop",
            Path.home() / "Downloads",
            Path.home() / "Documents",
            Path.home() / "Videos",
            Path.home() / "Pictures",
            Path.home() / "Music",
        ]
        for drv in _list_available_drives():
            if drv not in roots:
                roots.append(drv)

    hits: list[str] = []
    seen: set[str] = set()
    deadline = time.monotonic() + 8.0

    def _walk(dir_path: Path, depth: int) -> None:
        if len(hits) >= limit or time.monotonic() > deadline or depth > 6:
            return
        try:
            with os.scandir(dir_path) as it:
                subdirs: list[Path] = []
                for entry in it:
                    if len(hits) >= limit or time.monotonic() > deadline:
                        return
                    try:
                        name_low = entry.name.lower()
                        if entry.is_dir(follow_symlinks=False):
                            if not allow_system and name_low in _SKIP_DIRS_DEFAULT:
                                continue
                            subdirs.append(Path(entry.path))
                        else:
                            if ext_filter and not name_low.endswith(ext_filter):
                                continue
                            if q and q not in name_low:
                                continue
                            full = entry.path
                            if full in seen:
                                continue
                            seen.add(full)
                            st = entry.stat(follow_symlinks=False)
                            mod = datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d")
                            hits.append(f"{full} ({_human_size(st.st_size)}, {mod})")
                    except OSError:
                        continue
            for sd in subdirs:
                if len(hits) >= limit or time.monotonic() > deadline:
                    return
                _walk(sd, depth + 1)
        except (PermissionError, OSError):
            return

    for r in roots:
        if r.exists():
            _walk(r, 0)
        if len(hits) >= limit or time.monotonic() > deadline:
            break

    if not hits:
        return f"No files found matching '{query}'{f' ({ext_filter})' if ext_filter else ''}."
    return f"Found {len(hits)} file(s):\n" + "\n".join(hits)


def read_file(path: str, max_chars: int = 30000) -> str:
    """Read a text/code/markdown/csv/json/log file cleanly (up to 30,000 chars default)."""
    if not isinstance(path, str) or not path.strip():
        return "Error: Missing file path."

    target = _resolve_pc_path(path)
    if not target.exists():
        return f"Error: File not found: {target}"
    if not target.is_file():
        return f"Error: Path is not a file: {target}"

    limit = max(100, min(int(max_chars), 100000))
    try:
        try:
            content = target.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            content = target.read_text(encoding="latin-1", errors="replace")
        truncated = f"\n… (truncated at {limit} chars)" if len(content) > limit else ""
        return f"[{target.name} — {len(content)} chars]\n{content[:limit]}{truncated}"
    except Exception as exc:
        return f"Error: Could not read '{target}' ({exc})."


def open_file(path: str) -> str:
    """Open any file on the PC with its default Windows application."""
    if not isinstance(path, str) or not path.strip():
        return "Error: Missing file path."
    target = _resolve_pc_path(path)
    if not target.exists():
        return f"Error: File not found: {target}"
    try:
        os.startfile(str(target))  # type: ignore[attr-defined]
        return f"Opened {target.name}."
    except Exception as exc:
        return f"Error: Could not open '{target}' ({exc})."


def file_operation(operation: str, src: str, dst: str | None = None) -> str:
    """Perform safe PC file ops: move, copy, rename, make_dir, zip, unzip, open_in_explorer, delete."""
    op = str(operation or "").strip().lower().replace(" ", "_").replace("-", "_")
    if not op or not src or not str(src).strip():
        return "Error: Missing operation or source path."

    src_path = _resolve_pc_path(str(src))
    dst_path = _resolve_pc_path(str(dst)) if dst and str(dst).strip() else None

    try:
        if op in ("make_dir", "mkdir", "create_folder", "new_folder"):
            src_path.mkdir(parents=True, exist_ok=True)
            return f"Created folder: {src_path}"

        if op in ("open_in_explorer", "reveal", "show_in_explorer"):
            if not src_path.exists():
                return f"Error: Path not found: {src_path}"
            subprocess.Popen(["explorer", f"/select,{src_path}"], shell=False)
            return f"Revealed {src_path.name} in Explorer."

        if not src_path.exists():
            return f"Error: Source not found: {src_path}"

        if op == "move":
            if dst_path is None:
                return "Error: move requires a destination path."
            dst_path.parent.mkdir(parents=True, exist_ok=True)
            out = shutil.move(str(src_path), str(dst_path))
            return f"Moved to {out}."

        if op == "copy":
            if dst_path is None:
                return "Error: copy requires a destination path."
            if src_path.is_dir():
                shutil.copytree(src_path, dst_path, dirs_exist_ok=True)
            else:
                dst_path.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src_path, dst_path)
            return f"Copied to {dst_path}."

        if op == "rename":
            if not dst or not str(dst).strip():
                return "Error: rename requires a new name."
            raw_new = str(dst).strip().strip('"')
            target = (src_path.parent / raw_new) if ("/" not in raw_new and "\\" not in raw_new) else _resolve_pc_path(raw_new)
            src_path.rename(target)
            return f"Renamed to {target.name}."

        if op == "zip":
            archive = dst_path or src_path.with_suffix(".zip")
            if archive.suffix.lower() != ".zip":
                archive = archive.with_suffix(".zip")
            archive.parent.mkdir(parents=True, exist_ok=True)
            with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                if src_path.is_dir():
                    for root, _dirs, files in os.walk(src_path):
                        for fn in files:
                            full = Path(root) / fn
                            zf.write(full, arcname=full.relative_to(src_path.parent))
                else:
                    zf.write(src_path, arcname=src_path.name)
            return f"Created zip: {archive}"

        if op == "unzip":
            extract_dir = dst_path or src_path.with_suffix("")
            extract_dir.mkdir(parents=True, exist_ok=True)
            with zipfile.ZipFile(src_path, "r") as zf:
                zf.extractall(extract_dir)
            return f"Extracted to {extract_dir}"

        if op == "delete":
            if src_path.is_dir():
                shutil.rmtree(src_path)
            else:
                src_path.unlink()
            return f"Deleted {src_path.name}."

        return f"Error: Unsupported file operation '{operation}'."
    except Exception as exc:
        return f"Error: File operation '{op}' failed ({exc})."


def _format_duration(seconds: int) -> str:
    mins, secs = divmod(seconds, 60)
    hrs, mins = divmod(mins, 60)
    if hrs:
        return f"{hrs}h {mins}m" if mins else f"{hrs}h"
    if mins:
        return f"{mins}m {secs}s" if secs else f"{mins}m"
    return f"{secs}s"


def set_timer(seconds: int, label: str = "Timer") -> str:
    """Start a non-blocking background timer that fires a HUD + TTS reminder."""
    try:
        secs = int(seconds)
    except (TypeError, ValueError):
        return f"Error: Invalid timer duration '{seconds}'."
    if secs < 1 or secs > 86400:
        return "Error: Timer duration must be between 1 second and 24 hours."

    clean_label = str(label or "Timer").strip() or "Timer"

    def _on_done() -> None:
        if timer in _ACTIVE_TIMERS:
            _ACTIVE_TIMERS.remove(timer)
        if _TIMER_CALLBACK is not None:
            try:
                _TIMER_CALLBACK(clean_label, secs)
            except Exception:
                pass
        else:
            print(f"[TIMER] Finished: {clean_label}")

    timer = threading.Timer(float(secs), _on_done)
    timer.daemon = True
    timer.name = f"jarvis-timer-{clean_label}"
    _ACTIVE_TIMERS.append(timer)
    timer.start()
    return f"Timer '{clean_label}' set for {_format_duration(secs)}."


def _execute_single(
    category: str,
    action: str,
    targets: list[str],
    intent_payload: dict[str, Any],
) -> str:
    """Execute one normalized action step."""
    # Conversational Q&A / speak-only response
    if action in {"speak_only", "answer_question", "chat", "respond"}:
        reply = (
            str(intent_payload.get("response_text") or "").strip()
            or str(intent_payload.get("summary") or "").strip()
            or (targets[0] if targets else "I am ready.")
        )
        return reply

    # Absolute volume
    if action in {"set_volume", "volume_set", "change_volume"}:
        level = _parse_int_from_targets(targets)
        if level is None:
            return "Error: Missing volume level (expected 0-100)."
        return set_volume(level)

    # Relative volume adjustment
    if action in {
        "adjust_volume",
        "volume_up",
        "turn_volume_up",
        "volume_down",
        "turn_volume_down",
    }:
        num = _parse_int_from_targets(targets)
        if num is None:
            delta = -10 if "down" in action else 10
        elif "down" in action and num > 0:
            delta = -num
        else:
            delta = num
        return adjust_volume(delta)

    # Mute / unmute
    if action in {"mute", "unmute", "toggle_mute", "mute_volume", "mute_audio"}:
        return media_control("mute")

    # Screenshot
    if action in {"take_screenshot", "screenshot", "capture_screen"}:
        return take_screenshot()

    # Lock PC
    if action in {"lock_pc", "lock_workstation", "lock_screen", "lock"}:
        return lock_pc()

    # Web / YouTube search
    if action in {"search_web", "web_search", "google_search", "youtube_search", "search"}:
        if not targets:
            return "Error: Missing search query."
        engine = "youtube" if "youtube" in action else "google"
        if len(targets) >= 2 and targets[0].lower() in {"google", "youtube", "yt"}:
            engine = targets[0]
            query = " ".join(targets[1:])
        elif len(targets) >= 2 and targets[-1].lower() in {"google", "youtube", "yt"}:
            engine = targets[-1]
            query = " ".join(targets[:-1])
        else:
            query = targets[0]
        return search_web(query, engine=engine)

    # Open URL
    if action in {"open_url", "open_website", "open_site", "browse_url", "open_link"}:
        if not targets:
            return "Error: Missing URL target."
        return open_url(targets[0])

    # Open app (or URL if model returns a domain)
    if action in {"open_app", "launch_app", "start_app", "open_application"}:
        if not targets:
            return "Error: Missing app name target."
        if _looks_like_url(targets[0]):
            return open_url(targets[0])
        return open_app(targets[0])

    # Close app
    if action in {
        "close_app",
        "kill_app",
        "quit_app",
        "stop_app",
        "exit_app",
        "terminate_app",
        "close_application",
    }:
        if not targets:
            return "Error: Missing app name target to close."
        return close_app(targets[0])

    # System stats
    if action in {
        "get_system_stats",
        "system_stats",
        "system_info",
        "system_status",
        "check_stats",
        "check_cpu",
        "check_ram",
        "check_disk",
        "check_uptime",
    }:
        return str(get_system_stats()["summary"])

    # Media control
    if action in {
        "media_control",
        "play_pause",
        "play_media",
        "pause_media",
        "resume_media",
        "toggle_playback",
        "next",
        "next_track",
        "next_media",
        "skip_track",
        "skip_media",
        "prev",
        "previous",
        "prev_track",
        "previous_track",
        "prev_media",
    }:
        media_action = targets[0] if action == "media_control" and targets else action
        return media_control(media_action)

    # Write in Notepad
    if action == "write_in_notepad":
        text = str(intent_payload.get("text") or (targets[0] if targets else ""))
        save_path = intent_payload.get("save_path") or (targets[1] if len(targets) >= 2 else None)
        if not text:
            return "Error: Missing text for write_in_notepad."
        return write_in_notepad(text, save_path=str(save_path) if save_path else None)

    # Type or paste text into active window
    if action == "type_text":
        text = str(intent_payload.get("text") or (targets[0] if targets else ""))
        raw_enter = intent_payload.get("press_enter", targets[1] if len(targets) >= 2 else False)
        press_enter = str(raw_enter).strip().lower() in ("true", "1", "yes", "enter")
        return type_text(text, press_enter=press_enter)

    # Keyboard shortcut / hotkey
    if action == "press_hotkey":
        raw_keys = intent_payload.get("keys")
        if isinstance(raw_keys, list) and raw_keys:
            keys = [str(k) for k in raw_keys]
        elif len(targets) == 1 and "+" in targets[0]:
            keys = [part.strip() for part in targets[0].split("+") if part.strip()]
        else:
            keys = list(targets)
        return press_hotkey(keys)

    # Focus an already-open window
    if action == "focus_window":
        title = str(intent_payload.get("title_keyword") or (targets[0] if targets else "")).strip()
        if not title:
            return "Error: Missing window title keyword."
        ok = focus_window(title)
        return f"Focused window matching '{title}'." if ok else f"Error: No open window found matching '{title}'."

    # Create / save file
    if action == "create_file":
        path_arg = str(intent_payload.get("path") or (targets[0] if targets else "")).strip()
        content_arg = intent_payload.get("content") if "content" in intent_payload else (targets[1] if len(targets) >= 2 else None)
        if not path_arg:
            return "Error: Missing file path for create_file."
        if content_arg is None:
            return "Error: Missing file content for create_file."
        return create_file(path_arg, str(content_arg))

    # Clipboard read / write
    if action == "read_clipboard":
        clip = read_clipboard()
        if clip.startswith("Error:"):
            return clip
        if not clip:
            return "Clipboard is empty."
        preview = (clip[:180] + "…") if len(clip) > 180 else clip
        return f"Clipboard ({len(clip)} chars): {preview}"

    if action == "set_clipboard":
        text = str(intent_payload.get("text") or (targets[0] if targets else ""))
        return set_clipboard(text)

    # Play YouTube video directly (reuses existing tab by default)
    if action == "play_youtube":
        query = str(intent_payload.get("query") or (targets[0] if targets else "")).strip()
        new_tab = len(targets) >= 2 and str(targets[1]).strip().lower() in ("true", "1", "yes", "new_tab")
        return play_youtube(query, new_tab=new_tab)

    # Search YouTube inside current tab
    if action == "search_youtube":
        query = str(intent_payload.get("query") or (targets[0] if targets else "")).strip()
        new_tab = len(targets) >= 2 and str(targets[1]).strip().lower() in ("true", "1", "yes", "new_tab")
        return search_youtube(query, new_tab=new_tab)

    # Single-tab browser navigation
    if action == "navigate_in_current_tab":
        target = str(intent_payload.get("url_or_query") or (targets[0] if targets else "")).strip()
        mode = str(intent_payload.get("mode") or (targets[1] if len(targets) >= 2 else "url")).strip()
        new_tab = len(targets) >= 3 and str(targets[2]).strip().lower() in ("true", "1", "yes", "new_tab")
        return navigate_in_current_tab(target, mode=mode, new_tab=new_tab)

    # Browser scrolling / Shorts / back-forward navigation
    if action == "browser_action":
        act = str(intent_payload.get("action") or (targets[0] if targets else "")).strip()
        return browser_action(act)

    # Search-to-Summary analysis pipeline
    if action == "summarize_last_search":
        instr = str(intent_payload.get("instruction") or (targets[0] if targets else "")).strip() or None
        return summarize_last_search(instruction=instr)

    # Play local video/audio file
    if action == "open_local_media":
        query = str(intent_payload.get("query") or (targets[0] if targets else "")).strip()
        return open_local_media(query)

    # Universal Windows command executor
    if action == "run_windows_command":
        cmd = str(intent_payload.get("command") or (targets[0] if targets else "")).strip()
        shell = str(intent_payload.get("shell") or (targets[1] if len(targets) >= 2 else "powershell"))
        req_confirm = bool(intent_payload.get("requires_confirmation", False))
        confirmed = bool(intent_payload.get("_confirmed", False))
        return run_windows_command(
            cmd,
            shell=shell,
            requires_confirmation=req_confirm,
            _confirmed=confirmed,
        )

    # Hardware-level keyboard tools (v5.0 + desktop focus restore)
    if action == "press_key":
        if not targets:
            return "Error: Missing key name."
        key_name = targets[0]
        presses = 1
        mode = str(intent_payload.get("mode") or "desktop")
        if len(targets) >= 2:
            t1 = targets[1].strip().lower()
            if t1 in ("game", "directinput", "desktop", "browser"):
                mode = "game" if t1 in ("game", "directinput") else "desktop"
            else:
                m = re.search(r"\d+", t1)
                if m:
                    presses = int(m.group(0))
        if len(targets) >= 3:
            t2 = targets[2].strip().lower()
            mode = "game" if t2 in ("game", "directinput") else "desktop"
        target_win = intent_payload.get("target_window")
        return press_key(
            key_name,
            presses=presses,
            mode=mode,
            target_window=str(target_win) if target_win else None,
        )

    if action == "hold_key":
        if not targets:
            return "Error: Missing key name to hold."
        key_name = targets[0]
        dur = 1.0
        if len(targets) >= 2:
            m = re.search(r"\d+(?:\.\d+)?", targets[1])
            if m:
                dur = float(m.group(0))
        return hold_key(key_name, duration=dur)

    if action == "release_key":
        if not targets:
            return "Error: Missing key name to release."
        return release_key(targets[0])

    if action == "press_sequence":
        if len(targets) == 1 and "," in targets[0]:
            keys = [k.strip() for k in targets[0].split(",") if k.strip()]
        else:
            keys = list(targets)
        return press_sequence(keys)

    # Window management
    if action == "manage_window":
        if not targets:
            return "Error: Missing window action."
        win_action = targets[0]
        win_title = targets[1] if len(targets) >= 2 else None
        return manage_window(win_action, title=win_title)

    # Background timer / reminder
    if action == "set_timer":
        if not targets:
            return "Error: Missing timer duration in seconds."
        m = re.search(r"\d+", targets[0])
        if not m:
            return f"Error: Invalid timer duration '{targets[0]}'."
        secs = int(m.group(0))
        label = targets[1] if len(targets) >= 2 else "Timer"
        return set_timer(secs, label=label)

    # Graceful self-shutdown of JarvisCore app (never the Windows PC)
    if action in ("shutdown_jarvis", "exit_jarvis", "close_jarvis", "go_offline"):
        return shutdown_jarvis()

    # Verbatim paragraph / clipboard reading
    if action == "read_text":
        arg = str(intent_payload.get("text") or (targets[0] if targets else "clipboard"))
        return read_text(arg)

    # Stop active speech immediately
    if action in ("stop_speaking", "stop_reading", "quiet"):
        return stop_speaking()

    # Instant safe AST math engine (v8.0)
    if action in ("calculate", "math", "calc"):
        expr = str(intent_payload.get("expression") or (targets[0] if targets else "")).strip()
        return calculate(expr)

    # Full PC file system access & management (v8.0)
    if action == "find_files":
        q = str(intent_payload.get("query") or (targets[0] if targets else ""))
        root = intent_payload.get("search_root") or (targets[1] if len(targets) >= 2 and targets[1].strip() else None)
        ext = intent_payload.get("extension") or (targets[2] if len(targets) >= 3 and targets[2].strip() else None)
        return find_files(q, search_root=str(root) if root else None, extension=str(ext) if ext else None)

    if action == "read_file":
        p = str(intent_payload.get("path") or (targets[0] if targets else "")).strip()
        return read_file(p)

    if action == "open_file":
        p = str(intent_payload.get("path") or (targets[0] if targets else "")).strip()
        return open_file(p)

    if action == "list_drives_and_folders":
        p = intent_payload.get("path") or (targets[0] if targets else None)
        return list_drives_and_folders(str(p) if p else None)

    if action == "file_operation":
        op = str(intent_payload.get("operation") or (targets[0] if targets else "")).strip()
        src = str(intent_payload.get("src") or (targets[1] if len(targets) >= 2 else "")).strip()
        dst = intent_payload.get("dst") or (targets[2] if len(targets) >= 3 else None)
        return file_operation(op, src, dst=str(dst) if dst else None)

    # Screen Vision (v11.0)
    if action in ("analyze_screen", "look_at_screen", "inspect_screen", "see_screen"):
        q = str(
            intent_payload.get("question")
            or (targets[0] if targets else "")
            or "Describe what is currently on the screen and assist if there is an error or task."
        ).strip()
        return analyze_screen(q)

    # Live UI Morphing (v12.0)
    if action == "update_ui":
        cmd = str(intent_payload.get("command") or (targets[0] if targets else "")).strip()
        val = intent_payload.get("value") if "value" in intent_payload else (targets[1] if len(targets) >= 2 else None)
        return update_ui(cmd, value=str(val) if val is not None else None)

    # Hardware, Connectivity, Power, Mouse & RAM Autonomy (v13.4)
    if action == "set_brightness":
        lvl = _parse_int_from_targets(targets)
        if lvl is None:
            return "Error: Missing brightness percentage (0-100)."
        return set_brightness(lvl)

    if action == "adjust_brightness":
        d = _parse_int_from_targets(targets)
        if d is None:
            return "Error: Missing brightness delta."
        return adjust_brightness(d)

    if action == "toggle_network":
        tgt = targets[0] if targets else "wifi"
        st = targets[1] if len(targets) >= 2 else "on"
        return toggle_network(tgt, st)

    if action == "power_action":
        act = targets[0] if targets else "lock"
        return power_action(act)

    if action == "mouse_action":
        act = targets[0] if targets else "click"
        a1 = targets[1] if len(targets) >= 2 else None
        a2 = targets[2] if len(targets) >= 3 else None
        return mouse_action(act, a1, a2)

    if action == "list_heavy_apps":
        n = _parse_int_from_targets(targets) or 5
        return list_heavy_apps(top_n=n)

    if action == "free_ram":
        return free_ram()

    # Admin mode, Winget, Services, Startup, Diagnostics, Tasks & UI Automation (v13.5)
    if action == "admin_status":
        return admin_status()

    if action == "relaunch_as_admin":
        return relaunch_as_admin()

    if action == "winget_app":
        act = targets[0] if targets else "list"
        app = targets[1] if len(targets) >= 2 else ""
        return winget_app(act, app)

    if action == "manage_service":
        act = targets[0] if targets else "list"
        name = targets[1] if len(targets) >= 2 else ""
        return manage_service(act, name)

    if action == "manage_startup_app":
        act = targets[0] if targets else "list"
        name = targets[1] if len(targets) >= 2 else ""
        return manage_startup_app(act, name)

    if action == "network_diagnostics":
        tgt = targets[0] if targets else "1.1.1.1"
        return network_diagnostics(tgt)

    if action == "scheduled_task":
        act = targets[0] if targets else "list"
        name = targets[1] if len(targets) >= 2 else ""
        return scheduled_task(act, name)

    if action == "list_ui_elements":
        wt_title = targets[0] if targets else None
        return list_ui_elements(window_title=wt_title)

    if action == "click_ui_element":
        if not targets:
            return "Error: Missing UI element name."
        el_name = targets[0]
        wt_title = targets[1] if len(targets) >= 2 else None
        return click_ui_element(el_name, window_title=wt_title)

    # Executive briefing & Stark protocols (v13.7)
    if action == "generate_briefing":
        return generate_briefing()

    if action == "run_protocol":
        proto = targets[0] if targets else "normal"
        return run_protocol(proto)

    # Rich Master Result Panel + 63-tool extended toolbox (v14.0)
    if action == "show_in_panel":
        ttl = targets[0] if targets else "JARVIS"
        body = targets[1] if len(targets) >= 2 else (targets[0] if targets else "")
        return show_in_panel(ttl, body)

    if action == "toolbox":
        if not targets:
            return "Error: Missing toolbox tool name."
        return run_toolbox(targets[0], *targets[1:])

    # Timed & Duration Task Scheduler (v14.2)
    if action == "schedule_timed_task":
        from core.scheduler import get_scheduler, parse_duration_seconds
        sched = get_scheduler()
        mode = (targets[0] if targets else "list").strip().lower()
        if mode == "list":
            return sched.list_tasks()
        if mode == "cancel_all":
            return sched.cancel_all()
        if mode == "cancel":
            if len(targets) < 2 or not re.search(r"\d+", targets[1]):
                return "Error: Specify the timed task ID to cancel."
            return sched.cancel_task(int(re.search(r"\d+", targets[1]).group(0)))  # type: ignore[union-attr]
        if mode == "write":
            topic = targets[1] if len(targets) >= 2 else ""
            secs = parse_duration_seconds(targets[2]) if len(targets) >= 3 else 3600
            return sched.schedule_writing_session(topic, secs or 3600)
        if mode == "delayed":
            cmd = targets[1] if len(targets) >= 2 else ""
            secs = parse_duration_seconds(targets[2]) if len(targets) >= 3 else None
            if secs is None:
                return "Error: Specify a valid delay (e.g. '30 seconds', '5 minutes', '1 hour')."
            return sched.schedule_delayed(cmd, secs)
        return f"Error: Unsupported schedule_timed_task mode '{mode}'."

    if action == "check_updates":
        from core.updater import check_updates as _check_updates
        repo = ""
        try:
            from core.memory import get_memory
            repo = str(get_memory().get_pref("github_repo", "") or "")
        except Exception:
            pass
        return str(_check_updates(github_repo=repo).get("report") or "No update information available.")

    # Channel Help (informational, no OS side effects)
    if category == "Channel Help":
        reply = (
            str(intent_payload.get("response_text") or "").strip()
            or str(intent_payload.get("summary") or "").strip()
            or (", ".join(targets) if targets else action)
        )
        return f"Channel Help: {reply}"

    return f"Unsupported action: category='{category}', intent='{action}'."


# ── v11.0: Screen Vision (HUD-safe capture + JPEG resize + Gemini multimodal) ──

_SCREEN_HIDE_CB: Any | None = None
_SCREEN_RESTORE_CB: Any | None = None
_VISION_MODEL = "gemini-3.5-flash-lite"


def register_screen_visibility_callbacks(hide_cb: Any, restore_cb: Any) -> None:
    """Register thread-safe HUD hide/restore callbacks for Screen Vision captures."""
    global _SCREEN_HIDE_CB, _SCREEN_RESTORE_CB
    _SCREEN_HIDE_CB = hide_cb
    _SCREEN_RESTORE_CB = restore_cb


def capture_screen_jpeg(*, max_width: int = 1280, quality: int = 80, hide_delay: float = 0.15) -> bytes:
    """Hide HUD briefly, capture primary screen via mss/ImageGrab, resize, and return JPEG bytes."""
    import io

    from PIL import Image

    hid = False
    if callable(_SCREEN_HIDE_CB):
        try:
            hid = bool(_SCREEN_HIDE_CB())
        except Exception:
            hid = False

    try:
        if hid and hide_delay > 0:
            time.sleep(hide_delay)

        img: Image.Image | None = None
        try:
            import mss  # type: ignore[import-not-found]

            with mss.mss() as sct:
                mon = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
                shot = sct.grab(mon)
                img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
        except Exception:
            from PIL import ImageGrab

            img = ImageGrab.grab().convert("RGB")
    finally:
        if hid and callable(_SCREEN_RESTORE_CB):
            try:
                _SCREEN_RESTORE_CB()
            except Exception:
                pass

    if img is None:
        raise RuntimeError("Failed to capture screen image.")

    img = img.convert("RGB")
    if img.width > max_width:
        new_h = max(1, int(round(img.height * (max_width / float(img.width)))))
        img = img.resize((max_width, new_h), Image.Resampling.LANCZOS)

    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=max(30, min(95, int(quality))), optimize=True)
    return buf.getvalue()


def analyze_screen(
    question: str = "Describe what is currently on the screen and assist if there is an error or task.",
    *,
    api_key: str | None = None,
    model: str = _VISION_MODEL,
) -> str:
    """Capture the actual screen underneath the HUD and analyze it with Gemini Vision."""
    q = (question or "").strip() or "Describe what is currently on the screen and assist if there is an error or task."
    try:
        from core.net import is_online

        if not is_online(timeout=1.0, cache_ttl=4.0):
            return (
                "I am currently offline, Master. Local systems are fully operational, "
                "but I cannot search the internet or access cloud services right now."
            )
    except Exception:
        pass
    try:
        jpeg_bytes = capture_screen_jpeg(max_width=1280, quality=80, hide_delay=0.15)
    except Exception as exc:
        return f"Error: Could not capture screen ({exc})."

    try:
        from google import genai
        from google.genai import types

        resolved_key = api_key or os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY") or ""
        if not resolved_key:
            try:
                from core.paths import load_api_key_from_env_file

                resolved_key = load_api_key_from_env_file()
            except Exception:
                resolved_key = ""
        if not resolved_key:
            return "Error: Missing GEMINI_API_KEY — Screen Vision requires an API key, Master."

        client = genai.Client(api_key=resolved_key)
        response = client.models.generate_content(
            model=model,
            contents=[
                types.Part.from_bytes(data=jpeg_bytes, mime_type="image/jpeg"),
                f"Master asks: {q}",
            ],
            config=types.GenerateContentConfig(
                system_instruction=(
                    "You are J.A.R.V.I.S. inspecting Master's Windows 10 screen. "
                    "Always address the user as 'Master'. Never use any other name. "
                    "Give a crisp, direct, actionable answer (2-3 sentences max unless reading an error or code line verbatim)."
                ),
                temperature=0.2,
            ),
        )
        answer = (getattr(response, "text", None) or "").strip()
        if not answer:
            return "Error: Gemini Vision returned an empty answer."
        return answer
    except Exception as exc:
        return f"Error: Screen Vision failed ({type(exc).__name__}: {exc})."


# ── v12.0: Live Voice & Text UI Morphing (`update_ui`) ────────────────────────

_UI_COMMAND_CB: Any | None = None

_VALID_UI_COMMANDS = frozenset({
    "shape",
    "freeze",
    "unfreeze",
    "motion_paused",
    "stop_moving",
    "start_moving",
    "theme",
    "color",
    "fullscreen",
    "expand",
    "orb",
    "minimize",
    "toggle_log",
    "show_log",
    "hide_log",
    "toggle_telemetry",
    "show_telemetry",
    "hide_telemetry",
    "toggle_wake",
    "toggle_clap",
    "spin_speed",
    "orb_size",
    "show_result",
    "hide_result",
    "pin_result",
    "unpin_result",
})


def register_ui_command_callback(cb: Any) -> None:
    """Register thread-safe Qt signal emitter `(command: str, value: str) -> None`."""
    global _UI_COMMAND_CB
    _UI_COMMAND_CB = cb


def update_ui(command: str, value: str | None = None) -> str:
    """Emit a live UI morphing directive to `ui/overlay.py` via Qt signal."""
    cmd = str(command or "").strip().lower().replace("-", "_").replace(" ", "_")
    val = "" if value is None else str(value).strip()
    if not cmd:
        return "Error: Missing UI command."
    if cmd not in _VALID_UI_COMMANDS:
        return f"Error: Unsupported UI command '{cmd}'."
    if callable(_UI_COMMAND_CB):
        try:
            _UI_COMMAND_CB(cmd, val)
        except Exception as exc:
            return f"Error: Failed to update UI ({exc})."

    labels = {
        "shape": f"Morphing core geometry to {val or 'sphere'}, Master.",
        "freeze": "Motion frozen, Master.",
        "stop_moving": "Motion frozen, Master.",
        "unfreeze": "Motion resumed, Master.",
        "start_moving": "Motion resumed, Master.",
        "motion_paused": "Motion frozen, Master." if val.lower() in ("true", "1", "yes", "on") else "Motion resumed, Master.",
        "theme": f"Switched theme to {val or 'next'}, Master.",
        "color": f"Updated accent color to {val}, Master.",
        "fullscreen": "Expanded to fullscreen command deck, Master.",
        "expand": "Expanded to fullscreen command deck, Master.",
        "orb": "Collapsed to compact 3D orb mode, Master.",
        "minimize": "Collapsed to compact 3D orb mode, Master.",
        "toggle_log": "Toggled history log drawer, Master.",
        "show_log": "Opened history log drawer, Master.",
        "hide_log": "Closed history log drawer, Master.",
        "toggle_telemetry": "Toggled telemetry bars, Master.",
        "show_telemetry": "Telemetry bars visible, Master.",
        "hide_telemetry": "Telemetry bars hidden, Master.",
        "toggle_wake": "Toggled wake-word listener, Master.",
        "toggle_clap": "Toggled double-clap detector, Master.",
        "spin_speed": f"3D ring speed set to {val or 'normal'}, Master.",
        "orb_size": f"Orb size set to {val or 'medium'}, Master.",
        "show_result": "Showing side result panel, Master.",
        "hide_result": "Result panel dismissed, Master.",
        "pin_result": "Result panel pinned, Master." if val.lower() not in ("false", "0", "no", "off") else "Result panel unpinned, Master.",
        "unpin_result": "Result panel unpinned, Master.",
    }
    return labels.get(cmd, f"UI updated ({cmd}), Master.")


def run_macro(steps: list[dict[str, Any]]) -> str:
    """Execute a chained sequence of action step dicts and combine results."""
    if not isinstance(steps, list) or not steps:
        return "Error: Macro has no steps to execute."

    messages: list[str] = []
    for idx, step in enumerate(steps, start=1):
        if not isinstance(step, dict):
            messages.append(f"Step {idx}: Error: invalid step format.")
            continue
        step_action = str(step.get("intent") or "").strip().lower()
        raw_targets = step.get("targets") or []
        if isinstance(raw_targets, list):
            targets = [str(t).strip() for t in raw_targets if str(t).strip()]
        else:
            targets = [str(raw_targets).strip()] if str(raw_targets).strip() else []
        category = str(step.get("category") or "OS Control").strip()
        if not step_action:
            messages.append(f"Step {idx}: Error: missing intent.")
            continue
        try:
            messages.append(_execute_single(category, step_action, targets, step))
        except Exception as exc:
            messages.append(f"Step {idx}: Error ({exc}).")

    return " | ".join(messages)


def execute_action(intent: dict[str, Any]) -> str:
    """Validate and execute a single or multi-step ActionPlan dict from `core/brain.py`."""
    if not isinstance(intent, dict):
        return "Error: Expected intent payload to be a dictionary."

    category = str(intent.get("category") or "").strip()
    action = str(intent.get("intent") or "").strip().lower()
    raw_targets = intent.get("targets")
    if raw_targets is None:
        targets: list[str] = []
    elif isinstance(raw_targets, list):
        targets = [str(item).strip() for item in raw_targets if str(item).strip()]
    else:
        targets = [str(raw_targets).strip()] if str(raw_targets).strip() else []

    raw_actions = intent.get("actions")
    reply_text = str(intent.get("response_text") or "").strip()

    if isinstance(raw_actions, list) and (len(raw_actions) > 1 or (len(raw_actions) == 1 and action in {"", "run_macro"})):
        result = run_macro(raw_actions)
        if reply_text and reply_text.lower() not in result.lower():
            return f"{result} | {reply_text}"
        return result
    if action == "run_macro":
        if isinstance(raw_actions, list) and raw_actions:
            result = run_macro(raw_actions)
            if reply_text and reply_text.lower() not in result.lower():
                return f"{result} | {reply_text}"
            return result
        if reply_text:
            return reply_text
        return "Error: 'run_macro' received no actions."

    if not action:
        return "Error: Missing 'intent' field in action payload."

    try:
        result = _execute_single(category, action, targets, intent)
        if reply_text and action not in {"speak_only", "answer_question", "chat", "respond"} and reply_text.lower() not in result.lower():
            return f"{result} | {reply_text}"
        return result
    except Exception as exc:
        return f"Error: Action '{action}' failed ({exc})."
