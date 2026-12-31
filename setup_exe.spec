# -*- mode: python ; coding: utf-8 -*-
# JarvisCore v14.3 — Standalone Admin GUI Setup Installer (`JarvisCore_Setup.exe`)
# Bundles `JarvisCore_payload.zip` inside a single `--onefile --uac-admin --noconsole` EXE.

block_cipher = None

a = Analysis(
    ["installer_app.py"],
    pathex=["."],
    binaries=[],
    datas=[
        ("JarvisCore_payload.zip", "."),
    ],
    hiddenimports=[
        "PySide6.QtCore",
        "PySide6.QtGui",
        "PySide6.QtWidgets",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "matplotlib", "scipy", "pandas", "numpy", "PIL", "google"],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.zipfiles,
    a.datas,
    [],
    name="JarvisCore_Setup",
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
