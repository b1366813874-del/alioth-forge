"""Subprocess command runner with dry-run simulation and structured errors."""

from __future__ import annotations

import shlex
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from alioth_forge.exceptions import CommandExecutionError


@dataclass(slots=True)
class CommandResult:
    """Result of executing (or simulating) an external command."""

    args: list[str]
    returncode: int
    stdout: str
    stderr: str
    dry_run: bool = False

    @property
    def combined_output(self) -> str:
        """Return stdout and stderr joined together for tools like fastboot."""
        parts = [p for p in (self.stdout, self.stderr) if p]
        return "\n".join(parts)


def format_command(args: Sequence[str]) -> str:
    """Format an argument sequence cleanly for logs and dry-run display."""
    return " ".join(shlex.quote(str(arg)) for arg in args)


class CommandRunner:
    """Executes subprocess commands with timeout, logging, and dry-run support."""

    def __init__(
        self,
        *,
        dry_run: bool = False,
        verbose: bool = False,
        logger: Callable[[str], None] | None = None,
    ) -> None:
        self.dry_run = dry_run
        self.verbose = verbose
        self.logger = logger

    def _log(self, message: str) -> None:
        if self.logger is not None:
            self.logger(message)

    def run(
        self,
        args: Sequence[str],
        *,
        timeout: float | None = 120,
        check: bool = True,
        allow_in_dry_run: bool = False,
    ) -> CommandResult:
        """Run a command sequence, simulating execution when dry_run is active."""
        str_args = [str(a) for a in args]
        rendered = format_command(str_args)

        if self.dry_run and not allow_in_dry_run:
            self._log(f"[DRY-RUN] {rendered}")
            return CommandResult(
                args=str_args,
                returncode=0,
                stdout="",
                stderr="",
                dry_run=True,
            )

        if self.verbose:
            self._log(f"[CMD] {rendered}")

        try:
            proc = subprocess.run(
                str_args,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                check=False,
            )
        except FileNotFoundError as exc:
            raise CommandExecutionError(
                f"找不到可执行文件: {str_args[0]}",
                hint="请检查 platform-tools 是否已安装或在 PATH 中。",
            ) from exc
        except subprocess.TimeoutExpired as exc:
            raise CommandExecutionError(
                f"命令执行超时 ({timeout}s): {rendered}",
                stdout=exc.stdout.decode("utf-8", "replace")
                if isinstance(exc.stdout, bytes)
                else (exc.stdout or ""),
                stderr=exc.stderr.decode("utf-8", "replace")
                if isinstance(exc.stderr, bytes)
                else (exc.stderr or ""),
                hint="请检查 USB 连接是否稳定，或确认手机屏幕未停留在授权弹窗。",
            ) from exc

        result = CommandResult(
            args=str_args,
            returncode=proc.returncode,
            stdout=proc.stdout or "",
            stderr=proc.stderr or "",
            dry_run=False,
        )

        if check and result.returncode != 0:
            snippet = result.combined_output.strip()
            max_chars = 800
            if len(snippet) > max_chars:
                snippet = "..." + snippet[-max_chars:]
            detail = f"\n{snippet}" if snippet else ""
            raise CommandExecutionError(
                f"命令执行失败 (exit {result.returncode}): {rendered}{detail}",
                returncode=result.returncode,
                stdout=result.stdout,
                stderr=result.stderr,
            )

        return result
