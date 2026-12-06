"""One shared, rotating file handler for storage/logs/broadcaster.log (10 MB x 5 files).

Several modules used to open their own FileHandler on the same file, so it grew without limit.
"""

from __future__ import annotations

import logging
import os
import threading
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Optional

LOG_FORMAT = "%(asctime)s [%(levelname)s] %(name)s: %(message)s"
_LOCK = threading.Lock()
_HANDLER: Optional[logging.Handler] = None


def file_handler() -> logging.Handler:
    global _HANDLER
    with _LOCK:
        if _HANDLER is None:
            default = (Path("/tmp/logs/broadcaster.log") if os.getenv("VERCEL")  # read-only file system there
                       else Path(__file__).resolve().parent.parent / "storage" / "logs" / "broadcaster.log")
            path = Path(os.getenv("BROADCASTER_LOG_PATH", str(default)))
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                _HANDLER = RotatingFileHandler(str(path), maxBytes=10 * 1024 * 1024, backupCount=5, encoding="utf-8")
            except OSError:  # never let logging stop the app from starting
                _HANDLER = logging.StreamHandler()
            _HANDLER.setFormatter(logging.Formatter(LOG_FORMAT))
        return _HANDLER
