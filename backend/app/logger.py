from __future__ import annotations

import hashlib
import logging
import threading
import uuid
from collections import deque
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, Literal

from app.config import DATA_DIR
from app.security import redact_secrets
from app.ws_hub import WsHub

LogLevel = Literal["info", "warn", "error"]
LOG_DIR = DATA_DIR / "logs"


class AppLogger:
    """In-memory ring-buffer + rolling file structured logger with live WebSocket push for the Logs UI."""

    def __init__(self, hub: WsHub, maxlen: int = 400, log_dir: Path = LOG_DIR) -> None:
        self.hub = hub
        self.log_dir = log_dir
        self._lock = threading.RLock()
        self._closed = False
        self._entries: deque[dict[str, Any]] = deque(maxlen=maxlen)
        self._file_logger = self._init_file_logger(log_dir)

    @staticmethod
    def _init_file_logger(log_dir: Path) -> logging.Logger | None:
        try:
            log_dir.mkdir(parents=True, exist_ok=True)
            log_file = log_dir / "tactrans.log"
            norm_hash = hashlib.sha256(str(log_dir.resolve()).encode("utf-8")).hexdigest()[:12]
            logger_name = f"tactrans.file.{norm_hash}"
            py_logger = logging.getLogger(logger_name)
            py_logger.setLevel(logging.INFO)
            py_logger.propagate = False
            if not py_logger.handlers:
                handler = RotatingFileHandler(
                    log_file,
                    maxBytes=2 * 1024 * 1024,
                    backupCount=3,
                    encoding="utf-8",
                )
                handler.setFormatter(logging.Formatter("%(asctime)s %(message)s", "%Y-%m-%d %H:%M:%S"))
                py_logger.addHandler(handler)
            return py_logger
        except Exception:
            return None

    def close(self) -> None:
        with self._lock:
            self._closed = True
            if self._file_logger is not None:
                for handler in list(self._file_logger.handlers):
                    try:
                        handler.close()
                    except Exception:
                        pass
                    finally:
                        self._file_logger.removeHandler(handler)
                self._file_logger = None

    def reopen(self) -> None:
        # 仅在新的应用生命周期开始时允许重新打开文件。
        with self._lock:
            self._closed = False

    def _ensure_file_logger(self) -> logging.Logger | None:
        with self._lock:
            if self._closed:
                return None
            if self._file_logger is None:
                self._file_logger = self._init_file_logger(self.log_dir)
            return self._file_logger

    def log(
        self,
        module: str,
        message: str,
        level: LogLevel = "info",
        detail: str = "",
    ) -> dict[str, Any]:
        safe_msg = redact_secrets(str(message))
        safe_detail = redact_secrets(str(detail)) if detail else ""
        entry = {
            "id": uuid.uuid4().hex[:10],
            "ts": datetime.now().strftime("%H:%M:%S.%f")[:-3],
            "level": level,
            "module": module,
            "message": safe_msg,
            "detail": safe_detail,
        }
        with self._lock:
            self._entries.append(entry)
            file_logger = self._ensure_file_logger()
            if file_logger is not None:
                try:
                    line = f"[{level.upper()}] [{module}] {safe_msg}"
                    if safe_detail:
                        line = f"{line} :: {safe_detail}"
                    file_logger.info(line)
                except Exception:
                    pass
        try:
            self.hub.emit_sync("log_entry", entry)
        except Exception:
            pass
        return entry

    def info(self, module: str, message: str, detail: str = "") -> dict[str, Any]:
        return self.log(module, message, level="info", detail=detail)

    def warn(self, module: str, message: str, detail: str = "") -> dict[str, Any]:
        return self.log(module, message, level="warn", detail=detail)

    def error(self, module: str, message: str, detail: str = "") -> dict[str, Any]:
        return self.log(module, message, level="error", detail=detail)

    def list_entries(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._entries)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()
        self.hub.emit_sync("logs_cleared", {})
