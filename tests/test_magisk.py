"""Tests for Magisk APK unpacking, downloads, escaping, install hints, and patching."""

from __future__ import annotations

import io
import json
import urllib.error
import zipfile
from pathlib import Path

import pytest
from helpers import build_synthetic_magisk_apk, make_boot_image

from alioth_forge.console import Console
from alioth_forge.device import DeviceManager
from alioth_forge.exceptions import CommandExecutionError, MagiskError
from alioth_forge.magisk import (
    MagiskRelease,
    PatchOptions,
    download_magisk_apk,
    fetch_latest_magisk_release,
    install_magisk_apk,
    patch_boot_via_adb,
    patch_boot_via_app,
    unpack_magisk_apk,
)
from alioth_forge.runner import CommandResult, CommandRunner


class _FakeResp(io.BytesIO):
    def __enter__(self) -> _FakeResp:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()


def test_unpack_magisk_apk_v31_and_subdirs(tmp_path: Path) -> None:
    apk = build_synthetic_magisk_apk(
        tmp_path / "Magisk-v31.1.apk",
        modern_v31=True,
        include_subdir_asset=True,
    )
    staging = unpack_magisk_apk(apk, tmp_path / "stage_v31")
    for expected in (
        "boot_patch.sh",
        "util_functions.sh",
        "magiskboot",
        "magiskinit",
        "magisk",
        "init-ld",
        "chromeos/futility",
    ):
        assert (staging / expected).is_file()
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


def test_patch_options_quotes_preinit_device() -> None:
    opts = PatchOptions(preinit_device="meta data;id")
    envs = opts.to_env_assignments()
    assert "PREINITDEVICE='meta data;id'" in envs


def test_fetch_latest_magisk_release_token_and_rate_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_test_token")
    captured_headers: dict[str, str] = {}

    def _ok_open(req, timeout=30):
        captured_headers.update(dict(req.header_items()))
        body = json.dumps(
            {
                "tag_name": "v31.1",
                "name": "Magisk v31.1",
                "assets": [
                    {
                        "name": "Magisk-v31.1.apk",
                        "browser_download_url": "https://example.com/Magisk-v31.1.apk",
                    }
                ],
            }
        ).encode("utf-8")
        return _FakeResp(body)

    monkeypatch.setattr("urllib.request.urlopen", _ok_open)
    rel = fetch_latest_magisk_release()
    assert rel.tag == "v31.1"
    assert captured_headers.get("Authorization") == "Bearer ghp_test_token"

    def _fail_403(req, timeout=30):
        raise urllib.error.HTTPError(
            req.full_url, 403, "rate limit exceeded", {}, None  # type: ignore[arg-type]
        )

    monkeypatch.setattr("urllib.request.urlopen", _fail_403)
    with pytest.raises(MagiskError, match="受限") as exc_info:
        fetch_latest_magisk_release()
    assert exc_info.value.hint and "GITHUB_TOKEN" in exc_info.value.hint
    assert "HTTPS_PROXY" in exc_info.value.hint


def test_download_magisk_apk_validates_cache_and_download(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rel = MagiskRelease("v31.1", "Magisk v31.1", "Magisk-v31.1.apk", "https://example.com/a.apk")
    cache = tmp_path / "cache"
    cache.mkdir()
    corrupt = cache / rel.apk_name
    corrupt.write_bytes(b"corrupt-cache")

    good_buf = io.BytesIO()
    with zipfile.ZipFile(good_buf, "w") as zf:
        zf.writestr("AndroidManifest.xml", b"ok")
    good_bytes = good_buf.getvalue()

    monkeypatch.setenv("GITHUB_TOKEN", "ghp_should_not_leak")
    captured_headers: list[dict[str, str]] = []
    calls = {"count": 0}

    def _ok_dl(req, timeout=120):
        calls["count"] += 1
        captured_headers.append(dict(req.header_items()))
        return _FakeResp(good_bytes)

    monkeypatch.setattr("urllib.request.urlopen", _ok_dl)
    out = download_magisk_apk(rel, cache)
    assert calls["count"] == 1
    assert zipfile.is_zipfile(out)
    assert captured_headers[0].get("User-agent") == "alioth-forge/1.0"
    assert all(k.lower() != "authorization" for k in captured_headers[0])

    # Valid cached APK must be reused without re-downloading.
    out2 = download_magisk_apk(rel, cache)
    assert out2 == out
    assert calls["count"] == 1

    # Corrupt download must fail and not replace cache.
    out.unlink()
    monkeypatch.setattr("urllib.request.urlopen", lambda req, timeout=120: _FakeResp(b"html-err"))
    with pytest.raises(MagiskError, match="不是有效的 ZIP/APK"):
        download_magisk_apk(rel, cache)
    assert not out.exists()


def test_install_magisk_apk_xiaomi_user_restricted_hint(tmp_path: Path) -> None:
    apk = tmp_path / "Magisk.apk"
    apk.write_bytes(b"apk")

    class RestrictedRunner(CommandRunner):
        def run(self, args, *, timeout=120, check=True, allow_in_dry_run=False):
            raise CommandExecutionError(
                "adb install failed",
                returncode=1,
                stderr="Failure [INSTALL_FAILED_USER_RESTRICTED: Install canceled by user]",
            )

    mgr = DeviceManager(Path("adb"), Path("fastboot"), RestrictedRunner())
    with pytest.raises(MagiskError, match="INSTALL_FAILED_USER_RESTRICTED") as exc_info:
        install_magisk_apk(mgr, "SER1", apk)
    assert exc_info.value.hint and "USB 安装" in exc_info.value.hint
    assert "--skip-app-install" in exc_info.value.hint


def test_patch_boot_via_adb_recursive_push_and_cleanup(tmp_path: Path) -> None:
    stock = tmp_path / "stock.img"
    stock.write_bytes(make_boot_image(header_version=3, kernel_size=100, ramdisk_size=50))
    patched_payload = make_boot_image(header_version=3, kernel_size=200, ramdisk_size=50)
    apk = build_synthetic_magisk_apk(
        tmp_path / "Magisk-v31.1.apk",
        modern_v31=True,
        include_subdir_asset=True,
    )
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
    push_cmds = [" ".join(c) for c in recorded if "push" in c]
    assert any("mkdir -p /data/local/tmp/alioth_forge/chromeos" in cmd for cmd in shell_cmds)
    assert any("/data/local/tmp/alioth_forge/chromeos/futility" in cmd for cmd in push_cmds)
    assert any(
        "chmod -R 755 . && "
        "BOOTMODE=true KEEPVERITY=true KEEPFORCEENCRYPT=true PATCHVBMETAFLAG=false "
        "RECOVERYMODE=false PREINITDEVICE=metadata sh ./boot_patch.sh ./stock_boot.img" in cmd
        for cmd in shell_cmds
    )
    assert "rm -rf /data/local/tmp/alioth_forge" in shell_cmds[-1]


def test_patch_boot_via_adb_cleans_up_on_error(tmp_path: Path) -> None:
    stock = tmp_path / "stock.img"
    stock.write_bytes(make_boot_image(header_version=3))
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


def test_patch_boot_via_app_detects_new_file_and_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stock = tmp_path / "stock.img"
    stock.write_bytes(make_boot_image(header_version=3, kernel_size=100))
    patched_payload = make_boot_image(header_version=3, kernel_size=300)
    apk = tmp_path / "Magisk.apk"
    apk.write_bytes(b"apk")
    out = tmp_path / "patched.img"
    console = Console(stream=io.StringIO(), no_color=True)
    monkeypatch.setattr("builtins.input", lambda _: "")

    ls_calls = {"n": 0}
    pulled: list[str] = []

    class AppRunner(CommandRunner):
        def run(self, args, *, timeout=120, check=True, allow_in_dry_run=False):
            cmd = " ".join(args)
            if "ls -1t" in cmd:
                ls_calls["n"] += 1
                if ls_calls["n"] == 1:
                    return CommandResult(
                        list(args), 0, "/sdcard/Download/magisk_patched_old.img\n", ""
                    )
                return CommandResult(
                    list(args),
                    0,
                    "/sdcard/Download/magisk_patched_new.img\n"
                    "/sdcard/Download/magisk_patched_old.img\n",
                    "",
                )
            if "pull" in args:
                pulled.append(args[-2])
                Path(args[-1]).write_bytes(patched_payload)
            return CommandResult(list(args), 0, "", "")

    mgr = DeviceManager(Path("adb"), Path("fastboot"), AppRunner())
    patch_boot_via_app(mgr, "SER1", stock, apk, out, console, check_size=False)
    assert pulled == ["/sdcard/Download/magisk_patched_new.img"]
    assert out.read_bytes() == patched_payload

    class EmptyRunner(CommandRunner):
        def run(self, args, *, timeout=120, check=True, allow_in_dry_run=False):
            return CommandResult(list(args), 0, "", "")

    mgr_empty = DeviceManager(Path("adb"), Path("fastboot"), EmptyRunner())
    with pytest.raises(MagiskError, match="未检测到 magisk_patched"):
        patch_boot_via_app(mgr_empty, "SER1", stock, apk, out, console, check_size=False)


def test_patch_boot_via_app_skip_app_install(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stock = tmp_path / "stock.img"
    stock.write_bytes(make_boot_image(header_version=3, kernel_size=100))
    patched_payload = make_boot_image(header_version=3, kernel_size=300)
    apk = tmp_path / "Magisk.apk"
    apk.write_bytes(b"apk")
    out = tmp_path / "patched.img"
    console = Console(stream=io.StringIO(), no_color=True)
    monkeypatch.setattr("builtins.input", lambda _: "")

    recorded: list[list[str]] = []
    ls_calls = {"n": 0}

    class SkipInstallRunner(CommandRunner):
        def run(self, args, *, timeout=120, check=True, allow_in_dry_run=False):
            recorded.append(list(args))
            if "ls -1t" in " ".join(args):
                ls_calls["n"] += 1
                if ls_calls["n"] == 1:
                    return CommandResult(list(args), 0, "", "")
                return CommandResult(list(args), 0, "/sdcard/Download/magisk_patched_ok.img\n", "")
            if "pull" in args:
                Path(args[-1]).write_bytes(patched_payload)
            return CommandResult(list(args), 0, "", "")

    mgr = DeviceManager(Path("adb"), Path("fastboot"), SkipInstallRunner())
    patch_boot_via_app(
        mgr,
        "SER1",
        stock,
        apk,
        out,
        console,
        skip_app_install=True,
        check_size=False,
    )
    assert not any("install" in cmd for cmd in recorded)
    assert any("push" in cmd for cmd in recorded)
    assert any("pull" in cmd for cmd in recorded)
    assert out.read_bytes() == patched_payload
