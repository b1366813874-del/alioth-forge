"""Zero-dependency terminal UI helper with ANSI color degradation."""

from __future__ import annotations

import os
import sys
import unicodedata
from collections.abc import Sequence
from typing import TextIO

from alioth_forge import __version__


def display_width(text: str) -> int:
    """Compute terminal column width accounting for East Asian wide characters."""
    width = 0
    for ch in text:
        if unicodedata.combining(ch):
            continue
        width += 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
    return width


def pad_display(text: str, target_width: int) -> str:
    """Right-pad text with ASCII spaces to reach target terminal column width."""
    padding = max(0, target_width - display_width(text))
    return f"{text}{' ' * padding}"


def _enable_windows_ansi() -> bool:
    """Best-effort enablement of virtual terminal ANSI processing on Windows."""
    if os.name != "nt":
        return True
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        handle = kernel32.GetStdHandle(-11)  # STD_OUTPUT_HANDLE
        mode = ctypes.c_ulong()
        if kernel32.GetConsoleMode(handle, ctypes.byref(mode)) == 0:
            return False
        enable_vt = 0x0004
        return bool(kernel32.SetConsoleMode(handle, mode.value | enable_vt))
    except Exception:
        return False


class Console:
    """Lightweight formatted terminal output and prompting helper."""

    def __init__(
        self,
        *,
        stream: TextIO | None = None,
        auto_yes: bool = False,
        no_color: bool | None = None,
    ) -> None:
        self.stream = stream if stream is not None else sys.stdout
        self.auto_yes = auto_yes
        if no_color is None:
            env_no_color = os.environ.get("NO_COLOR") is not None
            is_tty = hasattr(self.stream, "isatty") and self.stream.isatty()
            self.use_color = (not env_no_color) and is_tty and _enable_windows_ansi()
        else:
            self.use_color = not no_color

    def _style(self, text: str, code: str) -> str:
        if not self.use_color:
            return text
        return f"\033[{code}m{text}\033[0m"

    def _write(self, line: str) -> None:
        print(line, file=self.stream, flush=True)

    def banner(self) -> None:
        """Render the alioth-forge title banner."""
        border = self._style("=" * 58, "36")
        title = self._style(f"  alioth-forge v{__version__}  ·  玉衡铸造", "1;36")
        subtitle = "  Redmi K40 (alioth / aliothin) 自动化 Magisk Root 工具"
        self._write(border)
        self._write(title)
        self._write(subtitle)
        self._write(border)

    def step(self, index: int, total: int, title: str) -> None:
        """Print a numbered pipeline step header."""
        tag = self._style(f"[{index}/{total}]", "1;34")
        self._write(f"\n{tag} {self._style(title, '1')}")

    def info(self, message: str) -> None:
        """Print an informational message."""
        self._write(f"  {self._style('[*]', '36')} {message}")

    def ok(self, message: str) -> None:
        """Print a success message."""
        self._write(f"  {self._style('[OK]', '32')} {message}")

    def warn(self, message: str) -> None:
        """Print a warning message."""
        self._write(f"  {self._style('[WARN]', '33')} {message}")

    def error(self, message: str, *, hint: str | None = None) -> None:
        """Print an error message with optional remediation hint."""
        self._write(f"  {self._style('[ERROR]', '1;31')} {message}")
        if hint:
            self._write(f"  {self._style('提示:', '33')} {hint}")

    def kv_table(self, title: str, rows: Sequence[tuple[str, str]]) -> None:
        """Display aligned key-value pairs under a section heading."""
        self._write(f"\n{self._style(title, '1;37')}")
        if not rows:
            return
        width = max(display_width(key) for key, _ in rows)
        for key, value in rows:
            label = self._style(pad_display(key, width), "36")
            self._write(f"  {label} : {value}")

    def confirm(self, prompt_text: str, *, default: bool = False) -> bool:
        """Ask the user for yes/no confirmation unless auto_yes is enabled."""
        if self.auto_yes:
            self.info(f"{prompt_text} -> auto-confirmed (--yes)")
            return True
        suffix = "[Y/n]" if default else "[y/N]"
        while True:
            try:
                prompt_label = self._style("[?]", "35")
                raw = input(f"  {prompt_label} {prompt_text} {suffix}: ").strip().lower()
            except EOFError:
                return default
            if not raw:
                return default
            if raw in ("y", "yes", "是"):
                return True
            if raw in ("n", "no", "否"):
                return False
            self.warn("请输入 y 或 n。")

    def prompt(self, text: str, *, default: str = "") -> str:
        """Prompt the user for a single line of text input."""
        label = f"{text} [{default}]" if default else text
        try:
            raw = input(f"  {self._style('[?]', '35')} {label}: ").strip()
        except EOFError:
            return default
        return raw if raw else default
