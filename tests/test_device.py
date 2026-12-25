"""Tests for ADB/Fastboot parsing, alioth device guard, slot flashing, and runner truncation."""

from __future__ import annotations

import io
import subprocess
from pathlib import Path

import pytest
from helpers import make_adb_info_stdout

from alioth_forge.console import Console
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
    CommandExecutionError,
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

    assert verify_alioth_codename("munch", force=True) is False


def test_verify_bootloader_unlocked_and_unknown_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    verify_bootloader_unlocked(True)
    # ADB defers strict unknown-state check to Fastboot.
    verify_bootloader_unlocked(None, context="adb")

    with pytest.raises(BootloaderLockedError, match="锁定"):
        verify_bootloader_unlocked(False, context="fastboot")

    # Fastboot unlocked=None without console must abort safely.
    with pytest.raises(BootloaderLockedError, match="无法在 Fastboot 阶段确认"):
        verify_bootloader_unlocked(None, context="fastboot")

    # Fastboot unlocked=None with user declining must raise.
    stream_no = io.StringIO()
    monkeypatch.setattr("builtins.input", lambda _: "n")
    with pytest.raises(BootloaderLockedError, match="已取消操作"):
        verify_bootloader_unlocked(
            None,
            context="fastboot",
            console=Console(stream=stream_no, no_color=True),
        )
    assert "WARN" in stream_no.getvalue()

    # Fastboot unlocked=None with explicit user confirmation passes.
    stream_yes = io.StringIO()
    monkeypatch.setattr("builtins.input", lambda _: "y")
    verify_bootloader_unlocked(
        None,
        context="fastboot",
        console=Console(stream=stream_yes, no_color=True),
    )
    assert "WARN" in stream_yes.getvalue()


def test_get_adb_info_batched_single_shell_call() -> None:
    calls: list[list[str]] = []

    class FakeRunner(CommandRunner):
        def run(self, args, *, timeout=120, check=True, allow_in_dry_run=False):
            calls.append(list(args))
            out = make_adb_info_stdout(
                security_patch="2025-11-05",
                magisk_path="package:/data/app/magisk/base.apk",
                su_path="/system/bin/su",
            )
            return CommandResult(list(args), 0, out, "")

    mgr = DeviceManager(Path("adb"), Path("fastboot"), FakeRunner())
    info = mgr.get_adb_info("K40SER")
    assert len(calls) == 1
    assert info.device == "alioth"
    assert info.security_patch == "2025-11-05"
    assert info.active_slot == "a"
    assert info.bootloader_locked is False
    assert info.magisk_installed is True
    assert info.has_su is True


def test_wait_for_fastboot_serial_pinning_and_multi_guard() -> None:
    class FakeRunner(CommandRunner):
        def __init__(self, output: str) -> None:
            super().__init__()
            self.output = output

        def run(self, args, *, timeout=120, check=True, allow_in_dry_run=False):
            return CommandResult(list(args), 0, self.output, "")

    multi_out = "OTHER\tfastboot\nTARGET\tfastboot\n"
    mgr = DeviceManager(Path("adb"), Path("fastboot"), FakeRunner(multi_out))

    dev = mgr.wait_for_fastboot(serial="TARGET", timeout=5, poll_interval=0.01)
    assert dev.serial == "TARGET"

    with pytest.raises(MultipleDevicesError):
        mgr.wait_for_fastboot(timeout=5, poll_interval=0.01)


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


def test_fastboot_flash_boot_slots_and_reboot_bootloader() -> None:
    calls: list[list[str]] = []

    class RecordingRunner(CommandRunner):
        def run(self, args, *, timeout=120, check=True, allow_in_dry_run=False):
            calls.append(list(args))
            return CommandResult(list(args), 0, "", "")

    mgr = DeviceManager(None, Path("fastboot"), RecordingRunner())
    assert mgr.fastboot_flash_boot("S1", Path("p.img"), "a") == ["boot_a"]
    assert mgr.fastboot_flash_boot("S1", Path("p.img"), "both") == ["boot_a", "boot_b"]
    assert mgr.fastboot_flash_boot("S1", Path("p.img"), "") == ["boot"]
    mgr.fastboot_reboot_bootloader("S1")

    assert calls == [
        ["fastboot", "-s", "S1", "flash", "boot_a", "p.img"],
        ["fastboot", "-s", "S1", "flash", "boot_a", "p.img"],
        ["fastboot", "-s", "S1", "flash", "boot_b", "p.img"],
        ["fastboot", "-s", "S1", "flash", "boot", "p.img"],
        ["fastboot", "-s", "S1", "reboot", "bootloader"],
    ]


def test_command_runner_preserves_trailing_error_logs(monkeypatch: pytest.MonkeyPatch) -> None:
    long_stdout = "HEADER-" + ("x" * 1000) + "-FINAL-ROOT-CAUSE"

    def _fake_subproc(*args, **kwargs):
        return subprocess.CompletedProcess(args[0], 1, stdout=long_stdout, stderr="")

    monkeypatch.setattr("subprocess.run", _fake_subproc)
    runner = CommandRunner()
    with pytest.raises(CommandExecutionError) as exc_info:
        runner.run(["fake-cmd"])

    msg = exc_info.value.message
    assert "..." in msg
    assert "FINAL-ROOT-CAUSE" in msg
    assert "HEADER-" not in msg
