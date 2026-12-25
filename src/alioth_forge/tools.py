"""Locate, inspect, and download official Google Android Platform-Tools."""

from __future__ import annotations

import os
import shutil
import stat
import sys
import tempfile
import urllib.error
import urllib.request
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from alioth_forge.config import PLATFORM_TOOLS_URLS, get_platform_key, get_tools_dir
from alioth_forge.exceptions import AliothError, ToolNotFoundError
from alioth_forge.runner import CommandRunner


@dataclass(slots=True)
class ToolPaths:
    """Resolved paths to adb and fastboot executables."""

    adb: Path | None
    fastboot: Path | None

    @property
    def complete(self) -> bool:
        return self.adb is not None and self.fastboot is not None


def _exe_name(name: str) -> str:
    return f"{name}.exe" if os.name == "nt" else name


def _check_dir_for_tools(directory: Path) -> ToolPaths:
    adb = directory / _exe_name("adb")
    fastboot = directory / _exe_name("fastboot")
    return ToolPaths(
        adb=adb if adb.is_file() else None,
        fastboot=fastboot if fastboot.is_file() else None,
    )


def _get_bundled_tools_dir() -> Path | None:
    """Return PyInstaller bundled platform-tools directory when running frozen."""
    meipass = getattr(sys, "_MEIPASS", None)
    if not meipass:
        return None
    return Path(str(meipass)) / "platform-tools"


def find_platform_tools(custom_dir: Path | None = None) -> ToolPaths:
    """Search custom_dir, PyInstaller bundle, managed tools dir, and PATH for adb/fastboot."""
    adb: Path | None = None
    fastboot: Path | None = None

    search_dirs: list[Path] = []
    if custom_dir is not None:
        search_dirs.append(custom_dir)
        nested = custom_dir / "platform-tools"
        if nested.is_dir():
            search_dirs.append(nested)

    bundled = _get_bundled_tools_dir()
    if bundled is not None:
        search_dirs.append(bundled)

    managed = get_tools_dir()
    search_dirs.append(managed)
    if (managed / "platform-tools").is_dir():
        search_dirs.append(managed / "platform-tools")

    for directory in search_dirs:
        if not directory.is_dir():
            continue
        found = _check_dir_for_tools(directory)
        adb = adb or found.adb
        fastboot = fastboot or found.fastboot
        if adb and fastboot:
            return ToolPaths(adb=adb, fastboot=fastboot)

    if adb is None:
        which_adb = shutil.which("adb")
        if which_adb:
            adb = Path(which_adb).resolve()
    if fastboot is None:
        which_fb = shutil.which("fastboot")
        if which_fb:
            fastboot = Path(which_fb).resolve()

    return ToolPaths(adb=adb, fastboot=fastboot)


def _safe_extract_zip(zf: zipfile.ZipFile, target_dir: Path) -> None:
    """Extract a ZIP archive while blocking Zip Slip path traversal."""
    root = target_dir.resolve()
    for member in zf.infolist():
        member_path = (root / member.filename).resolve()
        if member_path != root and root not in member_path.parents:
            raise ToolNotFoundError(f"压缩包内存在不安全的路径: {member.filename}")
        if member.is_dir():
            member_path.mkdir(parents=True, exist_ok=True)
            continue
        member_path.parent.mkdir(parents=True, exist_ok=True)
        with zf.open(member, "r") as src, open(member_path, "wb") as dst:
            shutil.copyfileobj(src, dst)


def _ensure_executable(path: Path) -> None:
    """Ensure executable bits are set on POSIX systems."""
    if os.name == "nt" or not path.exists():
        return
    mode = path.stat().st_mode
    path.chmod(mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def download_platform_tools(
    dest_dir: Path | None = None,
    *,
    progress_cb: Callable[[int, int], None] | None = None,
) -> ToolPaths:
    """Download and extract official Google Platform-Tools into dest_dir."""
    platform_key = get_platform_key()
    url = PLATFORM_TOOLS_URLS[platform_key]
    target_parent = (dest_dir or get_tools_dir().parent).resolve()

    try:
        target_parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="alioth_pt_") as tmp:
            zip_path = Path(tmp) / f"platform-tools-{platform_key}.zip"
            req = urllib.request.Request(url, headers={"User-Agent": "alioth-forge/1.0"})
            with urllib.request.urlopen(req, timeout=120) as resp, open(zip_path, "wb") as out:
                total = int(resp.headers.get("Content-Length") or 0)
                downloaded = 0
                while True:
                    chunk = resp.read(256 * 1024)
                    if not chunk:
                        break
                    out.write(chunk)
                    downloaded += len(chunk)
                    if progress_cb is not None:
                        progress_cb(downloaded, total)

            with zipfile.ZipFile(zip_path, "r") as zf:
                _safe_extract_zip(zf, target_parent)
    except AliothError:
        raise
    except (urllib.error.URLError, OSError, zipfile.BadZipFile) as exc:
        raise AliothError(
            f"下载或解压 Google Platform-Tools 失败: {exc}",
            hint=(
                "请检查网络连接或代理配置 (HTTP_PROXY/HTTPS_PROXY)，"
                "也可手动下载解压后通过 --tools-dir 指定目录。"
            ),
        ) from exc

    extracted = target_parent / "platform-tools"
    if not extracted.is_dir():
        extracted = target_parent

    tools = _check_dir_for_tools(extracted)
    if tools.adb is not None:
        _ensure_executable(tools.adb)
    if tools.fastboot is not None:
        _ensure_executable(tools.fastboot)

    # Also ensure helper tools like mke2fs/etc. remain executable on POSIX.
    if os.name != "nt":
        for candidate in ("etc1tool", "hprof-conv", "make_f2fs", "mke2fs", "sqlite3"):
            item = extracted / candidate
            if item.is_file():
                _ensure_executable(item)

    if not tools.complete:
        raise ToolNotFoundError(
            "下载并解压 platform-tools 后仍未找到 adb 或 fastboot。",
            hint=f"请检查目录: {extracted}",
        )
    return tools


def get_tool_version(tool_path: Path, runner: CommandRunner) -> str:
    """Return the first line of `<tool> --version`, or 'unknown' on failure."""
    res = runner.run([str(tool_path), "--version"], check=False, allow_in_dry_run=True, timeout=10)
    if res.returncode != 0:
        return "unknown"
    text = (res.stdout or res.stderr).strip()
    return text.splitlines()[0] if text else "unknown"
