"""JarvisCore v10.0 — Bigger Interactive 3D Hologram, Cockpit Telemetry & 180px Orb.

Pure 2D QPainter rendering (no OpenGL/Qt3D bloat) tuned for smooth 60 FPS on Windows 10:
- Fullscreen 3D core scaled up ~35% with 64-point Fibonacci neural mesh + tether lines
- Direct mouse interactivity on the 3D core:
  * Drag to spin freely in 3D with smooth momentum/inertia damping
  * Hover gently tilts the sphere toward the cursor and brightens nearby nodes
  * Single-click center (without dragging) immediately toggles voice listening
- Dedicated 180×180px floating 3D `OrbWidget` (generous padding, zero clipping)
- Clickable top-left hairline CPU / RAM / DISK readouts (top processes & drives)
- Minimalist bottom-dock quick pills: `[MIC]`, `[MUTE]`, `[CLIPBOARD]`, `[LOG]`, `[ORB F11]`, `[EXIT]`
- Zero Qt thread-safety warnings — all cross-thread updates go through Qt signals
"""

from __future__ import annotations

import html as _html
import math
import os
import random
import re
import time
import webbrowser
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from enum import Enum
from typing import Any
from urllib.parse import urlparse

import psutil
from PySide6.QtCore import QEasingCurve, QLineF, QObject, QPoint, QPropertyAnimation, QRectF, QThread, QTimer, Qt, Signal
from PySide6.QtGui import (
    QAction,
    QBrush,
    QColor,
    QFont,
    QGuiApplication,
    QKeySequence,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPaintEvent,
    QPen,
    QPixmap,
    QRadialGradient,
    QShortcut,
)
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from core.brain import (
    _load_actions_module,
    approve_for_session,
    build_elevation_plan,
    can_always_allow,
    is_always_allow_phrase,
    is_cancel_phrase,
    is_confirm_phrase,
    permission_key_for_plan,
    record_conversation_turn,
)
from core.memory import JarvisMemory

THEMES: dict[str, tuple[str, str]] = {
    "gold": ("MARK VII GOLD", "#FFB800"),
    "cyan": ("ARCREACTOR CYAN", "#00E5FF"),
    "red": ("ULTRON CRIMSON", "#FF2A4B"),
}

EXTRA_THEMES: dict[str, tuple[str, str]] = {
    "purple": ("VOID PURPLE", "#B026FF"),
    "emerald": ("MATRIX EMERALD", "#00E676"),
    "ice": ("CRYSTAL ICE", "#7CE8FF"),
}

_COLOR_ALIASES: dict[str, str] = {
    "crimson": "red",
    "amber": "#FF9500",
    "green": "emerald",
    "blue": "#2979FF",
    "violet": "purple",
    "teal": "#00BFA5",
    "white": "#E2E8F0",
    "orange": "#FF6D00",
    "pink": "#FF4081",
    "yellow": "#FFD600",
}

_LEGACY_THEME_MAP = {"crimson": "red"}
_SPIN_SPEED_PRESETS: dict[str, float] = {
    "slow_motion": 0.25,
    "slow": 0.45,
    "calm": 0.45,
    "normal": 1.0,
    "default": 1.0,
    "fast": 1.85,
    "turbo": 2.8,
}
_SHAPE_CANONICAL: dict[str, str] = {
    "sphere": "sphere",
    "ball": "sphere",
    "globe": "sphere",
    "cube": "cube",
    "square": "cube",
    "box": "cube",
    "pyramid": "pyramid",
    "triangle": "pyramid",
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
_VALID_SHAPES = ("sphere", "cube", "pyramid", "diamond", "hexagon", "circle", "star")


def _sample_wireframe(
    verts: list[tuple[float, float, float]],
    edges: list[tuple[int, int]],
    target_count: int,
) -> tuple[list[tuple[float, float, float]], list[tuple[int, int]]]:
    """Place target_count points on corners + evenly along edges for smooth 0.5s morphing."""
    pts: list[tuple[float, float, float]] = list(verts)
    if len(pts) < target_count and edges:
        remaining = target_count - len(pts)
        per_edge = max(1, remaining // len(edges))
        extra = remaining - per_edge * len(edges)
        for e_idx, (a, b) in enumerate(edges):
            x1, y1, z1 = verts[a]
            x2, y2, z2 = verts[b]
            k_n = per_edge + (1 if e_idx < extra else 0)
            for s in range(1, k_n + 1):
                if len(pts) >= target_count:
                    break
                t = s / float(k_n + 1)
                pts.append((x1 + (x2 - x1) * t, y1 + (y2 - y1) * t, z1 + (z2 - z1) * t))
    while len(pts) < target_count:
        pts.append(pts[len(pts) % len(verts)])
    return pts[:target_count], list(edges)


def _build_shape_layout(shape_name: str, num_points: int = 68, edge_threshold: float = 0.59) -> tuple[list[tuple[float, float, float]], list[tuple[int, int]]]:
    """Precompute unit-sphere-bounded 3D vertex/edge layout for any supported shape."""
    canon = _SHAPE_CANONICAL.get(str(shape_name or "sphere").strip().lower(), "sphere")
    if canon == "cube":
        s = 0.62
        verts = [(-s, -s, -s), (s, -s, -s), (s, s, -s), (-s, s, -s), (-s, -s, s), (s, -s, s), (s, s, s), (-s, s, s)]
        edges = [(0, 1), (1, 2), (2, 3), (3, 0), (4, 5), (5, 6), (6, 7), (7, 4), (0, 4), (1, 5), (2, 6), (3, 7)]
        return _sample_wireframe(verts, edges, num_points)
    if canon == "pyramid":
        verts = [(0.0, -0.82, 0.0), (-0.68, 0.56, -0.68), (0.68, 0.56, -0.68), (0.68, 0.56, 0.68), (-0.68, 0.56, 0.68)]
        edges = [(0, 1), (0, 2), (0, 3), (0, 4), (1, 2), (2, 3), (3, 4), (4, 1)]
        return _sample_wireframe(verts, edges, num_points)
    if canon == "diamond":
        verts = [(0.0, -0.92, 0.0), (0.0, 0.92, 0.0), (-0.72, 0.0, 0.0), (0.72, 0.0, 0.0), (0.0, 0.0, -0.72), (0.0, 0.0, 0.72)]
        edges = [(0, 2), (0, 3), (0, 4), (0, 5), (1, 2), (1, 3), (1, 4), (1, 5), (2, 4), (4, 3), (3, 5), (5, 2)]
        return _sample_wireframe(verts, edges, num_points)
    if canon == "hexagon":
        r, h = 0.86, 0.28
        verts = []
        for y in (-h, h):
            for i in range(6):
                a = (i / 6.0) * math.tau
                verts.append((math.cos(a) * r, y, math.sin(a) * r))
        edges = [(i, (i + 1) % 6) for i in range(6)] + [(6 + i, 6 + (i + 1) % 6) for i in range(6)] + [(i, 6 + i) for i in range(6)]
        return _sample_wireframe(verts, edges, num_points)
    if canon == "circle":
        n_outer = num_points // 2
        n_inner = num_points - n_outer
        pts = [(math.cos((i / float(n_outer)) * math.tau) * 0.92, math.sin((i / float(n_outer)) * math.tau) * 0.92, 0.0) for i in range(n_outer)]
        pts += [(math.cos((i / float(n_inner)) * math.tau) * 0.56, math.sin((i / float(n_inner)) * math.tau) * 0.56, 0.0) for i in range(n_inner)]
        edges = [(i, (i + 1) % n_outer) for i in range(n_outer)] + [(n_outer + i, n_outer + (i + 1) % n_inner) for i in range(n_inner)]
        return pts, edges
    if canon == "star":
        verts = []
        edges = []
        for layer, z_off in enumerate((-0.14, 0.14)):
            base = layer * 10
            for i in range(10):
                ang = (i / 10.0) * math.tau - math.pi / 2.0
                rad = 0.94 if i % 2 == 0 else 0.42
                verts.append((math.cos(ang) * rad, math.sin(ang) * rad, z_off))
            for i in range(10):
                edges.append((base + i, base + (i + 1) % 10))
        for i in range(0, 10, 2):
            edges.append((i, 10 + i))
        return _sample_wireframe(verts, edges, num_points)

    pts_s: list[tuple[float, float, float]] = []
    golden_angle = math.pi * (3.0 - math.sqrt(5.0))
    for i in range(num_points):
        y = 1.0 - (i / float(num_points - 1)) * 2.0
        r_y = math.sqrt(max(0.0, 1.0 - y * y))
        theta = golden_angle * i
        pts_s.append((math.cos(theta) * r_y, y, math.sin(theta) * r_y))
    edges_s: list[tuple[int, int]] = []
    thresh_sq = edge_threshold * edge_threshold
    for i in range(num_points):
        x1, y1, z1 = pts_s[i]
        degree = 0
        for j in range(i + 1, num_points):
            x2, y2, z2 = pts_s[j]
            dx, dy, dz = x1 - x2, y1 - y2, z1 - z2
            if dx * dx + dy * dy + dz * dz <= thresh_sq:
                edges_s.append((i, j))
                degree += 1
                if degree >= 3:
                    break
    return pts_s, edges_s
_ORB_SIZE_PRESETS: dict[str, int] = {
    "small": 136,
    "medium": 180,
    "large": 224,
}

DEFAULT_THEME = "gold"
DEFAULT_ACCENT_COLOR = THEMES[DEFAULT_THEME][1]


def resolve_theme_or_hex(name_or_hex: str) -> tuple[str, str] | None:
    """Resolve preset name, alias, or `#RRGGBB` hex to `(storage_key, hex_color)`."""
    raw = str(name_or_hex or "").strip().lower()
    if not raw:
        return None
    if raw.startswith("#") and len(raw) == 7:
        c = QColor(raw)
        if c.isValid():
            return raw.upper(), raw.upper()
        return None
    if raw in _COLOR_ALIASES:
        mapped = _COLOR_ALIASES[raw]
        if mapped.startswith("#"):
            return mapped.upper(), mapped.upper()
        raw = mapped
    if raw in THEMES:
        return raw, THEMES[raw][1]
    if raw in EXTRA_THEMES:
        return raw, EXTRA_THEMES[raw][1]
    return None

SHUTDOWN_SIGNAL = "__SHUTDOWN_JARVIS__"
STOP_SPEAKING_SIGNAL = "__STOP_SPEAKING__"


class HudState(str, Enum):
    IDLE = "IDLE"
    LISTENING = "LISTENING"
    THINKING = "THINKING"
    EXECUTING = "EXECUTING"
    SPEAKING = "SPEAKING"
    SHUTTING_DOWN = "SHUTTING_DOWN"
    ERROR = "ERROR"


@dataclass(frozen=True)
class _StateProfile:
    speeds: tuple[float, float, float, float]
    pulse_speed: float
    pulse_strength: float
    wave_energy: float
    bracket_expand: float
    brightness: float = 1.0
    color_override: str | None = None


_STATE_PROFILES: dict[HudState, _StateProfile] = {
    HudState.IDLE: _StateProfile((5.5, -10.5, 14.5, -19.0), 1.8, 0.12, 0.12, 0.0, 0.96),
    HudState.LISTENING: _StateProfile((24.0, -36.0, 48.0, -64.0), 4.9, 0.28, 0.94, 0.04, 1.10),
    HudState.THINKING: _StateProfile((64.0, -102.0, 134.0, -162.0), 7.8, 0.34, 0.46, 0.09, 1.10),
    HudState.EXECUTING: _StateProfile((96.0, -142.0, 180.0, -214.0), 9.0, 0.36, 0.60, 0.11, 1.14, "#00F5A0"),
    HudState.SPEAKING: _StateProfile((30.0, -44.0, 66.0, -82.0), 6.2, 0.28, 1.0, 0.03, 1.10),
    HudState.SHUTTING_DOWN: _StateProfile((1.0, -1.5, 2.0, -2.5), 0.9, 0.03, 0.0, -0.08, 0.24, "#64748B"),
    HudState.ERROR: _StateProfile((5.0, -8.0, 12.0, -10.0), 6.2, 0.28, 0.18, 0.05, 1.0, "#FF3B5C"),
}


def _with_alpha(color: QColor, alpha: int) -> QColor:
    c = QColor(color)
    c.setAlpha(max(0, min(255, int(alpha))))
    return c


def _lerp(a: float, b: float, t: float) -> float:
    return a + (b - a) * t


def _lerp_color(c1: QColor, c2: QColor, t: float) -> QColor:
    return QColor(
        int(_lerp(c1.red(), c2.red(), t)),
        int(_lerp(c1.green(), c2.green(), t)),
        int(_lerp(c1.blue(), c2.blue(), t)),
        int(_lerp(c1.alpha(), c2.alpha(), t)),
    )


def _format_key_badge(plan: Any) -> str | None:
    actions = getattr(plan, "actions", None) or []
    for step in actions:
        intent = getattr(step, "intent", "")
        targets = getattr(step, "targets", None) or []
        if intent == "press_key" and targets:
            key = str(targets[0]).upper()
            cnt = int(targets[1]) if len(targets) >= 2 and str(targets[1]).isdigit() else 1
            return f"[ {key} ×{cnt} ]" if cnt > 1 else f"[ {key} ]"
        if intent == "hold_key" and targets:
            key = str(targets[0]).upper()
            dur = str(targets[1]) if len(targets) >= 2 else "1"
            return f"[ HOLD {key} • {dur}s ]"
        if intent == "release_key" and targets:
            return f"[ REL {str(targets[0]).upper()} ]"
        if intent == "press_hotkey" and targets:
            parts = targets[0].split("+") if len(targets) == 1 and "+" in targets[0] else targets
            return f"[ {' + '.join(str(p).strip().upper() for p in parts if str(p).strip())} ]"
        if intent == "press_sequence" and targets:
            parts = targets[0].split(",") if len(targets) == 1 and "," in targets[0] else targets
            return f"[ {' → '.join(str(p).strip().upper() for p in parts if str(p).strip())} ]"
    return None


class _OrbitNode:
    __slots__ = ("angle", "radius", "speed", "size", "alpha")

    def __init__(self, rng: random.Random, radii: tuple[float, ...]) -> None:
        self.angle = rng.uniform(0.0, math.tau)
        self.radius = rng.choice(radii)
        self.speed = rng.uniform(-0.28, 0.28)
        self.size = rng.uniform(1.4, 2.4)
        self.alpha = rng.randint(130, 240)

    def step(self, dt: float, mul: float) -> None:
        self.angle = (self.angle + self.speed * mul * dt) % math.tau


class _HairlineBar(QWidget):
    """Clickable ultra-thin 2px telemetry bar for top-left mono readout."""

    clicked = Signal()

    def __init__(self, label: str, accent_color: str, tooltip: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._label = label
        self._accent = QColor(accent_color)
        self._value = 0.0
        self._hovered = False
        self.setFixedSize(172, 17)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(tooltip)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)

    def set_value(self, pct: float) -> None:
        self._value = max(0.0, min(100.0, float(pct)))
        self.update()

    def set_accent(self, hex_color: str) -> None:
        c = QColor(hex_color)
        if c.isValid():
            self._accent = c
            self.update()

    def enterEvent(self, event: Any) -> None:
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event: Any) -> None:
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
        super().mouseReleaseEvent(event)

    def paintEvent(self, _event: QPaintEvent) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setFont(QFont("Consolas", 8, QFont.Weight.Bold if self._hovered else QFont.Weight.Normal))
        p.setPen(_with_alpha(self._accent, 255 if self._hovered else 210))
        p.drawText(QRectF(0, 0, 34, 17), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, self._label)

        bx, by, bw = 36.0, 8.5, 92.0
        p.setPen(QPen(_with_alpha(self._accent, 75 if self._hovered else 42), 1.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawLine(round(bx), round(by), round(bx + bw), round(by))
        fill_col = QColor("#FF4D6A") if self._value >= 85 else self._accent
        fw = bw * (self._value / 100.0)
        if fw > 1.0:
            p.setPen(QPen(_with_alpha(fill_col, 255 if self._hovered else 230), 2.1 if self._hovered else 1.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawLine(round(bx), round(by), round(bx + fw), round(by))
        p.setPen(QColor(255, 255, 255, 245) if self._hovered else QColor(210, 222, 235, 220))
        p.drawText(QRectF(134, 0, 38, 17), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, f"{int(round(self._value))}%")


# ---------------------------------------------------------------------------
# Pre-allocated 3D Hologram Palette, Physics & True 3D Concentric Ring Engine
# ---------------------------------------------------------------------------

_PALETTE_BUCKETS = 8


def _make_glow_pixmap(size: int, stops: list[tuple[float, QColor]]) -> QPixmap:
    """Pre-render a radial glow sprite once (zero per-frame gradient churn)."""
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    c = size / 2.0
    grad = QRadialGradient(c, c, c)
    for pos, col in stops:
        grad.setColorAt(pos, col)
    p.setBrush(grad)
    p.setPen(Qt.PenStyle.NoPen)
    p.drawEllipse(QRectF(0.0, 0.0, float(size), float(size)))
    p.end()
    return pm


class _HoloPaletteCache:
    """Caches quantized QPen/QBrush buckets and QPixmap glow sprites by RGB."""

    def __init__(self, initial_color: QColor, *, ambient_size: int = 440, core_size: int = 240, orb_size: int = 180) -> None:
        self._rgb_key: tuple[int, int, int] = (-1, -1, -1)
        self._ambient_size = ambient_size
        self._core_size = core_size
        self._orb_size = orb_size

        self.ring_back_thin: list[QPen] = []
        self.ring_back_gyro: list[QPen] = []
        self.ring_front_thin: list[QPen] = []
        self.ring_front_gyro: list[QPen] = []
        self.ring_front_glow: list[QPen] = []
        self.ring_front_energy: list[QPen] = []
        self.edge_pens: list[QPen] = []
        self.tick_back_minor = QPen()
        self.tick_back_major = QPen()
        self.tick_front_minor = QPen()
        self.tick_front_major = QPen()
        self.label_back_pen = QPen()
        self.label_front_pen = QPen()
        self.node_back_brushes: list[QBrush] = []
        self.node_front_glow_brushes: list[QBrush] = []
        self.node_front_core_brushes: list[QBrush] = []
        self.eq_pens: list[QPen] = []
        self.eq_tip_brush = QBrush(QColor(255, 252, 240, 200))

        self.ambient_pm = QPixmap()
        self.core_pm = QPixmap()
        self.orb_bg_pm = QPixmap()

        self.ensure(initial_color)

    def ensure(self, color: QColor) -> None:
        # Quantize to steps of 4 so smooth lerps don't rebuild every frame once close
        key = (color.red() & ~3, color.green() & ~3, color.blue() & ~3)
        if key == self._rgb_key:
            return
        self._rgb_key = key
        accent = QColor(color.red(), color.green(), color.blue())
        white = QColor(255, 252, 240)

        self.ring_back_thin = []
        self.ring_back_gyro = []
        self.ring_front_thin = []
        self.ring_front_gyro = []
        self.ring_front_glow = []
        self.ring_front_energy = []
        self.edge_pens = []
        self.node_back_brushes = []
        self.node_front_glow_brushes = []
        self.node_front_core_brushes = []
        self.eq_pens = []

        for b in range(_PALETTE_BUCKETS):
            t = b / float(_PALETTE_BUCKETS - 1)
            p = QPen(_with_alpha(accent, int(18 + 38 * t)), 0.72)
            self.ring_back_thin.append(p)
            p = QPen(_with_alpha(accent, int(24 + 54 * t)), 0.90)
            self.ring_back_gyro.append(p)
            p = QPen(_with_alpha(accent, int(92 + 128 * t)), 0.95 + 0.35 * t)
            self.ring_front_thin.append(p)
            p = QPen(_with_alpha(accent, int(125 + 128 * t)), 1.35 + 0.75 * t)
            self.ring_front_gyro.append(p)
            p = QPen(_with_alpha(accent, int(20 + 44 * t)), 3.8)
            self.ring_front_glow.append(p)
            p = QPen(_with_alpha(_lerp_color(accent, white, 0.35 * t), int(110 + 140 * t)), 1.15 + 0.55 * t)
            self.ring_front_energy.append(p)
            self.edge_pens.append(QPen(_with_alpha(accent, int(20 + 82 * t)), 0.72))
            self.node_back_brushes.append(QBrush(_with_alpha(accent, int(24 + 48 * t))))
            self.node_front_glow_brushes.append(QBrush(_with_alpha(accent, int(50 + 96 * t))))
            self.node_front_core_brushes.append(
                QBrush(_with_alpha(_lerp_color(accent, white, 0.38 + 0.52 * t), int(168 + 87 * t)))
            )
            self.eq_pens.append(
                QPen(_with_alpha(accent, int(55 + 188 * t)), 1.4 + 0.65 * t, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
            )

        self.tick_back_minor = QPen(_with_alpha(accent, 42), 0.7)
        self.tick_back_major = QPen(_with_alpha(accent, 78), 1.05)
        self.tick_front_minor = QPen(_with_alpha(accent, 118), 0.85)
        self.tick_front_major = QPen(_with_alpha(accent, 225), 1.35)
        self.label_back_pen = QPen(_with_alpha(accent, 76))
        self.label_front_pen = QPen(_with_alpha(accent, 215))

        self.ambient_pm = _make_glow_pixmap(
            self._ambient_size,
            [
                (0.0, _with_alpha(accent, 44)),
                (0.45, _with_alpha(accent, 22)),
                (0.75, _with_alpha(accent, 8)),
                (1.0, QColor(0, 0, 0, 0)),
            ],
        )
        self.core_pm = _make_glow_pixmap(
            self._core_size,
            [
                (0.0, _with_alpha(white, 205)),
                (0.26, _with_alpha(accent, 160)),
                (0.62, _with_alpha(accent, 46)),
                (1.0, QColor(0, 0, 0, 0)),
            ],
        )
        # Pre-rendered orb backdrop: generous outer halo + subtle dark glass sphere
        pm = QPixmap(self._orb_size, self._orb_size)
        pm.fill(Qt.GlobalColor.transparent)
        op = QPainter(pm)
        op.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        oc = self._orb_size / 2.0
        bloom = QRadialGradient(oc, oc, 84.0)
        bloom.setColorAt(0.0, _with_alpha(accent, 96))
        bloom.setColorAt(0.55, _with_alpha(accent, 24))
        bloom.setColorAt(1.0, QColor(0, 0, 0, 0))
        op.setBrush(bloom)
        op.setPen(Qt.PenStyle.NoPen)
        op.drawEllipse(QRectF(oc - 84.0, oc - 84.0, 168.0, 168.0))
        glass = QRadialGradient(oc, oc, 64.0)
        glass.setColorAt(0.0, QColor(6, 10, 18, 178))
        glass.setColorAt(0.84, QColor(3, 6, 12, 132))
        glass.setColorAt(1.0, QColor(0, 0, 0, 0))
        op.setBrush(glass)
        op.drawEllipse(QRectF(oc - 64.0, oc - 64.0, 128.0, 128.0))
        op.end()
        self.orb_bg_pm = pm


class _SpinPhysics3D:
    """Shared autonomous 3D rotation + click-and-yank fling inertia controller."""

    def __init__(
        self,
        *,
        base_vx: float = 0.14,
        base_vy: float = 0.42,
        base_vz: float = 0.08,
        sensitivity: float = 0.0115,
        max_fling: float = 26.0,
        damping_per_frame: float = 0.94,
    ) -> None:
        self.rx = 0.34
        self.ry = 0.18
        self.rz = 0.0
        self.base_vx = base_vx
        self.base_vy = base_vy
        self.base_vz = base_vz
        self.yank_vx = 0.0
        self.yank_vy = 0.0
        self.ring_yank = 0.0
        self.ring_spin = 0.0
        self.sensitivity = sensitivity
        self.max_fling = max_fling
        self.damping = damping_per_frame

        self.dragging = False
        self.drag_moved = False
        self.motion_paused = False
        self._press_pt: QPoint | None = None
        self._last_pt: QPoint | None = None
        self._last_move_t = 0.0

    def set_motion_paused(self, paused: bool) -> None:
        self.motion_paused = bool(paused)
        if self.motion_paused:
            self.yank_vx = 0.0
            self.yank_vy = 0.0
            self.ring_yank = 0.0

    def begin_drag(self, pt: QPoint) -> None:
        self.dragging = True
        self.drag_moved = False
        self._press_pt = pt
        self._last_pt = pt
        self._last_move_t = time.perf_counter()
        self.yank_vx = 0.0
        self.yank_vy = 0.0
        self.ring_yank = 0.0

    def update_drag(self, pt: QPoint) -> None:
        if not self.dragging or self._last_pt is None:
            return
        now = time.perf_counter()
        dx = pt.x() - self._last_pt.x()
        dy = pt.y() - self._last_pt.y()
        if self._press_pt is not None and (pt - self._press_pt).manhattanLength() > 5:
            self.drag_moved = True
        dt = max(0.004, min(0.05, now - self._last_move_t))
        self._last_pt = pt
        self._last_move_t = now

        d_ry = dx * self.sensitivity
        d_rx = dy * self.sensitivity
        self.ry = (self.ry + d_ry) % math.tau
        self.rx = (self.rx + d_rx) % math.tau
        self.ring_spin = (self.ring_spin + d_ry * 0.55) % math.tau

        # Instantaneous fling velocity blended with EMA for natural whip feel
        inst_vy = d_ry / dt
        inst_vx = d_rx / dt
        self.yank_vy = max(-self.max_fling, min(self.max_fling, 0.35 * self.yank_vy + 0.65 * inst_vy))
        self.yank_vx = max(-self.max_fling, min(self.max_fling, 0.35 * self.yank_vx + 0.65 * inst_vx))
        self.ring_yank = max(-self.max_fling, min(self.max_fling, 0.55 * self.yank_vy + 0.35 * self.yank_vx))

    def end_drag(self) -> bool:
        was_moved = self.drag_moved
        self.dragging = False
        self._press_pt = None
        self._last_pt = None
        # If the pointer stopped moving >100ms before release, avoid phantom fling
        idle_s = time.perf_counter() - self._last_move_t
        if idle_s > 0.10:
            fade = max(0.0, 1.0 - (idle_s - 0.10) * 6.0)
            self.yank_vx *= fade
            self.yank_vy *= fade
            self.ring_yank *= fade
        return was_moved

    def feed_external_delta(self, dx: float, dy: float, dt: float) -> None:
        """Let OrbWidget window dragging also whip its internal 3D core."""
        safe_dt = max(0.004, min(0.05, dt))
        d_ry = dx * (self.sensitivity * 0.85)
        d_rx = dy * (self.sensitivity * 0.85)
        self.ry = (self.ry + d_ry) % math.tau
        self.rx = (self.rx + d_rx) % math.tau
        inst_vy = d_ry / safe_dt
        inst_vx = d_rx / safe_dt
        self.yank_vy = max(-self.max_fling, min(self.max_fling, 0.4 * self.yank_vy + 0.6 * inst_vy))
        self.yank_vx = max(-self.max_fling, min(self.max_fling, 0.4 * self.yank_vx + 0.6 * inst_vx))
        self.ring_yank = max(-self.max_fling, min(self.max_fling, 0.55 * self.yank_vy + 0.35 * self.yank_vx))

    def step(self, dt: float, speed_mul: float = 1.0) -> None:
        if self.motion_paused:
            self.yank_vx = 0.0
            self.yank_vy = 0.0
            self.ring_yank = 0.0
            return
        if not self.dragging:
            decay = math.pow(self.damping, dt * 60.0)
            self.yank_vx *= decay
            self.yank_vy *= decay
            self.ring_yank *= decay
            if abs(self.yank_vx) < 0.002:
                self.yank_vx = 0.0
            if abs(self.yank_vy) < 0.002:
                self.yank_vy = 0.0
            if abs(self.ring_yank) < 0.002:
                self.ring_yank = 0.0
            self.rx = (self.rx + (self.base_vx * speed_mul + self.yank_vx) * dt) % math.tau
            self.ry = (self.ry + (self.base_vy * speed_mul + self.yank_vy) * dt) % math.tau
            self.rz = (self.rz + self.base_vz * speed_mul * dt) % math.tau
        self.ring_spin = (self.ring_spin + (0.62 * speed_mul + self.ring_yank * 0.6) * dt) % math.tau


@dataclass(frozen=True)
class _RingSpec3D:
    radius: float
    tilt_x: float
    tilt_y: float
    tilt_z: float
    speed: float
    segments: int
    kind: str  # "compass", "gyro", "energy"
    active_mask: tuple[bool, ...]
    points: tuple[tuple[float, float, float], ...]


def _build_ring_spec(
    radius: float,
    tilt_x: float,
    tilt_y: float,
    tilt_z: float,
    speed: float,
    segments: int,
    kind: str,
    gaps: tuple[tuple[int, int], ...] = (),
    dash_every: int = 0,
) -> _RingSpec3D:
    # Build vertices in the XY plane so local spin around Z keeps each gimbal ring
    # open, wide, and clearly elliptical instead of collapsing edge-on to a line.
    pts = tuple(
        (
            math.cos((i / float(segments)) * math.tau) * radius,
            math.sin((i / float(segments)) * math.tau) * radius,
            0.0,
        )
        for i in range(segments)
    )
    mask: list[bool] = []
    for i in range(segments):
        if dash_every > 0:
            mask.append((i % dash_every) != (dash_every - 1))
        else:
            in_gap = any(a <= i < b for a, b in gaps)
            mask.append(not in_gap)
    return _RingSpec3D(radius, tilt_x, tilt_y, tilt_z, speed, segments, kind, tuple(mask), pts)


class _HoloEngine3D:
    """Zero-allocation batched 3D concentric ring + Fibonacci neural-sphere renderer."""

    def __init__(self, *, num_points: int = 68, edge_threshold: float = 0.59, full_rings: bool = True, initial_shape: str = "sphere") -> None:
        self._num_points = num_points
        self._edge_threshold = edge_threshold
        self._shape_cache: dict[str, tuple[list[tuple[float, float, float]], list[tuple[int, int]]]] = {
            s: _build_shape_layout(s, num_points, edge_threshold) for s in _VALID_SHAPES
        }
        self._shape_name = _SHAPE_CANONICAL.get(initial_shape.lower(), "sphere")
        init_pts, init_edges = self._shape_cache[self._shape_name]
        self.points: list[tuple[float, float, float]] = list(init_pts)
        self.edges: list[tuple[int, int]] = list(init_edges)
        self._src_pts: list[tuple[float, float, float]] = list(init_pts)
        self._dst_pts: list[tuple[float, float, float]] = list(init_pts)
        self._morph_t = 1.0

        if full_rings:
            # 4 concentric true-3D gimbal rings surrounding the central Fibonacci neural sphere:
            #   1) Outer tilted compass ring with 72 degree ticks + 4 cardinal markers
            #   2) Mid gyroscopic ring A (segmented, tilted open 3D plane 1)
            #   3) Mid gyroscopic ring B (segmented, counter-rotating tilted plane 2)
            #   4) Inner fast-spinning energy band hugging the core
            self.rings: tuple[_RingSpec3D, ...] = (
                _build_ring_spec(2.38, 0.42, -0.18, 0.0, 0.16, 72, "compass"),
                _build_ring_spec(2.04, -0.64, 0.46, 0.52, -0.44, 64, "gyro", gaps=((9, 14), (24, 29), (41, 46), (57, 62))),
                _build_ring_spec(1.74, 0.68, 0.52, -0.78, 0.58, 60, "gyro", gaps=((11, 16), (29, 34), (47, 52))),
                _build_ring_spec(1.32, -0.48, -0.56, 0.28, -0.96, 48, "energy", dash_every=4),
            )
            self._compass_ticks = self._precompute_compass_ticks(2.38, 72)
            self._compass_labels = (
                ("00", 0),
                ("90", 18),
                ("180", 36),
                ("270", 54),
            )
        else:
            # Compact 180px Orb: 3 wide open tilted orbital rings around the Fibonacci sphere
            self.rings = (
                _build_ring_spec(1.24, 0.46, -0.22, 0.18, 0.48, 44, "gyro"),
                _build_ring_spec(1.18, -0.68, 0.48, 0.72, -0.68, 40, "gyro", gaps=((10, 14), (30, 34))),
                _build_ring_spec(1.11, 0.52, 0.62, -0.54, 0.92, 36, "energy", dash_every=3),
            )
            self._compass_ticks = ()
            self._compass_labels = ()

        self._ring_angles: list[float] = [0.0] * len(self.rings)
        self._label_font = QFont("Consolas", 7)

        # Reusable batch buffers (zero per-frame list allocations!)
        self._proj_pts: list[tuple[float, float, float, float]] = [(0.0, 0.0, 0.0, 1.0)] * num_points
        self._edge_buckets: list[list[QLineF]] = [[] for _ in range(_PALETTE_BUCKETS)]
        self._ring_back_thin_b: list[list[QLineF]] = [[] for _ in range(_PALETTE_BUCKETS)]
        self._ring_back_gyro_b: list[list[QLineF]] = [[] for _ in range(_PALETTE_BUCKETS)]
        self._ring_front_thin_b: list[list[QLineF]] = [[] for _ in range(_PALETTE_BUCKETS)]
        self._ring_front_gyro_b: list[list[QLineF]] = [[] for _ in range(_PALETTE_BUCKETS)]
        self._ring_front_energy_b: list[list[QLineF]] = [[] for _ in range(_PALETTE_BUCKETS)]

    @staticmethod
    def _precompute_compass_ticks(radius: float, count: int) -> tuple[tuple[float, float, float, float, bool], ...]:
        ticks = []
        for i in range(count):
            ang = (i / float(count)) * math.tau
            is_major = (i % 6 == 0)
            r_in = radius * (0.935 if is_major else 0.972)
            r_out = radius * (1.032 if is_major else 1.012)
            ca, sa = math.cos(ang), math.sin(ang)
            ticks.append((ca * r_in, sa * r_in, ca * r_out, sa * r_out, is_major))
        return tuple(ticks)

    @staticmethod
    def _rot_matrix(rx: float, ry: float, rz: float) -> tuple[float, float, float, float, float, float, float, float, float]:
        cx, sx = math.cos(rx), math.sin(rx)
        cy, sy = math.cos(ry), math.sin(ry)
        cz, sz = math.cos(rz), math.sin(rz)
        return (
            cy * cz,
            sx * sy * cz - cx * sz,
            cx * sy * cz + sx * sz,
            cy * sz,
            sx * sy * sz + cx * cz,
            cx * sy * sz - sx * cz,
            -sy,
            sx * cy,
            cx * cy,
        )

    @property
    def shape_name(self) -> str:
        return self._shape_name

    def set_shape(self, shape_name: str) -> str:
        canon = _SHAPE_CANONICAL.get(str(shape_name or "sphere").strip().lower(), "sphere")
        if canon == self._shape_name and self._morph_t >= 1.0:
            return canon
        self._shape_name = canon
        self._src_pts = list(self.points)
        dst_pts, dst_edges = self._shape_cache[canon]
        self._dst_pts = dst_pts
        self.edges = dst_edges
        self._morph_t = 0.0
        return canon

    def advance_morph(self, dt: float) -> None:
        if self._morph_t >= 1.0:
            return
        self._morph_t = min(1.0, self._morph_t + dt / 0.50)
        eased = 1.0 - (1.0 - self._morph_t) ** 3
        inv = 1.0 - eased
        for i in range(self._num_points):
            x1, y1, z1 = self._src_pts[i]
            x2, y2, z2 = self._dst_pts[i]
            self.points[i] = (x1 * inv + x2 * eased, y1 * inv + y2 * eased, z1 * inv + z2 * eased)

    def advance_rings(self, dt: float, speed_mul: float, ring_yank: float, *, paused: bool = False) -> None:
        if paused:
            return
        for i, spec in enumerate(self.rings):
            inertia_gain = 0.25 + (i * 0.22)
            self._ring_angles[i] = (
                self._ring_angles[i] + (spec.speed * speed_mul + ring_yank * inertia_gain) * dt
            ) % math.tau

    def render(
        self,
        painter: QPainter,
        pal: _HoloPaletteCache,
        cx: float,
        cy: float,
        sphere_radius: float,
        *,
        rx: float,
        ry: float,
        rz: float,
        fov: float = 4.4,
        node_ripple: float = 1.0,
        eq_values: list[float] | None = None,
        eq_inner_r: float = 0.0,
        eq_max_len: float = 0.0,
        draw_ambient: bool = False,
        ambient_r: float = 0.0,
        brightness: float = 1.0,
        core_scale: float = 0.78,
    ) -> None:
        # Clear reusable line-batch buckets
        for b in range(_PALETTE_BUCKETS):
            self._edge_buckets[b].clear()
            self._ring_back_thin_b[b].clear()
            self._ring_back_gyro_b[b].clear()
            self._ring_front_thin_b[b].clear()
            self._ring_front_gyro_b[b].clear()
            self._ring_front_energy_b[b].clear()

        # 1. Optional wide cached ambient depth glow (single drawPixmap!)
        if draw_ambient and ambient_r > 0.0:
            painter.setOpacity(max(0.15, min(1.0, brightness)))
            painter.drawPixmap(
                QRectF(cx - ambient_r, cy - ambient_r, ambient_r * 2.0, ambient_r * 2.0),
                pal.ambient_pm,
                QRectF(pal.ambient_pm.rect()),
            )

        # 2. Project central Fibonacci sphere using single 3×3 rotation matrix
        m00, m01, m02, m10, m11, m12, m20, m21, m22 = self._rot_matrix(rx, ry, rz)
        sr = sphere_radius * node_ripple
        for idx, (x, y, z) in enumerate(self.points):
            px = m00 * x + m01 * y + m02 * z
            py = m10 * x + m11 * y + m12 * z
            pz = m20 * x + m21 * y + m22 * z
            sc = fov / (fov + pz)
            self._proj_pts[idx] = (cx + px * sr * sc, cy + py * sr * sc, pz, sc)

        # 3. Project every true 3D orbital ring & split into front (z < 0) / back (z >= 0)
        compass_ticks_back_min: list[QLineF] = []
        compass_ticks_back_maj: list[QLineF] = []
        compass_ticks_front_min: list[QLineF] = []
        compass_ticks_front_maj: list[QLineF] = []
        compass_labels_back: list[tuple[float, float, str]] = []
        compass_labels_front: list[tuple[float, float, str]] = []

        max_b = _PALETTE_BUCKETS - 1
        for r_idx, spec in enumerate(self.rings):
            ang = self._ring_angles[r_idx]
            # Compose true gimbal matrix: tilt * local_in_plane_spin(Z) so rings stay open
            # and smoothly tumble under yank inertia without collapsing edge-on to a line.
            wobble = 0.22 - r_idx * 0.03
            t_mat = self._rot_matrix(
                spec.tilt_x + math.sin(rx * 0.7) * wobble,
                spec.tilt_y + math.sin(ry * 0.7) * wobble,
                spec.tilt_z + ang,
            )
            rm00, rm01, rm02, rm10, rm11, rm12, rm20, rm21, rm22 = t_mat
            z_norm = spec.radius * 0.75 + 0.15

            n = spec.segments
            pts = spec.points
            r_sx = [0.0] * n
            r_sy = [0.0] * n
            r_pz = [0.0] * n
            for k in range(n):
                x, y, _ = pts[k]
                px = rm00 * x + rm01 * y
                py = rm10 * x + rm11 * y
                pz = rm20 * x + rm21 * y
                sc = fov / (fov + pz)
                r_sx[k] = cx + px * sphere_radius * sc
                r_sy[k] = cy + py * sphere_radius * sc
                r_pz[k] = pz

            mask = spec.active_mask
            kind = spec.kind
            for k in range(n):
                if not mask[k]:
                    continue
                k2 = (k + 1) % n
                z_mid = (r_pz[k] + r_pz[k2]) * 0.5
                seg = QLineF(r_sx[k], r_sy[k], r_sx[k2], r_sy[k2])
                if z_mid >= 0.0:
                    dt = max(0.0, min(1.0, 1.0 - z_mid / z_norm))
                    bi = int(dt * max_b)
                    if kind == "compass":
                        self._ring_back_thin_b[bi].append(seg)
                    else:
                        self._ring_back_gyro_b[bi].append(seg)
                else:
                    dt = max(0.0, min(1.0, -z_mid / z_norm))
                    bi = int(dt * max_b)
                    if kind == "compass":
                        self._ring_front_thin_b[bi].append(seg)
                    elif kind == "energy":
                        self._ring_front_energy_b[bi].append(seg)
                    else:
                        self._ring_front_gyro_b[bi].append(seg)

            # 3D-projected degree ticks & cardinal markers on the outer compass ring (XY plane)
            if kind == "compass" and self._compass_ticks:
                for x1, y1, x2, y2, is_major in self._compass_ticks:
                    px1 = rm00 * x1 + rm01 * y1
                    py1 = rm10 * x1 + rm11 * y1
                    pz1 = rm20 * x1 + rm21 * y1
                    sc1 = fov / (fov + pz1)
                    px2 = rm00 * x2 + rm01 * y2
                    py2 = rm10 * x2 + rm11 * y2
                    pz2 = rm20 * x2 + rm21 * y2
                    sc2 = fov / (fov + pz2)
                    line = QLineF(
                        cx + px1 * sphere_radius * sc1,
                        cy + py1 * sphere_radius * sc1,
                        cx + px2 * sphere_radius * sc2,
                        cy + py2 * sphere_radius * sc2,
                    )
                    if (pz1 + pz2) * 0.5 >= 0.0:
                        (compass_ticks_back_maj if is_major else compass_ticks_back_min).append(line)
                    else:
                        (compass_ticks_front_maj if is_major else compass_ticks_front_min).append(line)

                lbl_r = spec.radius * 1.095
                for txt, idx_lbl in self._compass_labels:
                    la = (idx_lbl / float(spec.segments)) * math.tau
                    lx, ly = math.cos(la) * lbl_r, math.sin(la) * lbl_r
                    px = rm00 * lx + rm01 * ly
                    py = rm10 * lx + rm11 * ly
                    pz = rm20 * lx + rm21 * ly
                    sc = fov / (fov + pz)
                    entry = (cx + px * sphere_radius * sc, cy + py * sphere_radius * sc, txt)
                    (compass_labels_back if pz >= 0.0 else compass_labels_front).append(entry)

        # ---- PAINTER'S ALGORITHM: BACK -> CORE -> EQUALIZER -> FRONT ----
        painter.setOpacity(max(0.16, min(1.0, brightness)))

        # 4. Back-facing rings & compass ticks (z >= 0, behind core)
        for b in range(_PALETTE_BUCKETS):
            if self._ring_back_thin_b[b]:
                painter.setPen(pal.ring_back_thin[b])
                painter.drawLines(self._ring_back_thin_b[b])
            if self._ring_back_gyro_b[b]:
                painter.setPen(pal.ring_back_gyro[b])
                painter.drawLines(self._ring_back_gyro_b[b])
        if compass_ticks_back_min:
            painter.setPen(pal.tick_back_minor)
            painter.drawLines(compass_ticks_back_min)
        if compass_ticks_back_maj:
            painter.setPen(pal.tick_back_major)
            painter.drawLines(compass_ticks_back_maj)
        if compass_labels_back:
            painter.setFont(self._label_font)
            painter.setPen(pal.label_back_pen)
            for lx, ly, txt in compass_labels_back:
                painter.drawText(QRectF(lx - 14.0, ly - 8.0, 28.0, 16.0), Qt.AlignmentFlag.AlignCenter, txt)

        # 5. Back-facing Fibonacci dots (z >= 0)
        painter.setPen(Qt.PenStyle.NoPen)
        for sx, sy, pz, sc in self._proj_pts:
            if pz >= 0.0:
                dt = max(0.0, min(1.0, 1.0 - pz / 1.15))
                bi = int(dt * max_b)
                r_dot = max(0.7, 1.15 * sc)
                painter.setBrush(pal.node_back_brushes[bi])
                painter.drawEllipse(QRectF(sx - r_dot, sy - r_dot, r_dot * 2.0, r_dot * 2.0))

        # 6. Pre-rendered central plasma core glow (ONE drawPixmap call!)
        core_r = sphere_radius * core_scale
        painter.drawPixmap(
            QRectF(cx - core_r, cy - core_r, core_r * 2.0, core_r * 2.0),
            pal.core_pm,
            QRectF(pal.core_pm.rect()),
        )

        # 7. Tapered audio-reactive equalizer bars (fullscreen core, batched by bucket!)
        if eq_values and eq_inner_r > 0.0 and eq_max_len > 0.0:
            eq_n = len(eq_values)
            eq_b: list[list[QLineF]] = [[] for _ in range(_PALETTE_BUCKETS)]
            tips: list[QRectF] = []
            step_a = math.tau / float(eq_n)
            for i, amp in enumerate(eq_values):
                ang = i * step_a
                ca, sa = math.cos(ang), math.sin(ang)
                ln = max(2.2, amp * eq_max_len)
                x1, y1 = cx + ca * eq_inner_r, cy + sa * eq_inner_r
                x2, y2 = cx + ca * (eq_inner_r + ln), cy + sa * (eq_inner_r + ln)
                bi = max(0, min(max_b, int(amp * max_b)))
                eq_b[bi].append(QLineF(x1, y1, x2, y2))
                if amp > 0.36:
                    tips.append(QRectF(x2 - 1.3, y2 - 1.3, 2.6, 2.6))
            for b in range(_PALETTE_BUCKETS):
                if eq_b[b]:
                    painter.setPen(pal.eq_pens[b])
                    painter.drawLines(eq_b[b])
            if tips:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(pal.eq_tip_brush)
                for tr in tips:
                    painter.drawEllipse(tr)

        # 8. Front-facing neural tether lines (static index pairs, batched!)
        for i, j in self.edges:
            x1, y1, z1, _ = self._proj_pts[i]
            x2, y2, z2, _ = self._proj_pts[j]
            z_avg = (z1 + z2) * 0.5
            if z_avg < 0.16:
                dt = max(0.0, min(1.0, (0.16 - z_avg) / 1.16))
                self._edge_buckets[int(dt * max_b)].append(QLineF(x1, y1, x2, y2))
        for b in range(_PALETTE_BUCKETS):
            if self._edge_buckets[b]:
                painter.setPen(pal.edge_pens[b])
                painter.drawLines(self._edge_buckets[b])

        # 9. Front-facing concentric 3D rings (z < 0, crisp in front of plasma core!)
        for b in range(_PALETTE_BUCKETS):
            if self._ring_front_thin_b[b]:
                painter.setPen(pal.ring_front_thin[b])
                painter.drawLines(self._ring_front_thin_b[b])
            if self._ring_front_gyro_b[b]:
                painter.setPen(pal.ring_front_glow[b])
                painter.drawLines(self._ring_front_gyro_b[b])
                painter.setPen(pal.ring_front_gyro[b])
                painter.drawLines(self._ring_front_gyro_b[b])
            if self._ring_front_energy_b[b]:
                painter.setPen(pal.ring_front_energy[b])
                painter.drawLines(self._ring_front_energy_b[b])
        if compass_ticks_front_min:
            painter.setPen(pal.tick_front_minor)
            painter.drawLines(compass_ticks_front_min)
        if compass_ticks_front_maj:
            painter.setPen(pal.tick_front_major)
            painter.drawLines(compass_ticks_front_maj)
        if compass_labels_front:
            painter.setFont(self._label_font)
            painter.setPen(pal.label_front_pen)
            for lx, ly, txt in compass_labels_front:
                painter.drawText(QRectF(lx - 14.0, ly - 8.0, 28.0, 16.0), Qt.AlignmentFlag.AlignCenter, txt)

        # 10. Front-facing Fibonacci neural dots (z < 0)
        painter.setPen(Qt.PenStyle.NoPen)
        for sx, sy, pz, sc in self._proj_pts:
            if pz < 0.0:
                dt = max(0.0, min(1.0, -pz / 1.05))
                bi = int(dt * max_b)
                glow_r = 2.0 + 1.5 * dt
                dot_r = (0.85 + 0.72 * dt) * sc
                painter.setBrush(pal.node_front_glow_brushes[bi])
                painter.drawEllipse(QRectF(sx - glow_r, sy - glow_r, glow_r * 2.0, glow_r * 2.0))
                painter.setBrush(pal.node_front_core_brushes[bi])
                painter.drawEllipse(QRectF(sx - dot_r, sy - dot_r, dot_r * 2.0, dot_r * 2.0))

        painter.setOpacity(1.0)


def _round_cover_pixmap(raw_bytes: bytes, w: int, h: int, radius: int = 8) -> QPixmap | None:
    """Decode bytes into a center-cropped rounded-corner QPixmap."""
    src = QPixmap()
    if not raw_bytes or not src.loadFromData(raw_bytes):
        return None
    scaled = src.scaled(
        w, h,
        Qt.AspectRatioMode.KeepAspectRatioByExpanding,
        Qt.TransformationMode.FastTransformation,
    )
    cx = max(0, (scaled.width() - w) // 2)
    cy = max(0, (scaled.height() - h) // 2)
    cropped = scaled.copy(cx, cy, w, h)

    out = QPixmap(w, h)
    out.fill(Qt.GlobalColor.transparent)
    p = QPainter(out)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    path = QPainterPath()
    path.addRoundedRect(QRectF(0.0, 0.0, float(w), float(h)), float(radius), float(radius))
    p.setClipPath(path)
    p.drawPixmap(0, 0, cropped)
    p.end()
    return out


class _AsyncThumbLoader(QObject):
    """Downloads search thumbnails off the UI thread (zero 60 FPS stutter)."""

    loaded = Signal(int, int, bytes)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="jarvis-thumb")
        self._gen = 0

    def fetch_batch(self, urls: list[str]) -> int:
        self._gen += 1
        gen = self._gen
        for idx, url in enumerate(urls[:4]):
            if not url or not url.startswith(("http://", "https://")):
                continue
            self._pool.submit(self._download_one, gen, idx, url)
        return gen

    def _download_one(self, gen: int, idx: int, url: str) -> None:
        try:
            import requests

            resp = requests.get(
                url,
                timeout=4.0,
                headers={"User-Agent": "JarvisCore/13.0 (Windows Desktop Assistant)"},
            )
            if resp.status_code == 200 and resp.content:
                self.loaded.emit(gen, idx, resp.content)
        except Exception:
            pass


def _markdown_to_html(text: str, accent_hex: str = DEFAULT_ACCENT_COLOR) -> str:
    """Lightweight zero-dependency Markdown -> dark-theme HTML renderer for MasterResultPanel."""
    src = str(text or "")
    if not src:
        return ""
    lines = src.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    out: list[str] = []
    in_code = False
    code_buf: list[str] = []

    def _inline(s: str) -> str:
        esc = _html.escape(s)
        esc = re.sub(
            r"`([^`]+)`",
            rf'<code style="background:rgba(148,163,184,0.18); color:{accent_hex}; padding:1px 4px; border-radius:3px;">\1</code>',
            esc,
        )
        esc = re.sub(r"\*\*([^*]+)\*\*", r"<b>\1</b>", esc)
        esc = re.sub(r"(?<!\*)\*([^*]+)\*(?!\*)", r"<i>\1</i>", esc)
        esc = re.sub(
            r"\[([^\]]+)\]\((https?://[^)]+)\)",
            rf'<a href="\2" style="color:{accent_hex}; text-decoration:none;">\1</a>',
            esc,
        )
        return esc

    for raw in lines:
        if raw.strip().startswith("```"):
            if in_code:
                code_html = _html.escape("\n".join(code_buf))
                out.append(
                    '<pre style="background:rgba(2,6,14,0.88); color:#E2E8F0; '
                    'padding:8px 10px; border:1px solid rgba(148,163,184,0.28); '
                    f'border-radius:6px; font-family:Consolas,monospace; font-size:9pt; white-space:pre-wrap;">{code_html}</pre>'
                )
                code_buf.clear()
                in_code = False
            else:
                in_code = True
            continue
        if in_code:
            code_buf.append(raw)
            continue

        stripped = raw.strip()
        if not stripped:
            out.append("<div style='height:5px;'></div>")
            continue
        if stripped in ("---", "***"):
            out.append(f'<hr style="border:0; border-top:1px solid rgba(148,163,184,0.3); margin:6px 0;"/>')
            continue
        m_h = re.match(r"^(#{1,3})\s+(.+)$", stripped)
        if m_h:
            lvl = len(m_h.group(1))
            sz = {1: "13pt", 2: "11.5pt", 3: "10.5pt"}[lvl]
            out.append(
                f'<div style="color:{accent_hex}; font-size:{sz}; font-weight:700; margin:6px 0 3px 0;">{_inline(m_h.group(2))}</div>'
            )
            continue
        if stripped.startswith("> "):
            out.append(
                f'<div style="border-left:2px solid {accent_hex}; padding-left:8px; color:#CBD5E1; font-style:italic; margin:2px 0;">{_inline(stripped[2:])}</div>'
            )
            continue
        m_chk = re.match(r"^[-*•]\s+\[([ xX])\]\s+(.+)$", stripped)
        if m_chk:
            box = "☑" if m_chk.group(1).lower() == "x" else "☐"
            out.append(f'<div style="margin:2px 0 2px 6px;">{box} {_inline(m_chk.group(2))}</div>')
            continue
        m_bl = re.match(r"^[-*•]\s+(.+)$", stripped)
        if m_bl:
            out.append(f'<div style="margin:2px 0 2px 8px;"><span style="color:{accent_hex};">•</span> {_inline(m_bl.group(1))}</div>')
            continue
        m_num = re.match(r"^(\d+[.)])\s+(.+)$", stripped)
        if m_num:
            out.append(f'<div style="margin:2px 0 2px 8px;"><span style="color:{accent_hex}; font-weight:600;">{m_num.group(1)}</span> {_inline(m_num.group(2))}</div>')
            continue
        out.append(f'<div style="margin:2px 0;">{_inline(raw)}</div>')

    if in_code and code_buf:
        out.append(
            '<pre style="background:rgba(2,6,14,0.88); color:#E2E8F0; padding:8px; '
            f'font-family:Consolas,monospace; font-size:9pt; white-space:pre-wrap;">{_html.escape(chr(10).join(code_buf))}</pre>'
        )
    return '<div style="line-height:1.42; color:#F1F5F9;">' + "".join(out) + "</div>"


class _RichResultBody(QWidget):
    """Shared scrollable body supporting plain text + web search cards & async thumbnails."""

    def __init__(self, accent_color: str = DEFAULT_ACCENT_COLOR, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._accent = QColor(accent_color)
        self._thumb_gen = 0
        self._thumb_labels: list[QLabel] = []
        self._loader = _AsyncThumbLoader(self)
        self._loader.loaded.connect(self._on_thumb_loaded)

        self.setStyleSheet("QWidget#richBody { background: transparent; }")
        self.setObjectName("richBody")
        self._outer = QVBoxLayout(self)
        self._outer.setContentsMargins(0, 0, 4, 0)
        self._outer.setSpacing(10)

        self._plain_lbl = QLabel("")
        self._plain_lbl.setWordWrap(True)
        self._plain_lbl.setFont(QFont("Segoe UI", 10))
        self._plain_lbl.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse | Qt.TextInteractionFlag.LinksAccessibleByMouse
        )
        self._plain_lbl.setOpenExternalLinks(True)
        self._plain_lbl.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self._outer.addWidget(self._plain_lbl)

        self._cards_box = QWidget()
        self._cards_layout = QVBoxLayout(self._cards_box)
        self._cards_layout.setContentsMargins(0, 0, 0, 0)
        self._cards_layout.setSpacing(8)
        self._cards_box.setVisible(False)
        self._outer.addWidget(self._cards_box)
        self._outer.addStretch(1)

        self._apply_theme()

    def _apply_theme(self) -> None:
        self._plain_lbl.setStyleSheet("color: rgba(241,245,249,242); background: transparent;")

    def set_accent_color(self, hex_color: str) -> None:
        c = QColor(hex_color)
        if c.isValid():
            self._accent = c
            self._apply_theme()

    def _clear_cards(self) -> None:
        self._thumb_labels.clear()
        while self._cards_layout.count():
            item = self._cards_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()

    def set_plain(self, text: str) -> None:
        self._thumb_gen += 1
        self._clear_cards()
        self._cards_box.setVisible(False)
        self._plain_lbl.setTextFormat(Qt.TextFormat.RichText)
        self._plain_lbl.setText(_markdown_to_html(text, accent_hex=self._accent.name()))
        self._plain_lbl.setVisible(True)

    def set_web_search(self, payload: dict[str, Any], thumb_w: int = 192, thumb_h: int = 104) -> None:
        self._clear_cards()
        self._plain_lbl.setVisible(False)
        self._cards_box.setVisible(True)

        r, g, b = self._accent.red(), self._accent.green(), self._accent.blue()
        hx = self._accent.name()

        images = [u for u in (payload.get("images") or []) if isinstance(u, str) and u.startswith(("http://", "https://"))][:4]
        if images:
            grid_host = QWidget()
            grid_v = QVBoxLayout(grid_host)
            grid_v.setContentsMargins(0, 0, 0, 0)
            grid_v.setSpacing(6)
            for row_start in range(0, len(images), 2):
                row_l = QHBoxLayout()
                row_l.setSpacing(6)
                for url in images[row_start : row_start + 2]:
                    lbl = QLabel("Loading…")
                    lbl.setFixedSize(thumb_w, thumb_h)
                    lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
                    lbl.setFont(QFont("Consolas", 7))
                    lbl.setStyleSheet(
                        f"color: rgba(148,163,184,160); background: rgba(12,18,30,220);"
                        f"border: 1px solid rgba({r},{g},{b},72); border-radius: 8px;"
                    )
                    lbl.setCursor(Qt.CursorShape.PointingHandCursor)
                    lbl.mouseReleaseEvent = lambda _e, u=url: webbrowser.open(u)  # type: ignore[method-assign]
                    self._thumb_labels.append(lbl)
                    row_l.addWidget(lbl)
                row_l.addStretch(1)
                grid_v.addLayout(row_l)
            self._cards_layout.addWidget(grid_host)
            self._thumb_gen = self._loader.fetch_batch(images)
        else:
            self._thumb_gen += 1

        results = payload.get("results") or []
        for item in results:
            title = str(item.get("title") or "").strip()
            url = str(item.get("url") or "").strip()
            snippet = str(item.get("snippet") or "").strip()
            if not title:
                continue

            card = QFrame()
            card.setObjectName("searchCard")
            card.setCursor(Qt.CursorShape.PointingHandCursor)
            card.setStyleSheet(
                f"QFrame#searchCard {{ background: rgba(10,16,28,215); border: 1px solid rgba({r},{g},{b},65); border-radius: 7px; }}"
                f"QFrame#searchCard:hover {{ background: rgba(16,24,42,235); border: 1px solid rgba({r},{g},{b},155); }}"
            )
            cl = QVBoxLayout(card)
            cl.setContentsMargins(10, 7, 10, 8)
            cl.setSpacing(2)

            t_lbl = QLabel(title)
            t_lbl.setWordWrap(True)
            t_lbl.setFont(QFont("Segoe UI", 9, QFont.Weight.DemiBold))
            t_lbl.setStyleSheet("color: #F8FAFC; background: transparent;")
            cl.addWidget(t_lbl)

            if url:
                dom = urlparse(url).netloc.replace("www.", "") or url[:48]
                u_lbl = QLabel(dom)
                u_lbl.setFont(QFont("Consolas", 7))
                u_lbl.setStyleSheet(f"color: {hx}; background: transparent;")
                cl.addWidget(u_lbl)
                card.mouseReleaseEvent = lambda _e, target=url: webbrowser.open(target)  # type: ignore[method-assign]

            if snippet:
                s_lbl = QLabel(snippet)
                s_lbl.setWordWrap(True)
                s_lbl.setFont(QFont("Segoe UI", 8))
                s_lbl.setStyleSheet("color: rgba(203,213,225,215); background: transparent;")
                cl.addWidget(s_lbl)

            self._cards_layout.addWidget(card)

    def _on_thumb_loaded(self, gen: int, idx: int, raw_bytes: bytes) -> None:
        if gen != self._thumb_gen or idx >= len(self._thumb_labels):
            return
        lbl = self._thumb_labels[idx]
        pm = _round_cover_pixmap(raw_bytes, lbl.width(), lbl.height(), radius=8)
        if pm is not None:
            lbl.setText("")
            lbl.setPixmap(pm)
        else:
            lbl.setText("N/A")


_SCROLLBAR_QSS = (
    "QScrollArea { background: transparent; border: none; }"
    "QScrollArea > QWidget > QWidget { background: transparent; }"
    "QScrollBar:vertical { background: transparent; width: 6px; margin: 2px 0px; }"
    "QScrollBar::handle:vertical { background: rgba(148,163,184,110); border-radius: 3px; min-height: 24px; }"
    "QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0px; }"
)


class OrbSidePanel(QWidget):
    """Large (460×540px) strictly-sideways floating holographic result & web-search panel."""

    confirm_clicked = Signal()
    always_clicked = Signal()
    cancel_clicked = Signal()

    def __init__(self, accent_color: str = DEFAULT_ACCENT_COLOR) -> None:
        super().__init__()
        self._accent = QColor(accent_color)
        self._pinned = False
        self._last_title = "JARVIS"
        self._last_body = ""
        self._last_search: dict[str, Any] | None = None
        self._chrome_url = ""
        self._orb_widget: QWidget | None = None

        self.setWindowTitle("Jarvis Result")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setMinimumSize(320, 110)
        self.setMaximumSize(480, 560)
        self.setWindowOpacity(1.0)

        self._auto_hide = QTimer(self)
        self._auto_hide.setSingleShot(True)
        self._auto_hide.timeout.connect(self.fade_out)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self._card = QFrame()
        self._card.setObjectName("orbSideCard")
        outer.addWidget(self._card)

        card_l = QVBoxLayout(self._card)
        card_l.setContentsMargins(16, 12, 16, 14)
        card_l.setSpacing(8)

        hdr_row = QHBoxLayout()
        hdr_row.setSpacing(8)
        self._title_lbl = QLabel("JARVIS")
        self._title_lbl.setFont(QFont("Consolas", 9, QFont.Weight.Bold))
        hdr_row.addWidget(self._title_lbl)
        hdr_row.addStretch(1)

        self._chrome_btn = QPushButton("OPEN IN CHROME")
        self._chrome_btn.setFlat(True)
        self._chrome_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._chrome_btn.setFont(QFont("Consolas", 7, QFont.Weight.Bold))
        self._chrome_btn.setVisible(False)
        self._chrome_btn.clicked.connect(lambda: webbrowser.open(self._chrome_url) if self._chrome_url else None)
        hdr_row.addWidget(self._chrome_btn)

        self._pin_btn = QPushButton("PIN")
        self._pin_btn.setFlat(True)
        self._pin_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._pin_btn.setFont(QFont("Consolas", 7, QFont.Weight.Bold))
        self._pin_btn.clicked.connect(self.toggle_pin)
        hdr_row.addWidget(self._pin_btn)

        self._close_btn = QPushButton("✕")
        self._close_btn.setFlat(True)
        self._close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._close_btn.setFont(QFont("Consolas", 9, QFont.Weight.Bold))
        self._close_btn.clicked.connect(self.fade_out)
        hdr_row.addWidget(self._close_btn)
        card_l.addLayout(hdr_row)

        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setStyleSheet(_SCROLLBAR_QSS)
        self._scroll.viewport().setAutoFillBackground(False)

        self._rich = _RichResultBody(accent_color=accent_color)
        self._scroll.setWidget(self._rich)
        card_l.addWidget(self._scroll, 1)

        # Interactive Yes / Always / No permission bar inside OrbSidePanel
        self._perm_bar = QWidget()
        self._perm_bar.setVisible(False)
        pb_l = QHBoxLayout(self._perm_bar)
        pb_l.setContentsMargins(0, 4, 0, 0)
        pb_l.setSpacing(8)
        self._orb_yes_btn = QPushButton("✓ YES")
        self._orb_always_btn = QPushButton("★ ALWAYS")
        self._orb_no_btn = QPushButton("✕ NO")
        for b in (self._orb_yes_btn, self._orb_always_btn, self._orb_no_btn):
            b.setFlat(True)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setFont(QFont("Consolas", 8, QFont.Weight.Bold))
        self._orb_yes_btn.clicked.connect(self.confirm_clicked.emit)
        self._orb_always_btn.clicked.connect(self.always_clicked.emit)
        self._orb_no_btn.clicked.connect(self.cancel_clicked.emit)
        pb_l.addWidget(self._orb_yes_btn)
        pb_l.addWidget(self._orb_always_btn)
        pb_l.addStretch(1)
        pb_l.addWidget(self._orb_no_btn)
        card_l.addWidget(self._perm_bar)

        self._apply_theme()

    @property
    def pinned(self) -> bool:
        return self._pinned

    def _apply_theme(self) -> None:
        r, g, b = self._accent.red(), self._accent.green(), self._accent.blue()
        hx = self._accent.name()
        self._card.setStyleSheet(
            f"QFrame#orbSideCard {{ background: rgba(5,9,16,232); border: 1px solid rgba({r},{g},{b},145); border-radius: 10px; }}"
        )
        self._title_lbl.setStyleSheet(f"color: {hx}; letter-spacing: 1.5px; background: transparent;")
        self._rich.set_accent_color(hx)
        self._chrome_btn.setStyleSheet(
            f"QPushButton {{ color: {hx}; background: rgba({r},{g},{b},24); border: 1px solid rgba({r},{g},{b},95); border-radius: 4px; padding: 2px 7px; }}"
            f"QPushButton:hover {{ background: rgba({r},{g},{b},48); }}"
        )
        pin_col = hx if self._pinned else "rgba(148,163,184,185)"
        self._pin_btn.setText("PINNED" if self._pinned else "PIN")
        self._pin_btn.setStyleSheet(
            f"QPushButton {{ color: {pin_col}; background: transparent; border: none; padding: 2px 4px; }}"
            f"QPushButton:hover {{ color: {hx}; }}"
        )
        self._close_btn.setStyleSheet(
            "QPushButton { color: rgba(148,163,184,185); background: transparent; border: none; padding: 2px 4px; }"
            "QPushButton:hover { color: #FF3B5C; }"
        )
        self._orb_yes_btn.setStyleSheet(
            "QPushButton { color: #00E676; background: rgba(0,230,118,28); border: 1px solid rgba(0,230,118,125); border-radius: 4px; padding: 4px 12px; }"
            "QPushButton:hover { background: rgba(0,230,118,55); }"
        )
        self._orb_always_btn.setStyleSheet(
            f"QPushButton {{ color: {hx}; background: rgba({r},{g},{b},24); border: 1px solid rgba({r},{g},{b},115); border-radius: 4px; padding: 4px 10px; }}"
            f"QPushButton:hover {{ background: rgba({r},{g},{b},48); }}"
        )
        self._orb_no_btn.setStyleSheet(
            "QPushButton { color: #FF4D6D; background: rgba(255,42,75,24); border: 1px solid rgba(255,42,75,120); border-radius: 4px; padding: 4px 12px; }"
            "QPushButton:hover { background: rgba(255,42,75,52); }"
        )

    def set_accent_color(self, hex_color: str) -> None:
        c = QColor(hex_color)
        if c.isValid():
            self._accent = c
            self._apply_theme()

    def set_pinned(self, pinned: bool) -> None:
        self._pinned = bool(pinned)
        if self._pinned:
            self._auto_hide.stop()
        elif self.isVisible():
            self._auto_hide.start(12000)
        self._apply_theme()

    def toggle_pin(self) -> None:
        self.set_pinned(not self._pinned)

    def reposition_near_orb(self, orb: QWidget | None = None) -> tuple[int, int]:
        target = orb or self._orb_widget
        if target is None:
            return (0, 0)
        self._orb_widget = target

        orb_pos = target.pos()
        orb_w = max(1, target.width())
        orb_h = max(1, target.height())
        orb_cx = orb_pos.x() + orb_w // 2
        orb_cy = orb_pos.y() + orb_h // 2

        screen = (
            target.screen()
            or QGuiApplication.screenAt(QPoint(orb_cx, orb_cy))
            or QGuiApplication.primaryScreen()
        )
        if screen is None:
            return (0, 0)
        s_geo = screen.availableGeometry()

        # Target generous 460px width (scales down cleanly on small screens)
        is_search = self._last_search is not None and self._last_search.get("type") == "web_search"
        max_avail_w = max(320, min(460, s_geo.width() - orb_w - 40))
        pw = max_avail_w if is_search else min(440, max_avail_w)

        if is_search:
            ph = min(540, max(280, s_geo.height() - 40))
        else:
            body_h = self._rich._plain_lbl.heightForWidth(pw - 44)
            perm_extra = 40 if self._perm_bar.isVisible() else 0
            ph = min(540, max(126 + perm_extra, body_h + 68 + perm_extra))
        self.resize(pw, ph)

        # Strictly sideways (LEFT if orb is right half, RIGHT if orb is left half) — NEVER below
        if orb_cx >= s_geo.center().x():
            px = orb_pos.x() - pw - 16
        else:
            px = orb_pos.x() + orb_w + 16

        py = orb_cy - ph // 2
        px = max(s_geo.left() + 8, min(px, s_geo.right() - pw - 8))
        py = max(s_geo.top() + 8, min(py, s_geo.bottom() - ph - 8))
        self.move(px, py)
        return (px, py)

    def show_result(
        self,
        title: str,
        body: str,
        orb: QWidget,
        *,
        search_payload: dict[str, Any] | None = None,
        auto_hide_ms: int | None = None,
    ) -> tuple[int, int]:
        self._last_title = title.upper() if title else "JARVIS"
        self._last_body = body
        self._last_search = search_payload if (isinstance(search_payload, dict) and search_payload.get("type") == "web_search") else None
        self._chrome_url = str((self._last_search or {}).get("chrome_url") or "")
        self._chrome_btn.setVisible(bool(self._chrome_url))
        self._orb_widget = orb
        self._title_lbl.setText(self._last_title)

        if self._last_search is not None:
            self._rich.set_web_search(self._last_search, thumb_w=198, thumb_h=108)
        else:
            self._rich.set_plain(body)

        self._scroll.verticalScrollBar().setValue(0)
        px, py = self.reposition_near_orb(orb)

        self.setWindowOpacity(1.0)
        self.show()
        self.raise_()
        self.setWindowOpacity(1.0)

        self._auto_hide.stop()
        if not self._pinned:
            base = 18000 if self._last_search is not None else max(12000, min(20000, 11000 + len(body) * 18))
            self._auto_hide.start(auto_hide_ms if auto_hide_ms is not None else base)
        return (px, py)

    def show_last(self, orb: QWidget) -> None:
        if self._last_body or self._last_search is not None:
            self.show_result(self._last_title, self._last_body, orb, search_payload=self._last_search)

    def set_permission_buttons(self, visible: bool, *, show_always: bool = False) -> None:
        self._perm_bar.setVisible(bool(visible))
        self._orb_always_btn.setVisible(bool(visible and show_always))

    def fade_out(self) -> None:
        self._auto_hide.stop()
        self._perm_bar.setVisible(False)
        self.hide()


class OrbWidget(QWidget):
    """Resizable floating 3D holographic orb sharing the yank-inertia engine."""

    expand_requested = Signal()
    voice_toggle_requested = Signal()
    theme_selected = Signal(str)
    shutdown_requested = Signal()
    orb_moved = Signal()

    def __init__(self, memory: JarvisMemory | None = None, accent_color: str = DEFAULT_ACCENT_COLOR) -> None:
        super().__init__()
        self._memory = memory
        self._base_accent = QColor(accent_color)
        self._current_color = QColor(accent_color)
        self._state = HudState.IDLE
        self._spin_speed_mul = 1.0
        self._orb_px = 180

        self._engine = _HoloEngine3D(num_points=76, edge_threshold=0.56, full_rings=False)
        self._physics = _SpinPhysics3D(base_vx=0.18, base_vy=0.52, base_vz=0.10)
        self._palette = _HoloPaletteCache(self._current_color, ambient_size=180, core_size=96, orb_size=180)
        self._pulse_phase = 0.0
        self._last_tick = time.perf_counter()

        self._press_pos: QPoint | None = None
        self._last_drag_pos: QPoint | None = None
        self._last_drag_t: float = 0.0
        self._drag_offset: QPoint | None = None
        self._moved = False

        self.setWindowTitle("Jarvis Orb")
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFixedSize(self._orb_px, self._orb_px)

        self._f11 = QShortcut(QKeySequence("F11"), self)
        self._f11.activated.connect(self.expand_requested.emit)

        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.setInterval(16)
        self._timer.timeout.connect(self._tick)

        self._restore_position()

    def _restore_position(self) -> None:
        screen = self.screen()
        if screen is None:
            return
        geo = screen.availableGeometry()
        sz = self._orb_px
        sx = self._memory.get_pref("orb_pos_x", "") if self._memory else ""
        sy = self._memory.get_pref("orb_pos_y", "") if self._memory else ""
        if sx != "" and sy != "":
            try:
                self.move(
                    max(geo.left(), min(int(sx), geo.right() - sz)),
                    max(geo.top(), min(int(sy), geo.bottom() - sz)),
                )
                return
            except (TypeError, ValueError):
                pass
        self.move(geo.right() - sz - 24, geo.bottom() - sz - 34)

    def _save_position(self) -> None:
        if self._memory is not None:
            self._memory.set_pref("orb_pos_x", self.pos().x())
            self._memory.set_pref("orb_pos_y", self.pos().y())

    def set_accent_color(self, hex_color: str) -> None:
        c = QColor(hex_color)
        if c.isValid():
            self._base_accent = c
            self._current_color = QColor(c)
            self._palette.ensure(self._current_color)
            self.update()

    def set_spin_speed(self, multiplier: float) -> None:
        self._spin_speed_mul = max(0.1, min(3.0, float(multiplier)))

    def set_shape(self, shape_name: str) -> str:
        res = self._engine.set_shape(shape_name)
        self.update()
        return res

    def set_motion_paused(self, paused: bool) -> None:
        self._physics.set_motion_paused(paused)
        self.update()

    def set_orb_size(self, size_px: int) -> None:
        px = max(120, min(260, int(size_px)))
        if px == self._orb_px:
            return
        self._orb_px = px
        self.setFixedSize(px, px)
        self._palette = _HoloPaletteCache(self._current_color, ambient_size=px, core_size=int(px * 0.54), orb_size=px)
        self.orb_moved.emit()
        self.update()

    def set_state(self, state: HudState) -> None:
        self._state = state
        self.update()

    def showEvent(self, event: Any) -> None:
        super().showEvent(event)
        self._last_tick = time.perf_counter()
        if not self._timer.isActive():
            self._timer.start()

    def hideEvent(self, event: Any) -> None:
        self._timer.stop()
        super().hideEvent(event)

    def _tick(self) -> None:
        now = time.perf_counter()
        dt = min(now - self._last_tick, 0.05)
        self._last_tick = now

        prof = _STATE_PROFILES[self._state]
        target = QColor(prof.color_override) if prof.color_override else self._base_accent
        self._current_color = _lerp_color(self._current_color, target, min(1.0, dt * 7.0))
        self._palette.ensure(self._current_color)

        rot_mul = {
            HudState.IDLE: 0.90,
            HudState.LISTENING: 1.65,
            HudState.THINKING: 2.65,
            HudState.EXECUTING: 3.25,
            HudState.SPEAKING: 1.75,
            HudState.SHUTTING_DOWN: 0.14,
        }.get(self._state, 0.95) * self._spin_speed_mul

        self._physics.step(dt, rot_mul)
        self._engine.advance_morph(dt)
        self._engine.advance_rings(dt, rot_mul, self._physics.ring_yank, paused=self._physics.motion_paused)
        if not self._physics.motion_paused:
            self._pulse_phase = (self._pulse_phase + prof.pulse_speed * dt) % math.tau
        self.update()

    def paintEvent(self, _event: QPaintEvent) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        scale = self._orb_px / 180.0
        cx = cy = self._orb_px / 2.0
        p.drawPixmap(QRectF(0.0, 0.0, float(self._orb_px), float(self._orb_px)), self._palette.orb_bg_pm, QRectF(self._palette.orb_bg_pm.rect()))

        pulse = 0.5 + 0.5 * math.sin(self._pulse_phase)
        if self._state == HudState.LISTENING:
            sphere_r, ripple = (48.0 + 3.8 * pulse) * scale, 1.05 + 0.06 * pulse
        elif self._state == HudState.THINKING:
            sphere_r, ripple = (44.0 + 2.0 * pulse) * scale, 0.96
        elif self._state == HudState.EXECUTING:
            sphere_r, ripple = (50.0 + 4.2 * pulse) * scale, 1.08
        elif self._state == HudState.SPEAKING:
            osc = 0.5 + 0.5 * math.sin(self._pulse_phase * 1.9)
            sphere_r, ripple = (46.0 + 5.5 * osc) * scale, 1.02 + 0.07 * osc
        else:
            sphere_r, ripple = (47.0 + 2.0 * pulse) * scale, 1.0

        self._engine.render(
            p, self._palette, cx, cy, sphere_r,
            rx=self._physics.rx, ry=self._physics.ry, rz=self._physics.rz,
            fov=3.4, node_ripple=ripple, draw_ambient=False, brightness=1.0, core_scale=0.76,
        )

        # Minimalist live speaking waveform bars directly inside the 180px orb
        if self._state == HudState.SPEAKING:
            bar_count = 9
            bar_w = max(2.0, 2.2 * scale)
            gap = 4.5 * scale
            total_w = bar_count * bar_w + (bar_count - 1) * gap
            start_x = cx - total_w / 2.0
            base_y = cy + 52.0 * scale
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(self._current_color)
            for i in range(bar_count):
                phase = self._pulse_phase * 2.6 + i * 0.75
                amp = 0.25 + 0.75 * abs(math.sin(phase))
                bh = (4.0 + 13.0 * amp) * scale
                bx = start_x + i * (bar_w + gap)
                p.drawRoundedRect(QRectF(bx, base_y - bh / 2.0, bar_w, bh), bar_w / 2.0, bar_w / 2.0)
            p.setBrush(Qt.BrushStyle.NoBrush)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            gp = event.globalPosition().toPoint()
            self._press_pos = gp
            self._last_drag_pos = gp
            self._last_drag_t = time.perf_counter()
            self._drag_offset = gp - self.frameGeometry().topLeft()
            self._moved = False
            self._last_tick = time.perf_counter()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._drag_offset is not None and (event.buttons() & Qt.MouseButton.LeftButton):
            cur = event.globalPosition().toPoint()
            if self._press_pos is not None and (cur - self._press_pos).manhattanLength() > 5:
                self._moved = True
            if self._last_drag_pos is not None:
                now = time.perf_counter()
                dx = cur.x() - self._last_drag_pos.x()
                dy = cur.y() - self._last_drag_pos.y()
                self._physics.feed_external_delta(dx, dy, now - self._last_drag_t)
                self._last_drag_pos = cur
                self._last_drag_t = now
            self.move(cur - self._drag_offset)
            self.orb_moved.emit()
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._drag_offset is not None:
            was_moved = self._moved
            self._drag_offset = None
            self._press_pos = None
            self._last_drag_pos = None
            if was_moved:
                self._save_position()
            else:
                self.expand_requested.emit()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.expand_requested.emit()
        super().mouseDoubleClickEvent(event)

    def contextMenuEvent(self, event: Any) -> None:
        menu = QMenu(self)
        menu.setStyleSheet(
            "QMenu { background: rgba(8,12,20,240); color: #F1F5F9; border: 1px solid rgba(255,184,0,100); padding: 4px; }"
            "QMenu::item { padding: 5px 16px; border-radius: 4px; }"
            "QMenu::item:selected { background: rgba(255,184,0,70); color: #FFFFFF; }"
        )
        menu.addAction("Expand HUD", self.expand_requested.emit)
        menu.addAction("Speak / Listen", self.voice_toggle_requested.emit)
        tm = menu.addMenu("Switch Theme")
        for key, (label, _hex) in THEMES.items():
            act = QAction(label, tm)
            act.triggered.connect(lambda _c=False, k=key: self.theme_selected.emit(k))
            tm.addAction(act)
        menu.addSeparator()
        menu.addAction("Shutdown Jarvis", self.shutdown_requested.emit)
        menu.exec(event.globalPos())


class JarvisHoloCore(QWidget):
    """True 3D concentric-ring hologram with autonomous spin & click-and-yank inertia."""

    core_clicked = Signal()

    def __init__(self, accent_color: str = DEFAULT_ACCENT_COLOR, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        # Autonomous spinning only — do NOT track passive mouse hover movement
        self.setMouseTracking(False)
        self.setMinimumSize(320, 320)

        self._base_accent = QColor(accent_color)
        self._state = HudState.IDLE
        idle = _STATE_PROFILES[HudState.IDLE]
        self._current_color = QColor(self._base_accent)
        self._spin_speed_mul = 1.0
        self._palette = _HoloPaletteCache(self._current_color, ambient_size=460, core_size=220, orb_size=180)
        self._engine = _HoloEngine3D(num_points=68, edge_threshold=0.59, full_rings=True)
        self._physics = _SpinPhysics3D(base_vx=0.11, base_vy=0.34, base_vz=0.06, sensitivity=0.0115)

        self._pulse_speed = idle.pulse_speed
        self._wave_energy = idle.wave_energy
        self._brightness = 1.0
        self._pulse_phase = 0.0
        self._wave_time = 0.0
        self._boot = 0.0
        self._last_tick = time.perf_counter()

        self._eq_count = 44
        self._eq = [0.05] * self._eq_count
        self._state_font = QFont("Consolas", 9, QFont.Weight.Bold)
        self._state_pen = QPen(QColor(255, 252, 240, 235))

        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.setInterval(16)
        self._timer.timeout.connect(self._tick)
        self._timer.start()

    def _target_color(self) -> QColor:
        ov = _STATE_PROFILES[self._state].color_override
        return QColor(ov) if ov else self._base_accent

    def set_accent_color(self, hex_color: str) -> None:
        c = QColor(hex_color)
        if c.isValid():
            self._base_accent = c
            self._current_color = QColor(c)
            self._palette.ensure(self._current_color)
            self.update()

    def set_state(self, state: HudState) -> None:
        self._state = state
        self.update()

    def set_spin_speed(self, multiplier: float) -> None:
        self._spin_speed_mul = max(0.1, min(3.0, float(multiplier)))

    def set_shape(self, shape_name: str) -> str:
        res = self._engine.set_shape(shape_name)
        self.update()
        return res

    def set_motion_paused(self, paused: bool) -> None:
        self._physics.set_motion_paused(paused)
        self.update()

    def pause_animation(self) -> None:
        self._timer.stop()

    def resume_animation(self) -> None:
        self._last_tick = time.perf_counter()
        if not self._timer.isActive():
            self._timer.start()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._physics.begin_drag(event.position().toPoint())
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._physics.dragging:
            self._physics.update_drag(event.position().toPoint())
            self.update()
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._physics.dragging:
            was_moved = self._physics.end_drag()
            if not was_moved:
                pt = event.position().toPoint()
                cx, cy = self.width() / 2.0, self.height() / 2.0
                if math.hypot(pt.x() - cx, pt.y() - cy) <= min(self.width(), self.height()) * 0.28:
                    self.core_clicked.emit()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def _tick(self) -> None:
        now = time.perf_counter()
        dt = min(now - self._last_tick, 0.05)
        self._last_tick = now
        if self._boot < 1.0:
            self._boot = min(1.0, self._boot + dt / 0.95)

        prof = _STATE_PROFILES[self._state]
        s = min(1.0, dt * (3.0 if self._state == HudState.SHUTTING_DOWN else 6.0))
        self._current_color = _lerp_color(self._current_color, self._target_color(), s)
        self._palette.ensure(self._current_color)

        self._pulse_speed = _lerp(self._pulse_speed, prof.pulse_speed, s)
        self._wave_energy = _lerp(self._wave_energy, prof.wave_energy, min(1.0, dt * 6.5))
        self._brightness = _lerp(self._brightness, prof.brightness, s)

        rot_mul = {
            HudState.IDLE: 1.0,
            HudState.LISTENING: 1.65,
            HudState.THINKING: 2.55,
            HudState.EXECUTING: 3.15,
            HudState.SPEAKING: 1.60,
            HudState.SHUTTING_DOWN: 0.14,
            HudState.ERROR: 0.85,
        }.get(self._state, 1.0) * self._spin_speed_mul

        self._physics.step(dt, rot_mul)
        self._engine.advance_morph(dt)
        self._engine.advance_rings(dt, rot_mul, self._physics.ring_yank, paused=self._physics.motion_paused)
        if not self._physics.motion_paused:
            self._pulse_phase = (self._pulse_phase + prof.pulse_speed * dt) % math.tau
            self._wave_time += dt * (2.2 + 7.2 * self._wave_energy)

        eq_lerp = min(1.0, dt * 11.5)
        wt = self._wave_time
        we = self._wave_energy
        for i in range(self._eq_count):
            w1 = 0.5 + 0.5 * math.sin(wt * 1.15 + i * 0.45)
            w2 = 0.5 + 0.5 * math.cos(wt * 0.78 - i * 0.29)
            self._eq[i] = _lerp(self._eq[i], 0.04 + we * (0.45 * w1 + 0.55 * w2), eq_lerp)

        self.update()

    def paintEvent(self, _event: QPaintEvent) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        w, h = self.width(), self.height()
        cx, cy = w / 2.0, h / 2.0
        eased = 1.0 - (1.0 - self._boot) ** 3
        max_r = min(w, h) * 0.45 * (0.70 + 0.30 * eased)
        sphere_r = max_r * 0.405
        b = max(0.20, min(1.12, self._brightness * eased))
        pulse = 0.5 + 0.5 * math.sin(self._pulse_phase)

        show_eq = self._state != HudState.SHUTTING_DOWN
        self._engine.render(
            p, self._palette, cx, cy, sphere_r,
            rx=self._physics.rx, ry=self._physics.ry, rz=self._physics.rz,
            fov=5.4,
            node_ripple=1.0 + 0.055 * pulse * self._wave_energy,
            eq_values=self._eq if show_eq else None,
            eq_inner_r=max_r * 0.47,
            eq_max_len=max_r * 0.125,
            draw_ambient=True,
            ambient_r=max_r * 1.18,
            brightness=b,
            core_scale=0.82,
        )

        # Crisp center state label
        short_map = {
            HudState.IDLE: "J.A.R.V.I.S.",
            HudState.LISTENING: "LISTENING",
            HudState.THINKING: "ANALYZING",
            HudState.EXECUTING: "EXECUTING",
            HudState.SPEAKING: "SPEAKING",
            HudState.SHUTTING_DOWN: "OFFLINE",
            HudState.ERROR: "ALERT",
        }
        p.setFont(self._state_font)
        p.setOpacity(max(0.25, min(1.0, b)))
        p.setPen(self._state_pen)
        p.drawText(QRectF(cx - 70.0, cy - 12.0, 140.0, 24.0), Qt.AlignmentFlag.AlignCenter, short_map[self._state])
        p.setOpacity(1.0)


_INSTANT_LOCAL_ACK_INTENTS = frozenset({
    "close_app", "press_key", "update_ui", "browser_action",
    "set_volume", "mute", "media_control", "volume_up", "volume_down",
    "adjust_volume", "open_app", "play_youtube", "search_youtube", "focus_window",
    "set_brightness", "adjust_brightness", "toggle_network", "manage_window",
    "mouse_action", "take_screenshot",
})


class CommandWorker(QThread):
    state_changed = Signal(str)
    early_ack = Signal(str, float)
    completed = Signal(object)
    failed = Signal(str)

    def __init__(
        self,
        prompt: str,
        classify_fn: Callable[[str], Any],
        execute_fn: Callable[[Any], str] | None = None,
        memory: JarvisMemory | None = None,
        *,
        pre_approved_plan: Any | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._prompt = prompt
        self._classify_fn = classify_fn
        self._execute_fn = execute_fn
        self._memory = memory
        self._pre_approved_plan = pre_approved_plan

    def run(self) -> None:
        t_start = time.perf_counter()
        early_acked = False
        try:
            if self._pre_approved_plan is not None:
                plan = self._pre_approved_plan
                self.state_changed.emit(HudState.EXECUTING.value)
                status = str(self._execute_fn(plan)) if self._execute_fn else str(getattr(plan, "reply", ""))
                intent_type = "command"
            else:
                plan = self._classify_fn(self._prompt)
                raw_it = getattr(plan, "intent_type", None)
                intent_type = str(raw_it.value if hasattr(raw_it, "value") else (raw_it or "command"))
                route_pre = str(getattr(plan, "route_mode", "GEMINI") or "GEMINI")
                intent_pre = str(getattr(plan, "intent", "") or "")
                if intent_type == "confirmation_needed":
                    status = str(getattr(plan, "reply", "") or getattr(plan, "summary", "Confirm action?"))
                elif self._execute_fn is None:
                    status = str(getattr(plan, "reply", "") or getattr(plan, "summary", plan))
                else:
                    # Play instant cached ack in parallel with 0-token local OS execution
                    if route_pre == "LOCAL" and intent_pre in _INSTANT_LOCAL_ACK_INTENTS:
                        ack_phrase = "Done, Master." if intent_pre in ("press_key", "mute", "set_volume", "volume_up", "volume_down", "media_control") else "Certainly, Master."
                        self.early_ack.emit(ack_phrase, max(0.0, time.perf_counter() - t_start))
                        early_acked = True
                    self.state_changed.emit(HudState.EXECUTING.value)
                    status = str(self._execute_fn(plan))
            brain_s = max(0.0, time.perf_counter() - t_start)

            thought = str(getattr(plan, "thought", "") or "").strip()
            follow_up = str(getattr(plan, "follow_up", "") or "").strip()
            reply = str(getattr(plan, "reply", "") or getattr(plan, "response_text", "") or "").strip()
            read_verbatim = bool(getattr(plan, "read_verbatim", False))
            route_mode = str(getattr(plan, "route_mode", "GEMINI") or "GEMINI")
            key_badge = _format_key_badge(plan) if intent_type != "confirmation_needed" else None

            if status.strip() == SHUTDOWN_SIGNAL:
                self.completed.emit({
                    "message": reply or "Powering down, Master. Until next time.",
                    "speak_text": reply or "Powering down, Master. Until next time.",
                    "thought": thought, "follow_up": "", "intent_type": "shutdown_jarvis",
                    "read_verbatim": False, "route_mode": route_mode, "key_badge": None, "plan": plan,
                })
                return

            if status.strip() == STOP_SPEAKING_SIGNAL:
                self.completed.emit({
                    "message": "Speech stopped.", "speak_text": "",
                    "thought": thought, "follow_up": "", "intent_type": "stop_speaking",
                    "read_verbatim": False, "route_mode": route_mode, "key_badge": None, "plan": plan,
                })
                return

            if intent_type in ("confirmation_needed", "clarification"):
                speak_text = reply or status
            elif read_verbatim and not status.lstrip().lower().startswith("error:"):
                speak_text = status if (getattr(plan, "intent", "") == "read_text" and status.strip()) else (reply or status)
                status = speak_text
            elif getattr(plan, "intent", "") == "calculate" and not status.lstrip().lower().startswith("error:"):
                speak_text = status.replace("=", "equals")
            elif getattr(plan, "intent", "") in ("analyze_screen", "summarize_last_search"):
                # Keep spoken reply crisp (first 1–2 sentences) while full summary displays in side panel
                if getattr(plan, "intent", "") == "summarize_last_search" and status.strip():
                    first_part = status.split("\n", 1)[0].strip()
                    speak_text = first_part[:220] if first_part else (reply or status)
                else:
                    speak_text = status
            elif intent_type == "question":
                speak_text = status if getattr(plan, "intent", "") == "list_facts" else (reply or status)
            else:
                speak_text = reply if reply and "error:" not in status.lower() else status

            # Build the richest text for rolling conversation memory so Jarvis remembers EVERY word
            mem_reply = status.strip()
            if reply and reply.strip() and reply.strip() != mem_reply:
                mem_reply = f"{reply.strip()}\n{mem_reply}" if mem_reply and intent_type not in ("question", "clarification") else (reply.strip() if len(reply.strip()) >= len(mem_reply) else mem_reply)
            if not mem_reply:
                mem_reply = speak_text or reply
            if intent_type != "confirmation_needed":
                try:
                    acts_summary = "; ".join(
                        f"{a.intent}({', '.join(map(str, a.targets))})"
                        for a in (getattr(plan, "actions", None) or [])
                    )
                    record_conversation_turn(self._prompt, mem_reply, actions=acts_summary)
                except Exception:
                    pass

            if self._memory is not None and intent_type != "confirmation_needed":
                try:
                    payload = plan.model_dump() if hasattr(plan, "model_dump") else {"summary": str(plan)}
                    row_status = "error" if status.lstrip().lower().startswith("error:") else "ok"
                    self._memory.log_command(self._prompt, payload, mem_reply, status=row_status)
                except Exception:
                    pass

            search_payload = None
            analysis_title = ""
            try:
                am = _load_actions_module()
                search_payload = am.consume_last_search_payload()
                analysis_title = am.consume_last_analysis_title()
            except Exception:
                search_payload = None
                analysis_title = ""

            self.completed.emit({
                "message": status, "speak_text": speak_text, "thought": thought,
                "follow_up": follow_up, "intent_type": intent_type,
                "read_verbatim": read_verbatim and not status.lstrip().lower().startswith("error:"),
                "route_mode": route_mode, "key_badge": key_badge, "plan": plan,
                "search_payload": search_payload, "analysis_title": analysis_title,
                "brain_s": brain_s, "early_acked": early_acked,
            })
        except Exception as exc:
            if self._memory is not None:
                try:
                    self._memory.log_command(self._prompt, {"error": str(exc)}, str(exc), status="error")
                except Exception:
                    pass
            self.failed.emit(str(exc))


class ApiKeyDialog(QDialog):
    """Sleek dark-themed first-run Gemini API key prompt (frozen-exe friendly)."""

    def __init__(self, accent_hex: str = DEFAULT_ACCENT_COLOR, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("JarvisCore — API Key Setup")
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.Dialog)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFixedSize(460, 210)
        self.api_key = ""

        ac = QColor(accent_hex)
        r, g, b = ac.red(), ac.green(), ac.blue()

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        card = QFrame()
        card.setObjectName("apiCard")
        card.setStyleSheet(
            f"QFrame#apiCard {{ background: rgba(6,10,18,246); border: 1px solid rgba({r},{g},{b},140); border-radius: 10px; }}"
        )
        outer.addWidget(card)

        layout = QVBoxLayout(card)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(12)

        hdr = QLabel("JARVISCORE // FIRST-RUN AUTH")
        hdr.setFont(QFont("Consolas", 9, QFont.Weight.Bold))
        hdr.setStyleSheet(f"color: {accent_hex}; letter-spacing: 2px; background: transparent;")
        layout.addWidget(hdr)

        desc = QLabel("Enter your Gemini API Key, Master. It will be saved locally beside JarvisCore.")
        desc.setWordWrap(True)
        desc.setFont(QFont("Segoe UI", 9))
        desc.setStyleSheet("color: rgba(226,232,240,220); background: transparent;")
        layout.addWidget(desc)

        inp_row = QHBoxLayout()
        inp_row.setSpacing(8)
        self._key_edit = QLineEdit()
        self._key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self._key_edit.setPlaceholderText("AIza...")
        self._key_edit.setFont(QFont("Consolas", 10))
        self._key_edit.setStyleSheet(
            f"QLineEdit {{ color: #F8FAFC; background: rgba(15,23,42,190); border: 1px solid rgba({r},{g},{b},100); border-radius: 5px; padding: 6px 10px; }}"
            f"QLineEdit:focus {{ border: 1px solid {accent_hex}; }}"
        )
        self._key_edit.returnPressed.connect(self._save)
        inp_row.addWidget(self._key_edit, 1)

        self._show_btn = QPushButton("SHOW")
        self._show_btn.setFlat(True)
        self._show_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._show_btn.setFont(QFont("Consolas", 8, QFont.Weight.Bold))
        self._show_btn.setStyleSheet(
            f"QPushButton {{ color: rgba(203,213,225,200); background: transparent; border: 1px solid rgba({r},{g},{b},70); border-radius: 4px; padding: 6px 10px; }}"
        )
        self._show_btn.clicked.connect(self._toggle_show)
        inp_row.addWidget(self._show_btn)
        layout.addLayout(inp_row)

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        skip_btn = QPushButton("SKIP (LOCAL 0-T)")
        skip_btn.setFlat(True)
        skip_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        skip_btn.setFont(QFont("Consolas", 8, QFont.Weight.Bold))
        skip_btn.setStyleSheet("QPushButton { color: rgba(148,163,184,210); background: transparent; padding: 6px 12px; } QPushButton:hover { color: #FFFFFF; }")
        skip_btn.clicked.connect(self.reject)
        btn_row.addWidget(skip_btn)

        save_btn = QPushButton("SAVE & LAUNCH")
        save_btn.setFlat(True)
        save_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        save_btn.setFont(QFont("Consolas", 8, QFont.Weight.Bold))
        save_btn.setStyleSheet(
            f"QPushButton {{ color: #05080F; background: {accent_hex}; border-radius: 4px; padding: 6px 16px; letter-spacing: 1px; }}"
        )
        save_btn.clicked.connect(self._save)
        btn_row.addWidget(save_btn)
        layout.addLayout(btn_row)

    def _toggle_show(self) -> None:
        is_pw = self._key_edit.echoMode() == QLineEdit.EchoMode.Password
        self._key_edit.setEchoMode(QLineEdit.EchoMode.Normal if is_pw else QLineEdit.EchoMode.Password)
        self._show_btn.setText("HIDE" if is_pw else "SHOW")

    def _save(self) -> None:
        val = self._key_edit.text().strip()
        if not val:
            self._key_edit.setFocus()
            return
        self.api_key = val
        self.accept()


class _FullscreenInfoPanel(QFrame):
    """Large sideways holographic readout & web-search panel (right side of viewport)."""

    def __init__(self, accent_color: str = DEFAULT_ACCENT_COLOR, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("infoPanel")
        self._accent = QColor(accent_color)
        self._chrome_url = ""
        self._last_text = ""
        self.setFixedWidth(420)
        self.setMaximumHeight(540)
        self.setMinimumHeight(140)
        self.setVisible(False)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 12, 16, 14)
        layout.setSpacing(8)

        hdr = QHBoxLayout()
        hdr.setSpacing(8)
        self._title = QLabel("JARVIS")
        self._title.setFont(QFont("Consolas", 9, QFont.Weight.Bold))
        hdr.addWidget(self._title)
        hdr.addStretch(1)

        self._chrome_btn = QPushButton("OPEN IN CHROME")
        self._chrome_btn.setFlat(True)
        self._chrome_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._chrome_btn.setFont(QFont("Consolas", 7, QFont.Weight.Bold))
        self._chrome_btn.setVisible(False)
        self._chrome_btn.clicked.connect(lambda: webbrowser.open(self._chrome_url) if self._chrome_url else None)
        hdr.addWidget(self._chrome_btn)

        self._copy_btn = QPushButton("COPY")
        self._copy_btn.setFlat(True)
        self._copy_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._copy_btn.setFont(QFont("Consolas", 7, QFont.Weight.Bold))
        self._copy_btn.clicked.connect(self._copy_text)
        hdr.addWidget(self._copy_btn)

        self._clear_btn = QPushButton("✕")
        self._clear_btn.setFlat(True)
        self._clear_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._clear_btn.setFont(QFont("Consolas", 9, QFont.Weight.Bold))
        self._clear_btn.clicked.connect(self.clear_panel)
        hdr.addWidget(self._clear_btn)
        layout.addLayout(hdr)

        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setStyleSheet(_SCROLLBAR_QSS)
        self._scroll.viewport().setAutoFillBackground(False)

        self._rich = _RichResultBody(accent_color=accent_color)
        self._scroll.setWidget(self._rich)
        layout.addWidget(self._scroll, 1)

        self._apply_theme()

    def _apply_theme(self) -> None:
        r, g, b = self._accent.red(), self._accent.green(), self._accent.blue()
        hx = self._accent.name()
        self.setStyleSheet(
            f"QFrame#infoPanel {{ background: rgba(5,9,16,222); border: 1px solid rgba({r},{g},{b},120); border-radius: 10px; }}"
        )
        self._title.setStyleSheet(f"color: {hx}; letter-spacing: 1.5px; background: transparent;")
        self._rich.set_accent_color(hx)
        self._chrome_btn.setStyleSheet(
            f"QPushButton {{ color: {hx}; background: rgba({r},{g},{b},24); border: 1px solid rgba({r},{g},{b},95); border-radius: 4px; padding: 2px 7px; }}"
            f"QPushButton:hover {{ background: rgba({r},{g},{b},48); }}"
        )
        btn_css = (
            "QPushButton { color: rgba(148,163,184,185); background: transparent; border: none; padding: 2px 5px; }"
            f"QPushButton:hover {{ color: {hx}; }}"
        )
        self._copy_btn.setStyleSheet(btn_css)
        self._clear_btn.setStyleSheet(
            "QPushButton { color: rgba(148,163,184,185); background: transparent; border: none; padding: 2px 5px; }"
            "QPushButton:hover { color: #FF3B5C; }"
        )

    def set_accent_color(self, hex_color: str) -> None:
        c = QColor(hex_color)
        if c.isValid():
            self._accent = c
            self._apply_theme()

    def show_info(self, title: str, text: str, *, search_payload: dict[str, Any] | None = None) -> tuple[int, int]:
        self._last_text = text
        is_search = isinstance(search_payload, dict) and search_payload.get("type") == "web_search"
        self._chrome_url = str((search_payload or {}).get("chrome_url") or "") if is_search else ""
        self._chrome_btn.setVisible(bool(self._chrome_url))
        self._title.setText((title or "JARVIS").upper())

        if is_search and search_payload is not None:
            self.setMinimumHeight(460)
            self._rich.set_web_search(search_payload, thumb_w=182, thumb_h=102)
        else:
            self.setMinimumHeight(140)
            self._rich.set_plain(text)

        self._scroll.verticalScrollBar().setValue(0)
        has_content = is_search or bool(text.strip())
        self.setVisible(has_content)
        if has_content:
            self.show()
            self.raise_()
            self.updateGeometry()
            self.update()
        gp = self.mapToGlobal(QPoint(0, 0))
        return (gp.x(), gp.y())

    def clear_panel(self) -> None:
        self._last_text = ""
        self._chrome_url = ""
        self._chrome_btn.setVisible(False)
        self._rich.set_plain("")
        self.setVisible(False)

    def _copy_text(self) -> None:
        if self._last_text:
            try:
                _load_actions_module().set_clipboard(self._last_text)
                self._copy_btn.setText("COPIED")
                QTimer.singleShot(1200, lambda: self._copy_btn.setText("COPY"))
            except Exception:
                pass


class MasterResultPanel(QWidget):
    """Dedicated always-accessible holographic Master Result Panel with 30-item history.

    Standalone floating top-level window so results ALWAYS show reliably in BOTH
    Fullscreen Mode and F11 Compact Orb Mode, never clipped, never lost when a new
    reply arrives, and draggable anywhere on screen.
    """

    def __init__(self, accent_color: str = DEFAULT_ACCENT_COLOR) -> None:
        super().__init__()
        self._accent = QColor(accent_color)
        self._entries: list[dict[str, Any]] = []
        self._index = -1
        self._pinned = True
        self._chrome_url = ""
        self._drag_offset: QPoint | None = None

        self.setWindowTitle("JarvisCore — Master Result Panel")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.resize(480, 600)
        self.setMinimumSize(360, 260)
        self.setMaximumSize(760, 860)
        self.setWindowOpacity(1.0)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self._card = QFrame()
        self._card.setObjectName("masterResultCard")
        outer.addWidget(self._card)

        card_l = QVBoxLayout(self._card)
        card_l.setContentsMargins(16, 12, 16, 14)
        card_l.setSpacing(8)

        # Draggable header bar
        self._hdr_bar = QWidget()
        self._hdr_bar.setCursor(Qt.CursorShape.SizeAllCursor)
        hdr = QHBoxLayout(self._hdr_bar)
        hdr.setContentsMargins(0, 0, 0, 4)
        hdr.setSpacing(6)

        self._title_lbl = QLabel("MASTER RESULTS")
        self._title_lbl.setFont(QFont("Consolas", 9, QFont.Weight.Bold))
        hdr.addWidget(self._title_lbl)

        self._count_lbl = QLabel("")
        self._count_lbl.setFont(QFont("Consolas", 8))
        hdr.addWidget(self._count_lbl)
        hdr.addStretch(1)

        def _mk_btn(txt: str, slot: Any) -> QPushButton:
            b = QPushButton(txt)
            b.setFlat(True)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setFont(QFont("Consolas", 8, QFont.Weight.Bold))
            b.clicked.connect(slot)
            return b

        self._prev_btn = _mk_btn("<", self.show_prev)
        self._next_btn = _mk_btn(">", self.show_next)
        self._chrome_btn = _mk_btn("CHROME", lambda: webbrowser.open(self._chrome_url) if self._chrome_url else None)
        self._chrome_btn.setVisible(False)
        self._copy_btn = _mk_btn("COPY", self._copy_current)
        self._clear_btn = _mk_btn("CLEAR", self.clear_all)
        self._close_btn = _mk_btn("✕", self.hide)
        for b in (self._prev_btn, self._next_btn, self._chrome_btn, self._copy_btn, self._clear_btn, self._close_btn):
            hdr.addWidget(b)
        card_l.addWidget(self._hdr_bar)

        self._meta_lbl = QLabel("Awaiting output, Master.")
        self._meta_lbl.setFont(QFont("Consolas", 8))
        self._meta_lbl.setStyleSheet("color: rgba(148,163,184,185); background: transparent;")
        card_l.addWidget(self._meta_lbl)

        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setStyleSheet(_SCROLLBAR_QSS)
        self._scroll.viewport().setAutoFillBackground(False)

        self._rich = _RichResultBody(accent_color=accent_color)
        self._scroll.setWidget(self._rich)
        card_l.addWidget(self._scroll, 1)

        self._apply_theme()
        self._dock_right()

    def _dock_right(self) -> None:
        scr = QGuiApplication.primaryScreen()
        if scr is None:
            return
        geo = scr.availableGeometry()
        pw = min(480, max(360, geo.width() // 3))
        ph = min(620, max(320, geo.height() - 120))
        self.resize(pw, ph)
        self.move(geo.right() - pw - 24, geo.top() + (geo.height() - ph) // 2)

    def _apply_theme(self) -> None:
        r, g, b = self._accent.red(), self._accent.green(), self._accent.blue()
        hx = self._accent.name()
        self._card.setStyleSheet(
            f"QFrame#masterResultCard {{ background: rgba(6,10,18,244); border: 1.5px solid rgba({r},{g},{b},185); border-radius: 10px; }}"
        )
        self._title_lbl.setStyleSheet(f"color: {hx}; letter-spacing: 1.5px; background: transparent;")
        self._count_lbl.setStyleSheet("color: rgba(148,163,184,185); background: transparent;")
        self._rich.set_accent_color(hx)
        btn_css = (
            f"QPushButton {{ color: rgba(203,213,225,220); background: rgba({r},{g},{b},18); "
            f"border: 1px solid rgba({r},{g},{b},80); border-radius: 4px; padding: 2px 6px; }}"
            f"QPushButton:hover {{ color: {hx}; background: rgba({r},{g},{b},45); }}"
        )
        for btn in (self._prev_btn, self._next_btn, self._chrome_btn, self._copy_btn, self._clear_btn):
            btn.setStyleSheet(btn_css)
        self._close_btn.setStyleSheet(
            "QPushButton { color: rgba(148,163,184,195); background: transparent; border: none; padding: 2px 6px; }"
            "QPushButton:hover { color: #FF3B5C; }"
        )

    def set_accent_color(self, hex_color: str) -> None:
        c = QColor(hex_color)
        if c.isValid():
            self._accent = c
            self._apply_theme()

    def _render_current(self) -> None:
        if not self._entries or self._index < 0 or self._index >= len(self._entries):
            self._title_lbl.setText("MASTER RESULTS")
            self._count_lbl.setText("0/0")
            self._meta_lbl.setText("No results yet, Master.")
            self._chrome_url = ""
            self._chrome_btn.setVisible(False)
            self._rich.set_plain("")
            return
        entry = self._entries[self._index]
        self._title_lbl.setText(str(entry["title"]).upper())
        self._count_lbl.setText(f"{self._index + 1}/{len(self._entries)}")
        self._meta_lbl.setText(str(entry["ts"]))
        sp = entry.get("search")
        is_search = isinstance(sp, dict) and sp.get("type") == "web_search"
        self._chrome_url = str((sp or {}).get("chrome_url") or "") if is_search else ""
        self._chrome_btn.setVisible(bool(self._chrome_url))
        if is_search and sp is not None:
            self._rich.set_web_search(sp, thumb_w=204, thumb_h=112)
        else:
            self._rich.set_plain(str(entry["text"]))
        self._scroll.verticalScrollBar().setValue(0)

    def push_result(self, title: str, text: str, *, search_payload: dict[str, Any] | None = None, show_now: bool = True) -> tuple[int, int]:
        body = str(text or "").strip()
        sp = search_payload if isinstance(search_payload, dict) and search_payload.get("type") == "web_search" else None
        if not body and sp is None:
            return (self.x(), self.y())
        entry = {
            "title": (title or "JARVIS").strip(),
            "text": body,
            "search": sp,
            "ts": time.strftime("%I:%M:%S %p"),
        }
        self._entries.append(entry)
        if len(self._entries) > 30:
            del self._entries[:-30]
        self._index = len(self._entries) - 1
        self._render_current()
        if show_now:
            self.setWindowOpacity(1.0)
            self.setVisible(True)
            self.show()
            self.raise_()
        return (self.x(), self.y())

    def show_prev(self) -> None:
        if self._entries and self._index > 0:
            self._index -= 1
            self._render_current()

    def show_next(self) -> None:
        if self._entries and self._index < len(self._entries) - 1:
            self._index += 1
            self._render_current()

    def clear_all(self) -> None:
        self._entries.clear()
        self._index = -1
        self._render_current()

    def toggle_visible(self) -> None:
        if self.isVisible():
            self.hide()
        else:
            self._render_current()
            self.setWindowOpacity(1.0)
            self.show()
            self.raise_()

    def _copy_current(self) -> None:
        if self._entries and 0 <= self._index < len(self._entries):
            txt = str(self._entries[self._index].get("text") or "")
            if txt:
                try:
                    _load_actions_module().set_clipboard(txt)
                    self._copy_btn.setText("COPIED")
                    QTimer.singleShot(1100, lambda: self._copy_btn.setText("COPY"))
                except Exception:
                    pass

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and event.position().y() <= 40:
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._drag_offset is not None and (event.buttons() & Qt.MouseButton.LeftButton):
            self.move(event.globalPosition().toPoint() - self._drag_offset)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        self._drag_offset = None
        super().mouseReleaseEvent(event)


class JarvisOverlay(QWidget):
    """Fullscreen interactive 3D holographic HUD paired with 180px `OrbWidget`."""

    voice_toggle_requested = Signal()
    mute_toggle_requested = Signal()
    wake_toggle_requested = Signal()
    clap_toggle_requested = Signal()
    vision_toggle_requested = Signal()
    shutdown_requested = Signal(str)
    stop_speaking_requested = Signal()
    theme_changed = Signal(str)
    result_ready = Signal(str, str, object)
    early_speak_requested = Signal(str, float)
    command_finished = Signal(str, bool)

    def __init__(
        self,
        classify_fn: Callable[[str], Any] | None = None,
        execute_fn: Callable[[Any], str] | None = None,
        *,
        confirm_fn: Callable[[Any], str] | None = None,
        memory: JarvisMemory | None = None,
        theme: str | None = None,
        voice_muted: bool = False,
        wake_enabled: bool = False,
        clap_enabled: bool = False,
        brain_online: bool = True,
        voice_label: str = "RyanNeural",
        start_fullscreen: bool = True,
    ) -> None:
        super().__init__()
        self._classify_fn = classify_fn
        self._execute_fn = execute_fn
        self._confirm_fn = confirm_fn
        self._memory = memory
        self._brain_online = brain_online
        self._is_admin = False
        self._voice_label = voice_label

        raw_theme = theme if theme is not None else (memory.get_pref("theme", DEFAULT_THEME) if memory else DEFAULT_THEME)
        resolved = resolve_theme_or_hex(str(raw_theme))
        if resolved is not None:
            self._theme_key, hex_init = resolved
            self._accent = QColor(hex_init)
        else:
            self._theme_key = DEFAULT_THEME
            self._accent = QColor(DEFAULT_ACCENT_COLOR)

        self._voice_muted = bool(voice_muted)
        self._wake_enabled = bool(wake_enabled)
        self._clap_enabled = bool(clap_enabled)
        self._vision_enabled = False
        self._session_locked = False
        self._pending_unlock_results = False
        self._orb_mode = False
        self._pending_followup_prompt = ""
        self._log_open = False
        self._telemetry_visible = True
        self._online = True
        self._last_thought = ""
        self._last_follow_up = ""
        self._pending_plan: Any | None = None
        self._pending_prompt = ""
        self._state = HudState.IDLE
        self._bg_cache: QPixmap | None = None
        self._bg_cache_key: tuple[int, int, str] | None = None
        self._worker: CommandWorker | None = None

        self.orb = OrbWidget(memory=memory, accent_color=self._accent.name())
        self.orb_panel = OrbSidePanel(accent_color=self._accent.name())
        self.master_panel = MasterResultPanel(accent_color=self._accent.name())
        self.orb_panel.confirm_clicked.connect(self.confirm_pending_action)
        self.orb_panel.always_clicked.connect(self.always_allow_pending_action)
        self.orb_panel.cancel_clicked.connect(self.cancel_pending_action)
        self.orb.expand_requested.connect(self.toggle_orb_mode)
        self.orb.voice_toggle_requested.connect(self.voice_toggle_requested.emit)
        self.orb.theme_selected.connect(self.set_theme)
        self.orb.orb_moved.connect(lambda: self.orb_panel.reposition_near_orb(self.orb))
        self.orb.shutdown_requested.connect(
            lambda: self.shutdown_requested.emit("Powering down, Master. Until next time.")
        )
        self.result_ready.connect(self._on_show_result)

        self._reset_timer = QTimer(self)
        self._reset_timer.setSingleShot(True)
        self._reset_timer.timeout.connect(lambda: self.set_state(HudState.IDLE))

        self._fade_subtitle_timer = QTimer(self)
        self._fade_subtitle_timer.setSingleShot(True)
        self._fade_subtitle_timer.timeout.connect(self._dim_subtitle)

        self._key_flash_timer = QTimer(self)
        self._key_flash_timer.setSingleShot(True)
        self._key_flash_timer.timeout.connect(lambda: self.key_badge.setVisible(False))

        psutil.cpu_percent(interval=None)
        # Prime per-process CPU counters once so clicking the CPU bar shows real percentages
        try:
            for _pr in psutil.process_iter(["cpu_percent"]):
                pass
        except Exception:
            pass
        self._telemetry_timer = QTimer(self)
        self._telemetry_timer.setInterval(2000)
        self._telemetry_timer.timeout.connect(self._poll_telemetry)

        self._last_win_timer = QTimer(self)
        self._last_win_timer.setInterval(400)
        self._last_win_timer.timeout.connect(self._track_previous_window)

        self.setWindowTitle("JarvisCore")
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)

        self._build_ui()
        self._apply_styles()
        self._poll_telemetry()
        self.refresh_feed()

        self._telemetry_timer.start()
        self._last_win_timer.start()

        self._f11_shortcut = QShortcut(QKeySequence("F11"), self)
        self._f11_shortcut.activated.connect(self.toggle_orb_mode)

        if start_fullscreen:
            self.setWindowState(Qt.WindowState.WindowFullScreen)

    @property
    def theme_key(self) -> str:
        return self._theme_key

    def _build_ui(self) -> None:
        self._root = QVBoxLayout(self)
        self._root.setContentsMargins(32, 22, 32, 24)
        self._root.setSpacing(8)

        # Top minimal floating header with clickable CPU / RAM / DISK bars
        top = QHBoxLayout()
        top.setSpacing(12)

        tl = QVBoxLayout()
        tl.setSpacing(3)
        self.status_mono = QLabel("JARVIS // ONLINE")
        self.status_mono.setFont(QFont("Consolas", 9, QFont.Weight.Bold))
        tl.addWidget(self.status_mono)

        self.cpu_bar = _HairlineBar("CPU", self._accent.name(), "Click: Top 5 CPU apps")
        self.ram_bar = _HairlineBar("RAM", self._accent.name(), "Click: Top 5 RAM apps")
        self.disk_bar = _HairlineBar("DSK", self._accent.name(), "Click: List drives & free space")
        self.cpu_bar.clicked.connect(self._show_top_cpu)
        self.ram_bar.clicked.connect(self._show_top_ram)
        self.disk_bar.clicked.connect(self._show_drives)
        tl.addWidget(self.cpu_bar)
        tl.addWidget(self.ram_bar)
        tl.addWidget(self.disk_bar)
        top.addLayout(tl)
        top.addStretch(1)

        self._theme_buttons: dict[str, QPushButton] = {}
        for idx, (key, short_lbl) in enumerate((("gold", "GOLD"), ("cyan", "CYAN"), ("red", "RED"))):
            btn = QPushButton(short_lbl)
            btn.setFlat(True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setFont(QFont("Consolas", 8, QFont.Weight.Bold))
            btn.clicked.connect(lambda _c=False, k=key: self.set_theme(k))
            self._theme_buttons[key] = btn
            top.addWidget(btn)
            if idx < 2:
                sep = QLabel("|")
                sep.setFont(QFont("Consolas", 8))
                sep.setStyleSheet("color: rgba(148,163,184,90); background: transparent;")
                top.addWidget(sep)

        top.addSpacing(16)
        for attr, lbl, slot in (
            ("orb_btn", "ORB [F11]", self.toggle_orb_mode),
            ("log_btn", "LOG", self.toggle_log_drawer),
            ("exit_btn", "EXIT", lambda: self.shutdown_requested.emit("Powering down, Master. Until next time.")),
        ):
            btn = QPushButton(lbl)
            btn.setFlat(True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setFont(QFont("Consolas", 8, QFont.Weight.Bold))
            btn.clicked.connect(slot)
            setattr(self, attr, btn)
            top.addWidget(btn)
        self._root.addLayout(top)

        # Center interactive 3D core + hidden-by-default LOG drawer
        mid_row = QHBoxLayout()
        mid_row.setSpacing(12)

        core_col = QVBoxLayout()
        core_col.setSpacing(6)
        self.reactor = JarvisHoloCore(accent_color=self._accent.name(), parent=self)
        self.reactor.core_clicked.connect(self.voice_toggle_requested.emit)
        core_col.addWidget(self.reactor, 1)

        self.key_badge = QLabel("")
        self.key_badge.setVisible(False)
        self.key_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.key_badge.setFont(QFont("Consolas", 10, QFont.Weight.Bold))
        self.key_badge.setFixedHeight(26)
        core_col.addWidget(self.key_badge, 0, Qt.AlignmentFlag.AlignHCenter)

        self.status_banner = QLabel("")
        self.status_banner.setWordWrap(True)
        self.status_banner.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.status_banner.setFont(QFont("Consolas", 10))
        self.status_banner.setMaximumWidth(820)
        core_col.addWidget(self.status_banner, 0, Qt.AlignmentFlag.AlignHCenter)

        self._confirm_bar = QWidget()
        self._confirm_bar.setVisible(False)
        cf_l = QHBoxLayout(self._confirm_bar)
        cf_l.setContentsMargins(0, 2, 0, 0)
        cf_l.setSpacing(22)
        cf_l.addStretch(1)
        self.confirm_btn = QPushButton("✓  YES — PROCEED")
        self.confirm_btn.setFlat(True)
        self.confirm_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.confirm_btn.setFont(QFont("Consolas", 9, QFont.Weight.Bold))
        self.confirm_btn.clicked.connect(self.confirm_pending_action)
        self.always_btn = QPushButton("★  ALWAYS (SESSION)")
        self.always_btn.setFlat(True)
        self.always_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.always_btn.setFont(QFont("Consolas", 9, QFont.Weight.Bold))
        self.always_btn.setVisible(False)
        self.always_btn.clicked.connect(self.always_allow_pending_action)
        self.cancel_btn = QPushButton("✕  NO — CANCEL")
        self.cancel_btn.setFlat(True)
        self.cancel_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.cancel_btn.setFont(QFont("Consolas", 9, QFont.Weight.Bold))
        self.cancel_btn.clicked.connect(self.cancel_pending_action)
        cf_l.addWidget(self.confirm_btn)
        cf_l.addWidget(self.always_btn)
        cf_l.addWidget(self.cancel_btn)
        cf_l.addStretch(1)
        core_col.addWidget(self._confirm_bar)

        mid_row.addLayout(core_col, 1)

        # Strictly sideways right-side panel beside the 3D hologram (never underneath)
        self.info_panel = _FullscreenInfoPanel(accent_color=self._accent.name(), parent=self)
        mid_row.addWidget(self.info_panel, 0, Qt.AlignmentFlag.AlignVCenter)

        self._log_drawer = QFrame()
        self._log_drawer.setObjectName("logDrawer")
        self._log_drawer.setFixedWidth(292)
        self._log_drawer.setVisible(False)
        log_l = QVBoxLayout(self._log_drawer)
        log_l.setContentsMargins(12, 12, 12, 12)
        log_l.setSpacing(8)
        log_hdr = QLabel("HISTORY & THOUGHT TRACE")
        log_hdr.setFont(QFont("Consolas", 8, QFont.Weight.Bold))
        log_hdr.setStyleSheet("color: rgba(203,213,225,215); letter-spacing: 1.5px; background: transparent;")
        log_l.addWidget(log_hdr)
        self.trace_label = QLabel("THOUGHT: Awaiting input.")
        self.trace_label.setWordWrap(True)
        self.trace_label.setFont(QFont("Consolas", 8))
        log_l.addWidget(self.trace_label)
        self.feed_list = QListWidget()
        self.feed_list.setFont(QFont("Segoe UI", 8))
        self.feed_list.setWordWrap(True)
        self.feed_list.itemClicked.connect(self._on_feed_clicked)
        log_l.addWidget(self.feed_list, 1)
        mid_row.addWidget(self._log_drawer)
        self._root.addLayout(mid_row, 1)

        # Bottom underline command line + quick interactive hover-glow mode pills
        bot_outer = QVBoxLayout()
        bot_outer.setSpacing(8)

        input_row = QHBoxLayout()
        input_row.addStretch(1)
        self.input_box = QLineEdit()
        self.input_box.setPlaceholderText("Speak or enter command, Master...")
        self.input_box.setFont(QFont("Segoe UI", 12))
        self.input_box.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.input_box.setFixedSize(560, 36)
        self.input_box.returnPressed.connect(self._on_submit)
        input_row.addWidget(self.input_box)
        input_row.addStretch(1)
        bot_outer.addLayout(input_row)

        pills_row = QHBoxLayout()
        pills_row.setSpacing(10)
        pills_row.addStretch(1)
        self._quick_pills: list[QPushButton] = []
        for attr, lbl, slot in (
            ("mic_btn", "MIC", self.voice_toggle_requested.emit),
            ("wake_pill", "WAKE: ON" if self._wake_enabled else "WAKE: OFF", self.wake_toggle_requested.emit),
            ("clap_pill", "CLAP: ON" if self._clap_enabled else "CLAP: OFF", self.clap_toggle_requested.emit),
            ("vision_pill", "VISION: ON" if self._vision_enabled else "VISION: OFF", self.vision_toggle_requested.emit),
            ("mute_btn", "MUTE" if not self._voice_muted else "UNMUTE", self.mute_toggle_requested.emit),
            ("clip_pill", "CLIPBOARD READ", lambda: self.submit_prompt("read what I copied")),
            ("log_pill", "LOG", self.toggle_log_drawer),
            ("results_pill", "RESULTS", self.master_panel.toggle_visible),
            ("orb_pill", "ORB F11", self.toggle_orb_mode),
            ("exit_pill", "EXIT", lambda: self.shutdown_requested.emit("Powering down, Master. Until next time.")),
        ):
            pill = QPushButton(f"[{lbl}]")
            pill.setFlat(True)
            pill.setCursor(Qt.CursorShape.PointingHandCursor)
            pill.setFont(QFont("Consolas", 8, QFont.Weight.Bold))
            pill.clicked.connect(slot)
            setattr(self, attr, pill)
            self._quick_pills.append(pill)
            pills_row.addWidget(pill)
        pills_row.addStretch(1)
        bot_outer.addLayout(pills_row)
        self._root.addLayout(bot_outer)

    def _active_hex(self) -> str:
        ov = _STATE_PROFILES[self._state].color_override
        return ov if ov else self._accent.name()

    def _apply_styles(self) -> None:
        accent_hex = self._active_hex()
        ac = QColor(accent_hex)
        r, g, b = ac.red(), ac.green(), ac.blue()

        self.status_mono.setStyleSheet(f"color: rgba({r},{g},{b},235); letter-spacing: 2px; background: transparent;")
        self.cpu_bar.set_accent(accent_hex)
        self.ram_bar.set_accent(accent_hex)
        self.disk_bar.set_accent(accent_hex)

        for key, btn in self._theme_buttons.items():
            col = THEMES[key][1]
            c = QColor(col)
            txt = col if key == self._theme_key else "rgba(148,163,184,155)"
            btn.setStyleSheet(
                f"QPushButton {{ color: {txt}; background: transparent; border: none; padding: 2px 4px; letter-spacing: 1px; }}"
                f"QPushButton:hover {{ color: rgba({c.red()},{c.green()},{c.blue()},255); }}"
            )

        inline = (
            "QPushButton { color: rgba(203,213,225,180); background: transparent; border: none; padding: 2px 6px; letter-spacing: 1px; }"
            f"QPushButton:hover {{ color: {accent_hex}; }}"
        )
        self.orb_btn.setStyleSheet(inline)
        self.log_btn.setStyleSheet(
            f"QPushButton {{ color: {accent_hex}; background: transparent; border: none; padding: 2px 6px; letter-spacing: 1px; }}"
            if self._log_open else inline
        )
        self.exit_btn.setStyleSheet(
            "QPushButton { color: rgba(203,213,225,180); background: transparent; border: none; padding: 2px 6px; letter-spacing: 1px; }"
            "QPushButton:hover { color: #FF3B5C; }"
        )
        self.key_badge.setStyleSheet(
            f"color: {accent_hex}; background: rgba({r},{g},{b},26); border: 1px solid rgba({r},{g},{b},145); border-radius: 5px; padding: 0px 14px; letter-spacing: 2px;"
        )
        self.status_banner.setStyleSheet("color: rgba(241,245,249,240); background: transparent; letter-spacing: 0.35px;")
        self.confirm_btn.setStyleSheet("QPushButton { color: #00F5A0; background: transparent; border-bottom: 1px solid #00F5A0; padding: 3px 10px; letter-spacing: 1.5px; }")
        self.cancel_btn.setStyleSheet("QPushButton { color: #FF3B5C; background: transparent; border-bottom: 1px solid #FF3B5C; padding: 3px 10px; letter-spacing: 1.5px; }")
        self._log_drawer.setStyleSheet(f"QFrame#logDrawer {{ background: rgba(4,8,16,205); border-left: 1px solid rgba({r},{g},{b},72); }}")
        self.trace_label.setStyleSheet(f"color: rgba({r},{g},{b},215); background: transparent; border-bottom: 1px solid rgba({r},{g},{b},42); padding-bottom: 6px;")
        self.feed_list.setStyleSheet(
            "QListWidget { color: rgba(226,232,240,220); background: transparent; border: none; }"
            "QListWidget::item { padding: 5px 4px; border-bottom: 1px solid rgba(255,255,255,14); }"
            f"QListWidget::item:hover {{ color: #FFFFFF; background: rgba({r},{g},{b},34); }}"
        )
        self.input_box.setStyleSheet(
            "QLineEdit { color: #F8FAFC; background: transparent; border: none;"
            f"  border-bottom: 1px solid rgba({r},{g},{b},115); padding: 2px 10px; }}"
            f"QLineEdit:focus {{ border-bottom: 1.5px solid {accent_hex}; }}"
        )

        pill_idle = (
            "QPushButton { color: rgba(186,200,218,175); background: transparent; border: none; padding: 2px 6px; letter-spacing: 1px; }"
            f"QPushButton:hover {{ color: {accent_hex}; background: rgba({r},{g},{b},22); border-radius: 5px; }}"
        )
        pill_active = (
            f"QPushButton {{ color: {accent_hex}; background: rgba({r},{g},{b},34); border: none; border-radius: 5px; padding: 2px 6px; letter-spacing: 1px; }}"
        )
        for pill in self._quick_pills:
            pill.setStyleSheet(pill_idle)
        if self._state == HudState.LISTENING:
            self.mic_btn.setStyleSheet(pill_active)
            self.mic_btn.setText("[LISTEN]")
        else:
            self.mic_btn.setText("[MIC]")
        self.mute_btn.setText("[UNMUTE]" if self._voice_muted else "[MUTE]")
        if self._voice_muted:
            self.mute_btn.setStyleSheet(pill_active)
        self.wake_pill.setText("[WAKE: ON]" if self._wake_enabled else "[WAKE: OFF]")
        if self._wake_enabled:
            self.wake_pill.setStyleSheet(pill_active)
        self.clap_pill.setText("[CLAP: ON]" if self._clap_enabled else "[CLAP: OFF]")
        if self._clap_enabled:
            self.clap_pill.setStyleSheet(pill_active)
        self.vision_pill.setText("[VISION: ON]" if self._vision_enabled else "[VISION: OFF]")
        if self._vision_enabled:
            self.vision_pill.setStyleSheet(pill_active)
        self.always_btn.setStyleSheet(
            f"QPushButton {{ color: {accent_hex}; background: rgba({r},{g},{b},24); border: 1px solid rgba({r},{g},{b},110); border-radius: 5px; padding: 4px 12px; }}"
            f"QPushButton:hover {{ background: rgba({r},{g},{b},48); }}"
        )
        if self._log_open:
            self.log_pill.setStyleSheet(pill_active)
        self.exit_pill.setStyleSheet(
            "QPushButton { color: rgba(186,200,218,175); background: transparent; border: none; padding: 2px 6px; letter-spacing: 1px; }"
            "QPushButton:hover { color: #FF3B5C; background: rgba(255,59,92,28); border-radius: 5px; }"
        )

    def _show_top_cpu(self) -> None:
        procs = []
        n_cpus = max(1, psutil.cpu_count(logical=True) or 1)
        for pr in psutil.process_iter(["pid", "name", "cpu_percent"]):
            try:
                pid = pr.info.get("pid")
                name = str(pr.info.get("name") or "")
                if not name or pid == 0 or name.lower() == "system idle process":
                    continue
                pct = float(pr.info.get("cpu_percent") or 0.0) / n_cpus
                procs.append((pct, name))
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
        procs.sort(reverse=True)
        top5 = [f"{name} ({pct:.1f}%)" for pct, name in procs[:5]]
        msg = "Top CPU: " + (" | ".join(top5) if top5 else "No data yet — click again in 2s.")
        self.set_state(HudState.IDLE, msg)

    def _show_top_ram(self) -> None:
        procs = []
        for pr in psutil.process_iter(["name", "memory_info"]):
            try:
                mi = pr.info.get("memory_info")
                if mi and pr.info.get("name"):
                    procs.append((mi.rss, str(pr.info["name"])))
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
        procs.sort(reverse=True)
        top5 = [f"{name} ({rss / (1024**2):.0f} MB)" for rss, name in procs[:5]]
        self.set_state(HudState.IDLE, "Top RAM: " + " | ".join(top5))

    def _show_drives(self) -> None:
        try:
            msg = str(_load_actions_module().list_drives_and_folders())
            self.set_state(HudState.IDLE, msg)
        except Exception as exc:
            self.set_state(HudState.ERROR, f"Error: {exc}")

    def _dim_subtitle(self) -> None:
        if self._state == HudState.IDLE and self._pending_plan is None:
            self.status_banner.setStyleSheet("color: rgba(148,163,184,120); background: transparent;")

    def _rebuild_bg_cache(self) -> None:
        w, h = max(1, self.width()), max(1, self.height())
        accent_hex = self._active_hex()
        key = (w, h, accent_hex)
        if self._bg_cache_key == key and self._bg_cache is not None:
            return
        pm = QPixmap(w, h)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        accent = QColor(accent_hex)
        p.fillRect(0, 0, w, h, QColor(2, 6, 12, 238))
        vig = QRadialGradient(w / 2.0, h / 2.0, max(w, h) * 0.65)
        vig.setColorAt(0.0, _with_alpha(accent, 22))
        vig.setColorAt(0.55, QColor(0, 0, 0, 0))
        vig.setColorAt(1.0, QColor(0, 0, 0, 128))
        p.fillRect(0, 0, w, h, vig)
        p.end()
        self._bg_cache = pm
        self._bg_cache_key = key

    def paintEvent(self, _event: QPaintEvent) -> None:
        self._rebuild_bg_cache()
        if self._bg_cache is not None:
            QPainter(self).drawPixmap(0, 0, self._bg_cache)

    def _track_previous_window(self) -> None:
        try:
            _load_actions_module().remember_last_window()
        except Exception:
            pass

    def _poll_telemetry(self) -> None:
        try:
            self.cpu_bar.set_value(psutil.cpu_percent(interval=None))
            self.ram_bar.set_value(psutil.virtual_memory().percent)
            drive = os.environ.get("SystemDrive", "C:") + "\\"
            self.disk_bar.set_value(psutil.disk_usage(drive).percent)
        except Exception:
            pass

    def set_theme(self, theme_key: str) -> None:
        resolved = resolve_theme_or_hex(theme_key)
        if resolved is None:
            return
        key, hex_color = resolved
        self._theme_key = key
        self._accent = QColor(hex_color)
        self.reactor.set_accent_color(hex_color)
        self.orb.set_accent_color(hex_color)
        self.orb_panel.set_accent_color(hex_color)
        self.info_panel.set_accent_color(hex_color)
        self.master_panel.set_accent_color(hex_color)
        self._bg_cache_key = None
        self._apply_styles()
        self.update()
        self.theme_changed.emit(hex_color)
        if self._memory is not None:
            self._memory.set_pref("theme", key)

    def set_spin_speed(self, value: str | float) -> None:
        raw = str(value).strip().lower()
        if raw in _SPIN_SPEED_PRESETS:
            mul = _SPIN_SPEED_PRESETS[raw]
        else:
            try:
                mul = float(raw)
            except (TypeError, ValueError):
                mul = 1.0
        mul = max(0.1, min(3.0, mul))
        self.reactor.set_spin_speed(mul)
        self.orb.set_spin_speed(mul)
        if self._memory is not None:
            self._memory.set_pref("spin_speed", f"{mul:.2f}")

    def set_core_shape(self, shape_name: str) -> str:
        canon_r = self.reactor.set_shape(shape_name)
        self.orb.set_shape(canon_r)
        if self._memory is not None:
            self._memory.set_pref("core_shape", canon_r)
        return canon_r

    def set_motion_paused(self, paused: bool) -> None:
        flag = bool(paused)
        self.reactor.set_motion_paused(flag)
        self.orb.set_motion_paused(flag)
        if self._memory is not None:
            self._memory.set_pref("motion_paused", flag)

    def set_admin_status(self, is_admin_flag: bool) -> None:
        self._is_admin = bool(is_admin_flag)
        self._update_status_mono()

    def set_online_status(self, online: bool) -> None:
        self._online = bool(online)
        self._update_status_mono()

    def _update_status_mono(self) -> None:
        if self._state == HudState.IDLE:
            lbl = "ONLINE" if self._online else "OFFLINE"
        else:
            lbl = self._state.value
        priv = " // ADMIN" if self._is_admin else ""
        self.status_mono.setText(f"JARVIS // {lbl}{priv}")
        if not self._online and self._state == HudState.IDLE:
            self.status_mono.setStyleSheet("color: #FFB020; letter-spacing: 2px; background: transparent;")
        else:
            ac = QColor(self._active_hex())
            self.status_mono.setStyleSheet(
                f"color: rgba({ac.red()},{ac.green()},{ac.blue()},235); letter-spacing: 2px; background: transparent;"
            )

    def set_orb_size(self, size_name: str) -> None:
        raw = str(size_name).strip().lower()
        px = _ORB_SIZE_PRESETS.get(raw, 180)
        self.orb.set_orb_size(px)
        self.orb_panel.reposition_near_orb(self.orb)
        if self._memory is not None and raw in _ORB_SIZE_PRESETS:
            self._memory.set_pref("orb_size", raw)

    def set_telemetry_visible(self, visible: bool) -> None:
        self._telemetry_visible = bool(visible)
        self.cpu_bar.setVisible(self._telemetry_visible)
        self.ram_bar.setVisible(self._telemetry_visible)
        self.disk_bar.setVisible(self._telemetry_visible)

    def apply_ui_command(self, command: str, value: str = "") -> None:
        """Execute a live UI morphing directive on the Qt main thread."""
        cmd = command.strip().lower()
        val = value.strip()
        if cmd in ("theme", "color"):
            self.set_theme(val)
        elif cmd == "shape":
            self.set_core_shape(val or "sphere")
        elif cmd in ("freeze", "stop_moving"):
            self.set_motion_paused(True)
        elif cmd in ("unfreeze", "start_moving"):
            self.set_motion_paused(False)
        elif cmd == "motion_paused":
            self.set_motion_paused(val.lower() in ("true", "1", "yes", "on"))
        elif cmd in ("fullscreen", "expand"):
            self.expand_and_focus()
        elif cmd in ("orb", "minimize"):
            if not self._orb_mode:
                self.toggle_orb_mode()
        elif cmd == "toggle_log":
            self.toggle_log_drawer()
        elif cmd == "show_log":
            if not self._log_open:
                self.toggle_log_drawer()
        elif cmd == "hide_log":
            if self._log_open:
                self.toggle_log_drawer()
        elif cmd == "toggle_telemetry":
            self.set_telemetry_visible(not self._telemetry_visible)
        elif cmd == "show_telemetry":
            self.set_telemetry_visible(True)
        elif cmd == "hide_telemetry":
            self.set_telemetry_visible(False)
        elif cmd == "toggle_wake":
            self.wake_toggle_requested.emit()
        elif cmd == "toggle_clap":
            self.clap_toggle_requested.emit()
        elif cmd == "auto_vision":
            want = val.lower() not in ("false", "0", "no", "off")
            if want != self._vision_enabled:
                self.vision_toggle_requested.emit()
        elif cmd == "toggle_vision":
            self.vision_toggle_requested.emit()
        elif cmd == "spin_speed":
            self.set_spin_speed(val or "normal")
        elif cmd == "orb_size":
            self.set_orb_size(val or "medium")
        elif cmd == "show_result":
            self.master_panel.setWindowOpacity(1.0)
            self.master_panel.show()
            self.master_panel.raise_()
            if self._orb_mode:
                self.orb_panel.show_last(self.orb)
        elif cmd == "hide_result":
            self.master_panel.hide()
            self.orb_panel.fade_out()
        elif cmd == "clear_results":
            self.master_panel.clear_all()
        elif cmd == "prev_result":
            self.master_panel.show_prev()
            self.master_panel.show()
            self.master_panel.raise_()
        elif cmd == "next_result":
            self.master_panel.show_next()
            self.master_panel.show()
            self.master_panel.raise_()
        elif cmd == "pin_result":
            self.orb_panel.set_pinned(val.lower() not in ("false", "0", "no", "off"))
        elif cmd == "unpin_result":
            self.orb_panel.set_pinned(False)

    def set_voice_muted(self, muted: bool) -> None:
        self._voice_muted = bool(muted)
        self._apply_styles()

    def set_wake_enabled(self, enabled: bool) -> None:
        self._wake_enabled = bool(enabled)
        self._apply_styles()

    def set_clap_enabled(self, enabled: bool) -> None:
        self._clap_enabled = bool(enabled)
        self._apply_styles()

    def set_vision_enabled(self, enabled: bool) -> None:
        self._vision_enabled = bool(enabled)
        self._apply_styles()

    def set_locked_mode(self, locked: bool) -> None:
        """Pause 60 FPS rendering while Windows is locked; resume & flush results on unlock."""
        self._session_locked = bool(locked)
        if self._session_locked:
            self.reactor.pause_animation()
        else:
            if not self._orb_mode:
                self.reactor.resume_animation()
            if self._pending_unlock_results:
                self._pending_unlock_results = False
                self.master_panel.setWindowOpacity(1.0)
                self.master_panel.show()
                self.master_panel.raise_()

    def prompt_yes_no(
        self,
        title: str,
        message: str,
        *,
        plan: Any | None = None,
        followup_prompt: str = "",
        speak: bool = False,
    ) -> None:
        """Display an interactive Yes/No permission or proactive question in BOTH HUD & Orb."""
        self._pending_plan = plan
        self._pending_followup_prompt = followup_prompt
        allow_always = can_always_allow(plan) if plan is not None else False
        self.always_btn.setVisible(allow_always)
        self._confirm_bar.setVisible(True)
        self.set_state(HudState.LISTENING, message)
        self.orb_panel.set_permission_buttons(True, show_always=allow_always)
        self.result_ready.emit(title, message, None)
        if speak:
            self.command_finished.emit(message, False)

    def pulse_orb_wake(self) -> None:
        """Flash the compact orb bright and pulse in LISTENING state on double-clap."""
        self.set_state(HudState.LISTENING, "Double-clap heard, Master. Listening…")
        if self._orb_mode:
            self.orb.set_state(HudState.EXECUTING)
            self.orb.raise_()
            QTimer.singleShot(240, lambda: self.orb.set_state(HudState.LISTENING) if self._state == HudState.LISTENING else None)

    def set_state(self, state: HudState, status_text: str | None = None) -> None:
        self._state = state
        self.reactor.set_state(state)
        self.orb.set_state(state)
        self._update_status_mono()
        if status_text is not None:
            self.status_banner.setText(status_text)
        self._bg_cache_key = None
        self._apply_styles()
        self.update()
        if state == HudState.IDLE:
            self._fade_subtitle_timer.start(4500)
        else:
            self._fade_subtitle_timer.stop()

    def begin_shutdown_sequence(self, message: str = "Powering down, Master. Until next time.") -> None:
        self._reset_timer.stop()
        self._fade_subtitle_timer.stop()
        self._key_flash_timer.stop()
        self._telemetry_timer.stop()
        self._last_win_timer.stop()
        self.input_box.setEnabled(False)
        self.orb_panel.fade_out()
        self.orb.set_state(HudState.SHUTTING_DOWN)
        self.set_state(HudState.SHUTTING_DOWN, message)

    def flash_key(self, label: str, duration_ms: int = 1500) -> None:
        self.key_badge.setText(label)
        self.key_badge.setVisible(True)
        self._key_flash_timer.start(duration_ms)

    def show_warning(self, message: str) -> None:
        self._reset_timer.stop()
        self.set_state(HudState.ERROR, message)

    def toggle_orb_mode(self) -> None:
        self._orb_mode = not self._orb_mode
        if self._orb_mode:
            self.reactor.pause_animation()
            self.hide()
            self.orb.show()
            self.orb.raise_()
        else:
            self.orb_panel.fade_out()
            self.orb.hide()
            self.reactor.resume_animation()
            self.showFullScreen()
            self.raise_()
            self.activateWindow()
            self.input_box.setFocus()

    def expand_and_focus(self) -> None:
        if self._orb_mode:
            self.toggle_orb_mode()
        else:
            self.showFullScreen()
            self.raise_()
            self.activateWindow()
            self.input_box.setFocus()

    def toggle_log_drawer(self) -> None:
        self._log_open = not self._log_open
        if self._log_open:
            self.refresh_feed()
            self._update_trace_text()
        self._log_drawer.setVisible(self._log_open)
        self._apply_styles()

    def _update_trace_text(self) -> None:
        if not self._last_thought and not self._last_follow_up:
            self.trace_label.setText("THOUGHT: Awaiting input.")
            return
        lines = []
        if self._last_thought:
            lines.append(f"THOUGHT: {self._last_thought}")
        if self._last_follow_up:
            lines.append(f"NEXT?: {self._last_follow_up}")
        self.trace_label.setText("\n".join(lines))

    def refresh_feed(self) -> None:
        self.feed_list.clear()
        if self._memory is None:
            return
        for row in self._memory.get_recent_history(limit=18):
            user_txt = str(row.get("user_input") or "").strip()
            res_txt = str(row.get("result") or "").strip()
            short_res = (res_txt[:66] + "…") if len(res_txt) > 66 else res_txt
            mode = "0-T" if "LOCAL 0-T" in str(row.get("intent_json") or "") else "AI"
            item = QListWidgetItem(f"[{mode}] {user_txt}\n  {short_res}")
            item.setData(Qt.ItemDataRole.UserRole, user_txt)
            self.feed_list.addItem(item)

    def _on_feed_clicked(self, item: QListWidgetItem) -> None:
        prompt = item.data(Qt.ItemDataRole.UserRole)
        if prompt:
            self.submit_prompt(str(prompt))

    def _on_submit(self) -> None:
        prompt = self.input_box.text().strip()
        if not prompt:
            return
        self.input_box.clear()
        self.submit_prompt(prompt)

    def always_allow_pending_action(self) -> None:
        if self._pending_plan is not None:
            key = permission_key_for_plan(self._pending_plan)
            if key:
                approve_for_session(key)
        self.confirm_pending_action()

    def confirm_pending_action(self) -> None:
        self._confirm_bar.setVisible(False)
        self.always_btn.setVisible(False)
        self.orb_panel.set_permission_buttons(False)
        if self._pending_plan is None and self._pending_followup_prompt:
            fp = self._pending_followup_prompt
            self._pending_followup_prompt = ""
            self.submit_prompt(fp)
            return
        if self._pending_plan is None:
            return
        plan, orig = self._pending_plan, self._pending_prompt
        self._pending_plan, self._pending_prompt, self._pending_followup_prompt = None, "", ""
        self._reset_timer.stop()
        self.set_state(HudState.EXECUTING, "Confirmed. Executing, Master.")
        worker = CommandWorker(
            prompt=orig, classify_fn=self._classify_fn or (lambda _p: plan),
            execute_fn=self._confirm_fn or self._execute_fn, memory=self._memory,
            pre_approved_plan=plan, parent=self,
        )
        worker.state_changed.connect(self._on_worker_state)
        worker.completed.connect(self._on_worker_completed)
        worker.failed.connect(self._on_worker_failed)
        worker.finished.connect(self._on_worker_finished)
        self._worker = worker
        worker.start()

    def _on_show_result(self, title: str, text: str, search_payload: object = None) -> None:
        """Unified UI-thread slot showing every reply in MasterResultPanel + sideways HUD."""
        body = str(text or "").strip()
        sp = search_payload if isinstance(search_payload, dict) else None
        if not body and sp is None:
            return
        if self._session_locked:
            # Store silently in MasterResultPanel while locked; display immediately upon unlock
            self.master_panel.push_result(title, body, search_payload=sp, show_now=False)
            self._pending_unlock_results = True
            return
        mx, my = self.master_panel.push_result(title, body, search_payload=sp, show_now=True)
        self.info_panel.show_info(title, body, search_payload=sp)
        if self._orb_mode:
            self.orb_panel.show_result(title, body, self.orb, search_payload=sp)
            print(f"[UI] MasterResultPanel at ({mx}, {my}) | mode=orb | len={len(body)} | history={len(self.master_panel._entries)}")
        else:
            print(f"[UI] MasterResultPanel at ({mx}, {my}) | mode=fullscreen | len={len(body)} | history={len(self.master_panel._entries)}")

    def cancel_pending_action(self) -> None:
        self._pending_plan, self._pending_prompt, self._pending_followup_prompt = None, "", ""
        self._confirm_bar.setVisible(False)
        self.always_btn.setVisible(False)
        self.orb_panel.set_permission_buttons(False)
        self.set_state(HudState.IDLE, "Cancelled, Master.")
        self.result_ready.emit("CANCELLED", "Cancelled, Master.", None)
        self.command_finished.emit("Cancelled, Master.", False)

    def submit_prompt(self, prompt: str) -> None:
        cleaned = prompt.strip()
        if not cleaned:
            return
        if self._pending_plan is not None or self._pending_followup_prompt:
            if is_always_allow_phrase(cleaned) and self._pending_plan is not None:
                self.always_allow_pending_action()
                return
            if is_confirm_phrase(cleaned):
                self.confirm_pending_action()
                return
            if is_cancel_phrase(cleaned):
                self.cancel_pending_action()
                return
            self._pending_plan, self._pending_prompt, self._pending_followup_prompt = None, "", ""
            self._confirm_bar.setVisible(False)
            self.always_btn.setVisible(False)
            self.orb_panel.set_permission_buttons(False)
        if self._worker is not None and self._worker.isRunning():
            self.status_banner.setText("Still completing the previous command, Master.")
            return
        if self._classify_fn is None:
            self.set_state(HudState.ERROR, "No brain handler connected.")
            return
        self._pending_prompt = cleaned
        self._last_brain_s = 0.0
        self._reset_timer.stop()
        self.set_state(HudState.THINKING, cleaned)
        worker = CommandWorker(
            prompt=cleaned, classify_fn=self._classify_fn,
            execute_fn=self._execute_fn, memory=self._memory, parent=self,
        )
        worker.state_changed.connect(self._on_worker_state)
        worker.early_ack.connect(self.early_speak_requested.emit)
        worker.completed.connect(self._on_worker_completed)
        worker.failed.connect(self._on_worker_failed)
        worker.finished.connect(self._on_worker_finished)
        self._worker = worker
        worker.start()

    def _on_worker_state(self, state_name: str) -> None:
        try:
            self.set_state(HudState(state_name))
        except ValueError:
            pass

    def _on_worker_completed(self, payload: object) -> None:
        data = payload if isinstance(payload, dict) else {"message": str(payload), "speak_text": str(payload)}
        intent_type = str(data.get("intent_type") or "command")
        message = str(data.get("message") or "")
        speak_text = str(data.get("speak_text") or message)
        key_badge = data.get("key_badge")
        read_verbatim = bool(data.get("read_verbatim", False))
        self._last_brain_s = float(data.get("brain_s", 0.0) or 0.0)
        early_acked = bool(data.get("early_acked", False))

        self._last_thought = str(data.get("thought") or "")
        self._last_follow_up = str(data.get("follow_up") or "")
        if self._log_open:
            self._update_trace_text()
            self.refresh_feed()

        if intent_type == "shutdown_jarvis":
            self.shutdown_requested.emit(speak_text)
            return
        if intent_type == "stop_speaking":
            self.stop_speaking_requested.emit()
            self.set_state(HudState.IDLE, "Standing by, Master.")
            return
        if key_badge and not self._orb_mode:
            self.flash_key(str(key_badge), duration_ms=1500)
        if intent_type == "confirmation_needed":
            plan_obj = data.get("plan")
            self.prompt_yes_no("PERMISSION REQUIRED", message, plan=plan_obj, speak=False)
            self.command_finished.emit(speak_text, False)
            return

        # Smart auto-elevation prompt when any action hits Windows Admin / Access Denied
        msg_low = message.lower()
        if (
            not self._is_admin
            and ("administrator rights required" in msg_low or "admin privileges required" in msg_low or "access is denied" in msg_low)
        ):
            elev_plan = build_elevation_plan(message)
            self.prompt_yes_no("ADMIN PERMISSION", elev_plan.reply, plan=elev_plan, speak=True)
            return

        is_error = message.lstrip().lower().startswith("error:")
        target = HudState.ERROR if is_error else (HudState.IDLE if intent_type in ("question", "clarification") else HudState.EXECUTING)
        display_msg = (message[:360] + "…") if len(message) > 360 else message
        self.set_state(target, display_msg)

        # Route EVERY reply path (0-T local, math, UI/shape, files, web search, vision, offline, Gemini)
        plan_obj = data.get("plan")
        plan_intent = str(getattr(plan_obj, "intent", "") or "")
        route_mode = str(data.get("route_mode") or "")
        search_payload = data.get("search_payload")
        analysis_title = str(data.get("analysis_title") or "").strip()
        if message.strip() or isinstance(search_payload, dict):
            title_map = {
                "calculate": "CALCULATION",
                "find_files": "FILES FOUND",
                "read_file": "FILE CONTENTS",
                "analyze_screen": "SCREEN VISION",
                "summarize_last_search": "ANALYSIS",
                "search_web": "WEB SEARCH",
                "get_system_stats": "SYSTEM STATS",
                "read_clipboard": "CLIPBOARD",
                "list_drives_and_folders": "DRIVES & FOLDERS",
                "list_facts": "MEMORY",
                "update_ui": "UI CONTROL",
                "set_brightness": "DISPLAY",
                "adjust_brightness": "DISPLAY",
                "toggle_network": "NETWORK",
                "power_action": "POWER CONTROL",
                "manage_window": "WINDOW CONTROL",
                "mouse_action": "MOUSE CONTROL",
                "take_screenshot": "SCREENSHOT",
                "list_heavy_apps": "MEMORY & RAM",
                "free_ram": "MEMORY & RAM",
                "admin_status": "PRIVILEGES",
                "winget_app": "WINGET",
                "manage_service": "SERVICES",
                "manage_startup_app": "STARTUP APPS",
                "network_diagnostics": "NETWORK DIAGNOSTICS",
                "scheduled_task": "SCHEDULED TASKS",
                "list_ui_elements": "UI ELEMENTS",
                "click_ui_element": "UI AUTOMATION",
                "generate_briefing": "BRIEFING // NOMINAL",
                "run_protocol": "PROTOCOL",
                "show_in_panel": "MASTER PANEL",
                "toolbox": "TOOLBOX",
                "run_macro": "ACTION CHAIN",
            }
            if is_error:
                card_title = "ALERT"
            elif analysis_title:
                card_title = analysis_title
            elif route_mode == "OFFLINE":
                card_title = "OFFLINE NOTICE"
            elif isinstance(search_payload, dict) and search_payload.get("type") == "web_search":
                card_title = "WEB SEARCH"
            else:
                card_title = title_map.get(plan_intent, "JARVIS")
            self.result_ready.emit(card_title, message, search_payload)

        if not early_acked or is_error:
            self.command_finished.emit(speak_text, read_verbatim)
        if target != HudState.IDLE:
            self._reset_timer.start(4500 if is_error else 2800)

    def _on_worker_failed(self, error_text: str) -> None:
        self.set_state(HudState.ERROR, f"Error: {error_text}")
        self.result_ready.emit("ALERT", f"Error: {error_text}", None)
        self.command_finished.emit(f"Error: {error_text}", False)
        self._reset_timer.start(5000)

    def _on_worker_finished(self) -> None:
        if self._worker is not None:
            self._worker.deleteLater()
            self._worker = None

    def closeEvent(self, event: Any) -> None:
        self.master_panel.hide()
        self.master_panel.close()
        self.orb_panel.hide()
        self.orb_panel.close()
        self.orb.hide()
        self.orb.close()
        self.reactor.pause_animation()
        self._telemetry_timer.stop()
        self._last_win_timer.stop()
        self._reset_timer.stop()
        self._fade_subtitle_timer.stop()
        self._key_flash_timer.stop()
        if self._worker is not None and self._worker.isRunning():
            self._worker.wait(1500)
        super().closeEvent(event)
