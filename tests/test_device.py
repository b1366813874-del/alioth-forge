"""Tests for ADB/Fastboot parsing, alioth device guard, and slot flashing."""

from __future__ import annotations

from pathlib import Path

import pytest

from alioth_forge.device import (
    DeviceManager,
    normalize_slot,
    parse_adb_devices,
    parse_fastboot_devices,
    parse_fastboot_var,
    verify_alioth_codename,
    verify_bootloader_unlocked,
)
from alioth_forge.exceptions import (
    BootloaderLockedError,
    DeviceGuardError,
    DeviceUnauthorizedError,
    MultipleDevicesError,
)
from alioth_forge.runner import CommandResult, CommandRunner


def test_parse_adb_devices_states() -> None:
    output = (
        "List of devices attached\n"
        "abc123\tdevice usb:1-1 product:alioth model:M2012K11AC\n"
        "def456\tunauthorized\n"
        "ghi789\trecovery\n"
    )
    devs = parse_adb_devices(output)
    assert [(d.serial, d.mode) for d in devs] == [
        ("abc123", "adb"),
        ("def456", "unauthorized"),
        ("ghi789", "recovery"),
    ]


def test_parse_fastboot_devices_and_vars() -> None:
    fb_list = "abc123\tfastboot\n< waiting for any device >\n"
    devs = parse_fastboot_devices(fb_list)
    assert len(devs) == 1
    assert devs[0].serial == "abc123"
    assert devs[0].mode == "fastboot"

    stderr_out = (
        "(bootloader) product: alioth\n"
        "unlocked: yes\n"
        "(bootloader) current-slot: _b\n"
        "has-slot:boot: yes\n"
        "Finished. Total time: 0.002s\n"
    )
    assert parse_fastboot_var(stderr_out, "product") == "alioth"
    assert parse_fastboot_var(stderr_out, "unlocked") == "yes"
    assert normalize_slot(parse_fastboot_var(stderr_out, "current-slot")) == "b"
    assert parse_fastboot_var(stderr_out, "has-slot:boot") == "yes"


def test_verify_alioth_codename_guard() -> None:
    assert verify_alioth_codename("alioth") is True
    assert verify_alioth_codename("ALIOTH") is True
    assert verify_alioth_codename("aliothin") is False

    with pytest.raises(DeviceGuardError, match="munch"):
        verify_alioth_codename("munch")

    with pytest.raises(DeviceGuardError, match="marble"):
        verify_alioth_codename("marble")

    # Explicit override allowed
    assert verify_alioth_codename("munch", force=True) is False


def test_verify_bootloader_unlocked() -> None:
    verify_bootloader_unlocked(True)
    verify_bootloader_unlocked(None)
    with pytest.raises(BootloaderLockedError, match="锁定"):
        verify_bootloader_unlocked(False, context="fastboot")


def test_detect_device_multiple_and_unauthorized() -> None:
    class FakeRunner(CommandRunner):
        def __init__(self, adb_out: str, fb_out: str = "") -> None:
            super().__init__()
            self.adb_out = adb_out
            self.fb_out = fb_out

        def run(self, args, *, timeout=120, check=True, allow_in_dry_run=False):
            if "adb" in args[0]:
                return CommandResult(list(args), 0, self.adb_out, "")
            return CommandResult(list(args), 0, "", self.fb_out)

    mgr_multi = DeviceManager(
        Path("/usr/bin/adb"),
        Path("/usr/bin/fastboot"),
        FakeRunner("List of devices attached\ns1\tdevice\ns2\tdevice\n"),
    )
    with pytest.raises(MultipleDevicesError):
        mgr_multi.detect_device()

    mgr_unauth = DeviceManager(
        Path("/usr/bin/adb"),
        Path("/usr/bin/fastboot"),
        FakeRunner("List of devices attached\ns1\tunauthorized\n"),
    )
    with pytest.raises(DeviceUnauthorizedError):
        mgr_unauth.detect_device()


def test_fastboot_flash_boot_slots() -> None:
    calls: list[list[str]] = []

    class RecordingRunner(CommandRunner):
        def run(self, args, *, timeout=120, check=True, allow_in_dry_run=False):
            calls.append(list(args))
            return CommandResult(list(args), 0, "", "")

    mgr = DeviceManager(None, Path("fastboot"), RecordingRunner())
    assert mgr.fastboot_flash_boot("S1", Path("p.img"), "a") == ["boot_a"]
    assert mgr.fastboot_flash_boot("S1", Path("p.img"), "both") == ["boot_a", "boot_b"]
    assert mgr.fastboot_flash_boot("S1", Path("p.img"), "") == ["boot"]

    assert calls == [
        ["fastboot", "-s", "S1", "flash", "boot_a", "p.img"],
        ["fastboot", "-s", "S1", "flash", "boot_a", "p.img"],
        ["fastboot", "-s", "S1", "flash", "boot_b", "p.img"],
        ["fastboot", "-s", "S1", "flash", "boot", "p.img"],
    ]
