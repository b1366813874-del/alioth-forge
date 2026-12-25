"""Tests for platform-tools discovery, downloading, error wrapping, and version checks."""

from __future__ import annotations

import io
import os
import urllib.error
import zipfile
from pathlib import Path

import pytest

from alioth_forge.exceptions import AliothError, ToolNotFoundError
from alioth_forge.runner import CommandResult, CommandRunner
from alioth_forge.tools import download_platform_tools, find_platform_tools, get_tool_version


def _build_platform_tools_zip(
    *,
    include_tools: bool = True,
    unsafe_path: str | None = None,
) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        if unsafe_path is not None:
            zf.writestr(unsafe_path, b"evil")
        if include_tools:
            suffix = ".exe" if os.name == "nt" else ""
            zf.writestr(f"platform-tools/adb{suffix}", b"adb-bin")
            zf.writestr(f"platform-tools/fastboot{suffix}", b"fb-bin")
            zf.writestr("platform-tools/mke2fs", b"mk-bin")
    return buf.getvalue()


class _FakeResp(io.BytesIO):
    def __init__(self, data: bytes) -> None:
        super().__init__(data)
        self.headers = {"Content-Length": str(len(data))}

    def __enter__(self) -> _FakeResp:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()


def test_find_platform_tools_custom_dir_precedence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ALIOTH_FORGE_HOME", str(tmp_path / "home"))
    suffix = ".exe" if os.name == "nt" else ""
    custom = tmp_path / "custom" / "platform-tools"
    custom.mkdir(parents=True)
    for name in ("adb", "fastboot"):
        (custom / f"{name}{suffix}").write_bytes(b"bin")

    found = find_platform_tools(tmp_path / "custom")
    assert found.complete
    assert found.adb == custom / f"adb{suffix}"
    assert found.fastboot == custom / f"fastboot{suffix}"


def test_find_platform_tools_meipass_precedence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    suffix = ".exe" if os.name == "nt" else ""
    monkeypatch.setenv("ALIOTH_FORGE_HOME", str(tmp_path / "home"))
    monkeypatch.setattr("shutil.which", lambda _: None)

    # Create managed dir tools
    managed = tmp_path / "home" / "platform-tools"
    managed.mkdir(parents=True)
    for name in ("adb", "fastboot"):
        (managed / f"{name}{suffix}").write_bytes(b"managed")

    # Create PyInstaller _MEIPASS bundled tools
    meipass_root = tmp_path / "mei_bundle"
    bundled = meipass_root / "platform-tools"
    bundled.mkdir(parents=True)
    for name in ("adb", "fastboot"):
        (bundled / f"{name}{suffix}").write_bytes(b"bundled")

    # Create explicit --tools-dir tools
    custom = tmp_path / "explicit_tools"
    custom.mkdir(parents=True)
    for name in ("adb", "fastboot"):
        (custom / f"{name}{suffix}").write_bytes(b"custom")

    monkeypatch.setattr("sys._MEIPASS", str(meipass_root), raising=False)

    # _MEIPASS beats managed tools dir
    found_bundled = find_platform_tools()
    assert found_bundled.complete
    assert found_bundled.adb == bundled / f"adb{suffix}"
    assert found_bundled.fastboot == bundled / f"fastboot{suffix}"

    # Explicit custom_dir (--tools-dir) beats _MEIPASS
    found_custom = find_platform_tools(custom)
    assert found_custom.complete
    assert found_custom.adb == custom / f"adb{suffix}"
    assert found_custom.fastboot == custom / f"fastboot{suffix}"


def test_download_platform_tools_success_and_progress(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    zip_bytes = _build_platform_tools_zip()
    monkeypatch.setattr(
        "urllib.request.urlopen", lambda req, timeout=120: _FakeResp(zip_bytes)
    )
    events: list[tuple[int, int]] = []
    tools = download_platform_tools(
        tmp_path, progress_cb=lambda done, total: events.append((done, total))
    )
    assert tools.complete
    assert tools.adb is not None and tools.adb.is_file()
    assert tools.fastboot is not None and tools.fastboot.is_file()
    if os.name != "nt":
        assert os.access(tools.adb, os.X_OK)
        assert os.access(tools.fastboot, os.X_OK)
    assert events and events[-1][0] == len(zip_bytes)


def test_download_platform_tools_rejects_zip_slip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    zip_bytes = _build_platform_tools_zip(unsafe_path="../escape.txt")
    monkeypatch.setattr(
        "urllib.request.urlopen", lambda req, timeout=120: _FakeResp(zip_bytes)
    )
    with pytest.raises(ToolNotFoundError, match="不安全的路径"):
        download_platform_tools(tmp_path)


def test_download_platform_tools_wraps_network_and_zip_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _fail_url(req, timeout=120):
        raise urllib.error.URLError("connection reset")

    monkeypatch.setattr("urllib.request.urlopen", _fail_url)
    with pytest.raises(AliothError, match="下载或解压 Google Platform-Tools 失败"):
        download_platform_tools(tmp_path)

    monkeypatch.setattr(
        "urllib.request.urlopen", lambda req, timeout=120: _FakeResp(b"not-a-zip")
    )
    with pytest.raises(AliothError, match="下载或解压 Google Platform-Tools 失败"):
        download_platform_tools(tmp_path)


def test_download_platform_tools_missing_binaries_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    zip_bytes = _build_platform_tools_zip(include_tools=False)
    monkeypatch.setattr(
        "urllib.request.urlopen", lambda req, timeout=120: _FakeResp(zip_bytes)
    )
    with pytest.raises(ToolNotFoundError, match="未找到 adb 或 fastboot"):
        download_platform_tools(tmp_path)


def test_get_tool_version() -> None:
    class FakeRunner(CommandRunner):
        def __init__(self, rc: int, out: str) -> None:
            super().__init__()
            self.rc = rc
            self.out = out

        def run(self, args, *, timeout=120, check=True, allow_in_dry_run=False):
            return CommandResult(list(args), self.rc, self.out, "")

    assert get_tool_version(Path("adb"), FakeRunner(0, "Android Debug Bridge 1.0.41\nextra")) == (
        "Android Debug Bridge 1.0.41"
    )
    assert get_tool_version(Path("adb"), FakeRunner(1, "")) == "unknown"
