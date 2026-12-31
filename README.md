# JarvisCore v14.3

A lightweight, 60 FPS **J.A.R.V.I.S.-style Windows 10 desktop assistant** built with PySide6, Google Gemini (`gemini-3.5-flash-lite`), zero-disk in-memory `edge-tts`, and 129+ local tools — tuned for modest hardware (Intel Core i5-7500, Intel HD Graphics 630, 8 GB RAM).

## Highlights
- **Interactive 3D Holographic Core + Compact Orb (`F11`):** True 3D concentric rings, 7 morphing shapes (`sphere`, `cube`, `pyramid`, `diamond`, `hexagon`, `circle`, `star`), autonomous spinning with click-and-yank inertia, live speaking waveform bars, and Gold/Cyan/Crimson/custom-hex themes.
- **Dedicated Master Result Panel (`[RESULTS]`):** Always-on-top, draggable holographic window with 30-item history navigation (`<` / `>`), rich Markdown → HTML rendering, clickable web search thumbnails, and `COPY`/`CLEAR`/`CHROME` controls.
- **Zero-Disk In-Memory TTS (`edge-tts`):** Streams `en-GB-RyanNeural` straight into RAM (`io.BytesIO` → `pygame` or built-in Windows Media Foundation + `PlaySoundW`), pre-cached instant phrases (`tts_cache/`), `<20ms` cancellation, and automatic `pyttsx3` offline fallback.
- **Multi-Turn Working Memory:** 30-turn rolling RAM + SQLite memory with `[IMMEDIATE PREVIOUS TURN]` context injection and 0-token recall (*"what did I just say?"*, *"repeat that"*, *"what did we talk about?"*).
- **129+ Real Capabilities:** Full PC file access, `winget`, Windows Services, Startup Apps, Scheduled Tasks, UI Automation button clicking, fast network diagnostics, Screen Vision, proactive `ScreenWatcher`, `SystemGuardian` vitals monitor, Stark protocols, 63-tool offline `toolbox`, and timed/duration writing sessions.
- **Interactive Yes / No / Always Permissions:** Clean approval buttons in both Fullscreen HUD and Compact Orb mode, plus automatic official Windows UAC elevation prompt (`Run_JarvisCore_Admin.bat`).
- **Hands-Free Wake Word & Double-Clap:** Optional toggleable `"Hey Jarvis"` wake word and offline double-clap detector.
- **Lock-Screen Audio Mode:** Detects Windows Secure Desktop cleanly, pauses 60 FPS rendering to save resources, keeps voice/timers/media/notes/Q&A running, and flushes queued results on unlock.
- **Startup Auto-Update Checker:** Scans PyPI (core dependencies) and optional GitHub Releases (`GITHUB_REPO=owner/repo`) in the background on launch and reports updates inside the Master Result Panel.

## Quick Start (Windows Admin Installer — Recommended)
1. Download **`JarvisCore_Setup.exe`** from the [**Releases**](https://github.com/virajgipta821-prog/JarvisCore/releases) tab.
2. Run **`JarvisCore_Setup.exe`** (approve the official Windows UAC prompt — JarvisCore runs strictly in **Administrator mode**).
3. Choose install folder (`C:\Program Files\JarvisCore`), optionally paste your `GEMINI_API_KEY`, and click **Install**.

### Build From Source
```bash
python -m pip install -r requirements.txt
python main.py
```
To rebuild the Admin setup installer yourself, run **`Build_Setup_EXE.bat`** (outputs `dist_setup\JarvisCore_Setup.exe`). You can also run `python setup_wizard.py --check` anytime to verify your environment.

## Optional Modes
- **Administrator Mode (official Windows UAC prompt):** Double-click `Run_JarvisCore_Admin.bat`
- **Build Standalone Windows `.exe`:** Double-click `Build_JarvisCore_EXE.bat` → outputs `dist\JarvisCore\JarvisCore.exe`
- **GitHub Release Update Checks:** Set environment variable `GITHUB_REPO=your-username/JarvisCore` (or save `github_repo` in SQLite preferences)

## Safety
- Destructive commands (file deletes, `winget uninstall`, stopping services, PC `restart`/`shutdown`/`sign_out`, registry edits) always require explicit **Yes / No** confirmation.
- Protected Windows processes (`explorer.exe`, `svchost.exe`, `csrss.exe`, `lsass.exe`, `dwm.exe`) cannot be terminated.
- Windows Lock Screen authentication is never bypassed.
