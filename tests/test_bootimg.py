"""Tests for Android boot image header parsing and validation."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest
from helpers import make_boot_image, pack_os_version

from alioth_forge.bootimg import inspect_boot_image, parse_os_version
from alioth_forge.exceptions import BootImageError


def test_parse_os_version_valid_and_zero() -> None:
    assert parse_os_version(0) == ("unknown", "unknown")
    raw = pack_os_version(14, 1, 2, 2026, 3)
    assert parse_os_version(raw) == ("14.1.2", "2026-03")


def test_inspect_boot_image_v3(tmp_path: Path) -> None:
    raw = make_boot_image(
        header_version=3,
        kernel_size=111111,
        ramdisk_size=22222,
        os_version_raw=pack_os_version(13, 0, 0, 2025, 10),
        total_size=4096 + 111111 + 22222 + 100,
    )
    img = tmp_path / "boot.img"
    img.write_bytes(raw)

    info = inspect_boot_image(img, check_size=False)
    assert info.header_version == 3
    assert info.kernel_size == 111111
    assert info.ramdisk_size == 22222
    assert info.page_size == 4096
    assert info.os_version_str == "13.0.0"
    assert info.os_patch_level == "2025-10"
    assert info.sha256 == hashlib.sha256(raw).hexdigest()


def test_inspect_boot_image_v2(tmp_path: Path) -> None:
    raw = make_boot_image(
        header_version=2,
        kernel_size=3333,
        ramdisk_size=4444,
        page_size=2048,
        os_version_raw=pack_os_version(11, 0, 0, 2021, 5),
        total_size=2048 + 3333 + 4444 + 64,
    )
    img = tmp_path / "boot_v2.img"
    img.write_bytes(raw)

    info = inspect_boot_image(img, check_size=False)
    assert info.header_version == 2
    assert info.kernel_size == 3333
    assert info.ramdisk_size == 4444
    assert info.page_size == 2048
    assert info.os_version_str == "11.0.0"
    assert info.os_patch_level == "2021-05"


def test_inspect_boot_image_rejects_bad_magic(tmp_path: Path) -> None:
    img = tmp_path / "bad.img"
    img.write_bytes(make_boot_image(magic=b"NOTBOOT!", total_size=8192))
    with pytest.raises(BootImageError, match="魔数"):
        inspect_boot_image(img, check_size=False)


def test_inspect_boot_image_rejects_truncated(tmp_path: Path) -> None:
    img = tmp_path / "tiny.img"
    img.write_bytes(b"ANDROID!" + b"\x00" * 10)
    with pytest.raises(BootImageError, match="过小"):
        inspect_boot_image(img, check_size=False)


def test_inspect_boot_image_rejects_declared_size_truncation(tmp_path: Path) -> None:
    img = tmp_path / "truncated_payload.img"
    img.write_bytes(
        make_boot_image(header_version=3, kernel_size=10000, ramdisk_size=5000, total_size=8192)
    )
    with pytest.raises(BootImageError, match="截断"):
        inspect_boot_image(img, check_size=False)


def test_inspect_boot_image_rejects_zero_page_size(tmp_path: Path) -> None:
    img = tmp_path / "zero_page.img"
    img.write_bytes(
        make_boot_image(
            header_version=2, page_size=0, kernel_size=100, ramdisk_size=50, total_size=4096
        )
    )
    with pytest.raises(BootImageError, match="page_size"):
        inspect_boot_image(img, check_size=False)


def test_inspect_boot_image_rejects_size_out_of_range(tmp_path: Path) -> None:
    img = tmp_path / "small.img"
    img.write_bytes(make_boot_image(total_size=8192))
    with pytest.raises(BootImageError, match="大小异常"):
        inspect_boot_image(img, check_size=True)


def test_inspect_boot_image_rejects_unsupported_header_version(tmp_path: Path) -> None:
    img = tmp_path / "v9.img"
    img.write_bytes(make_boot_image(header_version=9, total_size=8192))
    with pytest.raises(BootImageError, match="不支持的 boot 镜像 header 版本"):
        inspect_boot_image(img, check_size=False)
