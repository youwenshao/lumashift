# LumaShift

Zero-bloat, science-backed adaptive Light/Twilight/Dark theme switcher for Windows 11.

Built with pure Python 3.12 standard library (`pythonw.exe -S` + `ctypes` Win32/COM/MediaFoundation/WMI/WinHTTP) — no third-party dependencies, no pip packages, no unsigned binaries, and compatible with Windows 11 Smart App Control.

## Key Features

- **5-Signal Fusion Engine**
  1. **Offline NOAA Solar Elevation:** Exact solar altitude math + kernel waitable timers (`SetWaitableTimerEx`) for upcoming solar boundaries.
  2. **Open-Meteo Overcast & Irradiance:** Lightweight daytime-only `winhttp.dll` fetch (`cloud_cover`, `shortwave_radiation`) to shift effective dusk earlier on overcast days (0 requests at night).
  3. **Smart Webcam APEX Photometry:** Samples low-res native Y-plane frames via Windows Media Foundation (`IMFSourceReader`), skips IR/depth cameras, masks out center face glare, subtracts estimated screen-glow spill, respects busy cameras (`CapabilityAccessManager\ConsentStore\webcam`) and privacy shutters, and disables itself below 50% battery or when Energy Saver is active.
  4. **Brightness-Key Proxy:** Event-driven `WmiMonitorBrightnessEvent` subscription (`ROOT\WMI`, 0% idle CPU); manual dimming/brightening nudges the fused score.
  5. **OLED Battery Guard:** Forces Dark mode on battery when Energy Saver is active or charge drops below the configured threshold (default `30%`).
- **3-Stage Schmitt-Trigger Hysteresis:** Smoothly transitions between **Light** (`System=1, Apps=1`), **Twilight** (`System=0, Apps=1` — dark taskbar with light apps), and **Dark** (`System=0, Apps=0`) without flapping.
- **Unobtrusive Transitions:** Defers live repaints during active input (`GetLastInputInfo`) or fullscreen/presentation mode, applies pending changes on lock/unlock, and honors manual theme overrides until the next solar phase.
- **Global Hotkey & Named Pipe IPC:** `Win+Alt+D` cycles `Light -> Twilight -> Dark -> Auto`.

## Quick Start

```powershell
# Run unit tests
python -S -m unittest discover -s tests -v

# Install to %LOCALAPPDATA%\LumaShift, add to user PATH, register autostart, and start daemon
python -S lumashift.py install

# Set your city (geocoded once via Open-Meteo and saved to config.toml)
lumashift set-location --city "Hong Kong"

# Optional: calibrate webcam lux constant in typical indoor lighting (~150 lux)
lumashift calibrate --lux 150
```

## CLI Commands

- `lumashift status` — Live 5-signal breakdown, fused score, active stage, and daemon memory
- `lumashift sample-lux` — One-shot webcam APEX photometry diagnostic
- `lumashift toggle` / `light` / `twilight` / `dark` / `auto` — Manual override or resume auto mode
- `lumashift start` / `stop` / `reload` — Manage background daemon
- `lumashift uninstall [--purge]` — Remove autostart and installed files (`--purge` also removes `config.toml`)

## License

Licensed under the [GNU Affero General Public License v3.0 (AGPL-3.0)](LICENSE).
