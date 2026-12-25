"""Tests for BackupManager and end-to-end root/restore workflows."""

from __future__ import annotations

import io
import os
from pathlib import Path

from helpers import build_synthetic_magisk_apk, make_boot_image

from alioth_forge.backup import BackupManager
from alioth_forge.console import Console
from alioth_forge.magisk import PatchOptions
from alioth_forge.runner import CommandResult, CommandRunner
from alioth_forge.workflow import AppContext, run_restore, run_root


def test_backup_manager_create_attach_and_verify(tmp_path: Path) -> None:
    stock = tmp_path / "stock.img"
    stock.write_bytes(make_boot_image(header_version=3, kernel_size=11, total_size=4096))
    patched = tmp_path / "patched.img"
    patched.write_bytes(make_boot_image(header_version=3, kernel_size=22, total_size=4096))

    mgr = BackupManager(tmp_path / "backups")
    rec = mgr.create_backup(
        stock,
        device_codename="alioth",
        build_version="OS1.0.2.0.TKHCNXM",
        active_slot="a",
    )
    assert mgr.verify_backup(rec) is True
    assert mgr.get_latest() is not None

    rec = mgr.attach_patched(rec, patched, "v31.1")
    assert rec.patched_boot_path is not None and rec.patched_boot_path.is_file()
    assert rec.magisk_source == "v31.1"

    # Tamper detection
    rec.stock_boot_path.write_bytes(b"corrupted")
    assert mgr.verify_backup(rec) is False


def _make_fake_tools(base: Path) -> Path:
    tools = base / "platform-tools"
    tools.mkdir(parents=True, exist_ok=True)
    suffix = ".exe" if os.name == "nt" else ""
    for name in ("adb", "fastboot"):
        exe = tools / f"{name}{suffix}"
        exe.write_text("#!/bin/sh\n", encoding="utf-8")
        if os.name != "nt":
            exe.chmod(0o755)
    return tools


def test_run_root_mocked_full_pipeline_and_restore(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("ALIOTH_FORGE_HOME", str(tmp_path / "home"))
    tools_dir = _make_fake_tools(tmp_path)
    stock = tmp_path / "stock.img"
    stock.write_bytes(make_boot_image(header_version=3, kernel_size=100, total_size=4096))
    patched_bytes = make_boot_image(header_version=3, kernel_size=200, total_size=4096)
    apk = build_synthetic_magisk_apk(tmp_path / "Magisk-v31.1.apk", modern_v31=True)

    commands: list[list[str]] = []
    boot_completed = {"phase": "adb"}

    class FakeRunner(CommandRunner):
        def run(self, args, *, timeout=120, check=True, allow_in_dry_run=False):
            commands.append(list(args))
            cmd = " ".join(args)
            if Path(args[0]).stem.lower() == "adb":
                if args[1:3] == ["devices", "-l"]:
                    adb_out = (
                        "List of devices attached\nK40SER\tdevice\n"
                        if boot_completed["phase"] in ("adb", "post")
                        else "List of devices attached\n"
                    )
                    return CommandResult(list(args), 0, adb_out, "")
                if "getprop ro.product.device" in cmd:
                    return CommandResult(list(args), 0, "alioth\n", "")
                if "getprop ro.product.model" in cmd:
                    return CommandResult(list(args), 0, "M2012K11AC\n", "")
                if "getprop ro.boot.slot_suffix" in cmd:
                    return CommandResult(list(args), 0, "_a\n", "")
                if "getprop ro.boot.flash.locked" in cmd:
                    return CommandResult(list(args), 0, "0\n", "")
                if "getprop ro.build.version.incremental" in cmd:
                    return CommandResult(list(args), 0, "OS1.0.2.0\n", "")
                if "getprop ro.build.version.release" in cmd:
                    return CommandResult(list(args), 0, "13\n", "")
                if "getprop sys.boot_completed" in cmd:
                    return CommandResult(list(args), 0, "1\n", "")
                if "which su" in cmd:
                    out = "/system/bin/su\n" if boot_completed["phase"] == "post" else ""
                    return CommandResult(list(args), 0 if out else 1, out, "")
                if "pull" in args:
                    Path(args[-1]).write_bytes(patched_bytes)
                if "reboot bootloader" in cmd:
                    boot_completed["phase"] = "fastboot"
            else:
                if args[1:] == ["devices"]:
                    fb_out = (
                        "K40SER\tfastboot\n" if boot_completed["phase"] == "fastboot" else ""
                    )
                    return CommandResult(list(args), 0, fb_out, "")
                if "getvar product" in cmd:
                    return CommandResult(list(args), 0, "", "product: alioth\n")
                if "getvar unlocked" in cmd:
                    return CommandResult(list(args), 0, "", "unlocked: yes\n")
                if "getvar current-slot" in cmd:
                    return CommandResult(list(args), 0, "", "current-slot: a\n")
                if "getvar has-slot:boot" in cmd:
                    return CommandResult(list(args), 0, "", "has-slot:boot: yes\n")
                if args[-1] == "reboot":
                    boot_completed["phase"] = "post"
            return CommandResult(list(args), 0, "", "")

    stream = io.StringIO()
    ctx = AppContext(
        console=Console(stream=stream, auto_yes=True, no_color=True),
        runner=FakeRunner(),
        tools_dir=tools_dir,
        check_boot_size=False,
    )

    rc = run_root(
        ctx,
        stock,
        magisk_apk=apk,
        slot_choice="both",
        patch_options=PatchOptions(),
    )
    assert rc == 0
    assert "Root 已生效" in stream.getvalue()
    assert any("flash boot_a" in " ".join(c) for c in commands)
    assert any("flash boot_b" in " ".join(c) for c in commands)

    # Restore latest backup (simulate device still in adb post phase)
    commands.clear()
    rc_restore = run_restore(ctx, backup_target="latest", slot_choice="active")
    assert rc_restore == 0
    assert any("flash boot_a" in " ".join(c) for c in commands)


def test_run_root_test_boot_dry_run(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("ALIOTH_FORGE_HOME", str(tmp_path / "home"))
    tools_dir = _make_fake_tools(tmp_path)
    stock = tmp_path / "stock.img"
    stock.write_bytes(make_boot_image(header_version=3, total_size=4096))
    apk = build_synthetic_magisk_apk(tmp_path / "Magisk-v31.1.apk", modern_v31=True)

    stream = io.StringIO()
    console = Console(stream=stream, auto_yes=True, no_color=True)

    class DryStubRunner(CommandRunner):
        def run(self, args, *, timeout=120, check=True, allow_in_dry_run=False):
            if allow_in_dry_run:
                if Path(args[0]).stem.lower() == "adb" and args[1:3] == ["devices", "-l"]:
                    return CommandResult(
                        list(args), 0, "List of devices attached\nK40\tdevice\n", ""
                    )
                if "ro.product.device" in " ".join(args):
                    return CommandResult(list(args), 0, "alioth\n", "")
                if "ro.boot.flash.locked" in " ".join(args):
                    return CommandResult(list(args), 0, "0\n", "")
                return CommandResult(list(args), 0, "", "")
            return super().run(
                args, timeout=timeout, check=check, allow_in_dry_run=False
            )

    ctx = AppContext(
        console=console,
        runner=DryStubRunner(dry_run=True, logger=console.info),
        tools_dir=tools_dir,
        check_boot_size=False,
    )
    rc = run_root(ctx, stock, magisk_apk=apk, test_boot=True)
    assert rc == 0
    text = stream.getvalue()
    assert "[DRY-RUN]" in text
    assert "fastboot" in text and "boot" in text
