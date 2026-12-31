"""JarvisCore v14.2 Timed & Duration Task Scheduler.

Supports legitimate delayed commands and long-running duration sessions:
- **Delayed one-shot commands:** e.g. `"lock pc in 30 seconds"`,
  `"close chrome in 10 minutes"`, `"morning briefing in 1 hour"`.
- **Duration writing sessions:** e.g. `"write about quantum physics for 1 hour"`
  — creates a real Markdown document in `~/Documents/JarvisCore_Drafts/` and
  appends structured research/draft sections at regular intervals (using Gemini
  when online, or clean structured outline notes when offline), reporting live
  progress to `MasterResultPanel`.
- **Clean lifecycle:** Fully inspectable and cancellable at any time via voice
  (`"list timed tasks"`, `"cancel timed task 1"`, `"stop all timed tasks"`)
  and cleanly terminated on `shutdown_jarvis()` or Task Manager exit.
"""

from __future__ import annotations

import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from core.net import is_online
from core.paths import load_api_key_from_env_file

try:
    from google import genai
    from google.genai import types
except ImportError:  # pragma: no cover
    genai = None  # type: ignore[assignment]
    types = None  # type: ignore[assignment]

_VISION_MODEL = "gemini-3.5-flash-lite"


def parse_duration_seconds(text: str) -> int | None:
    """Parse durations like '5 secs', '10 minutes', '1 hour', '1h 30m', '2m'."""
    s = str(text or "").strip().lower()
    if not s:
        return None
    total = 0
    matched = False
    for num_s, unit in re.findall(r"(\d+(?:\.\d+)?)\s*(h|hr|hrs|hour|hours|m|min|mins|minute|minutes|s|sec|secs|second|seconds)\b", s):
        val = float(num_s)
        matched = True
        if unit.startswith("h"):
            total += int(round(val * 3600))
        elif unit.startswith("m"):
            total += int(round(val * 60))
        else:
            total += int(round(val))
    return total if matched and total > 0 else None


def format_duration(seconds: float) -> str:
    secs = max(0, int(round(seconds)))
    h, rem = divmod(secs, 3600)
    m, s = divmod(rem, 60)
    parts: list[str] = []
    if h:
        parts.append(f"{h}h")
    if m:
        parts.append(f"{m}m")
    if s or not parts:
        parts.append(f"{s}s")
    return " ".join(parts)


@dataclass
class TimedTask:
    task_id: int
    kind: str  # "delayed" | "writing_session"
    label: str
    command: str
    start_ts: float
    duration_s: int
    interval_s: int = 0
    output_path: str = ""
    cancelled: bool = False
    completed: bool = False
    sections_written: int = 0
    _stop: threading.Event = field(default_factory=threading.Event, repr=False)

    @property
    def remaining_s(self) -> float:
        if self.cancelled or self.completed:
            return 0.0
        return max(0.0, (self.start_ts + self.duration_s) - time.monotonic())


class TaskScheduler:
    """Thread-safe background engine for delayed commands & duration writing sessions."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._tasks: dict[int, TimedTask] = {}
        self._next_id = 1
        self._execute_cb: Callable[[str], str] | None = None
        self._notify_cb: Callable[[str, str, bool], None] | None = None

    def register_callbacks(
        self,
        *,
        execute_cb: Callable[[str], str] | None = None,
        notify_cb: Callable[[str, str, bool], None] | None = None,
    ) -> None:
        """`execute_cb(command_text) -> result_text`
        `notify_cb(title, message, speak_flag) -> None`
        """
        if execute_cb is not None:
            self._execute_cb = execute_cb
        if notify_cb is not None:
            self._notify_cb = notify_cb

    def _emit(self, title: str, message: str, *, speak: bool = True) -> None:
        cb = self._notify_cb
        if cb is not None:
            try:
                cb(title, message, speak)
            except Exception:
                pass

    def schedule_delayed(self, command: str, delay_seconds: int, *, label: str = "") -> str:
        cmd = str(command or "").strip()
        if not cmd:
            return "Error: Missing command to schedule."
        secs = max(1, min(86400, int(delay_seconds)))

        # Never auto-bypass Windows Lock Screen authentication
        low = cmd.lower()
        if "unlock" in low and ("screen" in low or "pc" in low or "windows" in low or "computer" in low):
            return (
                "I cannot schedule automatic Windows screen unlocking, Master — "
                "Windows protects the Lock Screen and requires manual sign-in. "
                "You can still schedule locking the PC after a delay."
            )

        with self._lock:
            tid = self._next_id
            self._next_id += 1
            task = TimedTask(
                task_id=tid,
                kind="delayed",
                label=label or cmd,
                command=cmd,
                start_ts=time.monotonic(),
                duration_s=secs,
            )
            self._tasks[tid] = task

        def _runner() -> None:
            if task._stop.wait(timeout=secs):
                return
            with self._lock:
                if task.cancelled:
                    return
                task.completed = True
            result = ""
            if self._execute_cb is not None:
                try:
                    result = str(self._execute_cb(cmd))
                except Exception as exc:
                    result = f"Error: {exc}"
            else:
                result = f"Timer fired for: {cmd}"
            self._emit(
                f"TIMED TASK #{tid}",
                f"Executed scheduled command (`{cmd}`) after {format_duration(secs)}:\n\n{result}",
                speak=True,
            )

        threading.Thread(target=_runner, daemon=True, name=f"jarvis-timed-{tid}").start()
        return (
            f"Scheduled task **#{tid}**: `{cmd}` in **{format_duration(secs)}**, Master. "
            f"Say `cancel timed task {tid}` anytime to abort."
        )

    def _draft_section(self, topic: str, section_num: int, total_sections: int, prev_heading: str) -> str:
        """Draft one structured Markdown section via Gemini (or clean offline outline fallback)."""
        api_key = load_api_key_from_env_file()
        if api_key and genai is not None and types is not None and is_online(timeout=1.0, cache_ttl=4.0):
            try:
                client = genai.Client(api_key=api_key)
                prompt = (
                    f"Write Section {section_num} of {total_sections} of a detailed, factual, cleanly formatted "
                    f"Markdown essay/report about: **{topic}**.\n"
                    f"Previous section covered: {prev_heading or 'None (this is the introduction)'}.\n"
                    "Start with a `## <Section Title>` heading, followed by 2–3 crisp paragraphs and a short bullet list "
                    "of key takeaways. Keep it around 250–350 words, no meta-commentary."
                )
                resp = client.models.generate_content(
                    model=_VISION_MODEL,
                    contents=prompt,
                    config=types.GenerateContentConfig(temperature=0.45, max_output_tokens=650),
                )
                txt = (resp.text or "").strip()
                if txt:
                    return txt
            except Exception as exc:
                print(f"[SCHEDULER WARN] Gemini draft fallback: {exc}")

        stamp = datetime.now().strftime("%I:%M %p")
        return (
            f"## Section {section_num}: {topic.title()} — Notes ({stamp})\n\n"
            f"*Offline drafting placeholder — reconnect to Gemini for expanded prose.*\n\n"
            f"- Core concept checkpoint #{section_num} for **{topic}**\n"
            f"- Key question to expand upon in this segment\n"
            f"- Summary / action item before next interval"
        )

    def schedule_writing_session(
        self,
        topic: str,
        duration_seconds: int,
        *,
        interval_seconds: int | None = None,
    ) -> str:
        clean_topic = str(topic or "").strip()
        if not clean_topic:
            return "Error: Missing topic to write about."
        dur = max(30, min(14400, int(duration_seconds)))  # 30s to 4h
        if interval_seconds is not None:
            iv = max(15, min(dur, int(interval_seconds)))
        else:
            # Smart default: ~6–12 evenly spaced sections across the session
            iv = max(30, min(600, dur // 6))
        total_sections = max(1, (dur + iv - 1) // iv)

        drafts_dir = Path.home() / "Documents" / "JarvisCore_Drafts"
        drafts_dir.mkdir(parents=True, exist_ok=True)
        slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", clean_topic).strip("_")[:48] or "draft"
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        out_path = drafts_dir / f"{slug}_{stamp}.md"
        out_path.write_text(
            f"# {clean_topic.title()}\n\n"
            f"*Timed Writing Session by JarvisCore — Duration: {format_duration(dur)} "
            f"(every {format_duration(iv)}, ~{total_sections} sections)*\n\n---\n\n",
            encoding="utf-8",
        )

        with self._lock:
            tid = self._next_id
            self._next_id += 1
            task = TimedTask(
                task_id=tid,
                kind="writing_session",
                label=f"Write about {clean_topic}",
                command=clean_topic,
                start_ts=time.monotonic(),
                duration_s=dur,
                interval_s=iv,
                output_path=str(out_path),
            )
            self._tasks[tid] = task

        def _writer() -> None:
            prev_heading = ""
            sec_num = 0
            while sec_num < total_sections:
                sec_num += 1
                with self._lock:
                    if task.cancelled:
                        return
                section_md = self._draft_section(clean_topic, sec_num, total_sections, prev_heading)
                first_ln = next((ln.lstrip("# ").strip() for ln in section_md.splitlines() if ln.strip()), "")
                if first_ln:
                    prev_heading = first_ln
                try:
                    with out_path.open("a", encoding="utf-8") as fh:
                        fh.write(section_md.strip() + "\n\n")
                except OSError as exc:
                    print(f"[SCHEDULER ERROR] Failed writing draft: {exc}")
                    break

                with self._lock:
                    task.sections_written = sec_num
                    if sec_num >= total_sections:
                        task.completed = True

                self._emit(
                    f"WRITING #{tid} ({sec_num}/{total_sections})",
                    f"**File:** `{out_path}`\n**Remaining:** {format_duration(task.remaining_s)}\n\n{section_md}",
                    speak=(sec_num == total_sections),
                )

                if sec_num >= total_sections:
                    break
                wait_s = min(float(iv), max(0.0, task.remaining_s))
                if wait_s <= 0 or task._stop.wait(timeout=wait_s):
                    return

        threading.Thread(target=_writer, daemon=True, name=f"jarvis-writer-{tid}").start()
        return (
            f"Started timed writing session **#{tid}** on **{clean_topic}** for **{format_duration(dur)}**, Master.\n"
            f"- **Cadence:** 1 section every **{format_duration(iv)}** (~{total_sections} sections)\n"
            f"- **Output File:** `{out_path}`\n"
            f"Say `cancel timed task {tid}` anytime to stop."
        )

    def list_tasks(self) -> str:
        with self._lock:
            active = [t for t in self._tasks.values() if not t.cancelled and not t.completed]
            recent = [t for t in self._tasks.values() if t.completed][-3:]
        lines: list[str] = []
        if active:
            lines.append("## Active Timed Tasks")
            for t in active:
                extra = f" | {t.sections_written} sections | `{t.output_path}`" if t.kind == "writing_session" else ""
                lines.append(f"- **#{t.task_id}** `[{t.kind}]` {t.label} — **{format_duration(t.remaining_s)} left**{extra}")
        else:
            lines.append("No active timed tasks, Master.")
        if recent:
            lines.append("\n## Recently Completed")
            for t in recent:
                lines.append(f"- **#{t.task_id}** {t.label} (completed)")
        return "\n".join(lines)

    def cancel_task(self, task_id: int) -> str:
        with self._lock:
            task = self._tasks.get(int(task_id))
            if task is None or task.cancelled or task.completed:
                return f"Error: No active timed task #{task_id}."
            task.cancelled = True
            task._stop.set()
            return f"Cancelled timed task **#{task_id}** ({task.label}), Master."

    def cancel_all(self) -> str:
        count = 0
        with self._lock:
            for t in self._tasks.values():
                if not t.cancelled and not t.completed:
                    t.cancelled = True
                    t._stop.set()
                    count += 1
        return f"Cancelled **{count}** active timed task(s), Master." if count else "No active timed tasks to cancel, Master."


_SCHEDULER_SINGLETON: TaskScheduler | None = None
_SCHEDULER_LOCK = threading.Lock()


def get_scheduler() -> TaskScheduler:
    global _SCHEDULER_SINGLETON
    with _SCHEDULER_LOCK:
        if _SCHEDULER_SINGLETON is None:
            _SCHEDULER_SINGLETON = TaskScheduler()
        return _SCHEDULER_SINGLETON
