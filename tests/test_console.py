"""Tests for East Asian display width helpers and Console.kv_table alignment."""

from __future__ import annotations

import io

from alioth_forge.console import Console, display_width, pad_display


def test_display_width_cjk_and_ascii() -> None:
    assert display_width("adb") == 3
    assert display_width("安全补丁") == 8
    assert display_width("CPU 架构") == 8
    assert display_width("e\u0301") == 1  # combining acute accent has width 0


def test_pad_display_aligns_mixed_rows() -> None:
    padded_ascii = pad_display("ABI", 10)
    padded_cjk = pad_display("安全补丁", 10)
    assert display_width(padded_ascii) == 10
    assert display_width(padded_cjk) == 10


def test_kv_table_columns_align_with_cjk() -> None:
    stream = io.StringIO()
    console = Console(stream=stream, no_color=True)
    console.kv_table(
        "测试表格",
        [
            ("adb", "ok"),
            ("安全补丁", "2025-11"),
            ("Bootloader", "已解锁"),
        ],
    )
    lines = [line for line in stream.getvalue().splitlines() if " : " in line]
    assert len(lines) == 3
    colon_cols = [display_width(line.split(" : ", 1)[0]) for line in lines]
    assert len(set(colon_cols)) == 1
