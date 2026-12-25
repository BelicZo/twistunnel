from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")
_LEVEL_ORDER = {name: index for index, name in enumerate(LEVELS)}

_CONSOLE_FORMAT = "%(asctime)s %(levelname)-8s %(name)s: %(message)s"
_FILE_FORMAT = "%(asctime)s %(levelname)-8s %(name)s[%(process)d]: %(message)s"
_DATE_FORMAT = "%Y-%m-%d %H:%M:%S"

_LEVEL_COLORS = {
    "DEBUG": "\033[36m",
    "INFO": "\033[32m",
    "WARNING": "\033[33m",
    "ERROR": "\033[31m",
    "CRITICAL": "\033[1;31m",
}
_RESET = "\033[0m"

_twisted_bridge_installed = False


class ColorFormatter(logging.Formatter):
    def __init__(self, use_color: bool) -> None:
        super().__init__(fmt=_CONSOLE_FORMAT, datefmt=_DATE_FORMAT)
        self.use_color = use_color

    def format(self, record: logging.LogRecord) -> str:
        message = super().format(record)
        if not self.use_color:
            return message
        color = _LEVEL_COLORS.get(record.levelname)
        if not color:
            return message
        needle = f"{record.levelname:<8}"
        replacement = f"{color}{record.levelname:<8}{_RESET}"
        return message.replace(needle, replacement, 1)


def safe_log_text(value: bytes | str, max_length: int = 64) -> str:
    if isinstance(value, bytes):
        text = value.decode("utf-8", errors="replace")
    else:
        text = value
    cleaned = "".join(char if char.isprintable() else "?" for char in text)
    if len(cleaned) > max_length:
        cleaned = cleaned[:max_length] + "..."
    return cleaned


def resolve_level(level: str, verbose: int = 0, quiet: int = 0) -> int:
    normalized = level.upper()
    if normalized not in _LEVEL_ORDER:
        raise ValueError(f"unknown log level: {level!r}")
    index = _LEVEL_ORDER[normalized] - verbose + quiet
    index = max(0, min(len(LEVELS) - 1, index))
    return getattr(logging, LEVELS[index])


def setup_logging(
    level: str = "INFO",
    *,
    verbose: int = 0,
    quiet: int = 0,
    log_file: str | Path | None = None,
    color: bool | None = None,
) -> None:
    numeric_level = resolve_level(level, verbose, quiet)
    root = logging.getLogger()
    for handler in list(root.handlers):
        root.removeHandler(handler)
        try:
            handler.close()
        except Exception:
            pass
    root.setLevel(numeric_level)

    use_color = bool(sys.stderr.isatty()) and "NO_COLOR" not in os.environ
    if color is not None:
        use_color = color

    console = logging.StreamHandler(sys.stderr)
    console.setLevel(numeric_level)
    console.setFormatter(ColorFormatter(use_color=use_color))
    root.addHandler(console)

    if log_file is not None:
        path = Path(log_file)
        if path.parent and not path.parent.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
        file_handler = logging.FileHandler(path, encoding="utf-8")
        file_handler.setLevel(numeric_level)
        file_handler.setFormatter(logging.Formatter(fmt=_FILE_FORMAT, datefmt=_DATE_FORMAT))
        root.addHandler(file_handler)

    _bridge_twisted_logging()


def _bridge_twisted_logging() -> None:
    global _twisted_bridge_installed
    logging.getLogger("twisted").setLevel(logging.WARNING)
    if _twisted_bridge_installed:
        return
    try:
        from twisted.logger import STDLibLogObserver, globalLogBeginner

        globalLogBeginner.beginLoggingTo(
            [STDLibLogObserver(name="twisted")],
            redirectStandardIO=False,
        )
        _twisted_bridge_installed = True
    except Exception:
        logging.getLogger("twistunnel.log").debug(
            "failed to bridge twisted logger to stdlib logging", exc_info=True
        )
