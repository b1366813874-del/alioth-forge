"""Tests for unified boot.img extraction across raw img, tgz, zip, and payload.bin."""

from __future__ import annotations

import io
import tarfile
import zipfile
from pathlib import Path

import pytest
from helpers import build_synthetic_payload, build_zip_with_payload, make_boot_image

from alioth_forge.exceptions import BootImageError
from alioth_forge.extractor import extract_boot_image


def test_extract_from_raw_img(tmp_path: Path) -> None:
    boot_bytes = make_boot_image(header_version=3, total_size=8192)
    src = tmp_path / "stock.img"
    src.write_bytes(boot_bytes)
    out = tmp_path / "out.img"

    res = extract_boot_image(src, out, check_size=False)
    assert res.source_kind == "raw-img"
    assert out.read_bytes() == boot_bytes
    assert res.boot_info.header_version == 3


def test_extract_from_fastboot_tgz(tmp_path: Path) -> None:
    boot_bytes = make_boot_image(header_version=3, total_size=8192)
    tgz = tmp_path / "alioth_images_OS1.0.tgz"
    with tarfile.open(tgz, "w:gz") as tf:
        vendor_data = b"not-boot"
        v_info = tarfile.TarInfo("alioth_images_OS1.0/images/vendor_boot.img")
        v_info.size = len(vendor_data)
        tf.addfile(v_info, io.BytesIO(vendor_data))

        b_info = tarfile.TarInfo("alioth_images_OS1.0/images/boot.img")
        b_info.size = len(boot_bytes)
        tf.addfile(b_info, io.BytesIO(boot_bytes))

    out = tmp_path / "extracted.img"
    res = extract_boot_image(tgz, out, check_size=False)
    assert res.source_kind == "fastboot-tgz"
    assert out.read_bytes() == boot_bytes


def test_extract_from_zip_direct_boot(tmp_path: Path) -> None:
    boot_bytes = make_boot_image(header_version=3, total_size=8192)
    zpath = tmp_path / "rom.zip"
    with zipfile.ZipFile(zpath, "w") as zf:
        zf.writestr("vendor_boot.img", b"ignore-me")
        zf.writestr("images/boot.img", boot_bytes)

    out = tmp_path / "extracted.img"
    res = extract_boot_image(zpath, out, check_size=False)
    assert res.source_kind == "zip-boot-img"
    assert out.read_bytes() == boot_bytes


def test_extract_from_zip_with_payload(tmp_path: Path) -> None:
    boot_bytes = make_boot_image(header_version=3, total_size=8192)
    payload_bytes = build_synthetic_payload({"boot": (boot_bytes, "replace")})
    zpath = build_zip_with_payload(
        tmp_path / "ota.zip", payload_bytes, compress_type=zipfile.ZIP_STORED
    )

    out = tmp_path / "extracted.img"
    res = extract_boot_image(zpath, out, check_size=False)
    assert res.source_kind == "zip-payload"
    assert out.read_bytes() == boot_bytes


def test_extract_from_standalone_payload(tmp_path: Path) -> None:
    boot_bytes = make_boot_image(header_version=3, total_size=8192)
    payload_path = tmp_path / "payload.bin"
    payload_path.write_bytes(build_synthetic_payload({"boot": (boot_bytes, "bz2")}))

    out = tmp_path / "extracted.img"
    res = extract_boot_image(payload_path, out, check_size=False)
    assert res.source_kind == "payload-bin"
    assert out.read_bytes() == boot_bytes


def test_extract_invalid_archive(tmp_path: Path) -> None:
    bad = tmp_path / "readme.txt"
    bad.write_text("hello", encoding="utf-8")
    with pytest.raises(BootImageError, match="无法识别"):
        extract_boot_image(bad, tmp_path / "out.img", check_size=False)
