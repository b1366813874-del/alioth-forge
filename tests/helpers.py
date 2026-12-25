"""Shared synthetic binary fixture builders for alioth-forge tests."""

from __future__ import annotations

import bz2
import hashlib
import io
import lzma
import struct
import zipfile
from pathlib import Path

from alioth_forge.bootimg import BOOT_MAGIC
from alioth_forge.payload import (
    HEADER_STRUCT,
    OP_REPLACE,
    OP_REPLACE_BZ,
    OP_REPLACE_XZ,
    OP_ZERO,
    PAYLOAD_MAGIC,
    PAYLOAD_VERSION_V2,
)


def pack_os_version(major: int, minor: int, patch: int, year: int, month: int) -> int:
    os_ver = (major << 14) | (minor << 7) | patch
    patch_lvl = ((year - 2000) << 4) | month
    return (os_ver << 11) | patch_lvl


def make_boot_image(
    *,
    header_version: int = 3,
    kernel_size: int = 1024,
    ramdisk_size: int = 512,
    page_size: int = 4096,
    os_version_raw: int | None = None,
    total_size: int | None = None,
    magic: bytes = BOOT_MAGIC,
) -> bytes:
    """Build a synthetic Android boot image header (v0-v4) padded to a valid size."""
    if os_version_raw is None:
        os_version_raw = pack_os_version(13, 0, 0, 2025, 11)
    effective_size = (
        max(total_size, 64)
        if total_size is not None
        else max(8192, page_size + kernel_size + ramdisk_size)
    )
    buf = bytearray(effective_size)
    buf[: len(magic)] = magic
    struct.pack_into("<I", buf, 40, header_version)
    if header_version <= 2:
        struct.pack_into("<I", buf, 8, kernel_size)
        struct.pack_into("<I", buf, 16, ramdisk_size)
        struct.pack_into("<I", buf, 36, page_size)
        struct.pack_into("<I", buf, 44, os_version_raw)
    else:
        struct.pack_into("<I", buf, 8, kernel_size)
        struct.pack_into("<I", buf, 12, ramdisk_size)
        struct.pack_into("<I", buf, 16, os_version_raw)
    return bytes(buf)


def make_adb_info_stdout(
    *,
    model: str = "M2012K11AC",
    device: str = "alioth",
    product: str = "alioth",
    android_version: str = "13",
    api_level: str = "33",
    security_patch: str = "2025-11-01",
    build_incremental: str = "OS1.0.2.0.TKHCNXM",
    hyperos_ver: str = "OS1.0.2.0.TKHCNXM",
    miui_ver: str = "V14",
    abi: str = "arm64-v8a",
    slot_raw: str = "_a",
    flash_locked: str = "0",
    vb_state: str = "orange",
    kernel: str = "4.19.157-perf",
    magisk_path: str = "",
    su_path: str = "",
) -> str:
    """Build batched key=value stdout matching DeviceManager.get_adb_info()."""
    pairs = [
        ("model", model),
        ("device", device),
        ("product", product),
        ("android_version", android_version),
        ("api_level", api_level),
        ("security_patch", security_patch),
        ("build_incremental", build_incremental),
        ("hyperos_ver", hyperos_ver),
        ("miui_ver", miui_ver),
        ("abi", abi),
        ("slot_raw", slot_raw),
        ("flash_locked", flash_locked),
        ("vb_state", vb_state),
        ("kernel", kernel),
        ("magisk_path", magisk_path),
        ("su_path", su_path),
    ]
    return "\n".join(f"{k}={v}" for k, v in pairs) + "\n"


def _encode_varint(val: int) -> bytes:
    out = bytearray()
    while True:
        byte = val & 0x7F
        val >>= 7
        if val:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            return bytes(out)


def _field_varint(num: int, val: int) -> bytes:
    return _encode_varint((num << 3) | 0) + _encode_varint(val)


def _field_bytes(num: int, data: bytes) -> bytes:
    return _encode_varint((num << 3) | 2) + _encode_varint(len(data)) + data


def _encode_extent(start_block: int, num_blocks: int) -> bytes:
    return _field_varint(1, start_block) + _field_varint(2, num_blocks)


def _encode_op(
    op_type: int,
    data_offset: int,
    data_length: int,
    start_block: int,
    num_blocks: int,
    data_sha256: bytes | None = None,
) -> bytes:
    buf = _field_varint(1, op_type)
    if op_type != OP_ZERO:
        buf += _field_varint(2, data_offset)
        buf += _field_varint(3, data_length)
    buf += _field_bytes(6, _encode_extent(start_block, num_blocks))
    if data_sha256 is not None:
        buf += _field_bytes(7, data_sha256)
    return buf


def build_synthetic_payload(
    partitions: dict[str, tuple[bytes, str]],
    *,
    block_size: int = 4096,
    override_hash: dict[str, bytes] | None = None,
    override_op_type: dict[str, int] | None = None,
    metadata_sig: bytes = b"SIG!",
) -> bytes:
    """Create a valid CrAU v2 payload.bin containing partitions.

    partitions maps name -> (image_bytes, mode) where mode is one of:
    'replace', 'bz2', 'xz', 'mixed', 'zero'.
    """
    data_blob = bytearray()
    manifest_parts = bytearray()

    for name, (image_bytes, mode) in partitions.items():
        # Pad to block boundary for encoding
        padded = image_bytes
        rem = len(padded) % block_size
        if rem:
            padded += b"\x00" * (block_size - rem)
        total_blocks = len(padded) // block_size

        ops_buf = bytearray()
        if override_op_type and name in override_op_type:
            raw_chunk = padded
            offset = len(data_blob)
            data_blob.extend(raw_chunk)
            ops_buf += _field_bytes(
                8,
                _encode_op(
                    override_op_type[name],
                    offset,
                    len(raw_chunk),
                    0,
                    total_blocks,
                    hashlib.sha256(raw_chunk).digest(),
                ),
            )
        elif mode == "zero":
            ops_buf += _field_bytes(8, _encode_op(OP_ZERO, 0, 0, 0, total_blocks))
        elif mode == "mixed" and total_blocks >= 4:
            chunks = [
                (0, OP_REPLACE, padded[:block_size]),
                (1, OP_REPLACE_BZ, bz2.compress(padded[block_size : 2 * block_size])),
                (2, OP_REPLACE_XZ, lzma.compress(padded[2 * block_size : 3 * block_size])),
                (3, OP_ZERO, b""),
            ]
            if total_blocks > 4:
                tail = padded[4 * block_size :]
                chunks.append((4, OP_REPLACE, tail))
            for start_blk, op_type, payload_bytes in chunks:
                if op_type == OP_ZERO:
                    ops_buf += _field_bytes(8, _encode_op(OP_ZERO, 0, 0, start_blk, 1))
                else:
                    nblk = total_blocks - 4 if start_blk == 4 else 1
                    offset = len(data_blob)
                    data_blob.extend(payload_bytes)
                    ops_buf += _field_bytes(
                        8,
                        _encode_op(
                            op_type,
                            offset,
                            len(payload_bytes),
                            start_blk,
                            nblk,
                            hashlib.sha256(payload_bytes).digest(),
                        ),
                    )
        else:
            if mode == "bz2":
                op_type, encoded = OP_REPLACE_BZ, bz2.compress(padded)
            elif mode == "xz":
                op_type, encoded = OP_REPLACE_XZ, lzma.compress(padded)
            else:
                op_type, encoded = OP_REPLACE, padded
            offset = len(data_blob)
            data_blob.extend(encoded)
            ops_buf += _field_bytes(
                8,
                _encode_op(
                    op_type,
                    offset,
                    len(encoded),
                    0,
                    total_blocks,
                    hashlib.sha256(encoded).digest(),
                ),
            )

        part_hash = (
            override_hash[name]
            if override_hash and name in override_hash
            else hashlib.sha256(image_bytes).digest()
        )
        new_info = _field_varint(1, len(image_bytes)) + _field_bytes(2, part_hash)
        part_msg = (
            _field_bytes(1, name.encode("utf-8"))
            + _field_bytes(7, new_info)
            + ops_buf
        )
        manifest_parts += _field_bytes(13, part_msg)

    manifest = _field_varint(3, block_size) + manifest_parts
    header = HEADER_STRUCT.pack(PAYLOAD_MAGIC, PAYLOAD_VERSION_V2, len(manifest), len(metadata_sig))
    return header + manifest + metadata_sig + bytes(data_blob)


def build_zip_with_payload(
    zip_path: Path,
    payload_bytes: bytes,
    *,
    compress_type: int = zipfile.ZIP_STORED,
) -> Path:
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("META-INF/com/android/metadata", "ota-type=AB\n")
        info = zipfile.ZipInfo("payload.bin")
        info.compress_type = compress_type
        zf.writestr(info, payload_bytes)
    return zip_path


def build_synthetic_magisk_apk(
    apk_path: Path,
    *,
    modern_v31: bool = True,
    include_subdir_asset: bool = False,
) -> Path:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("assets/boot_patch.sh", b"#!/system/bin/sh\necho patched\n")
        zf.writestr("assets/util_functions.sh", b"# util\n")
        if include_subdir_asset:
            zf.writestr("assets/chromeos/futility", b"\x7fELFfutility")
        zf.writestr("lib/arm64-v8a/libmagiskboot.so", b"\x7fELFboot")
        zf.writestr("lib/arm64-v8a/libmagiskinit.so", b"\x7fELFinit")
        zf.writestr("lib/arm64-v8a/libbusybox.so", b"\x7fELFbb")
        if modern_v31:
            zf.writestr("lib/arm64-v8a/libmagisk.so", b"\x7fELFmagisk")
            zf.writestr("lib/arm64-v8a/libinit-ld.so", b"\x7fELFinitld")
        else:
            zf.writestr("lib/arm64-v8a/libmagisk64.so", b"\x7fELFmagisk64")
            zf.writestr("lib/armeabi-v7a/libmagisk.so", b"\x7fELFmagisk32")
    apk_path.write_bytes(buf.getvalue())
    return apk_path
