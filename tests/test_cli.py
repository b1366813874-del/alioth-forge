"""Smoke tests for the alioth-forge CLI parser and commands."""

from __future__ import annotations

import io
import os
import subprocess
import tarfile
from pathlib import Path

import pytest
from helpers import make_boot_image

from alioth_forge import __version__
from alioth_forge.cli import main


def test_cli_version(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["--version"])
    assert exc.value.code == 0
    assert __version__ in capsys.readouterr().out


def test_cli_help(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["--help"])
    assert exc.value.code == 0
    out = capsys.readouterr().out
    for subcmd in ("doctor", "extract", "patch", "root", "flash", "restore", "tools", "wizard"):
        assert subcmd in out


def test_cli_extract_tgz_success(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    # Build a >=1 MiB boot image so default size validation passes via CLI.
    boot_bytes = make_boot_image(header_version=3, total_size=1024 * 1024)
    tgz = tmp_path / "k40_rom.tgz"
    with tarfile.open(tgz, "w:gz") as tf:
        info = tarfile.TarInfo("alioth/images/boot.img")
        info.size = len(boot_bytes)
        tf.addfile(info, io.BytesIO(boot_bytes))

    out_img = tmp_path / "boot.img"
    rc = main(["extract", str(tgz), "-o", str(out_img)])
    assert rc == 0
    assert out_img.read_bytes() == boot_bytes
    assert "提取成功" in capsys.readouterr().out


def test_cli_missing_source_returns_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rc = main(["extract", str(tmp_path / "missing.tgz")])
    assert rc == 1
    assert "[ERROR]" in capsys.readouterr().out


def test_cli_tools_dry_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("ALIOTH_FORGE_HOME", str(tmp_path / "home"))
    rc = main(["--dry-run", "tools", "--download"])
    assert rc == 0
    assert "[DRY-RUN]" in capsys.readouterr().out


def test_run_bat_avoids_nested_quotes_and_executes_on_windows() -> None:
    repo_root = Path(__file__).resolve().parent.parent
    run_bat = repo_root / "run.bat"
    content = run_bat.read_text(encoding="utf-8")

    assert 'set "PY_CMD="%%I""' not in content
    assert 'set "PY_EXE=%%~I"' in content
    assert 'set "PY_ARGS=-3"' in content
    assert '"%PY_EXE%" %PY_ARGS% -m alioth_forge %*' in content

    if os.name == "nt":
        proc = subprocess.run(
            ["cmd", "/c", str(run_bat), "--version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr or proc.stdout
        assert __version__ in proc.stdout


def test_cli_frozen_double_click_configures_utf8_and_pauses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sys

    reconfig_calls: list[tuple[str, dict[str, object]]] = []
    paused = {"count": 0}

    class _SpyStream(io.StringIO):
        def __init__(self, name: str) -> None:
            super().__init__()
            self._name = name

        def reconfigure(self, **kwargs: object) -> None:
            reconfig_calls.append((self._name, dict(kwargs)))

    spy_out = _SpyStream("stdout")
    spy_err = _SpyStream("stderr")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "stdout", spy_out)
    monkeypatch.setattr(sys, "stderr", spy_err)
    monkeypatch.setattr("alioth_forge.cli.run_wizard", lambda ctx: 0)
    monkeypatch.setattr(
        "builtins.input",
        lambda prompt="": paused.__setitem__("count", paused["count"] + 1) or "",
    )

    assert main([]) == 0
    assert paused["count"] == 1
    assert ("stdout", {"encoding": "utf-8", "errors": "replace"}) in reconfig_calls
    assert ("stderr", {"encoding": "utf-8", "errors": "replace"}) in reconfig_calls


def test_cli_frozen_double_click_pauses_on_error(monkeypatch: pytest.MonkeyPatch) -> None:
    import sys

    from alioth_forge.exceptions import AliothError

    paused = {"count": 0}
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr("alioth_forge.cli._configure_utf8_stdio", lambda: None)
    monkeypatch.setattr(
        "builtins.input",
        lambda prompt="": paused.__setitem__("count", paused["count"] + 1) or "",
    )

    def _raise_alioth(ctx: object) -> int:
        raise AliothError("expected error", hint="check cable")

    monkeypatch.setattr("alioth_forge.cli.run_wizard", _raise_alioth)
    assert main([]) == 1
    assert paused["count"] == 1

    def _raise_unexpected(ctx: object) -> int:
        raise RuntimeError("unexpected crash")

    monkeypatch.setattr("alioth_forge.cli.run_wizard", _raise_unexpected)
    assert main([]) == 1
    assert paused["count"] == 2


def test_cli_frozen_with_args_does_not_pause(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sys

    monkeypatch.setenv("ALIOTH_FORGE_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr("alioth_forge.cli._configure_utf8_stdio", lambda: None)

    def _fail_input(prompt: str = "") -> str:
        raise AssertionError("frozen CLI with args must not block on input()")

    monkeypatch.setattr("builtins.input", _fail_input)
    assert main(["--dry-run", "tools"]) == 0


def test_pyinstaller_entrypoint_exists() -> None:
    repo_root = Path(__file__).resolve().parent.parent
    entrypoint = repo_root / "scripts" / "entrypoint.py"
    assert entrypoint.is_file()
    content = entrypoint.read_text(encoding="utf-8")
    assert "from alioth_forge.cli import main" in content
    assert "raise SystemExit(main())" in content
