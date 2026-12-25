"""Tests for Magisk APK unpacking and automated ADB boot_patch.sh execution."""

from __future__ import annotations

from pathlib import Path

import pytest
from helpers import build_synthetic_magisk_apk, make_boot_image

from alioth_forge.device import DeviceManager
from alioth_forge.exceptions import CommandExecutionError, MagiskError
from alioth_forge.magisk import PatchOptions, patch_boot_via_adb, unpack_magisk_apk
from alioth_forge.runner import CommandResult, CommandRunner


def test_unpack_magisk_apk_v31(tmp_path: Path) -> None:
    apk = build_synthetic_magisk_apk(tmp_path / "Magisk-v31.1.apk", modern_v31=True)
    staging = unpack_magisk_apk(apk, tmp_path / "stage_v31")
    for expected in (
        "boot_patch.sh",
        "util_functions.sh",
        "magiskboot",
        "magiskinit",
        "magisk",
        "init-ld",
    ):
        assert (staging / expected).is_file()
    # Verify LF preserved (no CRLF)
    assert b"\r\n" not in (staging / "boot_patch.sh").read_bytes()


def test_unpack_magisk_apk_v27(tmp_path: Path) -> None:
    apk = build_synthetic_magisk_apk(tmp_path / "Magisk-v27.0.apk", modern_v31=False)
    staging = unpack_magisk_apk(apk, tmp_path / "stage_v27")
    for expected in (
        "boot_patch.sh",
        "util_functions.sh",
        "magiskboot",
        "magiskinit",
        "magisk64",
        "magisk32",
    ):
        assert (staging / expected).is_file()


def test_unpack_magisk_apk_invalid(tmp_path: Path) -> None:
    bad = tmp_path / "bad.apk"
    bad.write_bytes(b"not a zip")
    with pytest.raises(MagiskError, match="无效或损坏"):
        unpack_magisk_apk(bad, tmp_path / "stage")


def test_patch_boot_via_adb_success_and_cleanup(tmp_path: Path) -> None:
    stock = tmp_path / "stock.img"
    stock.write_bytes(make_boot_image(header_version=3, kernel_size=100, total_size=4096))
    patched_payload = make_boot_image(header_version=3, kernel_size=200, total_size=4096)
    apk = build_synthetic_magisk_apk(tmp_path / "Magisk-v31.1.apk", modern_v31=True)
    output = tmp_path / "out_patched.img"
    recorded: list[list[str]] = []

    class FakeRunner(CommandRunner):
        def run(self, args, *, timeout=120, check=True, allow_in_dry_run=False):
            recorded.append(list(args))
            if "pull" in args:
                Path(args[-1]).write_bytes(patched_payload)
            return CommandResult(list(args), 0, "", "")

    mgr = DeviceManager(Path("adb"), Path("fastboot"), FakeRunner())
    opts = PatchOptions(keep_verity=True, keep_forceencrypt=True, preinit_device="metadata")
    patch_boot_via_adb(mgr, "SER1", stock, apk, output, options=opts, check_size=False)

    assert output.read_bytes() == patched_payload
    shell_cmds = [" ".join(c) for c in recorded if "shell" in c]
    assert any(
        "BOOTMODE=true KEEPVERITY=true KEEPFORCEENCRYPT=true PATCHVBMETAFLAG=false "
        "RECOVERYMODE=false PREINITDEVICE=metadata sh ./boot_patch.sh ./stock_boot.img" in cmd
        for cmd in shell_cmds
    )
    # Last shell command must clean up /data/local/tmp/alioth_forge
    assert "rm -rf /data/local/tmp/alioth_forge" in shell_cmds[-1]


def test_patch_boot_via_adb_cleans_up_on_error(tmp_path: Path) -> None:
    stock = tmp_path / "stock.img"
    stock.write_bytes(make_boot_image(header_version=3, total_size=4096))
    apk = build_synthetic_magisk_apk(tmp_path / "Magisk-v31.1.apk", modern_v31=True)
    recorded: list[list[str]] = []

    class FailingRunner(CommandRunner):
        def run(self, args, *, timeout=120, check=True, allow_in_dry_run=False):
            recorded.append(list(args))
            if "boot_patch.sh" in " ".join(args):
                raise CommandExecutionError("patch failed", returncode=1)
            return CommandResult(list(args), 0, "", "")

    mgr = DeviceManager(Path("adb"), Path("fastboot"), FailingRunner())
    with pytest.raises(CommandExecutionError, match="patch failed"):
        patch_boot_via_adb(mgr, "SER1", stock, apk, tmp_path / "out.img", check_size=False)

    assert any("rm -rf /data/local/tmp/alioth_forge" in " ".join(c) for c in recorded[-1:])
