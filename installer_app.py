"""JarvisCore v14.3 — Standalone Admin GUI Setup Installer (`JarvisCore_Setup.exe`).

Compiled with PyInstaller `--onefile --uac-admin --noconsole` bundling
`JarvisCore_payload.zip` (the complete admin-elevated `dist/JarvisCore/` build).
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
import zipfile
from pathlib import Path

from PySide6.QtCore import QThread, Qt, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

APP_NAME = "JarvisCore"
APP_VERSION = "14.3.0"
DEFAULT_INSTALL_DIR = str(Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / APP_NAME)
GITHUB_REPO = "virajgipta821-prog/JarvisCore"
_CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def _get_payload_zip() -> Path:
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        cand = Path(meipass) / "JarvisCore_payload.zip"
        if cand.is_file():
            return cand
    return Path(__file__).resolve().parent / "JarvisCore_payload.zip"


def _create_shortcut(lnk_path: Path, target_exe: Path, work_dir: Path, desc: str) -> None:
    lnk_path.parent.mkdir(parents=True, exist_ok=True)
    ps = (
        "$ws = New-Object -ComObject WScript.Shell; "
        f"$s = $ws.CreateShortcut('{str(lnk_path).replace(chr(39), chr(39)*2)}'); "
        f"$s.TargetPath = '{str(target_exe).replace(chr(39), chr(39)*2)}'; "
        f"$s.WorkingDirectory = '{str(work_dir).replace(chr(39), chr(39)*2)}'; "
        f"$s.Description = '{desc.replace(chr(39), chr(39)*2)}'; "
        "$s.Save()"
    )
    subprocess.run(
        ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps],
        capture_output=True,
        timeout=15,
        creationflags=_CREATE_NO_WINDOW,
    )


def _write_uninstaller(install_dir: Path, desktop_lnk: Path, start_menu_lnk: Path) -> None:
    uninst = install_dir / "Uninstall_JarvisCore.bat"
    lines = [
        "@echo off",
        "net session >nul 2>&1",
        "if %errorlevel% neq 0 (",
        '    powershell -NoProfile -Command "Start-Process -FilePath \'%~f0\' -Verb RunAs"',
        "    exit /b 0",
        ")",
        "echo Uninstalling JarvisCore...",
        "taskkill /F /IM JarvisCore.exe >nul 2>&1",
        f'del /Q "{desktop_lnk}" >nul 2>&1',
        f'del /Q "{start_menu_lnk}" >nul 2>&1',
        f'cd /d "%TEMP%" && rmdir /S /Q "{install_dir}"',
        "echo JarvisCore removed.",
        "pause",
    ]
    uninst.write_text("\r\n".join(lines) + "\r\n", encoding="utf-8")


class _InstallWorker(QThread):
    progress = Signal(int, str)
    finished_ok = Signal(str)
    failed = Signal(str)

    def __init__(
        self,
        *,
        install_dir: Path,
        api_key: str,
        make_desktop: bool,
        make_start_menu: bool,
    ) -> None:
        super().__init__()
        self._install_dir = install_dir
        self._api_key = api_key.strip()
        self._make_desktop = make_desktop
        self._make_start_menu = make_start_menu

    def run(self) -> None:
        try:
            payload = _get_payload_zip()
            if not payload.is_file():
                self.failed.emit(f"Embedded payload not found:\n{payload}")
                return

            self.progress.emit(5, "Preparing installation directory...")
            # Terminate any running instance before overwriting files
            subprocess.run(
                ["taskkill", "/F", "/IM", "JarvisCore.exe"],
                capture_output=True,
                creationflags=_CREATE_NO_WINDOW,
            )
            self._install_dir.mkdir(parents=True, exist_ok=True)

            with zipfile.ZipFile(payload, "r") as zf:
                members = [m for m in zf.infolist() if not m.is_dir()]
                total = max(1, len(members))
                for idx, info in enumerate(members, 1):
                    target = self._install_dir / info.filename
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with zf.open(info, "r") as src, open(target, "wb") as dst:
                        shutil.copyfileobj(src, dst)
                    if idx % 20 == 0 or idx == total:
                        pct = 5 + int((idx / total) * 80)
                        self.progress.emit(pct, f"Extracting ({idx}/{total}): {Path(info.filename).name}")

            exe_path = self._install_dir / "JarvisCore.exe"
            if not exe_path.is_file():
                self.failed.emit("Installation finished but JarvisCore.exe was not found.")
                return

            # Write .env if user entered an API key (keep existing .env on upgrade!)
            env_path = self._install_dir / ".env"
            if self._api_key:
                self.progress.emit(88, "Saving GEMINI_API_KEY locally...")
                env_path.write_text(
                    f"GEMINI_API_KEY={self._api_key}\nGITHUB_REPO={GITHUB_REPO}\n",
                    encoding="utf-8",
                )
            elif not env_path.exists():
                env_path.write_text(f"GITHUB_REPO={GITHUB_REPO}\n", encoding="utf-8")

            # Shortcuts
            desktop_lnk = Path(os.environ.get("PUBLIC", r"C:\Users\Public")) / "Desktop" / "JarvisCore (Admin).lnk"
            if not desktop_lnk.parent.is_dir():
                desktop_lnk = Path.home() / "Desktop" / "JarvisCore (Admin).lnk"
            start_lnk = Path(os.environ.get("ProgramData", r"C:\ProgramData")) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "JarvisCore (Admin).lnk"

            if self._make_desktop:
                self.progress.emit(92, "Creating Desktop shortcut...")
                _create_shortcut(desktop_lnk, exe_path, self._install_dir, "JarvisCore AI Assistant (Administrator)")
            if self._make_start_menu:
                self.progress.emit(95, "Creating Start Menu shortcut...")
                _create_shortcut(start_lnk, exe_path, self._install_dir, "JarvisCore AI Assistant (Administrator)")

            self.progress.emit(98, "Creating uninstaller...")
            _write_uninstaller(self._install_dir, desktop_lnk, start_lnk)

            self.progress.emit(100, "Installation complete!")
            self.finished_ok.emit(str(exe_path))
        except PermissionError as exc:
            self.failed.emit(f"Administrator permissions required to write to:\n{self._install_dir}\n\n{exc}")
        except Exception as exc:
            self.failed.emit(f"Installation failed:\n{exc}")


class SetupWindow(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle(f"JarvisCore v{APP_VERSION} Setup (Admin)")
        self.setFixedSize(560, 420)
        self.setStyleSheet("background-color: #070B14; color: #E2E8F0;")
        self._worker: _InstallWorker | None = None
        self._installed_exe = ""

        root = QVBoxLayout(self)
        root.setContentsMargins(28, 22, 28, 22)
        root.setSpacing(12)

        title = QLabel(f"JARVISCORE // v{APP_VERSION} SETUP")
        title.setFont(QFont("Consolas", 14, QFont.Weight.Bold))
        title.setStyleSheet("color: #FFB800; letter-spacing: 2px;")
        root.addWidget(title)

        sub = QLabel(
            "Installs the standalone Administrator build of JarvisCore.\n"
            "Note: JarvisCore runs strictly with Windows Administrator privileges (UAC required)."
        )
        sub.setWordWrap(True)
        sub.setFont(QFont("Segoe UI", 9))
        sub.setStyleSheet("color: #94A3B8;")
        root.addWidget(sub)

        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.HLine)
        sep.setStyleSheet("color: rgba(255,184,0,65);")
        root.addWidget(sep)

        # Install path
        lbl_dir = QLabel("INSTALL LOCATION:")
        lbl_dir.setFont(QFont("Consolas", 8, QFont.Weight.Bold))
        lbl_dir.setStyleSheet("color: #CBD5E1; letter-spacing: 1px;")
        root.addWidget(lbl_dir)

        dir_row = QHBoxLayout()
        self._dir_edit = QLineEdit(DEFAULT_INSTALL_DIR)
        self._dir_edit.setStyleSheet(
            "background: #0F172A; border: 1px solid rgba(255,184,0,90); border-radius: 5px; padding: 7px 10px; color: #F8FAFC;"
        )
        browse_btn = QPushButton("Browse…")
        browse_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        browse_btn.setStyleSheet(
            "QPushButton { background: #1E293B; border: 1px solid rgba(255,184,0,90); border-radius: 5px; padding: 7px 14px; color: #FFB800; }"
            "QPushButton:hover { background: #334155; }"
        )
        browse_btn.clicked.connect(self._browse)
        dir_row.addWidget(self._dir_edit, 1)
        dir_row.addWidget(browse_btn)
        root.addLayout(dir_row)

        # Optional API key
        lbl_key = QLabel("GEMINI API KEY (OPTIONAL — saved locally in .env):")
        lbl_key.setFont(QFont("Consolas", 8, QFont.Weight.Bold))
        lbl_key.setStyleSheet("color: #CBD5E1; letter-spacing: 1px;")
        root.addWidget(lbl_key)

        self._key_edit = QLineEdit()
        self._key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self._key_edit.setPlaceholderText("Paste key from aistudio.google.com/apikey (or leave blank)")
        self._key_edit.setStyleSheet(
            "background: #0F172A; border: 1px solid rgba(148,163,184,90); border-radius: 5px; padding: 7px 10px; color: #F8FAFC;"
        )
        root.addWidget(self._key_edit)

        # Options
        chk_style = "QCheckBox { color: #CBD5E1; font-size: 9pt; } QCheckBox::indicator:checked { background: #FFB800; border: 1px solid #FFB800; }"
        self._chk_desktop = QCheckBox("Create Desktop shortcut (JarvisCore Admin)")
        self._chk_desktop.setChecked(True)
        self._chk_desktop.setStyleSheet(chk_style)
        self._chk_start = QCheckBox("Create Start Menu shortcut")
        self._chk_start.setChecked(True)
        self._chk_start.setStyleSheet(chk_style)
        self._chk_launch = QCheckBox("Launch JarvisCore (Admin) after installation")
        self._chk_launch.setChecked(True)
        self._chk_launch.setStyleSheet(chk_style)
        root.addWidget(self._chk_desktop)
        root.addWidget(self._chk_start)
        root.addWidget(self._chk_launch)

        self._status = QLabel("Ready to install.")
        self._status.setFont(QFont("Consolas", 8))
        self._status.setStyleSheet("color: #94A3B8;")
        root.addWidget(self._status)

        self._bar = QProgressBar()
        self._bar.setValue(0)
        self._bar.setTextVisible(False)
        self._bar.setFixedHeight(8)
        self._bar.setStyleSheet(
            "QProgressBar { background: #0F172A; border-radius: 4px; border: 1px solid rgba(255,184,0,60); }"
            "QProgressBar::chunk { background: #FFB800; border-radius: 3px; }"
        )
        root.addWidget(self._bar)

        root.addStretch(1)

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        self._install_btn = QPushButton("INSTALL JARVISCORE (ADMIN)")
        self._install_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._install_btn.setFont(QFont("Consolas", 9, QFont.Weight.Bold))
        self._install_btn.setStyleSheet(
            "QPushButton { background: #FFB800; color: #070B14; border: none; border-radius: 6px; padding: 10px 22px; letter-spacing: 1px; }"
            "QPushButton:hover { background: #FFCE44; }"
            "QPushButton:disabled { background: #334155; color: #94A3B8; }"
        )
        self._install_btn.clicked.connect(self._start_install)
        btn_row.addWidget(self._install_btn)
        root.addLayout(btn_row)

    def _browse(self) -> None:
        chosen = QFileDialog.getExistingDirectory(self, "Choose Install Folder", self._dir_edit.text())
        if chosen:
            p = Path(chosen)
            if p.name.lower() != APP_NAME.lower():
                p = p / APP_NAME
            self._dir_edit.setText(str(p))

    def _start_install(self) -> None:
        target_str = self._dir_edit.text().strip()
        if not target_str:
            QMessageBox.warning(self, "Missing Folder", "Please select an installation directory.")
            return
        self._install_btn.setEnabled(False)
        self._dir_edit.setEnabled(False)
        self._key_edit.setEnabled(False)

        self._worker = _InstallWorker(
            install_dir=Path(target_str),
            api_key=self._key_edit.text(),
            make_desktop=self._chk_desktop.isChecked(),
            make_start_menu=self._chk_start.isChecked(),
        )
        self._worker.progress.connect(lambda pct, msg: (self._bar.setValue(pct), self._status.setText(msg)))
        self._worker.finished_ok.connect(self._on_done)
        self._worker.failed.connect(self._on_failed)
        self._worker.start()

    def _on_done(self, exe_path: str) -> None:
        self._installed_exe = exe_path
        if self._chk_launch.isChecked():
            try:
                subprocess.Popen([exe_path], cwd=str(Path(exe_path).parent), shell=False)
            except Exception as exc:
                QMessageBox.warning(self, "Launch Warning", f"Installed successfully, but could not auto-launch:\n{exc}")
        QMessageBox.information(
            self,
            "Installation Complete",
            f"JarvisCore v{APP_VERSION} (Admin) installed successfully to:\n{Path(exe_path).parent}",
        )
        self.close()

    def _on_failed(self, err: str) -> None:
        self._status.setText("Installation failed.")
        self._install_btn.setEnabled(True)
        self._dir_edit.setEnabled(True)
        self._key_edit.setEnabled(True)
        QMessageBox.critical(self, "Install Error", err)


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("JarvisCore Setup")
    win = SetupWindow()
    win.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
