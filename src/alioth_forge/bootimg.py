"""Android boot image header inspection and SHA-256 verification."""

from __future__ import annotations

import hashlib
import struct
from dataclasses import dataclass
from pathlib import Path

from alioth_forge.config import MAX_BOOT_IMG_BYTES, MIN_BOOT_IMG_BYTES
from alioth_forge.exceptions import BootImageError

BOOT_MAGIC = b"ANDROID!"
SUPPORTED_HEADER_VERSIONS = (0, 1, 2, 3, 4)


@dataclass(slots=True)
class BootImageInfo:
    """Parsed metadata from an Android boot image header."""

    path: Path
    size: int
    sha256: str
    header_version: int
    kernel_size: int
    ramdisk_size: int
    page_size: int
    os_version_str: str
    os_patch_level: str


def sha256_file(path: Path, chunk_size: int = 1024 * 1024) -> str:
    """Compute the lowercase hex SHA-256 digest of a file using streaming reads."""
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(chunk_size)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def parse_os_version(raw: int) -> tuple[str, str]:
    """Decode AOSP packed os_version integer into (android_version, patch_level)."""
    if raw == 0:
        return ("unknown", "unknown")
    os_version = raw >> 11
    patch_level = raw & 0x7FF

    major = (os_version >> 14) & 0x7F
    minor = (os_version >> 7) & 0x7F
    patch = os_version & 0x7F
    version_str = f"{major}.{minor}.{patch}" if major or minor or patch else "unknown"

    year = 2000 + ((patch_level >> 4) & 0x7F)
    month = patch_level & 0x0F
    if 1 <= month <= 12:
        patch_str = f"{year:04d}-{month:02d}"
    else:
        patch_str = "unknown"
    return (version_str, patch_str)


def inspect_boot_image(path: Path, *, check_size: bool = True) -> BootImageInfo:
    """Validate an Android boot image and return parsed header information.

    Supports both legacy headers (v0/v1/v2) and modern GKI-style headers (v3/v4,
    used by Redmi K40 / alioth).
    """
    if not path.is_file():
        raise BootImageError(f"boot 镜像文件不存在: {path}")

    size = path.stat().st_size
    if size < 64:
        raise BootImageError(
            f"boot 镜像文件过小 ({size} 字节)，不是有效的 Android boot 镜像: {path}"
        )

    if check_size and not (MIN_BOOT_IMG_BYTES <= size <= MAX_BOOT_IMG_BYTES):
        size_mb = size / (1024 * 1024)
        raise BootImageError(
            f"boot 镜像大小异常 ({size_mb:.2f} MiB)，超出合理范围 "
            f"({MIN_BOOT_IMG_BYTES // (1024 * 1024)}–{MAX_BOOT_IMG_BYTES // (1024 * 1024)} MiB)。",
            hint="请确认传入的是 boot.img 而非 super.img、vendor_boot.img 或损坏文件。",
        )

    with open(path, "rb") as fh:
        header = fh.read(64)

    if header[:8] != BOOT_MAGIC:
        raise BootImageError(
            f"无效的 Android boot 镜像魔数 (期望 ANDROID!): {path}",
            hint="请确认该文件是官方 ROM 中的 boot.img（未经压缩或损坏）。",
        )

    (header_version,) = struct.unpack_from("<I", header, 40)
    if header_version not in SUPPORTED_HEADER_VERSIONS:
        raise BootImageError(
            f"不支持的 boot 镜像 header 版本: v{header_version}",
            hint="目前仅支持 Android boot header v0–v4。",
        )

    if header_version <= 2:
        (kernel_size,) = struct.unpack_from("<I", header, 8)
        (ramdisk_size,) = struct.unpack_from("<I", header, 16)
        (page_size,) = struct.unpack_from("<I", header, 36)
        (os_version_raw,) = struct.unpack_from("<I", header, 44)
    else:
        # Boot header v3 / v4 layout (kernel_size @8, ramdisk_size @12, os_version @16).
        (kernel_size,) = struct.unpack_from("<I", header, 8)
        (ramdisk_size,) = struct.unpack_from("<I", header, 12)
        (os_version_raw,) = struct.unpack_from("<I", header, 16)
        page_size = 4096

    if page_size == 0:
        raise BootImageError(
            f"boot 镜像 page_size 无效 (0): {path}",
            hint="请确认该文件是未损坏的官方 boot.img。",
        )

    min_declared_size = page_size + kernel_size + ramdisk_size
    if size < min_declared_size:
        raise BootImageError(
            f"boot 镜像疑似被截断: 文件大小 ({size:,} 字节) 小于 "
            f"header+kernel+ramdisk 声明总大小 ({min_declared_size:,} 字节)。",
            hint="请重新提取或重新下载完整的官方 boot.img。",
        )

    os_version_str, os_patch_level = parse_os_version(os_version_raw)
    digest = sha256_file(path)

    return BootImageInfo(
        path=path,
        size=size,
        sha256=digest,
        header_version=header_version,
        kernel_size=kernel_size,
        ramdisk_size=ramdisk_size,
        page_size=page_size,
        os_version_str=os_version_str,
        os_patch_level=os_patch_level,
    )
