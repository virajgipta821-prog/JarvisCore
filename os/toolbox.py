"""JarvisCore v14.0 Extended Toolbox — 60+ Real Local Utilities.

Organized across 5 categories (100% offline-safe, zero heavy dependencies):
1. Writing, Formatting & Text Analysis (`format_text`, `analyze_text`, `write_document`,
   `extract_urls`, `extract_emails`, `extract_numbers`, `sort_lines`, `deduplicate_lines`,
   `reverse_text`, `replace_in_text`, `word_frequency`, `slugify`, `camel_to_snake`,
   `snake_to_camel`, `lorem_ipsum`, `markdown_table`)
2. Developer & Security (`format_json`, `minify_json`, `base64_encode`, `base64_decode`,
   `url_encode`, `url_decode`, `hash_text`, `generate_uuid`, `generate_password`,
   `regex_test`, `diff_texts`, `count_code_lines`, `git_status`, `port_check`)
3. Productivity, Notes & Todos (`quick_note`, `list_notes`, `search_notes`, `delete_note`,
   `add_todo`, `list_todos`, `complete_todo`, `clear_todos`, `world_time`, `date_diff`,
   `add_days`, `stopwatch_start`, `stopwatch_stop`)
4. Math, Science, Units & Finance (`convert_unit`, `number_base`, `stats_summary`,
   `prime_check`, `factorize`, `random_number`, `coin_flip`, `roll_dice`, `pick_random`,
   `bmi_calc`, `percentage_change`, `compound_interest`, `loan_emi`)
5. Windows Power & Diagnostics (`folder_size`, `find_large_files`, `find_duplicate_files`,
   `gpu_info`, `battery_info`, `system_specs`, `env_var`, `clear_user_temp`,
   `flush_dns`, `list_open_windows`, `quick_site`, `show_in_panel`)
"""

from __future__ import annotations

import base64
import ctypes
import difflib
import hashlib
import json
import math
import os
import platform
import random
import re
import secrets
import shutil
import socket
import statistics
import string
import subprocess
import tempfile
import time
import urllib.parse
import uuid
import webbrowser
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import psutil

from core.paths import get_data_dir

_CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
_NOTES_FILE = get_data_dir() / "notes.json"
_TODOS_FILE = get_data_dir() / "todos.json"
_STOPWATCH_START: float | None = None

_STOP_WORDS = frozenset({
    "the", "and", "for", "that", "this", "with", "from", "your", "have", "are",
    "was", "were", "will", "not", "but", "can", "you", "all", "into", "has",
    "its", "they", "them", "been", "when", "what", "who", "how", "why", "where",
})

# ── Helpers ──────────────────────────────────────────────────────────────────

def _load_json_list(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8", errors="ignore"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _save_json_list(path: Path, items: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(items, indent=2, ensure_ascii=False), encoding="utf-8")


# ── 1. Writing, Formatting & Text Analysis ───────────────────────────────────

def format_text(text: str, style: str = "clean") -> str:
    """Reformat text in 15+ styles: markdown, bullets, numbered, checklist, clean,
    uppercase, lowercase, title, sentence_case, json_pretty, code_block, table,
    strip_markdown, quote, summary_bullets, email, letter, report."""
    src = str(text or "").strip()
    if not src:
        return "Error: No text provided to format."
    st = str(style or "clean").strip().lower().replace("-", "_").replace(" ", "_")

    lines = [ln.strip() for ln in re.split(r"[\r\n]+", src) if ln.strip()]
    if len(lines) == 1 and st in ("bullets", "numbered", "checklist", "summary_bullets"):
        lines = [s.strip() for s in re.split(r"(?<=[.!?])\s+|;\s+", src) if s.strip()]

    if st in ("clean", "normalize"):
        cleaned = re.sub(r"[ \t]+", " ", src)
        cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
        return cleaned
    if st in ("uppercase", "upper"):
        return src.upper()
    if st in ("lowercase", "lower"):
        return src.lower()
    if st == "title":
        return src.title()
    if st in ("sentence", "sentence_case"):
        parts = re.split(r"([.!?]\s+)", src.strip())
        return "".join(p[:1].upper() + p[1:].lower() if i % 2 == 0 and p else p for i, p in enumerate(parts))
    if st in ("bullets", "bullet", "list"):
        return "\n".join(f"- {re.sub(r'^[-*•]\s*', '', ln)}" for ln in lines)
    if st in ("numbered", "number", "ordered"):
        return "\n".join(f"{i}. {re.sub(r'^\d+[.)]\s*', '', ln)}" for i, ln in enumerate(lines, 1))
    if st in ("checklist", "todo", "tasks"):
        return "\n".join(f"- [ ] {re.sub(r'^[-*•\[\] xX]+\s*', '', ln)}" for ln in lines)
    if st in ("quote", "blockquote"):
        return "\n".join(f"> {ln}" for ln in lines)
    if st in ("code", "code_block"):
        return f"```\n{src}\n```"
    if st in ("json_pretty", "json"):
        return format_json(src)
    if st in ("strip_markdown", "plain"):
        out = re.sub(r"```[\s\S]*?```", lambda m: m.group(0).strip("`"), src)
        out = re.sub(r"[*_`#>]+", "", out)
        return re.sub(r"\s+", " ", out).strip()
    if st == "table":
        rows = [[c.strip() for c in re.split(r"\s*[|,;\t]\s*", ln)] for ln in lines]
        if not rows:
            return src
        cols = max(len(r) for r in rows)
        rows = [r + [""] * (cols - len(r)) for r in rows]
        hdr = "| " + " | ".join(rows[0]) + " |"
        sep = "| " + " | ".join(["---"] * cols) + " |"
        body = "\n".join("| " + " | ".join(r) + " |" for r in rows[1:])
        return f"{hdr}\n{sep}" + (f"\n{body}" if body else "")
    if st in ("markdown", "report"):
        hdr = lines[0][:80]
        body = lines[1:] if len(lines) > 1 else lines
        return (
            f"# {hdr}\n\n"
            f"*Prepared by J.A.R.V.I.S. — {datetime.now().strftime('%d %B %Y, %I:%M %p')}*\n\n"
            "## Key Points\n"
            + "\n".join(f"- {ln}" for ln in body)
        )
    if st == "email":
        subj = lines[0][:72]
        body = "\n\n".join(lines[1:]) if len(lines) > 1 else lines[0]
        return f"**Subject:** {subj}\n\nHello,\n\n{body}\n\nBest regards,\nMaster"
    if st == "letter":
        body = "\n\n".join(lines)
        return f"{datetime.now().strftime('%d %B %Y')}\n\nDear Recipient,\n\n{body}\n\nSincerely,\nMaster"
    if st in ("summary_bullets", "highlights"):
        return "## Highlights\n" + "\n".join(f"- **{ln[:160]}**" if i == 0 else f"- {ln[:160]}" for i, ln in enumerate(lines[:10]))
    return f"Error: Unknown format style '{style}'. Try: markdown, bullets, numbered, checklist, table, clean, upper, lower, title, sentence_case, json_pretty, code_block, strip_markdown, quote, email, letter, report."


def analyze_text(text: str) -> str:
    """Comprehensive reading/writing analytics: counts, reading/speaking time, keywords."""
    src = str(text or "").strip()
    if not src:
        return "Error: No text provided to analyze."
    words = re.findall(r"\b[\w']+\b", src)
    n_words = len(words)
    n_chars = len(src)
    n_chars_ns = len(re.sub(r"\s+", "", src))
    sentences = [s for s in re.split(r"[.!?]+", src) if s.strip()]
    n_sents = max(1, len(sentences)) if src else 0
    paras = [p for p in re.split(r"\n{2,}", src) if p.strip()]
    read_min = n_words / 225.0
    speak_min = n_words / 150.0
    avg_wps = n_words / max(1, n_sents)

    kws = [w.lower() for w in words if len(w) > 3 and w.lower() not in _STOP_WORDS]
    top_kw = ", ".join(f"{k} ({c})" for k, c in Counter(kws).most_common(6)) or "n/a"

    def _fmt_time(mins: float) -> str:
        secs = int(round(mins * 60))
        return f"{secs // 60}m {secs % 60}s" if secs >= 60 else f"{secs}s"

    return (
        "## Text Analysis\n"
        f"- **Words:** {n_words:,}\n"
        f"- **Characters:** {n_chars:,} ({n_chars_ns:,} without spaces)\n"
        f"- **Sentences:** {n_sents}  |  **Paragraphs:** {len(paras)}\n"
        f"- **Avg. Words / Sentence:** {avg_wps:.1f}\n"
        f"- **Reading Time (~225 wpm):** {_fmt_time(read_min)}\n"
        f"- **Speaking Time (~150 wpm):** {_fmt_time(speak_min)}\n"
        f"- **Top Keywords:** {top_kw}"
    )


def write_document(title: str, content: str, fmt: str = "md", folder: str = "Documents") -> str:
    """Draft and save a formatted document (`.md`, `.txt`, `.html`, `.csv`, `.json`) to disk."""
    safe_title = re.sub(r'[<>:"/\\|?*]+', "_", str(title or "Jarvis_Note").strip())[:64] or "Jarvis_Note"
    ext = str(fmt or "md").strip().lstrip(".").lower()
    if ext not in ("md", "txt", "html", "csv", "json"):
        ext = "md"
    folder_map = {
        "documents": Path.home() / "Documents",
        "desktop": Path.home() / "Desktop",
        "downloads": Path.home() / "Downloads",
    }
    base = folder_map.get(str(folder or "Documents").strip().lower(), Path(folder))
    base.mkdir(parents=True, exist_ok=True)
    path = base / f"{safe_title}.{ext}"

    body = str(content or "").strip()
    if ext == "md" and not body.startswith("#"):
        body = f"# {title.strip()}\n\n*Created by JarvisCore — {datetime.now().strftime('%d %B %Y, %I:%M %p')}*\n\n{body}\n"
    elif ext == "html" and "<html" not in body.lower():
        esc = body.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace("\n", "<br>")
        body = f"<!DOCTYPE html><html><head><meta charset='utf-8'><title>{title}</title></head><body><h1>{title}</h1><p>{esc}</p></body></html>"

    path.write_text(body, encoding="utf-8")
    return f"Document saved to `{path}` ({len(body):,} chars), Master.\n\n{body[:1800]}"


def extract_urls(text: str) -> str:
    urls = list(dict.fromkeys(re.findall(r"https?://[^\s<>\"')\]]+", str(text or ""))))
    return "\n".join(f"- {u}" for u in urls) if urls else "No URLs found."


def extract_emails(text: str) -> str:
    emails = list(dict.fromkeys(re.findall(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}", str(text or ""))))
    return "\n".join(f"- {e}" for e in emails) if emails else "No email addresses found."


def extract_numbers(text: str) -> str:
    nums = re.findall(r"-?\d+(?:\.\d+)?", str(text or ""))
    return ", ".join(nums) if nums else "No numbers found."


def sort_lines(text: str, reverse: bool = False) -> str:
    lines = [ln for ln in str(text or "").splitlines() if ln.strip()]
    return "\n".join(sorted(lines, key=str.lower, reverse=reverse))


def deduplicate_lines(text: str) -> str:
    lines = [ln.strip() for ln in str(text or "").splitlines() if ln.strip()]
    return "\n".join(dict.fromkeys(lines))


def reverse_text(text: str) -> str:
    return str(text or "")[::-1]


def word_frequency(text: str, top_n: int = 12) -> str:
    words = [w.lower() for w in re.findall(r"\b[A-Za-z0-9']+\b", str(text or "")) if w.lower() not in _STOP_WORDS]
    if not words:
        return "No significant words found."
    return "\n".join(f"- **{w}**: {c}" for w, c in Counter(words).most_common(max(1, int(top_n))))


def slugify(text: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9\s\-_]+", "", str(text or "").lower()).strip()
    return re.sub(r"[\s_]+", "-", s)


def camel_to_snake(text: str) -> str:
    s = re.sub(r"(.)([A-Z][a-z]+)", r"\1_\2", str(text or ""))
    return re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", s).lower()


def snake_to_camel(text: str) -> str:
    parts = [p for p in re.split(r"[_\s\-]+", str(text or "").strip()) if p]
    return (parts[0].lower() + "".join(p.capitalize() for p in parts[1:])) if parts else ""


def lorem_ipsum(words: int = 50) -> str:
    bank = (
        "lorem ipsum dolor sit amet consectetur adipiscing elit sed do eiusmod tempor "
        "incididunt ut labore et dolore magna aliqua ut enim ad minim veniam quis nostrud "
        "exercitation ullamco laboris nisi ut aliquip ex ea commodo consequat"
    ).split()
    n = max(5, min(500, int(words)))
    out = [bank[i % len(bank)] for i in range(n)]
    out[0] = out[0].capitalize()
    return " ".join(out) + "."


# ── 2. Developer & Security Tools ────────────────────────────────────────────

def format_json(raw: str) -> str:
    try:
        return json.dumps(json.loads(raw), indent=2, ensure_ascii=False)
    except Exception as exc:
        return f"Error: Invalid JSON ({exc})."


def minify_json(raw: str) -> str:
    try:
        return json.dumps(json.loads(raw), separators=(",", ":"), ensure_ascii=False)
    except Exception as exc:
        return f"Error: Invalid JSON ({exc})."


def base64_encode(text: str) -> str:
    return base64.b64encode(str(text).encode("utf-8")).decode("ascii")


def base64_decode(text: str) -> str:
    try:
        return base64.b64decode(str(text).strip()).decode("utf-8", errors="replace")
    except Exception as exc:
        return f"Error: Invalid Base64 ({exc})."


def url_encode(text: str) -> str:
    return urllib.parse.quote(str(text), safe="")


def url_decode(text: str) -> str:
    return urllib.parse.unquote(str(text))


def hash_text(text: str, algo: str = "sha256") -> str:
    name = str(algo or "sha256").lower().strip()
    if name not in ("md5", "sha1", "sha256", "sha512"):
        return f"Error: Unsupported hash algorithm '{algo}' (use md5, sha1, sha256, sha512)."
    h = hashlib.new(name, str(text).encode("utf-8")).hexdigest()
    return f"**{name.upper()}:** `{h}`"


def generate_uuid(count: int = 1) -> str:
    n = max(1, min(20, int(count)))
    return "\n".join(f"`{uuid.uuid4()}`" for _ in range(n))


def generate_password(length: int = 16) -> str:
    n = max(8, min(64, int(length)))
    alphabet = string.ascii_letters + string.digits + "!@#$%^&*()-_=+"
    while True:
        pw = "".join(secrets.choice(alphabet) for _ in range(n))
        if (any(c.islower() for c in pw) and any(c.isupper() for c in pw) and any(c.isdigit() for c in pw)):
            return f"Generated {n}-char password:\n`{pw}`"


def diff_texts(text_a: str, text_b: str) -> str:
    diff = list(difflib.unified_diff(
        str(text_a).splitlines(), str(text_b).splitlines(),
        fromfile="before", tofile="after", lineterm="",
    ))
    return "```diff\n" + "\n".join(diff) + "\n```" if diff else "Texts are identical."


def regex_test(pattern: str, text: str) -> str:
    try:
        matches = re.findall(pattern, str(text or ""))
        return f"Found **{len(matches)}** match(es): {matches[:30]}" if matches else "No matches."
    except re.error as exc:
        return f"Error: Invalid regex ({exc})."


def count_code_lines(folder: str = ".") -> str:
    root = Path(folder).expanduser()
    if not root.is_dir():
        return f"Error: Folder not found: {root}"
    exts = {".py", ".js", ".ts", ".html", ".css", ".json", ".md", ".bat", ".ps1", ".sql", ".cs", ".cpp", ".c", ".h"}
    counts: dict[str, int] = {}
    files = 0
    for p in root.rglob("*"):
        if any(part in ("__pycache__", ".git", "node_modules", "dist", "build", "venv") for part in p.parts):
            continue
        if p.is_file() and p.suffix.lower() in exts:
            try:
                lines = sum(1 for _ in p.open("r", encoding="utf-8", errors="ignore"))
                counts[p.suffix.lower()] = counts.get(p.suffix.lower(), 0) + lines
                files += 1
            except OSError:
                continue
    total = sum(counts.values())
    detail = "\n".join(f"- `{k}`: {v:,} lines" for k, v in sorted(counts.items(), key=lambda kv: -kv[1]))
    return f"## Code Line Count (`{root}`)\n- **Files:** {files}  |  **Total Lines:** {total:,}\n{detail}"


def git_status(folder: str = ".") -> str:
    if not shutil.which("git"):
        return "Error: git is not installed or not in PATH."
    try:
        proc = subprocess.run(
            ["git", "status", "-sb"], cwd=str(folder),
            capture_output=True, text=True, timeout=8, creationflags=_CREATE_NO_WINDOW,
        )
        out = (proc.stdout or proc.stderr or "").strip()
        return f"```\n{out}\n```" if out else "Clean working tree."
    except Exception as exc:
        return f"Error: git status failed ({exc})."


def port_check(host: str = "127.0.0.1", port: int = 80) -> str:
    try:
        p = int(port)
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(2.0)
        t0 = time.perf_counter()
        rc = s.connect_ex((str(host), p))
        dt = (time.perf_counter() - t0) * 1000
        s.close()
        return f"Port **{host}:{p}** is **OPEN** ({dt:.0f} ms)." if rc == 0 else f"Port **{host}:{p}** is **CLOSED**."
    except Exception as exc:
        return f"Error: Port check failed ({exc})."


# ── 3. Productivity, Notes, Todos & World Time ───────────────────────────────

def quick_note(text: str, tag: str = "general") -> str:
    notes = _load_json_list(_NOTES_FILE)
    nid = (max((int(n.get("id", 0)) for n in notes), default=0) + 1)
    notes.append({"id": nid, "tag": str(tag or "general").lower(), "text": str(text).strip(), "ts": datetime.now().strftime("%Y-%m-%d %H:%M")})
    _save_json_list(_NOTES_FILE, notes)
    return f"Saved note **#{nid}** (`{tag}`), Master."


def list_notes(limit: int = 20) -> str:
    notes = _load_json_list(_NOTES_FILE)
    if not notes:
        return "No saved notes yet, Master."
    lines = [f"- **#{n['id']}** `[{n.get('tag', 'general')}]` ({n.get('ts', '')}): {n['text']}" for n in notes[-limit:]]
    return "## Saved Notes\n" + "\n".join(lines)


def search_notes(query: str) -> str:
    q = str(query or "").strip().lower()
    hits = [n for n in _load_json_list(_NOTES_FILE) if q in n.get("text", "").lower() or q in n.get("tag", "").lower()]
    if not hits:
        return f"No notes matching `{query}`."
    return "## Matching Notes\n" + "\n".join(f"- **#{n['id']}**: {n['text']}" for n in hits)


def delete_note(note_id: int) -> str:
    notes = _load_json_list(_NOTES_FILE)
    new_notes = [n for n in notes if int(n.get("id", -1)) != int(note_id)]
    if len(new_notes) == len(notes):
        return f"Error: Note #{note_id} not found."
    _save_json_list(_NOTES_FILE, new_notes)
    return f"Deleted note **#{note_id}**, Master."


def add_todo(task: str) -> str:
    todos = _load_json_list(_TODOS_FILE)
    tid = max((int(t.get("id", 0)) for t in todos), default=0) + 1
    todos.append({"id": tid, "task": str(task).strip(), "done": False, "ts": datetime.now().strftime("%Y-%m-%d %H:%M")})
    _save_json_list(_TODOS_FILE, todos)
    return f"Added to-do **#{tid}**: {task}, Master."


def list_todos() -> str:
    todos = _load_json_list(_TODOS_FILE)
    if not todos:
        return "Your to-do list is clear, Master."
    lines = [f"- [{'x' if t.get('done') else ' '}] **#{t['id']}** {t['task']}" for t in todos]
    return "## Master's To-Do List\n" + "\n".join(lines)


def complete_todo(todo_id: int) -> str:
    todos = _load_json_list(_TODOS_FILE)
    for t in todos:
        if int(t.get("id", -1)) == int(todo_id):
            t["done"] = True
            _save_json_list(_TODOS_FILE, todos)
            return f"Marked to-do **#{todo_id}** complete, Master."
    return f"Error: To-do #{todo_id} not found."


def clear_todos() -> str:
    _save_json_list(_TODOS_FILE, [])
    return "Cleared your to-do list, Master."


_TZ_OFFSETS_MIN: dict[str, int] = {
    "utc": 0, "gmt": 0, "london": 0, "ist": 330, "india": 330, "delhi": 330, "mumbai": 330,
    "est": -300, "nyc": -300, "new york": -300, "pst": -480, "la": -480, "tokyo": 540, "jst": 540,
    "dubai": 240, "cet": 60, "paris": 60, "berlin": 60, "sydney": 600, "singapore": 480,
}


def world_time(place: str = "all") -> str:
    now_utc = datetime.now(timezone.utc)
    p = str(place or "all").strip().lower()
    if p != "all" and p in _TZ_OFFSETS_MIN:
        tz = timezone(timedelta(minutes=_TZ_OFFSETS_MIN[p]))
        return f"**{place.title()}:** {now_utc.astimezone(tz).strftime('%A, %d %b %Y — %I:%M %p')}"
    picks = [("India (IST)", 330), ("UTC / London", 0), ("New York (EST)", -300), ("Los Angeles (PST)", -480), ("Dubai", 240), ("Singapore", 480), ("Tokyo (JST)", 540)]
    return "## World Clock\n" + "\n".join(
        f"- **{lbl}:** {now_utc.astimezone(timezone(timedelta(minutes=off))).strftime('%a %I:%M %p')}"
        for lbl, off in picks
    )


def date_diff(d1: str, d2: str | None = None) -> str:
    try:
        a = date.fromisoformat(str(d1).strip())
        b = date.fromisoformat(str(d2).strip()) if d2 else date.today()
        days = abs((b - a).days)
        return f"Difference between `{a}` and `{b}`: **{days:,} days** ({days / 7:.1f} weeks)."
    except Exception as exc:
        return f"Error: Use YYYY-MM-DD format ({exc})."


def add_days(days: int, start_date: str | None = None) -> str:
    base = date.fromisoformat(start_date) if start_date else date.today()
    res = base + timedelta(days=int(days))
    return f"`{base}` + {int(days)} days = **{res.strftime('%A, %d %B %Y')}** (`{res}`)."


def stopwatch_start() -> str:
    global _STOPWATCH_START
    _STOPWATCH_START = time.perf_counter()
    return "Stopwatch started, Master."


def stopwatch_stop() -> str:
    global _STOPWATCH_START
    if _STOPWATCH_START is None:
        return "Stopwatch isn't running, Master."
    elapsed = time.perf_counter() - _STOPWATCH_START
    _STOPWATCH_START = None
    return f"Stopwatch stopped at **{elapsed:.2f} seconds**."


# ── 4. Math, Science, Units & Finance ────────────────────────────────────────

_UNIT_FACTORS: dict[str, tuple[str, float]] = {
    # length -> meters
    "m": ("len", 1.0), "meter": ("len", 1.0), "meters": ("len", 1.0),
    "km": ("len", 1000.0), "cm": ("len", 0.01), "mm": ("len", 0.001),
    "mi": ("len", 1609.344), "mile": ("len", 1609.344), "miles": ("len", 1609.344),
    "ft": ("len", 0.3048), "feet": ("len", 0.3048), "foot": ("len", 0.3048),
    "in": ("len", 0.0254), "inch": ("len", 0.0254), "inches": ("len", 0.0254),
    "yd": ("len", 0.9144),
    # weight -> kg
    "kg": ("wt", 1.0), "g": ("wt", 0.001), "mg": ("wt", 1e-6),
    "lb": ("wt", 0.45359237), "lbs": ("wt", 0.45359237), "oz": ("wt", 0.028349523),
    # data -> bytes
    "b": ("data", 1.0), "kb": ("data", 1024.0), "mb": ("data", 1024.0 ** 2),
    "gb": ("data", 1024.0 ** 3), "tb": ("data", 1024.0 ** 4),
    # speed -> m/s
    "mps": ("spd", 1.0), "kmh": ("spd", 1 / 3.6), "kph": ("spd", 1 / 3.6), "mph": ("spd", 0.44704),
}


def convert_unit(value: float, src: str, dst: str) -> str:
    val = float(value)
    s, d = src.strip().lower(), dst.strip().lower()
    # Temperature
    if s in ("c", "celsius") and d in ("f", "fahrenheit"):
        return f"**{val:g} °C** = **{val * 9 / 5 + 32:.2f} °F**"
    if s in ("f", "fahrenheit") and d in ("c", "celsius"):
        return f"**{val:g} °F** = **{(val - 32) * 5 / 9:.2f} °C**"
    if s in ("c", "celsius") and d in ("k", "kelvin"):
        return f"**{val:g} °C** = **{val + 273.15:.2f} K**"
    if s in ("k", "kelvin") and d in ("c", "celsius"):
        return f"**{val:g} K** = **{val - 273.15:.2f} °C**"
    if s not in _UNIT_FACTORS or d not in _UNIT_FACTORS:
        return f"Error: Unsupported unit conversion `{src}` -> `{dst}`."
    cat_s, fac_s = _UNIT_FACTORS[s]
    cat_d, fac_d = _UNIT_FACTORS[d]
    if cat_s != cat_d:
        return f"Error: Cannot convert `{src}` to `{dst}` (different unit types)."
    out = (val * fac_s) / fac_d
    return f"**{val:g} {src}** = **{out:,.4g} {dst}**"


def number_base(value: str, from_base: int = 10) -> str:
    try:
        n = int(str(value).strip(), int(from_base))
        return f"- **DEC:** `{n}`\n- **HEX:** `{hex(n)}`\n- **BIN:** `{bin(n)}`\n- **OCT:** `{oct(n)}`"
    except Exception as exc:
        return f"Error: Invalid number '{value}' for base {from_base} ({exc})."


def stats_summary(numbers_csv: str) -> str:
    nums = [float(x) for x in re.findall(r"-?\d+(?:\.\d+)?", str(numbers_csv or ""))]
    if not nums:
        return "Error: Provide numbers separated by commas or spaces."
    sd = f"{statistics.stdev(nums):.4g}" if len(nums) > 1 else "0"
    return (
        f"## Statistics ({len(nums)} values)\n"
        f"- **Sum:** {sum(nums):,.4g}  |  **Mean:** {statistics.mean(nums):,.4g}\n"
        f"- **Median:** {statistics.median(nums):,.4g}  |  **Std Dev:** {sd}\n"
        f"- **Min:** {min(nums):,.4g}  |  **Max:** {max(nums):,.4g}"
    )


def prime_check(n: int) -> str:
    x = int(n)
    if x < 2:
        return f"**{x}** is NOT prime."
    for i in range(2, int(math.isqrt(x)) + 1):
        if x % i == 0:
            return f"**{x}** is NOT prime (divisible by {i})."
    return f"**{x}** IS a prime number."


def factorize(n: int) -> str:
    x = abs(int(n))
    if x < 2:
        return f"Factors of {x}: `{x}`"
    facs: list[int] = []
    d = 2
    while d * d <= x:
        while x % d == 0:
            facs.append(d)
            x //= d
        d += 1
    if x > 1:
        facs.append(x)
    return f"Prime factors of **{n}**: `" + " × ".join(map(str, facs)) + "`"


def coin_flip() -> str:
    return f"Coin flip result: **{random.choice(['HEADS', 'TAILS'])}**, Master."


def roll_dice(sides: int = 6, count: int = 1) -> str:
    s = max(2, min(1000, int(sides)))
    c = max(1, min(20, int(count)))
    rolls = [random.randint(1, s) for _ in range(c)]
    return f"Rolled {c}d{s}: **{rolls}** (total = **{sum(rolls)}**)"


def random_number(low: int = 1, high: int = 100) -> str:
    a, b = sorted((int(low), int(high)))
    return f"Random number ({a}–{b}): **{random.randint(a, b)}**"


def pick_random(options_csv: str) -> str:
    items = [x.strip() for x in re.split(r"[,;|\n]+", str(options_csv or "")) if x.strip()]
    if not items:
        return "Error: Provide options separated by commas."
    return f"I select: **{random.choice(items)}**, Master."


def bmi_calc(weight_kg: float, height_cm: float) -> str:
    w, h_m = float(weight_kg), float(height_cm) / 100.0
    if h_m <= 0:
        return "Error: Height must be positive."
    bmi = w / (h_m * h_m)
    cat = "Underweight" if bmi < 18.5 else ("Normal" if bmi < 25 else ("Overweight" if bmi < 30 else "Obese"))
    return f"**BMI:** {bmi:.1f} (**{cat}**)"


def percentage_change(old_val: float, new_val: float) -> str:
    a, b = float(old_val), float(new_val)
    if a == 0:
        return "Error: Starting value cannot be zero."
    pct = ((b - a) / abs(a)) * 100.0
    return f"Change from `{a:g}` to `{b:g}`: **{pct:+.2f}%**"


def compound_interest(principal: float, annual_rate_pct: float, years: float, compounds_per_year: int = 12) -> str:
    p, r, t, n = float(principal), float(annual_rate_pct) / 100.0, float(years), max(1, int(compounds_per_year))
    amt = p * ((1 + r / n) ** (n * t))
    return f"**Final Amount:** {amt:,.2f}  |  **Interest Earned:** {amt - p:,.2f}"


def loan_emi(principal: float, annual_rate_pct: float, months: int) -> str:
    p, m = float(principal), max(1, int(months))
    r = (float(annual_rate_pct) / 100.0) / 12.0
    emi = p / m if r == 0 else p * r * ((1 + r) ** m) / (((1 + r) ** m) - 1)
    total = emi * m
    return f"**Monthly EMI:** {emi:,.2f}  |  **Total Payment:** {total:,.2f}  |  **Total Interest:** {total - p:,.2f}"


# ── 5. Windows Power & Diagnostics ───────────────────────────────────────────

def folder_size(path: str = ".") -> str:
    root = Path(path).expanduser()
    if not root.exists():
        return f"Error: Path not found: {root}"
    total = 0
    files = 0
    if root.is_file():
        total, files = root.stat().st_size, 1
    else:
        for p in root.rglob("*"):
            try:
                if p.is_file():
                    total += p.stat().st_size
                    files += 1
            except OSError:
                continue
    mb = total / (1024 ** 2)
    sz = f"{mb / 1024:.2f} GB" if mb >= 1024 else f"{mb:.1f} MB"
    return f"**{root}** — **{sz}** ({files:,} files)"


def find_large_files(folder: str = "", top_n: int = 10) -> str:
    root = Path(folder).expanduser() if folder else Path.home() / "Downloads"
    if not root.is_dir():
        return f"Error: Folder not found: {root}"
    items: list[tuple[int, Path]] = []
    for p in root.rglob("*"):
        try:
            if p.is_file():
                items.append((p.stat().st_size, p))
        except OSError:
            continue
    items.sort(reverse=True)
    lines = [f"- **{sz / (1024**2):.1f} MB** — `{p}`" for sz, p in items[:max(1, int(top_n))]]
    return f"## Largest Files in `{root}`\n" + ("\n".join(lines) if lines else "No files found.")


def gpu_info() -> str:
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-Command", "Get-CimInstance Win32_VideoController | Select-Object Name, DriverVersion, @{N='VRAM_MB';E={[math]::Round($_.AdapterRAM/1MB)}} | Format-List | Out-String"],
            capture_output=True, text=True, timeout=10, creationflags=_CREATE_NO_WINDOW,
        )
        return "```\n" + (proc.stdout or proc.stderr).strip() + "\n```"
    except Exception as exc:
        return f"Error: GPU query failed ({exc})."


def battery_info() -> str:
    try:
        b = psutil.sensors_battery()
        if b is None:
            return "No battery detected (desktop PC on AC power), Master."
        state = "Charging / Plugged in" if b.power_plugged else "On Battery"
        return f"**Battery:** {b.percent:.0f}% — {state}"
    except Exception as exc:
        return f"Error: Battery check failed ({exc})."


def system_specs() -> str:
    mem = psutil.virtual_memory()
    disk = psutil.disk_usage(os.environ.get("SystemDrive", "C:") + "\\")
    return (
        "## System Specifications\n"
        f"- **OS:** {platform.system()} {platform.release()} ({platform.version()})\n"
        f"- **Architecture:** {platform.machine()}\n"
        f"- **CPU Cores:** {psutil.cpu_count(logical=False)} physical / {psutil.cpu_count(logical=True)} logical\n"
        f"- **RAM:** {mem.total / (1024**3):.1f} GB total ({mem.percent:.0f}% used)\n"
        f"- **Disk (C:):** {disk.total / (1024**3):.1f} GB total ({disk.free / (1024**3):.1f} GB free)\n"
        f"- **Host:** `{platform.node()}`"
    )


def clear_user_temp() -> str:
    tmp = Path(tempfile.gettempdir())
    removed, freed = 0, 0
    for item in tmp.iterdir():
        try:
            if item.is_file():
                sz = item.stat().st_size
                item.unlink()
                removed += 1
                freed += sz
        except OSError:
            continue
    return f"Cleaned **{removed}** user temp file(s), freeing **{freed / (1024**2):.1f} MB**, Master."


def flush_dns() -> str:
    try:
        proc = subprocess.run(["ipconfig", "/flushdns"], capture_output=True, text=True, timeout=8, creationflags=_CREATE_NO_WINDOW)
        return (proc.stdout or proc.stderr or "DNS cache flushed.").strip()
    except Exception as exc:
        return f"Error: flush DNS failed ({exc})."


def list_open_windows() -> str:
    titles: list[str] = []
    if os.name == "nt":
        user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

        def _cb(hwnd: int, _lp: int) -> bool:
            if user32.IsWindowVisible(hwnd):
                ln = user32.GetWindowTextLengthW(hwnd)
                if ln > 0:
                    buf = ctypes.create_unicode_buffer(ln + 1)
                    user32.GetWindowTextW(hwnd, buf, ln + 1)
                    t = buf.value.strip()
                    if t:
                        titles.append(t)
            return True

        user32.EnumWindows(WNDENUMPROC(_cb), 0)
    return "## Open Windows\n" + "\n".join(f"- {t}" for t in titles[:30]) if titles else "No visible windows found."


_SITE_SHORTCUTS = {
    "github": "https://github.com",
    "gmail": "https://mail.google.com",
    "youtube": "https://www.youtube.com",
    "reddit": "https://www.reddit.com",
    "stackoverflow": "https://stackoverflow.com",
    "wikipedia": "https://en.wikipedia.org",
    "chatgpt": "https://chatgpt.com",
    "google": "https://www.google.com",
    "drive": "https://drive.google.com",
}


def quick_site(name: str) -> str:
    url = _SITE_SHORTCUTS.get(str(name or "").strip().lower())
    if not url:
        return f"Error: Unknown shortcut site '{name}'."
    webbrowser.open(url)
    return f"Opened **{name.title()}** (`{url}`), Master."


TOOL_REGISTRY: dict[str, Any] = {
    "format_text": format_text,
    "analyze_text": analyze_text,
    "write_document": write_document,
    "extract_urls": extract_urls,
    "extract_emails": extract_emails,
    "extract_numbers": extract_numbers,
    "sort_lines": sort_lines,
    "deduplicate_lines": deduplicate_lines,
    "reverse_text": reverse_text,
    "word_frequency": word_frequency,
    "slugify": slugify,
    "camel_to_snake": camel_to_snake,
    "snake_to_camel": snake_to_camel,
    "lorem_ipsum": lorem_ipsum,
    "format_json": format_json,
    "minify_json": minify_json,
    "base64_encode": base64_encode,
    "base64_decode": base64_decode,
    "url_encode": url_encode,
    "url_decode": url_decode,
    "hash_text": hash_text,
    "generate_uuid": generate_uuid,
    "generate_password": generate_password,
    "diff_texts": diff_texts,
    "regex_test": regex_test,
    "count_code_lines": count_code_lines,
    "git_status": git_status,
    "port_check": port_check,
    "quick_note": quick_note,
    "list_notes": list_notes,
    "search_notes": search_notes,
    "delete_note": delete_note,
    "add_todo": add_todo,
    "list_todos": list_todos,
    "complete_todo": complete_todo,
    "clear_todos": clear_todos,
    "world_time": world_time,
    "date_diff": date_diff,
    "add_days": add_days,
    "stopwatch_start": stopwatch_start,
    "stopwatch_stop": stopwatch_stop,
    "convert_unit": convert_unit,
    "number_base": number_base,
    "stats_summary": stats_summary,
    "prime_check": prime_check,
    "factorize": factorize,
    "coin_flip": coin_flip,
    "roll_dice": roll_dice,
    "random_number": random_number,
    "pick_random": pick_random,
    "bmi_calc": bmi_calc,
    "percentage_change": percentage_change,
    "compound_interest": compound_interest,
    "loan_emi": loan_emi,
    "folder_size": folder_size,
    "find_large_files": find_large_files,
    "gpu_info": gpu_info,
    "battery_info": battery_info,
    "system_specs": system_specs,
    "clear_user_temp": clear_user_temp,
    "flush_dns": flush_dns,
    "list_open_windows": list_open_windows,
    "quick_site": quick_site,
}


def run_toolbox(tool_name: str, *args: str) -> str:
    fn = TOOL_REGISTRY.get(str(tool_name or "").strip().lower())
    if fn is None:
        return f"Error: Unknown toolbox tool '{tool_name}'. Available ({len(TOOL_REGISTRY)}): " + ", ".join(sorted(TOOL_REGISTRY))
    try:
        return str(fn(*args))
    except Exception as exc:
        return f"Error: Toolbox '{tool_name}' failed ({exc})."
