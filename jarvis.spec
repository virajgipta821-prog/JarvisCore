# -*- mode: python ; coding: utf-8 -*-
# JarvisCore v11.0 PyInstaller spec (--onedir, --noconsole)
# Build via: Build_JarvisCore_EXE.bat  (or: pyinstaller --noconfirm --clean jarvis.spec)

import importlib.util

block_cipher = None

# Bundle os/actions.py as data because os/ intentionally has no __init__.py
# (so it never shadows Python's stdlib `os` module).
datas = [
    ("os/actions.py", "os"),
    ("os/toolbox.py", "os"),
]

# Collect optional packages cleanly only when installed in the build environment
_candidate_hidden = [
    "PySide6.QtCore",
    "PySide6.QtGui",
    "PySide6.QtWidgets",
    "core.paths",
    "core.net",
    "core.memory",
    "core.voice",
    "core.wake_word",
    "core.clap_detector",
    "core.screen_watcher",
    "core.guardian",
    "core.session",
    "core.scheduler",
    "core.updater",
    "core.brain",
    "ui.overlay",
    "numpy",
    "sounddevice",
    "edge_tts",
    "pygame",
    "psutil",
    "pydirectinput",
    "pygetwindow",
    "mss",
    "mss.windows",
    "PIL",
    "PIL.Image",
    "PIL.ImageGrab",
    "speech_recognition",
    "pyaudio",
    "pyttsx3",
    "pyttsx3.drivers",
    "pyttsx3.drivers.sapi5",
    "pythoncom",
    "win32api",
    "win32com",
    "win32com.client",
    "pycaw",
    "pycaw.pycaw",
    "comtypes",
    "keyboard",
    "pyperclip",
    "google.genai",
    "google.genai.types",
    "pydantic",
    "sqlite3",
]

hiddenimports = [m for m in _candidate_hidden if importlib.util.find_spec(m.split(".")[0]) is not None]

a = Analysis(
    ["main.py"],
    pathex=["."],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "matplotlib", "scipy", "pandas"],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="JarvisCore",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    uac_admin=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="JarvisCore",
)
