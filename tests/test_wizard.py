"""Tests for interactive Chinese wizard menu dispatch."""

from __future__ import annotations

import io
from pathlib import Path

import pytest

from alioth_forge.console import Console
from alioth_forge.exceptions import AliothError
from alioth_forge.runner import CommandRunner
from alioth_forge.tools import ToolPaths
from alioth_forge.wizard import run_wizard
from alioth_forge.workflow import AppContext


def _make_ctx() -> tuple[AppContext, io.StringIO]:
    stream = io.StringIO()
    ctx = AppContext(console=Console(stream=stream, no_color=True), runner=CommandRunner())
    return ctx, stream


def _complete_tools(_: Path | None = None) -> ToolPaths:
    return ToolPaths(adb=Path("adb"), fastboot=Path("fastboot"))


def _missing_tools(_: Path | None = None) -> ToolPaths:
    return ToolPaths(adb=None, fastboot=None)


def test_wizard_dispatches_method_slot_and_restore_image(monkeypatch: pytest.MonkeyPatch) -> None:
    recorded: list[tuple[str, dict[str, object]]] = []
    monkeypatch.setattr("alioth_forge.wizard.find_platform_tools", _complete_tools)

    monkeypatch.setattr(
        "alioth_forge.wizard.run_doctor",
        lambda ctx: recorded.append(("doctor", {})) or 0,
    )
    monkeypatch.setattr(
        "alioth_forge.wizard.run_root",
        lambda ctx, source, **kw: recorded.append(("root", {"source": source, **kw})) or 0,
    )
    monkeypatch.setattr(
        "alioth_forge.wizard.run_extract",
        lambda ctx, source, out: recorded.append(("extract", {"source": source, "out": out})) or 0,
    )
    monkeypatch.setattr(
        "alioth_forge.wizard.run_patch",
        lambda ctx, source, out, **kw: recorded.append(
            ("patch", {"source": source, "out": out, **kw})
        )
        or 0,
    )
    monkeypatch.setattr(
        "alioth_forge.wizard.run_flash",
        lambda ctx, image, **kw: recorded.append(("flash", {"image": image, **kw})) or 0,
    )
    monkeypatch.setattr(
        "alioth_forge.wizard.run_restore",
        lambda ctx, **kw: recorded.append(("restore", dict(kw))) or 0,
    )
    monkeypatch.setattr(
        "alioth_forge.wizard.run_tools",
        lambda ctx, **kw: recorded.append(("tools", dict(kw))) or 0,
    )

    answers = iter(
        [
            "1",  # doctor
            "",
            "2",  # root with method=app, permanent flash, slot=both
            "rom.tgz",
            "",
            "app",
            "n",
            "both",
            "",
            "3",  # extract
            "rom.zip",
            "b.img",
            "",
            "4",  # patch with method=app
            "boot.img",
            "p.img",
            "",
            "app",
            "",
            "5",  # flash permanent to slot b
            "p.img",
            "n",
            "b",
            "",
            "6",  # restore from image to slot a
            "image",
            "stock.img",
            "a",
            "",
            "7",  # tools download=yes
            "y",
            "",
            "0",  # exit
        ]
    )
    monkeypatch.setattr("builtins.input", lambda _: next(answers))

    ctx, _ = _make_ctx()
    assert run_wizard(ctx) == 0

    by_cmd = dict(recorded)
    assert by_cmd["root"]["method"] == "app"
    assert by_cmd["root"]["test_boot"] is False
    assert by_cmd["root"]["slot_choice"] == "both"
    assert by_cmd["patch"]["method"] == "app"
    assert by_cmd["flash"]["test_boot"] is False
    assert by_cmd["flash"]["slot_choice"] == "b"
    assert by_cmd["restore"]["backup_target"] is None
    assert by_cmd["restore"]["image_path"] == Path("stock.img")
    assert by_cmd["restore"]["slot_choice"] == "a"
    assert by_cmd["tools"]["download"] is True


def test_wizard_handles_invalid_choice_and_alioth_error(monkeypatch: pytest.MonkeyPatch) -> None:
    def _boom(ctx: AppContext) -> int:
        raise AliothError("boom", hint="retry")

    monkeypatch.setattr("alioth_forge.wizard.find_platform_tools", _complete_tools)
    monkeypatch.setattr("alioth_forge.wizard.run_doctor", _boom)
    answers = iter(["99", "", "1", "", "0"])
    monkeypatch.setattr("builtins.input", lambda _: next(answers))

    ctx, stream = _make_ctx()
    assert run_wizard(ctx) == 0
    out = stream.getvalue()
    assert "无效选项: 99" in out
    assert "boom" in out
    assert "retry" in out


def test_wizard_startup_prompts_download_when_tools_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dl_calls: list[bool] = []
    monkeypatch.setattr("alioth_forge.wizard.find_platform_tools", _missing_tools)
    monkeypatch.setattr(
        "alioth_forge.wizard.run_tools",
        lambda ctx, download=False: dl_calls.append(download) or 0,
    )
    answers = iter(["y", "0"])  # accept download on startup, then exit menu
    monkeypatch.setattr("builtins.input", lambda _: next(answers))

    ctx, stream = _make_ctx()
    assert run_wizard(ctx) == 0
    assert dl_calls == [True]
    assert "未检测到完整的 adb / fastboot" in stream.getvalue()


def test_wizard_startup_skips_download_when_declined(monkeypatch: pytest.MonkeyPatch) -> None:
    dl_calls: list[bool] = []
    monkeypatch.setattr("alioth_forge.wizard.find_platform_tools", _missing_tools)
    monkeypatch.setattr(
        "alioth_forge.wizard.run_tools",
        lambda ctx, download=False: dl_calls.append(download) or 0,
    )
    answers = iter(["n", "0"])  # decline download on startup, then exit menu
    monkeypatch.setattr("builtins.input", lambda _: next(answers))

    ctx, _ = _make_ctx()
    assert run_wizard(ctx) == 0
    assert dl_calls == []
