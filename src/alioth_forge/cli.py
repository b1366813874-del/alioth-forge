"""Command-line interface entry point for alioth-forge."""

from __future__ import annotations

import argparse
import os
import sys
import traceback
from collections.abc import Sequence
from pathlib import Path

from alioth_forge import __version__
from alioth_forge.console import Console
from alioth_forge.exceptions import AliothError
from alioth_forge.magisk import PatchOptions
from alioth_forge.runner import CommandRunner
from alioth_forge.wizard import run_wizard
from alioth_forge.workflow import (
    AppContext,
    run_doctor,
    run_extract,
    run_flash,
    run_patch,
    run_restore,
    run_root,
    run_tools,
)


def _add_patch_flags(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--magisk-apk",
        type=Path,
        default=None,
        help="Path to a local Magisk APK instead of downloading from GitHub.",
    )
    parser.add_argument(
        "--magisk-version",
        type=str,
        default=None,
        help="Pin a specific Magisk release tag (e.g. v31.1 or v28.1).",
    )
    parser.add_argument(
        "--method",
        choices=("adb", "app"),
        default="adb",
        help="Patch method: automated non-root ADB boot_patch.sh (default) or Magisk App fallback.",
    )
    parser.add_argument(
        "--no-keep-verity",
        action="store_true",
        help="Set KEEPVERITY=false during Magisk patching.",
    )
    parser.add_argument(
        "--no-keep-forceencrypt",
        action="store_true",
        help="Set KEEPFORCEENCRYPT=false during Magisk patching.",
    )
    parser.add_argument(
        "--patch-vbmeta",
        action="store_true",
        help="Set PATCHVBMETAFLAG=true during Magisk patching.",
    )
    parser.add_argument(
        "--preinit-device",
        type=str,
        default="",
        help="Explicitly set PREINITDEVICE for Magisk boot_patch.sh.",
    )


def _build_patch_options(args: argparse.Namespace) -> PatchOptions:
    return PatchOptions(
        keep_verity=not args.no_keep_verity,
        keep_forceencrypt=not args.no_keep_forceencrypt,
        patch_vbmeta_flag=args.patch_vbmeta,
        recovery_mode=False,
        preinit_device=args.preinit_device,
    )


def build_parser() -> argparse.ArgumentParser:
    """Build the top-level argparse CLI parser."""
    parser = argparse.ArgumentParser(
        prog="alioth-forge",
        description="Automated Magisk root & boot image toolkit for Redmi K40 (alioth / aliothin).",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument(
        "-s", "--serial", type=str, default=None, help="Target device serial number."
    )
    parser.add_argument(
        "--tools-dir",
        type=Path,
        default=None,
        help="Directory containing adb and fastboot executables.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Simulate destructive ADB/Fastboot operations without modifying the device.",
    )
    parser.add_argument(
        "-y", "--yes", action="store_true", help="Auto-confirm interactive prompts."
    )
    parser.add_argument(
        "--force-device",
        action="store_true",
        help="Bypass Redmi K40 (alioth / aliothin) codename safety guard.",
    )
    parser.add_argument(
        "-v", "--verbose", action="store_true", help="Print executed shell commands."
    )

    sub = parser.add_subparsers(dest="command")

    sub.add_parser("wizard", help="Launch the interactive guided menu.")
    sub.add_parser(
        "doctor",
        help="Check tools, USB connection, device codename, and bootloader state.",
    )

    p_extract = sub.add_parser("extract", help="Extract and validate boot.img from a ROM archive.")
    p_extract.add_argument(
        "source",
        type=Path,
        help="boot.img, .tgz Fastboot ROM, .zip OTA, or payload.bin.",
    )
    p_extract.add_argument(
        "-o",
        "--output",
        type=Path,
        default=Path("boot.img"),
        help="Destination path for extracted boot.img (default: ./boot.img).",
    )

    p_patch = sub.add_parser("patch", help="Extract (if needed) and patch boot.img with Magisk.")
    p_patch.add_argument(
        "source",
        type=Path,
        help="boot.img, .tgz Fastboot ROM, .zip OTA, or payload.bin.",
    )
    p_patch.add_argument(
        "-o",
        "--output",
        type=Path,
        default=Path("magisk_patched.img"),
        help="Destination path for patched boot image (default: ./magisk_patched.img).",
    )
    _add_patch_flags(p_patch)

    p_root = sub.add_parser("root", help="Run the full 7-step automated safe root workflow.")
    p_root.add_argument(
        "source",
        type=Path,
        help="boot.img, .tgz Fastboot ROM, .zip OTA, or payload.bin.",
    )
    _add_patch_flags(p_root)
    p_root.add_argument(
        "--slot",
        choices=("active", "a", "b", "both"),
        default="active",
        help="Boot slot target for flashing (default: active).",
    )
    p_root.add_argument(
        "--test-boot",
        action="store_true",
        help="Use `fastboot boot` to temporarily test root without flashing.",
    )
    p_root.add_argument(
        "--skip-app-install",
        action="store_true",
        help="Skip installing/updating the Magisk Manager APK.",
    )

    p_flash = sub.add_parser(
        "flash", help="Flash or temporarily boot an existing boot.img via Fastboot."
    )
    p_flash.add_argument("image", type=Path, help="Path to patched or stock boot.img.")
    p_flash.add_argument(
        "--slot",
        choices=("active", "a", "b", "both"),
        default="active",
        help="Target boot slot (default: active).",
    )
    p_flash.add_argument(
        "--test-boot",
        action="store_true",
        help="Use `fastboot boot` instead of permanently flashing.",
    )

    p_restore = sub.add_parser("restore", help="Restore a verified stock boot.img backup.")
    p_restore.add_argument(
        "--backup",
        type=str,
        default=None,
        help="Backup directory path or 'latest' (default when --image is omitted).",
    )
    p_restore.add_argument(
        "--image",
        type=Path,
        default=None,
        help="Explicit path to a stock boot.img to flash.",
    )
    p_restore.add_argument(
        "--slot",
        choices=("active", "a", "b", "both"),
        default="active",
        help="Target boot slot (default: active).",
    )

    p_tools = sub.add_parser(
        "tools", help="Show/download official Google Platform-Tools and list backups."
    )
    p_tools.add_argument(
        "--download",
        action="store_true",
        help="Download and install official Google Platform-Tools.",
    )

    return parser


def _is_frozen() -> bool:
    """Return True when running inside a PyInstaller-frozen executable."""
    return bool(getattr(sys, "frozen", False))


def _configure_utf8_stdio() -> None:
    """Best-effort UTF-8 console and stream setup for frozen Windows executables."""
    if os.name == "nt":
        try:
            import ctypes

            kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
            kernel32.SetConsoleOutputCP(65001)
            kernel32.SetConsoleCP(65001)
        except Exception:
            pass

    for stream in (sys.stdout, sys.stderr):
        reconfig = getattr(stream, "reconfigure", None)
        if callable(reconfig):
            try:
                reconfig(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                pass


def _pause_before_exit() -> None:
    """Wait for Enter so double-clicked frozen executables do not flash and close."""
    try:
        input("\n  按回车键退出...")
    except (EOFError, OSError):
        pass


def main(argv: Sequence[str] | None = None) -> int:
    """Parse CLI arguments and dispatch to the selected workflow."""
    effective_argv = list(sys.argv[1:]) if argv is None else list(argv)
    frozen = _is_frozen()
    double_clicked = frozen and len(effective_argv) == 0

    if frozen:
        _configure_utf8_stdio()

    parser = build_parser()
    args = parser.parse_args(effective_argv)

    console = Console(auto_yes=args.yes)
    runner = CommandRunner(
        dry_run=args.dry_run,
        verbose=args.verbose,
        logger=console.info,
    )
    ctx = AppContext(
        console=console,
        runner=runner,
        tools_dir=args.tools_dir,
        serial=args.serial,
        force_device=args.force_device,
    )

    try:
        cmd = args.command
        if cmd is None or cmd == "wizard":
            return run_wizard(ctx)
        if cmd == "doctor":
            return run_doctor(ctx)
        if cmd == "extract":
            return run_extract(ctx, args.source, args.output)
        if cmd == "patch":
            return run_patch(
                ctx,
                args.source,
                args.output,
                magisk_apk=args.magisk_apk,
                magisk_version=args.magisk_version,
                method=args.method,
                options=_build_patch_options(args),
            )
        if cmd == "root":
            return run_root(
                ctx,
                args.source,
                magisk_apk=args.magisk_apk,
                magisk_version=args.magisk_version,
                method=args.method,
                slot_choice=args.slot,
                test_boot=args.test_boot,
                skip_app_install=args.skip_app_install,
                patch_options=_build_patch_options(args),
            )
        if cmd == "flash":
            return run_flash(
                ctx,
                args.image,
                slot_choice=args.slot,
                test_boot=args.test_boot,
            )
        if cmd == "restore":
            return run_restore(
                ctx,
                backup_target=args.backup,
                image_path=args.image,
                slot_choice=args.slot,
            )
        if cmd == "tools":
            return run_tools(ctx, download=args.download)
        parser.print_help()
        return 2
    except AliothError as exc:
        console.error(exc.message, hint=exc.hint)
        return 1
    except KeyboardInterrupt:
        console.warn("操作已被用户中断。")
        return 130
    except Exception as exc:
        if double_clicked:
            console.error(f"程序运行出错: {exc}")
            traceback.print_exc(file=console.stream)
            return 1
        raise
    finally:
        if double_clicked:
            _pause_before_exit()


if __name__ == "__main__":
    sys.exit(main())
