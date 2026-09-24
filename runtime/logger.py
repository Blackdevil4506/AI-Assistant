"""
jarvis/runtime/logger.py
"""
from __future__ import annotations

import logging
import logging.handlers
import sys
from pathlib import Path
from typing import Optional

_PRIVATE_MARKERS = ("[PRIVATE]", "private browsing", "brave browser", "incognito")


class _PrivacyFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        msg = record.getMessage().lower()
        return not any(m.lower() in msg for m in _PRIVATE_MARKERS)


_CONSOLE_FMT  = "%(asctime)s  %(levelname)-8s  %(name)s  %(message)s"
_FILE_FMT     = "%(asctime)s  %(levelname)-8s  %(name)s  %(filename)s:%(lineno)d  %(message)s"
_DATE_FMT     = "%H:%M:%S"
_DATE_FMT_FILE = "%Y-%m-%d %H:%M:%S"


def setup_logging(
    log_level:               str  = "INFO",
    log_to_file:             bool = True,
    log_file:                Optional[str] = None,
    private_commands_logged: bool = False,
) -> logging.Logger:
    level  = _parse_level(log_level)
    root   = logging.getLogger()
    root.setLevel(level)
    root.handlers.clear()

    pf = _PrivacyFilter() if not private_commands_logged else None
    root.addHandler(_console_handler(level, pf))
    if log_to_file:
        fh = _file_handler(log_file, level, pf)
        if fh:
            root.addHandler(fh)

    _silence_noisy()
    logging.getLogger(__name__).info(
        f"Logging ready | level={log_level} file={'yes' if log_to_file else 'no'}"
    )
    return root


def _console_handler(level: int, pf: Optional[_PrivacyFilter]) -> logging.Handler:
    try:
        from rich.console import Console  # type: ignore
        from rich.logging import RichHandler  # type: ignore
        console = Console(highlight=False, legacy_windows=False)
        h = RichHandler(console=console, level=level, show_time=True, show_level=True,
                        show_path=False, rich_tracebacks=True, markup=False)
        h.setFormatter(logging.Formatter("%(message)s", datefmt="[%H:%M:%S]"))
    except Exception:
        h = logging.StreamHandler(sys.stdout)
        h.setLevel(level)
        h.setFormatter(logging.Formatter(_CONSOLE_FMT, datefmt=_DATE_FMT))
    if pf:
        h.addFilter(pf)
    return h


def _file_handler(
    log_file: Optional[str],
    level:    int,
    pf:       Optional[_PrivacyFilter],
) -> Optional[logging.Handler]:
    path = (
        Path(log_file)
        if log_file
        else Path(__file__).resolve().parent.parent.parent / "logs" / "jarvis.log"
    )
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        h = logging.handlers.RotatingFileHandler(
            str(path), maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8"
        )
        h.setLevel(level)
        h.setFormatter(logging.Formatter(_FILE_FMT, datefmt=_DATE_FMT_FILE))
        if pf:
            h.addFilter(pf)
        return h
    except OSError as exc:
        logging.getLogger(__name__).warning(f"Log file unavailable ({path}): {exc}")
        return None


def _parse_level(s: str) -> int:
    v = getattr(logging, s.upper(), None)
    return v if isinstance(v, int) else logging.INFO


def _silence_noisy() -> None:
    for name in ("uvicorn.access", "httpx", "httpcore", "multipart",
                 "watchfiles", "PIL", "sentence_transformers",
                 "chromadb", "neo4j", "apscheduler"):
        logging.getLogger(name).setLevel(logging.WARNING)
