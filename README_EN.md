<div align="center">

<img src="assets/banner.png" alt="Alioth Forge Banner" width="100%" />

# Alioth Forge · 玉衡铸造

**Automated Magisk root & `boot.img` toolkit for Redmi K40 / POCO F3 / Mi 11X (`alioth` / `aliothin`)**

[简体中文](README.md) | **English**

[![Release](https://img.shields.io/github/v/release/b1366813874-del/alioth-forge?style=flat-square&color=0ea5e9&label=Release)](https://github.com/b1366813874-del/alioth-forge/releases/latest)
[![Downloads](https://img.shields.io/github/downloads/b1366813874-del/alioth-forge/total?style=flat-square&color=22c55e&label=Downloads)](https://github.com/b1366813874-del/alioth-forge/releases)
[![Windows EXE](https://img.shields.io/github/actions/workflow/status/b1366813874-del/alioth-forge/release.yml?style=flat-square&label=Windows%20EXE)](https://github.com/b1366813874-del/alioth-forge/actions/workflows/release.yml)
![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3b82f6?style=flat-square)
![Zero Runtime Deps](https://img.shields.io/badge/Dependencies-Zero-10b981?style=flat-square)
![Devices](https://img.shields.io/badge/Device-Redmi%20K40%20%2F%20POCO%20F3%20%2F%20Mi%2011X-ef4444?style=flat-square)
[![License: MIT](https://img.shields.io/badge/License-MIT-f59e0b?style=flat-square)](LICENSE)

[**⬇ Download Windows Standalone `alioth-forge.exe`**](https://github.com/b1366813874-del/alioth-forge/releases/latest) · [Quick Start](#quick-start) · [Commands](#command-reference) · [FAQ](#faq--troubleshooting)

</div>

---

**Alioth Forge** is a zero-dependency Python 3.10+ CLI and interactive wizard (also packaged as an out-of-the-box single-file **Windows `alioth-forge.exe`** with bundled official Google Platform-Tools) that automates rooting an unlocked-bootloader **POCO F3 (`alioth`)**, **Redmi K40 (`alioth`)**, or **Xiaomi Mi 11X (`aliothin`)** via official Magisk boot-image patching (`boot_patch.sh` over non-root ADB shell) and guarded Fastboot A/B slot flashing.

> **Note:** Interactive prompts and console messages are currently in Simplified Chinese (UTF-8). All CLI commands, flags, and error codes are standard ASCII and straightforward to use.

## Why Alioth Forge vs. Manual Rooting?

| Area | Manual Rooting | Alioth Forge |
| --- | --- | --- |
| **Environment setup** | Manually install Python, `adb`, `fastboot`, and configure `PATH` | **Single-file `alioth-forge.exe` bundles official `adb` / `fastboot`**, or run zero-dependency Python source |
| **`boot.img` extraction** | Extract multi-GB Fastboot archives or hunt for third-party `payload-dumper` tools | **Feed `.tgz`, `.zip`, `payload.bin`, or `boot.img` directly** with streaming lookup and SHA-256 verification |
| **Anti-brick guards** | Easy to hit `fastbootd`, flash the wrong slot, or mismatch ROM builds | **Codename lock (`alioth`/`aliothin`), automatic `fastbootd` -> bootloader recovery, OS/security-patch mismatch prompt, and `--test-boot`** |
| **Recovery backup** | Forget to back up stock `boot.img` and end up re-flashing the full ROM | **Automatic stock `boot.img` backup with SHA-256 `manifest.json` and one-command `restore --backup latest`** |

---

## Key Highlights & Safety Guards

- **Zero third-party runtime dependencies**: pure Python 3.10+ standard library; standalone Windows EXE bundles `adb.exe`, `fastboot.exe`, `AdbWinApi.dll`, and `AdbWinUsbApi.dll`.
- **Built-in multi-format `boot.img` extractor**:
  - Raw `boot.img` (validates `ANDROID!` magic and Header v0–v4, including v3 used on `alioth`).
  - Official Xiaomi Fastboot `.tgz` / `.tar.gz` / `.tar.xz` archives via streaming scan.
  - Recovery / custom ROM `.zip` packages (direct `boot.img` or A/B `payload.bin`).
  - Pure-Python `CrAU v2` `payload.bin` extractor with zero-copy offset reads for `ZIP_STORED` and SHA-256 verification.
- **Automated non-root Magisk patching**: extracts `boot_patch.sh`, `util_functions.sh`, and `magiskboot` directly from the official Magisk APK (**v25–v27** and **v28–v31+**), patches inside `/data/local/tmp` via `adb shell`, and cleans up temporary files automatically. Includes `--method app` as an interactive fallback.
- **Layered safety guards**:
  - Strict codename verification (`alioth` / `aliothin` only, unless `--force-device` is passed).
  - Dual-stage Bootloader unlock checks (ADB + Fastboot) and automatic `fastbootd` interception (reboots back to `bootloader`).
  - Serial-pinned `wait_for_fastboot` to prevent cross-device accidents when multiple phones are connected.
  - Android version and security patch comparison between `boot.img` and the connected device.
  - Safe `--test-boot` (`fastboot boot`, non-persistent) and explicit A/B slot flashing (`active` / `a` / `b` / `both`).
  - Automatic SHA-256 verified stock `boot.img` backup & one-command `restore`.
- **Simulation mode (`--dry-run`)**: preview every step without modifying the device.

---

## Prerequisites & Warnings

> **Read before flashing:**
> 1. **Unlocked Bootloader required**: this toolkit follows the official unlocked-Bootloader + Magisk patching flow and cannot bypass a locked Bootloader. Unlock via Xiaomi's official **Mi Unlock** tool first (unlocking wipes user data).
> 2. **Match your exact ROM version**: MIUI / HyperOS minor updates can ship different kernels or ramdisks. Using a mismatched `boot.img` may cause bootloops or broken Wi-Fi/touch.
> 3. **Back up important data** and keep battery level ≥ 50%.
> 4. **Never relock the Bootloader while rooted** — doing so will cause a bootloop or hard brick.
> 5. **OTA updates**: extract and re-patch `boot.img` from the new full ROM, or use Magisk's "Install to Inactive Slot (After OTA)".
> 6. **Windows Fastboot drivers**: if Fastboot cannot detect your device, install the Xiaomi or Google USB Bootloader driver in Device Manager (or via MiFlash).

---

## 7-Step Root Pipeline

```mermaid
flowchart TD
    A["1. Pre-flight check (doctor)"] --> B["2. Extract & back up stock boot.img (SHA-256)"]
    B --> C["3. Fetch/verify Magisk APK & install manager"]
    C --> D["4. Patch boot.img (boot_patch.sh / app)"]
    D --> E["5. Reboot to bootloader Fastboot & re-verify guards"]
    E --> F{"6. Boot mode"}
    F -- "--test-boot" --> G["Temporary boot test (fastboot boot)"]
    F -- "Default flash" --> H["Flash target slot (boot_a / boot_b / both)"]
    G --> I["7. Wait for boot & verify su access"]
    H --> I
```

---

## Quick Start

### Option 1: Windows Single-File `alioth-forge.exe` (Recommended)

1. Download **`alioth-forge.exe`** and **`SHA256SUMS.txt`** from [GitHub Releases](https://github.com/b1366813874-del/alioth-forge/releases/latest).
2. Official Google Platform-Tools runtime files (`adb.exe`, `fastboot.exe`, `AdbWinApi.dll`, `AdbWinUsbApi.dll`) are bundled inside — **no Python installation required**.
3. Double-click `alioth-forge.exe` to launch the interactive wizard (pauses before closing on exit/error so the window never flash-closes), or run subcommands in PowerShell / CMD:
   ```powershell
   .\alioth-forge.exe --version
   .\alioth-forge.exe doctor
   .\alioth-forge.exe root miui_ALIOTH_OS1.0.tgz --test-boot
   ```
4. *(Optional)* Verify integrity via SHA-256:
   ```powershell
   Get-FileHash .\alioth-forge.exe -Algorithm SHA256
   Get-Content .\SHA256SUMS.txt
   ```

> **Windows Defender / SmartScreen notice:**
> Because this open-source PyInstaller single-file build is not signed with a commercial code-signing certificate, Defender or SmartScreen may trigger a false positive. Verify the file came from the official Releases page and matches `SHA256SUMS.txt`, then click *More info → Run anyway* (or add an exclusion). You can also run from source below.

### Option 2: Run from Source (Windows / Linux / macOS)

```bash
git clone https://github.com/b1366813874-del/alioth-forge.git
cd alioth-forge
pip install -e .

# Download official Google Platform-Tools (adb / fastboot)
alioth-forge tools --download

# Or launch the interactive wizard directly (run.bat on Windows / ./run.sh on Linux & macOS)
./run.sh
```

---

## Command Reference

### Global Flags

| Flag | Description |
| --- | --- |
| `-s, --serial <ID>` | Target a specific device serial when multiple devices are connected |
| `--tools-dir <DIR>` | Use a custom `platform-tools` directory |
| `--dry-run` | Print planned commands without touching the device |
| `-y, --yes` | Auto-confirm interactive prompts |
| `--force-device` | Bypass the `alioth` / `aliothin` codename safety guard (use with care) |
| `-v, --verbose` | Print every underlying subprocess command |
| `--version` | Show version |

### Subcommands

```bash
# 1. Check tools, USB connection, codename, active slot, and unlock state
alioth-forge doctor

# 2. Extract and verify boot.img from .tgz / .zip / payload.bin
alioth-forge extract miui_ALIOTH_OS1.0.tgz -o boot.img

# 3. Patch boot.img without flashing
alioth-forge patch miui_ALIOTH_OS1.0.tgz -o magisk_patched.img
alioth-forge patch boot.img --magisk-apk Magisk-v31.1.apk -o magisk_patched.img
alioth-forge patch boot.img --method app -o magisk_patched.img

# 4. Automated Root (recommended: test temporarily first with --test-boot)
alioth-forge root miui_ALIOTH_OS1.0.tgz --test-boot
alioth-forge root miui_ALIOTH_OS1.0.tgz
alioth-forge root boot.img --slot active --magisk-version v31.1

# 5. Flash or temp-boot an already patched image
alioth-forge flash magisk_patched.img --test-boot
alioth-forge flash magisk_patched.img --slot a

# 6. Restore stock boot.img (verifies backup SHA-256)
alioth-forge restore --backup latest
alioth-forge restore --image stock_boot.img --slot active

# 7. Inspect or download platform-tools and list cached APKs / backups
alioth-forge tools
alioth-forge tools --download
```

---

## FAQ & Troubleshooting

- **`unauthorized` in ADB**: unlock your phone screen and approve the USB debugging prompt (*Always allow from this computer*).
- **Fastboot waits indefinitely on Windows**: check Device Manager for an unknown Android Bootloader device, install Google / Xiaomi USB drivers, and plug into a rear motherboard USB port.
- **Bootloop / stuck on boot animation**: hold `Power + Volume Down` to enter Fastboot mode and run:
  ```bash
  alioth-forge restore --backup latest
  ```
- **Incremental OTA rejected**: extracting `boot.img` requires a **full ROM** (`.zip` or Fastboot `.tgz`), not a small incremental delta OTA.
- **Cache & backup location**: `~/.alioth-forge/` (`%USERPROFILE%\.alioth-forge\` on Windows), overridable via `ALIOTH_FORGE_HOME`.

---

## Development & License

```bash
pip install -e ".[dev]"
ruff check src tests scripts
mypy src
pytest -v
```

- Automated Windows single-file `.exe` builds run via [`.github/workflows/release.yml`](.github/workflows/release.yml) on `v*` tag pushes or manual `workflow_dispatch`.
- **Disclaimer**: for educational and device-ownership research on legitimately unlocked devices only. Modifying boot partitions carries inherent risk; you assume full responsibility for your device.
- Licensed under the [MIT License](LICENSE).
