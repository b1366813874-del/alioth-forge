"""Tests for zero-dependency Android OTA payload.bin (CrAU v2) parser."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

import pytest
from helpers import build_synthetic_payload, build_zip_with_payload, make_boot_image

from alioth_forge.exceptions import PayloadError
from alioth_forge.payload import (
    HEADER_STRUCT,
    PAYLOAD_MAGIC,
    extract_partition_from_stream,
    extract_partition_from_zip,
    list_partitions,
)


def _sample_boot_bytes() -> bytes:
    # 4 blocks + partial tail -> exercises REPLACE, REPLACE_BZ, REPLACE_XZ, ZERO, and truncate.
    block0 = make_boot_image(header_version=3, total_size=4096)
    block1 = b"B" * 4096
    block2 = b"X" * 4096
    block3 = b"\x00" * 4096
    tail = b"T" * 1024
    return block0 + block1 + block2 + block3 + tail


def test_list_and_extract_mixed_operations(tmp_path: Path) -> None:
    boot_data = _sample_boot_bytes()
    vendor_data = b"V" * 4096
    payload_bytes = build_synthetic_payload(
        {"boot": (boot_data, "mixed"), "vendor_boot": (vendor_data, "bz2")}
    )

    assert list_partitions(io.BytesIO(payload_bytes)) == ["boot", "vendor_boot"]

    out_boot = tmp_path / "boot.img"
    extract_partition_from_stream(io.BytesIO(payload_bytes), "boot", out_boot)
    assert out_boot.read_bytes() == boot_data

    out_vendor = tmp_path / "vendor_boot.img"
    extract_partition_from_stream(io.BytesIO(payload_bytes), "vendor_boot", out_vendor)
    assert out_vendor.read_bytes() == vendor_data


@pytest.mark.parametrize("compress_type", [zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED])
def test_extract_partition_from_zip_both_modes(tmp_path: Path, compress_type: int) -> None:
    boot_data = _sample_boot_bytes()
    payload_bytes = build_synthetic_payload({"boot": (boot_data, "xz")})
    zip_path = build_zip_with_payload(
        tmp_path / "ota.zip", payload_bytes, compress_type=compress_type
    )

    out_boot = tmp_path / "extracted_boot.img"
    extract_partition_from_zip(zip_path, "boot", out_boot)
    assert out_boot.read_bytes() == boot_data


def test_extract_missing_partition_error(tmp_path: Path) -> None:
    payload_bytes = build_synthetic_payload({"vendor_boot": (b"V" * 4096, "replace")})
    with pytest.raises(PayloadError, match="未找到分区 'boot'"):
        extract_partition_from_stream(io.BytesIO(payload_bytes), "boot", tmp_path / "boot.img")


def test_bad_magic_and_version(tmp_path: Path) -> None:
    bad_magic = HEADER_STRUCT.pack(b"NOPE", 2, 0, 0)
    with pytest.raises(PayloadError, match="魔数"):
        list_partitions(io.BytesIO(bad_magic))

    bad_ver = HEADER_STRUCT.pack(PAYLOAD_MAGIC, 99, 0, 0)
    with pytest.raises(PayloadError, match="格式版本"):
        list_partitions(io.BytesIO(bad_ver))


def test_sha256_mismatch_detected(tmp_path: Path) -> None:
    boot_data = _sample_boot_bytes()
    payload_bytes = build_synthetic_payload(
        {"boot": (boot_data, "replace")},
        override_hash={"boot": b"\xff" * 32},
    )
    with pytest.raises(PayloadError, match="SHA-256"):
        extract_partition_from_stream(io.BytesIO(payload_bytes), "boot", tmp_path / "boot.img")


def test_incremental_op_rejected(tmp_path: Path) -> None:
    boot_data = _sample_boot_bytes()
    payload_bytes = build_synthetic_payload(
        {"boot": (boot_data, "replace")},
        override_op_type={"boot": 4},  # SOURCE_COPY
    )
    with pytest.raises(PayloadError, match="不支持的 payload 操作") as exc_info:
        extract_partition_from_stream(io.BytesIO(payload_bytes), "boot", tmp_path / "boot.img")
    assert exc_info.value.hint and "增量 OTA" in exc_info.value.hint
