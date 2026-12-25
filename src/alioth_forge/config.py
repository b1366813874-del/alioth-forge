"""Device constants, directory layout, and official download URLs."""

from __future__ import annotations

import os
import platform
from pathlib import Path

# Redmi K40 / POCO F3 share codename "alioth"; Xiaomi Mi 11X uses "aliothin".
PRIMARY_CODENAME = "alioth"
COMPATIBLE_CODENAMES: tuple[str, ...] = ("alioth", "aliothin")
CODENAME_LABELS: dict[str, str] = {
    "alioth": "Redmi K40 / POCO F3",
    "aliothin": "Xiaomi Mi 11X",
}

BOOT_PARTITION_NAME = "boot"
MIN_BOOT_IMG_BYTES = 1 * 1024 * 1024  # 1 MiB
MAX_BOOT_IMG_BYTES = 256 * 1024 * 1024  # 256 MiB (K40 boot partition is 192 MiB)

REMOTE_WORK_DIR = "/data/local/tmp/alioth_forge"
DEVICE_DOWNLOAD_DIR = "/sdcard/Download"
MAGISK_PACKAGE_NAME = "com.topjohnwu.magisk"

PLATFORM_TOOLS_URLS: dict[str, str] = {
    "windows": "https://dl.google.com/android/repository/platform-tools-latest-windows.zip",
    "linux": "https://dl.google.com/android/repository/platform-tools-latest-linux.zip",
    "darwin": "https://dl.google.com/android/repository/platform-tools-latest-darwin.zip",
}

MAGISK_RELEASES_LATEST_API = "https://api.github.com/repos/topjohnwu/Magisk/releases/latest"
MAGISK_RELEASES_TAG_API = "https://api.github.com/repos/topjohnwu/Magisk/releases/tags/{tag}"


def get_app_home() -> Path:
    """Return the persistent data directory (overridable via ALIOTH_FORGE_HOME)."""
    override = os.environ.get("ALIOTH_FORGE_HOME")
    if override:
        return Path(override).expanduser().resolve()
    return Path.home() / ".alioth-forge"


def get_tools_dir() -> Path:
    """Return the managed directory for downloaded platform-tools."""
    return get_app_home() / "platform-tools"


def get_cache_dir() -> Path:
    """Return the cache directory for downloaded Magisk APKs."""
    return get_app_home() / "cache"


def get_backup_dir() -> Path:
    """Return the directory for stock/patched boot image backups."""
    return get_app_home() / "backups"


def get_platform_key() -> str:
    """Normalize current OS name to a Google platform-tools URL key."""
    system = platform.system().lower()
    if system.startswith("win"):
        return "windows"
    if system == "darwin":
        return "darwin"
    return "linux"


# Module-level default snapshots (call get_* helpers when env override may change dynamically).
APP_HOME = get_app_home()
TOOLS_DIR = get_tools_dir()
CACHE_DIR = get_cache_dir()
BACKUP_DIR = get_backup_dir()
